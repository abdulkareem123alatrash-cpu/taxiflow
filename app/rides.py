"""
The life of a ride – every status change goes through this module.

    booked ──offer──> assigned ──accept──> accepted ──> arrived ──> on_trip ──> completed
      ▲                  │                    │            │
      └──decline/timeout─┘                    └─cancel─────┴──> cancelled / no_show

Each change is saved as a RideEvent and sent in real time to the customer,
the driver and traffic control. Keeping the rules in one place means a ride
can never end up in an impossible state, whichever app asked for the change.
"""

from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import audit, geo, pricing
from .models import GpsFlag, PositionReport, Ride, RideEvent, RideStatus, Shift, ShiftStatus, User, VehicleClass
from .realtime import hub
from .wakeup import dispatch_bell

OFFER_SECONDS = 30                      # time the driver has to answer an offer
ACTIVE = (RideStatus.accepted, RideStatus.arrived, RideStatus.on_trip)

# Which car classes may drive a ride booked for a class
COMPATIBLE = {
    VehicleClass.standard: {VehicleClass.standard, VehicleClass.kombi},
    VehicleClass.kombi: {VehicleClass.kombi},
    VehicleClass.storbil: {VehicleClass.storbil},
    VehicleClass.rullstol: {VehicleClass.rullstol},
}


class RideError(Exception):
    """A change that is not allowed right now (shown to the user)."""


def now() -> datetime:
    return datetime.now(timezone.utc)


def aware(moment: datetime | None) -> datetime | None:
    """SQLite gives back times without time zone – treat them as UTC."""
    if moment is not None and moment.tzinfo is None:
        return moment.replace(tzinfo=timezone.utc)
    return moment


# ---------- What the apps receive ----------

def ride_payload(ride: Ride, shift: Shift | None = None) -> dict:
    data = {
        "id": ride.id, "status": ride.status.value,
        "pickup_address": ride.pickup_address, "pickup_lat": ride.pickup_lat, "pickup_lon": ride.pickup_lon,
        "dropoff_address": ride.dropoff_address, "dropoff_lat": ride.dropoff_lat, "dropoff_lon": ride.dropoff_lon,
        "pickup_at": ride.pickup_at, "passengers": ride.passengers, "vehicle_class": ride.vehicle_class.value,
        "price_ore": ride.price_ore, "note_to_driver": ride.note_to_driver,
        "offer_expires_at": ride.offer_expires_at, "driver": None, "vehicle": None, "eta_s": None,
    }
    if ride.driver is not None and ride.vehicle is not None:
        profile = ride.driver.driver
        data["driver"] = {"first_name": ride.driver.full_name.split(" ")[0],
                          "driver_number": profile.driver_number if profile else None}
        data["vehicle"] = {"car_number": ride.vehicle.car_number, "registration": ride.vehicle.registration,
                           "make": ride.vehicle.make, "model": ride.vehicle.model, "color": ride.vehicle.color}
    if shift is not None and shift.lat is not None:
        if ride.status in (RideStatus.assigned, RideStatus.accepted):
            data["eta_s"] = geo.estimate_route(shift.lat, shift.lon, ride.pickup_lat, ride.pickup_lon).duration_s
        if ride.status in ACTIVE:
            # So the customer sees the car on the map at once, not only after it moves
            data["vehicle_position"] = {"lat": shift.lat, "lon": shift.lon, "heading": shift.heading}
    return data


def shift_payload(shift: Shift) -> dict:
    return {"id": shift.id, "status": shift.status.value, "driver_id": shift.driver_id,
            "driver_name": shift.driver.full_name, "driver_number": shift.driver.driver.driver_number,
            "vehicle_id": shift.vehicle_id, "car_number": shift.vehicle.car_number,
            "registration": shift.vehicle.registration, "vehicle_class": shift.vehicle.vehicle_class.value,
            "lat": shift.lat, "lon": shift.lon, "heading": shift.heading, "position_at": shift.position_at,
            "started_at": shift.started_at}


def notify(ride: Ride, shift: Shift | None = None) -> None:
    payload = {"type": "ride.updated", "ride": ride_payload(ride, shift)}
    hub.publish_from_thread(f"user:{ride.customer_id}", payload)
    hub.publish_from_thread("staff", payload)
    if ride.driver_id:
        hub.publish_from_thread(f"user:{ride.driver_id}", payload)
    dispatch_bell.ring()          # a new or freed ride: let the dispatcher look at once


