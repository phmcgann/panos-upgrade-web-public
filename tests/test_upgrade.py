import json
import sys
import textwrap
from datetime import timedelta

import pytest
from sqlalchemy import select

from app import assurance, compare, jobs, panos_client, progress, upgrade_rules, upgrade_runner
from app.models import Client, Device, Job, Snapshot, utcnow

from .conftest import pdf_text
from .test_readiness import FakeChecker, add_firewall


# ---- before/after comparison -------------------------------------------

def area(result, name):
    return next(a for a in result["areas"] if a["area"] == name)


def test_comparison_passes_when_nothing_changed():
    snap = {"nics": {"ethernet1/1": "up"}, "routes": {"r1": {"flags": "A"}},
            "session_stats": {"num-active": "100"}, "content_version": {"version": "9166-10323"}}
    result = compare.compare_snapshots(snap, json.loads(json.dumps(snap)))
    assert result["verdict"] == compare.PASS
    assert all(a["status"] == compare.PASS for a in result["areas"])


def test_interface_down_and_lost_tunnel_fail():
    before = {"nics": {"ethernet1/1": "up", "ethernet1/2": "up"},
              "ip_sec_tunnels": {"to-hq": {"state": "active"}, "to-dc": {"state": "active"}}}
    after = {"nics": {"ethernet1/1": "up", "ethernet1/2": "down"},
             "ip_sec_tunnels": {"to-hq": {"state": "active"}}}
    result = compare.compare_snapshots(before, after)
    assert result["verdict"] == compare.FAIL
    assert area(result, "nics")["degraded"] == ["ethernet1/2: up → down"]
    assert area(result, "ip_sec_tunnels")["missing"] == ["to-dc"]


def test_route_churn_below_threshold_is_a_warning():
    before = {"routes": {f"r{i}": {"flags": "A"} for i in range(20)}}
    after = {"routes": {f"r{i}": {"flags": "A"} for i in range(19)}}
    assert area(compare.compare_snapshots(before, after), "routes")["status"] == compare.WARN
    after = {"routes": {f"r{i}": {"flags": "A"} for i in range(10)}}
    assert area(compare.compare_snapshots(before, after), "routes")["status"] == compare.FAIL


def test_bgp_peer_leaving_established_fails():
    before = {"advanced_bgp_peers": {"default": [{"peer": "10.0.0.1", "state": "Established"}]}}
    after = {"advanced_bgp_peers": {"default": [{"peer": "10.0.0.1", "state": "Connect"}]}}
    result = compare.compare_snapshots(before, after)
    assert area(result, "advanced_bgp_peers")["degraded"] == ["default 10.0.0.1: Established → Connect"]
    assert result["verdict"] == compare.FAIL


def test_sessions_content_and_missing_areas():
    before = {"session_stats": {"num-active": "1000"}, "content_version": {"version": "1-1"},
              "arp_table": {"a": {}}}
    after = {"session_stats": {"num-active": "200"}, "content_version": {"version": "1-2"}}
    result = compare.compare_snapshots(before, after, after_errors={"arp_table": "timeout"})
    assert area(result, "session_stats")["status"] == compare.WARN
    assert area(result, "content_version")["status"] == compare.INFO
    assert "timeout" in area(result, "arp_table")["summary"]
    assert result["verdict"] == compare.PASS


def test_panorama_managed_firewall_disconnecting_fails():
    before = {"managed_devices": {"001": {"hostname": "fw1", "connected": True}}}
    after = {"managed_devices": {"001": {"hostname": "fw1", "connected": False}}}
    assert compare.compare_snapshots(before, after)["verdict"] == compare.FAIL


# ---- upgrade rules -----------------------------------------------------

def test_panorama_plugin_changes_are_listed():
    def system(version, *plugins):
        return {"system": {"sw-version": version, "plugin_versions": {
            "entry": [{"name": n, "version": v} for n, v in plugins]}}}

    before = system("12.1.8", ("vm_series", "6.1.6"), ("sd_wan", "3.4.3"), ("cloudconnector", "3.0.1"))
    after = system("12.1.10", ("vm_series", "6.1.7"), ("cloudconnector", "3.0.2"), ("sd_wan", "3.4.3"))
    result = compare.compare_snapshots(before, after)
    plugins = area(result, "plugins")
    assert plugins["status"] == "info" and result["verdict"] == "pass"
    assert plugins["summary"] == "cloudconnector 3.0.1 → 3.0.2; vm_series 6.1.6 → 6.1.7"
    assert area(result, "system")["summary"] == "12.1.8 → 12.1.10"

    # A plugin that disappears is a warning, and a single plugin parses too
    after = {"system": {"sw-version": "12.1.10", "plugin_versions": {"entry": {"name": "sd_wan", "version": "3.4.3"}}}}
    plugins = area(compare.compare_snapshots(before, after), "plugins")
    assert plugins["status"] == "warn"
    assert plugins["missing"] == ["cloudconnector 3.0.1", "vm_series 6.1.6"]

    # Unchanged, and firewalls (no plugins in their system info) get no plugins row
    assert area(compare.compare_snapshots(before, before), "plugins")["summary"] == "3 plugins (unchanged)"
    plain = {"system": {"sw-version": "11.1.4"}}
    assert [a["area"] for a in compare.compare_snapshots(plain, plain)["areas"]] == ["system"]


def test_parse_version():
    assert upgrade_rules.parse_version("11.1.6-h3") == (11, 1, 6, 3)
    assert upgrade_rules.parse_version("12.1.8") == (12, 1, 8, 0)
    assert upgrade_rules.parse_version("latest") is None


