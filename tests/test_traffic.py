"""Step 5: traffic control – the overview, alarms, the watchdog and fallback mode."""

from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app import dispatcher, monitor
from app.db import SessionLocal
from app.models import Alarm, AuditLog, Ride, Shift

from .test_dispatch import BIRSTA, CENTRUM, book, near, on_shift, run, switch, world  # noqa: F401


@pytest.fixture(autouse=True)
def fresh_health():
    dispatcher.health.reset()
    yield
    dispatcher.health.reset()


def ago(**kw):
    return datetime.now(timezone.utc) - timedelta(**kw)


def evaluate(at=None):
    with SessionLocal() as db:
        monitor.evaluate(db, at)
        return {a.key: (a.severity.value, a.message, a.acknowledged_at) for a in monitor.open_alarms(db)}


def set_ride(ride_id, **values):
    with SessionLocal() as db:
        db.execute(update(Ride).where(Ride.id == ride_id).values(**values))
        db.commit()


def set_shift(shift_id, **values):
    with SessionLocal() as db:
        db.execute(update(Shift).where(Shift.id == shift_id).values(**values))
        db.commit()


def fail_rounds(n):
    dispatcher.health.simulate_failure = True
    with SessionLocal() as db:
        for _ in range(n):
            monitor.run_round(db)


def mode():
    with SessionLocal() as db:
        return dispatcher.status(db)["mode"]


# ---------- The overview ----------

def test_only_staff_see_the_traffic_overview(client, world):
    assert client.get("/api/traffic/overview", headers=world["customer"]).status_code == 403
    assert client.get("/api/traffic/overview", headers=world["d1"]).status_code == 403
    assert client.get("/api/traffic/overview", headers=world["operator"]).status_code == 200


def test_overview_shows_cars_rides_and_who_has_what(client, world):
    switch(client, world, True)
    shift = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    run()
    data = client.get("/api/traffic/overview", headers=world["operator"]).json()
    car = data["cars"][0]
    assert car["id"] == shift and car["car_number"] == 101 and car["ride_id"] == ride["id"]
    assert car["status"] == "offered" and car["lost_contact"] is False
    row = data["rides"][0]
    assert row["car_number"] == 101 and row["status"] == "assigned" and row["customer_first_name"]
    assert data["dispatch"]["mode"] == "auto"


def test_times_are_sent_with_their_time_zone(client, world):
    """SQLite forgets the zone. Without it a browser in Sweden reads UTC as local time
    and every "minutes ago" is an hour wrong."""
    on_shift(client, world, "d1", 101, near(1))
    book(client, world)
    data = client.get("/api/traffic/overview", headers=world["operator"]).json()
    for moment in (data["cars"][0]["started_at"], data["cars"][0]["position_at"], data["rides"][0]["created_at"]):
        assert datetime.fromisoformat(moment).utcoffset() == timedelta(0)


# ---------- Alarms ----------

def test_a_customer_waiting_five_minutes_raises_an_alarm_that_grows_and_goes_away(client, world):
    ride = book(client, world)
    assert evaluate() == {}
    set_ride(ride["id"], created_at=ago(minutes=6))
    alarms = evaluate()
    assert alarms[f"ride_waiting:{ride['id']}"][0] == "warning"
    assert "väntat 6 min" in alarms[f"ride_waiting:{ride['id']}"][1]
    set_ride(ride["id"], created_at=ago(minutes=11))
    assert evaluate()[f"ride_waiting:{ride['id']}"][0] == "critical"
    shift = on_shift(client, world, "d1", 101, near(1))
    client.post(f"/api/dispatch/rides/{ride['id']}/assign", json={"shift_id": shift}, headers=world["operator"])
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    assert f"ride_waiting:{ride['id']}" not in evaluate()
    with SessionLocal() as db:
        alarm = db.scalar(select(Alarm).where(Alarm.key == f"ride_waiting:{ride['id']}"))
        assert alarm.resolved_at is not None


def test_a_prebooked_ride_without_a_car_alarms_before_pickup(client, world):
    ride = book(client, world, pickup_at=datetime.now(timezone.utc) + timedelta(hours=1))
    assert f"ride_waiting:{ride['id']}" not in evaluate()
    set_ride(ride["id"], pickup_at=datetime.now(timezone.utc) + timedelta(minutes=8))
    assert evaluate()[f"ride_waiting:{ride['id']}"][0] == "warning"
    set_ride(ride["id"], pickup_at=datetime.now(timezone.utc) + timedelta(minutes=3))
    alarm = evaluate()[f"ride_waiting:{ride['id']}"]
    assert alarm[0] == "critical" and "Förbokad" in alarm[1]


