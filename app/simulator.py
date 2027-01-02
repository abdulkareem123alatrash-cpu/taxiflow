"""
Simulator – taxis driving in Sundsvall and customers booking them.

    python -m app.simulator                     8 cars, 30 bookings an hour
    python -m app.simulator --cars 12 --bookings-per-hour 60 --speed 4

Start the server first (uvicorn app.main:app) and run this from the same folder,
in a second window. It asks for the password you gave the demo accounts in
seed-demo (or reads it from the TAXIFLOW_DEMO_PASSWORD environment variable).

Everything goes through the real API, exactly like the apps:
  * each simulated car logs in as a demo driver, starts a shift, sends its GPS
    position, answers offers (most yes, some no, a few not at all), drives to
    the customer, waits, drives the trip and finishes it;
  * simulated customers (sim.kund01@demo.taxiflow.se …) get a price and book,
    sometimes for later, sometimes a larger car, and now and then cancel.

So watching the simulator is watching the real system: automatic dispatch,
offers timing out, receipts, the admin updating live. Cars drive in straight
lines (no road map), --speed makes them drive faster than real life.

Every car has a taximeter and a phone GPS with a few metres of noise. With
--spoofers N, N of the cars cheat with a GPS spoofing app, so GPS Guard has
something to catch:
  * while free, now and then the phone claims the car is standing at a popular
    place far away (to get the next customer there), then jumps back;
  * on a customer trip the phone zigzags sideways, so the GPS route gets longer
    than the one driven (the taximeter knows better).
    python -m app.simulator --spoofers 2 --speed 1
Stop with Ctrl+C: no new bookings are made and the cars finish the ride they
have, then end their shifts. Press Ctrl+C again to stop at once – unfinished
rides are then carried on by the next run.
"""

import argparse
import asyncio
import getpass
import math
import os
import random
import sys
import time
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta, timezone

import httpx
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError

from .db import SessionLocal
from .geo import PLACES, haversine_m
from .models import DriverProfile, Role, Shift, User

# Where people go in and around Sundsvall, and how popular each place is
HOTSPOTS = [
    ("Stora torget", 62.3912, 17.3069, 10), ("Sundsvall C", 62.3870, 17.3120, 9),
    ("Sundsvalls sjukhus", 62.4055, 17.2825, 6), ("Birsta", 62.4500, 17.3290, 6),
    ("Mittuniversitetet", 62.3925, 17.2850, 5), ("Södermalm", 62.3790, 17.2990, 4),
    ("Skönsberg", 62.4100, 17.3300, 3), ("Haga", 62.3990, 17.2930, 3),
    ("Nacksta", 62.3990, 17.2620, 3), ("Bosvedjan", 62.4210, 17.2560, 2),
    ("Alnö, Vi", 62.4170, 17.4060, 2), ("Njurunda", 62.3100, 17.3600, 2),
]
FAR_PLACES = [p for p in PLACES if p["name"].startswith(("Sundsvall-Timrå", "Timrå", "Kvissleby", "Härnösand"))]

CITY_KMH, ROAD_KMH, IDLE_KMH = 40, 80, 25
ARRIVE_M = 25                    # close enough to the stop to say "I'm here"
POLL_S, POSITION_S = 2, 2
GPS_NOISE_M = 3                  # a phone's GPS wanders a few metres
ZIGZAG_M = 35                    # how far sideways a cheating car's GPS swings on a trip
FAKE_STAND_S = (60, 180)         # how long a cheating car pretends to stand somewhere else
CUSTOMERS = 25

stats = {"booked": 0, "offers": 0, "accepted": 0, "declined": 0, "ignored": 0, "completed": 0,
         "cancelled": 0, "waits": [], "fakes": 0}
booked_at: dict[int, float] = {}
quiet = False


def say(text: str) -> None:
    if not quiet:
        print(f"{datetime.now():%H:%M:%S}  {text}", flush=True)


