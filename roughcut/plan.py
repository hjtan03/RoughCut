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
import math
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, TypeGuard, overload

from .config import MAX_SIZE, MIN_SIZE
from .frames import Frame
from .frames import parse as parse_frame

SCHEMA = "roughcut.plan/1"


class PlanError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class Anchor:
    clip: str | None = None
    t: float | None = None  # source seconds in `clip`
    item: int | None = None  # 1-based item number
    offset: float = 0.0  # seconds after the item's start (or after the clip anchor)
    tl: float | None = None  # absolute timeline seconds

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
    tighten: bool | None = None  # None = auto (on when the range has speech)
    punch: str | float = "auto"  # "auto" | "none" | scale
    volume_db: float | None = None  # None = unchanged; -96 = mute
    review: str = ""
    allow_repeat: bool = False
    section: str = ""
    snap: bool = True
    vo: tuple[int, ...] = ()  # the voiceover lines this picture plays under; the build sizes it to them
    room: tuple[float, float] | None = None  # source seconds it may grow into; None = its camera shot
    frame: Frame | None = None  # shown small on black, behind bars, or with blurred sides


@dataclass
class BlackItem:
    number: int
    dur: float
    why: str = ""
    section: str = ""


@dataclass
class CardItem:
    """A short text card on black: a sentence the edit needs and nobody says."""

    number: int
    text: str
    dur: float
    why: str = ""
    section: str = ""
    style: str | dict[str, Any] = "card"


CARD_MAX_WORDS = 12  # more than this is not read in passing


def card_seconds(text: str) -> float:
    """How long a card stays up when the plan does not say: time to read it once, unhurried."""
    return round(min(6.0, max(1.8, 1.0 + 0.3 * len(text.split()))), 2)


@dataclass
class Label:
    number: int
    text: str
    at: Anchor
    dur: float = 2.5
    style: str | dict[str, Any] = "place"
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
    gain_set: bool = True  # False = the plan gave no gain_db, so the build picks the level


VOICE_USES = ("voice", "card", "skip")


@dataclass
class LineOptions:
    """What the plan says about one line of script.md beyond its words."""

    line: int
    tone: str = ""  # how to read it; shown on the recording page
    use: str = "voice"  # voice | card (shown as text instead) | skip (left out, the gap closes)
    card: str = ""  # the short text for use = "card"
    gap: float | None = None  # pause after the line; None = the workspace setting


