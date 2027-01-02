"""
Request and response shapes for the API (Pydantic).

FastAPI uses these to validate incoming data and to document the API
automatically at /docs.
"""

import re
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .models import RideStatus, Role, ShiftStatus, TariffPeriod, VehicleClass

# Swedish plates: ABC123, or the newer ABC12D
REG_RE = re.compile(r"^[A-Z]{3}\d{2}[A-Z0-9]$")


class ORM(BaseModel):
    model_config = ConfigDict(from_attributes=True)


# ---------- Auth ----------

class Token(BaseModel):
    access_token: str
    token_type: str = "bearer"
    role: Role
    must_change_password: bool


class ChangePassword(BaseModel):
    current_password: str
    new_password: str = Field(min_length=10, max_length=128)


class Me(ORM):
    id: int
    email: str
    full_name: str
    role: Role
    must_change_password: bool


# ---------- Drivers ----------

class DriverCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: str = Field(default="", max_length=30)
    driver_number: int = Field(gt=0, lt=100000)
    taxi_license_number: str = Field(min_length=3, max_length=40)
    taxi_license_expires: date
    notes: str = ""


class DriverUpdate(BaseModel):
    full_name: str | None = Field(default=None, min_length=2, max_length=120)
    phone: str | None = Field(default=None, max_length=30)
    taxi_license_number: str | None = Field(default=None, min_length=3, max_length=40)
    taxi_license_expires: date | None = None
    notes: str | None = None


class DriverOut(BaseModel):
    id: int
    full_name: str
    email: str
    phone: str
    is_active: bool
    driver_number: int
    taxi_license_number: str
    taxi_license_expires: date
    license_valid: bool
    approved_at: datetime | None
    created_at: datetime
    last_login_at: datetime | None
    notes: str


class DriverCreated(DriverOut):
    temporary_password: str   # shown ONCE to the admin, never stored in plain text


# ---------- Vehicles ----------

class VehicleBase(BaseModel):
    car_number: int = Field(gt=0, lt=10000)
    registration: str
    make: str = Field(min_length=1, max_length=40)
    model: str = Field(min_length=1, max_length=40)
    color: str = Field(default="", max_length=30)
    seats: int = Field(default=4, ge=1, le=16)
    vehicle_class: VehicleClass = VehicleClass.standard
    taximeter_serial: str = Field(default="", max_length=40)

    @field_validator("registration")
    @classmethod
    def valid_registration(cls, value: str) -> str:
        value = value.replace(" ", "").upper()
        if not REG_RE.match(value):
            raise ValueError("Registreringsnumret ska se ut som ABC123 eller ABC12D.")
        return value


class VehicleCreate(VehicleBase):
    pass


class VehicleUpdate(BaseModel):
    make: str | None = None
    model: str | None = None
    color: str | None = None
    seats: int | None = Field(default=None, ge=1, le=16)
    vehicle_class: VehicleClass | None = None
    taximeter_serial: str | None = None


class VehicleOut(ORM, VehicleBase):
    id: int
    is_active: bool
    created_at: datetime


# ---------- Staff accounts (admins and operators) ----------

class StaffCreate(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: str = Field(default="", max_length=30)
    role: Role

    @field_validator("role")
    @classmethod
    def staff_only(cls, value: Role) -> Role:
        if value not in (Role.admin, Role.operator):
            raise ValueError("Bara admin eller operatör.")
        return value


class StaffOut(ORM):
    id: int
    full_name: str
    email: str
    phone: str
    role: Role
    is_active: bool
    created_at: datetime
    last_login_at: datetime | None


class StaffCreated(StaffOut):
    temporary_password: str


# ---------- Activation and audit ----------

class ActivationChange(BaseModel):
    reason: str = Field(default="", max_length=300)


class AuditOut(ORM):
    id: int
    at: datetime
    actor_name: str | None
    action: str
    entity: str
    entity_id: int | None
    details: dict


# ---------------------------------------------------------------------------
# Step 2: customers, prices and bookings
# ---------------------------------------------------------------------------

class CustomerRegister(BaseModel):
    full_name: str = Field(min_length=2, max_length=120)
    email: EmailStr
    phone: str = Field(min_length=6, max_length=30)
    password: str = Field(min_length=10, max_length=128)


class Place(BaseModel):
    name: str
    lat: float
    lon: float


class Point(BaseModel):
    address: str = Field(min_length=2, max_length=200)
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)


