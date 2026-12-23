"""Admin: drivers, vehicles, staff and the audit log."""

from datetime import date, timedelta

from .conftest import login

TODAY = date.today()


def new_driver(**overrides):
    data = {"full_name": "Anna Nordin", "email": "anna@test.se", "phone": "070-1234567",
            "driver_number": 12, "taxi_license_number": "tfl123456",
            "taxi_license_expires": str(TODAY + timedelta(days=400))}
    data.update(overrides)
    return data


# ---------- Drivers ----------

def test_new_driver_starts_inactive_with_temporary_password(client, admin):
    response = client.post("/api/admin/drivers", json=new_driver(), headers=admin)
    assert response.status_code == 201
    driver = response.json()
    assert driver["is_active"] is False
    assert driver["taxi_license_number"] == "TFL123456"
    assert len(driver["temporary_password"]) == 12
    # Cannot log in before activation
    assert login(client, "anna@test.se", driver["temporary_password"]).status_code == 403


def test_activate_driver_then_login_must_change_password(client, admin):
    driver = client.post("/api/admin/drivers", json=new_driver(), headers=admin).json()
    activated = client.post(f"/api/admin/drivers/{driver['id']}/activate", json={}, headers=admin).json()
    assert activated["is_active"] is True
    assert activated["approved_at"] is not None
    response = login(client, "anna@test.se", driver["temporary_password"])
    assert response.status_code == 200
    assert response.json()["must_change_password"] is True


def test_cannot_activate_driver_with_expired_licence(client, admin):
    driver = client.post("/api/admin/drivers", headers=admin,
                         json=new_driver(taxi_license_expires=str(TODAY - timedelta(days=1)))).json()
    response = client.post(f"/api/admin/drivers/{driver['id']}/activate", json={}, headers=admin)
    assert response.status_code == 400
    # After renewing the licence it works
    client.patch(f"/api/admin/drivers/{driver['id']}", headers=admin,
                 json={"taxi_license_expires": str(TODAY + timedelta(days=300))})
    assert client.post(f"/api/admin/drivers/{driver['id']}/activate", json={}, headers=admin).status_code == 200


def test_duplicate_driver_is_refused(client, admin):
    client.post("/api/admin/drivers", json=new_driver(), headers=admin)
    response = client.post("/api/admin/drivers", json=new_driver(email="annan@test.se"), headers=admin)
    assert response.status_code == 409                      # same driver number


def test_invalid_email_is_refused(client, admin):
    assert client.post("/api/admin/drivers", json=new_driver(email="inte-epost"), headers=admin).status_code == 422


def test_search_and_filter_drivers(client, admin):
    a = client.post("/api/admin/drivers", json=new_driver(), headers=admin).json()
    client.post("/api/admin/drivers", headers=admin,
                json=new_driver(full_name="Erik Holm", email="erik@test.se", driver_number=13,
                                taxi_license_number="TFL999999"))
    client.post(f"/api/admin/drivers/{a['id']}/activate", json={}, headers=admin)
    assert [d["full_name"] for d in client.get("/api/admin/drivers?q=holm", headers=admin).json()] == ["Erik Holm"]
    assert [d["full_name"] for d in client.get("/api/admin/drivers?active=true", headers=admin).json()] == ["Anna Nordin"]


def test_reset_password(client, admin):
    driver = client.post("/api/admin/drivers", json=new_driver(), headers=admin).json()
    client.post(f"/api/admin/drivers/{driver['id']}/activate", json={}, headers=admin)
    new = client.post(f"/api/admin/drivers/{driver['id']}/reset-password", headers=admin).json()
    assert login(client, "anna@test.se", driver["temporary_password"]).status_code == 401
    assert login(client, "anna@test.se", new["temporary_password"]).status_code == 200


# ---------- Vehicles ----------

def new_vehicle(**overrides):
    data = {"car_number": 101, "registration": "abc 12d", "make": "Volvo", "model": "V60",
            "seats": 4, "vehicle_class": "kombi"}
    data.update(overrides)
    return data


def test_create_vehicle_normalises_registration(client, admin):
    vehicle = client.post("/api/admin/vehicles", json=new_vehicle(), headers=admin).json()
    assert vehicle["registration"] == "ABC12D"
    assert vehicle["is_active"] is True


def test_invalid_registration(client, admin):
    response = client.post("/api/admin/vehicles", json=new_vehicle(registration="12ABC"), headers=admin)
    assert response.status_code == 422


def test_duplicate_vehicle(client, admin):
    client.post("/api/admin/vehicles", json=new_vehicle(), headers=admin)
    assert client.post("/api/admin/vehicles", json=new_vehicle(car_number=102), headers=admin).status_code == 409


def test_deactivate_and_activate_vehicle(client, admin):
    vehicle = client.post("/api/admin/vehicles", json=new_vehicle(), headers=admin).json()
    assert client.post(f"/api/admin/vehicles/{vehicle['id']}/deactivate", json={"reason": "Service"},
                       headers=admin).json()["is_active"] is False
    assert [v["id"] for v in client.get("/api/admin/vehicles?active=true", headers=admin).json()] == []
    assert client.post(f"/api/admin/vehicles/{vehicle['id']}/activate", json={},
                       headers=admin).json()["is_active"] is True


def test_operator_cannot_change_vehicles(client, operator):
    assert client.post("/api/admin/vehicles", json=new_vehicle(), headers=operator).status_code == 403


# ---------- Staff ----------

def test_create_operator(client, admin):
    response = client.post("/api/admin/staff", headers=admin,
                           json={"full_name": "Lina Westin", "email": "lina@test.se", "role": "operator"})
    assert response.status_code == 201
    assert login(client, "lina@test.se", response.json()["temporary_password"]).status_code == 200


def test_staff_role_must_be_admin_or_operator(client, admin):
    response = client.post("/api/admin/staff", headers=admin,
                           json={"full_name": "X", "email": "x@test.se", "role": "driver"})
    assert response.status_code == 422


def test_cannot_deactivate_yourself_or_the_last_admin(client, admin):
    me = client.get("/api/auth/me", headers=admin).json()
    assert client.post(f"/api/admin/staff/{me['id']}/deactivate", json={}, headers=admin).status_code == 400


# ---------- Audit log ----------

def test_changes_are_logged(client, admin):
    driver = client.post("/api/admin/drivers", json=new_driver(), headers=admin).json()
    client.post(f"/api/admin/drivers/{driver['id']}/activate", json={"reason": "Legitimation kontrollerad"},
                headers=admin)
    log = client.get(f"/api/admin/audit?entity=driver&entity_id={driver['id']}", headers=admin).json()
    actions = [entry["action"] for entry in log]
    assert actions == ["driver.activated", "driver.created"]
    assert log[0]["details"]["reason"] == "Legitimation kontrollerad"
    assert log[0]["actor_name"]
