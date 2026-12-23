"""Admin: the taxi cars."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit
from ..db import get_db
from ..models import User, Vehicle
from ..schemas import ActivationChange, VehicleCreate, VehicleOut, VehicleUpdate
from ..security import require_admin, require_staff

router = APIRouter(prefix="/api/admin/vehicles", tags=["Admin: bilar"])


def get_vehicle(db: Session, vehicle_id: int) -> Vehicle:
    vehicle = db.get(Vehicle, vehicle_id)
    if vehicle is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Bilen finns inte.")
    return vehicle


@router.get("", response_model=list[VehicleOut])
def list_vehicles(active: bool | None = None, db: Session = Depends(get_db), _: User = Depends(require_staff)):
    query = select(Vehicle).order_by(Vehicle.car_number)
    if active is not None:
        query = query.where(Vehicle.is_active == active)
    return db.scalars(query).all()


@router.post("", response_model=VehicleOut, status_code=201)
def create_vehicle(data: VehicleCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    vehicle = Vehicle(**data.model_dump())
    db.add(vehicle)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Bilnumret eller registreringsnumret används redan.")
    audit.log(db, admin, "vehicle.created", "vehicle", vehicle.id, registration=vehicle.registration)
    db.commit()
    return vehicle


@router.patch("/{vehicle_id}", response_model=VehicleOut)
def update_vehicle(vehicle_id: int, data: VehicleUpdate, db: Session = Depends(get_db),
                   admin: User = Depends(require_admin)):
    vehicle = get_vehicle(db, vehicle_id)
    changes = data.model_dump(exclude_unset=True)
    for field, value in changes.items():
        setattr(vehicle, field, value)
    audit.log(db, admin, "vehicle.updated", "vehicle", vehicle.id, fields=sorted(changes))
    db.commit()
    return vehicle


@router.post("/{vehicle_id}/activate", response_model=VehicleOut)
def activate_vehicle(vehicle_id: int, data: ActivationChange, db: Session = Depends(get_db),
                     admin: User = Depends(require_admin)):
    vehicle = get_vehicle(db, vehicle_id)
    vehicle.is_active = True
    audit.log(db, admin, "vehicle.activated", "vehicle", vehicle.id, reason=data.reason)
    db.commit()
    return vehicle


@router.post("/{vehicle_id}/deactivate", response_model=VehicleOut)
def deactivate_vehicle(vehicle_id: int, data: ActivationChange, db: Session = Depends(get_db),
                       admin: User = Depends(require_admin)):
    vehicle = get_vehicle(db, vehicle_id)
    vehicle.is_active = False
    audit.log(db, admin, "vehicle.deactivated", "vehicle", vehicle.id, reason=data.reason)
    db.commit()
    return vehicle
