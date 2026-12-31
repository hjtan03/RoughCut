"""High-level operations shared by the CLI and tests."""

from __future__ import annotations

import errno
import json
import logging
import os
import shutil
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from PIL import Image, ImageDraw

from . import cachefile, deliver, fcpxml, frames, media, overlays, recording, report, resolve, taste, voiceover
from .analyze import timed
from .build import Builder, BuildError, Timeline
from .config import Workspace
from .fonts import add_font_dirs, load_font
from .metrics import timeline_metrics
from .plan import Plan
from .project import Project, Source, next_id, sort_key
from .runlog import FILE_ONLY
from .safety import own_folder, plain_name
from .timebase import fmt_seconds, frames_to_timecode, parse_time
from .transcribe import join_words

log = logging.getLogger("roughcut")


def new_project(ws: Workspace, name: str, footage: list[Path], order: str = "capture") -> Project:
    root = ws.project_dir(name)
    if (root / "project.json").exists():
        proj = Project.load(ws, name)
    else:
        proj = Project(name=name, root=root, workspace=ws, order=order)
    listed = {media.file_identity(p) or p for p in proj.footage}
    for f in footage:
        f = media.canonical_path(f)
        if (media.file_identity(f) or str(f)) not in listed:  # the same folder, however it was typed
            proj.footage.append(str(f))
            listed.add(media.file_identity(f) or str(f))
    add_sources(proj)
    return proj


def add_sources(proj: Project) -> list[Source]:
    """(Re)scan the project's footage folders; new files get new ids, existing ids never change."""
    ws = proj.workspace
    files = media.discover([Path(p) for p in proj.footage], skip=[ws.projects_dir, ws.taste_dir, ws.cache_dir])
    # Known by what the path points at, not by how it is spelled: a project made before paths were
    # canonical may hold `Footage/A.MP4` for what is now found as `footage/a.mp4`.
    known = {s.path for s in proj.sources} | {media.file_identity(s.path) for s in proj.sources}
    added: list[Source] = []
    infos = []
    for f in files:
        if str(f) in known or media.file_identity(f) in known:
            continue
        try:
            infos.append(media.probe(f, need_video=True))
        except media.ProbeError as e:
            log.warning("skipping %s", e)
    infos.sort(key=lambda i: sort_key(i, proj.order))
    for info in infos:
        src = Source(id=next_id(proj.sources), path=info.path, info=info)
        proj.sources.append(src)
        added.append(src)
    proj.name_sources()
    proj.save()
    return added


def refresh_changed(proj: Project, unreadable: dict[str, str] | None = None) -> list[Source]:
    """Probe again every source whose file was replaced on disk (same path, new content). The clip
    keeps its id; its new size and time give it a new cache key, so it is analysed from scratch
    instead of silently reusing the analysis of the old file.

    A replacement that cannot be read is left out; its one-line reason goes into `unreadable`
    ({clip id: reason}) so ingest reports it with the other skipped clips."""
    from .analyze import one_line

    refreshed: list[Source] = []
    for src in proj.sources:
        if src.missing or not src.changed:
            continue
        try:
            src.info = media.probe(Path(src.path))
        except media.ProbeError as e:
            log.warning("%s was replaced on disk and the new file cannot be read: %s", src.id, e)
            if unreadable is not None:
                unreadable[src.id] = one_line(e)
            continue
        src.changed = False
        refreshed.append(src)
        log.warning(
            "%s (%s) was replaced on disk: analysing the new file. Plan ranges written for the "
            "old one may no longer fit.",
            src.id,
            src.name,
        )
    if refreshed:
        proj.save()
    return refreshed


def stale_probes(proj: Project) -> list[Source]:
    """Sources whose stored facts were read by an older probe (see media.PROBE_VERSION)."""
    return [s for s in proj.sources if not s.missing and not s.changed and s.info.probe_version < media.PROBE_VERSION]


