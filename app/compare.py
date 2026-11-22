"""Comparing the state snapshots taken before and after an upgrade.

Each snapshot area is turned into a set of records (routes, peers, tunnels,
interfaces...) and compared by key. Records that disappeared, and records
whose state went from healthy to something else, are what an engineer needs
to look at after an upgrade.
"""

import json

from .assurance import SNAPSHOT_AREAS, count_entries

PASS, WARN, FAIL, INFO = "pass", "warn", "fail", "info"
_RANK = {PASS: 0, INFO: 0, WARN: 1, FAIL: 2}

AREA_LABELS = SNAPSHOT_AREAS | {"managed_devices": "Managed firewalls", "system": "System info"}

# How a lost record or a state change is graded in each area. "threshold"
# fails only when more than LOSS_THRESHOLD of the records are gone, because
# routing tables and forwarding tables churn on their own.
AREA_RULES = {
    "nics": {"missing": FAIL, "state": FAIL},
    "routes": {"missing": "threshold"},
    "fib_routes": {"missing": "threshold"},
    "advanced_routes": {"missing": "threshold"},
    "arp_table": {"missing": WARN},
    "bgp_peers": {"missing": FAIL, "state": FAIL},
    "advanced_bgp_peers": {"missing": FAIL, "state": FAIL},
    "ip_sec_tunnels": {"missing": FAIL, "state": FAIL},
    "license": {"missing": FAIL},
    "mtu": {"missing": WARN, "changed": WARN},
    "managed_devices": {"missing": FAIL, "state": FAIL},
}
LOSS_THRESHOLD = 0.10
SESSION_DROP_THRESHOLD = 0.50
HEALTHY = {"up", "active", "established", "true", "yes", "connected"}
STATE_FIELDS = ("status", "state", "connected")
IDENT_FIELDS = ("prefix", "destination", "peer", "peer-name", "peer-address", "remote-ip",
                "nexthop", "name", "interface", "serial")
MAX_LISTED = 25


def _ident(item) -> str | None:
    if isinstance(item, dict):
        for field in IDENT_FIELDS:
            if item.get(field) not in (None, ""):
                return str(item[field])
    return None


def _flatten(data, path=()):
    """Yield (key, record) pairs from nested snapshot data."""
    if isinstance(data, list):
        for index, item in enumerate(data):
            yield " ".join(path + (_ident(item) or str(index),)), item
    elif isinstance(data, dict) and data and all(isinstance(v, (dict, list)) for v in data.values()):
        for key, value in data.items():
            yield from _flatten(value, path + (str(key),))
    elif path:
        yield " ".join(path), data
    elif isinstance(data, dict):
        # A flat mapping such as {"ethernet1/1": "up"}: each key is a record
        yield from ((str(k), v) for k, v in data.items())


def records(data) -> dict:
    if isinstance(data, dict):
        data = {k: v for k, v in data.items() if k != "_entry_count"}
    return dict(_flatten(data))


def _state(record):
    if isinstance(record, dict):
        for field in STATE_FIELDS:
            if field in record:
                return record[field]
        return None
    return record


def _healthy(value) -> bool:
    return str(value).strip().lower() in HEALTHY


def _worst(*statuses: str) -> str:
    return max(statuses, key=lambda s: _RANK[s])


def _compare_records(area: str, before, after) -> dict:
    rules = AREA_RULES.get(area, {"missing": WARN})
    old, new = records(before), records(after)
    missing = sorted(set(old) - set(new))
    added = sorted(set(new) - set(old))
    changed, degraded = [], []
    for key in sorted(set(old) & set(new)):
        old_state, new_state = _state(old[key]), _state(new[key])
        if "state" in rules and old_state is not None and old_state != new_state:
            change = f"{key}: {old_state} → {new_state}"
            (degraded if _healthy(old_state) and not _healthy(new_state) else changed).append(change)
        elif "changed" in rules and old[key] != new[key]:
            changed.append(f"{key}: {json.dumps(old[key], default=str)} → {json.dumps(new[key], default=str)}")

    status = PASS
    if missing:
        rule = rules.get("missing", WARN)
        if rule == "threshold":
            rule = FAIL if len(missing) > LOSS_THRESHOLD * max(len(old), 1) else WARN
        status = _worst(status, rule)
    if degraded:
        status = _worst(status, rules.get("state", WARN))
    if changed:
        status = _worst(status, rules.get("changed", INFO))

    parts = [f"{len(old)} before, {len(new)} after"]
    if missing:
        parts.append(f"{len(missing)} missing")
    if degraded:
        parts.append(f"{len(degraded)} no longer healthy")
    if changed:
        parts.append(f"{len(changed)} changed")
    if added:
        parts.append(f"{len(added)} new")
    return {
        "status": status,
        "summary": ", ".join(parts),
        "missing": missing[:MAX_LISTED],
        "degraded": degraded[:MAX_LISTED],
        "changed": changed[:MAX_LISTED],
        "added": added[:MAX_LISTED],
    }


