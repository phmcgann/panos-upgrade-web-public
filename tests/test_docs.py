"""The guides point at pictures and at each other: every one of those must be there."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent
GUIDES = [ROOT / "README.md", ROOT / "CHANGELOG.md", ROOT / "demo" / "README.md",
          *sorted((ROOT / "docs").rglob("*.md"))]
LINK = re.compile(r"!?\[[^\]]*\]\(([^)\s]+)\)")


def local_targets(guide: Path):
    for target in LINK.findall(guide.read_text()):
        if not target.startswith(("http://", "https://", "#", "mailto:")):
            yield target.split("#")[0]


@pytest.mark.parametrize("guide", GUIDES, ids=lambda p: str(p.relative_to(ROOT)))
def test_links_and_pictures_exist(guide):
    missing = [t for t in local_targets(guide) if t and not (guide.parent / t).exists()]
    assert not missing, f"{guide.relative_to(ROOT)} points at files that aren't there: {missing}"


def test_every_picture_is_used_and_small_enough_to_publish():
    """A release refuses a file over 5 MB, and a picture nobody shows is dead weight."""
    used = {(guide.parent / t).resolve() for guide in GUIDES for t in local_targets(guide)}
    for picture in (ROOT / "docs" / "images").iterdir():
        assert picture.resolve() in used, f"docs/images/{picture.name} isn't shown in any guide"
        assert picture.stat().st_size < 5 * 1024 * 1024, f"docs/images/{picture.name} is over 5 MB"


def test_the_walkthrough_and_its_clips_agree():
    """Each clip's length is set where it is recorded and again where it is placed on the timeline."""
    capture = (ROOT / "docs" / "tools" / "capture.cjs").read_text()
    recorded = dict(zip(re.findall(r'begin\("([\w-]+)"\)', capture), re.findall(r"await end\(([\d.]+)\)", capture)))
    page = (ROOT / "docs" / "walkthrough" / "index.html").read_text()
    placed = dict(re.findall(r'src="assets/([\w-]+)\.mp4"[^>]*?data-duration="([\d.]+)"', page, re.S))
    assert recorded and {name: float(s) for name, s in recorded.items()} == {name: float(s) for name, s in placed.items()}