@pytest.fixture
def db_devices(app):
    with app.state.sessionmaker() as db:
        client = Client(name="Acme")
        db.add(client)
        db.flush()
        pano = Device(client_id=client.id, name="pano", device_type="panorama", sw_version="11.1.4")
        db.add(pano)
        db.flush()
        fw = Device(client_id=client.id, name="fw", sw_version="11.1.2", connection_mode="via_panorama",
                    panorama_id=pano.id, serial="001")
        db.add(fw)
        db.commit()
        yield db, pano, fw


def test_real_upgrade_needs_a_recent_passed_dry_run(db_devices):
    db, _, fw = db_devices
    problems, _ = upgrade_rules.check_upgrade(db, fw, "11.1.4", dry_run=False)
    assert any("dry run" in p for p in problems)
    assert upgrade_rules.check_upgrade(db, fw, "11.1.4", dry_run=True) == ([], [])

    dry = Job(kind="upgrade", device_id=fw.id, status="passed", finished_at=utcnow(),
              options={"target_version": "11.1.4", "dry_run": True})
    db.add(dry)
    db.commit()
    assert upgrade_rules.check_upgrade(db, fw, "11.1.4", dry_run=False) == ([], [])
    problems, _ = upgrade_rules.check_upgrade(db, fw, "11.1.5", dry_run=False)
    assert problems  # a dry run only unlocks its own version

    dry.finished_at = utcnow() - timedelta(days=8)
    db.commit()
    assert upgrade_rules.check_upgrade(db, fw, "11.1.4", dry_run=False)[0]


def test_firewall_cannot_pass_its_panorama(db_devices):
    db, _, fw = db_devices
    problems, warnings = upgrade_rules.check_upgrade(db, fw, "11.2.1", dry_run=True)
    assert not problems and "upgrade pano first" in warnings[0]
    problems, _ = upgrade_rules.check_upgrade(db, fw, "11.2.1", dry_run=False)
    assert any("upgrade pano first" in p for p in problems)


def test_downgrades_bad_versions_and_busy_devices_are_refused(db_devices):
    db, _, fw = db_devices
    assert "older" in upgrade_rules.check_upgrade(db, fw, "10.2.9", dry_run=True)[0][0]
    assert "not a PAN-OS version" in upgrade_rules.check_upgrade(db, fw, "11.1", dry_run=True)[0][0]
    db.add(Job(kind="readiness", device_id=fw.id, status="running"))
    db.commit()
    assert "already has a job running" in upgrade_rules.check_upgrade(db, fw, "11.1.4", dry_run=True)[0][0]


# ---- jobs end to end ---------------------------------------------------

class VersionedFirewall:
    version = "11.1.2"

    def show_system_info(self):
        return {"system": {"model": "PA-440", "sw-version": self.version, "serial": "001"}}


FAKE_RUNNER = textwrap.dedent("""
    import json, pathlib, sys
    spec = json.loads(sys.stdin.read())
    assert spec["password"] == "p" and spec["dry_run"] is True
    print("\\x1b[32m✅ fw1: version", spec["target_version"], "has been downloaded.\\x1b[0m", flush=True)
    print("@@UPGRADE-PROGRESS@@", json.dumps({"label": "fw1", "job": "7", "type": "Download",
          "status": "ACT", "percent": 40, "elapsed": 15}), flush=True)
    print("@@UPGRADE-PROGRESS@@ null", flush=True)
    backup = pathlib.Path("assurance/configurations/fw1/pre/backup.xml")
    backup.parent.mkdir(parents=True)
    backup.write_text("<config/>")
    print("@@UPGRADE-RESULT@@", json.dumps({"ok": True, "dry_run": True,
          "devices": {"fw1": {"ok": True, "detail": "Dry run complete"}}}), flush=True)
""")


@pytest.fixture
def fake_device(monkeypatch):
    VersionedFirewall.version = "11.1.2"
    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: VersionedFirewall())
    monkeypatch.setattr(assurance, "CheckFirewall", FakeChecker)
    monkeypatch.setattr(assurance, "FirewallProxy", lambda fw: fw)
    monkeypatch.setattr(jobs, "RECONNECT_WAIT", 0)
    FakeChecker.overrides = {}


def start(client, device_id, **data):
    response = client.post(f"/devices/{device_id}/upgrade", data=data, follow_redirects=False)
    location = response.headers["location"]
    return int(location.rsplit("/", 1)[1]) if "/jobs/" in location else None


def test_dry_run_streams_pan_os_upgrade_output(app, client, fake_device, monkeypatch, tmp_path):
    script = tmp_path / "fake_runner.py"
    script.write_text(FAKE_RUNNER)
    monkeypatch.setattr(jobs, "UPGRADE_COMMAND", [sys.executable, str(script)])
    _, device_id = add_firewall(client)

    job_id = start(client, device_id, target_version="11.1.4", mode="dry_run")
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "passed", data["log"]
    assert "Dry run passed" in data["summary"]
    assert "| ✅ fw1: version 11.1.4 has been downloaded." in data["log"]
    assert "\x1b[" not in data["log"] and "@@UPGRADE-" not in data["log"]
    assert "progress" not in data["result"]
    files = data["result"]["files"]
    assert files == ["assurance/configurations/fw1/pre/backup.xml"]
    assert client.get(f"/jobs/{job_id}/files/{files[0]}").text == "<config/>"
    assert client.get(f"/jobs/{job_id}/files/assurance/..%2f..%2f..%2fpanos-upgrade-web.db").status_code == 404
    assert client.get(f"/jobs/{job_id}/files/../../panos-upgrade-web.db").status_code != 200
    assert client.get(f"/jobs/{job_id}").status_code == 200
    assert client.get(f"/devices/{device_id}").status_code == 200
    report = client.get(f"/jobs/{job_id}/report.json")
    assert report.json()["before_snapshot"]["routes"]
    assert "dry-run-fw1" in report.headers["content-disposition"]
    text = pdf_text(client.get(f"/jobs/{job_id}/report.pdf"))
    assert "Ready to upgrade to PAN-OS 11.1.4" in text and "Nothing was installed or rebooted" in text
    assert "A configuration backup was saved during the dry run and is available" in text
    assert "Prepared by Graerose Consulting" in text