def _compare_sessions(before: dict, after: dict) -> dict:
    try:
        old, new = int(before.get("num-active", 0)), int(after.get("num-active", 0))
    except (TypeError, ValueError):
        return {"status": INFO, "summary": "Session counts could not be read"}
    status = WARN if old and new < old * (1 - SESSION_DROP_THRESHOLD) else PASS
    return {"status": status, "summary": f"{old} active sessions before, {new} after"}


def _compare_count(before, after) -> dict:
    def total(data):
        if isinstance(data, dict) and str(data.get("total", "")).isdigit():
            return int(data["total"])
        if isinstance(data, dict) and "_entry_count" in data:
            return data["_entry_count"]
        return count_entries(data)

    old, new = total(before), total(after)
    status = FAIL if old and old - new > LOSS_THRESHOLD * old else PASS
    return {"status": status, "summary": f"{old} entries before, {new} after"}


def _compare_value(before, after, key: str) -> dict:
    old = before.get(key) if isinstance(before, dict) else before
    new = after.get(key) if isinstance(after, dict) else after
    if old == new:
        return {"status": PASS, "summary": f"{old} (unchanged)"}
    return {"status": INFO, "summary": f"{old} → {new}"}


def _plugins(system) -> dict:
    """Panorama's installed plugins from its system info: {name: version}."""
    entries = ((system or {}).get("plugin_versions") or {}).get("entry") if isinstance(system, dict) else None
    if isinstance(entries, dict):
        entries = [entries]
    return {e.get("name"): e.get("version") for e in entries or [] if isinstance(e, dict) and e.get("name")}


def _compare_plugins(before: dict, after: dict) -> dict:
    """An upgrade can update plugins along with PAN-OS. A plugin that disappears is worth a look."""
    old, new = _plugins(before), _plugins(after)
    missing = [f"{name} {old[name]}" for name in sorted(old) if name not in new]
    added = [f"{name} {new[name]}" for name in sorted(new) if name not in old]
    changed = [f"{name} {old[name]} → {new[name]}" for name in sorted(old) if name in new and old[name] != new[name]]
    if missing:
        status = WARN
    elif changed or added:
        status = INFO
    else:
        status = PASS
    if changed or missing or added:
        summary = "; ".join(changed + [f"{m} removed" for m in missing] + [f"{a} added" for a in added])
    else:
        summary = f"{len(old)} plugins (unchanged)"
    return {"status": status, "summary": summary, "missing": missing, "degraded": [], "changed": changed,
            "added": added}


def compare_snapshots(before: dict, after: dict, before_errors: dict | None = None,
                      after_errors: dict | None = None) -> dict:
    """Compare two snapshots. The verdict is "fail" when any area failed."""
    after_errors = after_errors or {}
    areas = []
    for area in list(before) + [a for a in after if a not in before]:
        label = AREA_LABELS.get(area, area)
        if area not in after:
            reason = after_errors.get(area, "not captured after the upgrade")
            result = {"status": WARN, "summary": f"Could not compare: {reason}"}
        elif area not in before:
            result = {"status": INFO, "summary": "Only captured after the upgrade"}
        elif area == "session_stats":
            result = _compare_sessions(before[area], after[area])
        elif area == "content_version":
            result = _compare_value(before[area], after[area], "version")
        elif area == "system":
            result = _compare_value(before[area], after[area], "sw-version")
        elif area == "advanced_fib":
            result = _compare_count(before[area], after[area])
        else:
            result = _compare_records(area, before[area], after[area])
        areas.append({"area": area, "label": label, **result})
        if area == "system" and area in before and area in after and (_plugins(before[area]) or _plugins(after[area])):
            areas.append({"area": "plugins", "label": "Plugins", **_compare_plugins(before[area], after[area])})

    counts = {s: sum(1 for a in areas if a["status"] == s) for s in (PASS, WARN, FAIL, INFO)}
    return {"verdict": FAIL if counts[FAIL] else PASS, "counts": counts, "areas": areas}
