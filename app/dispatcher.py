"""
Automatic dispatch: which car gets which ride.

Every couple of seconds (and at once when something changes) the dispatcher
looks at the rides waiting for a car and offers each one to the best free car.
The driver then has 30 seconds to accept; if they decline or don't answer, the
ride comes back here and goes to the next car.

How the best car is chosen
--------------------------
1. Only cars that can take the ride: on a shift, free, the right class, enough
   seats, a driver whose licence is still valid, and a GPS position from the
   last two minutes (a car we can't see can't be sent).
2. Not a car that turned this ride down in the last five minutes.
3. The car that reaches the customer first wins (estimated driving time).
4. Fairness: a car that has waited long for a ride counts as a little closer,
   20 seconds for each minute it has been free, at most 5 minutes. A car
   standing at the rank for half an hour beats one that just finished a ride
   a minute nearer, but never one that is much nearer.
5. No car more than 40 minutes away is offered – the customer would rather
   wait for a nearer car to become free.

Each car gets at most one offer per round, and the earliest rides go first:
rides booked for later are dispatched 15 minutes before their pickup time.
Every offer is saved with its reasons (driving time, waiting bonus, how many
cars were considered), so traffic control can always see why a car got a ride.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta

from sqlalchemy import select
from sqlalchemy.orm import Session, joinedload

from . import audit, geo, rides
from .config import get_settings
from .models import Ride, RideEvent, RideStatus, Shift, ShiftStatus, SystemSetting, User

POSITION_MAX_AGE_S = 120       # older positions are too uncertain
REFUSAL_MEMORY_S = 5 * 60      # don't offer a ride again to a car that just said no
PREBOOK_LEAD_S = 15 * 60       # dispatch rides booked for later this long before pickup
MAX_PICKUP_S = 40 * 60         # never send a car further away than this
IDLE_BONUS_PER_MIN_S = 20      # fairness: every minute free counts as 20 s nearer …
IDLE_BONUS_MAX_S = 5 * 60      # … up to 5 minutes

SETTING_KEY = "auto_dispatch"
FALLBACK_KEY = "dispatch_fallback"
FAILURES_FOR_FALLBACK = 3      # this many failed rounds in a row → fallback mode
HEARTBEAT_MAX_S = 30           # no round at all for this long → fallback mode


class Health:
    """How the dispatcher is doing, kept in memory by the server process.

    Every round reports ok or failed. Three failures in a row, or no round for
    30 seconds (the background job hung or died), switch the system to fallback
    mode: automatic dispatch stops and traffic control sends rides by hand."""

    def __init__(self) -> None:
        self.reset()

    def reset(self) -> None:
        self.last_round_at: datetime | None = None
        self.last_ok_at: datetime | None = None
        self.last_error: str | None = None
        self.failures = 0
        self.simulate_failure = False     # set by "Testa reservläget" in traffic control

    def ok(self, at: datetime) -> None:
        self.last_round_at = self.last_ok_at = at
        self.failures = 0
        self.last_error = None

    def failed(self, at: datetime, error: Exception) -> None:
        self.last_round_at = at
        self.failures += 1
        self.last_error = f"{type(error).__name__}: {error}"[:200]


health = Health()


# ---------- On or off ----------

def switched_on(db: Session) -> bool:
    """Has traffic control left automatic dispatch on?"""
    setting = db.get(SystemSetting, SETTING_KEY)
    if setting is None:
        return get_settings().auto_dispatch
    return bool(setting.value.get("on"))


def fallback(db: Session) -> dict | None:
    """The fallback state ({"since", "reason"}) when the system has switched to manual by itself."""
    setting = db.get(SystemSetting, FALLBACK_KEY)
    return setting.value if setting is not None and setting.value.get("active") else None


def is_enabled(db: Session) -> bool:
    """Should the dispatcher work: switched on and not in fallback mode."""
    return switched_on(db) and fallback(db) is None


def _put(db: Session, key: str, value: dict, actor: User | None) -> None:
    setting = db.get(SystemSetting, key)
    if setting is None:
        setting = SystemSetting(key=key, value={})
        db.add(setting)
    setting.value = value
    setting.updated_by = actor.id if actor else None


def set_enabled(db: Session, on: bool, actor: User) -> None:
    """Switch automatic dispatch on or off. Switching it on also ends fallback mode:
    a person has looked at the problem and chosen to try the automation again."""
    before = switched_on(db)
    was_fallback = fallback(db)
    _put(db, SETTING_KEY, {"on": on}, actor)
    if was_fallback:           # a person has taken over: fallback mode ends either way
        _put(db, FALLBACK_KEY, {"active": False}, actor)
        health.reset()
    if on and was_fallback:
        audit.log(db, actor, "dispatch.resumed", "setting", None, fallback_reason=was_fallback.get("reason"))
    else:
        audit.log(db, actor, "dispatch.auto_on" if on else "dispatch.auto_off", "setting", None, before=before)
    db.commit()


def enter_fallback(db: Session, reason: str, at: datetime | None = None) -> bool:
    """Stop automatic dispatch because it is not working. Returns True if this started fallback mode."""
    if fallback(db) is not None or not switched_on(db):
        return False          # already in fallback, or switched off by a person: nothing to take over
    at = at or rides.now()
    _put(db, FALLBACK_KEY, {"active": True, "since": at.isoformat(), "reason": reason}, None)
    audit.log(db, None, "dispatch.fallback_on", "setting", None, reason=reason)
    db.commit()
    return True


# ---------- Choosing ----------

@dataclass
class Choice:
    shift: Shift
    eta_s: int
    idle_bonus_s: int

    @property
    def score(self) -> int:
        return self.eta_s - self.idle_bonus_s


def due_rides(db: Session, at: datetime) -> list[Ride]:
    """Rides waiting for a car whose time has come, the earliest pickup first."""
    return list(db.scalars(
        select(Ride).where(Ride.status == RideStatus.booked,
                           Ride.pickup_at <= at + timedelta(seconds=PREBOOK_LEAD_S))
        .order_by(Ride.pickup_at, Ride.id)).all())


def free_cars(db: Session, at: datetime) -> list[Shift]:
    """Cars on a shift that are free and whose position we know."""
    shifts = db.scalars(
        select(Shift).options(joinedload(Shift.vehicle), joinedload(Shift.driver).joinedload(User.driver))
        .where(Shift.ended_at.is_(None), Shift.status == ShiftStatus.available,
               Shift.lat.is_not(None))).unique().all()
    fresh = at - timedelta(seconds=POSITION_MAX_AGE_S)
    return [s for s in shifts
            if rides.aware(s.position_at) and rides.aware(s.position_at) >= fresh
            and s.driver.is_active and s.driver.driver is not None and s.driver.driver.license_valid]


def refused_by(db: Session, ride: Ride, at: datetime) -> set[int]:
    """Shifts that declined this ride, or let the offer run out, in the last few minutes."""
    since = at - timedelta(seconds=REFUSAL_MEMORY_S)
    return set(db.scalars(select(RideEvent.shift_id).where(
        RideEvent.ride_id == ride.id, RideEvent.kind.in_(["declined", "offer_expired"]),
        RideEvent.at >= since, RideEvent.shift_id.is_not(None))).all())


def can_take(ride: Ride, shift: Shift) -> bool:
    vehicle = shift.vehicle
    return vehicle.vehicle_class in rides.COMPATIBLE[ride.vehicle_class] and vehicle.seats >= ride.passengers


def idle_bonus(shift: Shift, at: datetime) -> int:
    idle_s = max(0.0, (at - rides.aware(shift.status_since)).total_seconds())
    return min(IDLE_BONUS_MAX_S, int(idle_s / 60 * IDLE_BONUS_PER_MIN_S))


def best_car(ride: Ride, cars: list[Shift], refused: set[int], at: datetime) -> tuple[Choice | None, int]:
    """The best car for a ride, and how many cars could have taken it."""
    choices = []
    for shift in cars:
        if shift.id in refused or not can_take(ride, shift):
            continue
        eta = geo.estimate_route(shift.lat, shift.lon, ride.pickup_lat, ride.pickup_lon).duration_s
        if eta > MAX_PICKUP_S:
            continue
        choices.append(Choice(shift, eta, idle_bonus(shift, at)))
    if not choices:
        return None, 0
    # Lowest score wins; on a tie the car that has been free longest, then the lowest shift id
    choices.sort(key=lambda c: (c.score, rides.aware(c.shift.status_since), c.shift.id))
    return choices[0], len(choices)


# ---------- One round ----------

def run_once(db: Session, at: datetime | None = None) -> list[tuple[int, int]]:
    """Offer every due ride to the best free car. Returns (ride id, shift id) pairs."""
    if not is_enabled(db):
        return []
    if health.simulate_failure:
        raise RuntimeError("Simulerat fel (Testa reservläget)")
    at = at or rides.now()
    cars = free_cars(db, at)
    if not cars:
        return []

    offered = []
    for ride in due_rides(db, at):
        if not cars:
            break
        choice, considered = best_car(ride, cars, refused_by(db, ride, at), at)
        if choice is None:
            continue
        # Lock the ride and the car so a customer cancelling, or traffic control
        # sending the ride by hand at the same moment, can't collide with us
        locked_ride = db.scalar(select(Ride).where(Ride.id == ride.id, Ride.status == RideStatus.booked)
                                .with_for_update(skip_locked=True))
        locked_shift = db.scalar(select(Shift).where(Shift.id == choice.shift.id,
                                                     Shift.status == ShiftStatus.available,
                                                     Shift.ended_at.is_(None))
                                 .with_for_update(skip_locked=True))
        if locked_ride is None or locked_shift is None:
            db.rollback()
            continue
        try:
            rides.offer(db, locked_ride, locked_shift,
                        details={"auto": True, "eta_s": choice.eta_s, "idle_bonus_s": choice.idle_bonus_s,
                                 "cars_considered": considered})
        except rides.RideError:
            db.rollback()
            continue
        cars.remove(choice.shift)        # one offer per car per round
        offered.append((ride.id, choice.shift.id))
    return offered


def status(db: Session) -> dict:
    """What traffic control sees: is it on, how many cars are free, how many rides wait."""
    at = rides.now()
    waiting = db.scalars(select(Ride).where(Ride.status == RideStatus.booked)).all()
    due = [r for r in waiting if rides.aware(r.pickup_at) <= at + timedelta(seconds=PREBOOK_LEAD_S)]
    oldest = min((rides.aware(r.pickup_at) for r in due), default=None)
    fb = fallback(db)
    on = switched_on(db)
    last = health.last_round_at
    return {
        "mode": "fallback" if fb else "auto" if on else "manual",
        "fallback_since": fb.get("since") if fb else None,
        "fallback_reason": fb.get("reason") if fb else None,
        "last_round_s": int((at - last).total_seconds()) if last else None,
        "failures": health.failures,
        "auto_dispatch": on and fb is None,
        "free_cars": len(free_cars(db, at)),
        "waiting_rides": len(due),
        "prebooked_later": len(waiting) - len(due),
        "longest_wait_s": int((at - oldest).total_seconds()) if oldest and oldest <= at else 0,
    }
