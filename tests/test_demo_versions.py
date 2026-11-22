"""The demo's list of real PAN-OS releases: the refresher that writes it, and the copy that ships."""

import importlib.util
import json
import re
from datetime import datetime, timezone
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
DEMO = ROOT / "demo"
FIXTURE = ROOT / "tests" / "fixtures" / "panos_versions.json"

spec = importlib.util.spec_from_file_location("refresh_versions", DEMO / "tools" / "refresh_versions.py")
refresher = importlib.util.module_from_spec(spec)
spec.loader.exec_module(refresher)

VERSION = re.compile(r"^\d{1,2}\.\d{1,2}\.\d{1,3}(-h\d{1,3})?$")
NOW = datetime(2025, 11, 21, 8, 0, tzinfo=timezone.utc)


def source():
    return json.loads(FIXTURE.read_text())


def feed_of(script: str) -> dict:
    """The data inside a versions.js file."""
    return json.loads(script[script.index("push(") + 5:script.rindex(");\n})")])


def test_selection_keeps_what_matters_per_feature_release():
    feed = feed_of(refresher.build(source(), "example.test", NOW))
    versions = {v["version"]: v for v in feed["versions"]}
    features = {v.rsplit(".", 1)[0] for v in versions}
    assert features == {"12.1", "11.1", "10.2"}, "a feature release with nothing new for 18 months is left out"

    # Base images: the flagged one, or the lowest release without a hotfix
    assert versions["10.2.0"]["type"] == "Base" and versions["11.1.0"]["type"] == "Base"
    assert "12.1.2" in versions and versions["12.1.2"]["type"] == ""
    # The Preferred release is kept even when a later hotfix of it exists
    assert versions["10.2.9-h2"]["type"] == "Preferred" and versions["11.1.6"]["type"] == "Preferred"
    assert "11.1.6-h3" in versions
    # Only the latest hotfix of the newest maintenance releases
    assert "10.2.11-h2" in versions and "10.2.11-h1" not in versions and "10.2.11" not in versions
    assert "10.2.3-h2" not in versions

    # Newest first, with plain dates
    listed = [refresher.parse_version(v["version"]) for v in feed["versions"]]
    assert listed == sorted(listed, reverse=True)
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", v["released"]) for v in feed["versions"])
    assert feed["newest"] == "2025-11-02" and feed["generated"] == "2025-11-21T08:00:00Z"


def test_devices_start_below_the_preferred_release():
    feed = feed_of(refresher.build(source(), "example.test", NOW))
    starts = {s["release"]: s for s in feed["starts"]}
    assert set(starts) == {"10.2", "11.1"}, "the newest feature release is somewhere to go, not to start"
    assert [s["release"] for s in feed["starts"]] == ["10.2", "11.1"]
    assert starts["10.2"] == {"release": "10.2", "current": "10.2.8-h2", "lagging": "10.2.7-h2"}
    assert starts["11.1"] == {"release": "11.1", "current": "11.1.5-h3", "lagging": "11.1.4-h3"}
    listed = {v["version"] for v in feed["versions"]}
    assert all(s["current"] in listed and s["lagging"] in listed for s in feed["starts"])


def test_only_plain_releases_reach_the_page():
    """The output is a script the page runs, so nothing unchecked may get into it."""
    rows = source() + [
        {"version": "</script><script>alert(1)</script>", "released-on": "2025/11/01 10:00:00", "preferred": True},
        {"version": "11.1.99\"});alert(1);//", "released-on": "2025/11/01 10:00:00"},
        {"version": "11.1.7-h9", "released-on": "not a date"},
        {"version": "12.1.3-beta", "released-on": "2025/09/06 10:00:00"},
        "a string", None, 7,
    ]
    script = refresher.build(rows, "<b>&", NOW)
    assert "alert" not in script and "<" not in script.split("\n", 2)[2] and "beta" not in script
    feed = feed_of(script)
    assert all(VERSION.fullmatch(v["version"]) for v in feed["versions"])
    assert all(v["type"] in ("", "Base", "Preferred") for v in feed["versions"])
    assert "11.1.7-h9" not in {v["version"] for v in feed["versions"]}


