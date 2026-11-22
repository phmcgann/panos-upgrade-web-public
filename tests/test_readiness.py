import sqlite3

from panos_upgrade_assurance.utils import CheckResult, CheckStatus
from sqlalchemy import select

from app import assurance, panos_client
from app.config import Settings
from app.main import create_app
from app.models import Device, Job, Snapshot

from .conftest import pdf_text


class FakeChecker:
    """Stands in for CheckFirewall: every check passes unless told otherwise."""

    overrides = {}

    def __init__(self, proxy, skip_force_locale=False):
        pass

    def __getattr__(self, name):
        def check(**kwargs):
            outcome = self.overrides.get(name, CheckResult(status=CheckStatus.SUCCESS))
            if isinstance(outcome, Exception):
                raise outcome
            return outcome
        return check

    def run_snapshots(self, areas):
        area = areas[0]
        if area == "bgp_peers":
            raise RuntimeError("BGP not configured")
        return {area: {"a": 1, "b": 2}}


def run(overrides=None, device=None, options=None):
    FakeChecker.overrides = overrides or {}
    lines = []
    report = assurance.run_readiness(object(), device or {"ha_state": "disabled"}, options or {}, lines.append)
    return report, lines


def test_all_pass_is_ready(monkeypatch):
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    report, lines = run()
    assert report.verdict == assurance.READY
    ha = next(c for c in report.checks if c["key"] == "ha")
    assert ha["outcome"] == assurance.SKIPPED  # HA disabled on this device
    assert "bgp_peers" in report.snapshot_errors and "routes" in report.snapshot
    assert any("PASS" in line for line in lines)


def test_blocker_failure_is_not_ready(monkeypatch):
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    report, _ = run({"check_pending_changes": CheckResult(reason="Pending changes found")})
    assert report.verdict == assurance.NOT_READY
    assert report.checks[0]["outcome"] == assurance.FAIL


def test_warning_failure_and_exceptions(monkeypatch):
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    report, _ = run({
        "check_ntp_synchronization": CheckResult(reason="No NTP"),
        "check_mp_cpu_utilization": ValueError("boom"),
        "check_panorama_connectivity": CheckResult(status=CheckStatus.ERROR,
                                                    reason="Device not configured with Panorama."),
    })
    outcomes = {c["key"]: c["outcome"] for c in report.checks}
    assert outcomes["ntp_sync"] == assurance.WARN
    assert outcomes["mp_cpu_utilization"] == assurance.ERROR
    assert outcomes["panorama"] == assurance.SKIPPED
    assert report.verdict == assurance.READY_WITH_WARNINGS


def test_target_version_passed_to_disk_check(monkeypatch):
    seen = {}

    class Recorder(FakeChecker):
        def check_free_disk_space(self, **kwargs):
            seen.update(kwargs)
            return CheckResult(status=CheckStatus.SUCCESS)

    monkeypatch.setattr(assurance, "CheckFirewall", Recorder)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    run(options={"target_version": "11.2.4"})
    assert seen == {"image_version": "11.2.4"}


class FakeFirewall:
    def show_system_info(self):
        return {"system": {"model": "PA-440", "sw-version": "11.1.4", "serial": "001"}}


def add_firewall(client):
    response = client.post("/clients", data={"name": "Acme", "default_username": "u", "default_password": "p"},
                           follow_redirects=False)
    client_id = int(response.headers["location"].rsplit("/", 1)[1])
    client.post(f"/clients/{client_id}/devices",
                data={"name": "fw1", "device_type": "firewall", "hostname": "203.0.113.5"})
    device_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    return client_id, device_id


