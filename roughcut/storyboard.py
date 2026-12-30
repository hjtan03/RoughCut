"""storyboard.json: the first pass over the footage, shared by both ways of editing.

The editor writes it once, after reading everything: the story, the one question the video answers,
and the beats in order. Each beat says what it is for, which clips it uses and what carries the story
there: talking on camera, a voiceover, text or music. A beat carried by voiceover also says what it
becomes in an edit without one, so changing the mode later needs no second look at the footage.

Nothing here decides a cut. plan.json does that; its items name their beat in `section`.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .project import Project
from .timebase import fmt_seconds

SCHEMA = "roughcut.storyboard/1"
MODES = ("voiceover", "no-voiceover")
CARRIERS = ("talk", "voiceover", "text", "music")
WITHOUT = ("talk", "text", "music", "drop")
WHAT = {
    "talk": "talking on camera",
    "voiceover": "voiceover",
    "text": "text on screen",
    "music": "music, no talking",
    "drop": "left out",
}


class StoryboardError(ValueError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


@dataclass
class Moment:
    clip: str
    tin: float | None = None  # None = the whole clip
    tout: float | None = None
    note: str = ""

    def describe(self) -> str:
        return self.clip if self.tin is None or self.tout is None else f"{self.clip} {self.tin:g}–{self.tout:g}"


@dataclass
class Beat:
    number: int
    id: str
    purpose: str
    carrier: str
    without_voiceover: str  # what carries it in an edit without voiceover; "drop" = the beat goes
    clips: list[Moment] = field(default_factory=list)
    note: str = ""
    only: str = ""  # the one mode this beat is in; "" = both

    def carried_by(self, mode: str | None) -> str:
        """What carries the beat in an edit of this mode; "drop" when the beat is not in it."""
        if self.only and mode and self.only != mode:
            return "drop"
        return self.without_voiceover if mode == "no-voiceover" else self.carrier


@dataclass
class Storyboard:
    story: str
    question: str
    beats: list[Beat]
    moments: list[Moment] = field(default_factory=list)
    assumptions: list[str] = field(default_factory=list)  # for both edits
    confirmed: list[str] = field(default_factory=list)  # what the user answered: theirs, not assumed
    assumptions_only: dict[str, list[str]] = field(default_factory=dict)  # mode -> for that edit alone

    def assumed(self, mode: str | None) -> list[str]:
        """The assumptions behind the edit in this mode. With no mode chosen: all of them, each of
        the one-mode ones saying which edit it is about."""
        if mode:
            return self.assumptions + self.assumptions_only.get(mode, [])
        return self.assumptions + [f"({m} edit) {a}" for m, some in self.assumptions_only.items() for a in some]

    target: float | None = None  # the length asked for, in seconds

    def beats_in(self, mode: str | None) -> list[Beat]:
        """The beats an edit in this mode has: without voiceover, the dropped ones are gone."""
        return [b for b in self.beats if b.carried_by(mode) != "drop"]


def path(proj: Project) -> Path:
    return proj.root / "storyboard.json"


def load(proj: Project) -> Storyboard | None:
    """The project's storyboard, None if there is none yet. StoryboardError names every problem."""
    f = path(proj)
    if not f.is_file():
        return None
    try:
        data = json.loads(f.read_text())
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise StoryboardError([f"{f.name} is not valid JSON: {e}"]) from e
    return from_dict(data, proj)


def _is_number(v: Any) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def _text(obj: dict[str, Any], key: str, where: str, errs: list[str], required: bool = False) -> str:
    v = obj.get(key)
    if v is None or (isinstance(v, str) and not v.strip()):
        if required:
            errs.append(f"{where}.{key}: required")
        return ""
    if not isinstance(v, str):
        errs.append(f"{where}.{key}: must be text")
        return ""
    return v.strip()


def _extra(obj: dict[str, Any], allowed: set[str], where: str, errs: list[str]) -> None:
    for k in sorted(set(obj) - allowed, key=str):
        errs.append(f"{where}: unknown key {k!r} (allowed: {', '.join(sorted(allowed))})")


