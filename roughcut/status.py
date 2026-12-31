"""`roughcut status`: where a project stands and what to run next. Reads, never writes."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import analyze, cachefile, media, mode, pipeline, recording, resolve, runlog, storyboard, voiceover
from .analyze import ANALYSIS_VERSION, SourceCache
from .build import BuildError, Timeline
from .plan import PlanError
from .project import Project, Source
from .report import _tc
from .timebase import fmt_seconds

SHOW = 8  # at most this many of one kind; the report has all of them


@contextmanager
def _hushed() -> Iterator[None]:
    """Without the notes a real build would print: status sums them up itself."""
    log = logging.getLogger("roughcut")
    before = log.level
    log.setLevel(logging.ERROR)
    try:
        yield
    finally:
        log.setLevel(before)


def _clip_state(proj: Project, src: Source, away: bool = False) -> tuple[str, str]:
    """(state, detail) of one clip: ready, skipped, missing, changed, old or new. `away`: its drive
    or folder is gone, which is said once for all of them; what is known about the clip still counts."""
    if src.missing and not away:
        return "missing", "file not found"
    if src.changed:
        return "changed", "the file was replaced after it was analysed"
    why = analyze.analysis_error(proj, src)
    if why:
        return "skipped", why
    meta = cachefile.read_json(SourceCache(proj, src).p("analysis.json"))
    if not isinstance(meta, dict):
        return "new", "not analysed yet"
    if meta.get("version") != ANALYSIS_VERSION:
        return "old", "analysed by another RoughCut version"
    return "ready", ""


def _size(folder: Path) -> int:
    total = 0
    for root, _dirs, files in os.walk(folder):
        for f in files:
            try:
                total += os.lstat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def _human(n: int) -> str:
    return f"{n / 1e9:.1f} GB" if n >= 1e9 else f"{n / 1e6:.0f} MB"


def _some(lines: list[str]) -> list[str]:
    more = len(lines) - SHOW
    return lines[:SHOW] + ([f"  … and {more} more"] if more > 0 else [])


def _new_files(proj: Project) -> list[Path]:
    """Videos in the footage folders that the project does not know yet."""
    ws = proj.workspace
    folders = [p for p in map(Path, proj.footage) if p.exists()]
    known = {s.path for s in proj.sources} | {media.file_identity(s.path) for s in proj.sources}
    found = media.discover(folders, skip=[ws.projects_dir, ws.taste_dir, ws.cache_dir])
    return [f for f in found if str(f) not in known and media.file_identity(f) not in known]


def _held(tl: Timeline) -> list[str]:
    """What RoughCut would not decide alone in this edit."""
    out = [
        f'  {c.clip} {c.start:.1f} s: a possible filler was left in, "{c.word}" sits on it' for c in tl.filler_checks
    ]
    out += [
        f"  {x.clip} {x.start:.1f} s: “{x.text}” is not in the transcript (no voice found there)"
        for x in tl.left_out_lines
    ]
    out += [
        f"  {key}: its dialogue gain was held back at {g.gain_db:+.1f} dB" for key, g in tl.gains.items() if g.capped
    ]
    return out


def lines(proj: Project) -> list[str]:
    name = proj.name
    out = [f"{name}: {len(proj.sources)} clip(s), {fmt_seconds(sum(s.info.duration for s in proj.sources))}"]
    todo = ""  # the first thing in the way decides what to run next

    away = proj.away()
    gone = set().union(*(clips for _text, clips in away)) if away else set()
    states = [(s, *_clip_state(proj, s, s.id in gone)) for s in proj.sources]
    by: dict[str, list[tuple[Source, str]]] = {}
    for s, state, detail in states:
        by.setdefault(state, []).append((s, detail))
    ready = len(by.get("ready", []))
    size = sum(_size(SourceCache(proj, s).dir) for s in {s.key: s for s in proj.sources}.values())
    out.append(f"analysed: {ready} of {len(proj.sources)} (cache {_human(size)})")
    out += [f"footage: {text}" for text, _clips in away]
    if away:
        drives = all(text.startswith("the drive") for text, _ in away)
        todo = f"{'connect the drive' if drives else 'put the footage folder back'}, then: roughcut status {name}"
    problems = [
        f"  {s.id} {s.name}: {detail}"
        for state in ("skipped", "missing", "changed", "old")
        for s, detail in by.get(state, [])
    ]
    out += _some(problems)
    fresh = _new_files(proj)
    if fresh:
        out.append(f"new in the footage folder: {len(fresh)} file(s)")
    if not proj.sources and not fresh:
        todo = f"add video to {', '.join(proj.footage) or 'the footage folder'}, then: roughcut ingest {name}"
    elif not away and (fresh or any(by.get(k) for k in ("new", "old", "changed"))):
        todo = f"roughcut ingest {name}"  # with the drive away there is nothing to ingest from

    notes = proj.analysis_dir / "footage.md"
    if not notes.is_file():
        out.append("footage.md: none yet")
        todo = todo or f"roughcut pack {name}"

    first, first_todo = _first_pass(proj)
    out += first
    todo = todo or first_todo

    tl: Timeline | None = None
    if away and proj.plan_file.is_file():
        out.append("plan.json: not checked while its footage is away")
    elif not proj.plan_file.is_file():
        out.append("plan.json: none yet")
        todo = todo or (
            f"write {proj.plan_file.name} from storyboard.json"
            if first
            else f"write {proj.plan_file.name}, or: roughcut draft {name}"
        )
    else:
        try:
            with _hushed():
                tl, _metrics, _eff = pipeline.check(proj)
            real = [w for w in tl.warnings if not resolve.is_standing(w)]
            out.append(
                f"plan.json: {fmt_seconds(tl.duration)}, {len(tl.pieces)} shots, {len(real)} warning(s)"
                + (f" (listed by: roughcut check {name})" if real else "")
            )
        except (PlanError, BuildError) as e:
            out += [f"plan.json: {len(e.errors)} problem(s)", *_some([f"  {x}" for x in e.errors])]
            todo = todo or f"fix plan.json, then: roughcut check {name}"
        except (FileNotFoundError, KeyError, ValueError) as e:
            out.append(f"plan.json: cannot be checked ({e.args[0] if e.args else e})")
            todo = todo or f"roughcut check {name}"

    out += _build_lines(proj)
    built = _last_build(proj)
    current = built is not None and not _changed_since(proj, built)
    if tl is not None and not current:
        todo = todo or f"roughcut build {name}"

    if tl is not None:
        marks = [f"  {_tc(tl, m.tl_frame)} {m.note}" for m in tl.markers if m.kind == "review"]
        # The times are those of plan.json as it is now, so say when no build has them yet.
        when = "" if current else " (times as they will be after the next build)"
        out += [f"to review: {len(marks)}{when}", *_some(marks)] if marks else ["to review: nothing"]
        other = len(tl.markers) - len(marks)
        if other:
            out.append(f"other markers: {other}")
        held = _held(tl)
        if held:
            out += [f"held back for you: {len(held)}", *_some(held)]
    if first:
        where = stage(proj, current)
        out.append(f"stage: {where}")
        if where == "waiting for recording":
            record = (
                f"record the lines on projects/{name}/{voiceover.PAGE_NAME} and put the recording in "
                f"projects/{name}/{voiceover.RECORDINGS_DIR}/"
            )
            todo = todo or (f"{_blanks_first(proj)}{record}")
        elif where.startswith("recording added") and (not todo or todo.startswith("roughcut build")):
            todo = f"roughcut voiceover match {name}"  # before a rebuild: the build would use the old takes
    last = runlog.last_run(proj.root)
    if last:
        out += _last_run(proj, *last)
    if not todo:
        what = "go through the points above in" if tl and any(m.kind == "review" for m in tl.markers) else "look at"
        todo = f"{what} {os.path.relpath(built or proj.out_dir, proj.workspace.root)}/, import the .fcpxml into Resolve"
    return [*out, f"next: {todo}"]


def _first_pass(proj: Project) -> tuple[list[str], str]:
    """The storyboard and the mode: (lines, what to do first). Nothing for a project that has neither
    but already has a plan or a build: one edited before there were two ways to edit, or by hand."""
    name = proj.name
    how = mode.read(proj)
    try:
        sb = storyboard.load(proj)
    except storyboard.StoryboardError as e:
        lines = [f"storyboard.json: {len(e.errors)} problem(s)", *_some([f"  {x}" for x in e.errors])]
        return lines, f"fix storyboard.json, then: roughcut storyboard {name}"
    started = proj.plan_file.is_file() or _last_build(proj) is not None
    if sb is None and how is None and started:
        return [], ""  # edited before there were two ways to edit, or by hand: nothing to ask for
    out, todo = [], ""
    if sb is None:
        out.append("storyboard.json: none yet")
        todo = f"write storyboard.json (the story, the question, the beats), then: roughcut storyboard {name}"
        if how is None:  # nothing at all yet: the first pass is the way in, the draft is the shortcut
            return out, f"{todo}   (or, for a quick cut with no story: roughcut draft {name})"
    else:
        out.append(f"storyboard.json: {len(sb.beats)} beat{'s' if len(sb.beats) != 1 else ''} · {sb.question}")
    if how is None:
        out.append("mode: not chosen")
        todo = todo or f"roughcut mode {name} voiceover   (or: no-voiceover)"
    else:
        other = next(m for m in mode.MODES if m != how)
        kept = f" (the {other} plan is kept in plans/{other}.json)" if mode.parked(proj, other).is_file() else ""
        out.append(f"mode: {how}{kept}")
    if how == "voiceover":
        lines, script_todo = _script(proj)
        out += lines
        todo = todo or script_todo
    elif how == "no-voiceover":
        unused = [
            name
            for name, there in (
                ("script.md", voiceover.script_path(proj).is_file()),
                (f"{len(recording.files(proj))} recording(s) in voiceover/", bool(recording.files(proj))),
                ("takes.json", recording.takes_path(proj).is_file()),
            )
            if there
        ]
        if unused:
            out.append(f"kept for the voiceover edit, not used in this one: {', '.join(unused)}")
    return out, todo


def _script(proj: Project) -> tuple[list[str], str]:
    """The voiceover script: (lines, what to do first)."""
    name = proj.name
    try:
        script = voiceover.load_script(proj)
    except voiceover.ScriptError as e:
        return [f"script.md: {len(e.errors)} problem(s)", *_some([f"  {x}" for x in e.errors])], "fix script.md"
    if script is None:
        return ["script.md: none yet"], (
            f"ask what the footage cannot show (at most 8 short questions), then write script.md: "
            f"numbered lines, then: roughcut voiceover show {name}"
        )
    wpm = proj.workspace.settings.voiceover_wpm
    seconds = sum(voiceover.reserve_seconds(ln.text, wpm) for ln in script)
    blanks = sum(len(ln.blanks) for ln in script)
    out = [
        f"script.md: {len(script)} line{'s' if len(script) != 1 else ''}, about {fmt_seconds(seconds)} at "
        f"{wpm:g} words a minute" + (f", {blanks} blank{'s' if blanks != 1 else ''} to fill in" if blanks else "")
    ]
    made_from = voiceover.page_stamp(proj.root / voiceover.PAGE_NAME)
    if made_from is not None and made_from != voiceover.stamp(proj):
        out.append(f"  recording-page.html is older than script.md: roughcut voiceover page {name}")
    found = recording.files(proj)
    takes = recording.load(proj)
    if found or takes is not None:
        n = len(found)
        line = f"voiceover/: {n} recording{'s' if n != 1 else ''}"
        if takes is None:
            line += ", not matched yet"
        elif not recording.is_current(proj, takes):
            line += ", changed since they were matched"
        else:
            numbers = {ln.number for ln in script}
            rows = [r for k, r in takes["lines"].items() if k.isdigit() and int(k) in numbers and isinstance(r, dict)]
            count = {s: sum(1 for r in rows if r.get("state") == s) for s in ("changed", "uncertain", "missing")}
            line += f", {len(rows) - count['missing']} of {len(script)} lines matched"
            extra = [
                f"{count[s]} {word}"
                for s, word in (("changed", "worded differently"), ("uncertain", "uncertain"), ("missing", "missing"))
                if count[s]
            ]
            line += f" ({', '.join(extra)})" if extra else ""
        out.append(line)
    return out, ""


def stage(proj: Project, built_current: bool) -> str:
    """Where the edit is, in the words the workflow uses."""
    how = mode.read(proj)
    if how and storyboard.path(proj).is_file() and not proj.plan_file.is_file():
        other = next(m for m in mode.MODES if m != how)
        if mode.parked(proj, other).is_file():  # switched: the other edit is whole, this one not begun
            return f"first pass of the {how} edit (no plan yet; the {other} edit is kept)"
    if not (storyboard.path(proj).is_file() and how and proj.plan_file.is_file()):
        return "first pass"
    voiced = mode.read(proj) == "voiceover"
    takes = recording.load(proj) if voiced else None
    if voiced and (recording.files(proj) or takes is not None):
        # A recording is in: from here on the stage is about the recording, not the first pass.
        if takes is None or not recording.is_current(proj, takes):
            return "recording added (not matched yet)"
        return "re-edited" if built_current else "recording matched (not re-edited yet)"
    if not built_current:
        return "first pass (plan written, not built yet)"
    if voiced and _waiting(proj):
        return "waiting for recording"
    return "built"


def _blanks_first(proj: Project) -> str:
    """ "fill in the blanks, then " when the script still has any: reading a blank aloud helps nobody."""
    try:
        script = voiceover.load_script(proj) or []
    except voiceover.ScriptError:
        return ""
    numbers = [str(ln.number) for ln in script if ln.blanks]
    if not numbers:
        return ""
    return f"fill in the blank{'s' if len(numbers) != 1 else ''} in script.md (line {', '.join(numbers)}), then "


def _waiting(proj: Project) -> bool:
    """The last build has voiceover lines that nobody has read yet."""
    built = _last_build(proj)
    data = cachefile.read_json(built / "timeline.json") if built else None
    cues = data.get("voiceover", []) if isinstance(data, dict) else []
    return any(isinstance(c, dict) and c.get("state") != "recorded" for c in cues)


def _last_run(proj: Project, log_file: Path, ending: str, ok: bool) -> list[str]:
    when = datetime.fromtimestamp(log_file.stat().st_mtime)
    command = log_file.stem.split("-", 2)[-1]
    where = os.path.relpath(log_file, proj.workspace.root)
    if ok:
        return [f"last run: {command}, {when:%Y-%m-%d %H:%M}, {ending} ({where})"]
    return [f"last run: {command}, {when:%Y-%m-%d %H:%M}, {ending}", f"  what went wrong, in full: {where}"]


def _last_build(proj: Project) -> Path | None:
    try:
        out = pipeline.latest_out(proj)
    except (OSError, ValueError):
        return None
    return out if (out / "timeline.json").is_file() else None


def _same(a: Path, b: Path) -> bool:
    try:
        return a.read_bytes() == b.read_bytes()
    except OSError:
        return False


def _changed_since(proj: Project, built: Path) -> list[str]:
    """What a build was made from that is different now: plan.json, and the script it was timed to."""
    changed = [] if _same(proj.plan_file, built / "plan.json") else ["plan.json"]
    if (built / voiceover.SCRIPT_NAME).is_file() and not _same(
        voiceover.script_path(proj), built / voiceover.SCRIPT_NAME
    ):
        changed.append("script.md")
    if (built / voiceover.SCRIPT_NAME).is_file() and recording.takes_path(proj).is_file():
        if not _same(recording.takes_path(proj), built / recording.TAKES_NAME):
            changed.append("the matched recording")
    return changed


def _build_lines(proj: Project) -> list[str]:
    out = _last_build(proj)
    if out is None:
        return ["last build: none yet"]
    when = datetime.fromtimestamp((out / "timeline.json").stat().st_mtime)
    made_in, now = _mode_of(out), mode.read(proj)
    if made_in and now and made_in != now:
        # The other edit's build: it is not out of date, it is just not this one.
        return [f"last build: {out.name}, {when:%Y-%m-%d %H:%M}, the {made_in} edit; no {now} build yet"]
    names = _changed_since(proj, out)
    changed = f"; {' and '.join(names)} {'have' if len(names) > 1 else 'has'} changed since" if names else ""
    which = f" ({made_in})" if made_in else ""
    return [f"last build: {out.name}{which}, {when:%Y-%m-%d %H:%M}{changed}"]


def _mode_of(build: Path) -> str:
    data = cachefile.read_json(build / "timeline.json")
    found = data.get("mode") if isinstance(data, dict) else None
    return found if isinstance(found, str) else ""
