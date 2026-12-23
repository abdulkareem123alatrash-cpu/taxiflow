"""Login, roles and passwords."""

from datetime import date, timedelta

from app.models import Role

from .conftest import PASSWORD, auth_headers, login, make_user


def test_health(client):
    assert client.get("/api/health").json()["status"] == "ok"


def test_login_and_me(client):
    make_user(Role.admin, "admin@test.se")
    headers = auth_headers(client, "admin@test.se")
    me = client.get("/api/auth/me", headers=headers).json()
    assert me["role"] == "admin"


def test_email_is_case_insensitive(client):
    make_user(Role.admin, "admin@test.se")
    assert login(client, "ADMIN@Test.se").status_code == 200


def test_wrong_password(client):
    make_user(Role.admin, "admin@test.se")
    assert login(client, "admin@test.se", "fel").status_code == 401


def test_lockout_after_five_failures(client):
    make_user(Role.admin, "admin@test.se")
    for _ in range(5):
        login(client, "admin@test.se", "fel")
    assert login(client, "admin@test.se").status_code == 429     # even the right password


def test_inactive_driver_cannot_log_in(client):
    make_user(Role.driver, "forare@test.se", active=False)
    response = login(client, "forare@test.se")
    assert response.status_code == 403
    assert "inte aktiverat" in response.json()["detail"]


def test_driver_with_expired_licence_cannot_log_in(client):
    make_user(Role.driver, "forare@test.se", license_expires=date.today() - timedelta(days=1))
    response = login(client, "forare@test.se")
    assert response.status_code == 403
    assert "gått ut" in response.json()["detail"]


def test_deactivation_locks_out_at_once(client, admin):
    make_user(Role.driver, "forare@test.se", driver_number=5)
    driver_headers = auth_headers(client, "forare@test.se")
    driver_id = client.get("/api/auth/me", headers=driver_headers).json()["id"]
    client.post(f"/api/admin/drivers/{driver_id}/deactivate", json={"reason": "test"}, headers=admin)
    # The token the driver already has stops working
    assert client.get("/api/auth/me", headers=driver_headers).status_code == 401


def test_no_token_and_bad_token(client):
    assert client.get("/api/auth/me").status_code == 401
    assert client.get("/api/auth/me", headers={"Authorization": "Bearer fake"}).status_code == 401


def test_roles_are_enforced(client, operator):
    make_user(Role.driver, "forare@test.se")
    driver = auth_headers(client, "forare@test.se")
    assert client.get("/api/admin/drivers", headers=operator).status_code == 403
    assert client.get("/api/admin/drivers", headers=driver).status_code == 403
    assert client.get("/api/admin/vehicles", headers=driver).status_code == 403
    assert client.get("/api/admin/vehicles", headers=operator).status_code == 200   # operators may see cars


def test_change_password(client):
    make_user(Role.admin, "admin@test.se")
    headers = auth_headers(client, "admin@test.se")
    response = client.post("/api/auth/change-password", headers=headers,
                           json={"current_password": PASSWORD, "new_password": "ett-nytt-losen-99"})
    assert response.status_code == 204
    assert login(client, "admin@test.se").status_code == 401
    assert login(client, "admin@test.se", "ett-nytt-losen-99").status_code == 200


def test_new_password_must_be_long_enough(client):
    make_user(Role.admin, "admin@test.se")
    headers = auth_headers(client, "admin@test.se")
    response = client.post("/api/auth/change-password", headers=headers,
                           json={"current_password": PASSWORD, "new_password": "kort"})
    assert response.status_code == 422


def test_production_refuses_default_secret():
    import pytest
    from app.config import Settings, check_production_settings
    with pytest.raises(RuntimeError):
        check_production_settings(Settings(production=True, secret_key="change-me-in-production"))
    check_production_settings(Settings(production=True, secret_key="x" * 40))   # fine