def jitter(lat: float, lon: float, metres: float, rng: random.Random) -> tuple[float, float]:
    angle, dist = rng.uniform(0, 2 * math.pi), rng.uniform(0, metres)
    return (lat + dist * math.cos(angle) / 111_200,
            lon + dist * math.sin(angle) / (111_200 * math.cos(math.radians(lat))))


def step_towards(lat: float, lon: float, tlat: float, tlon: float, metres: float) -> tuple[float, float, float]:
    """Move up to `metres` towards the target. Returns the new position and the heading."""
    dist = haversine_m(lat, lon, tlat, tlon)
    dy = (tlat - lat) * 111_200
    dx = (tlon - lon) * 111_200 * math.cos(math.radians(lat))
    heading = (math.degrees(math.atan2(dx, dy)) + 360) % 360
    if dist <= metres or dist == 0:
        return tlat, tlon, heading
    share = metres / dist
    return lat + (tlat - lat) * share, lon + (tlon - lon) * share, heading


def pick_hotspot(rng: random.Random) -> tuple[str, float, float]:
    name, lat, lon, _ = rng.choices(HOTSPOTS, weights=[h[3] for h in HOTSPOTS])[0]
    return name, lat, lon


class Api:
    """A logged-in user of the API (a driver or a customer)."""

    def __init__(self, base_url: str, email: str, password: str):
        self.http = httpx.AsyncClient(base_url=base_url, timeout=10)
        self.email, self.password = email, password
        self.token: str | None = None

    async def login(self) -> httpx.Response:
        response = await self.http.post("/api/auth/login", data={"username": self.email, "password": self.password})
        if response.status_code == 200:
            self.token = response.json()["access_token"]
        return response

    async def call(self, method: str, path: str, **kwargs) -> httpx.Response:
        for _ in range(2):
            response = await self.http.request(method, path, headers={"Authorization": f"Bearer {self.token}"}, **kwargs)
            if response.status_code != 401:
                return response
            await self.login()            # the 8-hour login ran out: log in again
        return response

    async def close(self) -> None:
        await self.http.aclose()


# ---------- Cars ----------

