# TaxiFlow 🚕

[![Tests](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml/badge.svg)](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml)

Booking, automatic dispatch and traffic control for a taxi company in **Sundsvall and Västernorrland**.
A portfolio project built step by step with FastAPI and PostgreSQL. The taxi company, drivers and cars are invented.

## The system

| Part | For | Status |
|---|---|---|
| **Admin** | The taxi company | ✅ Driver and car accounts, activation, staff, prices, bookings, audit log |
| **Pricing and customer app** | Customers | ✅ Fixed price before booking, book now or later, cancel, price list |
| **Driver app** | Drivers | 🔜 Shifts, receive and accept rides, live position |
| **Automatic dispatch** | The system | 🔜 Sends each booking to the best available car |
| **Traffic control** | Operators | 🔜 Live map, alarms, manual dispatch when automation fails |
| **Statistics** | The company | 🔜 Rides per hour, waiting times, revenue |

### Roadmap

- [x] **Step 1 – Database, accounts and admin**
- [x] **Step 2 – Pricing engine and customer booking**
- [ ] Step 3 – Driver app and real-time updates (WebSockets)
- [ ] Step 4 – Automatic dispatch and a simulator with cars driving in Västernorrland
- [ ] Step 5 – Traffic control, monitoring and fallback to manual dispatch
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

## Tech

| Part | Choice |
|---|---|
| API | Python 3.12, **FastAPI**, Pydantic (validation and automatic API docs) |
| Database | **PostgreSQL 16** with SQLAlchemy 2 (SQLite also works for a quick start) |
| Auth | JWT bearer tokens, bcrypt password hashes, role-based access |
| Frontend | Plain HTML/CSS/JavaScript; the customer app is an installable PWA with a Leaflet + OpenStreetMap map |
| Tests | pytest – 54 tests, run against PostgreSQL in GitHub Actions on every push |
| Running | Docker and Docker Compose |

```
app/
├── main.py         the FastAPI app, health check, security headers
├── config.py       settings from environment variables
├── db.py           database connection
├── models.py       tables: users, driver_profiles, vehicles, audit_log
├── schemas.py      request/response shapes and validation
├── security.py     passwords, tokens, role checks
├── audit.py        writes to the audit log
├── pricing.py      tariffs, comparison price, signed quotes
├── geo.py          service area, popular places, route distance and time
├── cli.py          create-admin, seed-demo, seed-tariffs
└── routers/        auth, drivers, vehicles, staff, tariffs, customer
web/admin/          the admin web app
web/app/            the customer app (PWA)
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
- **The server refuses to start in production** without a real `SECRET_KEY` of at least 32 characters.

## Swedish taxi rules this system respects

This system is the booking, dispatch and traffic-control layer. It does **not** replace the approved taximeter in each car or the reporting to a *redovisningscentral*, which the law requires.
The customer gets a fixed price and the comparison price (10 km, 15 minutes, incl. start fee and VAT) before booking, as Transportstyrelsen's rules (TSFS 2013:41) require. Receipts with distance and time come with the driver app in step 3. VAT on taxi rides is 6 %.