@dataclass
class Plan:
    items: list[ClipItem | BlackItem | CardItem]
    title: str = "RoughCut"
    fps: str | None = None
    width: int | None = None
    height: int | None = None
    labels: list[Label] = field(default_factory=list)
    markers: list[Marker] = field(default_factory=list)
    music: list[Music] = field(default_factory=list)
    captions: str = "none"  # "spoken" | "none"
    caption_lines: list[tuple[Anchor, str, float]] = field(default_factory=list)
    voiceover: dict[int, LineOptions] = field(default_factory=dict)
    notes: str = ""
    raw: dict[str, Any] = field(default_factory=dict)

    @property
    def voice_lines(self) -> list[int]:
        """Every voiceover line some item puts a picture under, in the order of the edit."""
        out: list[int] = []
        for it in self.items:
            if isinstance(it, ClipItem):
                out += [n for n in it.vo if n not in out]
        return out

    @classmethod
    def load(cls, path: Path) -> Plan:
        try:
            data = json.loads(path.read_text())
        except json.JSONDecodeError as e:
            raise PlanError([f"{path.name} is not valid JSON: {e}"]) from e
        return cls.from_dict(data)

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> Plan:
        """Parse and check a plan. Whatever the JSON holds, the only way out is a Plan or a PlanError
        that names each problem: a `null`, a quoted number or a list where an object belongs must never
        surface later as a traceback. `null` on an optional key means "not set"."""
        errs: list[str] = []
        if not isinstance(d, dict):
            raise PlanError(["plan must be a JSON object"])
        known = {
            "schema",
            "title",
            "timeline",
            "items",
            "labels",
            "markers",
            "music",
            "captions",
            "notes",
            "rejected",
            "storyboard",
            "style",
            "voiceover",
        }
        for k in sorted(set(d) - known):
            errs.append(f"unknown top-level key {k!r} (allowed: {', '.join(sorted(known))})")
        if d.get("schema", SCHEMA) != SCHEMA:
            errs.append(f"schema must be {SCHEMA!r}")
        items_raw = d.get("items")
        if not isinstance(items_raw, list) or not items_raw:
            errs.append("items: must be a non-empty list")
            items_raw = []
        items: list[ClipItem | BlackItem | CardItem] = []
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
                items.append(
                    BlackItem(
                        number=n,
                        dur=dur or 0.0,
                        why=_text(it, "why", where, errs),
                        section=_text(it, "section", where, errs),
                    )
                )
                continue
            if "card" in it:
                _extra(it, {"card", "dur", "why", "section", "style"}, where, errs)
                text = _text(it, "card", where, errs)
                if not text.strip():
                    errs.append(f"{where}.card: the text of the card")
                dur = _opt_num(it, "dur", card_seconds(text), where, errs)
                if not 0 < dur <= 30:
                    errs.append(f"{where}.dur: must be between 0 and 30 s")
                style = it.get("style")
                if style is None:
                    style = "card"
                elif not isinstance(style, (str, dict)):
                    errs.append(f"{where}.style: a preset name or an object")
                    style = "card"
                items.append(
                    CardItem(
                        number=n,
                        text=text,
                        dur=dur,
                        why=_text(it, "why", where, errs),
                        section=_text(it, "section", where, errs),
                        style=style,
                    )
                )
                continue
            _extra(
                it,
                {
                    "clip",
                    "in",
                    "out",
                    "why",
                    "tighten",
                    "punch",
                    "volume_db",
                    "review",
                    "allow_repeat",
                    "section",
                    "snap",
                    "vo",
                    "room",
                    "frame",
                },
                where,
                errs,
            )
            frame = parse_frame(it.get("frame"), f"{where}.frame", errs)
            if frame and frame.kind != "bars" and _is_number(it.get("punch")):
                errs.append(f"{where}: punch and frame {frame.kind} both set the picture's size. Leave one out")
            clip = it.get("clip")
            if not isinstance(clip, str) or not clip:
                errs.append(f'{where}.clip: required (a clip id like "C003")')
                clip = ""
            tin = _num(it.get("in"), f"{where}.in", errs)
            tout = _num(it.get("out"), f"{where}.out", errs)
            if tin is not None and tout is not None and tout <= tin:
                errs.append(f"{where}: out ({tout}) must be after in ({tin})")
            punch = it.get("punch")
            if punch is None:
                punch = "auto"
            elif not (
                (isinstance(punch, str) and punch in ("auto", "none")) or (_is_number(punch) and 1.0 <= punch <= 2.0)
            ):
                errs.append(f'{where}.punch: "auto", "none" or a scale between 1.0 and 2.0')
                punch = "auto"
            vol = it.get("volume_db")
            if isinstance(vol, str) and vol == "mute":
                vol = -96.0
            elif vol is not None and not _is_number(vol):
                errs.append(f'{where}.volume_db: a number of dB or "mute"')
                vol = None
            items.append(
                ClipItem(
                    number=n,
                    clip=clip,
                    tin=tin or 0.0,
                    tout=tout or 0.0,
                    why=_text(it, "why", where, errs),
                    tighten=_flag(it, "tighten", None, where, errs),
                    punch=punch,
                    volume_db=float(vol) if vol is not None else None,
                    review=_text(it, "review", where, errs),
                    allow_repeat=_flag(it, "allow_repeat", False, where, errs),
                    section=_text(it, "section", where, errs),
                    snap=_flag(it, "snap", True, where, errs),
                    vo=_line_numbers(it.get("vo"), f"{where}.vo", errs),
                    room=_room(it.get("room"), tin, tout, where, errs),
                    frame=frame,
                )
            )

        labels = []
        for n, lb in enumerate(_list(d, "labels", errs), start=1):
            where = f"labels[{n}]"
            if not isinstance(lb, dict):
                errs.append(f"{where}: must be an object")
                continue
            _extra(lb, {"text", "at", "dur", "style", "chapter"}, where, errs)
            if isinstance(lb.get("text"), list):  # one entry per line: ["豚骨ラーメン", "Tonkotsu ramen", "¥980"]
                if all(isinstance(x, str) for x in lb["text"]):
                    lb = {**lb, "text": "\n".join(x.strip() for x in lb["text"] if x.strip())}
                else:
                    errs.append(f"{where}.text: a list of lines must hold only text")
                    lb = {**lb, "text": ""}
            text = _text(lb, "text", where, errs)
            if not text.strip():
                errs.append(f"{where}.text: required")
            at = _anchor(lb.get("at"), f"{where}.at", errs)
            dur = _opt_num(lb, "dur", 2.5, where, errs)
            if dur <= 0:
                errs.append(f"{where}.dur: must be more than 0 s")
            style = lb.get("style")
            if style is None:
                style = "place"
            elif not isinstance(style, (str, dict)):
                errs.append(f"{where}.style: a preset name or an object")
                style = "place"
            chapter = _flag(lb, "chapter", False, where, errs)
            if at:
                labels.append(Label(number=n, text=text, at=at, dur=dur, style=style, chapter=chapter))

        markers = []
        for n, mk in enumerate(_list(d, "markers", errs), start=1):
            where = f"markers[{n}]"
            if not isinstance(mk, dict):
                errs.append(f"{where}: must be an object")
                continue
            at = _anchor(mk.get("at"), f"{where}.at", errs)
            note = _text(mk, "note", where, errs)
            if at:
                markers.append(Marker(number=n, at=at, note=note))

        music = []
        for n, mu in enumerate(_list(d, "music", errs), start=1):
            where = f"music[{n}]"
            if not isinstance(mu, dict):
                errs.append(f"{where}: must be an object")
                continue
            _extra(mu, {"file", "from", "to", "gain_db", "file_in"}, where, errs)
            start = _anchor(mu["from"] if mu.get("from") is not None else {"item": 1}, f"{where}.from", errs)
            end = _anchor(mu["to"], f"{where}.to", errs) if mu.get("to") is not None else None
            file = mu.get("file")
            if not isinstance(file, str) or not file:
                errs.append(f"{where}.file: required (a file name or path)")
                file = ""
            gain = _opt_num(mu, "gain_db", -18.0, where, errs, "a number of dB")
            file_in = _opt_num(mu, "file_in", 0.0, where, errs)
            if file_in < 0:
                errs.append(f"{where}.file_in: seconds >= 0")
            if start:
                music.append(
                    Music(
                        number=n,
                        file=file,
                        start=start,
                        end=end,
                        gain_db=gain,
                        file_in=file_in,
                        gain_set=mu.get("gain_db") is not None,
                    )
                )

        voiceover: dict[int, LineOptions] = {}
        for n, vo in enumerate(_list(d, "voiceover", errs), start=1):
            where = f"voiceover[{n}]"
            if not isinstance(vo, dict):
                errs.append(f"{where}: must be an object")
                continue
            _extra(vo, {"line", "tone", "use", "card", "gap"}, where, errs)
            line = vo.get("line")
            if not (_is_number(line) and line == int(line) and line >= 1):
                errs.append(f"{where}.line: the number of a line in script.md")
                continue
            if int(line) in voiceover:
                errs.append(f"{where}.line: line {int(line)} is listed twice")
            use = vo.get("use")
            if use is None:
                use = "voice"
            elif use not in VOICE_USES:
                errs.append(f"{where}.use: one of {', '.join(VOICE_USES)}")
                use = "voice"
            card = _text(vo, "card", where, errs)
            if use == "card" and not card.strip():
                errs.append(f'{where}.card: the short text to show in place of the line (with "use": "card")')
            gap = vo.get("gap")
            if gap is not None and not (_is_number(gap) and 0 <= gap <= 30):
                errs.append(f"{where}.gap: seconds of pause after the line, 0 to 30")
                gap = None
            voiceover[int(line)] = LineOptions(
                line=int(line),
                tone=_text(vo, "tone", where, errs),
                use=use,
                card=card,
                gap=float(gap) if gap is not None else None,
            )

        captions = d.get("captions")
        if captions is None:
            captions = "none"
        lines: list[tuple[Anchor, str, float]] = []
        if isinstance(captions, list):
            for n, c in enumerate(captions, start=1):
                where = f"captions[{n}]"
                if not isinstance(c, dict):
                    errs.append(f"{where}: must be an object")
                    continue
                at = _anchor(c.get("at"), f"{where}.at", errs)
                text = _text(c, "text", where, errs)
                dur = _opt_num(c, "dur", 2.0, where, errs)
                if dur <= 0:
                    errs.append(f"{where}.dur: must be more than 0 s")
                if at:
                    lines.append((at, text, dur))
            captions = "custom"
        elif not (isinstance(captions, str) and captions in ("spoken", "none")):
            errs.append('captions: "spoken", "none", or a list of {"text","at","dur"}')
            captions = "none"

        tl = d.get("timeline")
        if tl is None:
            tl = {}
        elif not isinstance(tl, dict):
            errs.append('timeline: an object like {"fps": "29.97", "width": 1920, "height": 1080}')
            tl = {}
        _extra(tl, {"fps", "width", "height"}, "timeline", errs)
        fps = tl.get("fps")
        if fps is not None and not (_is_number(fps) and fps > 0) and not (isinstance(fps, str) and fps):
            errs.append('timeline.fps: a frame rate such as "29.97" or 30')
            fps = None
        size = {}
        for key in ("width", "height"):
            v = tl.get(key)
            if v is not None and not (_is_number(v) and v == int(v) and MIN_SIZE <= v <= MAX_SIZE):
                errs.append(f"timeline.{key}: a whole number of pixels from {MIN_SIZE} to {MAX_SIZE}")
                v = None
            size[key] = int(v) if v is not None else None
        title = _text(d, "title", "plan", errs) or "RoughCut"
        notes = _text(d, "notes", "plan", errs)
        if errs:
            raise PlanError(errs)
        return cls(
            items=items,
            title=title,
            fps=str(fps) if fps is not None else None,
            width=size["width"],
            height=size["height"],
            labels=labels,
            markers=markers,
            music=music,
            captions=captions,
            caption_lines=lines,
            voiceover=voiceover,
            notes=notes,
            raw=d,
        )