@dataclass
class Car:
    api: Api
    name: str
    rng: random.Random
    speed: float
    lat: float = 0.0
    lon: float = 0.0
    heading: float = 0.0
    car_number: int | None = None
    shift: dict | None = None
    ride: dict | None = None
    idle_target: tuple[float, float] | None = None
    decided: set = field(default_factory=set)
    wait_until: float = 0.0
    break_until: float = 0.0
    draining: bool = False          # stopping: finish the current ride, take no new ones
    spoofer: bool = False           # cheats with a GPS spoofing app
    odometer: float = 0.0           # the taximeter: metres really driven
    noise: list = field(default_factory=lambda: [0.0, 0.0])
    fake: tuple | None = None       # (lat, lon, until) while pretending to stand elsewhere
    zig: int = 1

    async def start(self, vehicle_id: int | None) -> bool:
        login = await self.api.login()
        if login.status_code != 200 or login.json().get("must_change_password"):
            say(f"Hoppar över {self.name}: kan inte logga in (eller måste byta lösenord först).")
            return False
        state = (await self.api.call("GET", "/api/driver/state")).json()
        if state["shift"] is None:
            if vehicle_id is None:
                return False
            response = await self.api.call("POST", "/api/driver/shift/start", json={"vehicle_id": vehicle_id})
            if response.status_code != 200:
                say(f"Hoppar över {self.name}: {response.json().get('detail')}")
                return False
            state = response.json()
        self.read_state(state)
        self.odometer = self.rng.uniform(2e7, 3e8)       # 20 000–300 000 km on the clock
        if self.shift.get("lat") is not None:
            self.lat, self.lon = self.shift["lat"], self.shift["lon"]
        else:
            _, hlat, hlon = pick_hotspot(self.rng)
            self.lat, self.lon = jitter(hlat, hlon, 1500, self.rng)
        if self.shift["status"] == "on_break":
            await self.api.call("POST", "/api/driver/status", json={"status": "available"})
        await self.send_position(0)
        say(f"Bil {self.car_number} ({self.name}) har börjat sitt pass.")
        return True

    def read_state(self, state: dict) -> None:
        self.shift, self.ride = state["shift"], state["ride"]
        if self.shift:
            self.car_number = self.shift["car_number"]

    def reported(self, kmh: float) -> tuple[float, float, float]:
        """What the phone says: the true position plus slowly wandering noise – or, for a
        cheating car, what the spoofing app makes it say. Speeds are real-time speeds
        (--speed included), the same clock the server and the taximeter go by."""
        self.noise = [0.8 * n + self.rng.gauss(0, GPS_NOISE_M * 0.6) for n in self.noise]
        north, east = self.noise
        speed = kmh * self.speed
        status = self.ride["status"] if self.ride else None
        if self.spoofer and status == "on_trip" and kmh:
            # Zigzag across the road: each report a bit to the other side
            self.zig = -self.zig
            side = math.radians(self.heading + 90)
            north += self.zig * ZIGZAG_M * math.cos(side)
            east += self.zig * ZIGZAG_M * math.sin(side)
        elif self.spoofer and status is None and self.shift and self.shift["status"] == "available":
            now = time.monotonic()
            if self.fake and now > self.fake[2]:
                say(f"Bil {self.car_number} (fuskar): GPS:en hoppar tillbaka till där bilen faktiskt är.")
                self.fake = None
            elif self.fake is None and self.rng.random() < 0.04:
                name, hlat, hlon = pick_hotspot(self.rng)
                if haversine_m(self.lat, self.lon, hlat, hlon) > 1500:
                    flat, flon = jitter(hlat, hlon, 100, self.rng)
                    self.fake = (flat, flon, now + self.rng.uniform(*FAKE_STAND_S) / self.speed)
                    stats["fakes"] += 1
                    say(f"Bil {self.car_number} (fuskar): GPS:en säger att bilen står vid {name}.")
            if self.fake:
                lat, lon = self.fake[0], self.fake[1]
                return (lat + north / 111_200, lon + east / (111_200 * math.cos(math.radians(lat))), 0.0)
        else:
            self.fake = None
        lat = self.lat + north / 111_200
        lon = self.lon + east / (111_200 * math.cos(math.radians(self.lat)))
        return lat, lon, max(0.0, speed + self.rng.gauss(0, 1.5)) if speed else 0.0

    async def send_position(self, kmh: float) -> None:
        lat, lon, speed = self.reported(kmh)
        await self.api.call("POST", "/api/driver/position",
                            json={"lat": lat, "lon": lon, "heading": round(self.heading), "speed_kmh": round(speed, 1),
                                  "accuracy_m": self.rng.choice([3, 4, 5, 6, 8, 10]),
                                  "odometer_m": round(self.odometer, 1)})

    async def step(self, path: str, label: str) -> None:
        response = await self.api.call("POST", path)
        if response.status_code == 200:
            self.read_state(response.json())
        else:
            say(f"Bil {self.car_number}: kunde inte {label} – {response.json().get('detail')}")
            await self.refresh()

    async def refresh(self) -> None:
        self.read_state((await self.api.call("GET", "/api/driver/state")).json())

    async def answer_offer(self, ride: dict) -> None:
        self.decided.add(ride["id"])
        stats["offers"] += 1
        await asyncio.sleep(self.rng.uniform(2, 7))          # a moment to read the offer
        choice = self.rng.random()
        trip = f"resa {ride['id']} ({ride['pickup_address']} → {ride['dropoff_address']})"
        if choice < 0.04:
            stats["ignored"] += 1
            say(f"Bil {self.car_number} svarar inte på {trip} – erbjudandet går vidare efter 30 s.")
            return
        if choice < 0.12:
            stats["declined"] += 1
            say(f"Bil {self.car_number} tackar nej till {trip}.")
            await self.step(f"/api/driver/rides/{ride['id']}/decline", "tacka nej")
            return
        await self.step(f"/api/driver/rides/{ride['id']}/accept", "acceptera")
        if self.ride and self.ride["status"] == "accepted":
            stats["accepted"] += 1
            if ride["id"] in booked_at:
                stats["waits"].append(time.monotonic() - booked_at[ride["id"]])
            eta = self.ride.get("eta_s") or 0
            say(f"Bil {self.car_number} tar {trip}, framme om ca {max(1, round(eta / 60))} min.")

    def drive(self, tlat: float, tlon: float, dt: float, kmh_city: float = CITY_KMH) -> float:
        far = haversine_m(self.lat, self.lon, tlat, tlon) > 3000
        kmh = ROAD_KMH if far and kmh_city == CITY_KMH else kmh_city
        before = self.lat, self.lon
        self.lat, self.lon, self.heading = step_towards(self.lat, self.lon, tlat, tlon, kmh / 3.6 * self.speed * dt)
        self.odometer += haversine_m(*before, self.lat, self.lon)
        return kmh

    async def run(self) -> None:
        last_poll = last_position = 0.0
        last = time.monotonic()
        while True:
            await asyncio.sleep(1)
            now = time.monotonic()
            dt, last = now - last, now
            if now - last_poll >= POLL_S:
                await self.refresh()
                last_poll = now
            if self.shift is None:
                return
            kmh = 0.0
            ride = self.ride
            if self.draining and (ride is None or ride["status"] == "assigned"):
                if ride is not None:
                    await self.api.call("POST", f"/api/driver/rides/{ride['id']}/decline")
                await self.api.call("POST", "/api/driver/shift/end")
                say(f"Bil {self.car_number} avslutade passet.")
                self.shift = None
                return
            if ride and ride["status"] == "assigned" and ride["id"] not in self.decided:
                asyncio.create_task(self.answer_offer(ride))
            elif ride and ride["status"] == "accepted":
                kmh = self.drive(ride["pickup_lat"], ride["pickup_lon"], dt)
                if haversine_m(self.lat, self.lon, ride["pickup_lat"], ride["pickup_lon"]) < ARRIVE_M:
                    await self.send_position(0)
                    await self.step(f"/api/driver/rides/{ride['id']}/arrived", "säga framme")
                    self.wait_until = now + self.rng.uniform(5, 15) / self.speed
            elif ride and ride["status"] == "arrived":
                if now >= self.wait_until:
                    await self.step(f"/api/driver/rides/{ride['id']}/start", "starta resan")
            elif ride and ride["status"] == "on_trip":
                kmh = self.drive(ride["dropoff_lat"], ride["dropoff_lon"], dt)
                if haversine_m(self.lat, self.lon, ride["dropoff_lat"], ride["dropoff_lon"]) < ARRIVE_M:
                    await self.send_position(0)
                    await self.step(f"/api/driver/rides/{ride['id']}/complete", "avsluta")
                    if self.ride is not None:
                        continue
                    stats["completed"] += 1
                    say(f"Bil {self.car_number} lämnade av kunden vid {ride['dropoff_address']} – "
                        f"{ride['price_ore'] // 100} kr.")
                    self.idle_target = None
                    if self.rng.random() < 0.06:
                        self.break_until = now + self.rng.uniform(60, 180) / self.speed
                        await self.api.call("POST", "/api/driver/status", json={"status": "on_break"})
                        say(f"Bil {self.car_number} tar rast.")
            elif self.shift["status"] == "on_break":
                if now >= self.break_until:
                    await self.api.call("POST", "/api/driver/status", json={"status": "available"})
                    say(f"Bil {self.car_number} är tillbaka från rasten.")
            elif self.shift["status"] == "available":
                # Free: drive slowly to a taxi rank near a popular place and wait there
                if self.idle_target is None or self.rng.random() < 0.003:
                    _, hlat, hlon = pick_hotspot(self.rng)
                    self.idle_target = jitter(hlat, hlon, 300, self.rng)
                if haversine_m(self.lat, self.lon, *self.idle_target) > 10:
                    kmh = self.drive(*self.idle_target, dt, IDLE_KMH)
            # Every 2 s, standing or not: GPS Guard needs a steady stream to compare with the taximeter
            if now - last_position >= POSITION_S:
                await self.send_position(kmh)
                last_position = now

    async def stop(self) -> None:
        if self.shift is None:            # already ended its shift while finishing up
            await self.api.close()
            return
        try:
            await self.refresh()
            if self.ride and self.ride["status"] == "assigned":
                await self.api.call("POST", f"/api/driver/rides/{self.ride['id']}/decline")
                await self.refresh()
            if self.ride is None:
                await self.api.call("POST", "/api/driver/shift/end")
                say(f"Bil {self.car_number} avslutade passet.")
            else:
                say(f"Bil {self.car_number} hann inte köra klart resa {self.ride['id']} – "
                    "den fortsätter nästa gång du startar simulatorn.")
        except httpx.HTTPError:
            pass
        await self.api.close()


