"""Step 3: shifts, offers, driving a ride, live updates and receipts."""

from datetime import timedelta

import pytest
from sqlalchemy import create_engine, inspect

from app import rides
from app.db import SessionLocal
from app.models import Ride, Role, Vehicle, VehicleClass
from app.pricing import default_tariffs

from .conftest import auth_headers, make_user, login

CENTRUM = {"address": "Stora torget, Sundsvall", "lat": 62.3912, "lon": 17.3069}
MIDLANDA = {"address": "Midlanda flygplats", "lat": 62.5281, "lon": 17.4439}


@pytest.fixture
def world(client, admin, operator):
    """Prices, two cars, two active drivers and a customer."""
    with SessionLocal() as db:
        db.add_all(default_tariffs())
        db.add(Vehicle(car_number=101, registration="ABC123", make="Volvo", model="V60",
                       seats=4, vehicle_class=VehicleClass.kombi))
        db.add(Vehicle(car_number=102, registration="DEF456", make="VW", model="Caddy",
                       seats=4, vehicle_class=VehicleClass.rullstol))
        db.commit()
        cars = {v.car_number: v.id for v in db.query(Vehicle)}
    make_user(Role.driver, "forare1@test.se", driver_number=1)
    make_user(Role.driver, "forare2@test.se", driver_number=2)
    make_user(Role.customer, "kund@test.se")
    return {
        "admin": admin, "operator": operator, "cars": cars,
        "d1": auth_headers(client, "forare1@test.se"),
        "d2": auth_headers(client, "forare2@test.se"),
        "customer": auth_headers(client, "kund@test.se"),
    }


def book(client, world, vehicle_class="standard", passengers=1):
    quote = client.post("/api/quotes", json={"pickup": CENTRUM, "dropoff": MIDLANDA, "passengers": passengers}).json()
    option = next(o for o in quote["options"] if o["vehicle_class"] == vehicle_class)
    return client.post("/api/rides", json={"quote_token": option["quote_token"]}, headers=world["customer"]).json()


def start_shift(client, world, driver="d1", car=101):
    response = client.post("/api/driver/shift/start", json={"vehicle_id": world["cars"][car]}, headers=world[driver])
    assert response.status_code == 200, response.text
    return response.json()["shift"]


def assign(client, world, ride, shift):
    return client.post(f"/api/dispatch/rides/{ride['id']}/assign", json={"shift_id": shift["id"]},
                       headers=world["operator"])


