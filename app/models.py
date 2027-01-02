"""
Database tables.

  users           everyone who can log in: admin, operator, driver, customer
  driver_profiles extra data for drivers (taxi licence, driver number)
  vehicles        the taxi cars
  audit_log       who did what and when – needed to settle disputes
  tariffs         price lists per vehicle class and period (step 2)
  rides           booked taxi rides (step 2)
  shifts          a driver working in a car, with the car's last position (step 3)
  ride_events     everything that happened to a ride, in order (step 3)
"""

import enum
from datetime import date, datetime, timezone

from sqlalchemy import (JSON, Boolean, Date, Enum, Float, ForeignKey, Index, Integer,
                        String, Text, UniqueConstraint, text)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base, UtcDateTime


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
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    last_login_at: Mapped[datetime | None] = mapped_column(UtcDateTime())

    driver: Mapped["DriverProfile | None"] = relationship(
        back_populates="user", uselist=False, foreign_keys="DriverProfile.user_id")


class DriverProfile(Base):
    __tablename__ = "driver_profiles"

    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), primary_key=True)
    driver_number: Mapped[int] = mapped_column(Integer, unique=True)          # shown to traffic control
    taxi_license_number: Mapped[str] = mapped_column(String(40), unique=True)  # taxiförarlegitimation
    taxi_license_expires: Mapped[date] = mapped_column(Date)
    notes: Mapped[str] = mapped_column(Text, default="")
    approved_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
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
    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)


class AuditLog(Base):
    __tablename__ = "audit_log"

    id: Mapped[int] = mapped_column(primary_key=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, index=True)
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
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, onupdate=utcnow)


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

    pickup_at: Mapped[datetime] = mapped_column(UtcDateTime(), index=True)
    is_prebooked: Mapped[bool] = mapped_column(Boolean, default=False)   # booked for later
    passengers: Mapped[int] = mapped_column(Integer, default=1)
    vehicle_class: Mapped[VehicleClass] = mapped_column(Enum(VehicleClass, name="vehicle_class"))
    note_to_driver: Mapped[str] = mapped_column(String(300), default="")

    # The fixed price the customer accepted, and what it was based on
    price_ore: Mapped[int] = mapped_column(Integer)
    distance_m: Mapped[int] = mapped_column(Integer)
    duration_s: Mapped[int] = mapped_column(Integer)
    tariff_snapshot: Mapped[dict] = mapped_column(JSON, default=dict)

    created_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    cancelled_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    cancel_reason: Mapped[str] = mapped_column(String(200), default="")

    # Step 3: the car and driver, and the times of each step
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"), index=True)
    driver_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    vehicle_id: Mapped[int | None] = mapped_column(ForeignKey("vehicles.id"))
    offer_expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    assigned_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    accepted_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    arrived_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    started_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    completed_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    actual_distance_m: Mapped[int | None] = mapped_column(Integer)     # measured from the car's GPS
    actual_duration_s: Mapped[int | None] = mapped_column(Integer)
    receipt_number: Mapped[str | None] = mapped_column(String(30), unique=True)
    # Step GPS Guard: the taximeter is the receipt's source of distance; GPS is the check
    odometer_start_m: Mapped[float | None] = mapped_column(Float)
    odometer_end_m: Mapped[float | None] = mapped_column(Float)
    gps_distance_m: Mapped[int | None] = mapped_column(Integer)
    distance_source: Mapped[str | None] = mapped_column(String(20))      # taxameter, gps or plan
    gps_suspect: Mapped[bool | None] = mapped_column(Boolean, default=False)
    gps_note: Mapped[str | None] = mapped_column(String(300))

    customer: Mapped[User] = relationship(foreign_keys=[customer_id])
    driver: Mapped[User | None] = relationship(foreign_keys=[driver_id])
    vehicle: Mapped["Vehicle | None"] = relationship()


# ---------------------------------------------------------------------------
# Step 3: driver shifts and the event history of each ride
# ---------------------------------------------------------------------------

class ShiftStatus(str, enum.Enum):
    available = "available"    # free for new rides
    offered = "offered"        # a ride offer is waiting for the driver's answer
    busy = "busy"              # driving to a customer or with a customer
    on_break = "on_break"


