# TaxiFlow 🚕

[![Tests](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml/badge.svg)](https://github.com/abdulkareem123alatrash-cpu/taxiflow/actions/workflows/tests.yml)

Booking, automatic dispatch and traffic control for a taxi company in **Sundsvall and Västernorrland**.
A portfolio project built step by step with FastAPI and PostgreSQL. The taxi company, drivers and cars are invented.

## The system

| Part | For | Status |
|---|---|---|
| **Admin** | The taxi company | ✅ Driver and car accounts, activation, staff, audit log |
| **Pricing and customer app** | Customers | 🔜 Price before booking, book a ride, follow the car |
| **Driver app** | Drivers | 🔜 Shifts, receive and accept rides, live position |
| **Automatic dispatch** | The system | 🔜 Sends each booking to the best available car |
| **Traffic control** | Operators | 🔜 Live map, alarms, manual dispatch when automation fails |
| **Statistics** | The company | 🔜 Rides per hour, waiting times, revenue |

### Roadmap

- [x] **Step 1 – Database, accounts and admin**
- [ ] Step 2 – Pricing engine and customer booking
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

## Tech

| Part | Choice |
|---|---|
| API | Python 3.12, **FastAPI**, Pydantic (validation and automatic API docs) |
| Database | **PostgreSQL 16** with SQLAlchemy 2 (SQLite also works for a quick start) |
| Auth | JWT bearer tokens, bcrypt password hashes, role-based access |
| Frontend | Plain HTML/CSS/JavaScript (installable web apps in later steps) |
| Tests | pytest – 29 tests, run against PostgreSQL in GitHub Actions on every push |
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
├── cli.py          create-admin, seed-demo
└── routers/        auth, drivers, vehicles, staff
web/admin/          the admin web app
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

- Admin: http://127.0.0.1:8000/admin/
- API documentation (try every endpoint in the browser): http://127.0.0.1:8000/docs

This uses SQLite. `seed-demo` adds 16 invented drivers, 12 cars and a traffic-control account; you choose the password for the demo accounts.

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
From step 2 on, the price is shown before the ride and receipts show distance and time, as required by Transportstyrelsen's rules (TSFS 2013:41).