def _is_number(v: Any) -> TypeGuard[int | float]:
    """A real, finite JSON number. `true` is not a number, and neither are NaN and Infinity (which
    Python's JSON reader accepts)."""
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _num(v: Any, where: str, errs: list[str], what: str = "a number of seconds") -> float | None:
    if not _is_number(v):
        errs.append(f"{where}: must be {what}")
        return None
    return float(v)


def _opt_num(
    obj: dict[str, Any], key: str, default: float, where: str, errs: list[str], what: str = "a number of seconds"
) -> float:
    """An optional number: missing or null gives the default, anything else must be a number."""
    v = obj.get(key)
    if v is None:
        return default
    n = _num(v, f"{where}.{key}", errs, what)
    return default if n is None else n


def _text(obj: dict[str, Any], key: str, where: str, errs: list[str]) -> str:
    """An optional text value: missing or null is "", numbers are written out, other types are errors
    (so `null` never turns into the word "None" on a label or a review marker)."""
    v = obj.get(key)
    if v is None:
        return ""
    if isinstance(v, str):
        return v.encode("utf-8", "replace").decode()  # JSON can hold half a surrogate pair; no file can
    if _is_number(v):
        return str(v)
    errs.append(f"{where}.{key}: must be text")
    return ""


@overload
def _flag(obj: dict[str, Any], key: str, default: bool, where: str, errs: list[str]) -> bool: ...
@overload
def _flag(obj: dict[str, Any], key: str, default: None, where: str, errs: list[str]) -> bool | None: ...
def _flag(obj: dict[str, Any], key: str, default: bool | None, where: str, errs: list[str]) -> bool | None:
    """An optional true/false: missing or null gives the default. `"false"` in quotes is an error,
    not a yes."""
    v = obj.get(key)
    if v is None:
        return default
    if not isinstance(v, bool):
        errs.append(f"{where}.{key}: true or false")
        return default
    return v