def _moments(raw: Any, where: str, proj: Project | None, errs: list[str]) -> list[Moment]:
    if raw is None:
        return []
    if not isinstance(raw, list):
        errs.append(f"{where}: must be a list")
        return []
    known = {s.id: s for s in proj.sources} if proj is not None else None
    out: list[Moment] = []
    for n, m in enumerate(raw, start=1):
        at = f"{where}[{n}]"
        if isinstance(m, str):  # "C014" alone is the whole clip
            m = {"clip": m}
        if not isinstance(m, dict):
            errs.append(f'{at}: a clip id, or an object like {{"clip": "C014", "in": 83.4, "out": 86.1}}')
            continue
        _extra(m, {"clip", "in", "out", "note"}, at, errs)
        clip = m.get("clip")
        if not isinstance(clip, str) or not clip:
            errs.append(f'{at}.clip: required (a clip id like "C014")')
            continue
        tin, tout = m.get("in"), m.get("out")
        if (tin is None) != (tout is None):
            errs.append(f"{at}: give both in and out, or neither for the whole clip")
            tin = tout = None
        elif tin is not None and tout is not None:
            if not (_is_number(tin) and _is_number(tout) and 0 <= tin < tout):
                errs.append(f"{at}: in and out are source seconds, in before out")
                tin = tout = None
        if known is not None:
            if clip not in known:
                errs.append(f"{at}.clip: {clip!r} is not a clip of this project")
            elif tout is not None and tout > known[clip].info.duration + 0.05:
                errs.append(f"{at}: out {tout:g} is past the end of {clip} ({known[clip].info.duration:.2f} s)")
        out.append(Moment(clip, float(tin) if tin is not None else None, float(tout) if tout is not None else None))
        out[-1].note = _text(m, "note", at, errs)
    return out


def from_dict(d: Any, proj: Project | None = None) -> Storyboard:
    """Parse and check. With a project, clip ids and times are checked against its footage."""
    if not isinstance(d, dict):
        raise StoryboardError(["storyboard.json must be a JSON object"])
    errs: list[str] = []
    _extra(
        d,
        {"schema", "story", "question", "beats", "moments", "assumptions", "confirmed", "target_length"},
        "storyboard",
        errs,
    )
    if d.get("schema", SCHEMA) != SCHEMA:
        errs.append(f"schema must be {SCHEMA!r}")
    story = _text(d, "story", "storyboard", errs, required=True)
    question = _text(d, "question", "storyboard", errs, required=True)
    target = d.get("target_length")
    if target is not None and not (_is_number(target) and target > 0):
        errs.append("storyboard.target_length: the length asked for, in seconds")
        target = None

    def sentences(raw: Any, at: str) -> list[str]:
        if not isinstance(raw, list) or not all(isinstance(a, str) for a in raw):
            errs.append(f"{at}: a list of sentences")
            return []
        return [a.strip() for a in raw if a.strip()]

    confirmed = sentences(d.get("confirmed") or [], "storyboard.confirmed")
    assumptions_only: dict[str, list[str]] = {}
    given = d.get("assumptions") or []
    if isinstance(given, dict):  # one storyboard, two edits: some things were decided for one of them
        _extra(given, {"both", *MODES}, "storyboard.assumptions", errs)
        assumptions = sentences(given.get("both") or [], "storyboard.assumptions.both")
        for m in MODES:
            some = sentences(given.get(m) or [], f"storyboard.assumptions.{m}")
            if some:
                assumptions_only[m] = some
    else:
        assumptions = sentences(given, "storyboard.assumptions")
    beats_raw = d.get("beats")
    if not isinstance(beats_raw, list) or not beats_raw:
        errs.append("storyboard.beats: must be a non-empty list")
        beats_raw = []
    beats: list[Beat] = []
    seen: set[str] = set()
    for n, b in enumerate(beats_raw, start=1):
        at = f"beats[{n}]"
        if not isinstance(b, dict):
            errs.append(f"{at}: must be an object")
            continue
        _extra(b, {"id", "for", "clips", "carrier", "without_voiceover", "note", "only"}, at, errs)
        only = b.get("only") or ""
        if only not in ("", *MODES):
            errs.append(f"{at}.only: the one edit this beat is in, {' or '.join(MODES)} (leave it out for both)")
            only = ""
        bid = _text(b, "id", at, errs, required=True)
        if bid and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9 _-]{0,39}", bid):
            errs.append(f'{at}.id: a short plain name like "hook" or "leg-1" (it is the `section` of plan items)')
        elif bid.lower() in seen:
            errs.append(f"{at}.id: {bid!r} is used twice")
        seen.add(bid.lower())
        carrier = b.get("carrier")
        if carrier not in CARRIERS:
            errs.append(f"{at}.carrier: what carries the story here, one of {', '.join(CARRIERS)}")
            carrier = "talk"
        without = b.get("without_voiceover")
        if without is None and carrier != "voiceover":
            without = carrier  # nothing changes for a beat that has no voiceover in it
        if without not in WITHOUT:
            errs.append(
                f"{at}.without_voiceover: what this beat becomes in an edit without voiceover, "
                f"one of {', '.join(WITHOUT)}"
            )
            without = "drop"
        beats.append(
            Beat(
                number=n,
                id=bid,
                purpose=_text(b, "for", at, errs, required=True),
                carrier=carrier,
                without_voiceover=without,
                clips=_moments(b.get("clips"), f"{at}.clips", proj, errs),
                note=_text(b, "note", at, errs),
                only=only,
            )
        )
    moments = _moments(d.get("moments"), "moments", proj, errs)
    if errs:
        raise StoryboardError(errs)
    return Storyboard(
        story=story,
        question=question,
        beats=beats,
        moments=moments,
        assumptions=assumptions,
        confirmed=confirmed,
        assumptions_only=assumptions_only,
        target=float(target) if target is not None else None,
    )


