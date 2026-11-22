import dataclasses
import io
import sqlite3
from datetime import datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from app import backup
from app.main import create_app
from app.security import LoginThrottle

from .test_app import make_client


def login(c, password="s3cret-pass"):
    return c.post("/login", data={"username": "admin", "password": password})


# ---- login and headers ------------------------------------------------------

def test_security_headers(app):
    with TestClient(app) as anon:
        response = anon.get("/login")
        assert response.headers["x-frame-options"] == "DENY"
        assert response.headers["x-content-type-options"] == "nosniff"
        assert "frame-ancestors 'none'" in response.headers["content-security-policy"]
        assert response.headers["cache-control"] == "no-store"
        # The API docs load Swagger UI from a CDN, which the policy would block
        assert "content-security-policy" not in anon.get("/api/docs").headers


def test_repeated_failed_logins_lock_out_the_address(app):
    with TestClient(app) as anon:
        for _ in range(5):
            login(anon, "wrong")
        response = login(anon)
        assert "Too many failed logins. Try again in 15 minutes." in response.text
        assert anon.get("/", follow_redirects=False).status_code == 303


def test_login_throttle_window():
    now = [1000.0]
    throttle = LoginThrottle(max_failures=3, lockout_seconds=600, clock=lambda: now[0])
    for _ in range(2):
        throttle.failed("10.0.0.1")
    assert throttle.wait_seconds("10.0.0.1") == 0
    throttle.failed("10.0.0.1")
    assert throttle.wait_seconds("10.0.0.1") == 600
    assert throttle.wait_seconds("10.0.0.2") == 0
    now[0] += 601
    assert throttle.wait_seconds("10.0.0.1") == 0
    throttle.failed("10.0.0.1")
    throttle.succeeded("10.0.0.1")
    assert throttle.wait_seconds("10.0.0.1") == 0


def test_secure_cookie_setting(settings):
    secure = create_app(dataclasses.replace(settings, secure_cookies=True))
    with TestClient(secure, base_url="https://testserver") as c:
        response = login(c)
        cookie = response.history[0].headers["set-cookie"]
        assert "secure" in cookie.lower()


def test_healthz_reports_active_jobs(app):
    with TestClient(app) as anon:
        assert anon.get("/healthz").json() == {"status": "ok", "active_jobs": 0}


# ---- backups ------------------------------------------------------------------

@pytest.fixture
def populated(app, client, settings):
    make_client(client, name="Backup Co")
    run_dir = settings.runs_dir / "7" / "assurance" / "configurations" / "pre"
    run_dir.mkdir(parents=True)
    (run_dir / "running-config.xml").write_text("<config>secret</config>")
    return settings


def client_names(db_path):
    with sqlite3.connect(db_path) as conn:
        return [r[0] for r in conn.execute("select name from clients")]


def test_backup_round_trip(populated, tmp_path_factory):
    settings = populated
    info = backup.create_backup(settings)
    assert info.path.parent == settings.backups_dir
    raw = info.path.read_bytes()
    assert raw.startswith(backup.MAGIC)
    assert b"secret" not in raw and b"Backup Co" not in raw

    target = dataclasses.replace(settings, data_dir=tmp_path_factory.mktemp("restored"))
    assert backup.restore_backup(target, info.path) is None
    assert client_names(target.data_dir / backup.DB_NAME) == ["Backup Co"]
    restored = target.runs_dir / "7" / "assurance" / "configurations" / "pre" / "running-config.xml"
    assert restored.read_text() == "<config>secret</config>"


def test_restore_moves_current_data_aside(populated):
    settings = populated
    info = backup.create_backup(settings)
    aside = backup.restore_backup(settings, info.path, now=datetime(2026, 11, 1, tzinfo=timezone.utc))
    assert aside == settings.data_dir / "pre-restore-20261101-000000"
    assert (aside / backup.DB_NAME).exists() and (aside / "runs").is_dir()
    assert client_names(settings.data_dir / backup.DB_NAME) == ["Backup Co"]


