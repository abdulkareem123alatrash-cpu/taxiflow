"""Step 2: prices, quotes, customer accounts and bookings."""

from datetime import datetime, timedelta, timezone

import jwt
import pytest

from app import geo, pricing
from app.db import SessionLocal
from app.models import Role, Tariff, TariffPeriod, VehicleClass
from app.pricing import default_tariffs

from .conftest import auth_headers, make_user

CENTRUM = {"address": "Stora torget, Sundsvall", "lat": 62.3912, "lon": 17.3069}
MIDLANDA = {"address": "Midlanda flygplats", "lat": 62.5281, "lon": 17.4439}
STOCKHOLM = {"address": "Stockholm", "lat": 59.33, "lon": 18.06}


@pytest.fixture
def tariffs():
    with SessionLocal() as db:
        db.add_all(default_tariffs())
        db.commit()


@pytest.fixture
def customer(client):
    response = client.post("/api/customers/register", json={
        "full_name": "Sara Kund", "email": "sara@test.se", "phone": "070-1112233", "password": "kundlosen-123"})
    assert response.status_code == 201
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


def get_quote(client, **overrides):
    body = {"pickup": CENTRUM, "dropoff": MIDLANDA, "passengers": 1}
    body.update(overrides)
    return client.post("/api/quotes", json=body)


def option(quote_json, vehicle_class="standard"):
    return next(o for o in quote_json["options"] if o["vehicle_class"] == vehicle_class)


# ---------- The pricing engine ----------

def test_comparison_price_is_10_km_15_minutes_with_start_fee():
    t = Tariff(start_fee_ore=4900, per_km_ore=1400, per_minute_ore=700, minimum_fare_ore=0)
    assert pricing.comparison_price_ore(t) == 4900 + 10 * 1400 + 15 * 700      # 294 kr


def test_minimum_fare_and_rounding():
    t = Tariff(start_fee_ore=4900, per_km_ore=1400, per_minute_ore=700, minimum_fare_ore=12900)
    assert pricing.price_ore(t, 500, 120) == 12900                                # short ride -> minimum
    assert pricing.price_ore(t, 10_333, 900) % 100 == 0                           # whole kronor


@pytest.mark.parametrize("local_time, expected", [
    ("2026-12-23 10:00", TariffPeriod.dag),          # Wednesday morning
    ("2026-12-23 05:59", TariffPeriod.kvall_helg),   # before 06
    ("2026-12-23 19:00", TariffPeriod.kvall_helg),   # evening
    ("2026-12-26 12:00", TariffPeriod.kvall_helg),   # Saturday
])
def test_period(local_time, expected):
    moment = datetime.fromisoformat(local_time).replace(tzinfo=pricing.STOCKHOLM)
    assert pricing.period_for(moment) == expected


def test_vat_on_taxi_is_6_percent():
    assert pricing.vat_included(10600) == 600


def test_route_estimate_is_realistic():
    route = geo.estimate_route(CENTRUM["lat"], CENTRUM["lon"], MIDLANDA["lat"], MIDLANDA["lon"])
    assert 18_000 < route.distance_m < 26_000           # about 22 km by road
    assert 15 * 60 < route.duration_s < 35 * 60


# ---------- Public prices and quotes ----------

def test_price_list_shows_comparison_prices(client, tariffs):
    prices = client.get("/api/prices").json()
    assert len(prices) == 8
    std_day = next(p for p in prices if p["vehicle_class"] == "standard" and p["period"] == "dag")
    assert std_day["comparison_price_ore"] == 29400


def test_quote_without_account(client, tariffs):
    response = get_quote(client)
    assert response.status_code == 200
    data = response.json()
    assert [o["vehicle_class"] for o in data["options"]] == ["standard", "kombi", "storbil", "rullstol"]
    assert option(data)["price_ore"] > option(data)["comparison_price_ore"] // 2


def test_many_passengers_only_get_large_cars(client, tariffs):
    data = get_quote(client, passengers=6).json()
    assert [o["vehicle_class"] for o in data["options"]] == ["storbil"]


def test_outside_service_area(client, tariffs):
    response = get_quote(client, dropoff=STOCKHOLM)
    assert response.status_code == 400
    assert "utanför" in response.json()["detail"]


