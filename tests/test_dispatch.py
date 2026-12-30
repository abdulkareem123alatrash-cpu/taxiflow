"""Step 4: automatic dispatch – which car gets which ride, and why."""

import time
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select, update

from app import dispatcher, rides
from app.db import SessionLocal
from app.models import DriverProfile, Ride, RideEvent, Role, Shift, Vehicle, VehicleClass
from app.pricing import default_tariffs

from .conftest import auth_headers, make_user

CENTRUM = {"address": "Stora torget, Sundsvall", "lat": 62.3912, "lon": 17.3069}
BIRSTA = {"address": "Birsta", "lat": 62.4438, "lon": 17.3302}


def near(km_north: float) -> dict:
    """A point about this many km north of Stora torget."""
    return {"lat": CENTRUM["lat"] + km_north / 111.2, "lon": CENTRUM["lon"]}


@pytest.fixture
def world(client, admin, operator):
    with SessionLocal() as db:
        db.add_all(default_tariffs())
        db.add_all([
            Vehicle(car_number=101, registration="ABC123", make="Volvo", model="V60", seats=4,
                    vehicle_class=VehicleClass.kombi),
            Vehicle(car_number=102, registration="DEF456", make="VW", model="Caddy", seats=4,
                    vehicle_class=VehicleClass.rullstol),
            Vehicle(car_number=103, registration="GHI789", make="Tesla", model="Model Y", seats=4,
                    vehicle_class=VehicleClass.standard),
        ])
        db.commit()
        cars = {v.car_number: v.id for v in db.query(Vehicle)}
    for n in (1, 2, 3):
        make_user(Role.driver, f"forare{n}@test.se", driver_number=n)
    make_user(Role.customer, "kund@test.se")
    make_user(Role.customer, "kund2@test.se")
    return {"admin": admin, "operator": operator, "cars": cars,
            "d1": auth_headers(client, "forare1@test.se"), "d2": auth_headers(client, "forare2@test.se"),
            "d3": auth_headers(client, "forare3@test.se"),
            "customer": auth_headers(client, "kund@test.se"), "customer2": auth_headers(client, "kund2@test.se")}


def switch(client, world, on: bool):
    response = client.put("/api/dispatch/settings", json={"auto_dispatch": on}, headers=world["operator"])
    assert response.status_code == 200, response.text
    return response.json()


def book(client, world, customer="customer", pickup=CENTRUM, vehicle_class="standard", passengers=1,
         pickup_at=None):
    body = {"pickup": pickup, "dropoff": BIRSTA, "passengers": passengers}
    if pickup_at:
        body["pickup_at"] = pickup_at.isoformat()
    quote = client.post("/api/quotes", json=body).json()
    option = next(o for o in quote["options"] if o["vehicle_class"] == vehicle_class)
    ride = client.post("/api/rides", json={"quote_token": option["quote_token"]}, headers=world[customer])
    assert ride.status_code == 201, ride.text
    return ride.json()


def on_shift(client, world, driver, car, at: dict):
    shift = client.post("/api/driver/shift/start", json={"vehicle_id": world["cars"][car]}, headers=world[driver])
    assert shift.status_code == 200, shift.text
    client.post("/api/driver/position", json=at, headers=world[driver])
    return shift.json()["shift"]["id"]


def run(at=None):
    with SessionLocal() as db:
        return dispatcher.run_once(db, at)


def shift_of(ride_id):
    with SessionLocal() as db:
        return db.get(Ride, ride_id).shift_id


def set_idle(shift_id, minutes):
    with SessionLocal() as db:
        db.execute(update(Shift).where(Shift.id == shift_id)
                   .values(status_since=datetime.now(timezone.utc) - timedelta(minutes=minutes)))
        db.commit()


# ---------- On / off ----------

def test_off_by_default_in_tests_means_no_offers(client, world):
    on_shift(client, world, "d1", 101, near(1))
    book(client, world)
    assert run() == []


def test_only_staff_can_switch_and_it_is_logged(client, world):
    response = client.put("/api/dispatch/settings", json={"auto_dispatch": True}, headers=world["customer"])
    assert response.status_code == 403
    assert switch(client, world, True)["auto_dispatch"] is True
    assert switch(client, world, False)["auto_dispatch"] is False
    actions = [e["action"] for e in client.get("/api/admin/audit", headers=world["admin"]).json()]
    assert "dispatch.auto_on" in actions and "dispatch.auto_off" in actions


def test_status_counts_free_cars_and_waiting_rides(client, world):
    switch(client, world, False)
    on_shift(client, world, "d1", 101, near(1))
    book(client, world)
    book(client, world, "customer2", pickup_at=datetime.now(timezone.utc) + timedelta(hours=2))
    status = client.get("/api/dispatch/status", headers=world["operator"]).json()
    assert status["free_cars"] == 1 and status["waiting_rides"] == 1 and status["prebooked_later"] == 1


# ---------- Choosing the car ----------

def test_nearest_free_car_gets_the_ride(client, world):
    switch(client, world, True)
    far = on_shift(client, world, "d1", 101, near(4))
    close = on_shift(client, world, "d3", 103, near(1))
    ride = book(client, world)
    assert run() == [(ride["id"], close)]
    assert far != close


def test_offer_is_saved_with_its_reasons(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(4))
    on_shift(client, world, "d3", 103, near(1))
    ride = book(client, world)
    run()
    with SessionLocal() as db:
        event = db.scalar(select(RideEvent).where(RideEvent.ride_id == ride["id"], RideEvent.kind == "offered"))
    assert event.actor_id is None
    assert event.details["auto"] is True and event.details["manual"] is False
    assert event.details["cars_considered"] == 2 and event.details["eta_s"] > 0


