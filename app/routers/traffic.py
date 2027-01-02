"""
Traffic control screen (web/traffic/): everything a traffic controller needs in
one call – the cars on the map, the rides in progress, open alarms and how the
automatic dispatch is doing – plus acknowledging alarms and fallback mode.
"""

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .. import audit, dispatcher, gps_guard, monitor, rides
from ..db import get_db
from ..models import Alarm, Ride, RideStatus, Shift, User
from ..schemas import EndShift
from ..security import require_admin, require_staff

router = APIRouter(prefix="/api/traffic", tags=["Trafikledning"])

OPEN = [RideStatus.booked, RideStatus.assigned, *rides.ACTIVE]


def car_payload(shift: Shift, ride: Ride | None, at, flag=None) -> dict:
    data = rides.shift_payload(shift)
    seen = rides.aware(shift.position_at)
    data.update({
        "driver_first_name": shift.driver.full_name.split()[0],
        "seats": shift.vehicle.seats,
        "make_model": f"{shift.vehicle.make} {shift.vehicle.model}",
        "speed_kmh": shift.speed_kmh,
        "position_age_s": int((at - seen).total_seconds()) if seen else None,
        "lost_contact": (seen is None or (at - seen).total_seconds() >= monitor.LOST_CONTACT_S)
                        and shift.status.value != "on_break",
        "ride_id": ride.id if ride else None,
        "ride_status": ride.status.value if ride else None,
        "gps_flag": flag.reason if flag else None,
        "gps_flag_source": flag.source if flag else None,
        "odometer_m": shift.odometer_m,
    })
    return data


def ride_row(ride: Ride, at) -> dict:
    waiting_since = rides.aware(ride.created_at)
    if ride.is_prebooked:
        waiting_since = rides.aware(ride.pickup_at) - timedelta(seconds=dispatcher.PREBOOK_LEAD_S)
    return {
        "id": ride.id, "status": ride.status.value,
        "pickup_address": ride.pickup_address, "pickup_lat": ride.pickup_lat, "pickup_lon": ride.pickup_lon,
        "dropoff_address": ride.dropoff_address, "dropoff_lat": ride.dropoff_lat, "dropoff_lon": ride.dropoff_lon,
        "pickup_at": ride.pickup_at, "is_prebooked": ride.is_prebooked, "created_at": ride.created_at,
        "vehicle_class": ride.vehicle_class.value, "passengers": ride.passengers,
        "price_ore": ride.price_ore, "note_to_driver": ride.note_to_driver,
        "customer_first_name": ride.customer.full_name.split()[0], "customer_phone": ride.customer.phone,
        "shift_id": ride.shift_id, "car_number": ride.vehicle.car_number if ride.vehicle else None,
        "offer_expires_at": ride.offer_expires_at,
        "waited_s": max(0, int((at - waiting_since).total_seconds())),
        "due": not ride.is_prebooked or rides.aware(ride.pickup_at) <= at + timedelta(seconds=dispatcher.PREBOOK_LEAD_S),
        "gps_suspect": bool(ride.gps_suspect),
        "gps_note": ride.gps_note,
    }


@router.get("/overview")
def overview(db: Session = Depends(get_db), _: User = Depends(require_staff)):
    """The whole traffic picture: cars, open rides, open alarms and dispatch status."""
    at = rides.now()
    open_rides = db.scalars(select(Ride).options(joinedload(Ride.customer), joinedload(Ride.vehicle))
                            .where(Ride.status.in_(OPEN)).order_by(Ride.pickup_at)).unique().all()
    by_shift = {r.shift_id: r for r in open_rides if r.shift_id}
    shifts = db.scalars(select(Shift).options(joinedload(Shift.driver).joinedload(User.driver),
                                              joinedload(Shift.vehicle))
                        .where(Shift.ended_at.is_(None)).order_by(Shift.started_at)).unique().all()
    flags = gps_guard.guard.recent_flags(db, at)
    return {
        "now": at,
        "dispatch": dispatcher.status(db),
        "gps_guard": gps_guard.guard.status(),
        "cars": [car_payload(s, by_shift.get(s.id), at, flags.get(s.id)) for s in shifts],
        "rides": [ride_row(r, at) for r in open_rides],
        "alarms": [monitor.alarm_payload(a) for a in monitor.open_alarms(db)],
    }


@router.get("/alarms/history")
def alarm_history(db: Session = Depends(get_db), _: User = Depends(require_staff)):
    """Alarms resolved in the last 24 hours, newest first."""
    since = rides.now() - timedelta(hours=24)
    alarms = db.scalars(select(Alarm).where(Alarm.resolved_at.is_not(None), Alarm.resolved_at >= since)
                        .order_by(Alarm.resolved_at.desc()).limit(200)).all()
    return [monitor.alarm_payload(a) for a in alarms]


@router.post("/alarms/{alarm_id}/acknowledge")
def acknowledge(alarm_id: int, db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    """"I'm on it": the alarm stays until the problem is gone, but stops alerting – unless it gets worse."""
    alarm = db.get(Alarm, alarm_id)
    if alarm is None or alarm.resolved_at is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Larmet finns inte eller är redan löst.")
    monitor.acknowledge(db, alarm, staff)
    return monitor.alarm_payload(alarm)


@router.post("/shifts/{shift_id}/end")
def end_shift(shift_id: int, data: EndShift, db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    """End a shift the driver can't end – a dead phone, or a pass left open overnight.
    A ride the car had (but not with the customer on board) goes back in the queue."""
    shift = db.get(Shift, shift_id)
    if shift is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Passet finns inte.")
    try:
        returned = rides.end_shift_by_staff(db, shift, staff, data.reason)
    except rides.RideError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
    monitor.evaluate(db)
    return {"shift_id": shift_id, "ride_returned": returned}


@router.post("/resume")
def resume(db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    """Leave fallback mode and let the automatic dispatch work again."""
    dispatcher.set_enabled(db, True, staff)
    monitor.publish_status(db)
    monitor.evaluate(db)
    rides.dispatch_bell.ring()
    return dispatcher.status(db)


@router.post("/simulate-failure")
def simulate_failure(db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """For demos and fire drills: make the dispatcher fail until fallback mode takes over.
    Only admins; written to the audit log. Ends when someone resumes automatic dispatch."""
    if not dispatcher.switched_on(db):
        raise HTTPException(status.HTTP_409_CONFLICT, "Slå på automatisk utdelning först.")
    dispatcher.health.simulate_failure = True
    audit.log(db, admin, "dispatch.failure_simulated", "setting", None)
    db.commit()
    rides.dispatch_bell.ring()
    return dispatcher.status(db)
