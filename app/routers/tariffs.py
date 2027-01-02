"""Admin: the price list, and the list of bookings."""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .. import audit, pricing
from ..db import get_db
from ..models import Ride, RideStatus, Tariff, User
from ..schemas import AdminRideOut, RideOut, TariffOut, TariffUpdate
from ..security import require_admin, require_staff

router = APIRouter(prefix="/api/admin", tags=["Admin: priser och bokningar"])


def tariff_out(t: Tariff) -> TariffOut:
    out = TariffOut.model_validate(t)
    out.comparison_price_ore = pricing.comparison_price_ore(t)
    return out


@router.get("/tariffs", response_model=list[TariffOut])
def list_tariffs(db: Session = Depends(get_db), _: User = Depends(require_admin)):
    return [tariff_out(t) for t in db.scalars(select(Tariff).order_by(Tariff.vehicle_class, Tariff.period))]


@router.put("/tariffs/{tariff_id}", response_model=TariffOut)
def update_tariff(tariff_id: int, data: TariffUpdate, db: Session = Depends(get_db),
                  admin: User = Depends(require_admin)):
    tariff = db.get(Tariff, tariff_id)
    if tariff is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Taxan finns inte.")
    before = pricing.tariff_snapshot(tariff)
    for field, value in data.model_dump().items():
        setattr(tariff, field, value)
    # Price changes are logged with old and new values
    audit.log(db, admin, "tariff.updated", "tariff", tariff.id, vehicle_class=tariff.vehicle_class.value,
              before=before, after=pricing.tariff_snapshot(tariff))
    db.commit()
    return tariff_out(tariff)


@router.get("/rides", response_model=list[AdminRideOut])
def list_rides(status_filter: RideStatus | None = None, days: int = 7,
               db: Session = Depends(get_db), _: User = Depends(require_staff)):
    since = datetime.now(timezone.utc) - timedelta(days=max(1, min(days, 90)))
    query = (select(Ride).options(joinedload(Ride.customer), joinedload(Ride.vehicle))
             .where(Ride.created_at >= since).order_by(Ride.pickup_at.desc()).limit(500))
    if status_filter:
        query = query.where(Ride.status == status_filter)
    out = []
    for ride in db.scalars(query):
        base = RideOut.model_validate(ride).model_dump()
        out.append(AdminRideOut(**base, customer_name=ride.customer.full_name,
                                customer_phone=ride.customer.phone,
                                car_number=ride.vehicle.car_number if ride.vehicle else None,
                                gps_suspect=bool(ride.gps_suspect), gps_note=ride.gps_note,
                                distance_source=ride.distance_source))
        out[-1].vat_ore = pricing.vat_included(ride.price_ore)
    return out