def test_backup_needs_the_same_key(populated, tmp_path_factory):
    info = backup.create_backup(populated)
    other = dataclasses.replace(populated, secret_key="y" * 48, data_dir=tmp_path_factory.mktemp("other"))
    with pytest.raises(backup.BackupError, match="APP_SECRET_KEY doesn't match"):
        backup.restore_backup(other, info.path)
    assert not (other.data_dir / backup.DB_NAME).exists()


@pytest.mark.parametrize("damage", ["truncate", "flip", "append"])
def test_damaged_backup_is_refused(damage):
    data = bytes(range(256)) * 9000  # a little over two chunks
    sealed = io.BytesIO()
    backup.encrypt_stream(io.BytesIO(data), sealed, "k" * 48)
    raw = sealed.getvalue()
    out = io.BytesIO()
    backup.decrypt_stream(io.BytesIO(raw), out, "k" * 48)
    assert out.getvalue() == data

    if damage == "truncate":
        # Drop the whole last chunk, so what's left still decrypts chunk by chunk
        first_len = int.from_bytes(raw[19:23], "big")
        second_end = 23 + first_len + 4 + int.from_bytes(raw[23 + first_len:27 + first_len], "big")
        raw = raw[:second_end]
    elif damage == "flip":
        raw = raw[:100] + bytes([raw[100] ^ 1]) + raw[101:]
    else:
        raw += b"x"
    with pytest.raises(backup.BackupError):
        backup.decrypt_stream(io.BytesIO(raw), io.BytesIO(), "k" * 48)


def test_old_backups_are_pruned(populated):
    settings = dataclasses.replace(populated, backup_keep=2)
    start = datetime(2026, 10, 1, tzinfo=timezone.utc)
    for day in range(4):
        backup.create_backup(settings, now=start + timedelta(days=day))
    names = [b.name for b in backup.list_backups(settings)]
    assert names == ["panos-upgrade-web-20261004-000000.backup", "panos-upgrade-web-20261003-000000.backup"]


def test_scheduler_is_due_when_the_newest_backup_is_old(populated):
    populated = dataclasses.replace(populated, backup_interval_hours=24)
    scheduler = backup.BackupScheduler(populated)
    assert scheduler.seconds_until_due() == 0
    backup.create_backup(populated, now=datetime.now(timezone.utc) - timedelta(hours=23))
    assert 3500 < scheduler.seconds_until_due() <= 3600
    assert not backup.BackupScheduler(dataclasses.replace(populated, backup_interval_hours=0)).enabled


def test_backups_page(populated, client):
    response = client.get("/backups")
    assert response.status_code == 200
    assert "No backups yet." in response.text

    response = client.post("/backups")
    assert "Backup saved: panos-upgrade-web-" in response.text
    name = backup.list_backups(populated)[0].name
    assert name in response.text

    download = client.get(f"/backups/{name}")
    assert download.status_code == 200
    assert download.content.startswith(backup.MAGIC)
    assert client.get("/backups/panos-upgrade-web-20990101-000000.backup").status_code == 404
    assert client.get("/backups/..%2Fpanos-upgrade-web.db").status_code == 404


def test_backup_command_line(populated, monkeypatch, capsys):
    monkeypatch.setattr(backup, "load_settings", lambda: populated)
    assert backup.main(["create"]) == 0
    assert "Backup saved:" in capsys.readouterr().out
    assert backup.main(["list"]) == 0
    assert ".backup" in capsys.readouterr().out
    assert backup.main(["restore"]) == 2


def test_app_makes_a_backup_at_startup_when_one_is_due(settings):
    import time

    app = create_app(dataclasses.replace(settings, backup_interval_hours=24))
    with TestClient(app):
        for _ in range(50):
            if backup.list_backups(settings):
                break
            time.sleep(0.1)
    assert len(backup.list_backups(settings)) == 1