def notify_shift(shift: Shift) -> None:
    hub.publish_from_thread("staff", {"type": "shift.updated", "shift": shift_payload(shift)})
    dispatch_bell.ring()          # a car may have become free


def record(db: Session, ride: Ride, kind: str, actor: User | None = None,
           shift: Shift | None = None, **details) -> None:
    db.add(RideEvent(ride_id=ride.id, kind=kind, actor_id=actor.id if actor else None,
                     shift_id=shift.id if shift else None, details=details))


def set_shift_status(shift: Shift, status: ShiftStatus) -> None:
    if shift.status != status:
        shift.status = status
        shift.status_since = now()


def current_ride(db: Session, shift: Shift) -> Ride | None:
    """The ride this shift is offered or driving right now, if any."""
    return db.scalar(select(Ride).where(Ride.shift_id == shift.id,
                                        Ride.status.in_([RideStatus.assigned, *ACTIVE])))


# ---------- Changes ----------

def offer(db: Session, ride: Ride, shift: Shift, actor: User | None = None, details: dict | None = None) -> None:
    """Offer a booked ride to a free car. The driver has OFFER_SECONDS to answer.
    actor = the traffic controller for a manual offer, None for the automatic dispatcher."""
    if ride.status != RideStatus.booked:
        raise RideError("Bara bokade resor som väntar på bil kan skickas.")
    if shift.ended_at is not None or shift.status != ShiftStatus.available:
        raise RideError("Bilen är inte ledig.")
    if shift.vehicle.vehicle_class not in COMPATIBLE[ride.vehicle_class]:
        raise RideError("Bilen är av fel typ för den här resan.")
    if shift.vehicle.seats < ride.passengers:
        raise RideError("Bilen har för få platser.")

    ride.status = RideStatus.assigned
    ride.shift_id, ride.driver_id, ride.vehicle_id = shift.id, shift.driver_id, shift.vehicle_id
    ride.assigned_at = now()
    ride.offer_expires_at = ride.assigned_at + timedelta(seconds=OFFER_SECONDS)
    set_shift_status(shift, ShiftStatus.offered)
    record(db, ride, "offered", actor, shift, manual=actor is not None, **(details or {}))
    db.commit()
    db.refresh(ride)
    notify(ride, shift)
    notify_shift(shift)
    hub.publish_from_thread(f"user:{shift.driver_id}", {"type": "offer", "ride": ride_payload(ride, shift)})


def _release(ride: Ride, shift: Shift | None) -> None:
    ride.shift_id = ride.driver_id = ride.vehicle_id = None
    ride.offer_expires_at = ride.assigned_at = None
    if shift is not None and shift.ended_at is None:
        set_shift_status(shift, ShiftStatus.available)


def decline(db: Session, ride: Ride, shift: Shift, actor: User | None = None, reason: str = "declined") -> None:
    """The driver said no, or did not answer in time: the ride goes back in the queue."""
    if ride.status != RideStatus.assigned or ride.shift_id != shift.id:
        raise RideError("Erbjudandet gäller inte längre.")
    driver_id = ride.driver_id
    _release(ride, shift)
    ride.status = RideStatus.booked
    record(db, ride, "declined" if reason == "declined" else "offer_expired", actor, shift)
    db.commit()
    notify(ride)
    notify_shift(shift)
    hub.publish_from_thread(f"user:{driver_id}", {"type": "offer.withdrawn", "ride_id": ride.id, "reason": reason})


def accept(db: Session, ride: Ride, shift: Shift, actor: User) -> None:
    if ride.status != RideStatus.assigned or ride.shift_id != shift.id:
        raise RideError("Erbjudandet gäller inte längre.")
    if aware(ride.offer_expires_at) < now():
        decline(db, ride, shift, reason="timeout")
        raise RideError("Tiden för att svara gick ut.")
    ride.status = RideStatus.accepted
    ride.accepted_at = now()
    ride.offer_expires_at = None
    set_shift_status(shift, ShiftStatus.busy)
    record(db, ride, "accepted", actor, shift)
    db.commit()
    notify(ride, shift)
    notify_shift(shift)


def arrived(db: Session, ride: Ride, shift: Shift, actor: User) -> None:
    _expect(ride, shift, RideStatus.accepted)
    ride.status = RideStatus.arrived
    ride.arrived_at = now()
    record(db, ride, "arrived", actor, shift)
    db.commit()
    notify(ride, shift)


