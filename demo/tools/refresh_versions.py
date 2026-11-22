#!/usr/bin/env python3
"""Refresh the demo's list of real PAN-OS releases.

Reads a public list of PAN-OS releases, keeps a short, useful selection of
it, and writes that as a small script file the demo page loads. The page
itself never makes a request: this is the only part of the demo that does,
and it runs on the host (or in its own container), not in a visitor's browser.

    python3 demo/tools/refresh_versions.py                 # once: rewrites demo/versions.js
    python3 demo/tools/refresh_versions.py --every 24      # keep going, once a day
    python3 demo/tools/refresh_versions.py --out /out/versions.js

If the list can't be read, or doesn't look right, the file that is already
there is left alone. Standard library only, so it runs anywhere Python does.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import time
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

# A community-maintained copy of the software list a firewall shows, with the
# Preferred and Base labels: https://github.com/mrjcap/panos-versions
DEFAULT_URL = "https://raw.githubusercontent.com/mrjcap/panos-versions/master/PaloAltoVersions.json"
DEFAULT_OUT = Path(__file__).resolve().parent.parent / "versions.js"

MAX_BYTES = 5 * 1024 * 1024
TIMEOUT_SECONDS = 30
USER_AGENT = "panos-upgrade-demo-refresher"

VERSION = re.compile(r"^(\d{1,2})\.(\d{1,2})\.(\d{1,3})(?:-h(\d{1,3}))?$")
MIN_ENTRIES = 40          # the real list has hundreds; far fewer means something is wrong
MAX_FEATURES = 4          # feature releases the demo offers, newest first
ACTIVE_WITHIN_DAYS = 548  # a feature release with nothing new for 18 months is left out
NEWEST_TRAINS = 5         # maintenance releases kept per feature release, newest first


class BadList(ValueError):
    """The fetched list isn't usable. The existing file stays as it is."""


def parse_version(text: str) -> tuple[int, int, int, int] | None:
    match = VERSION.match(text)
    return (int(match[1]), int(match[2]), int(match[3]), int(match[4] or 0)) if match else None


def _flag(value) -> bool:
    return value is True or str(value).strip().lower() in ("yes", "true")


def _day(value) -> date | None:
    try:
        return datetime.strptime(str(value)[:10].replace("/", "-"), "%Y-%m-%d").date()
    except ValueError:
        return None


def read_entries(raw) -> list[dict]:
    """The usable entries of the source list. Anything that isn't plainly a release is dropped."""
    if not isinstance(raw, list):
        raise BadList("the list isn't a JSON array")
    entries = {}
    for item in raw:
        if not isinstance(item, dict):
            continue
        key = parse_version(str(item.get("version", "")))
        day = _day(item.get("released-on"))
        if key is None or day is None:
            continue
        entries[key] = {
            "key": key,
            "version": str(item["version"]),
            "released": day,
            "preferred": _flag(item.get("preferred")),
            "base": _flag(item.get("base")),
        }
    if len(entries) < MIN_ENTRIES:
        raise BadList(f"only {len(entries)} usable releases (expected at least {MIN_ENTRIES})")
    return list(entries.values())


def select(entries: list[dict]) -> dict:
    """Pick what the demo shows: a few feature releases, and the releases in each that matter.

    Per feature release: the base image, the Preferred release, the latest
    hotfix of the newest few maintenance releases, and two older ones for the
    demo's devices to start on.
    """
    newest_day = max(e["released"] for e in entries)
    if newest_day > date.today() + timedelta(days=2):
        raise BadList(f"the newest release is dated in the future ({newest_day})")

    features: dict[tuple[int, int], list[dict]] = {}
    for entry in entries:
        features.setdefault(entry["key"][:2], []).append(entry)
    active = [feature for feature, items in features.items()
              if (newest_day - max(e["released"] for e in items)).days <= ACTIVE_WITHIN_DAYS]
    kept_features = sorted(active, reverse=True)[:MAX_FEATURES]
    if len(kept_features) < 2:
        raise BadList("fewer than two current feature releases")

    kept: dict[tuple, dict] = {}
    starts = []
    for feature in kept_features:
        items = sorted(features[feature], key=lambda e: e["key"])
        # The latest hotfix of each maintenance release, oldest maintenance release first
        trains: dict[int, dict] = {}
        for entry in items:
            trains[entry["key"][2]] = entry
        ordered = [trains[number] for number in sorted(trains)]

        base = next((e for e in items if e["base"]), None) \
            or next((e for e in items if e["key"][3] == 0), items[0])
        preferred = [e for e in items if e["preferred"]]
        for entry in [base, *preferred, *ordered[-NEWEST_TRAINS:]]:
            kept[entry["key"]] = entry

        # Devices start below the Preferred release, so it shows up as an upgrade
        pivot = max(e["key"][2] for e in preferred) if preferred else ordered[-1]["key"][2]
        below = [e for e in ordered if e["key"][2] < pivot and e is not base] \
            or [e for e in ordered if e["key"][2] < pivot]
        if below and feature != kept_features[0]:
            current = below[-1]
            lagging = below[-2] if len(below) > 1 else base
            kept[current["key"]] = current
            kept[lagging["key"]] = lagging
            starts.append({
                "release": f"{feature[0]}.{feature[1]}",
                "current": current["version"],
                "lagging": lagging["version"],
            })

    if not starts:
        raise BadList("no feature release to start the demo's devices on")
    return {
        "newest": newest_day.isoformat(),
        "versions": [
            {
                "version": e["version"],
                "released": e["released"].isoformat(),
                "type": "Preferred" if e["preferred"] else "Base" if e["base"] else "",
            }
            for e in sorted(kept.values(), key=lambda e: e["key"], reverse=True)
        ],
        "starts": sorted(starts, key=lambda s: parse_version(s["current"])),
    }


