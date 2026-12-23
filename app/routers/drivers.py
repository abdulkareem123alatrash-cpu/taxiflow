"""Admin: create, change, activate and deactivate driver accounts."""

from datetime import datetime, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from .. import audit
from ..db import get_db
from ..models import DriverProfile, Role, User
from ..schemas import ActivationChange, DriverCreate, DriverCreated, DriverOut, DriverUpdate
from ..security import hash_password, require_admin, temporary_password

router = APIRouter(prefix="/api/admin/drivers", tags=["Admin: förare"])


def to_out(user: User) -> DriverOut:
    d = user.driver
    return DriverOut(
        id=user.id, full_name=user.full_name, email=user.email, phone=user.phone,
        is_active=user.is_active, driver_number=d.driver_number,
        taxi_license_number=d.taxi_license_number, taxi_license_expires=d.taxi_license_expires,
        license_valid=d.license_valid, approved_at=d.approved_at, created_at=user.created_at,
        last_login_at=user.last_login_at, notes=d.notes,
    )


def get_driver(db: Session, driver_id: int) -> User:
    user = db.get(User, driver_id, options=[joinedload(User.driver)])
    if user is None or user.role != Role.driver:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Föraren finns inte.")
    return user


@router.get("", response_model=list[DriverOut])
def list_drivers(q: str = "", active: bool | None = None, db: Session = Depends(get_db),
                 _: User = Depends(require_admin)):
    query = (select(User).join(DriverProfile, DriverProfile.user_id == User.id)
             .options(joinedload(User.driver)).where(User.role == Role.driver))
    if q:
        like = f"%{q}%"
        query = query.where(or_(User.full_name.ilike(like), User.email.ilike(like),
                                DriverProfile.taxi_license_number.ilike(like)))
    if active is not None:
        query = query.where(User.is_active == active)
    return [to_out(u) for u in db.scalars(query.order_by(DriverProfile.driver_number))]


@router.post("", response_model=DriverCreated, status_code=201)
def create_driver(data: DriverCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    """A new driver starts INACTIVE: activate after checking the taxi licence."""
    password = temporary_password()
    user = User(email=data.email.lower(), full_name=data.full_name, phone=data.phone,
                password_hash=hash_password(password), role=Role.driver,
                is_active=False, must_change_password=True)
    user.driver = DriverProfile(driver_number=data.driver_number,
                                taxi_license_number=data.taxi_license_number.upper(),
                                taxi_license_expires=data.taxi_license_expires, notes=data.notes)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT,
                            "E-post, förarnummer eller legitimationsnummer används redan.")
    audit.log(db, admin, "driver.created", "driver", user.id, driver_number=data.driver_number)
    db.commit()
    return DriverCreated(**to_out(user).model_dump(), temporary_password=password)


@router.get("/{driver_id}", response_model=DriverOut)
def read_driver(driver_id: int, db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return to_out(get_driver(db, driver_id))


@router.patch("/{driver_id}", response_model=DriverOut)
def update_driver(driver_id: int, data: DriverUpdate, db: Session = Depends(get_db),
                  admin: User = Depends(require_admin)):
    user = get_driver(db, driver_id)
    changes = data.model_dump(exclude_unset=True)
    for field in ("full_name", "phone"):
        if field in changes:
            setattr(user, field, changes[field])
    for field in ("taxi_license_number", "taxi_license_expires", "notes"):
        if field in changes:
            setattr(user.driver, field, changes[field])
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Legitimationsnumret används redan.")
    audit.log(db, admin, "driver.updated", "driver", user.id,
              fields=sorted(changes))
    db.commit()
    return to_out(user)


@router.post("/{driver_id}/activate", response_model=DriverOut)
def activate_driver(driver_id: int, data: ActivationChange, db: Session = Depends(get_db),
                    admin: User = Depends(require_admin)):
    user = get_driver(db, driver_id)
    if not user.driver.license_valid:
        raise HTTPException(status.HTTP_400_BAD_REQUEST,
                            "Taxiförarlegitimationen har gått ut. Uppdatera giltighetsdatum först.")
    user.is_active = True
    if user.driver.approved_at is None:
        user.driver.approved_at = datetime.now(timezone.utc)
        user.driver.approved_by_id = admin.id
    audit.log(db, admin, "driver.activated", "driver", user.id, reason=data.reason)
    db.commit()
    return to_out(user)


@router.post("/{driver_id}/deactivate", response_model=DriverOut)
def deactivate_driver(driver_id: int, data: ActivationChange, db: Session = Depends(get_db),
                      admin: User = Depends(require_admin)):
    user = get_driver(db, driver_id)
    user.is_active = False
    audit.log(db, admin, "driver.deactivated", "driver", user.id, reason=data.reason)
    db.commit()
    return to_out(user)


@router.post("/{driver_id}/reset-password", response_model=DriverCreated)
def reset_driver_password(driver_id: int, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    user = get_driver(db, driver_id)
    password = temporary_password()
    user.password_hash = hash_password(password)
    user.must_change_password = True
    audit.log(db, admin, "driver.password_reset", "driver", user.id)
    db.commit()
    return DriverCreated(**to_out(user).model_dump(), temporary_password=password)
