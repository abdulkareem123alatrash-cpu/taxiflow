"""Step 4 of GPS Guard: TaxiFlow checks the drivers' GPS against the taximeter."""

import random
from datetime import datetime, timedelta, timezone

import pytest

from app import gps_guard, monitor, rides
from app.db import SessionLocal
from app.models import GpsFlag, PositionReport, Ride

from .test_driving import CENTRUM, drive_to_accepted, start_shift, world  # noqa: F401

pytest.importorskip("gpsguard")

M_PER_DEG_LAT = 111_320


class Clock:
    """A fake clock, so a test can drive for minutes in a fraction of a second."""
    def __init__(self, monkeypatch):
        self.t = datetime(2027, 1, 4, 10, 0, tzinfo=timezone.utc)
        monkeypatch.setattr(rides, "now", lambda: self.t)

    def tick(self, seconds=1.0):
        self.t += timedelta(seconds=seconds)


def drive(client, headers, clock, seconds, start_lat, odometer, speed_ms=10.0, fake_extra_m=0.0,
          odometer_on=True):
    """Drive north at a steady speed, one report a second, with a real phone's noise (a few
    metres, and an accuracy figure that changes). fake_extra_m makes the reported GPS run
    ahead of the real car (an inflated trip)."""
    rng = random.Random(seconds)
    lat = start_lat
    for i in range(seconds):
        clock.tick()
        odometer += speed_ms
        lat += speed_ms / M_PER_DEG_LAT
        shown = lat + (fake_extra_m * (i + 1) / seconds + rng.gauss(0, 2)) / M_PER_DEG_LAT
        body = {"lat": shown, "lon": CENTRUM["lon"] + rng.gauss(0, 2) / 52_000,
                "speed_kmh": max(0.0, speed_ms * 3.6 + rng.gauss(0, 1)), "accuracy_m": rng.choice([4, 5, 6, 8])}
        if odometer_on:
            body["odometer_m"] = odometer
        assert client.post("/api/driver/position", json=body, headers=headers).status_code in (200, 204)
    return lat, odometer


def check(clock):
    with SessionLocal() as db:
        gps_guard.guard.run(db, clock.t)
        monitor.evaluate(db, clock.t)
        alarms = {a.kind: a for a in monitor.open_alarms(db)}
        flags = db.query(GpsFlag).all()
        return alarms, flags