def test_not_ready_device_stops_before_pan_os_upgrade(app, client, fake_device, monkeypatch):
    from panos_upgrade_assurance.utils import CheckResult

    monkeypatch.setattr(jobs, "UPGRADE_COMMAND", ["false"])
    FakeChecker.overrides = {"check_pending_changes": CheckResult(reason="Pending changes found")}
    _, device_id = add_firewall(client)
    job_id = start(client, device_id, target_version="11.1.4", mode="dry_run")
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "failed" and "readiness" in data["summary"]
    assert "upgrade" not in data["result"]
    text = pdf_text(client.get(f"/jobs/{job_id}/report.pdf"))
    assert "Dry run did not pass" in text and "Pending changes found" in text


def test_upgrade_flow_with_confirmation_and_comparison(app, client, fake_device, monkeypatch):
    calls = []

    def fake_pan_os_upgrade(self, spec, run_dir, log, on_progress):
        calls.append(spec)
        if not spec["dry_run"]:
            assert spec["reboot_estimate"] == 6 * 60  # typical for a PA-440
            on_progress({"stage": "install", "label": "fw1", "job": "9", "type": "Software install",
                         "status": "ACT", "percent": 50, "started": 0})
            on_progress(None)
            on_progress({"stage": "reboot", "label": "fw1", "type": "Reboot", "started": 0, "expected": 360})
            on_progress(None)
            VersionedFirewall.version = spec["target_version"]
        return {"ok": True, "dry_run": spec["dry_run"], "devices": {"fw1": {"ok": True, "detail": "Finished"}},
                "reboot_seconds": {} if spec["dry_run"] else {"fw1": 300}}

    monkeypatch.setattr(jobs.JobRunner, "_run_pan_os_upgrade", fake_pan_os_upgrade)
    _, device_id = add_firewall(client)

    # Locked until a dry run passes
    assert start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1") is None
    dry_run_id = start(client, device_id, target_version="11.1.4", mode="dry_run")
    app.state.runner.wait()
    page = client.get(f"/devices/{device_id}").text
    assert "Unlocked by a passed dry run of: 11.1.4" in page
    # The dry run's own page offers the upgrade, with the same typed confirmation
    page = client.get(f"/jobs/{dry_run_id}").text
    assert "Upgrade to 11.1.4" in page and "This dry run unlocked the upgrade" in page
    assert 'name="confirm_name"' in page

    # Wrong confirmation is refused
    assert start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw") is None
    job_id = start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1")
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "passed", data["log"]
    assert "Before/after comparison PASSED" in data["summary"]
    assert data["result"]["to_version"] == "11.1.4"
    assert data["result"]["comparison"]["verdict"] == "pass"
    assert "progress" not in data["result"] and data["progress"] is None
    assert data["overall"] == {"percent": 100, "state": "done", "text": "Finished"}
    assert set(data["result"]["final"]["stage_seconds"]) == {"checks", "install", "reboot", "post"}
    assert "Expect about 15 minutes in all, including a reboot of about 6 minutes" in data["log"]
    assert [c["dry_run"] for c in calls] == [True, False]
    assert calls[0]["name"] == "fw1" and calls[0]["peer_name"] is None
    with app.state.sessionmaker() as s:
        assert s.get(Device, device_id).sw_version == "11.1.4"
        assert len(s.scalars(select(Snapshot)).all()) == 3  # dry run, before, after
    assert "PASS" in client.get(f"/jobs/{job_id}").text
    # Once the device runs the version, the dry run's page says why it can't upgrade again
    assert "Can't upgrade from here: fw1 already runs 11.1.4." in client.get(f"/jobs/{dry_run_id}").text
    pdf = client.get(f"/jobs/{job_id}/report.pdf")
    assert "upgrade-fw1-" in pdf.headers["content-disposition"]
    text = pdf_text(pdf)
    assert "Upgrade successful" in text and "upgraded from PAN-OS" in text and "to 11.1.4" in text
    assert "BEFORE AND AFTER THE UPGRADE" in text and "Prepared for" in text


def test_client_dry_run_skips_panorama_and_second_ha_member(app, client, monkeypatch):
    started = []
    monkeypatch.setattr(jobs.JobRunner, "submit", lambda self, job_id: started.append(job_id))
    client_id, _ = add_firewall(client)
    with app.state.sessionmaker() as s:
        s.add(Device(client_id=client_id, name="pano", device_type="panorama"))
        s.add(Device(client_id=client_id, name="ha-a", serial="A1", ha_peer_serial="B1", hostname="x"))
        s.add(Device(client_id=client_id, name="ha-b", serial="B1", ha_peer_serial="A1", hostname="y"))
        s.commit()
    client.post(f"/clients/{client_id}/dry-run", data={"target_version": "11.1.4"})
    with app.state.sessionmaker() as s:
        names = sorted(j.device_name for j in s.scalars(select(Job)))
    assert names == ["fw1", "ha-a"]


# ---- the pan-os-upgrade process ----------------------------------------