@pytest.mark.parametrize("raw, reason", [
    ({"versions": []}, "isn't a JSON array"),
    ([], "usable releases"),
    ([{"version": "11.1.1", "released-on": "2025/01/01 00:00:00"}] * 60, "usable releases"),
    ([{"version": f"11.1.{i}", "released-on": "2025/01/01 00:00:00"} for i in range(60)], "fewer than two"),
    ([{"version": f"11.{m}.{i}", "released-on": "2999/01/01 00:00:00"} for m in (1, 2) for i in range(30)], "future"),
])
def test_a_list_that_looks_wrong_is_refused(raw, reason):
    with pytest.raises(refresher.BadList, match=reason):
        refresher.build(raw, "example.test", NOW)


def test_a_failed_refresh_keeps_the_old_file(tmp_path, capsys):
    out = tmp_path / "versions.js"
    assert refresher.refresh("https://example.test/list.json", out, from_file=FIXTURE)
    good = out.read_text()
    assert feed_of(good)["source"] == "example.test"

    broken = tmp_path / "broken.json"
    broken.write_text("<html>Service unavailable</html>")
    assert not refresher.refresh("https://example.test/list.json", out, from_file=broken)
    assert out.read_text() == good
    assert "keeping the list already in place" in capsys.readouterr().err
    assert [p.name for p in tmp_path.iterdir() if p.name.startswith(".versions-")] == [], "no half-written file is left"

    # Unreachable, or not https: the same
    assert not refresher.refresh("http://example.test/list.json", out)
    assert out.read_text() == good
    assert refresher.main(["--out", str(out), "--from-file", str(broken)]) == 1
    assert refresher.main(["--out", str(out), "--from-file", str(FIXTURE)]) == 0


def test_source_name_never_shows_a_full_address():
    assert refresher.source_name(refresher.DEFAULT_URL) == "github.com/mrjcap/panos-versions"
    assert refresher.source_name("https://lists.example.test/a/b.json?token=secret") == "lists.example.test"


def test_the_shipped_list_is_usable():
    """demo/versions.js is the list the demo falls back on, so it has to be a good one."""
    feed = feed_of((DEMO / "versions.js").read_text())
    versions = [v["version"] for v in feed["versions"]]
    assert len(versions) >= 12 and len(set(versions)) == len(versions)
    assert all(VERSION.fullmatch(v) for v in versions)
    assert all(re.fullmatch(r"\d{4}-\d{2}-\d{2}", v["released"]) for v in feed["versions"])
    assert len({v.rsplit(".", 1)[0] for v in versions}) >= 2
    assert feed["starts"] and all(s["current"] in versions and s["lagging"] in versions for s in feed["starts"])
    datetime.strptime(feed["generated"], "%Y-%m-%dT%H:%M:%SZ")
    # The placeholder for the refreshed copy holds no list of its own
    assert "RELEASE_FEEDS" not in (DEMO / "live" / "versions.js").read_text()


def test_the_container_serves_every_file_the_page_loads():
    page = (DEMO / "index.html").read_text()
    dockerfile = (DEMO / "Dockerfile").read_text()
    ignore = (DEMO / ".dockerignore").read_text().split()
    copied = " ".join(line for line in dockerfile.splitlines() if line.startswith("COPY"))
    for ref in re.findall(r"""(?:src|href)=["']([^"'#]+)["']""", page):
        top = ref.split("/")[0] + ("/" if "/" in ref else "")
        assert (DEMO / ref).is_file(), f"{ref} is loaded by the page but isn't in demo/"
        assert f" {top}" in f" {copied}", f"demo/Dockerfile doesn't copy {top}"
        assert f"!{top}" in ignore, f"demo/.dockerignore leaves out {top}"
    # The refresher is the one thing that makes requests, and it isn't served to visitors
    assert "tools" not in copied
