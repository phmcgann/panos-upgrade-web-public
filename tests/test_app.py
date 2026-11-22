from fastapi.testclient import TestClient
from sqlalchemy import select

from app import panos_client
from app.crypto import CredentialCipher
from app.models import Client, Device


def db(app):
    return app.state.sessionmaker()


def make_client(client, **extra):
    data = {"name": "Acme", "default_username": "admin", "default_password": "pw1"} | extra
    response = client.post("/clients", data=data, follow_redirects=False)
    assert response.status_code == 303
    return int(response.headers["location"].rsplit("/", 1)[1])


def test_requires_login(app):
    with TestClient(app) as anon:
        assert anon.get("/", follow_redirects=False).headers["location"] == "/login"
        assert anon.get("/api/clients").status_code == 401


def test_wrong_password_rejected(app):
    with TestClient(app) as anon:
        anon.post("/login", data={"username": "admin", "password": "nope"})
        assert anon.get("/", follow_redirects=False).status_code == 303


def test_client_password_is_encrypted(app, client, settings):
    client_id = make_client(client)
    with db(app) as s:
        stored = s.get(Client, client_id).default_password_enc
    assert stored and "pw1" not in stored
    assert CredentialCipher(settings.secret_key).decrypt(stored) == "pw1"


def test_blank_password_keeps_existing(app, client):
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/edit", data={"name": "Acme", "default_username": "admin"})
    with db(app) as s:
        assert s.get(Client, client_id).default_password_enc
    client.post(f"/clients/{client_id}/edit",
                data={"name": "Acme", "default_username": "admin", "clear_password": "true"})
    with db(app) as s:
        assert s.get(Client, client_id).default_password_enc is None


def test_test_connection_uses_client_default_credentials(app, client, monkeypatch):
    seen = {}

    def fake_test(target, timeout):
        seen["target"] = target
        return panos_client.ConnectionResult(
            ok=True, message="PA-440 running PAN-OS 11.1.4",
            facts={"model": "PA-440", "sw_version": "11.1.4", "serial": "0123",
                   "ha_state": "disabled", "ha_peer_serial": None},
        )

    monkeypatch.setattr(panos_client, "test_connection", fake_test)
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw1", "device_type": "firewall", "hostname": "203.0.113.5"})
    device_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]

    result = client.post(f"/api/devices/{device_id}/test").json()
    assert result["ok"] is True
    assert seen["target"].username == "admin" and seen["target"].password == "pw1"
    assert result["device"]["sw_version"] == "11.1.4"
    assert result["device"]["serial"] == "0123"


def test_missing_credentials_reported(app, client):
    client_id = make_client(client, default_username="", default_password="")
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw1", "device_type": "firewall", "hostname": "203.0.113.5"})
    device_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    result = client.post(f"/api/devices/{device_id}/test").json()
    assert result["ok"] is False
    assert "No credentials" in result["message"]


def test_discover_imports_managed_firewalls(app, client, monkeypatch):
    found = [
        {"serial": "001", "hostname": "branch-fw", "ip_address": "10.0.0.1", "model": "PA-440",
         "sw_version": "10.2.9", "ha_state": None, "ha_peer_serial": None},
        {"serial": "002", "hostname": "dc-fw-a", "ip_address": "10.0.0.2", "model": "PA-3410",
         "sw_version": "10.2.9", "ha_state": "active", "ha_peer_serial": "003"},
    ]
    monkeypatch.setattr(panos_client, "discover_managed_firewalls", lambda target, timeout: found)
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]

    client.post(f"/devices/{pano_id}/discover")
    client.post(f"/devices/{pano_id}/discover")  # running twice adds no duplicates

    with db(app) as s:
        firewalls = s.scalars(select(Device).where(Device.device_type == "firewall")).all()
    assert {f.serial for f in firewalls} == {"001", "002"}
    assert all(f.connection_mode == "via_panorama" and f.panorama_id == pano_id for f in firewalls)


def test_via_panorama_target_uses_panorama_address(app, client, monkeypatch):
    seen = {}
    monkeypatch.setattr(
        panos_client, "test_connection",
        lambda target, timeout: seen.setdefault("t", target) and panos_client.ConnectionResult(True, "ok"),
    )
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9",
                      "username": "pano-admin", "password": "pano-pw"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw", "device_type": "firewall", "connection_mode": "via_panorama",
                      "panorama_id": str(pano_id), "serial": "007"})
    fw = [d for d in client.get(f"/api/clients/{client_id}/devices").json() if d["name"] == "fw"][0]

    client.post(f"/api/devices/{fw['id']}/test")
    target = seen["t"]
    assert (target.hostname, target.serial, target.username) == ("203.0.113.9", "007", "pano-admin")


def test_via_panorama_requires_serial(app, client):
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw", "device_type": "firewall", "connection_mode": "via_panorama",
                      "panorama_id": str(pano_id)})
    names = [d["name"] for d in client.get(f"/api/clients/{client_id}/devices").json()]
    assert names == ["pano"]


def test_pages_render(app, client):
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    for url in ["/", f"/clients/{client_id}", f"/clients/{client_id}/edit",
                f"/clients/{client_id}/devices/new", f"/devices/{pano_id}/edit"]:
        response = client.get(url)
        assert response.status_code == 200, url


def test_delete_client_removes_devices(app, client):
    client_id = make_client(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw1", "device_type": "firewall", "hostname": "203.0.113.5"})
    client.post(f"/clients/{client_id}/delete")
    with db(app) as s:
        assert s.scalars(select(Device)).all() == []