def render(feed: dict) -> str:
    """The feed as a script file. Only checked versions, dates and labels are in it."""
    data = json.dumps(feed, indent=1, ensure_ascii=True)
    for char, escaped in (("<", "\\u003c"), (">", "\\u003e"), ("&", "\\u0026")):
        data = data.replace(char, escaped)
    return (
        "// Real PAN-OS releases for the demo's software lists.\n"
        "// Written by tools/refresh_versions.py. Don't edit it by hand.\n"
        "(function (Demo) {\n"
        "  (Demo.RELEASE_FEEDS = Demo.RELEASE_FEEDS || []).push(" + data.replace("\n", "\n  ") + ");\n"
        "})(window.Demo = window.Demo || {});\n"
    )


def build(raw, source: str, now: datetime | None = None) -> str:
    feed = select(read_entries(raw))
    now = now or datetime.now(timezone.utc)
    return render({"generated": now.strftime("%Y-%m-%dT%H:%M:%SZ"), "source": source, **feed})


def fetch(url: str):
    if not url.lower().startswith("https://"):
        raise BadList("the list's address must start with https://")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"})
    with urllib.request.urlopen(request, timeout=TIMEOUT_SECONDS) as response:
        body = response.read(MAX_BYTES + 1)
    if len(body) > MAX_BYTES:
        raise BadList("the list is larger than expected")
    try:
        return json.loads(body)
    except ValueError as exc:
        raise BadList(f"the list isn't valid JSON ({exc})") from exc


def write(path: Path, text: str) -> None:
    """Replace the file in one step, so the web server never serves half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".versions-", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as out:
            out.write(text)
        os.chmod(temporary, 0o644)
        os.replace(temporary, path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def source_name(url: str) -> str:
    """A short name for the page to show: where the list came from, without the full address."""
    match = re.match(r"^https://raw\.githubusercontent\.com/([\w.-]+/[\w.-]+)/", url)
    if match:
        return f"github.com/{match[1]}"
    host = re.match(r"^https://([A-Za-z0-9.-]+)", url)
    return host[1] if host else "a custom list"


def refresh(url: str, out: Path, from_file: Path | None = None) -> bool:
    try:
        raw = json.loads(from_file.read_text(encoding="utf-8")) if from_file else fetch(url)
        text = build(raw, source_name(url))
        write(out, text)
    except Exception as exc:  # a failed refresh must never take the old list with it
        print(f"Not refreshed, keeping the list already in place: {exc}", file=sys.stderr, flush=True)
        return False
    count = text.count('"version"')
    print(f"Wrote {count} releases to {out}", flush=True)
    return True


def _hours(value: str | None) -> float:
    try:
        return float(value or 0)
    except ValueError:
        return 24.0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Refresh the demo's list of real PAN-OS releases.")
    parser.add_argument("--url", default=os.environ.get("VERSIONS_URL") or DEFAULT_URL,
                        help="where to read the release list (default: %(default)s)")
    parser.add_argument("--out", type=Path, default=DEFAULT_OUT, help="the file to write (default: %(default)s)")
    parser.add_argument("--from-file", type=Path, help="read the list from a saved file instead of the network")
    parser.add_argument("--every", type=float, default=_hours(os.environ.get("REFRESH_HOURS")),
                        help="keep running and refresh every this many hours (default: run once)")
    args = parser.parse_args(argv)

    if args.every <= 0:
        return 0 if refresh(args.url, args.out, args.from_file) else 1
    while True:
        ok = refresh(args.url, args.out, args.from_file)
        # After a failure, try again sooner than the usual interval
        time.sleep(max(args.every, 1) * 3600 if ok else 900)


if __name__ == "__main__":
    sys.exit(main())
