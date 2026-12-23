"""
The pricing engine.

  price = start fee + km × price per km + minutes × price per minute
          (never less than the minimum fare), rounded to whole kronor.

Swedish rules (Transportstyrelsen, TSFS 2013:41): the comparison price
(jämförpris) is the price incl. VAT for a 10 km ride that takes 15 minutes,
including any start fee. Customers must be able to judge the price before
the ride – here they get a fixed price before booking.

A quote is a signed token: the customer's app sends it back when booking,
and the signature proves the price was not changed on the way.
"""

from datetime import datetime, timedelta, timezone
from zoneinfo import ZoneInfo

import jwt

from .config import get_settings
from .models import Tariff, TariffPeriod, VehicleClass

STOCKHOLM = ZoneInfo("Europe/Stockholm")
QUOTE_MINUTES = 10
VAT_RATE = 0.06                     # Swedish VAT on taxi rides
COMPARISON_KM, COMPARISON_MIN = 10, 15

MAX_PASSENGERS = {VehicleClass.standard: 4, VehicleClass.kombi: 4,
                  VehicleClass.storbil: 8, VehicleClass.rullstol: 4}


def period_for(moment: datetime) -> TariffPeriod:
    """Weekdays 06:00–19:00 is "dag", everything else is "kväll/helg" (Swedish time)."""
    local = moment.astimezone(STOCKHOLM)
    if local.weekday() < 5 and 6 <= local.hour < 19:
        return TariffPeriod.dag
    return TariffPeriod.kvall_helg


def round_to_krona(ore: float) -> int:
    return int(round(ore / 100)) * 100


def price_ore(tariff: Tariff, distance_m: int, duration_s: int) -> int:
    raw = (tariff.start_fee_ore
           + tariff.per_km_ore * distance_m / 1000
           + tariff.per_minute_ore * duration_s / 60)
    return round_to_krona(max(raw, tariff.minimum_fare_ore))


def comparison_price_ore(tariff: Tariff) -> int:
    """Jämförpris: 10 km in 15 minutes, start fee included."""
    return price_ore(tariff, COMPARISON_KM * 1000, COMPARISON_MIN * 60)


def vat_included(total_ore: int) -> int:
    return round(total_ore * VAT_RATE / (1 + VAT_RATE))


def tariff_snapshot(tariff: Tariff) -> dict:
    return {"period": tariff.period.value, "start_fee_ore": tariff.start_fee_ore,
            "per_km_ore": tariff.per_km_ore, "per_minute_ore": tariff.per_minute_ore,
            "minimum_fare_ore": tariff.minimum_fare_ore}


# ---------- Signed quotes ----------

def sign_quote(data: dict) -> tuple[str, datetime]:
    expires = datetime.now(timezone.utc) + timedelta(minutes=QUOTE_MINUTES)
    token = jwt.encode({**data, "kind": "quote", "exp": expires}, get_settings().secret_key, algorithm="HS256")
    return token, expires


def read_quote(token: str) -> dict:
    """Raises ValueError if the quote was changed or has expired."""
    try:
        data = jwt.decode(token, get_settings().secret_key, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise ValueError("Priset har gått ut. Hämta ett nytt pris.")
    except jwt.PyJWTError:
        raise ValueError("Ogiltigt pris. Hämta ett nytt pris.")
    if data.get("kind") != "quote":
        raise ValueError("Ogiltigt pris. Hämta ett nytt pris.")
    return data


# ---------- Default price list ----------

# Invented example prices in kronor: (start fee, per km, per minute, minimum fare)
DEFAULT_TARIFFS = {
    (VehicleClass.standard, TariffPeriod.dag): (49, 14, 7, 129),
    (VehicleClass.standard, TariffPeriod.kvall_helg): (59, 16, 8, 149),
    (VehicleClass.kombi, TariffPeriod.dag): (55, 15, 7, 139),
    (VehicleClass.kombi, TariffPeriod.kvall_helg): (65, 17, 8, 159),
    (VehicleClass.storbil, TariffPeriod.dag): (79, 20, 9, 199),
    (VehicleClass.storbil, TariffPeriod.kvall_helg): (89, 23, 10, 229),
    (VehicleClass.rullstol, TariffPeriod.dag): (59, 15, 8, 149),
    (VehicleClass.rullstol, TariffPeriod.kvall_helg): (69, 17, 9, 169),
}


def default_tariffs() -> list[Tariff]:
    return [Tariff(vehicle_class=vc, period=p, start_fee_ore=s * 100, per_km_ore=k * 100,
                   per_minute_ore=m * 100, minimum_fare_ore=mn * 100)
            for (vc, p), (s, k, m, mn) in DEFAULT_TARIFFS.items()]