def refresh_probes(proj: Project) -> list[Source]:
    """Read again every clip whose facts in project.json come from an older RoughCut, so fixes to
    how a clip's length or frame rate is read reach projects made before them. The file itself has
    not changed: the clip keeps its id and its cache. Returns the clips whose facts changed."""
    differ: list[Source] = []
    stale = stale_probes(proj)
    for src in stale:
        try:
            info = media.probe(Path(src.path))
        except media.ProbeError as e:
            log.warning("%s could not be read again: %s", src.id, e)
            continue
        info.path = src.info.path  # the spelling the project already uses
        old = src.info
        if (old.duration, old.rate, old.transfer) != (info.duration, info.rate, info.transfer):
            differ.append(src)
            what = [f"length {old.duration:.3f} s, now {info.duration:.3f} s"] if old.duration != info.duration else []
            what += [f"frame rate {old.rate}, now {info.rate}"] if old.rate != info.rate else []
            what += [f"HDR ({info.hdr})"] if info.hdr and old.transfer != info.transfer else []
            log.warning("%s (%s) read again with this version: %s", src.id, src.name, "; ".join(what) or "updated")
        src.info = info
    if stale:
        proj.save()
    return differ


def ingest(
    proj: Project, force: bool = False, transcribe: bool = True, proxy: bool = True, stats: dict | None = None
) -> dict[str, str]:
    """Analyse every source. Picture work (proxies, cut detection: ffmpeg) runs in the background
    while transcription (GPU / CPU-heavy) runs in the foreground, one file at a time.

    A clip that cannot be read (truncated, zero-length, not really a video) is skipped with a
    one-line reason and the rest of the project carries on. Returns {clip id: reason} for those."""
    from . import transcribe as tr
    from .analyze import (
        SourceCache,
        _old_meta,
        finalize,
        load_quality,
        one_line,
        record_error,
        stage_audio,
        stage_picture,
        stage_transcript,
        up_to_date,
    )

    if transcribe:
        tr.check_backend(proj.workspace.settings)
    failed: dict[str, str] = {}
    refresh_changed(proj, failed)
    refresh_probes(proj)
    for sid, reason in failed.items():  # replaced by a file that cannot be read: skipped like any bad clip
        record_error(proj, proj.source(sid), reason)
    sources = [s for s in proj.sources if not s.missing and not s.changed]
    for s in proj.sources:
        if s.missing:
            log.warning("%s missing: %s", s.id, s.path)

    olds = {s.id: _old_meta(SourceCache(proj, s), force) for s in sources}

    def picture(s: Source):
        result = stage_picture(proj, s, olds[s.id], force, proxy)
        load_quality(proj, s, force)  # measured once, from the proxy just made
        return result

    # Proxies are bound by the video decoder, cut detection by the CPU: four at a time keeps the
    # decoder busy while cuts are found on other cores. (Measured on 4K HEVC: 10.0x realtime against
    # 8.4x with two; more than four gains nothing.)
    workers = int(proj.workspace.settings.ingest_workers or 0) or (4 if (os.cpu_count() or 4) >= 8 else 2)
    pool = ThreadPoolExecutor(max_workers=workers)
    try:
        pictures = {s.id: pool.submit(picture, s) for s in sources}
        for i, src in enumerate(sources, start=1):
            log.info("[%d/%d] %s %s (%s)", i, len(sources), src.id, src.name, fmt_seconds(src.info.duration))
            try:
                params = dict(olds[src.id].get("params", {}))
                feat = stage_audio(proj, src, force)
                transcript, tp = stage_transcript(proj, src, feat, params, force, transcribe)
                shots, pp = pictures[src.id].result()
                if tp is not None:
                    params["transcript"] = tp
                if pp is not None:
                    params["picture"] = pp
                if not (tp is None and pp is None and up_to_date(proj, src, olds[src.id])):
                    finalize(proj, src, feat, transcript, shots, params)
                record_error(proj, src, None)
                if stats is not None:
                    key = "cached" if tp is None and pp is None and olds[src.id] else "analysed"
                    stats[key] = stats.get(key, 0) + 1
            except tr.TranscriberUnavailable:
                raise  # not this clip's fault, and the same for every clip after it
            except Exception as e:
                if isinstance(e, OSError) and e.errno == errno.ENOSPC:
                    raise RuntimeError(
                        f"The disk is full ({e.filename or proj.workspace.cache_dir}). Free some space "
                        f"(`roughcut clean --cache` shows what the cache holds) and run ingest again; "
                        "finished clips are kept."
                    ) from e
                failed[src.id] = one_line(e)
                record_error(proj, src, failed[src.id])
                # The command lists the skipped clips at the end; here it is for the log file.
                log.warning(
                    "%s %s: skipped, could not be analysed (%s)", src.id, src.name, failed[src.id], extra=FILE_ONLY
                )
                log.debug("details for %s", src.id, exc_info=True)
    finally:
        # On Ctrl-C (or any error) don't sit through proxies still queued for the remaining clips.
        pool.shutdown(wait=True, cancel_futures=True)
    return failed


