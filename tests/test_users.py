from fastapi.testclient import TestClient
from sqlalchemy import select

from app import panos_client, users
from app.models import AuditEvent, Job, User

from .conftest import pdf_text
from .test_readiness import add_firewall


def login(c, username, password):
    return c.post("/login", data={"username": username, "password": password}, follow_redirects=False)


def add_user(admin_client, username="dana", password="temporary-pass-1", role="engineer", full_name="Dana Kim"):
    response = admin_client.post("/users", data={"username": username, "full_name": full_name, "role": role,
                                                  "password": password}, follow_redirects=False)
    assert response.status_code == 303 and response.headers["location"] == "/users"


def logged_in_as(app, username, password, new_password="dana-own-password"):
    """A client logged in as a user created by an admin, past the first-login password change."""
    c = TestClient(app)
    c.__enter__()
    login(c, username, password)
    c.post("/account/password", data={"current_password": password, "new_password": new_password,
                                      "confirm_password": new_password})
    return c


def actions(app):
    with app.state.sessionmaker() as s:
        return [(e.username, e.action, e.target) for e in s.scalars(select(AuditEvent).order_by(AuditEvent.id))]


def test_passwords_are_hashed():
    stored = users.hash_password("correct horse battery")
    assert stored.startswith("scrypt$") and "correct" not in stored
    assert users.verify_password("correct horse battery", stored)
    assert not users.verify_password("wrong", stored)
    assert not users.verify_password("anything", "not-a-hash")
    assert users.hash_password("same") != users.hash_password("same")


def test_first_admin_comes_from_env_settings(app):
    with app.state.sessionmaker() as s:
        admin = s.scalars(select(User)).one()
    assert admin.username == "admin" and admin.is_admin and not admin.must_change_password
    with TestClient(app) as c:
        assert login(c, "admin", "s3cret-pass").headers["location"] == "/"
        assert c.get("/").status_code == 200


def test_old_style_sessions_are_not_accepted(app):
    with TestClient(app) as c:
        c.cookies.clear()
        assert c.get("/", follow_redirects=False).headers["location"] == "/login"


def test_new_user_must_choose_a_password_first(app, client):
    add_user(client)
    with TestClient(app) as c:
        assert login(c, "dana", "temporary-pass-1").headers["location"] == "/account"
        assert c.get("/", follow_redirects=False).headers["location"] == "/account"
        assert c.get("/api/clients").status_code == 403
        assert "Choose a new password to continue" in c.get("/account").text

        short = c.post("/account/password", data={"current_password": "temporary-pass-1",
                                                  "new_password": "short", "confirm_password": "short"})
        assert "at least 12 characters" in short.text
        same = c.post("/account/password", data={"current_password": "temporary-pass-1",
                                                 "new_password": "temporary-pass-1",
                                                 "confirm_password": "temporary-pass-1"})
        assert "different from the current one" in same.text
        c.post("/account/password", data={"current_password": "temporary-pass-1",
                                          "new_password": "dana-own-password",
                                          "confirm_password": "dana-own-password"})
        assert c.get("/", follow_redirects=False).status_code == 200


def test_engineers_cannot_manage_users(app, client):
    add_user(client)
    c = logged_in_as(app, "dana", "temporary-pass-1")
    assert c.get("/").status_code == 200
    assert c.get("/users").status_code == 403
    assert c.get("/activity").status_code == 403
    assert c.post("/users", data={"username": "eve", "role": "admin", "password": "x" * 12}).status_code == 403
    assert "/users" not in c.get("/").text


def test_user_validation(app, client):
    for data, message in [
        ({"username": "Bad Name"}, "Usernames are 2 to 100 characters"),
        ({"password": "short"}, "at least 12 characters"),
        ({"role": "owner"}, "Unknown role"),
        ({"username": "admin"}, "already a user named admin"),
    ]:
        form = {"username": "dana", "full_name": "", "role": "engineer", "password": "long-enough-pass"} | data
        assert message in client.post("/users", data=form).text


def test_admin_cannot_lock_themselves_out(app, client):
    with app.state.sessionmaker() as s:
        admin_id = s.scalars(select(User)).one().id
    response = client.post(f"/users/{admin_id}/edit", data={"role": "engineer", "active": "true"})
    assert "remove your own admin role" in response.text
    response = client.post(f"/users/{admin_id}/edit", data={"role": "admin"})
    assert "deactivate yourself" in response.text


