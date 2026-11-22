"""The rules an upgrade request must pass before the app starts it."""

import re
from datetime import datetime, timedelta

from sqlalchemy import select

from .models import JOB_ACTIVE_STATES, Device, Job, utcnow

VERSION_PATTERN = re.compile(r"^(\d+)\.(\d+)\.(\d+)(?:-h(\d+))?$")
# A real upgrade needs a passed dry run of the same version this recently
DRY_RUN_VALID_FOR = timedelta(days=7)


def parse_version(version: str | None) -> tuple[int, int, int, int] | None:
    match = VERSION_PATTERN.match((version or "").strip())
    if not match:
        return None
    major, minor, maintenance, hotfix = match.groups()
    return int(major), int(minor), int(maintenance), int(hotfix or 0)


def feature_release(version: str | None) -> tuple[int, int] | None:
    parsed = parse_version(version)
    return parsed[:2] if parsed else None


def version_choices(device: Device) -> list[dict]:
    """Versions from the device's software list it could move to, grouped by feature release, newest first."""
    current = parse_version(device.sw_version)
    panorama = device.panorama if device.device_type == "firewall" else None
    panorama_release = feature_release(panorama.sw_version) if panorama else None
    groups: dict[tuple, list] = {}
    for entry in device.software_versions or []:
        parsed = parse_version(entry.get("version"))
        if parsed is None or (current and parsed <= current):
            continue
        notes = []
        if entry.get("release_type"):
            notes.append(entry["release_type"])
        if entry.get("downloaded"):
            notes.append("downloaded")
        if panorama_release and parsed[:2] > panorama_release:
            notes.append(f"needs {panorama.name} upgraded first")
        released = _date(entry.get("released_on"))
        groups.setdefault(parsed[:2], []).append((parsed, {
            "version": entry["version"],
            "label": " · ".join([entry["version"]] + ([f"released {released}"] if released else []) + notes),
            "release_type": entry.get("release_type"),
            "released": released,
        }))
    return [{"release": f"{major}.{minor}", "versions": [v for _, v in sorted(items, reverse=True)]}
            for (major, minor), items in sorted(groups.items(), reverse=True)]


def _date(value: str | None) -> str | None:
    try:
        day = datetime.strptime(value or "", "%Y-%m-%d")
    except ValueError:
        return value
    return f"{day:%b} {day.day}, {day.year}"


def active_job(db, device: Device) -> Job | None:
    return db.scalars(
        select(Job).where(Job.device_id == device.id, Job.status.in_(JOB_ACTIVE_STATES)).limit(1)
    ).first()


def passed_dry_run(db, device: Device, version: str) -> Job | None:
    """The latest dry run of this version that passed recently enough to unlock the upgrade."""
    since = utcnow() - DRY_RUN_VALID_FOR
    jobs = db.scalars(
        select(Job)
        .where(Job.device_id == device.id, Job.kind == "upgrade", Job.status == "passed",
               Job.finished_at >= since)
        .order_by(Job.id.desc())
    )
    for job in jobs:
        if job.options.get("dry_run") and job.options.get("target_version") == version:
            return job
    return None


def check_upgrade(db, device: Device, version: str, dry_run: bool,
                  allow_same: bool = False) -> tuple[list[str], list[str]]:
    """Return (problems that stop the request, warnings to show with it).

    allow_same lets a retry through when the device may already run the
    version: the retry then only runs the post-upgrade checks.
    """
    problems, warnings = [], []
    target = parse_version(version)
    if target is None:
        return [f"“{version}” is not a PAN-OS version. Use the form 11.1.6 or 11.1.6-h3."], []

    job = active_job(db, device)
    if job:
        problems.append(f"{device.name} already has a job running (#{job.id}). Wait for it to finish.")

    current = parse_version(device.sw_version)
    if current and target < current:
        problems.append(f"{version} is older than the running {device.sw_version}; downgrades aren't supported here.")
    elif current and target == current and not allow_same:
        problems.append(f"{device.name} already runs {version}.")

    panorama = device.panorama if device.device_type == "firewall" else None
    if panorama and feature_release(panorama.sw_version) and feature_release(version) > feature_release(panorama.sw_version):
        message = (f"{panorama.name} runs {panorama.sw_version}. A firewall can't run a newer feature "
                   f"release than the Panorama that manages it, so upgrade {panorama.name} first.")
        (warnings if dry_run else problems).append(message)

    if not dry_run and not passed_dry_run(db, device, version):
        days = DRY_RUN_VALID_FOR.days
        problems.append(f"Run a dry run of {version} on {device.name} first. "
                        f"The upgrade unlocks once a dry run passes (valid for {days} days).")
    return problems, warnings