def test_runner_maps_dry_run_exit_and_disables_ha_suspend(monkeypatch, tmp_path):
    from pan_os_upgrade.components import device as pou_device, ha, upgrade

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(pou_device, "common_setup", lambda **kwargs: None)
    monkeypatch.setattr(upgrade_runner, "_find_peer", lambda spec, device, panorama: None)
    monkeypatch.setattr(ha, "suspend_ha_active", ha.suspend_ha_active)
    monkeypatch.setattr(ha, "suspend_ha_passive", ha.suspend_ha_passive)

    def fake_upgrade_firewall(dry_run, firewall, **kwargs):
        assert ha.suspend_ha_active(firewall, "fw") is True  # patched to do nothing
        assert firewall.serial == "001" and firewall.parent.hostname == "pano.example"
        # The API timeout stays short; job waits go through the progress watcher
        assert firewall.timeout == 120 and "syncjob" in vars(firewall)
        sys.exit(0)

    monkeypatch.setattr(upgrade, "upgrade_firewall", fake_upgrade_firewall)
    result = upgrade_runner.run({"device_type": "firewall", "hostname": "pano.example", "username": "u",
                                 "password": "p", "serial": "001", "target_version": "11.1.4",
                                 "dry_run": True, "timeout": 120})
    assert result == {"ok": True, "dry_run": True, "devices": {"001": {"ok": True, "detail": "Dry run complete"}},
                      "reboot_seconds": {}}

    monkeypatch.setattr(upgrade, "upgrade_firewall", lambda **kwargs: sys.exit(1))
    result = upgrade_runner.run({"device_type": "firewall", "hostname": "fw.example", "username": "u",
                                 "password": "p", "target_version": "11.1.4", "dry_run": False})
    assert result["ok"] is False and not result["devices"]["fw.example"]["ok"]


def test_pan_os_upgrade_progress_lines_feed_the_live_line(app, monkeypatch, tmp_path):
    script = tmp_path / "progress.py"
    script.write_text(textwrap.dedent("""
        import sys
        sys.stdin.read()
        print('@@UPGRADE-PROGRESS@@ {"label": "fw1", "percent": 20}', flush=True)
        print("@@UPGRADE-PROGRESS@@ not json", flush=True)
        print("installing", flush=True)
        print("@@UPGRADE-PROGRESS@@ null", flush=True)
        print('@@UPGRADE-RESULT@@ {"ok": true}', flush=True)
    """))
    monkeypatch.setattr(jobs, "UPGRADE_COMMAND", [sys.executable, str(script)])
    lines, states = [], []
    result = app.state.runner._run_pan_os_upgrade({}, tmp_path / "run", lines.append, states.append)
    assert result == {"ok": True}
    assert lines == ["  | installing"]
    assert states == [{"label": "fw1", "percent": 20}, None]


class FakeJobDevice:
    """Answers `show jobs id` with each of `states` in turn: (status, progress)."""

    def __init__(self, states):
        from xml.etree import ElementTree

        self._states = list(states)
        self._tree = ElementTree
        self.commands = []
        self.xapi = self

    def op(self, cmd, cmd_xml, retry_on_peer):
        self.commands.append(cmd)
        status, progress = self._states.pop(0)
        if isinstance(status, Exception):
            raise status
        return self._tree.fromstring(
            f"<response><result><job><id>42</id><type>SWInstall</type><status>{status}</status>"
            f"<progress>{progress}</progress><result>{'OK' if status == 'FIN' else 'PEND'}</result>"
            "</job></result></response>")

    def _parse_job_results(self, job_xml, get_devices):
        return {"success": True, "status": job_xml.findtext("./result/job/status")}

    def syncjob(self, job_id, sync_all=False, interval=0.5):
        return "original"


def test_device_job_watcher_reports_progress(monkeypatch, capsys, caplog):
    import logging

    from xml.etree import ElementTree
    from panos.errors import PanURLError

    for name in ("JOB_POLL_INTERVAL", "JOB_PROGRESS_EVERY", "JOB_LOG_EVERY"):
        monkeypatch.setattr(upgrade_runner, name, 0)
    device = FakeJobDevice([("ACT", "20"), (PanURLError("URLError: reset"), None), ("ACT", "60"),
                            ("FIN", "2026/10/30 11:01:58")])
    upgrade_runner._watch_device_jobs(device, "fw1")
    response = ElementTree.fromstring("<response><result><job>42</job></result></response>")
    with caplog.at_level(logging.INFO):
        assert device.syncjob(response) == {"success": True, "status": "FIN"}
    assert device.commands == ['show jobs id "42"'] * 4

    states = [json.loads(line.split(" ", 1)[1]) for line in capsys.readouterr().out.splitlines()
              if line.startswith(upgrade_runner.PROGRESS_MARKER)]
    assert [s and s["percent"] for s in states] == [20, 60, None]
    assert states[0]["type"] == "Software install" and states[0]["label"] == "fw1"
    assert "fw1: Software install job 42 60% done" in caplog.text
    assert "finished (OK)" in caplog.text
    # Commit-all jobs on Panorama keep pan-os-python's own wait
    assert device.syncjob(response, sync_all=True) == "original"


def test_device_job_watcher_gives_up_after_the_wait(monkeypatch, capsys):
    import pan.xapi

    monkeypatch.setattr(upgrade_runner, "JOB_POLL_INTERVAL", 0)
    monkeypatch.setattr(upgrade_runner, "DEVICE_JOB_WAIT", -1)
    device = FakeJobDevice([("ACT", "5")])
    upgrade_runner._watch_device_jobs(device, "fw1")
    with pytest.raises(pan.xapi.PanXapiError, match="still be running"):
        device.syncjob("42")
    assert capsys.readouterr().out.strip().endswith(f"{upgrade_runner.PROGRESS_MARKER} null")


def test_offline_software_list_fallback():
    class Software:
        def check(self):
            raise RuntimeError("no valid support license")

        def info(self):
            return "local list"

    class Box:
        software = Software()

    box = Box()
    upgrade_runner._allow_offline_software_list(box)
    assert box.software.check() == "local list"


def test_find_base_image():
    versions = {"12.1.2": {"release-type": "Base"}, "12.1.4": {}, "12.1.9": {}, "12.2.2": {}, "12.2.3-h1": {}}
    assert upgrade_runner.find_base_image(versions, 12, 1) == "12.1.2"
    assert upgrade_runner.find_base_image({"12.2.3": {}, "12.2.2": {}}, 12, 2) == "12.2.2"
    assert upgrade_runner.find_base_image(versions, 11, 2) is None