# ---------- Customers ----------

class Customers:
    def __init__(self, base_url: str, password: str, per_hour: float, rng: random.Random):
        self.base_url, self.password, self.per_hour, self.rng = base_url, password, per_hour, rng
        self.people: list[Api] = []

    async def setup(self) -> None:
        for n in range(1, CUSTOMERS + 1):
            api = Api(self.base_url, f"sim.kund{n:02d}@demo.taxiflow.se", self.password)
            if (await api.login()).status_code != 200:
                response = await api.http.post("/api/customers/register", json={
                    "full_name": f"Simulerad Kund {n:02d}", "email": api.email,
                    "phone": f"0700-{n:06d}", "password": self.password})
                if response.status_code != 201:
                    await api.close()
                    continue
                api.token = response.json()["access_token"]
            self.people.append(api)
        say(f"{len(self.people)} simulerade kunder är redo.")

    def trip(self) -> tuple[dict, dict]:
        roll = self.rng.random()
        if roll < 0.12:                       # to or from the airport and nearby towns
            place = self.rng.choice(FAR_PLACES)
            far = {"address": place["name"], "lat": place["lat"], "lon": place["lon"]}
            name, lat, lon = pick_hotspot(self.rng)
            lat, lon = jitter(lat, lon, 600, self.rng)
            local = {"address": f"Nära {name}, Sundsvall", "lat": lat, "lon": lon}
            return (local, far) if self.rng.random() < 0.5 else (far, local)
        while True:                           # within Sundsvall, at least 500 m
            (a, alat, alon), (b, blat, blon) = pick_hotspot(self.rng), pick_hotspot(self.rng)
            alat, alon = jitter(alat, alon, 600, self.rng)
            blat, blon = jitter(blat, blon, 600, self.rng)
            if a != b and haversine_m(alat, alon, blat, blon) > 500:
                break
        return ({"address": f"Nära {a}, Sundsvall", "lat": alat, "lon": alon},
                {"address": f"Nära {b}, Sundsvall", "lat": blat, "lon": blon})

    def passengers_and_class(self) -> tuple[int, str]:
        roll = self.rng.random()
        if roll < 0.02:
            return self.rng.randint(5, 7), "storbil"
        if roll < 0.04:
            return 1, "rullstol"
        passengers = self.rng.choices([1, 2, 3, 4], weights=[70, 20, 6, 4])[0]
        return passengers, "kombi" if self.rng.random() < 0.1 else "standard"

    async def book_one(self) -> None:
        self.rng.shuffle(self.people)
        for customer in self.people:
            if (await customer.call("GET", "/api/rides/active")).json() is None:
                break
        else:
            say("Alla simulerade kunder är redan ute och åker – hoppar över en bokning.")
            return
        pickup, dropoff = self.trip()
        passengers, vehicle_class = self.passengers_and_class()
        body = {"pickup": pickup, "dropoff": dropoff, "passengers": passengers}
        later = self.rng.random() < 0.08
        if later:
            body["pickup_at"] = (datetime.now(timezone.utc) + timedelta(minutes=self.rng.randint(20, 45))).isoformat()
        quote = await customer.http.post("/api/quotes", json=body)
        if quote.status_code != 200:
            return
        option = next((o for o in quote.json()["options"] if o["vehicle_class"] == vehicle_class), None)
        if option is None:
            return
        response = await customer.call("POST", "/api/rides", json={"quote_token": option["quote_token"]})
        if response.status_code != 201:
            return
        ride = response.json()
        stats["booked"] += 1
        when = "för senare" if later else "nu"
        if not later:
            booked_at[ride["id"]] = time.monotonic()
        say(f"Ny bokning {when}: resa {ride['id']}, {pickup['address']} → {dropoff['address']}, "
            f"{passengers} pers., {vehicle_class}, {ride['price_ore'] // 100} kr.")
        if self.rng.random() < 0.03:
            asyncio.create_task(self.maybe_cancel(customer, ride["id"]))

    async def maybe_cancel(self, customer: Api, ride_id: int) -> None:
        await asyncio.sleep(self.rng.uniform(10, 40))
        response = await customer.call("POST", f"/api/rides/{ride_id}/cancel", json={"reason": "Simulerad avbokning"})
        if response.status_code == 200:
            stats["cancelled"] += 1
            say(f"Kunden avbokade resa {ride_id}.")

    async def run(self) -> None:
        while True:
            await asyncio.sleep(self.rng.expovariate(self.per_hour / 3600))
            try:
                await self.book_one()
            except httpx.HTTPError as error:
                say(f"Bokningen misslyckades: {error}")

    async def close(self) -> None:
        for api in self.people:
            await api.close()


