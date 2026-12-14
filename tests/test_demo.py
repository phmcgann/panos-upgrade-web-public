"""The browser-only demo in demo/ must keep looking and reading like the real tool,
and must never be able to reach anything."""

import re
from pathlib import Path

from app import assurance, panorama_checks, progress

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
# Every script the page loads. demo/tools/ is not among them: it runs on the host, never in a browser.
SOURCES = [DEMO / "index.html", DEMO / "brand.js", DEMO / "versions.js", DEMO / "live" / "versions.js",
           *sorted((DEMO / "js").glob("*.js"))]


def test_demo_uses_the_real_stylesheet():
    """demo/style.css is a copy, so the demo can be hosted as a folder of plain files."""
    assert (DEMO / "style.css").read_text() == (ROOT / "app" / "static" / "style.css").read_text(), (
        "app/static/style.css changed. Copy it over the demo's: cp app/static/style.css demo/style.css"
    )


def test_demo_carries_the_same_fonts_and_logo():
    """The stylesheet names its fonts by relative path, so the demo needs its own copies."""
    for folder in ("fonts", "brand"):
        real = {p.name: p.read_bytes() for p in (ROOT / "app" / "static" / folder).iterdir()}
        demo = {p.name: p.read_bytes() for p in (DEMO / folder).iterdir()}
        assert demo == real, f"demo/{folder} is out of step with app/static/{folder}: copy the files over"
    stylesheet = (DEMO / "style.css").read_text()
    for ref in re.findall(r'url\("([^")]+)"\)', stylesheet):
        assert (DEMO / ref).is_file(), f"style.css loads {ref}, which the demo doesn't have"
    dockerfile = (DEMO / "Dockerfile").read_text()
    assert "COPY fonts/ /srv/fonts/" in dockerfile and "COPY brand/ /srv/brand/" in dockerfile


def test_demo_runs_the_same_checks_and_stages():
    script = (DEMO / "js" / "sim.js").read_text()
    labels = [check.label for check in assurance.READINESS_CHECKS]
    labels += [label for _, label, _, _ in panorama_checks.PANORAMA_CHECKS]
    labels += list(assurance.SNAPSHOT_AREAS.values())
    labels += [label for _, label in progress.UPGRADE_STAGES + progress.DRY_RUN_STAGES]
    missing = sorted({label for label in labels if f'"{label}"' not in script})
    assert not missing, f"The demo doesn't know these checks, areas or stages: {missing}"


def test_demo_cannot_make_requests():
    """Everything is scripted in the page: no code path may open a connection."""
    forbidden = re.compile(r"\bfetch\s*\(|XMLHttpRequest|WebSocket|EventSource|sendBeacon|importScripts|\bimport\s*\(")
    for path in SOURCES:
        assert not forbidden.search(path.read_text()), f"{path.name} must not make network requests"
    page = (DEMO / "index.html").read_text()
    assert "connect-src 'none'" in page
    # Scripts and styles come from the demo's own folder, never another site
    assert not re.search(r"""(?:src|href)=["'](?:https?:)?//""", page)
    # ...and every script in that folder is one this test has read
    loaded = {(DEMO / src).resolve() for src in re.findall(r"""<script src=["']([^"']+)["']""", page)}
    assert loaded == {path.resolve() for path in SOURCES if path.suffix == ".js"}


def test_demo_data_is_fictional():
    data = (DEMO / "js" / "data.js").read_text()
    hostnames = re.findall(r'hostname: "([^"]*)"', data)
    assert hostnames and all(name == "" or name.endswith(".example") for name in hostnames)
    # Management addresses are private, or from the ranges reserved for documentation
    addresses = re.findall(r'mgmtIp: "([^"]+)"', data)
    assert addresses and all(a.startswith(("10.", "192.0.2.", "198.51.100.", "203.0.113.")) for a in addresses)
    # Real serial numbers never start 0999
    serials = re.findall(r'"(\d{12})"', data)
    assert serials and all(s.startswith("0999") for s in serials)


def test_demo_wipes_a_visit_after_24_hours():
    """The page promises visitors their copy is wiped after 24 hours, so the code has to do it."""
    store = (DEMO / "js" / "store.js").read_text()
    app = (DEMO / "js" / "app.js").read_text()
    views = (DEMO / "js" / "views.js").read_text()
    assert re.search(r"const VISIT_HOURS = 24;", store)
    assert "Date.now() - started >= VISIT_MS" in store, "the 24 hours run on the real clock"
    # Checked when the page opens and when its tab is shown again
    assert re.search(r"Store\.init\(\);\s*expireVisit\(\);", app) and "visibilitychange" in app
    assert views.count("wiped ${Store.VISIT_HOURS} hours after") == 2, "the start page and About both say so"


def test_demo_links_to_other_sites_open_in_a_new_tab():
    """The demo is shown inside a frame on other sites, where a link that replaces the page is a dead end."""
    found = 0
    for source in SOURCES:
        for tag in re.findall(r"<a\b[^>]*\bhref=[\"'](?:https?:)?//[^>]*>", source.read_text()):
            found += 1
            assert 'target="_blank"' in tag, f"{source.name}: {tag} would open inside the frame"
            assert re.search(r'rel="[^"]*\bnoopener\b', tag), f"{source.name}: {tag} needs rel=\"noopener\""
    assert found >= 2, "the About page's links weren't found, so this test is checking nothing"