class Shift(Base):
    """A driver's working session in one car. ended_at = NULL means the shift is going on."""
    __tablename__ = "shifts"
    # The database itself guarantees: one open shift per car and per driver
    __table_args__ = (
        Index("uq_open_shift_vehicle", "vehicle_id", unique=True,
              postgresql_where=text("ended_at IS NULL"), sqlite_where=text("ended_at IS NULL")),
        Index("uq_open_shift_driver", "driver_id", unique=True,
              postgresql_where=text("ended_at IS NULL"), sqlite_where=text("ended_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    driver_id: Mapped[int] = mapped_column(ForeignKey("users.id"), index=True)
    vehicle_id: Mapped[int] = mapped_column(ForeignKey("vehicles.id"), index=True)
    started_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    ended_at: Mapped[datetime | None] = mapped_column(UtcDateTime(), index=True)
    status: Mapped[ShiftStatus] = mapped_column(Enum(ShiftStatus, name="shift_status"), default=ShiftStatus.available)
    status_since: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)

    # Last known position of the car
    lat: Mapped[float | None] = mapped_column(Float)
    lon: Mapped[float | None] = mapped_column(Float)
    heading: Mapped[float | None] = mapped_column(Float)
    speed_kmh: Mapped[float | None] = mapped_column(Float)
    position_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    trip_distance_m: Mapped[float] = mapped_column(Float, default=0)   # GPS distance during the current trip
    odometer_m: Mapped[float | None] = mapped_column(Float)              # the taximeter's latest reading

    driver: Mapped[User] = relationship()
    vehicle: Mapped[Vehicle] = relationship()


class RideEvent(Base):
    """Everything that happens to a ride, in order. Used for disputes and statistics."""
    __tablename__ = "ride_events"

    id: Mapped[int] = mapped_column(primary_key=True)
    ride_id: Mapped[int] = mapped_column(ForeignKey("rides.id", ondelete="CASCADE"), index=True)
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    kind: Mapped[str] = mapped_column(String(30))          # booked, offered, declined, accepted, ...
    actor_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)


# ---------------------------------------------------------------------------
# Step 4: settings that traffic control can change while the system runs
# ---------------------------------------------------------------------------

class SystemSetting(Base):
    """One setting, such as whether automatic dispatch is on. Changes go to the audit log too."""
    __tablename__ = "system_settings"

    key: Mapped[str] = mapped_column(String(50), primary_key=True)
    value: Mapped[dict] = mapped_column(JSON)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow, onupdate=utcnow)
    updated_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))


# ---------------------------------------------------------------------------
# Step 5: alarms for traffic control
# ---------------------------------------------------------------------------

class AlarmSeverity(str, enum.Enum):
    warning = "warning"     # needs attention soon
    critical = "critical"   # needs attention now


class Alarm(Base):
    """Something traffic control should look at: a customer waiting too long, a car
    that stopped sending its position, automatic dispatch that stopped working …

    The monitor raises an alarm when a problem appears, updates it while it lasts and
    marks it resolved when it is gone. A traffic controller can acknowledge it ("I'm
    on it"); if it gets worse, it alerts again. The key ("ride_waiting:42") makes sure
    there is only one open alarm per problem."""
    __tablename__ = "alarms"
    __table_args__ = (
        Index("uq_open_alarm_key", "key", unique=True,
              postgresql_where=text("resolved_at IS NULL"), sqlite_where=text("resolved_at IS NULL")),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(80), index=True)
    kind: Mapped[str] = mapped_column(String(40))
    severity: Mapped[AlarmSeverity] = mapped_column(Enum(AlarmSeverity, name="alarm_severity"))
    message: Mapped[str] = mapped_column(String(300))
    ride_id: Mapped[int | None] = mapped_column(ForeignKey("rides.id"))
    shift_id: Mapped[int | None] = mapped_column(ForeignKey("shifts.id"))
    details: Mapped[dict] = mapped_column(JSON, default=dict)
    raised_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    acknowledged_at: Mapped[datetime | None] = mapped_column(UtcDateTime())
    acknowledged_by: Mapped[int | None] = mapped_column(ForeignKey("users.id"))
    resolved_at: Mapped[datetime | None] = mapped_column(UtcDateTime())


# ---------------------------------------------------------------------------
# GPS Guard: every position report is kept for a while, so spoofing can be
# detected from the recent track and shown as evidence afterwards
# ---------------------------------------------------------------------------

class PositionReport(Base):
    """One report from a driver's phone: where, how fast, how accurate, and the taximeter."""
    __tablename__ = "position_reports"
    __table_args__ = (Index("ix_position_reports_shift_at", "shift_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey("shifts.id"))
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    lat: Mapped[float] = mapped_column(Float)
    lon: Mapped[float] = mapped_column(Float)
    speed_kmh: Mapped[float | None] = mapped_column(Float)
    accuracy_m: Mapped[float | None] = mapped_column(Float)
    odometer_m: Mapped[float | None] = mapped_column(Float)


class GpsFlag(Base):
    """GPS Guard said a car's GPS looked spoofed: when, why, and which detector."""
    __tablename__ = "gps_flags"
    __table_args__ = (Index("ix_gps_flags_shift_at", "shift_id", "at"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    shift_id: Mapped[int] = mapped_column(ForeignKey("shifts.id"))
    ride_id: Mapped[int | None] = mapped_column(ForeignKey("rides.id"))
    at: Mapped[datetime] = mapped_column(UtcDateTime(), default=utcnow)
    reason: Mapped[str] = mapped_column(String(300))
    source: Mapped[str] = mapped_column(String(20))          # regler or modell
    score: Mapped[float | None] = mapped_column(Float)
    rules: Mapped[str] = mapped_column(String(200), default="")