def test_readiness_job_end_to_end(app, client, monkeypatch):
    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: FakeFirewall())
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    FakeChecker.overrides = {}
    client_id, device_id = add_firewall(client)

    response = client.post(f"/devices/{device_id}/readiness", data={"target_version": "11.2.4"},
                           follow_redirects=False)
    job_id = int(response.headers["location"].rsplit("/", 1)[1])
    app.state.runner.wait()

    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["done"] and data["status"] == "passed"
    assert "Connected: PA-440" in data["log"]
    assert data["result"]["snapshot_id"]
    with app.state.sessionmaker() as s:
        device = s.get(Device, device_id)
        assert device.readiness_status == "ready" and device.readiness_job_id == job_id
        assert s.scalars(select(Snapshot)).one().data["routes"]
    assert client.get(f"/jobs/{job_id}").status_code == 200
    assert client.get(f"/devices/{device_id}").status_code == 200
    assert client.get(f"/jobs?client_id={client_id}").status_code == 200
    report = client.get(f"/jobs/{job_id}/report.json")
    assert report.json()["snapshot"]["routes"]
    text = pdf_text(client.get(f"/jobs/{job_id}/report.pdf"))
    assert "UPGRADE READINESS CHECK" in text and "Ready to upgrade" in text and "fw1" in text

    # Incremental log polling returns only new text
    offset = data["offset"]
    assert client.get(f"/api/jobs/{job_id}?offset={offset}").json()["log"] == ""


def test_readiness_job_connection_error(app, client, monkeypatch):
    def broken(target, timeout):
        raise OSError("URLError: reason: [Errno 113] No route to host")

    monkeypatch.setattr(panos_client, "build_device", broken)
    _, device_id = add_firewall(client)
    response = client.post(f"/devices/{device_id}/readiness", follow_redirects=False)
    job_id = int(response.headers["location"].rsplit("/", 1)[1])
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "error"
    assert "No route" in data["summary"]


def test_client_wide_readiness_includes_panorama(app, client, monkeypatch):
    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: FakeFirewall())
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    client_id, _ = add_firewall(client)
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    client.post(f"/clients/{client_id}/readiness")
    app.state.runner.wait()
    with app.state.sessionmaker() as s:
        jobs = s.scalars(select(Job)).all()
    assert sorted(j.device_name for j in jobs) == ["fw1", "pano"]


def test_import_keeps_duplicate_hostnames_distinct(app, client, monkeypatch):
    found = [
        {"serial": "099982000101", "hostname": "edge", "ip_address": "10.0.0.2", "model": "PA-820",
         "sw_version": "11.1.10", "ha_state": None, "ha_peer_serial": None},
        {"serial": "099952000102", "hostname": "edge", "ip_address": "10.0.0.3", "model": "PA-520",
         "sw_version": "12.1.8", "ha_state": None, "ha_peer_serial": None},
    ]
    monkeypatch.setattr(panos_client, "discover_managed_firewalls", lambda target, timeout: found)
    response = client.post("/clients", data={"name": "Acme", "default_username": "u", "default_password": "p"},
                           follow_redirects=False)
    client_id = int(response.headers["location"].rsplit("/", 1)[1])
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    client.post(f"/devices/{pano_id}/discover")
    names = sorted(d["name"] for d in client.get(f"/api/clients/{client_id}/devices").json())
    assert names == ["edge", "edge (PA-520 0102)", "pano"]


def test_existing_database_gets_new_columns(tmp_path):
    # A database created by step 1, before the readiness columns existed
    db_path = tmp_path / "panos-upgrade-web.db"
    conn = sqlite3.connect(db_path)
    conn.execute("CREATE TABLE devices (id INTEGER PRIMARY KEY, client_id INTEGER, name VARCHAR(200))")
    conn.commit()
    conn.close()
    settings = Settings(secret_key="x" * 48, admin_username="admin", admin_password="pw-123456",
                        data_dir=tmp_path, panos_timeout=5)
    create_app(settings)
    columns = {row[1] for row in sqlite3.connect(db_path).execute("PRAGMA table_info(devices)")}
    assert {"readiness_status", "readiness_job_id", "serial"} <= columns


def test_unfinished_jobs_marked_interrupted_on_restart(app, settings):
    with app.state.sessionmaker() as s:
        s.add(Job(kind="readiness", device_name="fw", status="running"))
        s.commit()
    restarted = create_app(settings)
    with restarted.state.sessionmaker() as s:
        assert s.scalars(select(Job)).one().status == "interrupted"


def _tidy(key, status, reason, options=None):
    check = next(c for c in assurance.READINESS_CHECKS if c.key == key)
    return assurance._tidy(check, status, reason, options or {})


