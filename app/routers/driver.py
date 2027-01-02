"""The driver app: shifts, position, ride offers and driving the ride."""

from datetime import date, datetime, time, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, rides
from ..db import get_db
from ..models import Ride, RideStatus, Role, Shift, ShiftStatus, User, Vehicle
from ..pricing import STOCKHOLM
from ..schemas import AvailableVehicle, Position, ShiftStart, ShiftStatusChange
from ..security import require_roles

router = APIRouter(prefix="/api/driver", tags=["Förare"])
require_driver = require_roles(Role.driver)


def open_shift(db: Session, driver: User) -> Shift | None:
    return db.scalar(select(Shift).where(Shift.driver_id == driver.id, Shift.ended_at.is_(None)))


def need_shift(db: Session, driver: User) -> Shift:
    shift = open_shift(db, driver)
    if shift is None:
        raise HTTPException(status.HTTP_409_CONFLICT, "Starta ett körpass först.")
    return shift


def state(db: Session, driver: User) -> dict:
    """Everything the driver app needs to draw its screen."""
    shift = open_shift(db, driver)
    ride = rides.current_ride(db, shift) if shift else None
    ride_data = rides.ride_payload(ride, shift) if ride else None
    # The customer's name and phone only once the driver has accepted the ride
    if ride is not None and ride.status in rides.ACTIVE:
        ride_data["customer"] = {"first_name": ride.customer.full_name.split(" ")[0], "phone": ride.customer.phone}
    return {"shift": rides.shift_payload(shift) if shift else None, "ride": ride_data}


def run(db: Session, action, ride_id: int, driver: User):
    shift = need_shift(db, driver)
    ride = db.get(Ride, ride_id)
    if ride is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resan finns inte.")
    try:
        action(db, ride, shift, driver)
    except rides.RideError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
    return state(db, driver)


# ---------- Shift ----------

@router.get("/state")
def get_state(db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return state(db, driver)


@router.get("/vehicles", response_model=list[AvailableVehicle])
def free_vehicles(db: Session = Depends(get_db), _: User = Depends(require_driver)):
    """Cars in service that nobody is driving right now."""
    busy = select(Shift.vehicle_id).where(Shift.ended_at.is_(None))
    return db.scalars(select(Vehicle).where(Vehicle.is_active, Vehicle.id.not_in(busy))
                      .order_by(Vehicle.car_number)).all()


@router.post("/shift/start")
def start_shift(data: ShiftStart, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    if driver.must_change_password:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Byt ditt tillfälliga lösenord först.")
    if open_shift(db, driver):
        raise HTTPException(status.HTTP_409_CONFLICT, "Du har redan ett körpass igång.")
    vehicle = db.get(Vehicle, data.vehicle_id)
    if vehicle is None or not vehicle.is_active:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Bilen är inte i trafik.")
    if db.scalar(select(Shift).where(Shift.vehicle_id == vehicle.id, Shift.ended_at.is_(None))):
        raise HTTPException(status.HTTP_409_CONFLICT, "Någon annan kör redan den bilen.")
    shift = Shift(driver_id=driver.id, vehicle_id=vehicle.id, status=ShiftStatus.available)
    db.add(shift)
    try:
        db.flush()
    except IntegrityError:          # someone took the car in the same instant
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Någon annan kör redan den bilen.")
    audit.log(db, driver, "shift.started", "shift", shift.id, car_number=vehicle.car_number)
    db.commit()
    rides.notify_shift(shift)
    return state(db, driver)


@router.post("/shift/end")
def end_shift(db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    shift = need_shift(db, driver)
    if rides.current_ride(db, shift):
        raise HTTPException(status.HTTP_409_CONFLICT, "Avsluta eller lämna tillbaka din körning först.")
    shift.ended_at = datetime.now(timezone.utc)
    audit.log(db, driver, "shift.ended", "shift", shift.id)
    db.commit()
    rides.hub.publish_from_thread("staff", {"type": "shift.ended", "shift_id": shift.id})
    return state(db, driver)


@router.post("/status")
def change_status(data: ShiftStatusChange, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    shift = need_shift(db, driver)
    if shift.status in (ShiftStatus.offered, ShiftStatus.busy):
        raise HTTPException(status.HTTP_409_CONFLICT, "Du har en körning just nu.")
    rides.set_shift_status(shift, data.status)
    db.commit()
    rides.notify_shift(shift)
    return state(db, driver)


@router.post("/position", status_code=204)
def position(data: Position, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    rides.update_position(db, need_shift(db, driver), data.lat, data.lon, data.heading, data.speed_kmh,
                          data.accuracy_m, data.odometer_m)


# ---------- Ride steps ----------

@router.post("/rides/{ride_id}/accept")
def accept(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, rides.accept, ride_id, driver)


@router.post("/rides/{ride_id}/decline")
def decline(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, lambda d, r, s, u: rides.decline(d, r, s, u), ride_id, driver)


@router.post("/rides/{ride_id}/arrived")
def arrived(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, rides.arrived, ride_id, driver)


@router.post("/rides/{ride_id}/start")
def start_trip(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, rides.start, ride_id, driver)


@router.post("/rides/{ride_id}/complete")
def complete(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, rides.complete, ride_id, driver)


@router.post("/rides/{ride_id}/no-show")
def no_show(ride_id: int, db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    return run(db, rides.no_show, ride_id, driver)


# ---------- Today's work ----------

@router.get("/today")
def today(db: Session = Depends(get_db), driver: User = Depends(require_driver)):
    start = datetime.combine(date.today(), time.min, tzinfo=STOCKHOLM)
    done = db.scalars(select(Ride).where(Ride.driver_id == driver.id, Ride.status == RideStatus.completed,
                                         Ride.completed_at >= start).order_by(Ride.completed_at.desc())).all()
    return {
        "rides": len(done),
        "revenue_ore": sum(r.price_ore for r in done),
        "distance_m": sum(r.actual_distance_m or 0 for r in done),
        "list": [{"id": r.id, "completed_at": r.completed_at, "pickup_address": r.pickup_address,
                  "dropoff_address": r.dropoff_address, "price_ore": r.price_ore} for r in done],
    }