def check(proj: Project, plan_path: Path | None = None) -> tuple[Timeline, dict, dict]:
    """Build the timeline in memory (no files) and compute metrics vs taste."""
    ws = proj.workspace
    plan = Plan.load(plan_path or proj.plan_file)
    b = Builder(proj, plan, settings=taste.settings_for(proj))
    b.label_styles = taste.load(ws).get("label_styles", {})
    try:
        b.voice = voiceover.lines_for(proj, plan, b.s)
    except voiceover.ScriptError as e:
        raise BuildError([f"script.md: {x}" for x in e.errors]) from e
    tl = b.build()
    old = stale_probes(proj)
    if old:
        tl.warnings.append(
            f"{len(old)} clip(s) were last read by an older RoughCut ({', '.join(s.id for s in old[:6])}"
            f"{'…' if len(old) > 6 else ''}): run `roughcut ingest {proj.name}` once so their length and "
            "frame rate are read again"
        )
    tl.warnings += resolve.warnings(tl)
    tl.warnings += _storyboard_notes(proj, plan)
    tl.warnings += _recording_notes(proj, tl, {n for it in plan.items for n in getattr(it, "vo", ())})
    from . import mode as mode_mod

    eff = taste.effective(ws, mode_mod.read(proj))
    return tl, timeline_metrics(tl), eff


def _recording_notes(proj: Project, tl: Timeline, placed: set[int]) -> list[str]:
    """Recordings that the edit does not know about yet, and what the recordings it knows mean for
    the edit. `placed`: the lines the plan gives pictures to."""
    if not tl.script:
        return []
    found = recording.files(proj)
    takes = recording.load(proj)
    match = f"`roughcut voiceover match {proj.name}`"
    if found and takes is None:
        n = len(found)
        return [
            f"{n} recording{'s' if n != 1 else ''} in voiceover/ {'are' if n != 1 else 'is'} not matched to the script yet: {match}"
        ]
    if takes is not None and not recording.is_current(proj, takes):
        return [f"the recordings in voiceover/ have changed since they were matched: {match}"]
    out = []
    for ln in tl.script.values():
        if ln.unrecorded and ln.number in placed:
            out.append(
                f"voiceover line {ln.number} was not recorded: it is left out with its pictures and the gap closes. "
                f'If the story needs the point, show it as text: {{"line": {ln.number}, "use": "card", "card": "…"}} '
                'under "voiceover"'
            )
    quiet: dict[str, float] = {}
    for ln in tl.script.values():
        if ln.file is not None and ln.quiet_by > 0:
            quiet[ln.file.name] = ln.quiet_by
    if quiet:
        which = ", ".join(f"{name} by {by:g} dB" for name, by in sorted(quiet.items()))
        out.append(
            f"your voice stays under the talking on camera ({which}): its loudest moments are already at full "
            "level, so it cannot be turned up further without distorting. Put a limiter on the voice track in "
            "Resolve, or record a little further from the microphone"
        )
    return out


def _storyboard_notes(proj: Project, plan: Plan) -> list[str]:
    """Where the plan has drifted from the storyboard it was written from."""
    from . import mode, storyboard

    try:
        sb = storyboard.load(proj)
    except storyboard.StoryboardError as e:
        n = len(e.errors)
        return [f"storyboard.json has {n} problem{'s' if n != 1 else ''}: `roughcut storyboard {proj.name}` lists them"]
    if sb is None:
        return []
    return storyboard.plan_notes(sb, [it.section for it in plan.items], mode.read(proj))