def test_wildfire_realtime_is_not_a_scheduled_update():
    status, reason = _tidy("dynamic_updates", CheckStatus.FAIL,
                           "Following schedules fall into test window: wildfire (unpredictable (real-time)).")
    assert status == CheckStatus.SUCCESS
    status, reason = _tidy("dynamic_updates", CheckStatus.FAIL,
                           "Following schedules fall into test window: threats (at 00:30:00), "
                           "wildfire (unpredictable (real-time)).")
    assert status == CheckStatus.FAIL
    assert reason == "Following schedules fall into test window: threats (at 00:30:00)."


def test_expired_license_list_drops_none():
    _, reason = _tidy("expired_licenses", CheckStatus.FAIL, "Found expired licenses:  DNS Security, SD WAN, None.")
    assert reason == "Found expired licenses: DNS Security, SD WAN."


def test_disk_space_missing_base_image_note():
    _, reason = _tidy("free_disk_space", CheckStatus.SUCCESS, "Base image 12.1.0 does not exist.", {"target_version": "12.1.9"})
    assert reason == "Space checked for the target image."


def test_disk_space_hint_without_target():
    _, reason = _tidy("free_disk_space", CheckStatus.FAIL, "There is not enough free space, only 3.0GB is available.")
    assert "enter a target version" in reason
    _, reason = _tidy("free_disk_space", CheckStatus.FAIL, "Not enough.", {"target_version": "11.2.4"})
    assert reason == "Not enough."


def test_root_cert_check_passes_on_fixed_releases(monkeypatch):
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    report, _ = run({"check_device_root_certificate_issue": CheckResult(reason="impacted")},
                    device={"ha_state": "disabled", "sw_version": "12.1.8"})
    root = next(c for c in report.checks if c["key"] == "device_root_certificate_issue")
    assert root["outcome"] == assurance.PASS
    report, _ = run({"check_device_root_certificate_issue": CheckResult(reason="impacted")},
                    device={"ha_state": "disabled", "sw_version": "10.1.2"})
    root = next(c for c in report.checks if c["key"] == "device_root_certificate_issue")
    assert root["outcome"] == assurance.WARN


class AdvancedRoutingChecker(FakeChecker):
    def run_snapshots(self, areas):
        if areas[0] == "fib_routes":
            raise RuntimeError("show -> routing -> fib is invalid. Command deprecated in Advanced Routing Mode.")
        if areas[0] == "routes":
            return {"routes": {}}
        return super().run_snapshots(areas)


class AdvancedRoutingFirewall:
    def op(self, command):
        import xml.etree.ElementTree as ET
        payload = '{"default": [{"prefix": "0.0.0.0/0"}, {"prefix": "10.0.0.0/8"}]}'
        return ET.fromstring(f"<response><result><json><![CDATA[{payload}]]></json></result></response>")


def test_advanced_routing_snapshot(monkeypatch):
    monkeypatch.setattr(assurance, "CheckFirewall", AdvancedRoutingChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    AdvancedRoutingChecker.overrides = {}
    lines = []
    report = assurance.run_readiness(AdvancedRoutingFirewall(), {"ha_state": "disabled"}, {}, lines.append)
    assert "fib_routes" not in report.snapshot_errors and "routes" not in report.snapshot
    assert "bgp_peers" not in report.snapshot and "advanced_bgp_peers" in report.snapshot
    assert assurance.count_entries(report.snapshot["advanced_routes"]) == 2
    assert assurance.summarize("advanced_routes", report.snapshot["advanced_routes"]) == "2 entries"
    assert any("Advanced Routing is enabled" in line for line in lines)


def test_snapshot_summaries():
    assert assurance.summarize("session_stats", {"num-active": "189", "cps": "8"}) == "189 active sessions"
    assert assurance.summarize("content_version", {"version": "9166-10323"}) == "9166-10323"
    assert assurance.summarize("routes", {"a": {}, "b": {}}) == "2 entries"


def test_xml_command_output_is_parsed():
    import xml.etree.ElementTree as ET

    class XmlFirewall:
        def op(self, command):
            return ET.fromstring("<response><result><fibs><entry><dp>dp0</dp><entries>"
                                 "<entry><dst>0.0.0.0/0</dst></entry><entry><dst>10.0.0.0/8</dst></entry>"
                                 "</entries></entry></fibs></result></response>")

    data = assurance._op_result(XmlFirewall(), "show advanced-routing fib")
    assert data["_entry_count"] == 3
    assert data["fibs"]["entry"]["dp"] == "dp0"