# ---------- Start ----------

def demo_drivers(count: int) -> list[str]:
    """Active demo drivers with a valid licence that nobody else is driving right now."""
    fresh = datetime.now(timezone.utc) - timedelta(seconds=60)
    with SessionLocal() as db:
        drivers = db.scalars(select(User).join(DriverProfile, DriverProfile.user_id == User.id).where(
            User.role == Role.driver, User.is_active.is_(True), User.email.like("%@demo.taxiflow.se"),
            DriverProfile.taxi_license_expires >= date.today()).order_by(DriverProfile.driver_number)).all()
        chosen = []
        for driver in drivers:
            shift = db.scalar(select(Shift).where(Shift.driver_id == driver.id, Shift.ended_at.is_(None)))
            position_at = shift.position_at if shift else None
            if position_at is not None and position_at.tzinfo is None:
                position_at = position_at.replace(tzinfo=timezone.utc)
            if position_at and position_at > fresh:
                continue                      # someone is driving this one in the driver app
            chosen.append(driver.email)
            if len(chosen) == count:
                break
        return chosen


async def simulate(args, password: str) -> None:
    rng = random.Random(args.seed)
    async with httpx.AsyncClient(base_url=args.url, timeout=5) as http:
        try:
            await http.get("/api/health")
        except httpx.HTTPError:
            sys.exit(f"Når inte servern på {args.url}. Starta den först med: uvicorn app.main:app")

    try:
        emails = demo_drivers(args.cars)
    except SQLAlchemyError:
        sys.exit("Hittar inte databasen. Kör simulatorn från samma mapp som servern (där .env och taxiflow.db finns).")
    if not emails:
        sys.exit("Hittar inga lediga demoförare. Kör först: python -m app.cli seed-demo")
    cars: list[Car] = []
    free_vehicles: list[dict] | None = None
    wrong_password = 0
    for email in emails:
        car = Car(Api(args.url, email, password), email.split("@")[0].replace(".", " ").title(),
                  random.Random(rng.random()), args.speed, spoofer=len(cars) < args.spoofers)
        vehicle_id = None
        login = await car.api.login()
        wrong_password += login.status_code == 401
        if login.status_code == 200:
            if free_vehicles is None:
                free_vehicles = (await car.api.call("GET", "/api/driver/vehicles")).json()
            state = (await car.api.call("GET", "/api/driver/state")).json()
            if state["shift"] is None and free_vehicles:
                vehicle_id = free_vehicles.pop(0)["id"]
        if await car.start(vehicle_id):
            cars.append(car)
        else:
            await car.api.close()
    if not cars and wrong_password == len(emails):
        sys.exit("Kunde inte logga in som demoförare. Stämmer demolösenordet?")
    if not cars:
        sys.exit("Ingen bil kunde starta. Finns det lediga bilar?")
    cheats = [c for c in cars if c.spoofer]
    if cheats:
        print(f"\nFuskar med GPS:en: {', '.join(f'bil {c.car_number} ({c.name})' for c in cheats)}. "
              "Se larmen i trafikledningen.", flush=True)

    customers = Customers(args.url, password, args.bookings_per_hour, random.Random(rng.random()))
    if args.bookings_per_hour > 0:
        await customers.setup()

    print(f"\nSimulatorn kör: {len(cars)} bilar, ca {args.bookings_per_hour:g} bokningar i timmen, "
          f"{args.speed:g} gånger verklig hastighet.\n"
          "Öppna admin → Bokningar och se till att Automatisk utdelning är på. Stoppa med Ctrl+C.\n", flush=True)
    car_tasks = [asyncio.create_task(car.run()) for car in cars]
    booking_task = asyncio.create_task(customers.run()) if args.bookings_per_hour > 0 else None
    try:
        await asyncio.wait(car_tasks)     # (not gather: that would cancel the cars too)
    except asyncio.CancelledError:
        # First Ctrl+C: no new bookings, cars finish the ride they have and end their shifts
        if booking_task:
            booking_task.cancel()
        for car in cars:
            car.draining = True
        busy = sum(1 for car in cars if car.ride and car.ride["status"] != "assigned")
        print(f"\nStoppar: inga nya bokningar. {busy} bilar kör klart sina resor först "
              "(högst 3 min). Tryck Ctrl+C igen för att avbryta direkt.\n", flush=True)
        await asyncio.wait(car_tasks, timeout=180)
    finally:
        for task in car_tasks + ([booking_task] if booking_task else []):
            task.cancel()
        await asyncio.gather(*(car.stop() for car in cars), return_exceptions=True)
        await customers.close()
        waits = stats["waits"]
        average = f"{sum(waits) / len(waits):.0f} s" if waits else "–"
        print(f"\nBokningar: {stats['booked']}  Erbjudanden: {stats['offers']}  Accepterade: {stats['accepted']}  "
              f"Nej: {stats['declined']}  Obesvarade: {stats['ignored']}  Klara resor: {stats['completed']}  "
              f"Avbokade: {stats['cancelled']}  Falska GPS-positioner: {stats['fakes']}\nSnittid från bokning till att en bil tackat ja: {average}")


