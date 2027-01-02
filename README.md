# TaxiFlow

[![Tests](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml/badge.svg)](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml)

**A complete taxi system for Sundsvall and Västernorrland:** customers book at a fixed price, drivers get rides on their phone, and every booking is dispatched automatically to the nearest free car, usually in under a second. Traffic control watches it all on a live map, and the system falls back to manual dispatch by itself if the automation fails.

Built in six steps with **Python, FastAPI, PostgreSQL and WebSockets**, with plain JavaScript web apps and 152 automated tests. It also checks every car's GPS for spoofing with [GPS Guard](https://github.com/abdulkareem123alatrash-cpu/gps-guard), a machine learning project of mine. The taxi company, drivers and cars are invented, so the system can be tried in five minutes with a simulator (see [Try it](#try-it)).

![Traffic control: cars as roof signs coloured by status, a selected ride with customer, trip and price](docs/screenshots/trafikledning.png)

## What it does

| Part | For | What it does |
|---|---|---|
| **Customer app** `/app/` | Customers | Fixed price and comparison price before booking, book now or later, follow the car on the map, receipt |
| **Driver app** `/driver/` | Drivers | Shifts, ride offers with a 30-second timer, GPS position, navigation, receipts |
| **Automatic dispatch** | The system | Sends each booking to the best free car, fairly, and saves why it chose that car |
| **Traffic control** `/traffic/` | Traffic controllers | Live map of every car, alarms, manual dispatch, fallback mode |
| **Admin** `/admin/` | The company | Drivers, cars, prices, staff, bookings, statistics, audit log |
| **GPS Guard** | Traffic control | Compares each car's GPS with its taximeter and raises an alarm when the GPS looks spoofed |
| **Simulator** | Demo and load test | Taxis driving and customers booking through the real API, optionally with cheating drivers |

## What this project shows

- **A real-time system end to end.** One action shows up everywhere at once over WebSockets: a booking appears in traffic control, the offer reaches the driver's phone and the car moves on the customer's map.
- **An algorithm that can explain itself.** Dispatch picks the nearest car in driving time, with a capped bonus for cars that have waited long. Every offer is saved with its reasons, so "why did that car get the ride?" always has an answer.
- **Built for failure.** Alarms rise and resolve by themselves. A watchdog notices if the background job stops. In fallback mode the system switches to manual dispatch and waits for a person before switching back.
- **Correct under concurrency.** Database rules guarantee one driver per car and one open alarm per problem. Row locks in the dispatcher stop a ride from being offered twice, or offered just after the customer cancelled it.
- **Machine learning in a running system.** TaxiFlow keeps every position report and hands the last ten minutes of each car to GPS Guard a few times a minute. Receipts take their distance from the taximeter, not from the phone, and rides where the GPS route is much longer than the distance actually driven are marked for traffic control.
- **Rules from the real world.** Comparison price by Transportstyrelsen's rules (TSFS 2013:41), 6 % VAT on receipts, driver licence checks, and an audit log of who changed what.
- **Tested and shipped.** 152 pytest tests run against PostgreSQL in GitHub Actions on every push. Another CI job builds the Docker image and starts the whole system. The simulator was load-tested with 12 cars and 600 bookings an hour.

## Screenshots

| Customer app | Driver app | Receipt |
|---|---|---|
| ![Customer app: the car is on its way, with driver, plate and arrival time](docs/screenshots/kundapp.png) | ![Driver app: a new ride offer with a 30-second countdown](docs/screenshots/forarapp.png) | ![Receipt with distance, time, car, driver number and VAT](docs/screenshots/kvitto.png) |

**Fallback mode:** the automatic dispatch failed three times in a row (here on purpose, with *Testa reservläget*), so the system switched to manual dispatch and says why.

![Fallback mode: a red banner with the time, the reason and a button to go back to automatic dispatch](docs/screenshots/reservlage.png)

**Statistics:** rides, revenue, waiting times, how well dispatch works, the busiest cars and places.

![Statistics: key figures, rides per day, bookings per hour of the day, cars and places](docs/screenshots/statistik.png)

## Architecture

