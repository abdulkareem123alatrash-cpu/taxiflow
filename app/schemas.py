"""
Request and response shapes for the API (Pydantic).

FastAPI uses these to validate incoming data and to document the API
automatically at /docs.
"""

import re
from datetime import date, datetime

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from .models import Role, VehicleClass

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