def test_every_position_report_is_kept_with_accuracy_and_taximeter(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    start_shift(client, world)
    drive(client, world["d1"], clock, 5, CENTRUM["lat"], 1000.0)
    with SessionLocal() as db:
        reports = db.query(PositionReport).order_by(PositionReport.at).all()
        assert len(reports) == 5
        assert reports[-1].odometer_m == pytest.approx(1050) and reports[-1].accuracy_m in (4, 5, 6, 8)


def test_an_honest_car_raises_no_alarm(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    start_shift(client, world)
    drive(client, world["d1"], clock, 200, CENTRUM["lat"], 0.0)
    alarms, flags = check(clock)
    assert flags == [] and "gps_spoofing" not in alarms


def test_a_car_that_jumps_two_kilometres_raises_a_spoofing_alarm(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    start_shift(client, world)
    lat, odo = drive(client, world["d1"], clock, 180, CENTRUM["lat"], 0.0)
    # The GPS says the car is suddenly 2 km further on, but the taximeter moved 10 m
    drive(client, world["d1"], clock, 5, lat + 2000 / M_PER_DEG_LAT, odo)
    alarms, flags = check(clock)
    assert len(flags) == 1 and flags[0].source == "regler"
    alarm = alarms["gps_spoofing"]
    assert "GPS ser förfalskad ut" in alarm.message and "Bil 101" in alarm.message
    assert alarm.severity.value == "warning"      # no customer in the car
    overview = client.get("/api/traffic/overview", headers=world["operator"]).json()
    assert overview["gps_guard"]["on"] is True
    assert overview["cars"][0]["gps_flag"] == flags[0].reason


def test_flags_are_not_repeated_every_round(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    start_shift(client, world)
    lat, odo = drive(client, world["d1"], clock, 180, CENTRUM["lat"], 0.0)
    lat, odo = drive(client, world["d1"], clock, 3, lat + 2000 / M_PER_DEG_LAT, odo)
    check(clock)
    drive(client, world["d1"], clock, 3, lat, odo)
    _, flags = check(clock)
    assert len(flags) == 1


def test_without_a_taximeter_nothing_is_checked(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    start_shift(client, world)
    lat, odo = drive(client, world["d1"], clock, 180, CENTRUM["lat"], 0.0, odometer_on=False)
    drive(client, world["d1"], clock, 5, lat + 2000 / M_PER_DEG_LAT, odo, odometer_on=False)
    alarms, flags = check(clock)
    assert flags == [] and "gps_spoofing" not in alarms


def finish(client, world, clock, ride, **kw):
    client.post(f"/api/driver/rides/{ride['id']}/arrived", headers=world["d1"])
    client.post(f"/api/driver/rides/{ride['id']}/start", headers=world["d1"])
    lat, odo = drive(client, world["d1"], clock, kw.pop("seconds", 300), CENTRUM["lat"], 5000.0, **kw)
    response = client.post(f"/api/driver/rides/{ride['id']}/complete", headers=world["d1"])
    assert response.status_code == 200, response.text
    with SessionLocal() as db:
        return db.get(Ride, ride["id"])


def test_the_receipt_distance_comes_from_the_taximeter(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    ride, _ = drive_to_accepted(client, world)
    done = finish(client, world, clock, ride)
    assert done.distance_source == "taxameter"
    assert done.actual_distance_m == 2990      # 300 s at 10 m/s, from the first reading after the start
    assert done.gps_distance_m == pytest.approx(3000, rel=0.05)
    assert not done.gps_suspect
    receipt = client.get(f"/api/rides/{ride['id']}/receipt", headers=world["customer"]).json()
    assert receipt["distance_source"] == "taxameter" and receipt["distance_m"] == 2990


def test_a_ride_whose_gps_is_much_longer_than_the_taximeter_is_marked(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    ride, _ = drive_to_accepted(client, world)
    done = finish(client, world, clock, ride, fake_extra_m=1500)   # GPS says 4.5 km, the taximeter 3 km
    assert done.actual_distance_m == 2990 and done.distance_source == "taxameter"
    assert done.gps_suspect and "längre än taxameterns" in done.gps_note
    bookings = client.get("/api/admin/rides", headers=world["admin"]).json()
    assert next(b for b in bookings if b["id"] == ride["id"])["gps_suspect"] is True
    receipt = client.get(f"/api/rides/{ride['id']}/receipt", headers=world["customer"]).json()
    assert "gps_suspect" not in receipt and "gps_note" not in receipt    # never shown to the customer


def test_without_a_taximeter_the_receipt_uses_gps(client, world, monkeypatch):
    clock = Clock(monkeypatch)
    ride, _ = drive_to_accepted(client, world)
    done = finish(client, world, clock, ride, odometer_on=False)
    assert done.distance_source == "gps" and done.actual_distance_m == pytest.approx(3000, rel=0.05)


def test_a_broken_model_file_falls_back_to_the_rules(client, world, monkeypatch, tmp_path):
    from app.config import get_settings
    broken = tmp_path / "detectors.pkl"
    broken.write_bytes(b"not a model")
    monkeypatch.setattr(get_settings(), "gps_guard_model", str(broken))
    gps_guard.guard.reset()
    assert gps_guard.guard.status() == {"on": True, "installed": True, "model": False}


def test_gps_guard_can_be_switched_off(client, world, monkeypatch):
    from app.config import get_settings
    monkeypatch.setattr(get_settings(), "gps_guard", False)
    gps_guard.guard.reset()
    assert gps_guard.guard.status()["on"] is False
    with SessionLocal() as db:
        assert gps_guard.guard.run(db) == 0
