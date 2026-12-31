"""Step 6: statistics for the company."""

from datetime import timedelta

from sqlalchemy import update

from app.db import SessionLocal
from app.models import Ride

from .test_dispatch import book, near, on_shift, run, switch, world  # noqa: F401


def drive(client, world, driver, ride_id):
    for step in ("accept", "arrived", "start", "complete"):
        assert client.post(f"/api/driver/rides/{ride_id}/{step}", headers=world[driver]).status_code == 200


def test_only_admins_see_statistics(client, world):
    assert client.get("/api/admin/stats", headers=world["operator"]).status_code == 403
    assert client.get("/api/admin/stats?days=5", headers=world["admin"]).status_code == 422


def test_statistics_count_rides_money_waiting_and_dispatch(client, world):
    switch(client, world, True)
    on_shift(client, world, "d1", 101, near(1))
    first = book(client, world)
    run()
    drive(client, world, "d1", first["id"])
    with SessionLocal() as db:            # pretend the customer waited 4 minutes for a car
        ride = db.get(Ride, first["id"])
        db.execute(update(Ride).where(Ride.id == first["id"])
                   .values(created_at=ride.accepted_at - timedelta(minutes=4)))
        db.commit()
    second = book(client, world, "customer2")
    client.post(f"/api/rides/{second['id']}/cancel", json={"reason": "ändrade mig"}, headers=world["customer2"])

    stats = client.get("/api/admin/stats?days=7", headers=world["admin"]).json()
    assert stats["booked"] == 2 and stats["completed"] == 1 and stats["cancelled"] == 1
    assert stats["revenue_ore"] == first["price_ore"] and stats["vat_ore"] > 0
    assert stats["wait_median_s"] == 240
    assert stats["offers"] == 1 and stats["auto_share"] == 1.0 and stats["acceptance"] == 1.0
    assert len(stats["per_day"]) == 7 and stats["per_day"][-1]["rides"] == 1
    assert sum(stats["per_hour"]) == 2
    assert stats["cars"][0]["car_number"] == 101 and stats["cars"][0]["rides"] == 1
    assert stats["cars"][0]["acceptance"] == 1.0
    assert stats["places"][0]["rides"] == 2


def test_statistics_for_an_empty_day(client, world):
    stats = client.get("/api/admin/stats?days=1", headers=world["admin"]).json()
    assert stats["completed"] == 0 and stats["wait_median_s"] is None and stats["auto_share"] is None
    assert len(stats["per_day"]) == 1 and stats["cars"] == []