def test_wrong_car_type_is_skipped_even_if_nearer(client, world):
    switch(client, world, True)
    on_shift(client, world, "d2", 102, near(0.5))       # wheelchair car, very near
    kombi = on_shift(client, world, "d1", 101, near(5))
    ride = book(client, world)                          # a standard ride
    assert run() == [(ride["id"], kombi)]


def test_wheelchair_ride_waits_for_a_wheelchair_car(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(0.5))
    ride = book(client, world, vehicle_class="rullstol")
    assert run() == []
    wheelchair = on_shift(client, world, "d2", 102, near(8))
    assert run() == [(ride["id"], wheelchair)]


def test_cars_on_break_or_without_a_recent_position_are_skipped(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(0.5))
    client.post("/api/driver/status", json={"status": "on_break"}, headers=world["d1"])
    stale = on_shift(client, world, "d3", 103, near(1))
    with SessionLocal() as db:
        db.execute(update(Shift).where(Shift.id == stale)
                   .values(position_at=datetime.now(timezone.utc) - timedelta(minutes=5)))
        db.commit()
    book(client, world)
    assert run() == []


def test_driver_whose_licence_ran_out_during_the_shift_gets_nothing(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(1))
    with SessionLocal() as db:
        db.execute(update(DriverProfile).where(DriverProfile.driver_number == 1)
                   .values(taxi_license_expires=datetime.now().date() - timedelta(days=1)))
        db.commit()
    book(client, world)
    assert run() == []


def test_a_car_too_far_away_is_not_sent(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, {"lat": 63.2909, "lon": 18.7153})   # Örnsköldsvik, ~110 km
    book(client, world)
    assert run() == []


def test_fairness_a_car_that_waited_long_wins_when_almost_as_close(client, world):
    switch(client, world, True)
    nearer = on_shift(client, world, "d1", 101, near(1))
    waited = on_shift(client, world, "d3", 103, near(2))      # ~1 km further, ~2.5 min more driving
    set_idle(nearer, 1)
    set_idle(waited, 30)                                      # 30 min at the rank = 5 min bonus
    ride = book(client, world)
    assert run() == [(ride["id"], waited)]


def test_fairness_never_beats_a_much_nearer_car(client, world):
    switch(client, world, True)
    nearer = on_shift(client, world, "d1", 101, near(1))
    waited = on_shift(client, world, "d3", 103, near(9))
    set_idle(nearer, 0)
    set_idle(waited, 120)
    ride = book(client, world)
    assert run() == [(ride["id"], nearer)]


# ---------- Declines, timeouts and the queue ----------

def test_a_car_that_declined_is_not_asked_again_and_the_next_car_is(client, world):
    switch(client, world, True)
    first = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    assert run() == [(ride["id"], first)]
    client.post(f"/api/driver/rides/{ride['id']}/decline", headers=world["d1"])
    assert run() == []                                        # the only car said no
    second = on_shift(client, world, "d3", 103, near(3))
    assert run() == [(ride["id"], second)]


def test_a_declined_ride_can_go_back_to_the_same_car_after_five_minutes(client, world):
    switch(client, world, True)
    first = on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    run()
    client.post(f"/api/driver/rides/{ride['id']}/decline", headers=world["d1"])
    with SessionLocal() as db:
        db.execute(update(RideEvent).where(RideEvent.ride_id == ride["id"], RideEvent.kind == "declined")
                   .values(at=datetime.now(timezone.utc) - timedelta(minutes=6)))
        db.commit()
    assert run() == [(ride["id"], first)]


def test_an_unanswered_offer_counts_as_a_no(client, world):
    switch(client, world, True)
    first = on_shift(client, world, "d1", 101, near(1))
    second = on_shift(client, world, "d3", 103, near(3))
    ride = book(client, world)
    assert run() == [(ride["id"], first)]
    with SessionLocal() as db:
        db.execute(update(Ride).where(Ride.id == ride["id"])
                   .values(offer_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
        db.commit()
        rides.expire_offers(db)
    assert run() == [(ride["id"], second)]


def test_one_offer_per_car_and_the_earliest_ride_first(client, world):
    switch(client, world, True)
    car = on_shift(client, world, "d1", 101, near(1))
    first = book(client, world)
    second = book(client, world, "customer2")
    assert run() == [(first["id"], car)]
    assert shift_of(second["id"]) is None


def test_two_rides_two_cars(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(1))
    on_shift(client, world, "d3", 103, near(2))
    first, second = book(client, world), book(client, world, "customer2")
    assert {r for r, _ in run()} == {first["id"], second["id"]}


def test_a_prebooked_ride_is_sent_15_minutes_before_pickup(client, world):
    switch(client, world, True)
    car = on_shift(client, world, "d1", 101, near(1))
    pickup_at = datetime.now(timezone.utc) + timedelta(hours=1)
    ride = book(client, world, pickup_at=pickup_at)
    assert run() == []
    later = pickup_at - timedelta(minutes=14)
    with SessionLocal() as db:           # the car keeps sending its position until then
        db.execute(update(Shift).where(Shift.id == car).values(position_at=later))
        db.commit()
    assert run(later) == [(ride["id"], car)]


def test_a_ride_the_customer_cancelled_is_never_sent(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    client.post(f"/api/rides/{ride['id']}/cancel", json={"reason": "ändrade mig"}, headers=world["customer"])
    assert run() == []


# ---------- The background job ----------

def test_the_background_job_offers_a_new_booking_within_seconds(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(1))
    ride = book(client, world)
    for _ in range(40):                  # at most 4 seconds
        state = client.get("/api/driver/state", headers=world["d1"]).json()
        if state["ride"]:
            break
        time.sleep(0.1)
    assert state["ride"]["id"] == ride["id"] and state["ride"]["status"] == "assigned"
    assert state["shift"]["status"] == "offered"