def drive_to_accepted(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    assert assign(client, world, ride, shift).status_code == 200
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    return ride, shift


# ---------- Shifts ----------

def test_start_shift_and_free_cars(client, world):
    free = client.get("/api/driver/vehicles", headers=world["d1"]).json()
    assert [v["car_number"] for v in free] == [101, 102]
    shift = start_shift(client, world)
    assert shift["status"] == "available" and shift["car_number"] == 101
    assert [v["car_number"] for v in client.get("/api/driver/vehicles", headers=world["d2"]).json()] == [102]


def test_two_drivers_cannot_take_the_same_car(client, world):
    start_shift(client, world)
    response = client.post("/api/driver/shift/start", json={"vehicle_id": world["cars"][101]}, headers=world["d2"])
    assert response.status_code == 409


def test_one_shift_at_a_time(client, world):
    start_shift(client, world)
    response = client.post("/api/driver/shift/start", json={"vehicle_id": world["cars"][102]}, headers=world["d1"])
    assert response.status_code == 409


def test_temporary_password_must_be_changed_before_driving(client, world):
    driver = client.post("/api/admin/drivers", headers=world["admin"], json={
        "full_name": "Ny Förare", "email": "ny@test.se", "driver_number": 9, "taxi_license_number": "TFL9",
        "taxi_license_expires": "2030-01-01"}).json()
    client.post(f"/api/admin/drivers/{driver['id']}/activate", json={}, headers=world["admin"])
    token = login(client, "ny@test.se", driver["temporary_password"]).json()["access_token"]
    response = client.post("/api/driver/shift/start", json={"vehicle_id": world["cars"][101]},
                           headers={"Authorization": f"Bearer {token}"})
    assert response.status_code == 403


def test_customer_cannot_use_driver_app(client, world):
    assert client.get("/api/driver/state", headers=world["customer"]).status_code == 403


# ---------- Offers ----------

def test_offer_accept(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    assert assign(client, world, ride, shift).json()["status"] == "assigned"
    state = client.get("/api/driver/state", headers=world["d1"]).json()
    assert state["ride"]["id"] == ride["id"] and state["shift"]["status"] == "offered"

    state = client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"]).json()
    assert state["ride"]["status"] == "accepted" and state["shift"]["status"] == "busy"
    active = client.get("/api/rides/active", headers=world["customer"]).json()
    assert active["status"] == "accepted"
    assert active["vehicle"]["registration"] == "ABC123"
    assert active["driver"]["first_name"] == "Forare1"


def test_decline_puts_ride_back_in_queue(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    assign(client, world, ride, shift)
    state = client.post(f"/api/driver/rides/{ride['id']}/decline", headers=world["d1"]).json()
    assert state["ride"] is None and state["shift"]["status"] == "available"
    with SessionLocal() as db:
        back = db.get(Ride, ride["id"])
        assert back.status.value == "booked" and back.shift_id is None


def test_unanswered_offer_expires(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    assign(client, world, ride, shift)
    with SessionLocal() as db:
        r = db.get(Ride, ride["id"])
        r.offer_expires_at = rides.now() - timedelta(seconds=1)
        db.commit()
        assert rides.expire_offers(db) == 1
        assert db.get(Ride, ride["id"]).status.value == "booked"
    assert client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"]).status_code == 409


def test_wrong_car_type_is_refused(client, world):
    ride = book(client, world)                                  # standard ride
    shift = start_shift(client, world, car=102)                 # wheelchair car
    response = assign(client, world, ride, shift)
    assert response.status_code == 409 and "fel typ" in response.json()["detail"]


def test_kombi_may_drive_a_standard_ride(client, world):
    ride = book(client, world)
    shift = start_shift(client, world, car=101)                 # kombi
    assert assign(client, world, ride, shift).status_code == 200


def test_car_on_break_gets_no_rides(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    client.post("/api/driver/status", json={"status": "on_break"}, headers=world["d1"])
    assert assign(client, world, ride, shift).status_code == 409


def test_driver_cannot_touch_another_drivers_ride(client, world):
    ride, _ = drive_to_accepted(client, world)
    start_shift(client, world, driver="d2", car=102)
    assert client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d2"]).status_code == 409


# ---------- Driving the ride ----------

def test_full_ride_with_gps_distance_and_receipt(client, world):
    ride, _ = drive_to_accepted(client, world)
    d1, rid = world["d1"], ride["id"]
    client.post("/api/driver/position", json={"lat": 62.3912, "lon": 17.3069}, headers=d1)
    client.post(f"/api/driver/rides/{rid}/arrived", headers=d1)
    client.post(f"/api/driver/rides/{rid}/start", headers=d1)
    # Drive about 1.1 km north in three steps, plus some GPS noise and one bad jump
    for lat in (62.3950, 62.3990, 62.4012):
        client.post("/api/driver/position", json={"lat": lat, "lon": 17.3069}, headers=d1)
    client.post("/api/driver/position", json={"lat": 62.40121, "lon": 17.30691}, headers=d1)   # noise: ignored
    client.post("/api/driver/position", json={"lat": 62.6, "lon": 17.3069}, headers=d1)        # 22 km jump: ignored
    state = client.post(f"/api/driver/rides/{rid}/complete", headers=d1).json()
    assert state["ride"] is None and state["shift"]["status"] == "available"

    receipt = client.get(f"/api/rides/{rid}/receipt", headers=world["customer"]).json()
    assert 1000 < receipt["distance_m"] < 1250
    assert receipt["vat_rate_percent"] == 6
    assert receipt["vehicle_registration"] == "ABC123"
    assert receipt["receipt_number"].startswith("TF-")
    today = client.get("/api/driver/today", headers=d1).json()
    assert today["rides"] == 1 and today["revenue_ore"] == ride["price_ore"]


def test_steps_must_come_in_order(client, world):
    ride, _ = drive_to_accepted(client, world)
    assert client.post(f"/api/driver/rides/{ride['id']}/complete", headers=world["d1"]).status_code == 409
    assert client.post(f"/api/driver/rides/{ride['id']}/start", headers=world["d1"]).status_code == 409


def test_receipt_only_for_own_completed_ride(client, world):
    ride, _ = drive_to_accepted(client, world)
    assert client.get(f"/api/rides/{ride['id']}/receipt", headers=world["customer"]).status_code == 404
    make_user(Role.customer, "annan@test.se")
    other = auth_headers(client, "annan@test.se")
    assert client.get(f"/api/rides/{ride['id']}/receipt", headers=other).status_code == 404


def test_no_show(client, world):
    ride, _ = drive_to_accepted(client, world)
    client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d1"])
    state = client.post(f"/api/driver/rides/{ride['id']}/no-show", headers=world["d1"]).json()
    assert state["shift"]["status"] == "available"
    assert client.get("/api/rides/mine", headers=world["customer"]).json()[0]["status"] == "no_show"


def test_customer_cancel_sets_the_car_free(client, world):
    ride, _ = drive_to_accepted(client, world)
    client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=world["customer"])
    state = client.get("/api/driver/state", headers=world["d1"]).json()
    assert state["ride"] is None and state["shift"]["status"] == "available"


def test_customer_cannot_cancel_when_car_has_arrived(client, world):
    ride, _ = drive_to_accepted(client, world)
    client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d1"])
    assert client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=world["customer"]).status_code == 400


def test_end_shift_only_without_a_ride(client, world):
    ride, _ = drive_to_accepted(client, world)
    assert client.post("/api/driver/shift/end", headers=world["d1"]).status_code == 409
    client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=world["customer"])
    assert client.post("/api/driver/shift/end", headers=world["d1"]).json()["shift"] is None


def test_ride_history_is_recorded(client, world):
    ride, _ = drive_to_accepted(client, world)
    client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d1"])
    events = client.get(f"/api/dispatch/rides/{ride['id']}/events", headers=world["operator"]).json()
    assert [e["kind"] for e in events] == ["booked", "offered", "accepted", "arrived"]


# ---------- Real time ----------

def token_of(headers):
    return headers["Authorization"].split(" ")[1]


def test_websocket_rejects_bad_token(client):
    from starlette.websockets import WebSocketDisconnect
    with pytest.raises(WebSocketDisconnect):
        with client.websocket_connect("/ws?token=fake") as ws:
            ws.receive_json()


def test_driver_gets_offer_and_customer_gets_updates_live(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    with client.websocket_connect(f"/ws?token={token_of(world['d1'])}") as driver_ws, \
         client.websocket_connect(f"/ws?token={token_of(world['customer'])}") as customer_ws:
        assert driver_ws.receive_json()["type"] == "hello"
        assert customer_ws.receive_json()["type"] == "hello"

        assign(client, world, ride, shift)
        messages = [driver_ws.receive_json(), driver_ws.receive_json()]
        assert {"ride.updated", "offer"} == {m["type"] for m in messages}
        assert customer_ws.receive_json()["ride"]["status"] == "assigned"

        client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
        assert customer_ws.receive_json()["ride"]["status"] == "accepted"

        client.post("/api/driver/position", json={"lat": 62.40, "lon": 17.31}, headers=world["d1"])
        position = customer_ws.receive_json()
        assert position["type"] == "vehicle.position" and position["eta_s"] > 0


def test_traffic_control_sees_cars_come_online(client, world):
    with client.websocket_connect(f"/ws?token={token_of(world['operator'])}") as ws:
        assert "staff" in ws.receive_json()["channels"]
        start_shift(client, world)
        message = ws.receive_json()
        assert message["type"] == "shift.updated" and message["shift"]["car_number"] == 101


# ---------- Migration ----------

def test_old_database_gets_new_columns(tmp_path):
    from sqlalchemy import Column, Integer, MetaData, String, Table
    from app.db import add_missing_columns
    engine = create_engine(f"sqlite:///{tmp_path / 'old.db'}")
    old = MetaData()
    Table("rides", old, Column("id", Integer, primary_key=True), Column("pickup_address", String(200)))
    old.create_all(engine)
    added = add_missing_columns(engine)
    columns = {c["name"] for c in inspect(engine).get_columns("rides")}
    assert {"shift_id", "receipt_number", "completed_at"} <= columns
    assert "rides.receipt_number" in added


def test_driver_sees_customer_phone_only_after_accepting(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    assign(client, world, ride, shift)
    assert "customer" not in client.get("/api/driver/state", headers=world["d1"]).json()["ride"]
    state = client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"]).json()
    assert state["ride"]["customer"]["first_name"] == "Kund"


def test_customer_sees_the_car_as_soon_as_the_driver_accepts(client, world):
    ride = book(client, world)
    shift = start_shift(client, world)
    client.post("/api/driver/position", json={"lat": 62.40, "lon": 17.31}, headers=world["d1"])
    assign(client, world, ride, shift)
    client.post(f"/api/driver/rides/{ride['id']}/accept", headers=world["d1"])
    active = client.get("/api/rides/active", headers=world["customer"]).json()
    assert active["vehicle_position"] == {"lat": 62.40, "lon": 17.31, "heading": None}
