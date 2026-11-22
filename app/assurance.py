"""Readiness checks and state snapshots, using PAN-OS Upgrade Assurance.

Each check runs on its own, so one check that errors does not stop the rest.
Checks are graded as blockers (the device should not be upgraded while they
fail) or warnings (worth reviewing, but not a reason to stop).
"""

import json
import re
from xml.etree import ElementTree as ET

import xmltodict
from dataclasses import dataclass, field
from typing import Callable

from panos_upgrade_assurance.check_firewall import CheckFirewall
from panos_upgrade_assurance.firewall_proxy import FirewallProxy
from panos_upgrade_assurance.utils import CheckStatus

BLOCKER = "blocker"
WARNING = "warning"

# Outcomes stored for each check
PASS, FAIL, WARN, ERROR, SKIPPED = "pass", "fail", "warn", "error", "skipped"

# Overall verdicts for a run
READY, READY_WITH_WARNINGS, NOT_READY = "ready", "warnings", "not_ready"


@dataclass(frozen=True)
class CheckDef:
    key: str
    label: str
    severity: str
    method: str
    # Builds keyword arguments for the check from the run options
    kwargs: Callable[[dict], dict] = lambda options: {}
    # Returns a reason to skip the check for this device, or None to run it
    skip_if: Callable[[dict], str | None] = lambda device: None
    # A result of ERROR whose reason contains this text means "not applicable"
    not_applicable: str | None = None
    # Returns a note when the check is known to pass for this device, or None to run it
    pass_if: Callable[[dict], str | None] = lambda device: None


def _release(version: str | None) -> tuple[int, int] | None:
    match = re.match(r"(\d+)\.(\d+)", version or "")
    return (int(match.group(1)), int(match.group(2))) if match else None


def _root_cert_fixed(device: dict) -> str | None:
    # The library's fixed-version table stops at 11.1, so it wrongly flags
    # every newer release. All releases from 11.1 on carry the fix.
    release = _release(device.get("sw_version"))
    if release and release >= (11, 1):
        return "Fixed in PAN-OS 11.1 and later"
    return None


READINESS_CHECKS: list[CheckDef] = [
    CheckDef("candidate_config", "No uncommitted changes", BLOCKER, "check_pending_changes"),
    CheckDef("jobs", "No unfinished jobs", BLOCKER, "check_non_finished_jobs"),
    CheckDef("active_support", "Active support license", BLOCKER, "check_active_support_license"),
    CheckDef(
        "free_disk_space", "Free disk space for the image", BLOCKER, "check_free_disk_space",
        kwargs=lambda o: {"image_version": o["target_version"]} if o.get("target_version") else {},
    ),
    CheckDef(
        "ha", "HA pair healthy and in sync", BLOCKER, "check_ha_status",
        skip_if=lambda d: "HA is not enabled" if (d.get("ha_state") or "disabled") == "disabled" else None,
    ),
    CheckDef(
        "panorama", "Connected to Panorama", WARNING, "check_panorama_connectivity",
        not_applicable="not configured with Panorama",
    ),
    CheckDef("expired_licenses", "No expired licenses", WARNING, "check_expired_licenses"),
    CheckDef("ntp_sync", "NTP synchronized", WARNING, "check_ntp_synchronization"),
    CheckDef("planes_clock_sync", "Management and data plane clocks in sync", WARNING, "check_mp_dp_sync",
             kwargs=lambda o: {"diff_threshold": 2}),
    CheckDef("content_version", "Latest content version installed", WARNING, "check_content_version"),
    CheckDef("dynamic_updates", "No dynamic update scheduled in the next hour", WARNING, "check_scheduled_updates",
             kwargs=lambda o: {"test_window": 60}),
    CheckDef("mp_cpu_utilization", "Management CPU below 80%", WARNING, "check_mp_cpu_utilization"),
    CheckDef("dp_cpu_utilization", "Data plane CPU below 80%", WARNING, "check_dp_cpu_utilization"),
    CheckDef("environmentals", "Hardware environmentals OK", WARNING, "check_system_environmentals"),
    CheckDef("device_root_certificate_issue", "Not affected by the 2024 root certificate expiry", WARNING,
             "check_device_root_certificate_issue", pass_if=_root_cert_fixed),
    CheckDef("cdss_and_panorama_certificate_issue", "Not affected by the CDSS/Panorama certificate issue", WARNING,
             "check_cdss_and_panorama_certificate_issue"),
]