def _list(d: dict[str, Any], key: str, errs: list[str]) -> list[Any]:
    v = d.get(key)
    if v is None:
        return []
    if not isinstance(v, list):
        errs.append(f"{key}: must be a list")
        return []
    return v


def _extra(obj: dict[str, Any], allowed: set[str], where: str, errs: list[str]) -> None:
    for k in sorted(set(obj) - allowed, key=str):
        errs.append(f"{where}: unknown key {k!r} (allowed: {', '.join(sorted(allowed))})")


def _line_numbers(v: Any, where: str, errs: list[str]) -> tuple[int, ...]:
    """`"vo": 3` or `"vo": [3, 4]`: script line numbers, each once."""
    if v is None:
        return ()
    numbers = v if isinstance(v, list) else [v]
    if not numbers or not all(_is_number(n) and n == int(n) and n >= 1 for n in numbers):
        errs.append(f"{where}: a line number of script.md, or a list of them like [3, 4]")
        return ()
    out = tuple(int(n) for n in numbers)
    if len(set(out)) != len(out):
        errs.append(f"{where}: a line is listed twice")
        return ()
    return out


def _room(v: Any, tin: float | None, tout: float | None, where: str, errs: list[str]) -> tuple[float, float] | None:
    """`"room": [from, to]`: the stretch of the clip a picture under a voiceover line may grow into."""
    if v is None:
        return None
    if not (isinstance(v, list) and len(v) == 2 and all(_is_number(x) for x in v) and 0 <= v[0] < v[1]):
        errs.append(f"{where}.room: [from, to] in source seconds, from before to")
        return None
    if tin is not None and tout is not None and not (v[0] <= tin and tout <= v[1]):
        errs.append(f"{where}.room: [{v[0]:g}, {v[1]:g}] must contain the item's own in and out")
        return None
    return (float(v[0]), float(v[1]))


