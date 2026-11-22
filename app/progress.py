"""Progress of an upgrade job: the overall bar, and the live line for a device job.

An upgrade moves through stages. Each stage gets a share of the overall bar in
proportion to how long it is expected to take, so the bar moves at a steady
pace rather than jumping: the expected times come from earlier upgrades of the
same model, or from typical times until there are some.

Within a stage the bar moves with elapsed time against that stage's estimate,
holding just short of the end until the stage really finishes. An install
reports its own percentage, which is used instead. A device says nothing while
it reboots, so the reboot is always timed against its estimate.

The job keeps its place in its result: "stage" (name, when it started, and a
floor for the percent through it), "stage_started" (when each stage began),
"estimates" (seconds per stage) and, once finished, "final".
"""

import re
import statistics
import time

from sqlalchemy import select

from .models import Device, Job

UPGRADE_STAGES = [("checks", "Pre-checks"), ("install", "Install"), ("reboot", "Reboot"), ("post", "Post-checks")]
DRY_RUN_STAGES = [("checks", "Readiness checks"), ("prepare", "Download and backup")]
# Typical seconds per stage, before the app has timed real upgrades of a model.
# From the first real upgrade (a PA-520): pre-checks 45 seconds, install 4m49s,
# reboot 5m14s, and post-checks about 2.5 minutes, 2 of them a fixed wait in
# pan-os-upgrade before its post-upgrade snapshot.
DEFAULT_SECONDS = {"checks": 60, "install": 300, "post": 180}
# A dry run's first (PA-520, 1 GB image): checks 21 seconds, download and backup 3m11s
DRY_RUN_DEFAULT_SECONDS = {"checks": 30, "prepare": 180}
# Rough reboot times after an upgrade, by model. First match wins.
MODEL_REBOOT_SECONDS = [
    (r"^(M-\d|Panorama)", 12 * 60),
    (r"VM", 8 * 60),
    (r"^PA-[45]\d\d$", 6 * 60),
    (r"^PA-(8\d\d|1[45]\d\d|2\d\d)$", 10 * 60),
    (r"^PA-3[2-5]\d\d", 12 * 60),
    (r"^PA-(5[2-5]\d\d|7\d\d\d)", 20 * 60),
]
DEFAULT_REBOOT_SECONDS = 10 * 60
# A stage running past its estimate holds here until it really finishes
HOLD = 95
# How many earlier upgrades of the same model to learn from
HISTORY = 5
# Which stage a device job's live state belongs to
LIVE_STAGES = {False: {"install": "install", "reboot": "reboot", "download": "checks"},
               True: {"download": "prepare"}}
FINISHED_OK = ("passed", "warnings")
# Shorter names under narrow slices of the bar
SHORT_LABELS = {"Pre-checks": "Checks", "Readiness checks": "Checks"}


def stages(dry_run: bool) -> list[tuple[str, str]]:
    return DRY_RUN_STAGES if dry_run else UPGRADE_STAGES


def _index(dry_run: bool, name: str) -> int:
    return next((i for i, (n, _) in enumerate(stages(dry_run)) if n == name), -1)


def _reboot_default(model: str) -> int:
    for pattern, seconds in MODEL_REBOOT_SECONDS:
        if re.search(pattern, model):
            return seconds
    return DEFAULT_REBOOT_SECONDS


def estimates(db, device: Device, dry_run: bool) -> tuple[dict, str]:
    """Expected seconds for each stage, and what they are based on."""
    model = device.model or ""
    seconds = dict(DRY_RUN_DEFAULT_SECONDS if dry_run else {**DEFAULT_SECONDS, "reboot": _reboot_default(model)})
    learned = 0
    if model:
        jobs = db.scalars(
            select(Job).join(Device, Job.device_id == Device.id)
            .where(Job.kind == "upgrade", Job.status.in_(FINISHED_OK), Device.model == model)
            .order_by(Job.id.desc()).limit(50)
        ).all()
        # Retries that only ran the post-upgrade checks would skew the times
        timed = [j.result["final"]["stage_seconds"] for j in jobs
                 if bool((j.options or {}).get("dry_run")) == dry_run and not j.result.get("post_checks_only")
                 and ((j.result or {}).get("final") or {}).get("stage_seconds")][:HISTORY]
        for name in seconds:
            values = [t[name] for t in timed if t.get(name)]
            if values:
                seconds[name] = int(statistics.median(values))
        learned = len(timed)
    if learned:
        what = "upgrades" if not dry_run else "dry runs"
        basis = f"the last {learned} {what} of a {model}" if learned > 1 else f"the last {what[:-1]} of a {model}"
    else:
        basis = f"typical times for a {model}" if model else "typical times"
    return seconds, basis