# Snapshot areas captured before an upgrade, to compare against afterwards
SNAPSHOT_AREAS = {
    "nics": "Interfaces",
    "routes": "Routing table",
    "fib_routes": "Forwarding table (FIB)",
    "arp_table": "ARP table",
    "bgp_peers": "BGP peers",
    "ip_sec_tunnels": "IPsec tunnels",
    "session_stats": "Session statistics",
    "license": "Licenses",
    "content_version": "Content version",
    "mtu": "Interface MTU",
    "advanced_routes": "Routing table (Advanced Routing)",
    "advanced_fib": "Forwarding table (Advanced Routing)",
    "advanced_bgp_peers": "BGP peers (Advanced Routing)",
}

# Captured by the library on every firewall
LIBRARY_SNAPSHOT_AREAS = [a for a in SNAPSHOT_AREAS if not a.startswith("advanced_")]


def _op_result(firewall, command: str):
    """Run a show command and return its result as JSON, a dict of the XML, or text."""
    response = firewall.op(command)
    result = response.find("result")
    if result is None:
        return {}
    if len(result) == 1 and result[0].tag == "json":
        # Advanced Routing commands wrap their JSON output in a <json> element.
        result = result[0]
    if len(result):
        parsed = xmltodict.parse(ET.tostring(result))["result"] or {}
        parsed["_entry_count"] = sum(1 for _ in result.iter("entry"))
        return parsed
    text = (result.text or "").strip()
    try:
        return json.loads(text)
    except ValueError:
        return text


def summarize(area: str, data) -> str:
    """A short, human description of a snapshot area for the log and report."""
    if area == "session_stats" and isinstance(data, dict):
        return f"{data.get('num-active', '?')} active sessions"
    if area == "content_version" and isinstance(data, dict):
        return str(data.get("version", "?"))
    if area == "system" and isinstance(data, dict):
        return f"PAN-OS {data.get('sw-version', '?')}"
    if isinstance(data, dict) and "_entry_count" in data:
        return f"{data['_entry_count']} entries"
    return f"{count_entries(data)} entries"


def count_entries(data) -> int:
    if isinstance(data, dict):
        # Advanced Routing groups route lists by logical router
        if data and all(isinstance(v, list) for v in data.values()):
            return sum(len(v) for v in data.values())
        return len(data)
    if isinstance(data, list):
        return len(data)
    return len(str(data).splitlines())


@dataclass
class ReadinessReport:
    checks: list[dict] = field(default_factory=list)
    snapshot: dict = field(default_factory=dict)
    snapshot_errors: dict = field(default_factory=dict)

    @property
    def verdict(self) -> str:
        outcomes = {(c["severity"], c["outcome"]) for c in self.checks}
        if (BLOCKER, FAIL) in outcomes or (BLOCKER, ERROR) in outcomes:
            return NOT_READY
        if any(outcome in (WARN, ERROR) for _, outcome in outcomes):
            return READY_WITH_WARNINGS
        return READY

    def counts(self) -> dict:
        result = {PASS: 0, FAIL: 0, WARN: 0, ERROR: 0, SKIPPED: 0}
        for check in self.checks:
            result[check["outcome"]] += 1
        return result


def _tidy(check: CheckDef, status: CheckStatus, reason: str, options: dict) -> tuple[CheckStatus, str]:
    """Correct known quirks in the library's results."""
    if check.key == "dynamic_updates" and status == CheckStatus.FAIL:
        # WildFire real-time updates are always on, so they always "fall into" the window
        match = re.match(r"(.*?:)\s*(.*?)\.?$", reason)
        if match:
            items = [i.strip() for i in match.group(2).split("),") if i.strip()]
            items = [i if i.endswith(")") else i + ")" for i in items]
            kept = [i for i in items if "real-time" not in i]
            if not kept:
                return CheckStatus.SUCCESS, "Only WildFire real-time updates, which are always on"
            reason = f"{match.group(1)} {', '.join(kept)}."
    if check.key == "expired_licenses":
        # Old support entries without a feature name show up as "None"
        reason = re.sub(r",\s*None(?=\.?$)", "", reason).replace(":  ", ": ")
    if check.key == "free_disk_space" and re.match(r"Base image \S+ does not exist", reason):
        # The library assumes every release starts at x.y.0 (12.1's base is 12.1.2), so it
        # sizes the target image alone; the upgrade step finds and checks the real base image.
        reason = "Space checked for the target image."
    if check.key == "free_disk_space" and status == CheckStatus.FAIL and not options.get("target_version"):
        reason += " This used the 3 GB default; enter a target version to check against the real image size."
    return status, reason