class QuoteRequest(BaseModel):
    pickup: Point
    dropoff: Point
    pickup_at: datetime | None = None          # None = as soon as possible
    passengers: int = Field(default=1, ge=1, le=8)


class QuoteOption(BaseModel):
    vehicle_class: VehicleClass
    price_ore: int
    comparison_price_ore: int
    quote_token: str


class QuoteOut(BaseModel):
    distance_m: int
    duration_s: int
    route_source: str
    period: TariffPeriod
    pickup_at: datetime
    expires_at: datetime
    options: list[QuoteOption]


class RideCreate(BaseModel):
    quote_token: str
    note_to_driver: str = Field(default="", max_length=300)


class RideOut(ORM):
    id: int
    status: RideStatus
    pickup_address: str
    pickup_lat: float
    pickup_lon: float
    dropoff_address: str
    dropoff_lat: float
    dropoff_lon: float
    pickup_at: datetime
    is_prebooked: bool
    passengers: int
    vehicle_class: VehicleClass
    note_to_driver: str
    price_ore: int
    vat_ore: int = 0
    distance_m: int
    duration_s: int
    created_at: datetime
    cancelled_at: datetime | None
    cancel_reason: str


class AdminRideOut(RideOut):
    customer_name: str
    customer_phone: str
    car_number: int | None = None       # the car that has (or is offered) the ride
    gps_suspect: bool = False
    gps_note: str | None = None
    distance_source: str | None = None


class CancelRide(BaseModel):
    reason: str = Field(default="", max_length=200)


class TariffOut(ORM):
    id: int
    vehicle_class: VehicleClass
    period: TariffPeriod
    start_fee_ore: int
    per_km_ore: int
    per_minute_ore: int
    minimum_fare_ore: int
    comparison_price_ore: int = 0
    updated_at: datetime


class TariffUpdate(BaseModel):
    start_fee_ore: int = Field(ge=0, le=100_000)
    per_km_ore: int = Field(ge=0, le=100_000)
    per_minute_ore: int = Field(ge=0, le=100_000)
    minimum_fare_ore: int = Field(ge=0, le=500_000)


# ---------------------------------------------------------------------------
# Step 3: drivers' shifts, positions and receipts
# ---------------------------------------------------------------------------

class ShiftStart(BaseModel):
    vehicle_id: int


class ShiftStatusChange(BaseModel):
    status: ShiftStatus

    @field_validator("status")
    @classmethod
    def driver_settable(cls, value: ShiftStatus) -> ShiftStatus:
        if value not in (ShiftStatus.available, ShiftStatus.on_break):
            raise ValueError("Välj Ledig eller Rast.")
        return value


class Position(BaseModel):
    lat: float = Field(ge=-90, le=90)
    lon: float = Field(ge=-180, le=180)
    heading: float | None = Field(default=None, ge=0, le=360)
    speed_kmh: float | None = Field(default=None, ge=0, le=300)
    accuracy_m: float | None = Field(default=None, ge=0, le=10_000)    # the phone's own accuracy estimate
    odometer_m: float | None = Field(default=None, ge=0)               # the taximeter's distance counter


class AvailableVehicle(ORM):
    id: int
    car_number: int
    registration: str
    make: str
    model: str
    color: str
    vehicle_class: VehicleClass
    seats: int


class AssignRide(BaseModel):
    shift_id: int


class Receipt(BaseModel):
    receipt_number: str
    company_name: str
    company_org_nr: str
    ride_id: int
    pickup_address: str
    dropoff_address: str
    started_at: datetime
    completed_at: datetime
    distance_m: int
    duration_s: int
    vehicle_registration: str
    car_number: int
    driver_number: int
    vehicle_class: VehicleClass
    price_ore: int
    vat_rate_percent: int
    vat_ore: int
    price_type: str
    distance_source: str = "gps"         # taxameter, gps or plan


# ---------- Step 4: automatic dispatch ----------

class DispatchSettings(BaseModel):
    auto_dispatch: bool


# ---------- Step 6: traffic control ends a shift ----------

class EndShift(BaseModel):
    reason: str = Field("Avslutat av trafikledningen", min_length=2, max_length=200)
