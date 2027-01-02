"""
Monitoring: the background round, alarms and fallback mode.

Every round of the background job (every 3 seconds, or at once when something
changes) does three things:

1. gives back offers nobody answered,
2. runs the automatic dispatcher – and notes whether it worked,
3. looks for problems and raises, updates or resolves alarms.

Alarms
------
  ride_waiting      a customer has waited 5 min for a car (critical at 10 min);
                    a ride booked for later has no car 10 min before pickup (critical at 5)
  many_declines     three cars have said no to the same ride
  car_lost_contact  a car on a shift has sent no position for 2 minutes
                    (critical when it has a customer)
  ride_slow         a car has not reached its customer 20 min after accepting,
                    or a trip takes much longer than planned
  no_free_cars      a ride has waited 2 minutes and no car is free
  gps_spoofing      GPS Guard says a car's GPS looks spoofed (critical with a customer)
  dispatch_fallback automatic dispatch stopped working and the system switched
                    to manual dispatch by itself

Fallback mode
-------------
If the dispatcher fails three rounds in a row, or no round has run for 30 seconds
(the background job hung), the system stops automatic dispatch, raises a critical
alarm and traffic control sends rides by hand. It does not switch back by itself:
a person decides when to trust the automation again (*Återgå till automatik*).
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, joinedload

from . import dispatcher, gps_guard, rides
from .models import Alarm, AlarmSeverity, Ride, RideEvent, RideStatus, Shift, ShiftStatus, User
from .realtime import hub

WAIT_WARNING_S = 5 * 60
WAIT_CRITICAL_S = 10 * 60
PREBOOK_WARNING_S = 10 * 60      # minutes before pickup with no car
PREBOOK_CRITICAL_S = 5 * 60
LOST_CONTACT_S = 120
DECLINES_WARNING = 3
SLOW_PICKUP_S = 20 * 60
SLOW_TRIP_EXTRA_S = 15 * 60      # a trip may take twice the planned time plus this
NO_CARS_AFTER_S = 2 * 60

WARNING, CRITICAL = AlarmSeverity.warning, AlarmSeverity.critical


@dataclass
class Problem:
    key: str
    kind: str
    severity: AlarmSeverity
    message: str
    ride_id: int | None = None
    shift_id: int | None = None
    details: dict = field(default_factory=dict)


def minutes(seconds: float) -> str:
    """7 min, 1 h 5 min, 24 h – long times in hours, so 1461 min reads as 24 h."""
    m = max(0, round(seconds / 60))
    if m == 0:
        return "under 1 min"
    if m < 60:
        return f"{m} min"
    hours, rest = divmod(m, 60)
    return f"{hours} h" if rest == 0 or hours >= 10 else f"{hours} h {rest} min"


def place(address: str) -> str:
    return address.split(",")[0]


# ---------- Finding problems ----------

def find_problems(db: Session, at: datetime) -> list[Problem]:
    problems: list[Problem] = []

    fb = dispatcher.fallback(db)
    if fb:
        problems.append(Problem("dispatch_fallback", "dispatch_fallback", CRITICAL,
                                "Reservläge: den automatiska utdelningen fungerar inte. "
                                "Skicka bokningarna till bilarna för hand.", details={"reason": fb.get("reason")}))

    waiting = db.scalars(select(Ride).where(Ride.status.in_([RideStatus.booked, RideStatus.assigned]))).all()
    for ride in waiting:
        start = place(ride.pickup_address)
        if ride.is_prebooked:
            left = (rides.aware(ride.pickup_at) - at).total_seconds()
            if left <= PREBOOK_WARNING_S:
                when = f"om {minutes(left)}" if left > 0 else f"för {minutes(-left)} sedan"
                problems.append(Problem(
                    f"ride_waiting:{ride.id}", "ride_waiting", CRITICAL if left <= PREBOOK_CRITICAL_S else WARNING,
                    f"Förbokad resa {ride.id} från {start} ska hämtas {when} men har ingen bil.",
                    ride_id=ride.id, details={"seconds_to_pickup": int(left)}))
        else:
            waited = (at - rides.aware(ride.created_at)).total_seconds()
            if waited >= WAIT_WARNING_S:
                problems.append(Problem(
                    f"ride_waiting:{ride.id}", "ride_waiting", CRITICAL if waited >= WAIT_CRITICAL_S else WARNING,
                    f"Resa {ride.id} från {start} har väntat {minutes(waited)} på bil.",
                    ride_id=ride.id, details={"waited_s": int(waited)}))

    if waiting:
        refusals = dict(db.execute(
            select(RideEvent.ride_id, func.count()).where(
                RideEvent.ride_id.in_([r.id for r in waiting]),
                RideEvent.kind.in_(["declined", "offer_expired"])).group_by(RideEvent.ride_id)).all())
        for ride in waiting:
            count = refusals.get(ride.id, 0)
            if count >= DECLINES_WARNING:
                problems.append(Problem(
                    f"many_declines:{ride.id}", "many_declines", WARNING,
                    f"Resa {ride.id} från {place(ride.pickup_address)} har nekats eller lämnats obesvarad "
                    f"av {count} bilar. Ring kunden eller skicka den för hand.",
                    ride_id=ride.id, details={"refusals": count}))

    shifts = db.scalars(select(Shift).options(joinedload(Shift.vehicle), joinedload(Shift.driver))
                        .where(Shift.ended_at.is_(None))).unique().all()
    active = {r.shift_id: r for r in db.scalars(select(Ride).where(Ride.status.in_(rides.ACTIVE))).all()}
    for shift in shifts:
        if shift.status == ShiftStatus.on_break:
            continue
        seen = rides.aware(shift.position_at) or rides.aware(shift.started_at)
        silent = (at - seen).total_seconds()
        if silent >= LOST_CONTACT_S:
            ride = active.get(shift.id)
            who = f"Bil {shift.vehicle.car_number} ({shift.driver.full_name.split()[0]})"
            extra = f" Den kör resa {ride.id}." if ride else ""
            problems.append(Problem(
                f"car_lost_contact:{shift.id}", "car_lost_contact", CRITICAL if ride else WARNING,
                f"{who} har inte skickat sin position på {minutes(silent)}.{extra}",
                ride_id=ride.id if ride else None, shift_id=shift.id, details={"silent_s": int(silent)}))

    for ride in active.values():
        car = f"Bil {ride.vehicle.car_number}" if ride.vehicle else "Bilen"
        if ride.status == RideStatus.accepted and ride.accepted_at:
            took = (at - rides.aware(ride.accepted_at)).total_seconds()
            if took >= SLOW_PICKUP_S:
                problems.append(Problem(
                    f"ride_slow:{ride.id}", "ride_slow", WARNING,
                    f"{car} har inte kommit fram till kunden vid {place(ride.pickup_address)} "
                    f"på {minutes(took)} (resa {ride.id}).", ride_id=ride.id, shift_id=ride.shift_id))
        elif ride.status == RideStatus.on_trip and ride.started_at:
            took = (at - rides.aware(ride.started_at)).total_seconds()
            if took >= 2 * ride.duration_s + SLOW_TRIP_EXTRA_S:
                problems.append(Problem(
                    f"ride_slow:{ride.id}", "ride_slow", WARNING,
                    f"Resa {ride.id} med {car.lower() if car == 'Bilen' else car} har pågått {minutes(took)}, "
                    f"planerat {minutes(ride.duration_s)}.", ride_id=ride.id, shift_id=ride.shift_id))

    # Only once a ride has waited a little: every car being busy for a moment is normal
    flags = gps_guard.guard.recent_flags(db, at)
    open_shifts = {s.id: s for s in shifts}
    for shift_id, flag in flags.items():
        shift = open_shifts.get(shift_id)
        if shift is None:
            continue
        ride = active.get(shift_id)
        who = f"Bil {shift.vehicle.car_number} ({shift.driver.full_name.split()[0]})"
        by = " (maskininlärning)" if flag.source == "modell" else ""
        problems.append(Problem(
            f"gps_spoofing:{shift_id}", "gps_spoofing", CRITICAL if ride else WARNING,
            f"{who}: GPS ser förfalskad ut{by} – {flag.reason}.",
            ride_id=ride.id if ride else None, shift_id=shift_id,
            details={"source": flag.source, "score": flag.score, "rules": flag.rules}))

    due = [r for r in waiting if r.status == RideStatus.booked and (
        rides.aware(r.pickup_at) <= at + timedelta(seconds=dispatcher.PREBOOK_LEAD_S) if r.is_prebooked
        else (at - rides.aware(r.created_at)).total_seconds() >= NO_CARS_AFTER_S)]
    if due and not dispatcher.free_cars(db, at):
        problems.append(Problem("no_free_cars", "no_free_cars", WARNING,
                                f"{len(due)} {'resa väntar' if len(due) == 1 else 'resor väntar'} "
                                "och ingen bil är ledig.", details={"waiting": len(due)}))
    return problems


# ---------- Raising, updating and resolving alarms ----------

def alarm_payload(alarm: Alarm) -> dict:
    return {"id": alarm.id, "key": alarm.key, "kind": alarm.kind, "severity": alarm.severity.value,
            "message": alarm.message, "ride_id": alarm.ride_id, "shift_id": alarm.shift_id,
            "details": alarm.details, "raised_at": alarm.raised_at, "updated_at": alarm.updated_at,
            "acknowledged_at": alarm.acknowledged_at, "resolved_at": alarm.resolved_at}


def open_alarms(db: Session) -> list[Alarm]:
    alarms = db.scalars(select(Alarm).where(Alarm.resolved_at.is_(None)).order_by(Alarm.raised_at)).all()
    return sorted(alarms, key=lambda a: a.severity != CRITICAL)     # critical first, then oldest first


def evaluate(db: Session, at: datetime | None = None) -> dict:
    """Bring the alarms in line with the problems found right now."""
    at = at or rides.now()
    found = {p.key: p for p in find_problems(db, at)}
    current = {a.key: a for a in open_alarms(db)}
    events = []
    for key, problem in found.items():
        alarm = current.get(key)
        if alarm is None:
            alarm = Alarm(key=key, kind=problem.kind, severity=problem.severity, message=problem.message,
                          ride_id=problem.ride_id, shift_id=problem.shift_id, details=problem.details,
                          raised_at=at, updated_at=at)
            db.add(alarm)
            events.append(("alarm.raised", alarm))
        elif alarm.message != problem.message or alarm.severity != problem.severity:
            if problem.severity == CRITICAL and alarm.severity == WARNING:
                alarm.acknowledged_at = alarm.acknowledged_by = None    # it got worse: alert again
            alarm.severity, alarm.message, alarm.details = problem.severity, problem.message, problem.details
            alarm.updated_at = at
            events.append(("alarm.updated", alarm))
    for key, alarm in current.items():
        if key not in found:
            alarm.resolved_at = alarm.updated_at = at
            events.append(("alarm.resolved", alarm))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()          # another round raised the same alarm a moment ago
        return {"raised": 0, "updated": 0, "resolved": 0}
    for kind, alarm in events:
        hub.publish_from_thread("staff", {"type": kind, "alarm": alarm_payload(alarm)})
    return {k: sum(1 for kind, _ in events if kind == f"alarm.{k}") for k in ("raised", "updated", "resolved")}


def acknowledge(db: Session, alarm: Alarm, user: User) -> None:
    alarm.acknowledged_at = rides.now()
    alarm.acknowledged_by = user.id
    db.commit()
    hub.publish_from_thread("staff", {"type": "alarm.updated", "alarm": alarm_payload(alarm)})


# ---------- The background round and the watchdog ----------

def publish_status(db: Session) -> None:
    hub.publish_from_thread("staff", {"type": "dispatch.status", "status": dispatcher.status(db)})


def run_round(db: Session, at: datetime | None = None) -> None:
    """One round of the background job."""
    at = at or rides.now()
    rides.expire_offers(db)
    try:
        gps_guard.guard.run(db, at)            # is any car's GPS spoofed? (flags feed the alarms below)
    except Exception:  # noqa: BLE001
        db.rollback()
    try:
        dispatcher.run_once(db, at)
        dispatcher.health.ok(at)
    except Exception as error:  # noqa: BLE001 – a failed round must not stop the job
        db.rollback()
        dispatcher.health.failed(at, error)
        if dispatcher.health.failures >= dispatcher.FAILURES_FOR_FALLBACK:
            reason = f"{dispatcher.health.failures} misslyckade försök i rad ({dispatcher.health.last_error})"
            if dispatcher.enter_fallback(db, reason, at):
                publish_status(db)
    evaluate(db, at)


def check_heartbeat(db: Session, at: datetime | None = None) -> bool:
    """Run by a separate watchdog: has the background job stopped? Returns True if it switched to fallback."""
    at = at or rides.now()
    last = dispatcher.health.last_round_at
    if last is None or (at - last).total_seconds() < dispatcher.HEARTBEAT_MAX_S:
        return False
    silent = int((at - last).total_seconds())
    if dispatcher.enter_fallback(db, f"Bakgrundsjobbet har inte körts på {silent} sekunder", at):
        publish_status(db)
        evaluate(db, at)
        return True
    return False
