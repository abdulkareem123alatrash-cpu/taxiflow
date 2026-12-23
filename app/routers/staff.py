"""Admin: staff accounts (admins and traffic-control operators), and the audit log."""

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from .. import audit
from ..db import get_db
from ..models import AuditLog, Role, User
from ..schemas import ActivationChange, AuditOut, StaffCreate, StaffCreated, StaffOut
from ..security import hash_password, require_admin, temporary_password

router = APIRouter(prefix="/api/admin", tags=["Admin: personal och logg"])


@router.get("/staff", response_model=list[StaffOut])
def list_staff(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return db.scalars(select(User).where(User.role.in_([Role.admin, Role.operator]))
                      .order_by(User.role, User.full_name)).all()


@router.post("/staff", response_model=StaffCreated, status_code=201)
def create_staff(data: StaffCreate, db: Session = Depends(get_db), admin: User = Depends(require_admin)):
    password = temporary_password()
    user = User(email=data.email.lower(), full_name=data.full_name, phone=data.phone,
                password_hash=hash_password(password), role=data.role,
                is_active=True, must_change_password=True)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "E-postadressen används redan.")
    audit.log(db, admin, "staff.created", "user", user.id, role=data.role.value)
    db.commit()
    return StaffCreated(**StaffOut.model_validate(user).model_dump(), temporary_password=password)


def _set_staff_active(db: Session, admin: User, user_id: int, active: bool, reason: str) -> User:
    user = db.get(User, user_id)
    if user is None or user.role not in (Role.admin, Role.operator):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Kontot finns inte.")
    if not active:
        if user.id == admin.id:
            raise HTTPException(status.HTTP_400_BAD_REQUEST, "Du kan inte stänga av ditt eget konto.")
        if user.role == Role.admin:
            active_admins = db.scalar(select(func.count()).select_from(User)
                                      .where(User.role == Role.admin, User.is_active))
            if active_admins <= 1:
                raise HTTPException(status.HTTP_400_BAD_REQUEST, "Det måste finnas minst en aktiv admin.")
    user.is_active = active
    audit.log(db, admin, "staff.activated" if active else "staff.deactivated", "user", user.id, reason=reason)
    db.commit()
    return user


@router.post("/staff/{user_id}/activate", response_model=StaffOut)
def activate_staff(user_id: int, data: ActivationChange, db: Session = Depends(get_db),
                   admin: User = Depends(require_admin)):
    return _set_staff_active(db, admin, user_id, True, data.reason)


@router.post("/staff/{user_id}/deactivate", response_model=StaffOut)
def deactivate_staff(user_id: int, data: ActivationChange, db: Session = Depends(get_db),
                     admin: User = Depends(require_admin)):
    return _set_staff_active(db, admin, user_id, False, data.reason)


@router.get("/audit", response_model=list[AuditOut])
def audit_log(entity: str | None = None, entity_id: int | None = None, limit: int = 200,
              db: Session = Depends(get_db), _: User = Depends(require_admin)):
    query = select(AuditLog).options(joinedload(AuditLog.actor)).order_by(AuditLog.at.desc(), AuditLog.id.desc())
    if entity:
        query = query.where(AuditLog.entity == entity)
    if entity_id is not None:
        query = query.where(AuditLog.entity_id == entity_id)
    rows = db.scalars(query.limit(min(limit, 1000))).all()
    return [AuditOut(id=r.id, at=r.at, actor_name=r.actor.full_name if r.actor else None,
                     action=r.action, entity=r.entity, entity_id=r.entity_id, details=r.details or {})
            for r in rows]
