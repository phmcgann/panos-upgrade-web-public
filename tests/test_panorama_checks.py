import xml.etree.ElementTree as ET

from app import assurance, panorama_checks

DISK = """Filesystem      Size  Used Avail Use% Mounted on
/dev/root       6.9G  5.1G  1.5G  78% /
/dev/sda5        16G  4.0G   11G  27% /opt/pancfg
/dev/sda6        16G  6.2G  8.6G  42% /opt/panrepo
"""

RESOURCES = """top - 04:20:01 up 30 days
%Cpu(s): 12.0 us,  3.0 sy,  0.0 ni, 85.0 id,  0.0 wa
MiB Mem :  32000.0 total,   4000.0 free,  20000.0 used,   8000.0 buff/cache
"""

RESPONSES = {
    "check pending-changes": "<result>no</result>",
    "show jobs all": "<result><job><id>1</id><type>Commit</type><status>FIN</status></job></result>",
    "request license info": """<result><licenses>
        <entry><feature>Premium</feature><description>24 x 7 phone support</description>
               <expires>June 11, 2029</expires><expired>no</expired></entry>
        <entry><feature>Device management license</feature><description>Manage firewalls</description>
               <expires>Never</expires><expired>no</expired></entry></licenses></result>""",
    "show system disk-space": f"<result><![CDATA[{DISK}]]></result>",
    "show high-availability state": "<result><enabled>no</enabled></result>",
    "show ntp": "<result><synched>10.0.0.1</synched></result>",
    "show system resources": f"<result><![CDATA[{RESOURCES}]]></result>",
    "show devices all": """<result><devices>
        <entry name="099982000101"><serial>099982000101</serial><hostname>fw-a</hostname>
          <connected>yes</connected><sw-version>11.1.10-h10</sw-version>
          <vsys><entry name="vsys1"><shared-policy-status>In Sync</shared-policy-status></entry></vsys>
          <template-status>In Sync</template-status></entry>
        <entry name="099952000102"><serial>099952000102</serial><hostname>fw-b</hostname>
          <connected>yes</connected><sw-version>12.1.8</sw-version></entry>
      </devices></result>""",
    "show log-collector connected": "<result></result>",
}


class FakePanorama:
    def __init__(self, overrides=None):
        self.responses = RESPONSES | (overrides or {})

    def op(self, command):
        body = self.responses[command]
        if isinstance(body, Exception):
            raise body
        return ET.fromstring(f"<response status='success'>{body}</response>")

    def show_system_info(self):
        return {"system": {"model": "Panorama", "sw-version": "12.1.8"}}


def run(overrides=None, options=None):
    lines = []
    report = panorama_checks.run_panorama_readiness(FakePanorama(overrides), options or {}, lines.append)
    return {c["key"]: c for c in report.checks}, report, lines


def test_healthy_panorama_is_ready():
    checks, report, _ = run()
    assert report.verdict == assurance.READY
    assert checks["free_disk_space"]["reason"] == "8.6 GB free on /opt/panrepo"
    assert checks["active_support"]["outcome"] == "pass"
    assert checks["ha"]["outcome"] == "skipped"
    assert checks["target_version"]["outcome"] == "skipped"
    assert checks["log_collectors"]["outcome"] == "skipped"
    assert checks["resources"]["reason"] == "CPU 15%, memory 62%"
    assert set(report.snapshot["managed_devices"]) == {"099982000101", "099952000102"}


def test_target_older_than_a_firewall_blocks():
    checks, report, _ = run(options={"target_version": "11.2.4"})
    assert checks["target_version"]["outcome"] == "fail"
    assert "fw-b (12.1.8)" in checks["target_version"]["reason"]
    assert report.verdict == assurance.NOT_READY
    checks, _, _ = run(options={"target_version": "12.1.9"})
    assert checks["target_version"]["outcome"] == "pass"


