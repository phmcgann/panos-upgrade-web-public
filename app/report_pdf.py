"""The PDF report for a finished job: a branded deliverable to hand to the client.

It is built from the same data as the JSON report (see main.report_data), so a PDF
can be made for any finished job, old or new. It leaves out what doesn't belong in
a client's hands: configuration backups, license details and the raw console.

The brand is a folder, app/brand/<name>/: brand.json (company, colours and the
logo as vector paths) with the typeface's four weights beside it in fonts/. The
default is Graerose Consulting, the author's own brand. REPORT_BRAND picks another.
"""

import json
import logging
import os
from datetime import datetime, timezone
from functools import lru_cache
from io import BytesIO
from pathlib import Path
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from reportlab.lib.colors import HexColor, white
from reportlab.lib.enums import TA_RIGHT
from reportlab.lib.pagesizes import LETTER
from reportlab.lib.styles import ParagraphStyle
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen import canvas as pdfcanvas
from reportlab.platypus import (BaseDocTemplate, Flowable, Frame, KeepTogether, NextPageTemplate,
                                PageBreak, PageTemplate, Paragraph, Spacer, Table, TableStyle)

BRAND_DIR = Path(__file__).parent / "brand"
BUILT_IN_BRAND = "graerose"


def pick_brand(name: str | None) -> str:
    """The pack REPORT_BRAND names, or the built-in one when it's unset or isn't there
    (a pack from an older version, or a typo), so a stale setting can't stop the app."""
    if not name or (BRAND_DIR / name / "brand.json").is_file():
        return name or BUILT_IN_BRAND
    logging.getLogger(__name__).warning(
        "REPORT_BRAND=%s: no such brand pack in app/brand, using %s", name, BUILT_IN_BRAND)
    return BUILT_IN_BRAND


DEFAULT_BRAND = pick_brand(os.environ.get("REPORT_BRAND"))


@lru_cache
def load_brand(name: str = DEFAULT_BRAND) -> dict:
    return json.loads((BRAND_DIR / name / "brand.json").read_text())


# The brand's colours. Type is set in its ink colours on white, with hairline
# rules; "accent" is decoration only (rules and bands), and "accent_text" is the
# accent that is dark enough to carry text.
_COLOURS = load_brand()["colours"]
INK = HexColor(_COLOURS["ink"])
INK_2 = HexColor(_COLOURS["ink_2"])
MUTED = HexColor(_COLOURS["muted"])
LINE = HexColor(_COLOURS["line"])
DIVIDER = HexColor(_COLOURS["divider"])
BRAND = HexColor(_COLOURS["accent"])
ACCENT_TEXT = HexColor(_COLOURS["accent_text"])
# Status colours. Green is the brand's own; the rest are the same for every brand.
GOOD, GOOD_SOFT, GOOD_MARK = (HexColor(_COLOURS[key]) for key in ("good", "good_soft", "good_mark"))
WARN, WARN_SOFT = HexColor("#8a5a12"), HexColor("#f6e8d2")
BAD, BAD_SOFT = HexColor("#b42e2e"), HexColor("#fbeaea")
NEUTRAL, NEUTRAL_SOFT = INK_2, DIVIDER
# Timeline segments, first stage to last
STAGE_COLOURS = _COLOURS["stages"]
# The logo's paths name their colour by tone
LOGO_TONES = {tone: HexColor(value) for tone, value in load_brand()["logo_tones"].items()}

PAGE_W, PAGE_H = LETTER
MARGIN = 54  # 0.75 in
CONTENT_W = PAGE_W - 2 * MARGIN

STAGE_NAMES = {"checks": "Pre-upgrade checks", "install": "Software install", "reboot": "Reboot",
               "post": "Post-upgrade checks", "prepare": "Download and backup"}
DRY_RUN_STAGE_NAMES = {**STAGE_NAMES, "checks": "Readiness checks"}
OUTCOMES = {"pass": ("Pass", GOOD, GOOD_SOFT), "fail": ("Fail", BAD, BAD_SOFT), "warn": ("Warning", WARN, WARN_SOFT),
            "error": ("Error", BAD, BAD_SOFT), "skipped": ("Skipped", NEUTRAL, NEUTRAL_SOFT),
            "info": ("Changed", NEUTRAL, NEUTRAL_SOFT)}


