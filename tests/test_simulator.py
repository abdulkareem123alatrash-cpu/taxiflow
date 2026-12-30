"""Step 4: the simulator's driving maths and the trips it makes up."""

import random

import pytest

from app import geo
from app.simulator import Customers, jitter, step_towards

CENTRUM = (62.3912, 17.3069)


def test_a_step_moves_exactly_that_far_towards_the_target():
    lat, lon, _ = step_towards(*CENTRUM, 62.4500, 17.3290, 100)
    assert geo.haversine_m(*CENTRUM, lat, lon) == pytest.approx(100, rel=0.01)
    assert geo.haversine_m(lat, lon, 62.4500, 17.3290) < geo.haversine_m(*CENTRUM, 62.4500, 17.3290)


def test_the_last_step_lands_on_the_target():
    assert step_towards(*CENTRUM, 62.3913, 17.3069, 500)[:2] == (62.3913, 17.3069)


@pytest.mark.parametrize("target, heading", [((62.40, 17.3069), 0), ((62.3912, 17.33), 90),
                                             ((62.38, 17.3069), 180), ((62.3912, 17.28), 270)])
def test_heading_points_the_way_the_car_drives(target, heading):
    assert step_towards(*CENTRUM, *target, 10)[2] == pytest.approx(heading, abs=1)


def test_jitter_stays_within_its_radius():
    rng = random.Random(1)
    for _ in range(200):
        assert geo.haversine_m(*CENTRUM, *jitter(*CENTRUM, 600, rng)) <= 601


def test_made_up_trips_are_inside_the_service_area_and_go_somewhere():
    customers = Customers("http://test", "x" * 10, 30, random.Random(3))
    for _ in range(300):
        pickup, dropoff = customers.trip()
        for point in (pickup, dropoff):
            assert geo.in_service_area(point["lat"], point["lon"])
            assert len(point["address"]) >= 2
        assert geo.haversine_m(pickup["lat"], pickup["lon"], dropoff["lat"], dropoff["lon"]) > 500


def test_made_up_passengers_fit_the_car_type():
    customers = Customers("http://test", "x" * 10, 30, random.Random(5))
    seen = set()
    for _ in range(1000):
        passengers, vehicle_class = customers.passengers_and_class()
        seen.add(vehicle_class)
        assert 1 <= passengers <= (7 if vehicle_class == "storbil" else 4)
    assert seen == {"standard", "kombi", "storbil", "rullstol"}
