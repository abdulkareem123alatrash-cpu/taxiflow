# TaxiFlow 🚕

[![Tests](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml/badge.svg)](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml)

Booking, automatic dispatch and traffic control for a taxi company in **Sundsvall and Västernorrland**.
A portfolio project built step by step with FastAPI and PostgreSQL. The taxi company, drivers and cars are invented.

## The system

| Part | For | Status |
|---|---|---|
| **Admin** | The taxi company | ✅ Driver and car accounts, activation, staff, prices, bookings, audit log |
| **Pricing and customer app** | Customers | ✅ Fixed price before booking, book now or later, cancel, price list |
| **Driver app** | Drivers | ✅ Shifts, ride offers with a 30-second timer, live GPS position, receipts |
| **Real-time updates** | Everyone | ✅ WebSockets: the customer follows the car on the map, admin sees bookings change live |
| **Automatic dispatch** | The system | ✅ Sends each booking to the best free car in under a second, explains every choice |
| **Simulator** | Demo and testing | ✅ Taxis driving in Sundsvall and customers booking, all through the real API |
| **Traffic control** | Operators | ✅ Live map of every car, alarms, manual dispatch and fallback mode |
| **Statistics** | The company | 🔜 Rides per hour, waiting times, revenue |

### Roadmap

- [x] **Step 1 – Database, accounts and admin**
- [x] **Step 2 – Pricing engine and customer booking**
- [x] **Step 3 – Driver app and real-time updates (WebSockets)**
- [x] **Step 4 – Automatic dispatch and a simulator with cars driving in Västernorrland**
- [x] **Step 5 – Traffic control, monitoring and fallback to manual dispatch**
- [ ] Step 6 – Statistics dashboard

## Step 1: what is built

- **Roles:** admin, operator (traffic control), driver and customer. Every endpoint checks the role.
- **Driver accounts** start **inactive**. An admin activates them after checking the taxi driver licence (*taxiförarlegitimation*). A driver with an expired licence can neither be activated nor log in.
- **Deactivation takes effect at once:** a deactivated driver's existing login token stops working on the next request.
- **Temporary passwords** are generated, shown once to the admin, stored only as a bcrypt hash, and must be changed at first login.
- **Cars** with car number, Swedish registration (validated as `ABC123` / `ABC12D`), class (standard, kombi, storbil, wheelchair), seats and taximeter serial number.
- **Audit log** of every login and change, with who did it and why.
- **Login protection:** 5 failed attempts lock the account for 10 minutes.
- **Admin web app** in plain HTML, CSS and JavaScript.
- **Health endpoint** `/api/health` – the base for the monitoring in step 5.

## Step 2: what is built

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

## Step 3: what is built

**Driver app** at `/driver/` – an installable web app with a dark theme for night driving
- Log in, change the temporary password, choose a car and **start a shift**. One car per driver and one driver per car at a time – enforced by the database itself (partial unique indexes), not only by the code.
- Status: available, on break, busy. The phone sends its **GPS position** (at most every 4 seconds or 30 metres) and keeps the screen on while driving.
- **Ride offers** with a 30-second countdown: accept or decline. A declined or expired offer goes back to the queue; a background job expires offers every 5 seconds.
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

## Step 4: what is built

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

## Step 5: what is built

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

## Tech

| Part | Choice |
|---|---|
| API | Python 3.12, **FastAPI**, Pydantic (validation and automatic API docs) |
| Database | **PostgreSQL 16** with SQLAlchemy 2 (SQLite also works for a quick start) |
| Auth | JWT bearer tokens, bcrypt password hashes, role-based access |
| Real time | WebSockets (FastAPI), with channels per user and for staff |
| Frontend | Plain HTML/CSS/JavaScript; customer and driver apps are installable PWAs with a Leaflet + OpenStreetMap map |
| Tests | pytest – 129 tests, run against PostgreSQL in GitHub Actions on every push |
| Running | Docker and Docker Compose |

```
app/
├── main.py         the FastAPI app, health check, security headers
├── config.py       settings from environment variables
├── db.py           database connection
├── models.py       tables: users, drivers, vehicles, tariffs, rides, shifts, ride events, audit log
├── schemas.py      request/response shapes and validation
├── security.py     passwords, tokens, role checks
├── audit.py        writes to the audit log
├── pricing.py      tariffs, comparison price, signed quotes
├── geo.py          service area, popular places, route distance and time
├── rides.py        ride status rules, offers, receipts
├── dispatcher.py   automatic dispatch: which car gets which ride, fallback mode
├── monitor.py      the background round, alarms and the watchdog
├── wakeup.py       wakes the dispatcher at once when something changes
├── simulator.py    simulated cars and customers using the API
├── realtime.py     WebSocket hub
├── cli.py          create-admin, seed-demo, seed-tariffs
└── routers/        auth, drivers, vehicles, staff, tariffs, customer, driver, dispatch, traffic, realtime
web/admin/          the admin web app
web/app/            the customer app (PWA)
web/driver/         the driver app (PWA)
web/traffic/        the traffic control screen
tests/              pytest
```

## Get started

### Quick start (Windows, no Docker)

```cmd
pip install -r requirements-dev.txt
python -m app.cli create-admin din@epost.se --name "Ditt Namn"
python -m app.cli seed-demo
uvicorn app.main:app --reload
```

- Customer app: http://127.0.0.1:8000/app/
- Driver app: http://127.0.0.1:8000/driver/ (log in as a demo driver, turn on *Testläge* in the menu)
- Traffic control: http://127.0.0.1:8000/traffic/ (admin, or the demo operator `operator@demo.taxiflow.se`)
- Simulator: in a second window, `python -m app.simulator`, then watch the traffic control screen
- Admin: http://127.0.0.1:8000/admin/
- API documentation (try every endpoint in the browser): http://127.0.0.1:8000/docs

This uses SQLite. `seed-demo` adds 16 invented drivers, 12 cars, a traffic-control account and an example price list; you choose the password for the demo accounts. If you already have demo data, add only the price list with `python -m app.cli seed-tariffs`.

### With PostgreSQL in Docker

```bash
docker compose up --build
docker compose exec api python -m app.cli create-admin din@epost.se
docker compose exec api python -m app.cli seed-demo
```

### Tests

```bash
pytest -v
```

To run them against PostgreSQL, set `TEST_DATABASE_URL`, for example
`postgresql+psycopg2://postgres:postgres@localhost:5432/taxiflow_test`.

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
