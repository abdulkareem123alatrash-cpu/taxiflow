"""
Test setup. Uses PostgreSQL when TEST_DATABASE_URL is set (as in GitHub
Actions), otherwise a temporary SQLite file. Every test starts with empty tables.
"""

import os
import tempfile
from datetime import date, timedelta

import pytest

os.environ["DATABASE_URL"] = os.environ.get(
    "TEST_DATABASE_URL", f"sqlite:///{tempfile.gettempdir()}/taxiflow-test.db")
os.environ["SECRET_KEY"] = "test-secret-that-is-long-enough-for-hs256"
os.environ["BCRYPT_ROUNDS"] = "4"
# Off by default in tests, so tests that dispatch by hand are not raced by the background job
os.environ["AUTO_DISPATCH"] = "false"

from fastapi.testclient import TestClient  # noqa: E402

from app import gps_guard  # noqa: E402
from app.db import Base, SessionLocal, engine  # noqa: E402
from app.main import app  # noqa: E402
from app.models import DriverProfile, Role, User  # noqa: E402
from app.routers import auth as auth_router  # noqa: E402
from app.security import hash_password  # noqa: E402

PASSWORD = "testlosen-123"


@pytest.fixture(autouse=True)
def clean_db():
    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    auth_router._failed.clear()
    gps_guard.guard.reset()
    yield


@pytest.fixture
def client():
    with TestClient(app) as c:
        yield c


def make_user(role: Role, email: str, active: bool = True, license_expires: date | None = None,
              driver_number: int = 1) -> User:
    with SessionLocal() as db:
        user = User(email=email, full_name=email.split("@")[0].title(), role=role,
                    password_hash=hash_password(PASSWORD), is_active=active)
        if role == Role.driver:
            user.driver = DriverProfile(driver_number=driver_number,
                                        taxi_license_number=f"TFL{driver_number:06d}",
                                        taxi_license_expires=license_expires or date.today() + timedelta(days=365))
        db.add(user)
        db.commit()
        return user


def login(client, email: str, password: str = PASSWORD):
    return client.post("/api/auth/login", data={"username": email, "password": password})


def auth_headers(client, email: str) -> dict:
    response = login(client, email)
    assert response.status_code == 200, response.text
    return {"Authorization": f"Bearer {response.json()['access_token']}"}


@pytest.fixture
def admin(client):
    make_user(Role.admin, "admin@test.se")
    return auth_headers(client, "admin@test.se")


@pytest.fixture
def operator(client):
    make_user(Role.operator, "operator@test.se")
    return auth_headers(client, "operator@test.se")