def test_a_ride_three_cars_said_no_to_raises_an_alarm(client, world):
    switch(client, world, True)
    ride = book(client, world)
    for driver, car in (("d1", 101), ("d3", 103)):
        on_shift(client, world, driver, car, near(1))
        run()
        client.post(f"/api/driver/rides/{ride['id']}/decline", headers=world[driver])
    assert f"many_declines:{ride['id']}" not in evaluate()
    on_shift(client, world, "d2", 102, near(1))                 # a wheelchair car can take a standard ride? no
    set_ride(ride["id"], vehicle_class="rullstol")
    run()
    client.post(f"/api/driver/rides/{ride['id']}/decline", headers=world["d2"])
    assert evaluate()[f"many_declines:{ride['id']}"][0] == "warning"


def test_a_car_that_stops_sending_its_position_raises_an_alarm(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    assert evaluate() == {}
    set_shift(shift, position_at=ago(minutes=3))
    alarm = evaluate()[f"car_lost_contact:{shift}"]
    assert alarm[0] == "warning" and "Bil 101" in alarm[1]
    client.post("/api/driver/position", json=near(1.1), headers=world["d1"])
    assert f"car_lost_contact:{shift}" not in evaluate()


def test_lost_contact_is_critical_when_the_car_has_a_customer(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    client.post(f"/api/dispatch/rides/{ride['id']}/assign", json={"shift_id": shift}, headers=world["operator"])
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    set_shift(shift, position_at=ago(minutes=3))
    alarm = evaluate()[f"car_lost_contact:{shift}"]
    assert alarm[0] == "critical" and f"resa {ride['id']}" in alarm[1]


def test_a_driver_on_break_may_close_the_app(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    client.post("/api/driver/status", json={"status": "on_break"}, headers=world["d1"])
    set_shift(shift, position_at=ago(minutes=30))
    assert evaluate() == {}


def test_a_car_that_takes_too_long_to_reach_the_customer_raises_an_alarm(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    client.post(f"/api/dispatch/rides/{ride['id']}/assign", json={"shift_id": shift}, headers=world["operator"])
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    set_ride(ride["id"], accepted_at=ago(minutes=21))
    assert evaluate()[f"ride_slow:{ride['id']}"][0] == "warning"


def test_waiting_rides_and_no_free_car_raises_an_alarm(client, world):
    ride = book(client, world)
    assert "no_free_cars" not in evaluate()                  # all cars busy for a moment is normal
    set_ride(ride["id"], created_at=ago(minutes=3))
    assert evaluate()["no_free_cars"][1].startswith("1 resa väntar")
    on_shift(client, world, "d1", 101, near(1))
    assert "no_free_cars" not in evaluate()


def test_acknowledging_quiets_an_alarm_until_it_gets_worse(client, world):
    ride = book(client, world)
    set_ride(ride["id"], created_at=ago(minutes=6))
    evaluate()
    alarm = client.get("/api/traffic/overview", headers=world["operator"]).json()["alarms"]
    alarm_id = next(a["id"] for a in alarm if a["kind"] == "ride_waiting")
    acked = client.post(f"/api/traffic/alarms/{alarm_id}/acknowledge", headers=world["operator"]).json()
    assert acked["acknowledged_at"] is not None
    set_ride(ride["id"], created_at=ago(minutes=7))
    assert evaluate()[f"ride_waiting:{ride['id']}"][2] is not None          # still acknowledged
    set_ride(ride["id"], created_at=ago(minutes=11))
    assert evaluate()[f"ride_waiting:{ride['id']}"][2] is None              # critical now: alerts again


def test_resolved_alarms_show_in_the_history(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    set_shift(shift, position_at=ago(minutes=3))
    evaluate()
    client.post("/api/driver/position", json=near(1), headers=world["d1"])
    evaluate()
    history = client.get("/api/traffic/alarms/history", headers=world["operator"]).json()
    assert history[0]["kind"] == "car_lost_contact" and history[0]["resolved_at"]


# ---------- Fallback mode ----------

def test_three_failed_rounds_switch_to_fallback_mode(client, world):
    switch(client, world, True)
    fail_rounds(2)
    assert mode() == "auto"
    fail_rounds(1)
    assert mode() == "fallback"
    alarms = evaluate()
    assert alarms["dispatch_fallback"][0] == "critical"
    with SessionLocal() as db:
        assert db.scalar(select(AuditLog).where(AuditLog.action == "dispatch.fallback_on")).actor_id is None
    assert client.get("/api/health").json()["status"] == "degraded"


def test_in_fallback_mode_no_rides_are_sent_automatically(client, world):
    switch(client, world, True)
    fail_rounds(3)
    dispatcher.health.simulate_failure = False        # even if the fault went away by itself …
    on_shift(client, world, "d1", 101, near(1))
    book(client, world)
    assert run() == []                               # … it waits for a person to resume


def test_resuming_ends_fallback_mode_and_dispatch_starts_again(client, world):
    switch(client, world, True)
    fail_rounds(3)
    car = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    st = client.post("/api/traffic/resume", headers=world["operator"]).json()
    assert st["mode"] == "auto" and dispatcher.health.simulate_failure is False
    assert run() == [(ride["id"], car)]
    assert "dispatch_fallback" not in evaluate()
    actions = [e["action"] for e in client.get("/api/admin/audit", headers=world["admin"]).json()]
    assert "dispatch.resumed" in actions


def test_the_watchdog_switches_to_fallback_when_the_background_job_stops(client, world):
    switch(client, world, True)
    with SessionLocal() as db:
        monitor.run_round(db)
        assert monitor.check_heartbeat(db) is False
        later = datetime.now(timezone.utc) + timedelta(seconds=dispatcher.HEARTBEAT_MAX_S + 5)
        assert monitor.check_heartbeat(db, later) is True
    assert mode() == "fallback"


def test_no_fallback_when_a_person_switched_dispatch_off(client, world):
    switch(client, world, False)
    fail_rounds(5)                                   # nothing runs, so nothing can fail
    assert mode() == "manual"


def test_switching_off_during_fallback_means_manual(client, world):
    switch(client, world, True)
    fail_rounds(3)
    assert switch(client, world, False)["mode"] == "manual"


def test_only_admins_can_simulate_a_failure(client, world):
    switch(client, world, True)
    assert client.post("/api/traffic/simulate-failure", headers=world["operator"]).status_code == 403
    assert client.post("/api/traffic/simulate-failure", headers=world["admin"]).status_code == 200
    fail_rounds(0)
    with SessionLocal() as db:
        for _ in range(3):
            monitor.run_round(db)
    assert mode() == "fallback"


def test_health_reports_the_dispatcher(client, world):
    switch(client, world, True)
    with SessionLocal() as db:
        monitor.run_round(db)
    body = client.get("/api/health").json()
    assert body["status"] == "ok" and body["dispatch"]["mode"] == "auto" and body["dispatch"]["failures"] == 0


# ---------- Step 6: traffic control ends a shift ----------

def test_traffic_control_can_end_a_dead_shift_and_the_alarm_goes_away(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    set_shift(shift, position_at=ago(hours=24))
    assert f"car_lost_contact:{shift}" in evaluate()
    assert "24 h" in evaluate()[f"car_lost_contact:{shift}"][1]
    response = client.post(f"/api/traffic/shifts/{shift}/end", json={"reason": "Tappade kontakten"},
                           headers=world["operator"])
    assert response.status_code == 200 and response.json()["ride_returned"] is None
    assert f"car_lost_contact:{shift}" not in evaluate()
    assert client.get("/api/driver/state", headers=world["d1"]).json()["shift"] is None
    actions = [e["action"] for e in client.get("/api/admin/audit", headers=world["admin"]).json()]
    assert "shift.ended_by_staff" in actions


def test_a_ride_on_its_way_goes_back_in_the_queue_and_to_another_car(client, world):
    switch(client, world, True)
    dead = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    run()
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d1"])
    result = client.post(f"/api/traffic/shifts/{dead}/end", json={"reason": "Telefonen dog"},
                         headers=world["operator"]).json()
    assert result["ride_returned"] == ride["id"]
    with SessionLocal() as db:
        back = db.get(Ride, ride["id"])
        assert back.status.value == "booked" and back.shift_id is None and back.arrived_at is None
    other = on_shift(client, world, "d3", 103, near(2))
    assert run() == [(ride["id"], other)]


def test_a_shift_with_the_customer_on_board_cannot_be_ended(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    client.post(f"/api/dispatch/rides/{ride['id']}/assign", json={"shift_id": shift}, headers=world["operator"])
    for step in ("accept", "arrived", "start"):
        client.post(f"/api/driver/rides/{ride['id']}/{step}", headers=world["d1"])
    response = client.post(f"/api/traffic/shifts/{shift}/end", json={"reason": "test"}, headers=world["operator"])
    assert response.status_code == 409 and "kund" in response.json()["detail"]


def test_only_staff_can_end_shifts(client, world):
    shift = on_shift(client, world, "d1", 101, near(1))
    assert client.post(f"/api/traffic/shifts/{shift}/end", json={"reason": "nej"},
                       headers=world["d3"]).status_code == 403


@pytest.mark.parametrize("seconds, text", [(30, "under 1 min"), (7 * 60, "7 min"), (65 * 60, "1 h 5 min"),
                                           (120 * 60, "2 h"), (1461 * 60, "24 h")])
def test_long_times_read_in_hours(seconds, text):
    assert monitor.minutes(seconds) == text