def _anchor(v: Any, where: str, errs: list[str]) -> Anchor | None:
    if not isinstance(v, dict):
        errs.append(f'{where}: an object like {{"clip": "C003", "t": 12.5}}, {{"item": 4}} or {{"tl": 30.0}}')
        return None
    before = len(errs)
    _extra(v, {"clip", "t", "item", "offset", "tl"}, where, errs)
    offset = _opt_num(v, "offset", 0.0, where, errs)
    clip, t, item, tl = v.get("clip"), v.get("t"), v.get("item"), v.get("tl")
    if tl is not None:
        if not _is_number(tl) or tl < 0:
            errs.append(f"{where}.tl: seconds >= 0")
    elif clip is not None:
        if not isinstance(clip, str) or not clip:
            errs.append(f'{where}.clip: a clip id like "C003"')
        if not _is_number(t) or t < 0:
            errs.append(f"{where}.t: source seconds are required with clip")
        if item is not None and not (_is_number(item) and item == int(item) and item >= 1):
            errs.append(f"{where}.item: an item number (1-based)")
    elif item is not None:
        if not (_is_number(item) and item == int(item) and item >= 1):
            errs.append(f"{where}.item: an item number (1-based)")
    else:
        errs.append(f"{where}: needs clip+t, item, or tl")
    if len(errs) > before:
        return None
    return Anchor(
        clip=clip if tl is None else None,
        t=float(t) if (tl is None and clip is not None and t is not None) else None,
        item=int(item) if (tl is None and item is not None) else None,
        offset=offset,
        tl=float(tl) if tl is not None else None,
    )
