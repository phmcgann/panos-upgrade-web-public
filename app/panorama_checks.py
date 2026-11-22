"""Readiness checks and snapshot for Panorama.

PAN-OS Upgrade Assurance only covers firewalls, so these checks run
Panorama's own operational commands. Every command here only reads state.
"""

import re
from typing import Callable
from xml.etree import ElementTree as ET

from .assurance import BLOCKER, ERROR, FAIL, PASS, SKIPPED, WARN, WARNING, ReadinessReport, summarize
from .upgrade_rules import parse_version

MIN_FREE_DISK_GB = 3.0
MAX_CPU_PERCENT = 80
MAX_MEMORY_PERCENT = 90


class CheckFailed(Exception):
    """The check ran and found a problem."""


class NotApplicable(Exception):
    """The check does not apply to this Panorama."""


class CheckWarning(Exception):
    """The check passed its rule, but found something worth a look. Never blocks."""


def _op(panorama, command: str) -> ET.Element:
    return panorama.op(command)


def _result_text(response: ET.Element) -> str:
    result = response.find("result")
    if result is None:
        return ""
    return "".join(result.itertext()).strip()


def _size_to_gb(value: str) -> float:
    match = re.fullmatch(r"([\d.]+)([KMGT]?)", value.strip(), re.IGNORECASE)
    if not match:
        raise ValueError(f"Unrecognised size {value!r}")
    number, unit = float(match.group(1)), match.group(2).upper()
    return number * {"": 1 / 1024**3, "K": 1 / 1024**2, "M": 1 / 1024, "G": 1, "T": 1024}[unit]


# ---- individual checks -------------------------------------------------
# Each returns a short success note, or raises CheckFailed / NotApplicable.


def check_pending_changes(panorama) -> str:
    if _result_text(_op(panorama, "check pending-changes")).lower() == "yes":
        raise CheckFailed("There are uncommitted changes on Panorama.")
    return ""


def check_jobs(panorama) -> str:
    response = _op(panorama, "show jobs all")
    running = [
        f"{job.findtext('type')} (id {job.findtext('id')}, {job.findtext('status')})"
        for job in response.iter("job")
        if (job.findtext("status") or "FIN") != "FIN"
    ]
    if running:
        raise CheckFailed("Unfinished jobs: " + ", ".join(running))
    return ""


def _licenses(panorama) -> list[dict]:
    response = _op(panorama, "request license info")
    return [
        {
            "feature": entry.findtext("feature") or "",
            "description": entry.findtext("description") or "",
            "expires": entry.findtext("expires") or "",
            "expired": (entry.findtext("expired") or "no").lower() == "yes",
        }
        for entry in response.iter("entry")
        if entry.findtext("feature")
    ]


def _is_support(lic: dict) -> bool:
    text = f"{lic['feature']} {lic['description']}".lower()
    return "support" in text or lic["feature"].lower() in {"premium", "standard", "platinum", "premium partner"}


def check_support_license(panorama) -> str:
    support = [lic for lic in _licenses(panorama) if _is_support(lic)]
    if not support:
        raise CheckFailed("No support license found. A support license is needed to download software.")
    active = [lic for lic in support if not lic["expired"]]
    if not active:
        raise CheckFailed("The support license has expired: " + ", ".join(lic["feature"] for lic in support))
    return f"{active[0]['feature']}, expires {active[0]['expires']}"


def check_expired_licenses(panorama) -> str:
    expired = [lic["feature"] for lic in _licenses(panorama) if lic["expired"]]
    if expired:
        raise CheckFailed("Expired: " + ", ".join(expired))
    return ""


def check_disk_space(panorama) -> str:
    text = _result_text(_op(panorama, "show system disk-space"))
    for line in text.splitlines():
        parts = line.split()
        if parts and parts[-1] == "/opt/panrepo" and len(parts) >= 6:
            free_gb = _size_to_gb(parts[3])
            if free_gb < MIN_FREE_DISK_GB:
                raise CheckFailed(f"Only {free_gb:.1f} GB free on /opt/panrepo; at least {MIN_FREE_DISK_GB:.0f} GB is needed.")
            return f"{free_gb:.1f} GB free on /opt/panrepo"
    raise ValueError("Could not find /opt/panrepo in the disk space output.")