@lru_cache
def _fonts() -> None:
    """Register the brand's typeface as Brand-400 to Brand-700."""
    family = load_brand()["font"]
    for weight in (400, 500, 600, 700):
        pdfmetrics.registerFont(TTFont(f"Brand-{weight}", BRAND_DIR / DEFAULT_BRAND / "fonts" / f"{family}-{weight}.ttf"))


def _style(size=10, weight=400, colour=INK, leading=None, **kw) -> ParagraphStyle:
    return ParagraphStyle(f"s{size}{weight}", fontName=f"Brand-{weight}", fontSize=size, textColor=colour,
                          leading=leading or round(size * 1.4, 1), **kw)


def _p(text: str, style: ParagraphStyle) -> Paragraph:
    return Paragraph(text, style)


def _e(value) -> str:
    return escape(str(value)) if value is not None else ""


# ---- Drawing helpers ------------------------------------------------------

def _draw_logo(c, logo: dict, x: float, y: float, height: float) -> float:
    """Draw a logo with its bottom-left corner at (x, y). Returns its width."""
    vx, vy, vw, vh = (float(n) for n in logo["viewBox"].split())
    scale = height / vh
    c.saveState()
    # SVG runs top-down; flip it into PDF space
    c.translate(x - vx * scale, y + (vy + vh) * scale)
    c.scale(scale, -scale)
    for path in logo["paths"]:
        p = c.beginPath()
        tokens = path["d"].replace(",", " ").split()
        i = 0
        while i < len(tokens):
            cmd = tokens[i]
            if cmd == "M":
                p.moveTo(float(tokens[i + 1]), float(tokens[i + 2])); i += 3
            elif cmd == "L":
                p.lineTo(float(tokens[i + 1]), float(tokens[i + 2])); i += 3
            elif cmd == "C":
                p.curveTo(*(float(t) for t in tokens[i + 1:i + 7])); i += 7
            elif cmd == "Z":
                p.close(); i += 1
            else:
                raise ValueError(f"Unsupported path command {cmd!r} in the logo")
        c.setFillColor(LOGO_TONES.get(path["tone"], INK))
        c.drawPath(p, stroke=0, fill=1)
    c.restoreState()
    return vw * scale


class Pill(Flowable):
    """A small rounded status label."""

    def __init__(self, text: str, colour, fill, size: float = 7):
        super().__init__()
        self.text, self.colour, self.fill, self.size = text, colour, fill, size
        self.width = pdfmetrics.stringWidth(text, "Brand-600", size) + 12
        self.height = size + 7

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        c.setFillColor(self.fill)
        c.roundRect(0, 0, self.width, self.height, self.height / 2, stroke=0, fill=1)
        c.setFillColor(self.colour)
        c.setFont("Brand-600", self.size)
        c.drawCentredString(self.width / 2, self.height / 2 - self.size * 0.36, self.text)


class StatusMark(Flowable):
    """A filled circle with a tick, an exclamation mark or a cross, drawn as vectors."""

    def __init__(self, kind: str, colour, size: float = 18):
        super().__init__()
        self.kind, self.colour, self.size = kind, colour, size

    def wrap(self, *_):
        return self.size, self.size

    def draw(self):
        c, s = self.canv, self.size
        c.setFillColor(self.colour)
        c.circle(s / 2, s / 2, s / 2, stroke=0, fill=1)
        c.setStrokeColor(white)
        c.setLineWidth(s * 0.11)
        c.setLineCap(1)
        c.setLineJoin(1)
        if self.kind == "ok":
            p = c.beginPath()
            p.moveTo(s * 0.29, s * 0.51); p.lineTo(s * 0.44, s * 0.36); p.lineTo(s * 0.72, s * 0.65)
            c.drawPath(p, stroke=1, fill=0)
        elif self.kind == "warn":
            c.line(s / 2, s * 0.68, s / 2, s * 0.44)
            c.setFillColor(white)
            c.circle(s / 2, s * 0.3, s * 0.06, stroke=0, fill=1)
        else:
            c.line(s * 0.34, s * 0.34, s * 0.66, s * 0.66)
            c.line(s * 0.34, s * 0.66, s * 0.66, s * 0.34)


class AccentRule(Flowable):
    def wrap(self, *_):
        return 36, 3.5

    def draw(self):
        self.canv.setFillColor(BRAND)
        self.canv.roundRect(0, 0, 36, 3.5, 1.75, stroke=0, fill=1)