def build(
    proj: Project,
    plan_path: Path | None = None,
    preview: bool | None = None,
    reel: bool | None = None,
    version: str | None = None,
    scratch_voice: bool = False,
) -> dict[str, Path | None]:
    ws = proj.workspace
    add_font_dirs(ws.settings.font_dirs)
    plan_path = plan_path or proj.plan_file
    if not plan_path.is_file():
        raise FileNotFoundError(f"No plan at {plan_path}. Write one, or run `roughcut draft {proj.name}`.")
    with timed("timeline"):
        tl, metrics, eff = check(proj, plan_path)
    want_preview = preview if preview is not None else ws.settings.preview
    if scratch_voice:
        if not tl.voice:
            raise ValueError("--scratch-voice reads voiceover lines aloud, and this plan has none")
        if not want_preview:
            raise ValueError("--scratch-voice is heard in the preview only: leave out --no-preview")
        if voiceover.speaker() is None:
            raise ValueError("the scratch voice needs macOS `say` (or espeak-ng), and neither is installed")
    try:
        earlier: Path | None = latest_out(proj)
    except (OSError, ValueError):
        earlier = None
    out = proj.out_dir / plain_name(version or _next_version(proj), "version")
    if (out / "timeline.json").exists():  # the last file a build writes: a build that failed can be retried
        raise ValueError(
            f"{out.name} is already built, and builds are never overwritten: leave out --version, or pick another name"
        )
    own_folder(out)
    shutil.copy2(plan_path, out / "plan.json")
    if (proj.root / "storyboard.json").is_file():
        shutil.copy2(proj.root / "storyboard.json", out / "storyboard.json")
    if tl.voice or tl.voice_notes:  # the words this version was timed to, and the takes it used
        shutil.copy2(voiceover.script_path(proj), out / voiceover.SCRIPT_NAME)
        if recording.takes_path(proj).is_file():
            shutil.copy2(recording.takes_path(proj), out / recording.TAKES_NAME)
        if earlier is not None and earlier != out and (earlier / "timeline.json").is_file():
            # Said where it cannot be missed: in the terminal now, and at the top of report.md.
            tl.carry_over = (
                f"{out.name} is a new timeline. Anything you changed in Resolve on {earlier.name} or an earlier "
                f"version is not in it: make those changes again on {out.name}, or keep working in the old one."
            )
            log.warning("%s", tl.carry_over)
    tdata = taste.load(ws)
    styles = tdata.get("label_styles", {})

    # Labels live in one folder per project with content-hashed names: unchanged labels are reused
    # by every later build, and the FCPXML of every version keeps pointing at files that exist.
    with timed("labels"):
        errors = overlays.render_all(tl, proj.root / "labels", styles)
    if errors:
        raise BuildError(errors)
    # Bars, outlines and blurred-sides clips, kept the same way and for the same reason.
    with timed("frame treatments"):
        errors = frames.render_all(tl, proj.root / frames.FOLDER)
    if errors:
        raise BuildError(errors)
    slug = _slug(tl.title)
    outputs: dict[str, Path | None] = {}
    outputs["fcpxml"] = fcpxml.write(tl, out / f"{slug}.fcpxml")
    case = eff["targets"].get("captions.case")
    outputs["srt"] = deliver.write_srt(tl, out / f"{slug}.srt", case=case if isinstance(case, str) else None)
    outputs["chapters"] = deliver.write_chapters(tl, out / "chapters.txt")
    outputs["markers"] = deliver.write_marker_edl(tl, out / f"{slug}_markers.edl")
    s = ws.settings
    want_reel = reel if reel is not None else s.cut_reel
    reel_file = out / f"{slug}_left_out.mp4"
    with ThreadPoolExecutor(max_workers=1) as beside:
        joining = None
        if want_reel:
            log.info("rendering left-out reel…")
            with timed("left-out reel"):
                parts = deliver.reel_segments(proj, tl, encoder=s.video_encoder)
            joining = beside.submit(deliver.join_reel, parts, reel_file) if parts else None
        if want_preview:
            if scratch_voice:
                with timed("scratch voice"):
                    voiceover.scratch_voice(proj, tl, s.voiceover_wpm)
                gaps = [str(c.line) for c in tl.voice if c.file is None and voiceover.BLANK.search(c.text)]
                if gaps:
                    log.info(
                        "scratch voice: line %s has a blank; it reads the rest and stays silent for the blank",
                        ", ".join(gaps),
                    )
            log.info("rendering preview (%s)…", fmt_seconds(tl.duration))
            with timed("preview"):
                outputs["preview"] = deliver.render_preview(
                    proj, tl, out / f"{slug}_preview.mp4", encoder=s.video_encoder
                )
        if want_reel:
            with timed("left-out reel"):
                outputs["reel"] = joining.result() if joining else None
    unused = deliver.unused_ranges(proj, tl)
    for src, why in deliver.unusable_sources(proj):
        log.warning("%s (%s) is in neither the edit nor the left-out reel: %s", src.id, src.name, why)
    from . import mode as mode_mod

    stats = {
        "mode": mode_mod.read(proj),  # which of the two edits this version is; None before there were two
        "duration": round(tl.duration, 3),
        "fps": str(tl.rate),
        "metrics": metrics,
        "targets": eff["targets"],
        "target_ranges": eff.get("ranges", {}),
        "warnings": tl.warnings,
        "elements": [_el_dict(tl, e) for e in tl.elements],
        "labels": [
            {
                "n": o.number,
                **({"card": o.card} if o.card else {}),
                "text": o.text,
                "at": round(o.tl_start / float(tl.rate), 3),
                "dur": round(o.tl_dur / float(tl.rate), 3),
            }
            for o in tl.overlays
        ],
        "captions": [[round(c.start, 3), round(c.end, 3), c.text] for c in tl.captions],
        "voiceover": [
            {
                "line": v.line,
                "at": round(v.tl_start / float(tl.rate), 3),
                "dur": round(v.tl_dur / float(tl.rate), 3),
                "state": v.state,
                "items": v.items,
                **({"no_picture": round(v.short / float(tl.rate), 3)} if v.short else {}),
                **({"file": v.file.name, "file_in": round(v.file_in, 3), "gain_db": v.gain_db} if v.file else {}),
                **({"match": v.match} if v.match else {}),
                "text": v.text,
            }
            for v in tl.voice
        ],
        "voiceover_notes": tl.voice_notes,
        "gains": {
            key: {
                "speech_lufs": g.lufs,
                "gain_db": g.gain_db,
                "capped": g.capped,
                "limit": g.limit,
                "true_peak": g.peak,
                **({"mic": g.mic} if g.mic else {}),
            }
            for key, g in tl.gains.items()
        },
        "mics": {
            clip: {"file": name, "in_timeline": any(p.mic is not None for p in tl.pieces if p.clip == clip), "why": why}
            for clip, (name, why) in tl.mics.items()
        },
    }
    outputs["stats"] = stats_file = out / "timeline.json"
    stats_file.write_text(json.dumps(stats, indent=1))
    outputs["report"] = report.write_report(
        proj,
        tl,
        out / "report.md",
        outputs,
        metrics,
        eff["targets"],
        eff["origin"],
        unused,
        overlays.missing_fonts(tl, styles),
        ranges=eff.get("ranges"),
        unchecked=eff.get("unchecked"),
    )
    if tl.voice:
        with timed("recording page"):
            page = voiceover.write_page(proj, tl, tl.script, s.voiceover_wpm)
            # Once every line is read there is nothing to record: the page is kept up to date, not pointed at.
            waiting = any(ln.use == "voice" and ln.state != "recorded" for ln in tl.script.values())
            outputs["page"] = page if waiting else None
    _latest(proj, out)
    log.debug("built %s: %.3f s, %d shots", out, tl.duration, len(tl.pieces))
    for w in tl.warnings:
        log.warning("%s", w, extra=FILE_ONLY)  # report.md is where the user reads these
    return outputs