def check_ha(panorama) -> str:
    response = _op(panorama, "show high-availability state")
    if (response.findtext("result/enabled") or "no") != "yes":
        raise NotApplicable("HA is not enabled")
    local = response.findtext("result/local-info/state") or "unknown"
    peer = response.findtext("result/peer-info/state") or "unknown"
    connected = response.findtext("result/peer-info/conn-status") or ""
    if connected and connected.lower() != "up":
        raise CheckFailed(f"HA peer connection is {connected}.")
    roles = {local.split("-")[-1], peer.split("-")[-1]}
    if roles != {"active", "passive"}:
        raise CheckFailed(f"HA states are local {local}, peer {peer}; expected one active and one passive.")
    return f"local {local}, peer {peer}"


def check_ntp(panorama) -> str:
    response = _op(panorama, "show ntp")
    synched = (response.findtext("result/synched") or "").strip()
    if not synched or synched.upper() == "LOCAL":
        raise CheckFailed("Panorama is not synchronized with an NTP server.")
    return f"Synchronized with {synched}"


def check_resources(panorama) -> str:
    text = _result_text(_op(panorama, "show system resources"))
    notes, problems = [], []
    cpu = re.search(r"Cpu\(s\):.*?([\d.]+)\s*id", text)
    if cpu:
        used = 100 - float(cpu.group(1))
        notes.append(f"CPU {used:.0f}%")
        if used > MAX_CPU_PERCENT:
            problems.append(f"CPU is {used:.0f}% busy")
    memory = re.search(r"Mem\s*:\s*([\d.]+)\s*total,\s*([\d.]+)\s*free,\s*([\d.]+)\s*used,\s*([\d.]+)\s*buff/cache", text)
    if memory:
        total, free, _used, cache = (float(memory.group(i)) for i in range(1, 5))
        used_pct = 100 * (total - free - cache) / total if total else 0
        notes.append(f"memory {used_pct:.0f}%")
        if used_pct > MAX_MEMORY_PERCENT:
            problems.append(f"memory is {used_pct:.0f}% used")
    if not notes:
        raise ValueError("Could not read CPU or memory from the resources output.")
    if problems:
        raise CheckFailed(", ".join(problems))
    return ", ".join(notes)


def _managed_devices(panorama) -> list[dict]:
    response = _op(panorama, "show devices all")
    devices = []
    for entry in response.findall("./result/devices/entry"):
        out_of_sync = sorted({
            node.tag.replace("-status", "").replace("-", " ")
            for node in entry.iter()
            if node.tag in ("shared-policy-status", "template-status")
            and (node.text or "").strip().lower() not in ("", "in sync")
        })
        devices.append({
            "serial": entry.findtext("serial") or entry.get("name"),
            "hostname": entry.findtext("hostname"),
            "ip_address": entry.findtext("ip-address"),
            "model": entry.findtext("model"),
            "sw_version": entry.findtext("sw-version"),
            "connected": (entry.findtext("connected") or "no") == "yes",
            "out_of_sync": out_of_sync,
        })
    return devices


def check_managed_devices(panorama) -> str:
    devices = _managed_devices(panorama)
    if not devices:
        raise NotApplicable("No firewalls are managed by this Panorama")
    problems = []
    for d in devices:
        name = d["hostname"] or d["serial"]
        if not d["connected"]:
            problems.append(f"{name} disconnected")
        elif d["out_of_sync"]:
            problems.append(f"{name} out of sync ({', '.join(d['out_of_sync'])})")
    if problems:
        raise CheckFailed("; ".join(problems))
    return f"{len(devices)} firewalls connected and in sync"


def _feature_release(version: str) -> tuple[int, int]:
    match = re.match(r"(\d+)\.(\d+)", version or "")
    if not match:
        raise ValueError(f"Unrecognised PAN-OS version {version!r}")
    return int(match.group(1)), int(match.group(2))


def check_target_covers_firewalls(panorama, target_version: str | None) -> str:
    """Panorama must run the same or a newer feature release than its firewalls.

    A firewall on a later maintenance release of the same feature release is a warning.
    """
    if not target_version:
        raise NotApplicable("No target version given")
    target = _feature_release(target_version)
    newer = [
        f"{d['hostname'] or d['serial']} ({d['sw_version']})"
        for d in _managed_devices(panorama)
        if d["sw_version"] and _feature_release(d["sw_version"]) > target
    ]
    if newer:
        raise CheckFailed(f"These firewalls run a newer release than {target_version}: " + ", ".join(newer))
    # Same feature release, but a later maintenance release or hotfix. Panorama should
    # run the same or a later version than its firewalls, so say so without blocking.
    target_full = parse_version(target_version)
    ahead = [
        f"{d['hostname'] or d['serial']} ({d['sw_version']})"
        for d in _managed_devices(panorama)
        if target_full and parse_version(d["sw_version"]) and parse_version(d["sw_version"]) > target_full
    ]
    if ahead:
        raise CheckWarning(f"Same feature release, but these firewalls run a later version than {target_version}: "
                           + ", ".join(ahead) + ". Upgrading Panorama to at least that version is recommended.")
    return f"{target_version} is at least as new as every managed firewall"