class TimelineBar(Flowable):
    """One bar, each stage's slice sized by how long it really took."""

    def __init__(self, stages: list[tuple[str, int]], width: float, height: float = 10):
        super().__init__()
        self.stages, self.width, self.height = stages, width, height

    def wrap(self, *_):
        return self.width, self.height

    def draw(self):
        c = self.canv
        total = sum(seconds for _, seconds in self.stages) or 1
        c.saveState()
        p = c.beginPath()
        p.roundRect(0, 0, self.width, self.height, self.height / 2)
        c.clipPath(p, stroke=0, fill=0)
        x = 0.0
        for n, (_, seconds) in enumerate(self.stages):
            w = self.width * seconds / total
            c.setFillColor(HexColor(STAGE_COLOURS[n % len(STAGE_COLOURS)]))
            c.rect(x, 0, w + 0.5, self.height, stroke=0, fill=1)
            x += w
        # Hairline gaps between slices
        c.setStrokeColor(white)
        c.setLineWidth(1.2)
        x = 0.0
        for _, seconds in self.stages[:-1]:
            x += self.width * seconds / total
            c.line(x, 0, x, self.height)
        c.restoreState()


class Swatch(Flowable):
    def __init__(self, colour: str):
        super().__init__()
        self.colour = colour

    def wrap(self, *_):
        return 8, 8

    def draw(self):
        self.canv.setFillColor(HexColor(self.colour))
        self.canv.roundRect(0, 0, 8, 8, 2, stroke=0, fill=1)


# ---- Formatting -----------------------------------------------------------

def _duration(seconds) -> str:
    seconds = int(round(seconds or 0))
    if seconds < 60:
        return f"{seconds}s"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}h {minutes:02d}m"
    return f"{minutes}m {secs:02d}s"


def _parse(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, (int, float)):
        return datetime.fromtimestamp(value, timezone.utc)
    return datetime.fromisoformat(str(value).replace("Z", "+00:00")).astimezone(timezone.utc)


class _Clock:
    def __init__(self, tz_name: str):
        try:
            self.tz = ZoneInfo(tz_name or "UTC")
        except Exception:
            self.tz = ZoneInfo("UTC")

    def local(self, value) -> datetime | None:
        moment = _parse(value)
        return moment.astimezone(self.tz) if moment else None

    def date(self, value) -> str:
        d = self.local(value)
        return f"{d:%B} {d.day}, {d:%Y}" if d else ""

    def time(self, value, zone: bool = False) -> str:
        d = self.local(value)
        if not d:
            return ""
        text = f"{d.hour % 12 or 12}:{d:%M %p}"
        return f"{text} {d:%Z}" if zone else text


def _plural(n: int, word: str, plural: str | None = None) -> str:
    return f"{n} {word if n == 1 else (plural or word + 's')}"


def _readiness_sentence(counts: dict) -> str:
    parts = [f"{counts.get('pass', 0)} passed"]
    for key, word in (("warn", "warning"), ("fail", "failed"), ("error", "error"), ("skipped", "skipped")):
        n = counts.get(key, 0)
        if n:
            parts.append(f"{n} {word}" + ("s" if key in ("warn", "error") and n != 1 else ""))
    return ", ".join(parts[:-1]) + " and " + parts[-1] if len(parts) > 1 else parts[0]


# ---- The report -----------------------------------------------------------