def _el_dict(tl: Timeline, e) -> dict:
    from .build import Black

    d = {"item": e.item, "at": round(e.tl_start / float(tl.rate), 3), "dur": round(e.tl_dur / float(tl.rate), 3)}
    if isinstance(e, Black):
        d["black"] = True
        if e.card:
            d["card"] = e.card
        if e.short_for:
            d["no_picture_for_line"] = e.short_for
    else:
        d.update(
            clip=e.clip,
            src_in=round(e.src_in, 3),
            src_out=round(e.src_out, 3),
            scale=e.scale,
            words=join_words(w.text for w in e.words),
        )
        if e.frame is not None:
            d["frame"] = e.frame.as_plan()
        if e.rendered is not None:
            d["rendered"] = e.rendered.name
    return d


def _next_version(proj: Project) -> str:
    n = 1
    if proj.out_dir.is_dir():
        nums = [
            int(p.name[1:]) for p in proj.out_dir.iterdir() if p.is_dir() and p.name[1:].isdigit() and p.name[0] == "v"
        ]
        n = max(nums, default=0) + 1
    return f"v{n}"


def _latest(proj: Project, out: Path) -> None:
    cachefile.write_text(proj.out_dir / "LATEST", out.name + "\n")


def latest_out(proj: Project) -> Path:
    f = proj.out_dir / "LATEST"
    if not f.is_file():
        raise FileNotFoundError(f"No build yet for {proj.name}. Run `roughcut build {proj.name}`.")
    return proj.out_dir / plain_name(f.read_text().strip(), "the version in out/LATEST")