def test_software_update_check_uses_the_real_base_image(monkeypatch):
    from pan_os_upgrade.components import upgrade

    downloads = []
    monkeypatch.setattr(upgrade, "software_update_check", None)
    monkeypatch.setattr(upgrade, "software_download", lambda device, host, version, ha, path: downloads.append(version) or True)
    monkeypatch.setattr(upgrade_runner.time, "sleep", lambda seconds: None)
    upgrade_runner._replace_software_update_check()

    class Software:
        versions = {}

        def check(self):
            self.versions = {"12.1.2": {"downloaded": True, "release-type": "Base"}, "12.1.9": {"downloaded": False},
                             "12.2.2": {"downloaded": False}, "12.2.3": {"downloaded": False}}

    class Box:
        version = "12.1.8"
        software = Software()

        def refresh_system_info(self):
            pass

    args = dict(ha_details=None, hostname="fw", settings_file=None, settings_file_path=None, target_device=Box())
    assert upgrade.software_update_check(target_version="12.1.9", **args) is True  # same release: no base needed
    assert upgrade.software_update_check(target_version="12.1.10", **args) is False  # not offered
    assert upgrade.software_update_check(target_version="12.2.3", **args) is True
    assert downloads == ["12.2.2"]  # the listed base, not 12.2.0
    with pytest.raises(SystemExit):  # pan-os-upgrade refuses downgrades
        upgrade.software_update_check(target_version="12.1.7", **args)


def test_static_links_carry_a_version(client):
    # So browsers fetch the new script and stylesheet after an update
    page = client.get("/login").text
    assert "/static/app.js?v=" in page and "/static/style.css?v=" in page


def test_error_after_the_reboot_still_checks_the_device(app, client, fake_device, monkeypatch):
    def fake_pan_os_upgrade(self, spec, run_dir, log, on_progress):
        if not spec["dry_run"]:
            VersionedFirewall.version = spec["target_version"]
            return {"ok": False, "dry_run": False, "reboot_seconds": {"fw1": 300},
                    "devices": {"fw1": {"ok": False, "detail": "AttributeError: report"}}}
        return {"ok": True, "dry_run": True, "devices": {"fw1": {"ok": True, "detail": "Finished"}}}

    monkeypatch.setattr(jobs.JobRunner, "_run_pan_os_upgrade", fake_pan_os_upgrade)
    _, device_id = add_firewall(client)
    start(client, device_id, target_version="11.1.4", mode="dry_run")
    app.state.runner.wait()
    job_id = start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1")
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "warnings", data["log"]
    assert data["result"]["comparison"]["verdict"] == "pass"
    assert "reported an error after the reboot" in data["summary"]


# ---- progress bars ------------------------------------------------------

def upgrade_job(status="running", dry_run=False, **result):
    return Job(kind="upgrade", status=status, options={"target_version": "11.1.4", "dry_run": dry_run},
               result=result)


def test_overall_bar_is_sized_by_expected_time_and_moves_with_it():
    estimates = {"checks": 60, "install": 300, "reboot": 360, "post": 180}  # 900 seconds in all
    result = {"estimates": estimates}
    progress.advance(result, False, "checks", now=1000)

    def overall(now, live=None):
        job = upgrade_job(**result, progress=live)
        return progress.view(job, now=now)["overall"]

    assert overall(1000)["percent"] == 0
    assert overall(1030)["percent"] == 3  # halfway through 60 of 900 seconds
    assert overall(2000)["percent"] == 6  # held short of the end until the stage finishes

    progress.live_started(result, False, {"stage": "install"})
    result["stage"]["started"] = 1100
    install = {"stage": "install", "percent": 50, "started": 1100}
    assert overall(1110, install) == {"percent": 23, "state": "running", "text": "Step 2 of 4: Install"}

    progress.live_finished(result, False, install)
    progress.live_started(result, False, {"stage": "reboot"})
    result["stage"]["started"] = 1400
    reboot = {"stage": "reboot", "label": "fw1", "started": 1400, "expected": 360}
    view = progress.view(upgrade_job(**result, progress=reboot), now=1580)
    assert view["overall"]["percent"] == 60  # 40% + half of the reboot's 40%
    assert view["live"]["percent"] == 50 and view["live"]["elapsed"] == 180
    late = progress.view(upgrade_job(**result, progress=reboot), now=1400 + 400)["live"]
    assert late["percent"] is None and late["over_estimate"]

    # HA pairs repeat stages; the bar doesn't go back
    progress.live_finished(result, False, reboot)
    progress.live_started(result, False, {"stage": "install"})
    assert result["stage"]["name"] == "post"


def test_finished_jobs_keep_where_the_bar_stopped():
    result = {"estimates": {"checks": 60, "install": 300, "reboot": 360, "post": 180},
              "stage_started": {"checks": 1000, "install": 1060}}
    result["stage"] = {"name": "install", "percent": 0, "started": 1060}
    job = upgrade_job(status="error", **result)
    job.result = progress.finish(job, now=1210)
    assert job.result["final"]["stage_seconds"] == {"checks": 60, "install": 150}
    assert progress.view(job)["overall"] == {"percent": 23, "state": "failed", "text": "Stopped during install"}
    assert progress.view(upgrade_job(status="passed", **result))["overall"]["percent"] == 100
    assert progress.view(Job(kind="readiness", status="running")) is None


