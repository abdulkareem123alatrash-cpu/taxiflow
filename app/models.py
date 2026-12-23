"""
Database tables.

  users           everyone who can log in: admin, operator, driver, customer
  driver_profiles extra data for drivers (taxi licence, driver number)
  vehicles        the taxi cars
  audit_log       who did what and when – needed to settle disputes
  tariffs         price lists per vehicle class and period (step 2)
  rides           booked taxi rides (step 2)
"""

import enum
from datetime import date, datetime, timezone

from sqlalchemy import (JSON, Boolean, Date, DateTime, Enum, Float, ForeignKey, Integer,
                        String, Text, UniqueConstraint)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


class Role(str, enum.Enum):
    admin = "admin"          # runs the company: accounts, prices, statistics
    operator = "operator"    # traffic control: watches and dispatches rides
    driver = "driver"
    customer = "customer"


class VehicleClass(str, enum.Enum):
    standard = "standard"    # up to 4 passengers
    kombi = "kombi"          # extra luggage space
    storbil = "storbil"      # 5–8 passengers
    rullstol = "rullstol"    # wheelchair accessible


class User(Base):
    __tablename__ = "users"

    id: Mapped[int] = mapped_column(primary_key=True)
    email: Mapped[str] = mapped_column(String(254), unique=True, index=True)
    full_name: Mapped[str] = mapped_column(String(120))
    phone: Mapped[str] = mapped_column(String(30), default="")
    password_hash: Mapped[str] = mapped_column(String(100))
    role: Mapped[Role] = mapped_column(Enum(Role, name="user_role"), index=True)
    # New driver accounts start inactive until an admin has checked the licence
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    must_change_password: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    driver: Mapped["DriverProfile | None"] = relationship(
        back_populates="user", uselist=False, foreign_keys="DriverProfile.user_id")


class DriverProfile(Base):
    __tablename__ = "driver_profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    driver_number: Mapped[int] = mapped_column(Integer, unique=True)          # shown to traffic control
    taxi_license_number: Mapped[str] = mapped_column(String(40), unique=True)  # taxiförarlegitimation
    taxi_license_expires: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="")
    approved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    approved_by_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))

    user: Mapped[User] = relationship(back_populates="driver", foreign_keys=[user_id])

    @property
    def license_valid(self) -> bool:
        return self.taxi_license_expires >= date.today()


class Vehicle(Base):
    __tablename__ = "vehicles"

    id: Mapped[int] = mapped_column(primary_key=True)
    car_number: Mapped[int] = mapped_column(Integer, unique=True)       # "bil 12" on the radio
    registration: Mapped[str] = mapped_column(String(10), unique=True)  # e.g. ABC123 or ABC12D
    make: Mapped[str] = mapped_column(String(40))
    model: Mapped[str] = mapped_column(String(40))
    color: Mapped[str] = mapped_column(String(30), default="")
    seats: Mapped[int] = mapped_column(Integer, default=4)               # passenger seats
    vehicle_class: Mapped[VehicleClass] = mapped_column(Enum(VehicleClass, name="vehicle_class"))
    taximeter_serial: Mapped[str] = mapped_column(String(40), default="")
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    action: Mapped[str] = mapped_column(String(60), index=True)    # e.g. driver.activated
    entity: Mapped[str] = mapped_column(String(30))                # e.g. driver, vehicle
    entity_id: Mapped[int | None] = mapped_column(Integer)
    details: Mapped[dict] = mapped_column(JSON, default=dict)

    actor: Mapped[User | None] = relationship()


# ---------------------------------------------------------------------------
# Step 2: prices and bookings
# ---------------------------------------------------------------------------

class TariffPeriod(str, enum.Enum):
    dag = "dag"                    # Monday–Friday 06:00–19:00
    kvall_helg = "kvall_helg"      # evenings, nights and weekends


class Tariff(Base):
    """The price list for one vehicle class in one period. All prices in öre incl. VAT."""
    __tablename__ = "tariffs"
    __table_args__ = (UniqueConstraint("vehicle_class", "period", name="uq_tariff_class_period"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    vehicle_class: Mapped[VehicleClass] = mapped_column(Enum(VehicleClass, name="vehicle_class"))
    period: Mapped[TariffPeriod] = mapped_column(Enum(TariffPeriod, name="tariff_period"))
    start_fee_ore: Mapped[int] = mapped_column(Integer)
    per_km_ore: Mapped[int] = mapped_column(Integer)
    per_minute_ore: Mapped[int] = mapped_column(Integer)
    minimum_fare_ore: Mapped[int] = mapped_column(Integer, default=0)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, onupdate=utcnow)


class RideStatus(str, enum.Enum):
    booked = "booked"            # booked, waiting for a car (dispatch comes in step 4)
    assigned = "assigned"        # step 4: sent to a car
    accepted = "accepted"        # step 3: the driver accepted
    arrived = "arrived"          # the car is at the pickup address
    on_trip = "on_trip"          # passenger in the car
    completed = "completed"
    cancelled = "cancelled"
    no_show = "no_show"


class Ride(Base):
    """A booked taxi ride."""
    __tablename__ = "rides"

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    status: Mapped[RideStatus] = mapped_column(Enum(RideStatus, name="ride_status"),
                                               default=RideStatus.booked, index=True)

    pickup_address: Mapped[str] = mapped_column(String(200))
    pickup_lat: Mapped[float] = mapped_column(Float)
    pickup_lon: Mapped[float] = mapped_column(Float)
    dropoff_address: Mapped[str] = mapped_column(String(200))
    dropoff_lat: Mapped[float] = mapped_column(Float)
    dropoff_lon: Mapped[float] = mapped_column(Float)

    pickup_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True)
    is_prebooked: Mapped[bool] = mapped_column(Boolean, default=False)   # booked for later
    passengers: Mapped[int] = mapped_column(Integer, default=1)
    vehicle_class: Mapped[VehicleClass] = mapped_column(Enum(VehicleClass, name="vehicle_class"))
    note_to_driver: Mapped[str] = mapped_column(String(300), default="")

    # The fixed price the customer accepted, and what it was based on
    price_ore: Mapped[int] = mapped_column(Integer)
    distance_m: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[int] = mapped_column(Integer)
    tariff_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_reason: Mapped[str] = mapped_column(String(200), default="")

    customer: Mapped[User] = relationship()
