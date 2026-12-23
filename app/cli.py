"""
Command-line tools.

  python -m app.cli init-db             create the tables
  python -m app.cli create-admin EMAIL  create an admin (you choose the password)
  python -m app.cli seed-demo           demo drivers, cars and prices in Västernorrland
  python -m app.cli seed-tariffs        only the example price list
"""

import argparse
import getpass
import random
import sys
from datetime import date, datetime, timedelta, timezone

from sqlalchemy import func, select

from .db import SessionLocal, create_tables
from .models import DriverProfile, Role, Tariff, User, Vehicle, VehicleClass
from .pricing import default_tariffs
from .security import hash_password

# Invented people – any likeness to real persons is a coincidence
FIRST = ["Anna", "Erik", "Sara", "Johan", "Maria", "Ahmed", "Lina", "Mohammed", "Elin", "Oskar",
         "Fatima", "Jonas", "Emma", "Ali", "Ida", "Daniel", "Sofia", "Hassan", "Karin", "Viktor"]
LAST = ["Nordin", "Sjöberg", "Holm", "Lindqvist", "Berglund", "Öberg", "Hägglund", "Sundström",
        "Westin", "Edlund", "Nyström", "Forsberg", "Wikström", "Hedlund", "Söderberg"]
CARS = [("Toyota", "Corolla Touring", VehicleClass.kombi, 4), ("Volvo", "V60", VehicleClass.kombi, 4),
        ("Tesla", "Model Y", VehicleClass.standard, 4), ("Toyota", "Camry", VehicleClass.standard, 4),
        ("Mercedes-Benz", "Vito", VehicleClass.storbil, 8), ("Volkswagen", "Caddy Maxi", VehicleClass.rullstol, 4),
        ("Kia", "Niro", VehicleClass.standard, 4), ("Volvo", "XC60", VehicleClass.standard, 4)]
COLORS = ["Svart", "Vit", "Silver", "Grå", "Mörkblå"]


def ask_password() -> str:
    password = getpass.getpass("Välj ett lösenord (minst 10 tecken): ")
    if len(password) < 10:
        sys.exit("Lösenordet måste vara minst 10 tecken.")
    if password != getpass.getpass("Upprepa lösenordet: "):
        sys.exit("Lösenorden matchar inte.")
    return password


def create_admin(email: str, name: str) -> None:
    password = ask_password()
    with SessionLocal() as db:
        user = db.scalar(select(User).where(func.lower(User.email) == email.lower()))
        if user is None:
            user = User(email=email.lower(), full_name=name, role=Role.admin)
            db.add(user)
        user.role, user.is_active, user.must_change_password = Role.admin, True, False
        user.password_hash = hash_password(password)
        db.commit()
    print(f"Admin {email} är klar. Logga in på http://127.0.0.1:8000/admin/")


def random_registration(rng: random.Random) -> str:
    letters = "ABCDEFGHJKLMNPRSTUWXYZ"   # letters used on Swedish plates
    last = rng.choice(letters + "0123456789")
    return "".join(rng.choice(letters) for _ in range(3)) + f"{rng.randint(0, 99):02d}" + last


def seed_demo(drivers: int = 16, cars: int = 12) -> None:
    """Invented drivers and cars. All demo accounts get the password you choose."""
    print("Alla demokonton (förare och en operatör) får samma lösenord.")
    password_hash = hash_password(ask_password())
    rng = random.Random(7)
    today = date.today()
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Vehicle)):
            sys.exit("Det finns redan bilar i databasen – demodata läggs bara i en tom databas.")
        for n in range(1, cars + 1):
            make, model, vclass, seats = CARS[(n - 1) % len(CARS)]
            db.add(Vehicle(car_number=100 + n, registration=random_registration(rng), make=make, model=model,
                           color=rng.choice(COLORS), seats=seats, vehicle_class=vclass,
                           taximeter_serial=f"TX-{rng.randint(100000, 999999)}"))
        used = set()
        for n in range(1, drivers + 1):
            while True:
                name = f"{rng.choice(FIRST)} {rng.choice(LAST)}"
                if name not in used:
                    used.add(name)
                    break
            email = name.lower().replace(" ", ".").translate(str.maketrans("åäö", "aao")) + "@demo.taxiflow.se"
            # Most drivers active; one waiting for approval, one with an expired licence
            expires = today + timedelta(days=rng.randint(60, 1500))
            active = True
            if n == drivers - 1:
                active = False
            if n == drivers:
                active, expires = False, today - timedelta(days=12)
            user = User(email=email, full_name=name, phone=f"070-{rng.randint(1000000, 9999999)}",
                        password_hash=password_hash, role=Role.driver, is_active=active)
            user.driver = DriverProfile(driver_number=n, taxi_license_number=f"TFL{rng.randint(100000, 999999)}",
                                        taxi_license_expires=expires,
                                        approved_at=datetime.now(timezone.utc) if active else None)
            db.add(user)
        db.add(User(email="operator@demo.taxiflow.se", full_name="Trafikledare Demo",
                    password_hash=password_hash, role=Role.operator))
        db.commit()
    print(f"Klart: {drivers} förare, {cars} bilar och en operatör (operator@demo.taxiflow.se).")


def seed_tariffs() -> None:
    with SessionLocal() as db:
        if db.scalar(select(func.count()).select_from(Tariff)):
            print("Det finns redan en prislista – ändra den i admin under Priser.")
            return
        db.add_all(default_tariffs())
        db.commit()
    print("Exempelprislistan är inlagd. Ändra priserna i admin under Priser.")


def main() -> None:
    parser = argparse.ArgumentParser(prog="python -m app.cli")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("init-db", help="Skapa tabellerna")
    admin = sub.add_parser("create-admin", help="Skapa en admin")
    admin.add_argument("email")
    admin.add_argument("--name", default="Administratör")
    sub.add_parser("seed-demo", help="Demoförare, demobilar och priser")
    sub.add_parser("seed-tariffs", help="Bara exempelprislistan")
    args = parser.parse_args()

    create_tables()
    if args.command == "create-admin":
        create_admin(args.email, args.name)
    elif args.command == "seed-demo":
        seed_demo()
        seed_tariffs()
    elif args.command == "seed-tariffs":
        seed_tariffs()
    else:
        print("Tabellerna är skapade.")


if __name__ == "__main__":
    main()
