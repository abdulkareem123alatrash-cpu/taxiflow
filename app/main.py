"""
TaxiFlow – booking, dispatch and traffic control for a taxi company.

Run locally:   uvicorn app.main:app --reload
API docs:      http://127.0.0.1:8000/docs
Admin:         http://127.0.0.1:8000/admin/
"""

from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy import text
from sqlalchemy.orm import Session

from .config import check_production_settings, get_settings
from .db import create_tables, get_db
from .routers import auth, customer, drivers, staff, tariffs, vehicles

WEB = Path(__file__).resolve().parent.parent / "web"

settings = get_settings()
check_production_settings(settings)


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_tables()          # create missing tables when the server starts
    yield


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


@app.get("/api/health", tags=["Övervakning"])
def health(db: Session = Depends(get_db)):
    """Used by monitoring: is the API up and can it reach the database?"""
    db.execute(text("SELECT 1"))
    return {"status": "ok", "app": settings.app_name}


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