def check_log_collectors(panorama) -> str:
    try:
        response = _op(panorama, "show log-collector connected")
    except Exception as exc:
        raise NotApplicable(f"No log collectors ({exc})") from exc
    collectors = [e for e in response.iter("entry") if e.find("connected") is not None]
    if not collectors:
        raise NotApplicable("No log collectors")
    down = [e.findtext("hostname") or e.findtext("serial") or e.get("name")
            for e in collectors if (e.findtext("connected") or "").lower() != "yes"]
    if down:
        raise CheckFailed("Disconnected log collectors: " + ", ".join(filter(None, down)))
    return f"{len(collectors)} log collectors connected"


PANORAMA_CHECKS = [
    ("candidate_config", "No uncommitted changes", BLOCKER, check_pending_changes),
    ("jobs", "No unfinished jobs", BLOCKER, check_jobs),
    ("active_support", "Active support license", BLOCKER, check_support_license),
    ("free_disk_space", "Free disk space for the image", BLOCKER, check_disk_space),
    ("ha", "HA pair healthy", BLOCKER, check_ha),
    ("target_version", "Target version supports all managed firewalls", BLOCKER, check_target_covers_firewalls),
    ("expired_licenses", "No expired licenses", WARNING, check_expired_licenses),
    ("ntp_sync", "NTP synchronized", WARNING, check_ntp),
    ("resources", "Management CPU and memory OK", WARNING, check_resources),
    ("managed_devices", "Managed firewalls connected and in sync", WARNING, check_managed_devices),
    ("log_collectors", "Log collectors connected", WARNING, check_log_collectors),
]


def run_panorama_readiness(
    panorama, options: dict, log: Callable[[str], None], take_snapshot: bool = True
) -> ReadinessReport:
    report = ReadinessReport()
    total = len(PANORAMA_CHECKS)
    for number, (key, label, severity, func) in enumerate(PANORAMA_CHECKS, start=1):
        entry = {"key": key, "label": label, "severity": severity}
        try:
            if func is check_target_covers_firewalls:
                note = func(panorama, options.get("target_version"))
            else:
                note = func(panorama)
            entry.update(outcome=PASS, reason=note)
        except NotApplicable as exc:
            entry.update(outcome=SKIPPED, reason=str(exc))
        except CheckFailed as exc:
            entry.update(outcome=FAIL if severity == BLOCKER else WARN, reason=str(exc))
        except CheckWarning as exc:
            entry.update(outcome=WARN, reason=str(exc))
        except Exception as exc:
            entry.update(outcome=ERROR, reason=f"{exc.__class__.__name__}: {exc}")
        report.checks.append(entry)
        detail = f" ({entry['reason']})" if entry["reason"] else ""
        log(f"[{number}/{total}] {label}: {entry['outcome'].upper()}{detail}")

    if take_snapshot:
        report.snapshot, report.snapshot_errors = take_panorama_snapshot(panorama, log)
    return report


def take_panorama_snapshot(panorama, log: Callable[[str], None]) -> tuple[dict, dict]:
    snapshot, errors = {}, {}
    log("Taking state snapshot")
    areas = {
        "managed_devices": ("Managed firewalls", lambda: {d["serial"]: d for d in _managed_devices(panorama)}),
        "license": ("Licenses", lambda: {lic["feature"]: lic for lic in _licenses(panorama)}),
        "system": ("System info", lambda: panorama.show_system_info().get("system", {})),
    }
    for area, (label, fetch) in areas.items():
        try:
            data = fetch()
            snapshot[area] = data
            log(f"  {label}: {summarize(area, data)}")
        except Exception as exc:
            errors[area] = f"{exc.__class__.__name__}: {exc}"
            log(f"  {label}: could not capture ({exc})")
    return snapshot, errors