def _outcome(check: CheckDef, status: CheckStatus, reason: str) -> str:
    if status == CheckStatus.SUCCESS:
        return PASS
    if status == CheckStatus.SKIPPED:
        return SKIPPED
    if status == CheckStatus.ERROR:
        if check.not_applicable and check.not_applicable.lower() in reason.lower():
            return SKIPPED
        return ERROR
    return FAIL if check.severity == BLOCKER else WARN


def run_readiness(
    firewall,
    device: dict,
    options: dict,
    log: Callable[[str], None],
    take_snapshot: bool = True,
) -> ReadinessReport:
    """Run every readiness check, then take a state snapshot.

    `firewall` is a pan-os-python Firewall (direct, or attached to a Panorama).
    `device` holds facts from the inventory (used to skip checks that don't apply).
    """
    checker = CheckFirewall(FirewallProxy(firewall), skip_force_locale=True)
    report = ReadinessReport()
    total = len(READINESS_CHECKS)

    for number, check in enumerate(READINESS_CHECKS, start=1):
        prefix = f"[{number}/{total}] {check.label}:"
        entry = {"key": check.key, "label": check.label, "severity": check.severity}
        skip_reason = check.skip_if(device)
        pass_note = check.pass_if(device)
        if skip_reason:
            entry.update(outcome=SKIPPED, reason=skip_reason)
        elif pass_note:
            entry.update(outcome=PASS, reason=pass_note)
        else:
            try:
                result = getattr(checker, check.method)(**check.kwargs(options))
                status, reason = _tidy(check, result.status, result.reason or "", options)
                entry.update(outcome=_outcome(check, status, reason), reason=reason)
            except Exception as exc:  # a single failing check must not stop the run
                entry.update(outcome=ERROR, reason=f"{exc.__class__.__name__}: {exc}")
        report.checks.append(entry)
        detail = f" ({entry['reason']})" if entry["reason"] else ""
        log(f"{prefix} {entry['outcome'].upper()}{detail}")

    if take_snapshot:
        report.snapshot, report.snapshot_errors = take_state_snapshot(firewall, log, checker)

    return report


def take_state_snapshot(firewall, log: Callable[[str], None], checker=None) -> tuple[dict, dict]:
    """Capture the state areas compared before and after an upgrade.

    Returns the captured areas and, separately, the areas that could not be read.
    """
    checker = checker or CheckFirewall(FirewallProxy(firewall), skip_force_locale=True)
    snapshot, errors = {}, {}
    log("Taking state snapshot")
    advanced_routing = False
    for area in LIBRARY_SNAPSHOT_AREAS:
        label = SNAPSHOT_AREAS[area]
        try:
            data = checker.run_snapshots([area])[area]
            snapshot[area] = data
            log(f"  {label}: {summarize(area, data)}")
        except Exception as exc:
            if "Advanced Routing" in str(exc):
                advanced_routing = True
                continue
            errors[area] = f"{exc.__class__.__name__}: {exc}"
            log(f"  {label}: could not capture ({exc})")

    if advanced_routing:
        # The library reads the legacy routing engine; with Advanced Routing
        # enabled its route and FIB commands are empty or rejected.
        log("  Advanced Routing is enabled; reading its route and forwarding tables")
        snapshot.pop("routes", None)
        snapshot.pop("bgp_peers", None)
        for area, command in (("advanced_routes", "show advanced-routing route"),
                              ("advanced_fib", "show advanced-routing fib"),
                              ("advanced_bgp_peers", "show advanced-routing bgp peer status")):
            label = SNAPSHOT_AREAS[area]
            try:
                data = _op_result(firewall, command)
                snapshot[area] = data
                log(f"  {label}: {summarize(area, data)}")
            except Exception as exc:
                errors[area] = f"{exc.__class__.__name__}: {exc}"
                log(f"  {label}: could not capture ({exc})")
    return snapshot, errors