def test_estimates_learn_from_earlier_upgrades_of_the_model(db_devices):
    db, _, fw = db_devices
    fw.model = "PA-460"
    seconds, basis = progress.estimates(db, fw, dry_run=False)
    assert seconds["reboot"] == 6 * 60 and basis == "typical times for a PA-460"
    for reboot in (400, 500, 450):
        db.add(Job(kind="upgrade", status="passed", device_id=fw.id, options={"dry_run": False},
                   result={"final": {"stage_seconds": {"checks": 50, "install": 280, "reboot": reboot,
                                                        "post": 150}}}))
    db.add(Job(kind="upgrade", status="failed", device_id=fw.id, options={"dry_run": False},
               result={"final": {"stage_seconds": {"reboot": 5000}}}))
    db.add(Job(kind="upgrade", status="passed", device_id=fw.id, options={"dry_run": False},
               result={"post_checks_only": True, "final": {"stage_seconds": {"checks": 1, "post": 5}}}))
    db.commit()
    seconds, basis = progress.estimates(db, fw, dry_run=False)
    assert seconds == {"checks": 50, "install": 280, "reboot": 450, "post": 150}
    assert basis == "the last 3 upgrades of a PA-460"
    assert progress.estimates(db, fw, dry_run=True)[1] == "typical times for a PA-460"


class RebootingFirewall:
    def __init__(self, answers):
        self.answers = list(answers)
        self.version = "11.1.2"
        self.ops = []

    def op(self, cmd, cmd_xml):
        self.ops.append(cmd)

    def refresh_system_info(self):
        answer = self.answers.pop(0)
        if isinstance(answer, Exception):
            raise answer
        self.version = answer


def test_reboot_wait_reports_progress_and_times_the_reboot(monkeypatch, capsys, caplog):
    import logging

    from panos.errors import PanURLError
    from pan_os_upgrade.components import upgrade

    monkeypatch.setattr(upgrade, "perform_reboot", upgrade.perform_reboot)
    monkeypatch.setattr(upgrade_runner, "REBOOT_FIRST_CHECK", 0)
    monkeypatch.setattr(upgrade_runner, "REBOOT_CHECK_INTERVAL", 0)
    fw = RebootingFirewall([PanURLError("not connected"), OSError("reset"), "11.1.4"])
    times = {}
    upgrade_runner._replace_perform_reboot({id(fw): "fw1"}, 360, times)
    with caplog.at_level(logging.INFO):
        upgrade.perform_reboot(hostname="fw1", settings_file=None, settings_file_path=None,
                               target_device=fw, target_version="11.1.4")
    assert fw.ops == ["<request><restart><system/></restart></request>"]
    assert list(times) == ["fw1"]
    states = [json.loads(line.split(" ", 1)[1]) for line in capsys.readouterr().out.splitlines()]
    assert [s and s.get("attempt") for s in states] == [0, 1, 2, None]
    assert states[0]["stage"] == "reboot" and states[0]["expected"] == 360
    assert "Not back yet (check 2" in caplog.text and "rebooted to the target version successfully" in caplog.text

    wrong = RebootingFirewall(["11.1.3"])
    with pytest.raises(SystemExit):
        upgrade.perform_reboot(hostname="fw1", settings_file=None, settings_file_path=None,
                               target_device=wrong, target_version="11.1.4")
    monkeypatch.setattr(upgrade_runner, "REBOOT_WAIT", 0)
    gone = RebootingFirewall([PanURLError("not connected")])
    with pytest.raises(SystemExit):
        upgrade.perform_reboot(hostname="fw1", settings_file=None, settings_file_path=None,
                               target_device=gone, target_version="11.1.4")


def test_broken_pdf_report_is_only_a_warning(monkeypatch, caplog):
    from pan_os_upgrade.components import upgrade

    seen = []

    def fragile_report(file_path, hostname, pre_post_diff, target_version):
        seen.append(pre_post_diff)
        raise ValueError("boom")

    monkeypatch.setattr(upgrade, "generate_diff_report_pdf", fragile_report)
    upgrade_runner._tolerate_report_errors()
    upgrade.generate_diff_report_pdf(file_path="r.pdf", hostname="fw1", target_version="11.1.4",
                                     pre_post_diff={"routes": {"passed": True, "x": None}, "session_stats": None})
    assert seen == [{"routes": {"passed": True}}]
    assert "Could not write pan-os-upgrade's PDF comparison report" in caplog.text


def test_retry_after_a_failure_post_install_runs_only_the_checks(app, client, fake_device, monkeypatch):
    calls = []

    def fake_pan_os_upgrade(self, spec, run_dir, log, on_progress):
        calls.append(spec["dry_run"])
        if not spec["dry_run"]:
            # The install and reboot worked, then pan-os-upgrade fell over (as an older version did)
            VersionedFirewall.version = spec["target_version"]
            return {"ok": False, "dry_run": False, "devices": {"fw1": {"ok": False, "detail": "boom"}}}
        return {"ok": True, "dry_run": True, "devices": {"fw1": {"ok": True, "detail": "Finished"}}}

    monkeypatch.setattr(jobs.JobRunner, "_run_pan_os_upgrade", fake_pan_os_upgrade)
    _, device_id = add_firewall(client)
    start(client, device_id, target_version="11.1.4", mode="dry_run")
    app.state.runner.wait()
    failed_id = start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1")
    app.state.runner.wait()
    assert client.get(f"/api/jobs/{failed_id}").json()["status"] == "failed"
    with app.state.sessionmaker() as s:
        assert s.get(Device, device_id).sw_version == "11.1.4"  # read back after the failure

    page = client.get(f"/jobs/{failed_id}").text
    assert "Run post-upgrade checks" in page and 'name="retry_of"' in page
    # Still needs the name typed in; a wrong one goes back to the job
    response = client.post(f"/devices/{device_id}/upgrade", follow_redirects=False,
                           data={"target_version": "11.1.4", "mode": "upgrade", "retry_of": failed_id})
    assert response.headers["location"] == f"/jobs/{failed_id}"

    retry_id = start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1",
                     retry_of=failed_id)
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{retry_id}").json()
    assert data["status"] == "passed", data["log"]
    assert "skips the install and reboot" in data["log"]
    assert data["result"]["post_checks_only"] and data["result"]["comparison"]["verdict"] == "pass"
    assert data["result"]["from_version"] == "11.1.2"
    assert calls == [True, False]  # pan-os-upgrade didn't run again
    assert "Try again" not in client.get(f"/jobs/{retry_id}").text
    # The device runs 11.1.4 now, so its page no longer offers that version
    assert "Unlocked by a passed dry run" not in client.get(f"/devices/{device_id}").text

    # A plain upgrade request for the version it already runs is still refused
    assert start(client, device_id, target_version="11.1.4", mode="upgrade", confirm_name="fw1") is None