def main() -> None:
    global quiet
    parser = argparse.ArgumentParser(prog="python -m app.simulator", description="Simulerade taxibilar och kunder.")
    parser.add_argument("--cars", type=int, default=8, help="antal bilar (standard 8)")
    parser.add_argument("--bookings-per-hour", type=float, default=30, help="bokningar i timmen (0 = inga)")
    parser.add_argument("--speed", type=float, default=3, help="hur många gånger fortare än verkligheten bilarna kör")
    parser.add_argument("--url", default="http://127.0.0.1:8000", help="serverns adress")
    parser.add_argument("--seed", type=int, default=None, help="samma tal ger samma förlopp")
    parser.add_argument("--quiet", action="store_true", help="skriv bara sammanfattningen")
    parser.add_argument("--spoofers", type=int, default=0,
                        help="så många av bilarna fuskar med GPS:en (för GPS Guard, standard 0)")
    args = parser.parse_args()
    quiet = args.quiet
    if not 1 <= args.cars <= 50 or not 0.5 <= args.speed <= 20:
        sys.exit("--cars ska vara 1–50 och --speed 0,5–20.")
    if not 0 <= args.spoofers <= args.cars:
        sys.exit("--spoofers ska vara 0 till antalet bilar.")

    password = os.environ.get("TAXIFLOW_DEMO_PASSWORD")
    if not password:
        if not sys.stdin.isatty():      # e.g. in Docker: nobody can type the password
            sys.exit("Sätt TAXIFLOW_DEMO_PASSWORD till lösenordet du gav demokontona (i .env för Docker).")
        password = getpass.getpass("Demokontonas lösenord: ")
    try:
        asyncio.run(simulate(args, password))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
