"""
The customer side: register, see prices, get a fixed-price quote, book and cancel.

Prices and quotes are open to everyone, so a visitor can see the price
before creating an account. Booking needs a customer account.
"""

from datetime import datetime, timedelta, timezone

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .. import audit, geo, pricing
from ..db import get_db
from ..models import Ride, RideStatus, Role, Tariff, User, VehicleClass
from ..schemas import (CancelRide, CustomerRegister, Place, QuoteOption, QuoteOut, QuoteRequest,
                       RideCreate, RideOut, TariffOut, Token)
from ..security import create_access_token, hash_password, require_roles

router = APIRouter(prefix="/api", tags=["Kund"])
require_customer = require_roles(Role.customer)

MAX_DAYS_AHEAD = 30
CANCELLABLE = {RideStatus.booked, RideStatus.assigned, RideStatus.accepted}


def ride_out(ride: Ride) -> RideOut:
    out = RideOut.model_validate(ride)
    out.vat_ore = pricing.vat_included(ride.price_ore)
    return out


# ---------- Account ----------

@router.post("/customers/register", response_model=Token, status_code=201)
def register(data: CustomerRegister, db: Session = Depends(get_db)):
    email = data.email.lower()
    if db.scalar(select(User).where(func.lower(User.email) == email)):
        raise HTTPException(status.HTTP_409_CONFLICT, "Det finns redan ett konto med den e-postadressen. Logga in i stället.")
    user = User(email=email, full_name=data.full_name, phone=data.phone,
                password_hash=hash_password(data.password), role=Role.customer, is_active=True)
    db.add(user)
    try:
        db.flush()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status.HTTP_409_CONFLICT, "Det finns redan ett konto med den e-postadressen.")
    audit.log(db, user, "customer.registered", "user", user.id)
    db.commit()
    return Token(access_token=create_access_token(user), role=user.role, must_change_password=False)


# ---------- Prices (public) ----------

@router.get("/places", response_model=list[Place])
def places():
    """Popular pickup and drop-off places in Västernorrland."""
    return geo.PLACES


@router.get("/prices", response_model=list[TariffOut])
def prices(db: Session = Depends(get_db)):
    """The full price list with comparison prices – the customer's right to know the price."""
    tariffs = db.scalars(select(Tariff).order_by(Tariff.vehicle_class, Tariff.period)).all()
    out = []
    for t in tariffs:
        item = TariffOut.model_validate(t)
        item.comparison_price_ore = pricing.comparison_price_ore(t)
        out.append(item)
    return out


@router.post("/quotes", response_model=QuoteOut)
def quote(data: QuoteRequest, db: Session = Depends(get_db)):
    """Fixed prices for every vehicle class that fits the number of passengers."""
    for point, label in ((data.pickup, "Upphämtningen"), (data.dropoff, "Resmålet")):
        if not geo.in_service_area(point.lat, point.lon):
            raise HTTPException(status.HTTP_400_BAD_REQUEST, f"{label} ligger utanför vårt område i Västernorrland.")

    now = datetime.now(timezone.utc)
    pickup_at = data.pickup_at or now
    if pickup_at.tzinfo is None:
        pickup_at = pickup_at.replace(tzinfo=pricing.STOCKHOLM)
    if pickup_at < now - timedelta(minutes=2):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Hämtningstiden har redan passerat.")
    if pickup_at > now + timedelta(days=MAX_DAYS_AHEAD):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, f"Du kan boka högst {MAX_DAYS_AHEAD} dagar i förväg.")

    route = geo.route(data.pickup.lat, data.pickup.lon, data.dropoff.lat, data.dropoff.lon)
    if route.distance_m < 200:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Upphämtning och resmål ligger för nära varandra.")

    period = pricing.period_for(pickup_at)
    tariffs = db.scalars(select(Tariff).where(Tariff.period == period)).all()
    if not tariffs:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, "Priserna är inte inlagda än. Försök igen senare.")

    options, expires = [], None
    for tariff in sorted(tariffs, key=lambda t: list(VehicleClass).index(t.vehicle_class)):
        if data.passengers > pricing.MAX_PASSENGERS[tariff.vehicle_class]:
            continue
        price = pricing.price_ore(tariff, route.distance_m, route.duration_s)
        token, expires = pricing.sign_quote({
            "pickup": data.pickup.model_dump(), "dropoff": data.dropoff.model_dump(),
            "pickup_at": pickup_at.isoformat(), "asap": data.pickup_at is None,
            "passengers": data.passengers, "vehicle_class": tariff.vehicle_class.value,
            "price_ore": price, "distance_m": route.distance_m, "duration_s": route.duration_s,
            "tariff": pricing.tariff_snapshot(tariff),
        })
        options.append(QuoteOption(vehicle_class=tariff.vehicle_class, price_ore=price,
                                   comparison_price_ore=pricing.comparison_price_ore(tariff), quote_token=token))
    if not options:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Ingen biltyp tar så många passagerare. Boka flera bilar.")

    return QuoteOut(distance_m=route.distance_m, duration_s=route.duration_s, route_source=route.source,
                    period=period, pickup_at=pickup_at, expires_at=expires, options=options)


