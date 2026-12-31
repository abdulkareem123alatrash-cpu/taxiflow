"""
Statistics for the taxi company: how many rides, how much money, how long
customers wait for a car, how well the automatic dispatch works, and which
cars and places are busiest. Admins only.

Days and hours are counted in Swedish time. Money is in öre, including VAT.
"""

from collections import Counter, defaultdict
from datetime import datetime, timedelta
from statistics import median

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from .. import pricing, rides
from ..db import get_db
from ..models import Ride, RideEvent, RideStatus, Shift, User
from ..pricing import STOCKHOLM
from ..security import require_admin

router = APIRouter(prefix="/api/admin/stats", tags=["Statistik"])

PERIODS = {1: "Idag", 7: "Senaste 7 dagarna", 30: "Senaste 30 dagarna"}


def percentile(values: list[float], share: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    return ordered[min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))]


@router.get("")
def statistics(days: int = Query(7), db: Session = Depends(get_db), _: User = Depends(require_admin)):
    if days not in PERIODS:
        raise HTTPException(422, "Välj 1, 7 eller 30 dagar.")
    now_local = rides.now().astimezone(STOCKHOLM)
    first_day = now_local.date() - timedelta(days=days - 1)
    since = datetime.combine(first_day, datetime.min.time(), tzinfo=STOCKHOLM)

    booked = db.scalars(select(Ride).options(joinedload(Ride.vehicle))
                        .where(Ride.created_at >= since)).unique().all()
    completed = [r for r in booked if r.status == RideStatus.completed]

    # How long customers waited for a car to say yes (rides for "now" only)
    waits = [(rides.aware(r.accepted_at) - rides.aware(r.created_at)).total_seconds()
             for r in booked if r.accepted_at and not r.is_prebooked]

    # Offers: automatic or by hand, and how many drivers said yes
    ids = [r.id for r in booked]
    events = db.scalars(select(RideEvent).where(RideEvent.ride_id.in_(ids),
                                                RideEvent.kind.in_(["offered", "accepted"]))).all() if ids else []
    offers = [e for e in events if e.kind == "offered"]
    auto_offers = sum(1 for e in offers if not (e.details or {}).get("manual"))
    accepted_shifts = Counter(e.shift_id for e in events if e.kind == "accepted")

    # Per day and per hour of the day
    per_day = {first_day + timedelta(days=i): {"rides": 0, "revenue_ore": 0} for i in range(days)}
    for ride in completed:
        day = rides.aware(ride.created_at).astimezone(STOCKHOLM).date()
        if day in per_day:
            per_day[day]["rides"] += 1
            per_day[day]["revenue_ore"] += ride.price_ore
    per_hour = [0] * 24
    for ride in booked:
        per_hour[rides.aware(ride.created_at).astimezone(STOCKHOLM).hour] += 1

    # Cars: rides, money, and how often the driver said yes to an offer
    cars: dict[int, dict] = defaultdict(lambda: {"rides": 0, "revenue_ore": 0, "offers": 0, "accepted": 0})
    numbers: dict[int, int] = {}
    for ride in completed:
        if ride.vehicle:
            numbers[ride.vehicle_id] = ride.vehicle.car_number
            cars[ride.vehicle_id]["rides"] += 1
            cars[ride.vehicle_id]["revenue_ore"] += ride.price_ore
    by_shift_vehicle = {}
    if offers:
        shift_ids = {e.shift_id for e in offers if e.shift_id}
        for shift in db.scalars(select(Shift).options(joinedload(Shift.vehicle)).where(Shift.id.in_(shift_ids))).unique():
            by_shift_vehicle[shift.id] = shift.vehicle
    for event in offers:
        vehicle = by_shift_vehicle.get(event.shift_id)
        if vehicle:
            numbers[vehicle.id] = vehicle.car_number
            cars[vehicle.id]["offers"] += 1
    for shift_id, count in accepted_shifts.items():
        vehicle = by_shift_vehicle.get(shift_id)
        if vehicle:
            cars[vehicle.id]["accepted"] += count
    car_rows = sorted(({"car_number": numbers[vid], **row,
                        "acceptance": round(row["accepted"] / row["offers"], 2) if row["offers"] else None}
                       for vid, row in cars.items()), key=lambda r: (-r["rides"], r["car_number"]))

    places = Counter(r.pickup_address.split(",")[0].replace("Nära ", "") for r in booked)
    revenue = sum(r.price_ore for r in completed)
    distances = [(r.actual_distance_m or r.distance_m) for r in completed]

    return {
        "days": days, "label": PERIODS[days], "from": first_day, "to": now_local.date(),
        "booked": len(booked),
        "completed": len(completed),
        "cancelled": sum(1 for r in booked if r.status == RideStatus.cancelled),
        "no_show": sum(1 for r in booked if r.status == RideStatus.no_show),
        "revenue_ore": revenue,
        "vat_ore": sum(pricing.vat_included(r.price_ore) for r in completed),
        "average_price_ore": round(revenue / len(completed)) if completed else None,
        "average_distance_m": round(sum(distances) / len(distances)) if distances else None,
        "wait_median_s": round(median(waits)) if waits else None,
        "wait_p90_s": round(percentile(waits, 0.9)) if waits else None,
        "offers": len(offers),
        "auto_share": round(auto_offers / len(offers), 2) if offers else None,
        "acceptance": round(sum(accepted_shifts.values()) / len(offers), 2) if offers else None,
        "per_day": [{"date": d, **v} for d, v in per_day.items()],
        "per_hour": per_hour,
        "cars": car_rows,
        "places": [{"place": p, "rides": n} for p, n in places.most_common(8)],
    }
