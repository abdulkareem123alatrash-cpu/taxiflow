"""
TaxiFlow – booking, dispatch and traffic control for a taxi company.

Run locally:   uvicorn app.main:app --reload
API docs:      http://127.0.0.1:8000/docs
Admin:         http://127.0.0.1:8000/admin/
Customer app:  http://127.0.0.1:8000/app/
Driver app:    http://127.0.0.1:8000/driver/
"""

import asyncio
import logging
from contextlib import asynccontextmanager, suppress
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import check_production_settings, get_settings
from . import dispatcher, gps_guard, monitor
from .db import SessionLocal, create_tables, get_db
from .realtime import hub
from .wakeup import dispatch_bell
from .routers import auth, customer, dispatch, driver, drivers, realtime, staff, stats, tariffs, traffic, vehicles

log = logging.getLogger("taxiflow")
SWEEP_SECONDS = 3

WEB = Path(__file__).resolve().parent.parent / "web"

settings = get_settings()
check_production_settings(settings)


WATCHDOG_SECONDS = 5


def sweep_once() -> None:
    with SessionLocal() as db:
        monitor.run_round(db)         # expire offers, dispatch, raise and resolve alarms


def watch_once() -> None:
    with SessionLocal() as db:
        monitor.check_heartbeat(db)   # has the background job stopped? Then switch to fallback mode


async def watchdog() -> None:
    """A second, separate job that only checks that the first one is still running."""
    loop = asyncio.get_running_loop()
    while True:
        await asyncio.sleep(WATCHDOG_SECONDS)
        try:
            await loop.run_in_executor(None, watch_once)
        except Exception:  # noqa: BLE001
            log.exception("Watchdog failed")


async def sweeper() -> None:
    """Background job: every few seconds – or at once when the doorbell rings –
    expire old offers, run the automatic dispatcher and check for alarms."""
    loop = asyncio.get_running_loop()
    while True:
        try:
            await loop.run_in_executor(None, sweep_once)
        except Exception:  # noqa: BLE001 – keep the job alive whatever happens
            log.exception("Sweeper failed")
        await dispatch_bell.wait(SWEEP_SECONDS)
        await asyncio.sleep(0.2)      # gather a burst of changes into one round


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_tables()          # create missing tables and columns when the server starts
    hub.bind_loop(asyncio.get_running_loop())
    dispatch_bell.bind(asyncio.get_running_loop())
    dispatcher.health.reset()
    tasks = [asyncio.create_task(sweeper()), asyncio.create_task(watchdog())]
    yield
    for task in tasks:
        task.cancel()
    for task in tasks:
        with suppress(asyncio.CancelledError):
            await task


app = FastAPI(
    lifespan=lifespan,
    title=f"{settings.app_name} API",
    description="Booking, automatic dispatch and traffic control for a taxi company "
                f"in {settings.region}.",
    version="0.1.0",
)


app.include_router(auth.router)
app.include_router(drivers.router)
app.include_router(vehicles.router)
app.include_router(staff.router)
app.include_router(tariffs.router)
app.include_router(customer.router)
app.include_router(driver.router)
app.include_router(dispatch.router)
app.include_router(realtime.router)
app.include_router(traffic.router)
app.include_router(stats.router)


@app.get("/api/health", tags=["Övervakning"])
def health(db: Session = Depends(get_db)):
    """Used by monitoring: is the API up, can it reach the database, and is dispatch working?
    "degraded" = the system works but has switched to manual dispatch (fallback mode)."""
    db.execute(text("SELECT 1"))
    st = dispatcher.status(db)
    return {"status": "degraded" if st["mode"] == "fallback" else "ok", "app": settings.app_name,
            "live_connections": hub.connections(),
            "dispatch": {"mode": st["mode"], "last_round_s": st["last_round_s"], "failures": st["failures"]},
            "open_alarms": len(monitor.open_alarms(db)), "gps_guard": gps_guard.guard.status()}


@app.middleware("http")
async def security_headers(request, call_next):
    response = await call_next(request)
    response.headers.setdefault("X-Content-Type-Options", "nosniff")
    response.headers.setdefault("X-Frame-Options", "DENY")
    response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
    return response


@app.get("/", include_in_schema=False)
def root():
    return RedirectResponse("/app/")


app.mount("/admin", StaticFiles(directory=WEB / "admin", html=True), name="admin")
app.mount("/app", StaticFiles(directory=WEB / "app", html=True), name="customer-app")
app.mount("/driver", StaticFiles(directory=WEB / "driver", html=True), name="driver-app")
app.mount("/traffic", StaticFiles(directory=WEB / "traffic", html=True), name="traffic-control")