def start(db: Session, ride: Ride, shift: Shift, actor: User) -> None:
    _expect(ride, shift, RideStatus.arrived)
    ride.status = RideStatus.on_trip
    ride.started_at = now()
    shift.trip_distance_m = 0                 # start measuring the trip from here
    ride.odometer_start_m = shift.odometer_m   # and note the taximeter, if the car has one
    record(db, ride, "started", actor, shift)
    db.commit()
    notify(ride, shift)


def complete(db: Session, ride: Ride, shift: Shift, actor: User) -> None:
    _expect(ride, shift, RideStatus.on_trip)
    ride.status = RideStatus.completed
    ride.completed_at = now()
    ride.actual_duration_s = int((ride.completed_at - aware(ride.started_at)).total_seconds())
    measure_distance(db, ride, shift)
    ride.receipt_number = f"TF-{ride.completed_at:%Y%m%d}-{ride.id:06d}"
    set_shift_status(shift, ShiftStatus.available)
    record(db, ride, "completed", actor, shift, distance_m=ride.actual_distance_m,
           duration_s=ride.actual_duration_s)
    db.commit()
    notify(ride, shift)
    notify_shift(shift)


INFLATED_SHARE = 0.15        # GPS more than 15 % (+100 m) longer than the taximeter = suspect
INFLATED_MARGIN_M = 100


def measure_distance(db: Session, ride: Ride, shift: Shift) -> None:
    """The receipt's distance. The taximeter is the legal source when the car has one; the
    GPS distance is kept as a check. If they disagree too much, or GPS Guard flagged the car
    during the ride, the ride is marked for traffic control to look at (never shown to the customer)."""
    gps = round(shift.trip_distance_m or 0)
    ride.gps_distance_m = gps or None
    start, end = ride.odometer_start_m, shift.odometer_m
    if start is None and ride.started_at is not None:
        # The car had sent no taximeter reading before the trip: use its first one during it
        start = db.scalar(select(PositionReport.odometer_m)
                          .where(PositionReport.shift_id == shift.id, PositionReport.at >= ride.started_at,
                                 PositionReport.odometer_m.is_not(None))
                          .order_by(PositionReport.at).limit(1))
        ride.odometer_start_m = start
    if start is not None and end is not None and end >= start:
        ride.odometer_end_m = end
        taximeter = round(end - start)
        ride.actual_distance_m, ride.distance_source = taximeter, "taxameter"
        if gps and gps > (1 + INFLATED_SHARE) * taximeter + INFLATED_MARGIN_M:
            ride.gps_suspect = True
            ride.gps_note = (f"GPS-sträckan {gps / 1000:.1f} km är {100 * (gps / max(taximeter, 1) - 1):.0f} % "
                             f"längre än taxameterns {taximeter / 1000:.1f} km")
    elif gps:
        ride.actual_distance_m, ride.distance_source = gps, "gps"
    else:
        ride.actual_distance_m, ride.distance_source = ride.distance_m, "plan"
    flag = db.scalar(select(GpsFlag).where(GpsFlag.ride_id == ride.id).order_by(GpsFlag.at))
    if flag is not None and not ride.gps_suspect:
        ride.gps_suspect = True
        ride.gps_note = f"GPS Guard larmade under resan: {flag.reason}"


def no_show(db: Session, ride: Ride, shift: Shift, actor: User) -> None:
    _expect(ride, shift, RideStatus.arrived)
    ride.status = RideStatus.no_show
    ride.cancelled_at = now()
    ride.cancel_reason = "Kunden kom inte"
    set_shift_status(shift, ShiftStatus.available)
    record(db, ride, "no_show", actor, shift)
    db.commit()
    notify(ride, shift)
    notify_shift(shift)


def cancel(db: Session, ride: Ride, actor: User, reason: str) -> None:
    """Cancel by the customer or traffic control. A car on its way is set free."""
    if ride.status not in (RideStatus.booked, RideStatus.assigned, RideStatus.accepted, RideStatus.arrived):
        raise RideError("Resan kan inte avbokas längre.")
    shift = db.get(Shift, ride.shift_id) if ride.shift_id else None
    driver_id = ride.driver_id
    ride.status = RideStatus.cancelled
    ride.cancelled_at = now()
    ride.cancel_reason = reason
    if shift is not None and shift.ended_at is None:
        set_shift_status(shift, ShiftStatus.available)
    record(db, ride, "cancelled", actor, shift, reason=reason)
    db.commit()
    notify(ride)
    if driver_id:
        hub.publish_from_thread(f"user:{driver_id}", {"type": "ride.cancelled", "ride_id": ride.id})
    if shift is not None:
        notify_shift(shift)