```mermaid
flowchart LR
    subgraph apps["Web apps (plain HTML, CSS, JavaScript)"]
        C["Customer app"]
        D["Driver app"]
        T["Traffic control"]
        A["Admin"]
    end
    S["Simulator"]
    API["FastAPI<br/>REST + WebSocket"]
    DB[("PostgreSQL")]
    R["Background round every 3 s<br/>expire offers, dispatch, alarms"]
    W["Watchdog"]

    C & D & T & A <--> API
    S -->|same API as the apps| API
    API <--> DB
    R <--> DB
    API -.->|doorbell: run now| R
    W -.->|has it stopped?| R
```

- **One source of truth for every status change:** [`app/rides.py`](app/rides.py) owns the ride's life (booked → offered → accepted → arrived → on trip → completed). Routers only call it, and every step is saved as a ride event.
- **The background round** ([`app/monitor.py`](app/monitor.py)) gives back unanswered offers, runs the dispatcher ([`app/dispatcher.py`](app/dispatcher.py)) and checks for alarms. A "doorbell" wakes it at once on a new booking, a free car or a declined offer.
- **Real time:** one WebSocket per app, with a channel per user and one for staff. Messages are published after the database commit, so nobody sees a change that was rolled back.

## Try it

### On Windows, no Docker (SQLite)

```cmd
pip install -r requirements-dev.txt
python -m app.cli create-admin din@epost.se --name "Ditt Namn"
python -m app.cli seed-demo
uvicorn app.main:app --reload
```

`seed-demo` adds 16 invented drivers, 12 cars, a traffic-control account (`operator@demo.taxiflow.se`) and an example price list. You choose the password for the demo accounts.

**A five-minute tour:**