class _Report:
    def __init__(self, data: dict, tz_name: str, brand: dict, generated: datetime | None):
        _fonts()
        self.data, self.brand = data, brand
        self.clock = _Clock(tz_name)
        self.generated = generated or datetime.now(timezone.utc)
        self.job = data.get("job") or {}
        self.result = data.get("result") or {}
        self.device = data.get("device") or {}
        self.kind = self.job.get("kind")
        self.dry_run = bool((self.job.get("options") or {}).get("dry_run"))
        self.name = self.job.get("device_name") or self.device.get("name") or "Device"
        self.stamp = (f"Job {self.job.get('id')} · generated {self.clock.date(self.generated)}, "
                      f"{self.clock.time(self.generated, zone=True)}")
        self.title = {"readiness": "Upgrade readiness check"}.get(
            self.kind, "PAN-OS upgrade dry run" if self.dry_run else "PAN-OS upgrade report")
        self.s = {
            "eyebrow": _style(8, 600, ACCENT_TEXT, 10, spaceAfter=0),
            "title": _style(30, 600, INK, 33),
            "for": _style(13, 400, INK_2, 17),
            "meta": _style(9, 400, MUTED, 12),
            "headline": _style(16, 500, INK, 20),
            "lede": _style(10.5, 400, INK_2, 15.5),
            "h2": _style(8, 600, MUTED, 10),
            "body": _style(9.5, 400, INK_2, 13.5),
            "small": _style(8.5, 400, INK_2, 11.5),
            "small_muted": _style(8, 400, MUTED, 11),
            "cell": _style(9, 400, INK, 12),
            "cell_muted": _style(8.5, 400, MUTED, 11.5),
            "th": _style(7, 600, MUTED, 9),
            "tile_label": _style(7, 600, MUTED, 9),
            "tile_value": _style(15, 600, INK, 18),
            "tile_sub": _style(8, 400, MUTED, 10.5),
            "right_small": _style(8.5, 400, MUTED, 11, alignment=TA_RIGHT),
        }

    # -- the verdict, in words

    def verdict(self) -> tuple[str, str, str]:
        """(mark kind, headline, sentence)."""
        status = self.job.get("status")
        r, name = self.result, f"<b>{_e(self.name)}</b>"
        target = (self.job.get("options") or {}).get("target_version") or r.get("target_version")
        when = self.clock.date(self.job.get("finished_at") or self.job.get("created_at"))
        if self.kind == "readiness":
            counts = r.get("counts") or {}
            sentence = f"{_readiness_sentence(counts)}."
            if status == "passed":
                return "ok", "Ready to upgrade", f"{name} passed every readiness check on {when}. {sentence}"
            if status == "warnings":
                return "warn", "Ready, with warnings to review", f"{name} has no blocking issues. {sentence}"
            return "bad", "Not ready to upgrade", f"{name} has issues to fix before an upgrade. {sentence}"
        frm, to = r.get("from_version"), r.get("to_version") or target
        comparison = r.get("comparison") or {}
        areas = comparison.get("areas") or []
        matched = sum(1 for a in areas if a.get("status") == "pass")
        if self.dry_run:
            if status in ("passed", "warnings"):
                return ("ok" if status == "passed" else "warn", f"Ready to upgrade to PAN-OS {_e(target)}",
                        f"The dry run on {when} found no blocking issues. The PAN-OS {_e(target)} image is on "
                        f"{name} and a configuration backup was taken. Nothing was installed or rebooted.")
            return "bad", "Dry run did not pass", f"{_e(self.job.get('summary'))}"
        # From the restart until the device answered, as on the timeline
        reboot = ((r.get("final") or {}).get("stage_seconds") or {}).get("reboot") \
            or sum((r.get("upgrade") or {}).get("reboot_seconds", {}).values() or [0])
        if status in ("passed", "warnings") and frm and to and frm != to:
            sentence = f"{name} was upgraded from PAN-OS {_e(frm)} to {_e(to)} on {when}."
            if reboot:
                sentence += f" It was back in service after a {_duration(reboot)} reboot"
                sentence += f", and all {matched} before-and-after checks matched." if areas and matched == len(areas) \
                    else "."
            if status == "passed":
                return "ok", "Upgrade successful", sentence
            return "warn", "Upgrade complete, with items to review", f"{sentence} {_e(self.job.get('summary'))}"
        if status in ("passed", "warnings"):
            # A retry that only re-ran the post-upgrade checks
            return ("ok" if status == "passed" else "warn", "Post-upgrade checks complete",
                    f"{name} runs PAN-OS {_e(to)}. {_e(self.job.get('summary'))}")
        stopped = (r.get("final") or {}).get("stage")
        now_on = self.device.get("sw_version")
        sentence = _e(self.job.get("summary"))
        if stopped:
            sentence += f" It stopped during {_e(stopped.lower())}."
        if now_on:
            sentence += f" At the time of this report {name} runs PAN-OS {_e(now_on)}."
        return "bad", "Upgrade did not complete", sentence

    # -- page furniture

    def first_page(self, c, doc):
        c.saveState()
        _draw_logo(c, self.brand["logos"]["full"], MARGIN, PAGE_H - MARGIN - 30, 30)
        c.setFont("Brand-400", 8)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - MARGIN - 10, self.clock.date(self.job.get("finished_at")
                                                                               or self.job.get("created_at")))
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - MARGIN - 21, "Confidential")
        # Footer: prepared by, and the accent band along the bottom edge
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(MARGIN, 70, PAGE_W - MARGIN, 70)
        c.setFont("Brand-600", 8)
        c.setFillColor(INK)
        c.drawString(MARGIN, 55, f"Prepared by {self.brand['company']}")
        c.setFont("Brand-400", 8)
        c.setFillColor(MUTED)
        c.drawString(MARGIN, 44, self.brand.get("website", ""))
        c.drawCentredString(PAGE_W / 2, 44, self.stamp)
        c.setFillColor(BRAND)
        c.rect(0, 0, PAGE_W, 9, stroke=0, fill=1)
        c.restoreState()

    def later_page(self, c, doc):
        c.saveState()
        c.setFont("Brand-600", 7.5)
        c.setFillColor(INK)
        c.drawString(MARGIN, PAGE_H - 40, self.brand["company"])
        c.setFont("Brand-400", 7.5)
        c.setFillColor(MUTED)
        c.drawRightString(PAGE_W - MARGIN, PAGE_H - 40, f"{self.title} · {self.name}")
        c.setStrokeColor(LINE)
        c.setLineWidth(0.6)
        c.line(MARGIN, PAGE_H - 47, PAGE_W - MARGIN, PAGE_H - 47)
        c.drawString(MARGIN, 34, self.brand.get("website", ""))
        c.drawCentredString(PAGE_W / 2, 34, self.stamp)
        c.restoreState()

    # -- building blocks

    def section(self, title: str, right=None) -> list:
        head = _p(_e(title).upper(), self.s["h2"])
        if right is None:
            row = head
        else:
            row = Table([[head, right]], colWidths=[CONTENT_W - 80, 80], style=TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"), ("ALIGN", (1, 0), (1, 0), "RIGHT"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
        rule = Table([[""]], colWidths=[CONTENT_W], rowHeights=[1], style=TableStyle([
            ("LINEABOVE", (0, 0), (-1, -1), 0.6, LINE)]))
        return [Spacer(1, 20), row, Spacer(1, 6), rule, Spacer(1, 8)]

    def tiles(self, items: list[tuple[str, str, str]]) -> Table:
        gap = 8
        w = (CONTENT_W - gap * (len(items) - 1)) / len(items)
        cells, widths = [], []
        for n, (label, value, sub) in enumerate(items):
            inner = Table([[_p(_e(label).upper(), self.s["tile_label"])], [_p(value, self.s["tile_value"])],
                           [_p(sub, self.s["tile_sub"])]], colWidths=[w - 24], style=TableStyle([
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                ("BOTTOMPADDING", (0, 0), (-1, 0), 5), ("BOTTOMPADDING", (0, 1), (-1, 1), 2)]))
            box = Table([[inner]], colWidths=[w], style=TableStyle([
                ("BOX", (0, 0), (-1, -1), 0.7, LINE), ("ROUNDEDCORNERS", [8, 8, 8, 8]),
                ("LEFTPADDING", (0, 0), (-1, -1), 12), ("RIGHTPADDING", (0, 0), (-1, -1), 12),
                ("TOPPADDING", (0, 0), (-1, -1), 11), ("BOTTOMPADDING", (0, 0), (-1, -1), 12),
                ("VALIGN", (0, 0), (-1, -1), "TOP")]))
            cells.append(box)
            widths.append(w)
            if n < len(items) - 1:
                cells.append("")
                widths.append(gap)
        return Table([cells], colWidths=widths, style=TableStyle([
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
            ("VALIGN", (0, 0), (-1, -1), "TOP")]))

    def table(self, header: list[str], rows: list[list], widths: list[float]) -> Table:
        data = [[_p(_e(h).upper(), self.s["th"]) for h in header]] + rows
        return Table(data, colWidths=widths, repeatRows=1, style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 10),
            ("TOPPADDING", (0, 0), (-1, -1), 3.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 3.5),
            ("TOPPADDING", (0, 0), (-1, 0), 0), ("BOTTOMPADDING", (0, 0), (-1, 0), 5),
            ("LINEBELOW", (0, 0), (-1, 0), 0.6, LINE),
            ("LINEBELOW", (0, 1), (-1, -2), 0.5, DIVIDER),
        ]))

    def pill(self, outcome: str, label: str | None = None) -> Pill:
        default, colour, fill = OUTCOMES.get(outcome, (outcome.title(), NEUTRAL, NEUTRAL_SOFT))
        return Pill(label or default, colour, fill)

    # -- sections

    def cover(self) -> list:
        d, r = self.device, self.result
        meta = [d.get("model"), f"S/N {_e(d['serial'])}" if d.get("serial") else None]
        if d.get("panorama"):
            meta.append(f"Managed by Panorama {_e(d['panorama'])}")
        if d.get("ha_state"):
            meta.append(f"HA {_e(d['ha_state'])}")
        story = [Spacer(1, 64), AccentRule(), Spacer(1, 14), _p(_e(self.title).upper(), self.s["eyebrow"]),
                 Spacer(1, 8), _p(_e(self.name), self.s["title"])]
        by = self.data.get("prepared_by")
        if self.data.get("client"):
            prepared = f"Prepared for {_e(self.data['client'])}" + (f" by {_e(by)}" if by else "")
            story += [Spacer(1, 4), _p(prepared, self.s["for"])]
        elif by:
            story += [Spacer(1, 4), _p(f"Prepared by {_e(by)}", self.s["for"])]
        if any(meta):
            story += [Spacer(1, 6), _p("  ·  ".join(_e(m) if not str(m).startswith(("S/N", "Managed")) else m
                                                      for m in meta if m), self.s["meta"])]

        kind, headline, sentence = self.verdict()
        colour = {"ok": GOOD_MARK, "warn": HexColor("#d9962f"), "bad": BAD}[kind]
        verdict = Table([[StatusMark(kind, colour, 20), _p(headline, self.s["headline"])],
                         ["", _p(sentence, self.s["lede"])]],
                        colWidths=[30, CONTENT_W - 30], style=TableStyle([
                            ("VALIGN", (0, 0), (-1, -1), "TOP"),
                            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0),
                            ("TOPPADDING", (1, 0), (1, 0), 1), ("BOTTOMPADDING", (0, 0), (-1, 0), 5)]))
        story += [Spacer(1, 40), verdict, Spacer(1, 26), self.tiles(self.tile_items())]
        story += self.timeline()
        return story

    def tile_items(self) -> list[tuple[str, str, str]]:
        r, job = self.result, self.job
        options = job.get("options") or {}
        target = options.get("target_version") or r.get("target_version")
        took = (_parse(job.get("finished_at")) - _parse(job.get("started_at") or job.get("created_at"))).total_seconds() \
            if job.get("finished_at") else 0
        items = []
        if self.kind == "readiness":
            counts = r.get("counts") or {}
            items.append(("PAN-OS", _e(self.device.get("sw_version") or "-"), "running now"))
            if target:
                items.append(("Target", _e(target), "version checked against"))
            items.append(("Checks", f"{counts.get('pass', 0)} passed", _e(_readiness_sentence(counts))))
            items.append(("Blocking issues", str(counts.get("fail", 0) + counts.get("error", 0)),
                          "must be fixed first" if counts.get("fail") or counts.get("error") else "none found"))
            return items
        frm, to = r.get("from_version"), r.get("to_version")
        if self.dry_run:
            items.append(("PAN-OS", _e(frm or "-"), "running now"))
            items.append(("Target", _e(target), "image downloaded" if job.get("status") in ("passed", "warnings")
                          else "not downloaded"))
        else:
            upgraded = frm and to and frm != to
            items.append(("PAN-OS", _e(to or frm or "-"), f"upgraded from {_e(frm)}" if upgraded else "running now"))
            items.append(("Total time", _duration(took), f"{self.clock.time(job.get('started_at'))} to "
                                                         f"{self.clock.time(job.get('finished_at'), zone=True)}"))
        readiness = r.get("readiness") or {}
        counts = readiness.get("counts")
        if counts:
            blocking = counts.get("fail", 0) + counts.get("error", 0)
            short = [f"{counts.get('pass', 0)} passed"] + [_plural(counts[k], w) for k, w in
                                                          (("warn", "warning"), ("fail", "failure")) if counts.get(k)]
            items.append(("Readiness", "No blockers" if not blocking else _plural(blocking, "blocker"),
                          " · ".join(short)))
        comparison = r.get("comparison")
        if comparison and not self.dry_run:
            areas = comparison.get("areas") or []
            matched = sum(1 for a in areas if a.get("status") == "pass")
            items.append(("Before and after", f"{matched} of {len(areas)}", "areas matched"))
        elif self.dry_run:
            items.append(("Total time", _duration(took), f"{self.clock.time(job.get('started_at'))} to "
                                                         f"{self.clock.time(job.get('finished_at'), zone=True)}"))
        return items

    def timeline(self) -> list:
        r = self.result
        seconds = (r.get("final") or {}).get("stage_seconds") or {}
        started = r.get("stage_started") or {}
        names = DRY_RUN_STAGE_NAMES if self.dry_run else STAGE_NAMES
        stages = [(name, secs) for name, secs in sorted(seconds.items(), key=lambda kv: started.get(kv[0], 0))
                  if name in names and secs is not None]
        if not stages:
            return []
        story = self.section("Timeline")
        story += [TimelineBar(stages, CONTENT_W), Spacer(1, 10)]
        rows = []
        failed = self.job.get("status") not in ("passed", "warnings")
        for n, (name, secs) in enumerate(stages):
            note = ""
            if failed and n == len(stages) - 1:
                note = "Stopped here"
            elif name == "reboot":
                note = "Firewall offline while it restarts" if self.device.get("type") != "panorama" \
                    else "Panorama offline while it restarts"
            elif name == "install" and "reboot" in seconds:
                note = f"PAN-OS {_e(r.get('to_version') or r.get('target_version'))} installed"
            rows.append([Swatch(STAGE_COLOURS[n % len(STAGE_COLOURS)]), _p(_e(names[name]), self.s["cell"]),
                         _p(_e(note), self.s["cell_muted"]), _p(self.clock.time(started.get(name)), self.s["cell_muted"]),
                         _p(f"<b>{_duration(secs)}</b>", _style(9, 400, INK, 12, alignment=TA_RIGHT))])
        story.append(Table(rows, colWidths=[16, 150, CONTENT_W - 16 - 150 - 70 - 60, 70, 60], style=TableStyle([
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
            ("TOPPADDING", (0, 0), (-1, -1), 4.5), ("BOTTOMPADDING", (0, 0), (-1, -1), 4.5),
            ("LINEBELOW", (0, 0), (-1, -2), 0.5, DIVIDER)])))
        return story

    def comparison(self) -> list:
        comparison = self.result.get("comparison")
        if not comparison or self.dry_run:
            return []
        verdict = comparison.get("verdict")
        story = self.section("Before and after the upgrade", self.pill("fail" if verdict == "fail" else "pass"))
        story += [_p("The firewall's state was captured before the install and again after the reboot, then "
                     "compared area by area. A missing route, peer or tunnel, or an interface that went down, "
                     "counts as a failure.", self.s["body"]), Spacer(1, 10)]
        rows = []
        for area in comparison.get("areas") or []:
            details = []
            for key, title in (("missing", "Missing"), ("degraded", "No longer healthy"), ("changed", "Changed"),
                               ("added", "New")):
                items = area.get(key) or []
                if items:
                    shown = ", ".join(_e(i) for i in items[:8]) + (f" and {len(items) - 8} more" if len(items) > 8 else "")
                    details.append(f"<b>{title}:</b> {shown}")
            summary = _e(area.get("summary"))
            if details:
                summary += "<br/>" + "<br/>".join(details)
            rows.append([_p(_e(area.get("label")), self.s["cell"]), _p(summary, self.s["cell_muted"]),
                         self.pill(area.get("status", "info"))])
        story.append(self.table(["Area", "Before and after", "Result"], rows, [190, CONTENT_W - 190 - 60, 60]))
        return story

    def readiness(self) -> list:
        r = self.result if self.kind == "readiness" else self.result.get("readiness")
        if not r or not r.get("checks"):
            return []
        counts = r.get("counts") or {}
        blocking = counts.get("fail", 0) + counts.get("error", 0)
        title = "Readiness checks" if self.kind == "readiness" else "Readiness checks before the upgrade"
        if blocking:
            pill = self.pill("fail", _plural(blocking, "blocker"))
        elif counts.get("warn"):
            pill = self.pill("warn", _plural(counts["warn"], "warning"))
        else:
            pill = self.pill("pass", "Passed")
        story = self.section(title, pill)
        lead = f"{_readiness_sentence(counts)}. "
        if self.kind == "readiness":
            lead += "Nothing blocks an upgrade." if not blocking else \
                f"{_plural(blocking, 'blocking issue')} must be fixed before upgrading."
        else:
            lead += "Nothing blocked the upgrade." if not blocking else \
                f"{_plural(blocking, 'blocking issue')} were found."
        story += [_p(lead, self.s["body"]), Spacer(1, 10)]
        # Passed checks as a quiet two-column list; anything else in a table with its notes
        passed = [c for c in r["checks"] if c.get("outcome") == "pass"]
        others = [c for c in r["checks"] if c.get("outcome") != "pass"]
        if passed:
            col = (CONTENT_W - 16) / 2
            half = (len(passed) + 1) // 2

            def item(check):
                return Table([[StatusMark("ok", GOOD_MARK, 9), _p(_e(check.get("label")), self.s["cell"])]],
                             colWidths=[16, col - 16], style=TableStyle([
                                 ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                                 ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                                 ("TOPPADDING", (0, 0), (-1, -1), 0), ("BOTTOMPADDING", (0, 0), (-1, -1), 0)]))
            rows = [[item(passed[i]), "", item(passed[i + half]) if i + half < len(passed) else ""]
                    for i in range(half)]
            story.append(Table(rows, colWidths=[col, 16, col], style=TableStyle([
                ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
                ("LEFTPADDING", (0, 0), (-1, -1), 0), ("RIGHTPADDING", (0, 0), (-1, -1), 0),
                ("TOPPADDING", (0, 0), (-1, -1), 3), ("BOTTOMPADDING", (0, 0), (-1, -1), 3)])))
        if others:
            rows = [[_p(_e(c.get("label")), self.s["cell"]), _p(_e(c.get("reason")), self.s["cell_muted"]),
                     self.pill(c.get("outcome", "skipped"))] for c in others]
            story += [Spacer(1, 10), self.table(["Needs a look", "Notes", "Result"], rows,
                                                [190, CONTENT_W - 190 - 60, 60])]
        return story

    def notes(self) -> list:
        r = self.result
        lines = []
        backups = [f.split("/")[-2] for f in r.get("files") or [] if f.startswith("assurance/configurations/")]
        if self.kind == "upgrade" and "pre" in backups and "post" in backups:
            lines.append("Configuration backups were saved before and after the upgrade and are available if "
                         "needed for any recovery or rollback.")
        elif self.kind == "upgrade" and "pre" in backups:
            lines.append(f"A configuration backup was saved {'during the dry run' if self.dry_run else 'before the upgrade'}"
                         " and is available if needed for any recovery or rollback.")
        if self.kind == "upgrade" and not self.dry_run:
            lines.append("The comparison covers the areas listed above. Application-level testing, such as "
                         "confirming traffic to key services, is outside its scope.")
        if not lines:
            return []
        story = self.section("Notes")
        for line in lines:
            story += [_p(line, self.s["small"]), Spacer(1, 4)]
        return [KeepTogether(story)]

    def build(self) -> bytes:
        buffer = BytesIO()
        doc = BaseDocTemplate(buffer, pagesize=LETTER, title=f"{self.title}: {self.name}",
                              author=self.brand["company"], subject=self.data.get("client") or "",
                              creator=self.brand["company"], leftMargin=MARGIN, rightMargin=MARGIN)
        first = Frame(MARGIN, 84, CONTENT_W, PAGE_H - MARGIN - 84 - 30, id="first",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        later = Frame(MARGIN, 54, CONTENT_W, PAGE_H - 60 - 54 - 6, id="later",
                      leftPadding=0, rightPadding=0, topPadding=0, bottomPadding=0)
        doc.addPageTemplates([PageTemplate("first", [first], onPage=self.first_page),
                              PageTemplate("later", [later], onPage=self.later_page)])
        story = self.cover() + [NextPageTemplate("later"), PageBreak()]
        details = self.comparison() + self.readiness() + self.notes()
        if details and isinstance(details[0], Spacer):
            details[0] = Spacer(1, 0)  # no gap above the first section on a page
        story += details
        doc.build(story, canvasmaker=_NumberedCanvas)
        return buffer.getvalue()


class _NumberedCanvas(pdfcanvas.Canvas):
    """Adds "Page N of M" once the page count is known."""

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        self._pages = []

    def showPage(self):
        self._pages.append(dict(self.__dict__))
        self._startPage()

    def save(self):
        total = len(self._pages)
        for number, state in enumerate(self._pages, start=1):
            self.__dict__.update(state)
            self.setFont("Brand-400", 8 if number == 1 else 7.5)
            self.setFillColor(MUTED)
            self.drawRightString(PAGE_W - MARGIN, 44 if number == 1 else 34, f"Page {number} of {total}")
            super().showPage()
        super().save()


def build_pdf(data: dict, tz_name: str = "UTC", brand: str = DEFAULT_BRAND,
              generated: datetime | None = None) -> bytes:
    """The PDF report for a finished job, from its report data (see main.report_data)."""
    return _Report(data, tz_name, load_brand(brand), generated).build()