def end_shift_by_staff(db: Session, shift: Shift, actor: User, reason: str) -> int | None:
    """Traffic control ends a shift – typically a car whose phone died or a pass left open.
    A ride the car was offered, on its way to or waiting at goes back in the queue so another
    car can take it. Not while a customer is in the car. Returns the id of a ride sent back."""
    if shift.ended_at is not None:
        raise RideError("Passet är redan avslutat.")
    ride = current_ride(db, shift)
    driver_id = shift.driver_id
    if ride is not None:
        if ride.status == RideStatus.on_trip:
            raise RideError("Bilen kör en kund just nu. Ring föraren och be hen avsluta resan först.")
        _release(ride, None)
        ride.status = RideStatus.booked
        ride.accepted_at = ride.arrived_at = None
        record(db, ride, "returned_to_queue", actor, shift, reason=reason)
    shift.ended_at = now()
    audit.log(db, actor, "shift.ended_by_staff", "shift", shift.id, reason=reason,
              car_number=shift.vehicle.car_number, ride_returned=ride.id if ride else None)
    db.commit()
    if ride is not None:
        notify(ride)
    hub.publish_from_thread(f"user:{driver_id}", {"type": "shift.ended_by_staff", "reason": reason})
    hub.publish_from_thread("staff", {"type": "shift.ended", "shift_id": shift.id})
    dispatch_bell.ring()
    return ride.id if ride else None


def _expect(ride: Ride, shift: Shift, status: RideStatus) -> None:
    if ride.shift_id != shift.id:
        raise RideError("Resan körs inte av dig.")
    if ride.status != status:
        raise RideError("Det steget går inte att göra just nu.")


def expire_offers(db: Session) -> int:
    """Offers nobody answered in time go back in the queue. Called every few seconds."""
    expired = db.scalars(select(Ride).where(Ride.status == RideStatus.assigned,
                                            Ride.offer_expires_at < now())).all()
    for ride in expired:
        shift = db.get(Shift, ride.shift_id)
        decline(db, ride, shift, reason="timeout")
    return len(expired)


# ---------- Position ----------

MAX_JUMP_M = 3000      # a bigger jump between two updates is a GPS error
MIN_MOVE_M = 5         # smaller moves are GPS noise


def update_position(db: Session, shift: Shift, lat: float, lon: float,
                    heading: float | None = None, speed_kmh: float | None = None,
                    accuracy_m: float | None = None, odometer_m: float | None = None) -> None:
    ride = current_ride(db, shift)
    # Keep every report for GPS Guard (see app/gps_guard.py), with the server's clock
    db.add(PositionReport(shift_id=shift.id, at=now(), lat=lat, lon=lon, speed_kmh=speed_kmh,
                          accuracy_m=accuracy_m, odometer_m=odometer_m))
    if odometer_m is not None:
        shift.odometer_m = odometer_m
    if shift.lat is not None and ride is not None and ride.status == RideStatus.on_trip:
        moved = geo.haversine_m(shift.lat, shift.lon, lat, lon)
        if MIN_MOVE_M <= moved <= MAX_JUMP_M:
            shift.trip_distance_m = (shift.trip_distance_m or 0) + moved
    shift.lat, shift.lon, shift.heading, shift.speed_kmh = lat, lon, heading, speed_kmh
    shift.position_at = now()
    db.commit()

    position = {"type": "vehicle.position", "shift_id": shift.id, "car_number": shift.vehicle.car_number,
                "status": shift.status.value, "lat": lat, "lon": lon, "heading": heading}
    hub.publish_from_thread("staff", position)
    if ride is not None and ride.status in ACTIVE:
        eta = None
        if ride.status == RideStatus.accepted:
            eta = geo.estimate_route(lat, lon, ride.pickup_lat, ride.pickup_lon).duration_s
        hub.publish_from_thread(f"user:{ride.customer_id}", {**position, "ride_id": ride.id, "eta_s": eta})


def vat_ore(ride: Ride) -> int:
    return pricing.vat_included(ride.price_ore)