def advance(result: dict, dry_run: bool, name: str, percent: float = 0, now: float | None = None) -> None:
    """Record reaching a stage, or a point within it. Never moves back (an HA pair repeats stages)."""
    now = time.time() if now is None else now
    current = result.get("stage")
    new = _index(dry_run, name)
    if current is None or new > _index(dry_run, current["name"]):
        result["stage"] = {"name": name, "percent": percent, "started": now}
        result.setdefault("stage_started", {})[name] = now
    elif new == _index(dry_run, current["name"]) and percent > current["percent"]:
        result["stage"] = {**current, "percent": percent}


def live_started(result: dict, dry_run: bool, state: dict) -> None:
    name = LIVE_STAGES[dry_run].get(state.get("stage"))
    if name:
        advance(result, dry_run, name)


def live_finished(result: dict, dry_run: bool, state: dict) -> None:
    """A device job ended. Post-checks start as soon as the device is back from its reboot."""
    if state.get("stage") == "install" and not dry_run:
        advance(result, dry_run, "install", 100)
    elif state.get("stage") == "reboot" and not dry_run:
        advance(result, dry_run, "post")


def _bands(result: dict, dry_run: bool) -> list[tuple[str, str, float, float]]:
    """Each stage's slice of the bar (start %, end %), sized by its expected time."""
    seconds = result.get("estimates") or {}
    defaults = DRY_RUN_DEFAULT_SECONDS if dry_run else {**DEFAULT_SECONDS, "reboot": DEFAULT_REBOOT_SECONDS}
    weights = [max(seconds.get(name) or defaults[name], 1) for name, _ in stages(dry_run)]
    total, start, bands = sum(weights), 0.0, []
    for (name, label), weight in zip(stages(dry_run), weights):
        end = start + 100 * weight / total
        bands.append((name, label, start, end))
        start = end
    return bands


def _overall(result: dict, dry_run: bool, live: dict | None, now: float) -> tuple[float, int]:
    bands = _bands(result, dry_run)
    stage = result.get("stage") or {"name": bands[0][0], "percent": 0, "started": now}
    i = max(_index(dry_run, stage["name"]), 0)
    name, _, start, end = bands[i]
    expected = (result.get("estimates") or {}).get(name) or 1
    through = max(stage["percent"], min(HOLD, 100 * (now - stage.get("started", now)) / expected))
    if live and live.get("stage") == "install" and name == "install" and live.get("percent") is not None:
        # The device's own figure beats the clock
        through = max(stage["percent"], min(live["percent"], 100))
    return start + (end - start) * min(through, 100) / 100, i


def _live_view(state: dict | None, now: float) -> dict | None:
    if not state:
        return None
    view = dict(state)
    view["elapsed"] = max(0, int(now - state.get("started", now)))
    if state.get("stage") == "reboot" and state.get("expected"):
        fraction = view["elapsed"] / state["expected"]
        # Past the estimate there is nothing to go on, so no percentage
        view["percent"] = int(fraction * 100) if fraction < HOLD / 100 else None
        view["over_estimate"] = fraction >= 1
    return view


def view(job: Job, now: float | None = None) -> dict | None:
    """The overall bar and live line for an upgrade job, for the page and the API."""
    if job.kind != "upgrade":
        return None
    now = time.time() if now is None else now
    result = job.result or {}
    dry_run = bool((job.options or {}).get("dry_run"))
    if not job.is_active and "estimates" not in result:
        return None  # from before the app tracked progress
    bands = [{"label": label, "short": SHORT_LABELS.get(label, label), "width": round(end - start, 1)}
             for _, label, start, end in _bands(result, dry_run)]
    if job.is_active:
        live = _live_view(result.get("progress"), now)
        percent, i = _overall(result, dry_run, live, now)
        label = stages(dry_run)[i][1]
        overall = {"percent": int(percent), "state": "running",
                   "text": f"Step {i + 1} of {len(stages(dry_run))}: {label}"}
        return {"overall": overall, "live": live, "stages": bands}
    final = result.get("final") or {}
    if job.status in FINISHED_OK:
        overall = {"percent": 100, "state": "done", "text": "Finished"}
    else:
        overall = {"percent": int(final.get("percent", 0)), "state": "failed",
                   "text": f"Stopped during {final.get('stage', 'the upgrade').lower()}"}
    return {"overall": overall, "live": None, "stages": bands}


def finish(job: Job, now: float | None = None) -> dict:
    """The job's result with where the bar stopped, and how long each stage took."""
    now = time.time() if now is None else now
    result = dict(job.result or {})
    dry_run = bool((job.options or {}).get("dry_run"))
    percent, i = _overall(result, dry_run, result.get("progress"), now)
    starts = sorted((result.get("stage_started") or {}).items(), key=lambda item: item[1])
    took = {name: int((starts[n + 1][1] if n + 1 < len(starts) else now) - began)
            for n, (name, began) in enumerate(starts)}
    result["final"] = {"percent": int(percent), "stage": stages(dry_run)[i][1], "stage_seconds": took}
    result.pop("progress", None)
    return result