def _slug(title: str) -> str:
    import re

    return re.sub(r"[^A-Za-z0-9]+", "_", title).strip("_")[:60] or "roughcut"


# ---------------------------------------------------------------- feedback helpers


def where(proj: Project, when: str, version: str | None = None) -> str:
    """Map a time in the built edit (as you see it in Resolve or the preview) back to the plan and source."""
    out = proj.out_dir / plain_name(version, "version") if version else latest_out(proj)
    data = json.loads((out / "timeline.json").read_text())
    from fractions import Fraction

    rate = Fraction(data["fps"])
    frame, note = edit_frame(when, rate, round(data["duration"] * float(rate)))
    t = frame / float(rate)
    for e in data["elements"]:
        # Compare whole frames: the stored seconds are rounded, and a playhead parked on a cut
        # must land in the shot that starts there.
        f0 = round(e["at"] * float(rate))
        if f0 <= frame < f0 + round(e["dur"] * float(rate)):
            if e.get("black"):
                what = f"text card: “{e['card']}”" if e.get("card") else "black beat"
                return f"{when}{note} → item {e['item']} ({what})"
            src_t = e["src_in"] + (t - e["at"])
            line = f"{when}{note} → item {e['item']}: {e['clip']} at {src_t:.2f}s (piece {e['src_in']:.2f}–{e['src_out']:.2f}s"
            if e.get("scale", 1) > 1.001:
                line += f", punched {e['scale']:.2f}x"
            line += ")"
            if e.get("words"):
                line += f"\n   words: “{e['words'][:160]}”"
            near = [lb for lb in data.get("labels", []) if lb["at"] <= t < lb["at"] + lb["dur"]]
            for lb in near:
                line += f"\n   label {lb['n']} on screen: “{lb['text']}”"
            return line
    raise ValueError(f"{when} is past the end of the edit ({fmt_seconds(data['duration'])})")


def edit_frame(when: str, rate, total_frames: int) -> tuple[int, str]:
    """A time the user read off Resolve or the preview, as a frame of the edit.

    Resolve timelines start at 01:00:00:00, and its timecode counts frames, not seconds: on a
    29.97 timeline "01:00:10:00" is frame 300 (10.01 s), not 10.00 s. So an hour-offset time is
    converted through frame counts. Times without the offset ("3:12", "192.5") are real seconds,
    as a video player shows them."""
    from .timebase import _TC_RE, nominal_fps, timecode_to_frames

    text = when.strip()
    base = nominal_fps(rate)
    if _TC_RE.match(text) and text.count(":") + text.count(";") == 3:
        frame = timecode_to_frames(text, rate)
        hour = timecode_to_frames("01:00:00;00" if ";" in text else "01:00:00:00", rate)
    else:
        seconds = parse_time(text, rate)
        frame = int(seconds * float(rate) + 1e-6)
        if frame < total_frames:
            return frame, ""
        # h:mm:ss read off Resolve's timecode display: timecode seconds, `base` frames each.
        frame = int(round(seconds * base))
        hour = 3600 * base
    if frame >= total_frames and 0 <= frame - hour < total_frames:
        return frame - hour, " (read as an hour-offset Resolve timecode)"
    return frame, ""