def test_password_change_ends_other_sessions(app, client):
    add_user(client)
    first = logged_in_as(app, "dana", "temporary-pass-1")
    second = TestClient(app)
    second.__enter__()
    login(second, "dana", "dana-own-password")
    assert second.get("/", follow_redirects=False).status_code == 200

    first.post("/account/password", data={"current_password": "dana-own-password",
                                          "new_password": "dana-newer-password",
                                          "confirm_password": "dana-newer-password"})
    assert first.get("/", follow_redirects=False).status_code == 200
    assert second.get("/", follow_redirects=False).headers["location"] == "/login"


def test_deactivating_a_user_ends_their_session(app, client):
    add_user(client)
    c = logged_in_as(app, "dana", "temporary-pass-1")
    with app.state.sessionmaker() as s:
        dana_id = s.scalar(select(User.id).where(User.username == "dana"))
    client.post(f"/users/{dana_id}/edit", data={"full_name": "Dana Kim", "role": "engineer"})
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    with TestClient(app) as again:
        assert login(again, "dana", "dana-own-password").headers["location"] == "/login"


def test_admin_password_reset_is_temporary(app, client):
    add_user(client)
    logged_in_as(app, "dana", "temporary-pass-1")
    with app.state.sessionmaker() as s:
        dana_id = s.scalar(select(User.id).where(User.username == "dana"))
    client.post(f"/users/{dana_id}/edit", data={"full_name": "Dana Kim", "role": "engineer", "active": "true",
                                                "new_password": "reset-by-admin-1"})
    with TestClient(app) as c:
        assert login(c, "dana", "reset-by-admin-1").headers["location"] == "/account"


def test_jobs_record_who_started_them(app, client, monkeypatch):
    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: (_ for _ in ()).throw(OSError("down")))
    _, device_id = add_firewall(client)
    add_user(client)
    c = logged_in_as(app, "dana", "temporary-pass-1")
    response = c.post(f"/devices/{device_id}/readiness", follow_redirects=False)
    job_id = int(response.headers["location"].rsplit("/", 1)[1])
    app.state.runner.wait()
    with app.state.sessionmaker() as s:
        assert s.get(Job, job_id).started_by == "Dana Kim"
    assert "by Dana Kim" in c.get(f"/jobs/{job_id}").text
    assert c.get(f"/api/jobs/{job_id}").json()["started_by"] == "Dana Kim"
    assert "Prepared for Acme by Dana Kim" in pdf_text(c.get(f"/jobs/{job_id}/report.pdf"))

    # A bare username is never printed on a client's report
    response = client.post(f"/devices/{device_id}/readiness", follow_redirects=False)
    admin_job = int(response.headers["location"].rsplit("/", 1)[1])
    app.state.runner.wait()
    text = pdf_text(client.get(f"/jobs/{admin_job}/report.pdf"))
    assert "Prepared for Acme" in text and "by admin" not in text


def test_users_can_set_their_own_name(app, client):
    client.post("/account/name", data={"full_name": "Pat Admin"})
    assert "Pat Admin" in client.get("/").text


def test_activity_log(app, client):
    with TestClient(app) as anon:
        login(anon, "admin", "wrong-password")
    client_id = int(client.post("/clients", data={"name": "Acme"}, follow_redirects=False)
                    .headers["location"].rsplit("/", 1)[1])
    client.post(f"/clients/{client_id}/edit", data={"name": "Acme", "default_password": "new"})
    client.post(f"/clients/{client_id}/delete")
    add_user(client)

    recorded = actions(app)
    assert (None, "user.created", "admin") in recorded
    assert ("admin", "login", "") in recorded
    assert ("admin", "login.failed", "") in recorded
    assert ("admin", "client.created", "Acme") in recorded
    assert ("admin", "client.deleted", "Acme") in recorded
    assert ("admin", "user.created", "dana") in recorded
    with app.state.sessionmaker() as s:
        changed = s.scalar(select(AuditEvent).where(AuditEvent.action == "client.updated"))
        assert changed.detail == "password changed" and changed.address == "testclient"

    page = client.get("/activity").text
    assert "Failed login" in page and "Deleted client" in page and "Added user" in page
    assert "Added user" not in client.get("/activity?username=nobody").text


def test_users_command_line(app, client, settings, monkeypatch, capsys):
    from app import config

    add_user(client)
    monkeypatch.setattr(config, "load_settings", lambda: settings)
    assert users.main(["list"]) == 0
    assert "dana" in capsys.readouterr().out
    assert users.main(["reset-password", "dana"]) == 0
    temporary = capsys.readouterr().out.split(": ", 1)[1].split()[0]
    with TestClient(app) as c:
        assert login(c, "dana", temporary).headers["location"] == "/account"
    assert users.main(["reset-password", "nobody"]) == 1