def _footage(beat: Beat, proj: Project | None) -> tuple[float, bool]:
    """Seconds of footage the beat names, and whether that is a length (every clip has its `in`
    and `out`) or only an upper bound (some clip is named whole, and a beat rarely uses all of it)."""
    total, exact = 0.0, True
    for m in beat.clips:
        if m.tin is not None and m.tout is not None:
            total += m.tout - m.tin
        else:
            exact = False
            if proj is not None:
                total += next((s.info.duration for s in proj.sources if s.id == m.clip), 0.0)
    return total, exact


def brief(sb: Storyboard, mode: str | None = None) -> list[str]:
    """The storyboard as you would show it to the person whose video it is: no clip ids, no times,
    one line per beat."""
    out = [f"Story: {sb.story}", f"The question it answers: {sb.question}"]
    if sb.target:
        out.append(f"Length: about {int(sb.target // 60)}:{int(sb.target % 60):02d}")
    out.append("")
    n = 0
    for b in sb.beats:
        if mode and b.carried_by(mode) == "drop":
            continue
        n += 1
        carried = WHAT[b.carried_by(mode)]
        if mode is None and b.carrier == "voiceover":
            carried += (
                "; left out without it"
                if b.without_voiceover == "drop"
                else f"; without it: {WHAT[b.without_voiceover]}"
            )
        if mode is None and b.only:
            carried += f"; only in the {b.only} edit"
        out.append(f"{n:>2}. {b.id}: {b.purpose} ({carried})")
    notes = [m.note for m in sb.moments if m.note]
    if notes:
        out += ["", "Built around: " + "; ".join(notes)]
    if sb.assumed(mode):
        out += ["", "Decided without asking (say which to change):", *[f"  - {a}" for a in sb.assumed(mode)]]
    return out