def cut_frames(
    proj: Project, version: str | None = None, at: list | None = None, width: int = 320, labels: bool = False
) -> list[Path]:
    """Contact sheets taken from the preview, for checking by eye. By default the frames just
    before/after every cut (`cuts_NN.jpg`). With `at`, those times (`at_NN.jpg`): seconds, or text
    in any form `roughcut where` takes ("0:47", a Resolve timecode). With `labels`, the middle of
    every label (`labels_NN.jpg`), which the cut sheets never show because a label starts after its
    cut. Each kind replaces only its own earlier sheets."""
    out = proj.out_dir / plain_name(version, "version") if version else latest_out(proj)
    previews = sorted(out.glob("*_preview.mp4"))
    if not previews:
        raise FileNotFoundError(f"{out.name} has no preview. Rebuild with --preview.")
    video = previews[0]
    data = json.loads((out / "timeline.json").read_text())
    from fractions import Fraction

    fd = 1 / float(Fraction(data["fps"]))
    pairs: list[tuple[str, float]] = []
    rate = Fraction(data["fps"])
    total = round(data["duration"] * float(rate))
    kind = "at" if at else ("labels" if labels else "cuts")
    if at:
        for when in at:
            if isinstance(when, str):
                frame, _note = edit_frame(when, rate, total)
                if not 0 <= frame < total:
                    raise ValueError(f"{when} is past the end of the edit ({fmt_seconds(data['duration'])})")
                t = frame / float(rate)
            else:
                t = float(when)
            pairs += [(f"{t:.2f}s", t)]
    elif labels:
        if not data.get("labels"):
            raise ValueError("this edit has no labels")
        for lb in data["labels"]:
            text = lb["text"] if len(lb["text"]) <= 18 else lb["text"][:17] + "…"
            pairs += [(f"label {lb['n']} {text}", min(lb["at"] + lb["dur"] / 2, data["duration"] - fd))]
    else:
        for prev, cur in zip(data["elements"], data["elements"][1:]):
            c = cur["at"]
            if prev["item"] == cur["item"]:  # a cut inside one item: a pause or a filler taken out
                names = (f"#{prev['item']} before cut", f"#{cur['item']} after cut")
            else:
                names = (f"#{prev['item']} end", f"#{cur['item']} start")
            pairs += [(names[0], max(0.0, c - 2 * fd)), (names[1], c + fd)]
    frames = media.grab_frames(video, [t for _, t in pairs], width)
    font = load_font(None, 14)
    cols = 6 if width <= 480 else 2  # big frames: two across, to read what is small
    sheets = []
    qa = out / "qa"
    own_folder(qa)
    for old in qa.glob(f"{kind}_*.jpg"):
        old.unlink()
    per = cols * 5
    for k in range(0, len(frames), per):
        chunk = list(zip(pairs[k : k + per], frames[k : k + per]))
        th = max(f.height for _, f in chunk)
        sheet = Image.new(
            "RGB", (cols * (width + 4) + 4, ((len(chunk) + cols - 1) // cols) * (th + 24) + 4), (20, 20, 20)
        )
        d = ImageDraw.Draw(sheet)
        for j, ((label, t), img) in enumerate(chunk):
            x, y = 4 + (j % cols) * (width + 4), 4 + (j // cols) * (th + 24)
            sheet.paste(img, (x, y))
            tc = frames_to_timecode(int(round(t / fd)), Fraction(data["fps"]))
            d.text((x + 2, y + th + 4), f"{tc} {label}", fill=(255, 220, 0), font=font)
        p = qa / f"{kind}_{k // per + 1:02d}.jpg"
        sheet.save(p, quality=85)
        sheets.append(p)
    return sheets
