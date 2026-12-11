"""plan.json: the edit, as data.

Claude (or `roughcut draft`) writes the plan; `roughcut build` turns it into
a Resolve timeline. The plan only says *what* to use and *why*; the build
engine handles frame accuracy, snapping cuts to quiet frames, removing pauses,
not crossing camera cuts, punch-ins, and anchoring text to the words it belongs to.

Items, labels and markers are numbered from 1 in messages and anchors
(`{"item": 3}` is the third item), matching the report.
"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

SCHEMA = "roughcut.plan/1"


class PlanError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class Anchor:
    clip: str | None = None
    t: float | None = None       # source seconds in `clip`
    item: int | None = None      # 1-based item number
    offset: float = 0.0          # seconds after the item's start (or after the clip anchor)
    tl: float | None = None      # absolute timeline seconds

    def describe(self) -> str:
        if self.tl is not None:
            return f"timeline {self.tl:.2f}s"
        if self.clip is not None:
            s = f"{self.clip} @ {self.t:.2f}s"
            if self.item is not None:
                s += f" (item {self.item})"
            return s
        return f"item {self.item} + {self.offset:.2f}s"


@dataclass
class ClipItem:
    number: int
    clip: str
    tin: float
    tout: float
    why: str = ""
    tighten: bool | None = None          # None = auto (on when the range has speech)
    punch: str | float = "auto"          # "auto" | "none" | scale
    volume_db: float | None = None       # None = unchanged; -96 = mute
    review: str = ""
    allow_repeat: bool = False
    section: str = ""
    snap: bool = True


@dataclass
class BlackItem:
    number: int
    dur: float
    why: str = ""
    section: str = ""


@dataclass
class Label:
    number: int
    text: str
    at: Anchor
    dur: float = 2.5
    style: str | dict = "place"
    chapter: bool = False


@dataclass
class Marker:
    number: int
    at: Anchor
    note: str


@dataclass
class Music:
    number: int
    file: str
    start: Anchor
    end: Anchor | None = None
    gain_db: float = -18.0
    file_in: float = 0.0


@dataclass
class Plan:
    items: list[ClipItem | BlackItem]
    title: str = "RoughCut"
    fps: str | None = None
    width: int | None = None
    height: int | None = None
    labels: list[Label] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    music: list[Music] = field(default_factory=list)
    captions: str = "none"               # "spoken" | "none"
    caption_lines: list[tuple[Anchor, str, float]] = field(default_factory=list)
    notes: str = ""
    raw: dict = field(default_factory=dict)

    @classmethod
    def load(cls, path: Path) -> "Plan":
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as e:
            raise PlanError([f"{path.name} is not valid JSON: {e}"])
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> "Plan":
        errs: list[str] = []
        if not isinstance(d, dict):
            raise PlanError(["plan must be a JSON object"])
        known = {"schema", "title", "timeline", "items", "labels", "markers", "music", "captions", "notes",
                 "rejected", "storyboard", "style"}
        for k in sorted(set(d) - known):
            errs.append(f"unknown top-level key {k!r} (allowed: {', '.join(sorted(known))})")
        if d.get("schema", SCHEMA) != SCHEMA:
            errs.append(f"schema must be {SCHEMA!r}")
        items_raw = d.get("items")
        if not isinstance(items_raw, list) or not items_raw:
            errs.append("items: must be a non-empty list")
            items_raw = []
        items: list[ClipItem | BlackItem] = []
        for n, it in enumerate(items_raw, start=1):
            where = f"items[{n}]"
            if not isinstance(it, dict):
                errs.append(f"{where}: must be an object")
                continue
            if "black" in it:
                dur = _num(it.get("black"), f"{where}.black", errs)
                if dur is not None and not 0 < dur <= 30:
                    errs.append(f"{where}.black: duration must be between 0 and 30 s")
                _extra(it, {"black", "why", "section"}, where, errs)
                items.append(BlackItem(number=n, dur=dur or 0.0, why=str(it.get("why", "")), section=str(it.get("section", ""))))
                continue
            _extra(it, {"clip", "in", "out", "why", "tighten", "punch", "volume_db", "review", "allow_repeat",
                        "section", "snap"}, where, errs)
            clip = it.get("clip")
            if not isinstance(clip, str) or not clip:
                errs.append(f"{where}.clip: required (a clip id like \"C003\")")
            tin = _num(it.get("in"), f"{where}.in", errs)
            tout = _num(it.get("out"), f"{where}.out", errs)
            if tin is not None and tout is not None and tout <= tin:
                errs.append(f"{where}: out ({tout}) must be after in ({tin})")
            punch = it.get("punch", "auto")
            if not (punch in ("auto", "none") or (isinstance(punch, (int, float)) and 1.0 <= punch <= 2.0)):
                errs.append(f"{where}.punch: \"auto\", \"none\" or a scale between 1.0 and 2.0")
            vol = it.get("volume_db")
            if vol == "mute":
                vol = -96.0
            elif vol is not None and not isinstance(vol, (int, float)):
                errs.append(f"{where}.volume_db: a number of dB or \"mute\"")
                vol = None
            tighten = it.get("tighten")
            if tighten is not None and not isinstance(tighten, bool):
                errs.append(f"{where}.tighten: true or false")
                tighten = None
            items.append(ClipItem(
                number=n, clip=str(clip or ""), tin=tin or 0.0, tout=tout or 0.0, why=str(it.get("why", "")),
                tighten=tighten, punch=punch, volume_db=float(vol) if vol is not None else None,
                review=str(it.get("review", "")), allow_repeat=bool(it.get("allow_repeat", False)),
                section=str(it.get("section", "")), snap=bool(it.get("snap", True)),
            ))

        labels = []
        for n, lb in enumerate(d.get("labels", []) or [], start=1):
            where = f"labels[{n}]"
            if not isinstance(lb, dict):
                errs.append(f"{where}: must be an object")
                continue
            _extra(lb, {"text", "at", "dur", "style", "chapter"}, where, errs)
            if not str(lb.get("text", "")).strip():
                errs.append(f"{where}.text: required")
            at = _anchor(lb.get("at"), f"{where}.at", errs)
            dur = _num(lb.get("dur", 2.5), f"{where}.dur", errs) or 2.5
            style = lb.get("style", "place")
            if not isinstance(style, (str, dict)):
                errs.append(f"{where}.style: a preset name or an object")
                style = "place"
            if at:
                labels.append(Label(number=n, text=str(lb.get("text", "")), at=at, dur=dur, style=style,
                                    chapter=bool(lb.get("chapter", False))))

        markers = []
        for n, mk in enumerate(d.get("markers", []) or [], start=1):
            where = f"markers[{n}]"
            if not isinstance(mk, dict):
                errs.append(f"{where}: must be an object")
                continue
            at = _anchor(mk.get("at"), f"{where}.at", errs)
            if at:
                markers.append(Marker(number=n, at=at, note=str(mk.get("note", ""))))

        music = []
        for n, mu in enumerate(d.get("music", []) or [], start=1):
            where = f"music[{n}]"
            if not isinstance(mu, dict):
                errs.append(f"{where}: must be an object")
                continue
            _extra(mu, {"file", "from", "to", "gain_db", "file_in"}, where, errs)
            start = _anchor(mu.get("from", {"item": 1}), f"{where}.from", errs)
            end = _anchor(mu["to"], f"{where}.to", errs) if "to" in mu else None
            if not mu.get("file"):
                errs.append(f"{where}.file: required")
            if start:
                music.append(Music(number=n, file=str(mu.get("file", "")), start=start, end=end,
                                   gain_db=float(mu.get("gain_db", -18.0)), file_in=float(mu.get("file_in", 0.0))))

        captions = d.get("captions", "none")
        lines: list[tuple[Anchor, str, float]] = []
        if isinstance(captions, list):
            for n, c in enumerate(captions, start=1):
                at = _anchor(c.get("at") if isinstance(c, dict) else None, f"captions[{n}].at", errs)
                if at:
                    lines.append((at, str(c.get("text", "")), float(c.get("dur", 2.0))))
            captions = "custom"
        elif captions not in ("spoken", "none"):
            errs.append('captions: "spoken", "none", or a list of {"text","at","dur"}')
            captions = "none"

        tl = d.get("timeline", {}) or {}
        if errs:
            raise PlanError(errs)
        return cls(items=items, title=str(d.get("title", "RoughCut")), fps=str(tl["fps"]) if tl.get("fps") else None,
                   width=tl.get("width"), height=tl.get("height"), labels=labels, markers=markers, music=music,
                   captions=captions, caption_lines=lines, notes=str(d.get("notes", "")), raw=d)


def _num(v, where: str, errs: list[str]) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        errs.append(f"{where}: must be a number of seconds")
        return None
    return float(v)


def _extra(obj: dict, allowed: set[str], where: str, errs: list[str]) -> None:
    for k in sorted(set(obj) - allowed):
        errs.append(f"{where}: unknown key {k!r} (allowed: {', '.join(sorted(allowed))})")


def _anchor(v, where: str, errs: list[str]) -> Anchor | None:
    if not isinstance(v, dict):
        errs.append(f'{where}: an object like {{"clip": "C003", "t": 12.5}}, {{"item": 4}} or {{"tl": 30.0}}')
        return None
    a = Anchor(clip=v.get("clip"), t=v.get("t"), item=v.get("item"), offset=float(v.get("offset", 0.0)),
               tl=v.get("tl"))
    if a.tl is not None:
        if not isinstance(a.tl, (int, float)) or a.tl < 0:
            errs.append(f"{where}.tl: seconds >= 0")
            return None
        return a
    if a.clip is not None:
        if not isinstance(a.t, (int, float)):
            errs.append(f"{where}.t: source seconds are required with clip")
            return None
        return a
    if a.item is not None:
        if not isinstance(a.item, int) or a.item < 1:
            errs.append(f"{where}.item: an item number (1-based)")
            return None
        return a
    errs.append(f"{where}: needs clip+t, item, or tl")
    return None
