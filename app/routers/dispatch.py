"""
Traffic control: which cars are working, and sending rides to them by hand.

Automatic dispatch (app/dispatcher.py) can be switched on and off here.
Manual dispatch stays as the fallback for when it is off or not working.
"""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .. import audit, dispatcher, rides
from ..db import get_db
from ..models import Ride, RideEvent, Shift, User
from ..realtime import hub
from ..schemas import AssignRide, CancelRide, DispatchSettings
from ..security import require_staff

router = APIRouter(prefix="/api/dispatch", tags=["Trafikledning"])


@router.get("/shifts")
def working_cars(db: Session = Depends(get_db), _: User = Depends(require_staff)):
    shifts = db.scalars(select(Shift).options(joinedload(Shift.driver), joinedload(Shift.vehicle))
                        .where(Shift.ended_at.is_(None)).order_by(Shift.started_at)).unique().all()
    return [rides.shift_payload(s) for s in shifts]


@router.get("/status")
def dispatch_status(db: Session = Depends(get_db), _: User = Depends(require_staff)):
    """Is automatic dispatch on, how many cars are free and how many rides are waiting."""
    return dispatcher.status(db)


@router.put("/settings")
def change_settings(data: DispatchSettings, db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    """Switch automatic dispatch on or off. Written to the audit log."""
    dispatcher.set_enabled(db, data.auto_dispatch, staff)
    result = dispatcher.status(db)
    hub.publish_from_thread("staff", {"type": "dispatch.status", "status": result})
    if data.auto_dispatch:
        rides.dispatch_bell.ring()      # start working through the queue at once
    return result


def get_ride(db: Session, ride_id: int) -> Ride:
    ride = db.get(Ride, ride_id)
    if ride is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resan finns inte.")
    return ride


@router.post("/rides/{ride_id}/assign")
def assign(ride_id: int, data: AssignRide, db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    ride = get_ride(db, ride_id)
    shift = db.get(Shift, data.shift_id)
    if shift is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bilen finns inte bland de inloggade.")
    try:
        rides.offer(db, ride, shift, actor=staff)
    except rides.RideError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
    audit.log(db, staff, "ride.dispatched_manually", "ride", ride.id, car_number=shift.vehicle.car_number)
    db.commit()
    return rides.ride_payload(ride, shift)


@router.post("/rides/{ride_id}/cancel")
def cancel(ride_id: int, data: CancelRide, db: Session = Depends(get_db), staff: User = Depends(require_staff)):
    ride = get_ride(db, ride_id)
    try:
        rides.cancel(db, ride, staff, data.reason or "Avbokad av trafikledningen")
    except rides.RideError as error:
        raise HTTPException(status.HTTP_409_CONFLICT, str(error))
    return rides.ride_payload(ride)


@router.get("/rides/{ride_id}/events")
def events(ride_id: int, db: Session = Depends(get_db), _: User = Depends(require_staff)):
    get_ride(db, ride_id)
    rows = db.scalars(select(RideEvent).where(RideEvent.ride_id == ride_id).order_by(RideEvent.at, RideEvent.id))
    return [{"at": e.at, "kind": e.kind, "shift_id": e.shift_id, "details": e.details} for e in rows]