def lines(sb: Storyboard, proj: Project | None = None, mode: str | None = None) -> list[str]:
    """The storyboard as a short list for the editor to check: one line per beat, with its clips."""
    out = [f"story: {sb.story}", f"question: {sb.question}"]
    if sb.target:
        out.append(f"length asked for: {fmt_seconds(sb.target)}")
    counts: dict[str, int] = {}
    for b in sb.beats:
        counts[b.carrier] = counts.get(b.carrier, 0) + 1
    head = f"beats: {len(sb.beats)} ({', '.join(f'{n} {WHAT[c]}' for c, n in counts.items())})"
    dropped = [b for b in sb.beats if b.carried_by("no-voiceover") == "drop"]
    if counts.get("voiceover"):
        head += f"; without voiceover: {len(sb.beats) - len(dropped)}"
    out.append(head)
    width = max(len(b.id) for b in sb.beats)
    ranges, open_beats = 0.0, 0
    for b in sb.beats:
        gone = bool(mode) and b.carried_by(mode) == "drop"
        carried = WHAT[b.carried_by(mode)]
        if mode is None and b.only:
            carried += f" (only in the {b.only} edit)"
        if mode is None and b.carrier == "voiceover":
            carried += f" (without it: {WHAT[b.without_voiceover]})"
        clips = ", ".join(m.describe() for m in b.clips[:4]) + ("…" if len(b.clips) > 4 else "")
        secs, exact = _footage(b, proj)
        # A clip named whole is footage to choose from, not the beat's length: say which this is.
        time = fmt_seconds(secs) if exact else f"whole clips: {fmt_seconds(secs)} to choose from"
        out.append(
            f"  {'–' if gone else b.number:>2} {b.id:<{width}}  {carried}  ·  {b.purpose}"
            + (f"  ·  {clips} ({time})" if clips else "  ·  no clips named")
            + (f"  ·  note: {b.note}" if b.note else "")
        )
        if not gone:
            ranges += secs if exact else 0.0
            open_beats += 0 if exact or not clips else 1
    if ranges or open_beats:
        rest = f"; {open_beats} beat{'s' if open_beats != 1 else ''} more name whole clips" if open_beats else ""
        out.append(f"ranges given add up to: {fmt_seconds(ranges)}{rest}")
    if sb.moments:
        out.append("best moments: " + "; ".join(f"{m.describe()}{' ' + m.note if m.note else ''}" for m in sb.moments))
    if sb.confirmed:
        out += ["confirmed by the user:", *[f"  - {a}" for a in sb.confirmed]]
    if sb.assumed(mode):
        out += ["assumptions:", *[f"  - {a}" for a in sb.assumed(mode)]]
    return out


def length_lines(tl: Any, target: float | None) -> list[str]:
    """Where the edit's time goes, and how that compares with the length the storyboard asks for.
    Talking builds longer than the speech footage.md counts (the pauses round it are kept), so this
    is the first honest number: look at it before promising anyone a length."""
    talk = voice = other = 0.0
    sections: dict[str, float] = {}
    for el in tl.elements:
        secs = tl.secs(el.tl_dur)
        sections[el.section or "(no section)"] = sections.get(el.section or "(no section)", 0.0) + secs
        if getattr(el, "under_voice", False):
            voice += secs
        elif getattr(el, "is_talk", False):
            talk += secs
        else:
            other += secs
    parts = [("talking", talk), ("under the voiceover", voice), ("pictures and black", other)]
    out = ["  " + " · ".join(f"{name} {fmt_seconds(secs)}" for name, secs in parts if secs > 0)]
    if target:
        diff = tl.duration - target
        if abs(diff) > max(5.0, 0.05 * target):
            out.append(
                f"  ! the storyboard asks for {fmt_seconds(target)}: this is {fmt_seconds(abs(diff))} "
                f"{'over. Cut' if diff > 0 else 'short. Put back what was cut for length'}, or offer the honest length "
                "(target_length)."
            )
        else:
            out.append(f"  ✓ the storyboard asks for {fmt_seconds(target)}")
    if len(sections) > 1:
        out.append("  by section: " + " · ".join(f"{name} {fmt_seconds(secs)}" for name, secs in sections.items()))
    return out


def cover_lines(sb: Storyboard, sections: list[str], mode: str | None) -> list[str]:
    """One line saying the plan was held against the storyboard, so silence is never the answer."""
    have = {s.strip().lower() for s in sections if s.strip()}
    kept = sb.beats_in(mode)
    covered = sum(1 for b in kept if b.id.lower() in have)
    if not covered:
        return []  # a plan that names no beat was not written from this storyboard
    line = f"  storyboard: {covered} of {len(kept)} beats have items"
    gone = [b.id + (f" ({b.note})" if b.note else "") for b in sb.beats if b not in kept]
    if gone:
        line += f"; not in this edit: {', '.join(gone)}"
    return [line]


def plan_notes(sb: Storyboard, sections: list[str], mode: str | None) -> list[str]:
    """What the plan and the storyboard disagree about: beats no plan item belongs to. `sections`
    are the `section` values of the plan's items."""
    have = {s.strip().lower() for s in sections if s.strip()}
    missing = [b.id for b in sb.beats_in(mode) if b.id.lower() not in have]
    if not missing or not have & {b.id.lower() for b in sb.beats}:
        return []  # a plan that names no beat at all was not written from this storyboard
    return [
        f"storyboard beat{'s' if len(missing) != 1 else ''} with no plan item ({', '.join(missing)}): give its "
        'items "section": "<beat id>", or take the beat out of storyboard.json'
    ]