def test_target_behind_a_firewalls_maintenance_release_is_a_warning():
    checks, report, _ = run(options={"target_version": "12.1.7"})
    assert checks["target_version"]["outcome"] == "warn"
    assert "fw-b (12.1.8)" in checks["target_version"]["reason"]
    assert report.verdict == assurance.READY_WITH_WARNINGS
    checks, _, _ = run(options={"target_version": "12.1.8"})
    assert checks["target_version"]["outcome"] == "pass"


def test_problems_are_reported():
    checks, report, _ = run({
        "check pending-changes": "<result>yes</result>",
        "show devices all": """<result><devices><entry name="1"><serial>1</serial><hostname>fw-a</hostname>
            <connected>no</connected></entry><entry name="2"><serial>2</serial><hostname>fw-b</hostname>
            <connected>yes</connected><template-status>Out of Sync</template-status></entry></devices></result>""",
        "show ntp": "<result><synched>LOCAL</synched></result>",
        "show system resources": RuntimeError("timeout"),
    })
    assert checks["candidate_config"]["outcome"] == "fail"
    assert checks["managed_devices"]["outcome"] == "warn"
    assert checks["managed_devices"]["reason"] == "fw-a disconnected; fw-b out of sync (template)"
    assert checks["ntp_sync"]["outcome"] == "warn"
    assert checks["resources"]["outcome"] == "error"
    assert report.verdict == assurance.NOT_READY


def test_expired_support_and_low_disk():
    low_disk = DISK.replace("8.6G  42% /opt/panrepo", "1.2G  92% /opt/panrepo")
    checks, _, _ = run({
        "request license info": """<result><licenses><entry><feature>Premium</feature>
            <description>support</description><expires>Jan 1, 2025</expires><expired>yes</expired>
            </entry></licenses></result>""",
        "show system disk-space": f"<result><![CDATA[{low_disk}]]></result>",
    })
    assert checks["active_support"]["outcome"] == "fail"
    assert checks["expired_licenses"]["outcome"] == "warn"
    assert checks["free_disk_space"]["outcome"] == "fail"


def test_panorama_ha_pair():
    checks, _, _ = run({"show high-availability state": """<result><enabled>yes</enabled>
        <local-info><state>primary-active</state></local-info>
        <peer-info><state>secondary-passive</state><conn-status>up</conn-status></peer-info></result>"""})
    assert checks["ha"]["outcome"] == "pass"
    checks, _, _ = run({"show high-availability state": """<result><enabled>yes</enabled>
        <local-info><state>primary-active</state></local-info>
        <peer-info><state>secondary-active</state><conn-status>up</conn-status></peer-info></result>"""})
    assert checks["ha"]["outcome"] == "fail"


def test_panorama_readiness_job(app, client, monkeypatch):
    from app import panos_client

    monkeypatch.setattr(panos_client, "build_device", lambda target, timeout: FakePanorama())
    response = client.post("/clients", data={"name": "Acme", "default_username": "u", "default_password": "p"},
                           follow_redirects=False)
    client_id = int(response.headers["location"].rsplit("/", 1)[1])
    client.post(f"/clients/{client_id}/devices",
                data={"name": "pano", "device_type": "panorama", "hostname": "203.0.113.9"})
    pano_id = client.get(f"/api/clients/{client_id}/devices").json()[0]["id"]
    response = client.post(f"/devices/{pano_id}/readiness", data={"target_version": "12.1.9"},
                           follow_redirects=False)
    job_id = int(response.headers["location"].rsplit("/", 1)[1])
    app.state.runner.wait()
    data = client.get(f"/api/jobs/{job_id}").json()
    assert data["status"] == "passed", data["log"]
    assert data["result"]["snapshot_areas"]["managed_devices"] == "2 entries"
    assert client.get(f"/jobs/{job_id}").status_code == 200
    assert client.get(f"/devices/{pano_id}").status_code == 200