def test_pickup_in_the_past(client, tariffs):
    past = (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()
    assert get_quote(client, pickup_at=past).status_code == 400


def test_no_prices_yet(client):
    assert get_quote(client).status_code == 503


# ---------- Customer accounts ----------

def test_register_twice(client, customer):
    response = client.post("/api/customers/register", json={
        "full_name": "Sara", "email": "SARA@test.se", "phone": "070-1112233", "password": "kundlosen-123"})
    assert response.status_code == 409


def test_customer_cannot_use_admin(client, customer):
    assert client.get("/api/admin/drivers", headers=customer).status_code == 403


# ---------- Booking ----------

def test_book_with_fixed_price(client, tariffs, customer):
    quote = option(get_quote(client).json())
    response = client.post("/api/rides", json={"quote_token": quote["quote_token"], "note_to_driver": "Två väskor"},
                           headers=customer)
    assert response.status_code == 201
    ride = response.json()
    assert ride["status"] == "booked"
    assert ride["price_ore"] == quote["price_ore"]
    assert ride["vat_ore"] == pricing.vat_included(quote["price_ore"])
    assert ride["is_prebooked"] is False
    assert [r["id"] for r in client.get("/api/rides/mine", headers=customer).json()] == [ride["id"]]


def test_prebooked_ride_keeps_its_time(client, tariffs, customer):
    later = (datetime.now(timezone.utc) + timedelta(days=2)).replace(microsecond=0)
    quote = option(get_quote(client, pickup_at=later.isoformat()).json())
    ride = client.post("/api/rides", json={"quote_token": quote["quote_token"]}, headers=customer).json()
    assert ride["is_prebooked"] is True
    assert datetime.fromisoformat(ride["pickup_at"].replace("Z", "+00:00")) == later


def test_booking_requires_customer_account(client, tariffs):
    quote = option(get_quote(client).json())
    assert client.post("/api/rides", json={"quote_token": quote["quote_token"]}).status_code == 401


def test_changed_price_is_rejected(client, tariffs, customer):
    quote = option(get_quote(client).json())
    data = jwt.decode(quote["quote_token"], options={"verify_signature": False})
    data["price_ore"] = 100                                         # try to pay 1 kr
    fake = jwt.encode(data, "someone-elses-secret-key-1234567890", algorithm="HS256")
    response = client.post("/api/rides", json={"quote_token": fake}, headers=customer)
    assert response.status_code == 400


def test_expired_quote_is_rejected(client, tariffs, customer, monkeypatch):
    monkeypatch.setattr(pricing, "QUOTE_MINUTES", -1)          # the quote is already too old
    quote = option(get_quote(client).json())
    response = client.post("/api/rides", json={"quote_token": quote["quote_token"]}, headers=customer)
    assert response.status_code == 400
    assert "gått ut" in response.json()["detail"]


def test_cancel_and_others_cannot_touch_my_ride(client, tariffs, customer):
    quote = option(get_quote(client).json())
    ride = client.post("/api/rides", json={"quote_token": quote["quote_token"]}, headers=customer).json()

    make_user(Role.customer, "annan@test.se")
    other = auth_headers(client, "annan@test.se")
    assert client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=other).status_code == 404
    assert client.get("/api/rides/mine", headers=other).json() == []

    cancelled = client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=customer).json()
    assert cancelled["status"] == "cancelled"
    assert client.post(f"/api/rides/{ride['id']}/cancel", json={}, headers=customer).status_code == 400


# ---------- Admin: prices and bookings ----------

def test_admin_changes_price_and_it_is_logged(client, tariffs, admin):
    tariff = next(t for t in client.get("/api/admin/tariffs", headers=admin).json()
                  if t["vehicle_class"] == "standard" and t["period"] == "dag")
    response = client.put(f"/api/admin/tariffs/{tariff['id']}", headers=admin, json={
        "start_fee_ore": 5900, "per_km_ore": 1500, "per_minute_ore": 700, "minimum_fare_ore": 12900})
    assert response.json()["comparison_price_ore"] == 5900 + 15000 + 10500
    log = client.get("/api/admin/audit?entity=tariff", headers=admin).json()
    assert log[0]["details"]["before"]["start_fee_ore"] == 4900
    assert log[0]["details"]["after"]["start_fee_ore"] == 5900


def test_staff_sees_bookings(client, tariffs, customer, operator):
    quote = option(get_quote(client).json())
    client.post("/api/rides", json={"quote_token": quote["quote_token"]}, headers=customer)
    rides = client.get("/api/admin/rides", headers=operator).json()
    assert rides[0]["customer_name"] == "Sara Kund"


def test_operator_cannot_change_prices(client, tariffs, operator):
    assert client.get("/api/admin/tariffs", headers=operator).status_code == 403