# ---- version dropdowns ----------------------------------------------------

SOFTWARE_LIST = [
    {"version": "12.1.7-h3", "released_on": "2026-07-23", "release_type": "Preferred", "downloaded": False,
     "current": False, "latest": False},
    {"version": "12.1.9", "released_on": "2026-10-01", "release_type": None, "downloaded": True,
     "current": True, "latest": False},
    {"version": "12.1.10", "released_on": "2026-10-20", "release_type": None, "downloaded": False,
     "current": False, "latest": False},
    {"version": "12.1.10-h3", "released_on": "2026-10-28", "release_type": None, "downloaded": True,
     "current": False, "latest": False},
    {"version": "12.2.2", "released_on": "2026-09-02", "release_type": "Base", "downloaded": False,
     "current": False, "latest": True},
]


def test_version_choices_are_newer_grouped_and_labelled(db_devices):
    db, pano, fw = db_devices
    pano.sw_version, fw.sw_version = "12.1.8", "12.1.9"
    fw.software_versions = SOFTWARE_LIST
    groups = upgrade_rules.version_choices(fw)
    assert [g["release"] for g in groups] == ["12.2", "12.1"]
    assert [v["version"] for v in groups[1]["versions"]] == ["12.1.10-h3", "12.1.10"]  # no 12.1.7-h3 or 12.1.9
    assert groups[1]["versions"][0]["label"] == "12.1.10-h3 · released Oct 28, 2026 · downloaded"
    assert groups[0]["versions"][0]["label"] == ("12.2.2 · released Sep 2, 2026 · Base · "
                                                 "needs pano upgraded first")


def test_software_list_is_read_on_request_and_offered(app, client, monkeypatch):
    seen = []

    def fake_versions(target, timeout):
        seen.append(target.hostname)
        return SOFTWARE_LIST, False

    monkeypatch.setattr(panos_client, "software_versions", fake_versions)
    client_id, device_id = add_firewall(client)
    page = client.get(f"/devices/{device_id}").text
    assert "Reading the device&#39;s software list" in page or "Reading the device's software list" in page

    data = client.post(f"/api/devices/{device_id}/versions").json()
    assert data["ok"] and seen == ["203.0.113.5"]
    assert [v["version"] for g in data["groups"] for v in g["versions"]] == ["12.2.2", "12.1.10-h3", "12.1.10"]
    with app.state.sessionmaker() as s:
        assert s.get(Device, device_id).sw_version == "12.1.9"  # the list marks the running version

    page = client.get(f"/devices/{device_id}").text
    assert '<option value="12.1.10-h3">12.1.10-h3 · released Oct 28, 2026 · downloaded</option>' in page
    assert 'value="__other__"' in page
    page = client.get(f"/clients/{client_id}").text
    assert '<option value="12.2.2" label="12.2.2 · released Sep 2, 2026"></option>' in page

    def broken(target, timeout):
        raise ConnectionError("no route to host")

    monkeypatch.setattr(panos_client, "software_versions", broken)
    response = client.post(f"/api/devices/{device_id}/versions")
    assert response.status_code == 502 and not response.json()["ok"]


def test_software_list_parsing_and_offline_fallback(monkeypatch):
    # pan-os-python turns yes/no into booleans
    raw = {"12.1.2": {"version": "12.1.2", "released-on": "2026/03/01 09:00:00", "release-type": "Base",
                      "downloaded": False, "current": False, "latest": False},
           "12.1.9": {"version": "12.1.9", "released-on": "2026/10/01 09:00:00", "release-type": None,
                      "downloaded": "yes", "current": "yes", "latest": "no"}}

    class Software:
        versions = {}

        def __init__(self, reachable):
            self.reachable = reachable

        def check(self):
            # Like pan-os-python: fills in .versions and returns nothing
            if not self.reachable:
                raise RuntimeError("no valid support license")
            self.versions = raw

        def info(self):
            self.versions = {"12.1.9": raw["12.1.9"]}

    class Box:
        def __init__(self, reachable):
            self.software = Software(reachable)

    target = panos_client.Target(hostname="fw", username="u", password="p")
    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: Box(True))
    entries, offline = panos_client.software_versions(target)
    assert not offline
    assert entries[0] == {"version": "12.1.2", "released_on": "2026-03-01", "release_type": "Base",
                          "downloaded": False, "current": False, "latest": False}
    assert entries[1]["current"] and entries[1]["release_type"] is None

    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: Box(False))
    entries, offline = panos_client.software_versions(target)
    assert offline and [e["version"] for e in entries] == ["12.1.9"]