1. Start the simulator in a second window: `python -m app.simulator`. Add `--spoofers 2` to make two of the drivers cheat with their GPS (see [GPS Guard](#gps-guard-spoofed-gps)).
2. Open traffic control at http://127.0.0.1:8000/traffic/ and watch bookings come in and cars take them.
3. Click a car or a ride to see the details. As admin, choose *Testa reservläget* in the menu to watch fallback mode start, then press *Återgå till automatik*.
4. Book a ride yourself in the customer app at http://127.0.0.1:8000/app/ and follow the car.
5. See the numbers in admin at http://127.0.0.1:8000/admin/ under *Statistik*.

To drive a car yourself, open the driver app at http://127.0.0.1:8000/driver/ and log in as a demo driver the simulator isn't using. Turn on *Testläge* in the menu and click the map: the car drives itself. In test mode the app also pretends to have a taximeter, so a click on the map far away is a jump the taximeter never saw, and GPS Guard raises an alarm. The API documentation, where you can try every endpoint in the browser, is at http://127.0.0.1:8000/docs.

### With Docker (PostgreSQL)

```bash
docker compose up --build --detach
docker compose run --rm api python -m app.cli create-admin you@example.com
docker compose run --rm api python -m app.cli seed-demo
docker compose --profile demo up --detach     # the simulator too (set TAXIFLOW_DEMO_PASSWORD in .env)
```

Settings come from a `.env` file (see [`.env.example`](.env.example)). The API container has a health check, and the API waits until the database is ready.

### Tests

```bash
pytest -q
```

To run them against PostgreSQL, set `TEST_DATABASE_URL`, for example
`postgresql+psycopg2://postgres:postgres@localhost:5432/taxiflow_test`.

## How it was built: six steps

- [x] **Step 1:** database, accounts and admin
- [x] **Step 2:** pricing engine and customer booking
- [x] **Step 3:** driver app and real-time updates (WebSockets)
- [x] **Step 4:** automatic dispatch and a simulator with cars driving in Västernorrland
- [x] **Step 5:** traffic control, monitoring and fallback to manual dispatch
- [x] **Step 6:** statistics, ending dead shifts, Docker with one command, this README
- [x] **Then:** [GPS Guard](#gps-guard-spoofed-gps) live: spoofed-GPS alarms and receipts from the taximeter

### Step 1: what is built

- **Roles:** admin, operator (traffic control), driver and customer. Every endpoint checks the role.
- **Driver accounts** start **inactive**. An admin activates them after checking the taxi driver licence (*taxiförarlegitimation*). A driver with an expired licence can neither be activated nor log in.
- **Deactivation takes effect at once:** a deactivated driver's existing login token stops working on the next request.
- **Temporary passwords** are generated, shown once to the admin, stored only as a bcrypt hash, and must be changed at first login.
- **Cars** with car number, Swedish registration (validated as `ABC123` / `ABC12D`), class (standard, kombi, storbil, wheelchair), seats and taximeter serial number.
- **Audit log** of every login and change, with who did it and why.
- **Login protection:** 5 failed attempts lock the account for 10 minutes.
- **Admin web app** in plain HTML, CSS and JavaScript.
- **Health endpoint** `/api/health` – the base for the monitoring in step 5.

### Step 2: what is built

**Pricing engine** ([`app/pricing.py`](app/pricing.py))
- One tariff per vehicle class and period: *dag* (weekdays 06–19) and *kväll/helg* (other times, Swedish time zone).
- `price = start fee + km × per km + minutes × per minute`, never below the minimum fare, rounded to whole kronor.
- **Comparison price** (*jämförpris*) = a 10 km ride taking 15 minutes, start fee and VAT included – as defined in TSFS 2013:41. Shown in the app, the price list and admin.
- **Fixed price before booking.** The quote is a **signed token** valid for 10 minutes, so a customer cannot change the price on the way.
- Route distance and time: an offline estimate (straight line × 1.3 road factor, city and road speeds), or real roads from an OSRM server with `ROUTER=osrm`. If OSRM does not answer, the estimate is used so quotes always work.
- Service area: Västernorrland. Popular places such as Sundsvall C and Midlanda airport are built in.

**Customer app** at `/app/` – an installable web app (PWA)
- Choose pickup and destination by address search (OpenStreetMap Nominatim, on Enter – no search-as-you-type, as its rules require), popular places, "my position", or by clicking the map.
- Book now or for later (up to 30 days ahead), 1–8 passengers; only car types that fit are offered.
- See a fixed price and the comparison price for every car type, log in or create an account, book, see and cancel your rides.
- Price list page with every tariff and comparison price.

**Admin:** a *Bokningar* tab (all bookings, waiting rides, booked value) and a *Priser* tab (change tariffs with a live preview of the new comparison price; old and new values are written to the audit log).

```
Customer app ──POST /api/quotes──> pricing engine ──> signed fixed price (10 min)
     │
     └──POST /api/rides + quote token──> signature checked ──> ride saved as "booked"
```

### Step 3: what is built

**Driver app** at `/driver/` – an installable web app with a dark theme for night driving
- Log in, change the temporary password, choose a car and **start a shift**. One car per driver and one driver per car at a time – enforced by the database itself (partial unique indexes), not only by the code.
- Status: available, on break, busy. The phone sends its **GPS position** (at most every 4 seconds or 30 metres) and keeps the screen on while driving.
- **Ride offers** with a 30-second countdown: accept or decline. A declined or expired offer goes back to the queue; a background job gives them back after 30 seconds.
- The ride in steps: drive to pickup → *I'm here* → *Start ride* → *Finish*, with a **Navigate** button (opens the phone's map app), **Call the customer** and **Customer didn't show**. The customer's first name and phone number are shown only while the driver has the ride.
- Today's rides and earnings on the start screen.
- **Test mode:** click the map to place the car; it then drives itself to the next stop, so the whole flow can be tested on a computer.

**Ride rules** ([`app/rides.py`](app/rides.py)) – one place owns every status change:

```
booked ──offer──> assigned ──accept──> accepted ──> arrived ──> on_trip ──> completed
   ^                 │                    │            │
   └──decline/30 s───┘          cancel ───┘            └──> no_show
```

- A car only gets rides it can take: a standard ride can go to a standard car or a kombi; storbil and wheelchair rides need that class.
- Every step is saved as a **ride event** (who, when, which car), so a ride's whole history can be shown.
- **Receipt** with receipt number (`TF-20261230-000123`), company and org. number, from/to, start and end time, driven distance (measured from the car's GPS), travel time, car, registration, driver number, price and 6 % VAT. Printable from the customer app.

**Real time** ([`app/realtime.py`](app/realtime.py)) – one WebSocket per app at `/ws`
- The customer sees *Car on the way → The car is here → On the way → Arrived*, the driver's first name, the car's plate and model, an ETA, and the car moving on the map.
- The driver gets offers instantly (with polling every 10 seconds as a fallback if the connection drops).
- Admin and operators see bookings update live and can **send a ride to a car by hand** (*Skicka till bil*, cars sorted by distance) – the base for the fallback mode in step 5. Manual dispatch is written to the audit log.

**Upgrades without losing data:** new columns are added to an existing database at start-up, so step 1–2 data keeps working.

### Step 4: what is built

**Automatic dispatch** ([`app/dispatcher.py`](app/dispatcher.py)) – every booking is offered to the best free car, usually within a second of booking.

How the best car is chosen:
1. **Only cars that can take the ride:** on a shift, free, the right class, enough seats, a driver whose licence is still valid, and a GPS position from the last two minutes.
2. **Not a car that just said no:** a car that declined the ride, or let the offer run out, is not asked again for five minutes.
3. **Nearest in time wins:** the estimated driving time to the customer.
4. **Fairness:** each minute a car has been waiting for a ride counts as 20 seconds nearer, at most 5 minutes. A car that has waited half an hour at the rank beats one that just finished a ride a minute nearer, but never a car that is much nearer.
5. **Not too far:** no car more than 40 minutes away, so the customer waits for a nearer car instead.

```
new booking ─┐                                        ┌─> accepted ─> driving
car is free ─┼─> doorbell ─> dispatcher ─> offer (30 s) ┤
offer "no"  ─┘   (or every 3 s)                       └─> no / no answer ─> next car
```

- **Rides booked for later** are dispatched 15 minutes before pickup.
- **Every offer is saved with its reasons:** driving time, fairness bonus, and how many cars were considered. Traffic control can always answer "why did that car get the ride?".
- **No double offers:** each car gets at most one offer per round, and the ride and the car are locked in the database while the offer is made. A customer cancelling, or a traffic controller sending the ride by hand at the same moment, can't collide with it.
- **A doorbell instead of waiting:** a new booking, a freed car or a declined offer wakes the dispatcher at once. Otherwise it runs every 3 seconds.
- **On/off switch** in admin under *Bokningar*, with free cars, waiting rides and the longest wait shown live. Switching it off or on is written to the audit log. When it is off, bookings are sent by hand with *Skicka till bil*. This is the base for the fallback mode in step 5.

**Simulator** ([`app/simulator.py`](app/simulator.py)) – a taxi company in miniature, for demos and load testing.

```bash
python -m app.simulator                                   # 8 cars, 30 bookings an hour, 3× speed
python -m app.simulator --cars 12 --bookings-per-hour 120 --speed 5
```

- **Cars:** each simulated car logs in as a demo driver, starts a shift and sends its GPS position. Most offers get a yes, some a no, a few no answer at all, so offers time out and go to the next car. A car drives to the customer, waits, drives the trip and finishes it, then waits at a taxi rank near a popular place, and sometimes takes a break.
- **Customers:** simulated customers get a price and book trips around Sundsvall, to Midlanda airport and nearby towns. Some book for later, some need a larger car or a wheelchair car, and now and then one cancels.
- **The real API:** everything goes through the same API as the apps, so you watch the real system working: the admin, the receipts and the customer app all update live.
- **Stopping:** *Ctrl+C* stops new bookings and lets the cars finish their rides before they end their shifts. A summary shows bookings, offers, declines and the average time from booking until a car said yes.
- **Limitation:** cars drive in straight lines (no road map), and `--speed` makes them faster than real life.

### Step 5: what is built

**Traffic control** at `/traffic/` is a control-room screen for traffic controllers and admins.
- **Live map:** every car is drawn as a small roof sign with its number, coloured by status (free, offered, busy, break, lost contact). Customers waiting for a car show as pins with the minutes they have waited. Dashed lines show where each busy car is heading.
- **Side panel** with three lists: alarms, rides (waiting, on the way, booked for later) and cars. Click a ride to see the customer, the trip and the price, then **send it to a car by hand**: free cars that can take it are listed nearest first. You can also cancel a ride with a reason.
- **Top bar:** dispatch mode, free and busy cars, rides waiting, the live connection and the clock. Turn on sound for a short tone when a new critical alarm comes in, and the browser tab shows the number of open alarms.

**Alarms** ([`app/monitor.py`](app/monitor.py)) are checked in every round of the background job:

| Alarm | Warning | Critical |
| --- | --- | --- |
| Customer waiting for a car | 5 min | 10 min |
| Ride booked for later without a car | 10 min before pickup | 5 min before pickup |
| Car not sending its position | 2 min, free car | 2 min, car with a customer |
| Three cars said no to a ride | ✓ | |
| Car slow to reach the customer, or a trip far longer than planned | ✓ | |
| Rides waiting 2 min and no free car | ✓ | |
| Fallback mode | | ✓ |

- **One alarm per problem:** an alarm is raised when a problem appears, updated while it lasts and resolved by itself when it is gone. A partial unique index in the database guarantees only one open alarm per problem.
- **Acknowledge** ("I'm on it") quiets an alarm, but it alerts again if it gets worse, from warning to critical. Resolved alarms from the last 24 hours can be reviewed.

**Fallback mode:** what happens when the automation breaks.
- **Detection:** every dispatcher round reports success or failure. Three failures in a row, or no round for 30 seconds, switches the system to manual dispatch. A separate **watchdog** job catches the case where the background job hangs or dies.
- **What traffic control sees:** a red banner with the time and the reason, and a critical alarm. The switch is written to the audit log as done by "System".
- **No flapping:** the system never switches back by itself. A person decides when to trust the automation again (*Återgå till automatik*).
- **Fire drill:** *Testa reservläget* (admins only) makes the dispatcher fail on purpose, so the whole chain can be shown and practised. It goes through the real detection, not a shortcut.
- **Health check:** `/api/health` reports the dispatch mode, seconds since the last round, failures in a row and open alarms. It answers `degraded` in fallback mode, so an external monitor can alert too.
### Step 6: what is built

- **Statistics** in admin under *Statistik*, for today, 7 days or 30 days:
  - completed rides, revenue with VAT, and the median wait for a car (plus how quickly 9 of 10 customers got one)
  - the share of rides dispatched automatically, and how often drivers say yes
  - rides per day and bookings per hour of the day, as charts with tooltips and a table view
  - the busiest cars and pickup places
  
  Days and hours are counted in Swedish time.
- **Ending a dead shift:** a car whose phone died, or a shift left open overnight, can be ended from traffic control. A ride the car had goes back in the queue and on to another car, but never while the customer is in the car. The driver's app is told, and the action is written to the audit log.
- **Long times in hours:** alarms read "24 h" instead of "1461 min".
- **Docker with one command:**
  - `docker compose up` starts PostgreSQL and the API, with health checks for both
  - a `demo` profile starts the simulator too
  - secrets and local databases are kept out of the image
- **CI builds and starts the Docker setup** on every push and checks that the API answers and reaches the database.

## GPS Guard: spoofed GPS

A driver with a GPS spoofing app can make the phone say the car is somewhere else: near the station, to get the next customer, or zigzagging, to make a trip look longer. [GPS Guard](https://github.com/abdulkareem123alatrash-cpu/gps-guard) is a separate project of mine that detects this. It compares the GPS with the taximeter, which measures the distance from the wheels and can't be spoofed from the phone. TaxiFlow installs it as a Python package.

- **Every position report is kept:** the phone's position, speed and accuracy, and the taximeter's distance. Reports older than 24 hours are deleted.
- **A check a few times a minute.** The background round gives GPS Guard the last ten minutes of every car that sent something new. GPS Guard's rules (physics and taximeter comparison) always run. Set `GPS_GUARD_MODEL` to GPS Guard's trained model to add its Random Forest too. A check takes about 10 ms (30 ms with the model).
- **An alarm in traffic control** with the reason in plain Swedish, for example *"Bil 101 (Daniel): GPS ser förfalskad ut – GPS har flyttat sig 3502 m längre än taxametern kört"*. It is critical if the car has a customer. The car's sign on the map gets a red GPS mark.
- **The receipt's distance comes from the taximeter**, with the GPS distance kept as a check. A ride where the GPS route is more than 15 % (+100 m) longer than the taximeter's, or where GPS Guard raised an alarm, is marked *GPS misstänkt* in traffic control and admin. The customer never sees the mark.
- **No taximeter, no check:** without the taximeter there is nothing trustworthy to compare with, so the receipt uses the GPS distance as before. If the package isn't installed, TaxiFlow runs as before and says so in the log.

**What happened in a live run:** 8 simulated cars, 2 of them cheating (`python -m app.simulator --spoofers 2 --speed 2`), drove for 15 minutes with the rules only.
- GPS Guard raised alarms for both cheating cars, within seconds of each fake jump, and none for the six honest cars.
- All 3 customer trips by a cheating car were marked, with a GPS route 55–87 % longer than the taximeter's.
- None of the 13 honest trips were marked: their GPS distance matched the taximeter within 10 m.
- A second 10-minute run with the trained model added gave the same picture: both cheaters caught, all 3 of their trips marked, no alarms for the honest cars.

![Traffic control with a critical GPS alarm: car 101 has a customer, and its GPS route is three times longer than the distance the taximeter measured](docs/screenshots/gps-guard.png)

## Tech

| Part | Choice |
|---|---|
| API | Python 3.12, **FastAPI**, Pydantic (validation and automatic API docs) |
| Database | **PostgreSQL 16** with SQLAlchemy 2 (SQLite also works for a quick start) |
| Auth | JWT bearer tokens, bcrypt password hashes, role-based access |
| Real time | WebSockets (FastAPI), with channels per user and for staff |
| Frontend | Plain HTML/CSS/JavaScript; customer and driver apps are installable PWAs with a Leaflet + OpenStreetMap map |
| Machine learning | [GPS Guard](https://github.com/abdulkareem123alatrash-cpu/gps-guard): NumPy, pandas, scikit-learn |
| Tests | pytest – 152 tests, run against PostgreSQL in GitHub Actions on every push |
| Running | Docker and Docker Compose (built and started in CI on every push) |

## Project structure

```
app/
├── main.py         the FastAPI app, health check, security headers
├── config.py       settings from environment variables
├── db.py           database connection
├── models.py       tables: users, drivers, vehicles, tariffs, rides, shifts, ride events, audit log,
│                   position reports, GPS flags
├── schemas.py      request/response shapes and validation
├── security.py     passwords, tokens, role checks
├── audit.py        writes to the audit log
├── pricing.py      tariffs, comparison price, signed quotes
├── geo.py          service area, popular places, route distance and time
├── rides.py        ride status rules, offers, receipts
├── dispatcher.py   automatic dispatch: which car gets which ride, fallback mode
├── monitor.py      the background round, alarms and the watchdog
├── gps_guard.py    checks every car's GPS with GPS Guard
├── wakeup.py       wakes the dispatcher at once when something changes
├── simulator.py    simulated cars and customers using the API
├── realtime.py     WebSocket hub
├── cli.py          create-admin, seed-demo, seed-tariffs
└── routers/        auth, drivers, vehicles, staff, tariffs, customer, driver, dispatch, traffic, stats, realtime
web/admin/          the admin web app, with statistics
web/app/            the customer app (PWA)
web/driver/         the driver app (PWA)
web/traffic/        the traffic control screen
tests/              pytest
docs/screenshots/   the pictures in this README
```

## Design decisions

- **Inactive until approved:** a driver can never take rides before an admin has checked the licence.
- **The token is re-checked against the database on every request**, so deactivation does not have to wait for the token to expire.
- **Passwords are never shown twice or stored in plain text.**
- **Every change goes through the audit log**, because a taxi company must be able to answer "who changed what, and why?".
- **Dispatch you can explain:** a simple, readable rule (nearest in time, a capped fairness bonus) instead of a black box, and every offer saved with its reasons.
- **Automation with a manual fallback:** traffic control can always switch automatic dispatch off and send rides by hand, and the system switches to manual by itself when the automation stops working, then waits for a person before switching back.
- **The server refuses to start in production** without a real `SECRET_KEY` of at least 32 characters.

## Swedish taxi rules this system respects

This system is the booking, dispatch and traffic-control layer. It does **not** replace the approved taximeter in each car or the reporting to a *redovisningscentral*, which the law requires.
The customer gets a fixed price and the comparison price (10 km, 15 minutes, incl. start fee and VAT) before booking, as Transportstyrelsen's rules (TSFS 2013:41) require. Every finished ride gets a receipt with distance and time. VAT on taxi rides is 6 %.

## Limits and what I would do next

- **One server process.** The WebSocket hub and the background job live in one process, so the system runs as a single instance. To run several, I would move real-time messages to Redis pub/sub and let only one instance run the background round, using a database lock.
- **GPS Guard is trained on simulated data.** Its rules and model were built on a simulator of Sundsvall's roads, not real taxi data. Before trusting it in a real company I would check its false alarms on real drives for a few weeks, with alarms shown to traffic control but not acted on.
- **Distances are estimates.** Prices and arrival times use straight-line distance × 1.3 unless an OSRM route server is set up (`ROUTER=osrm`). The simulated cars also drive in straight lines.
- **No payment, and the taximeter is simulated.** TaxiFlow reads a taximeter distance sent with each position, but a real company would connect the approved taximeter itself, add card payment in the app, and the *redovisningscentral* reporting the law requires.
- **No push notifications.** The driver app keeps a WebSocket open. A real driver app would also use push notifications, so offers reach a phone with the screen locked.
