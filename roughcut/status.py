"""`roughcut status`: where a project stands and what to run next. Reads, never writes."""

from __future__ import annotations

import logging
import os
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from . import analyze, cachefile, media, pipeline, runlog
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


def _clip_state(proj: Project, src: Source) -> tuple[str, str]:
    """(state, detail) of one clip: ready, skipped, missing, changed, old or new."""
    if src.missing:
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
        f"  {g.clip}: its dialogue gain was held back at {g.gain_db:+.1f} dB" for g in tl.gains.values() if g.capped
    ]
    return out


def lines(proj: Project) -> list[str]:
    name = proj.name
    out = [f"{name}: {len(proj.sources)} clip(s), {fmt_seconds(sum(s.info.duration for s in proj.sources))}"]
    todo = ""  # the first thing in the way decides what to run next

    states = [(s, *_clip_state(proj, s)) for s in proj.sources]
    by: dict[str, list[tuple[Source, str]]] = {}
    for s, state, detail in states:
        by.setdefault(state, []).append((s, detail))
    ready = len(by.get("ready", []))
    size = sum(_size(SourceCache(proj, s).dir) for s in {s.key: s for s in proj.sources}.values())
    out.append(f"analysed: {ready} of {len(proj.sources)} (cache {_human(size)})")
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
    elif fresh or any(by.get(k) for k in ("new", "old", "changed")):
        todo = f"roughcut ingest {name}"

    notes = proj.analysis_dir / "footage.md"
    if not notes.is_file():
        out.append("footage.md: none yet")
        todo = todo or f"roughcut pack {name}"

    tl: Timeline | None = None
    if not proj.plan_file.is_file():
        out.append("plan.json: none yet")
        todo = todo or f"write {proj.plan_file.name}, or: roughcut draft {name}"
    else:
        try:
            with _hushed():
                tl, _metrics, _eff = pipeline.check(proj)
            out.append(
                f"plan.json: {fmt_seconds(tl.duration)}, {len(tl.pieces)} shots, {len(tl.warnings)} warning(s)"
                + (f" (listed by: roughcut check {name})" if tl.warnings else "")
            )
        except (PlanError, BuildError) as e:
            out += [f"plan.json: {len(e.errors)} problem(s)", *_some([f"  {x}" for x in e.errors])]
            todo = todo or f"fix plan.json, then: roughcut check {name}"
        except (FileNotFoundError, KeyError, ValueError) as e:
            out.append(f"plan.json: cannot be checked ({e.args[0] if e.args else e})")
            todo = todo or f"roughcut check {name}"

    out += _build_lines(proj)
    built = _last_build(proj)
    current = built is not None and _same(proj.plan_file, built / "plan.json")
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
    last = runlog.last_run(proj.root)
    if last:
        out += _last_run(proj, *last)
    if not todo:
        what = "go through the points above in" if tl and any(m.kind == "review" for m in tl.markers) else "look at"
        todo = f"{what} {os.path.relpath(built or proj.out_dir, proj.workspace.root)}/, import the .fcpxml into Resolve"
    return [*out, f"next: {todo}"]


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


def _build_lines(proj: Project) -> list[str]:
    out = _last_build(proj)
    if out is None:
        return ["last build: none yet"]
    when = datetime.fromtimestamp((out / "timeline.json").stat().st_mtime)
    changed = "" if _same(proj.plan_file, out / "plan.json") else "; plan.json has changed since"
    return [f"last build: {out.name}, {when:%Y-%m-%d %H:%M}{changed}"]