# ---------- Bookings (customer account) ----------

@router.post("/rides", response_model=RideOut, status_code=201)
def book(data: RideCreate, db: Session = Depends(get_db), customer: User = Depends(require_customer)):
    try:
        q = pricing.read_quote(data.quote_token)
    except ValueError as error:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(error))

    pickup_at = datetime.fromisoformat(q["pickup_at"])
    now = datetime.now(timezone.utc)
    if q["asap"]:
        pickup_at = now                               # "as soon as possible" means now
    elif pickup_at < now:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Hämtningstiden har passerat. Hämta ett nytt pris.")

    ride = Ride(customer_id=customer.id, status=RideStatus.booked,
                pickup_address=q["pickup"]["address"], pickup_lat=q["pickup"]["lat"], pickup_lon=q["pickup"]["lon"],
                dropoff_address=q["dropoff"]["address"], dropoff_lat=q["dropoff"]["lat"], dropoff_lon=q["dropoff"]["lon"],
                pickup_at=pickup_at, is_prebooked=not q["asap"], passengers=q["passengers"],
                vehicle_class=VehicleClass(q["vehicle_class"]), note_to_driver=data.note_to_driver.strip(),
                price_ore=q["price_ore"], distance_m=q["distance_m"], duration_s=q["duration_s"],
                tariff_snapshot=q["tariff"])
    db.add(ride)
    db.flush()
    audit.log(db, customer, "ride.booked", "ride", ride.id, price_ore=ride.price_ore,
              vehicle_class=ride.vehicle_class.value)
    db.commit()
    return ride_out(ride)


@router.get("/rides/mine", response_model=list[RideOut])
def my_rides(db: Session = Depends(get_db), customer: User = Depends(require_customer)):
    rides = db.scalars(select(Ride).where(Ride.customer_id == customer.id)
                       .order_by(Ride.pickup_at.desc()).limit(50)).all()
    return [ride_out(r) for r in rides]


@router.post("/rides/{ride_id}/cancel", response_model=RideOut)
def cancel(ride_id: int, data: CancelRide, db: Session = Depends(get_db), customer: User = Depends(require_customer)):
    ride = db.get(Ride, ride_id)
    # Another customer's ride looks exactly like a ride that does not exist
    if ride is None or ride.customer_id != customer.id:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Resan finns inte.")
    if ride.status not in CANCELLABLE:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "Resan kan inte avbokas längre.")
    ride.status = RideStatus.cancelled
    ride.cancelled_at = datetime.now(timezone.utc)
    ride.cancel_reason = data.reason or "Avbokad av kunden"
    audit.log(db, customer, "ride.cancelled", "ride", ride.id, reason=ride.cancel_reason)
    db.commit()
    return ride_out(ride)