def test_software_list_through_pan_os_python(monkeypatch):
    """The real parser, fed the XML a firewall sends."""
    from xml.etree import ElementTree

    from panos.updater import SoftwareUpdater

    xml = ElementTree.fromstring(
        "<response><result><sw-updates><versions>"
        "<entry><version>12.1.10-h3</version><released-on>2026/10/28 10:00:00</released-on>"
        "<downloaded>yes</downloaded><current>no</current><latest>no</latest><release-type/></entry>"
        "<entry><version>12.1.9</version><released-on>2026/10/01 10:00:00</released-on>"
        "<downloaded>yes</downloaded><current>yes</current><latest>no</latest><release-type/></entry>"
        "<entry><version>12.1.7-h3</version><released-on>2026/07/23 10:00:00</released-on>"
        "<downloaded>no</downloaded><current>no</current><latest>no</latest>"
        "<release-type>Preferred</release-type></entry>"
        "</versions></sw-updates></result></response>")

    class Box:
        version = None

        def __init__(self):
            self.xapi = self
            self.software = SoftwareUpdater(self)
            self.id = "fw"

        def op(self, cmd, cmd_xml):
            return xml

    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: Box())
    entries, offline = panos_client.software_versions(panos_client.Target(hostname="fw", username="u", password="p"))
    assert not offline
    assert [(e["version"], e["released_on"], e["release_type"], e["downloaded"], e["current"]) for e in entries] == [
        ("12.1.10-h3", "2026-10-28", None, True, False),
        ("12.1.9", "2026-10-01", None, True, True),
        ("12.1.7-h3", "2026-07-23", "Preferred", False, False),
    ]


def test_long_reboot_logs_less_often(monkeypatch, caplog):
    import logging

    from panos.errors import PanURLError
    from pan_os_upgrade.components import upgrade

    clock = {"now": 0.0}
    monkeypatch.setattr(upgrade_runner.time, "monotonic", lambda: clock["now"])
    monkeypatch.setattr(upgrade_runner.time, "sleep", lambda s: clock.__setitem__("now", clock["now"] + s))
    monkeypatch.setattr(upgrade, "perform_reboot", upgrade.perform_reboot)
    # Down for 20 minutes of checks a minute apart, then back
    fw = RebootingFirewall([PanURLError("not connected")] * 20 + ["11.1.4"])
    upgrade_runner._replace_perform_reboot({id(fw): "fw1"}, 360, {})
    with caplog.at_level(logging.INFO):
        upgrade.perform_reboot(hostname="fw1", settings_file=None, settings_file_path=None,
                               target_device=fw, target_version="11.1.4")
    lines = [r.getMessage() for r in caplog.records]
    assert sum("Not back yet" in line for line in lines) == 9  # checks at 1 to 9 minutes
    assert sum("logged every 5 minutes" in line for line in lines) == 1  # the switch, at 10 minutes
    assert sum(line.startswith("fw1: Still not back after") and "(check" in line and "logged" not in line
               for line in lines) == 2  # 15 and 20 minutes
    assert "rebooted to the target version successfully after 21m00s" in lines[-1]


# ---- PDF report ------------------------------------------------------------

def test_pdf_report_says_plainly_when_an_upgrade_stopped():
    from app import report_pdf

    data = {
        "job": {"id": 9, "kind": "upgrade", "device_name": "fw1", "status": "failed",
                "summary": "The install did not finish.", "options": {"target_version": "11.1.4"},
                "created_at": "2026-10-30T15:00:00Z", "started_at": "2026-10-30T15:00:00Z",
                "finished_at": "2026-10-30T15:20:00Z"},
        "client": "Acme",
        "device": {"name": "fw1", "type": "firewall", "model": "PA-440", "serial": "0123", "panorama": None,
                   "sw_version": "11.1.3", "ha_state": None},
        "result": {"from_version": "11.1.3", "target_version": "11.1.4",
                   "final": {"percent": 30, "stage": "Install", "stage_seconds": {"checks": 50, "install": 1150}},
                   "stage_started": {"checks": 1, "install": 2}},
    }
    import io

    from pypdf import PdfReader
    pdf = report_pdf.build_pdf(data, "America/New_York")
    text = " ".join(" ".join(page.extract_text().split()) for page in PdfReader(io.BytesIO(pdf)).pages)
    assert "Upgrade did not complete" in text and "stopped during install" in text
    assert "runs PAN-OS 11.1.3" in text and "Prepared for Acme" in text
    assert "EDT" in text or "EST" in text
    assert "Configuration backup" not in text  # none were saved

    data["result"]["files"] = ["assurance/configurations/fw1/pre/a.xml", "logs/upgrade.log"]
    text = " ".join(" ".join(page.extract_text().split())
                    for page in PdfReader(io.BytesIO(report_pdf.build_pdf(data))).pages)
    assert "A configuration backup was saved before the upgrade and is available if needed" in text
    data["result"]["files"].append("assurance/configurations/fw1/post/b.xml")
    text = " ".join(" ".join(page.extract_text().split())
                    for page in PdfReader(io.BytesIO(report_pdf.build_pdf(data))).pages)
    assert "saved before and after the upgrade and are available if needed for any recovery or rollback" in text


def test_missing_brand_pack_falls_back_to_the_built_in_one(caplog):
    """A REPORT_BRAND left over from an older version must not stop the app from starting."""
    from app import report_pdf

    assert report_pdf.pick_brand(None) == report_pdf.pick_brand("") == report_pdf.BUILT_IN_BRAND
    assert report_pdf.pick_brand(report_pdf.BUILT_IN_BRAND) == report_pdf.BUILT_IN_BRAND
    assert report_pdf.pick_brand("harborlight") == report_pdf.BUILT_IN_BRAND
    assert "no such brand pack" in caplog.text
    assert report_pdf.load_brand()["company"] == "Graerose Consulting"


def test_pdf_report_waits_for_the_job_to_finish(app, client):
    _, device_id = add_firewall(client)
    with app.state.sessionmaker() as s:
        job = Job(kind="upgrade", status="running", device_id=device_id, device_name="fw1",
                  options={"target_version": "11.1.4", "dry_run": False})
        s.add(job)
        s.commit()
        job_id = job.id
    assert client.get(f"/jobs/{job_id}/report.pdf").status_code == 409
