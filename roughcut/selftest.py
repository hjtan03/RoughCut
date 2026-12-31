"""`roughcut selftest`: a tiny timeline for checking a Resolve import by eye in two minutes.

It cuts one real clip (two, if a second one adds embedded timecode or 59.94 fps the first lacks)
at known source frames: a plain cut, a punch-in, a muted piece, a black gap, a label and a marker
at exact frames. The report is a checklist of what Resolve should show at each timecode, with the
expected first frame of every cut saved as a still to compare against.
"""

from __future__ import annotations

import json
import logging
from fractions import Fraction
from pathlib import Path

from . import cachefile, pipeline
from .build import Black, Piece, Timeline
from .config import Workspace
from .media import run
from .project import Project, Source
from .timebase import frames_to_timecode, nominal_fps

log = logging.getLogger("roughcut")

PROJECT = "selftest"
TITLE = "RoughCut selftest"  # also how a selftest project is told from one of yours with that name
MIN_SECONDS = 6.0
PUNCH = 1.25


def _has_tc(s: Source) -> bool:
    return bool(s.info.timecode)


def _is_high_rate(s: Source) -> bool:
    return nominal_fps(s.info.fps) >= 50


def pick_clips(sources: list[Source]) -> list[Source]:
    """The clip that exercises the most (timecode, 59.94), plus one more if it covers what the first lacks."""
    usable = [s for s in sources if not s.missing and s.info.has_video and s.info.duration >= MIN_SECONDS]
    if not usable:
        raise ValueError(f"selftest needs a video clip of at least {MIN_SECONDS:.0f} s")
    first = max(usable, key=lambda s: (_has_tc(s) + _is_high_rate(s), _has_tc(s), -usable.index(s)))
    picks = [first]
    for prop in (_has_tc, _is_high_rate):
        if not any(prop(p) for p in picks):
            extra = next((s for s in usable if prop(s) and s not in picks), None)
            if extra:
                picks.append(extra)
    return picks[:2]


def make_plan(clips: list[Source]) -> dict:
    """Pieces at whole source frames, so the checklist can name the exact frame Resolve must show."""
    main = clips[0]
    r = main.info.fps
    dur = main.info.duration
    length = min(2.0, dur * 0.15)

    def at(share: float) -> tuple[float, float]:
        f0 = round(dur * share * float(r))
        f1 = f0 + round(length * float(r))
        return float(Fraction(f0) / r), float(Fraction(f1) / r)

    exact = {"tighten": False, "snap": False, "allow_repeat": True}
    a, b, c, d = at(0.08), at(0.32), at(0.56), at(0.78)
    items = [
        {"clip": main.id, "in": a[0], "out": a[1], "why": "1 plain cut", "punch": "none", **exact},
        {"clip": main.id, "in": b[0], "out": b[1], "why": f"2 punch-in {PUNCH}x", "punch": PUNCH, **exact},
        {"clip": main.id, "in": c[0], "out": c[1], "why": "3 muted", "punch": "none", "volume_db": "mute", **exact},
        {"black": 1.0, "why": "4 black gap"},
        {"clip": main.id, "in": d[0], "out": d[1], "why": "5 plain cut after the gap", "punch": "none", **exact},
    ]
    for extra in clips[1:]:
        er = extra.info.fps
        f0 = round(extra.info.duration * 0.2 * float(er))
        f1 = f0 + round(min(2.0, extra.info.duration * 0.3) * float(er))
        items.append(
            {
                "clip": extra.id,
                "in": float(Fraction(f0) / er),
                "out": float(Fraction(f1) / er),
                "why": "6 second clip",
                "punch": "none",
                **exact,
            }
        )
    half = round(0.5 * float(r)) / float(r)
    return {
        "schema": "roughcut.plan/1",
        "title": TITLE,
        "captions": "none",
        "items": items,
        "labels": [
            {
                "text": "SELFTEST LABEL",
                "at": {"clip": main.id, "t": a[0] + half, "item": 1},
                "dur": 1.0,
                "style": "note",
            }
        ],
        "markers": [{"at": {"clip": main.id, "t": b[0] + 2 * half, "item": 2}, "note": "SELFTEST marker"}],
    }


def _source_tc(src: Source, frame: int) -> str | None:
    info = src.info
    if not info.timecode:
        return None
    return frames_to_timecode(info.tc_frames + frame, info.fps, drop_frame=";" in info.timecode)


def _still(src: Source, frame: int, out: Path, width: int = 640) -> Path | None:
    """The source frame `frame`, straight from the original file."""
    r = src.info.fps
    t = float(Fraction(2 * frame - 1, 2) / r) if frame else 0.0  # half a frame early: lands on `frame`
    try:
        run(
            [
                "ffmpeg",
                "-y",
                "-v",
                "error",
                "-ss",
                f"{t:.6f}",
                "-i",
                src.path,
                "-map",
                "0:v:0",
                "-frames:v",
                "1",
                "-vf",
                f"scale={width}:-2",
                "-q:v",
                "3",
                str(out),
            ]
        )
    except RuntimeError as e:
        log.warning("could not save %s: %s", out.name, str(e).splitlines()[-1])
        return None
    return out


def checklist(tl: Timeline, clips: list[Source], out: Path, fcpxml_name: str, stills: bool = True) -> str:
    rate = tl.rate
    hour = nominal_fps(rate) * 3600

    def tc(frame: int) -> str:
        return f"`{frames_to_timecode(frame + hour, rate)}` (`{frames_to_timecode(frame, rate)}` from zero)"

    L = [
        "# RoughCut selftest: Resolve import check",
        "",
        f"Timeline: {tl.total_frames} frames, {tl.duration:.2f} s at {float(rate):.3f} fps. Should take two minutes.",
        "",
        "## Import",
        "",
        f"1. **File → Import → Timeline…**, pick `{fcpxml_name}`, keep *Automatically import source clips* ticked.",
        "2. In the viewer, turn on the source timecode overlay (viewer **⋯ → Show Timecode Overlay**, or the Data",
        "   Burn-In *Source Timecode*), so you can read which source frame is showing.",
        "3. Park on the first frame and note the timeline timecode: `00:00:00:00` in Resolve 21, `01:00:00:00` in",
        "   some older reports. Times below give both.",
        "",
    ]

    L += ["## Media pool", ""]
    for s in clips:
        info = s.info
        line = f"- [ ] `{s.name}`: {float(info.fps):.3f} fps, {info.width}x{info.height}"
        if info.timecode:
            line += f", **Start TC `{info.timecode}`**"
            if _is_high_rate(s):
                base = nominal_fps(info.fps)
                ff = int(info.timecode[-2:])
                line += (
                    f". If Resolve shows a different frame number (for example `{info.timecode[:-2]}{min(base - 1, ff * 2):02d}`), "
                    f"the camera's timecode track counts {base // 2} frames per second and every cut from this clip "
                    f"will be {ff} frames early: tell Claude"
                )
        else:
            line += ", no embedded timecode (Start TC `00:00:00:00`)"
        L.append(line)
    L.append("")

    L += ["## Cuts", "", "Park on the **first frame** of each clip and compare.", ""]
    n = 0
    for el in tl.elements:
        if isinstance(el, Black):
            L += [
                f"- [ ] {tc(el.tl_start)} **black gap**, {el.tl_dur} frames ({el.tl_dur / float(rate):.2f} s). "
                "Picture black, no sound.",
                "",
            ]
            continue
        pc: Piece = el
        n += 1
        last = pc.src_in_f + round(Fraction(pc.tl_dur) / rate * pc.src.info.fps) - 1
        src_tc = _source_tc(pc.src, pc.src_in_f)
        L.append(f"- [ ] {tc(pc.tl_start)} **{pc.why}**, {pc.tl_dur} frames")
        L.append(
            f"  - source `{pc.src.name}` frame {pc.src_in_f} (last frame shown: {last})"
            + (f", source timecode **`{src_tc}`**" if src_tc else f", {pc.src_in:.3f} s into the file")
        )
        if stills:
            still = _still(pc.src, pc.src_in_f, out / "frames" / f"cut_{n:02d}_frame_{pc.src_in_f}.jpg")
            if still:
                L.append(
                    f"  - should look exactly like `frames/{still.name}`"
                    + (" (before the zoom)" if pc.scale > 1.001 else "")
                )
        if pc.scale > 1.001:
            L.append(
                f"  - Inspector → Transform → Zoom **{pc.scale:.3f}** on both axes; the picture is visibly punched in"
            )
        if pc.volume_db is not None and pc.volume_db <= -90:
            L.append(
                "  - **silent**: Inspector → Volume at the bottom (-96 dB or lower); the clip before and after have sound"
            )
        elif pc.volume_db is not None:
            L.append(f"  - Inspector → Volume **{pc.volume_db:+.1f} dB** (dialogue levelling)")
        L.append("")

    L += ["## Label and marker", ""]
    for ov in tl.overlays:
        L.append(
            f"- [ ] Label “{ov.text}” on V2 from {tc(ov.tl_start)} for {ov.tl_dur} frames "
            f"(ends before {tc(ov.tl_start + ov.tl_dur)}). It is a separate clip you can move."
        )
    for mk in tl.markers:
        L.append(
            f"- [ ] Marker “{mk.note}” at {tc(mk.tl_frame)}: Resolve 21 drops markers from an FCPXML, so "
            "expect **none** in the Markers index. Then right-click the timeline in the Media Pool → Timelines → "
            f"Import → Timeline Markers from EDL…, pick `{Path(fcpxml_name).stem}_markers.edl`, and it should be there."
        )
    L += [
        "",
        "## Whole timeline",
        "",
        f"- [ ] Ends at {tc(tl.total_frames)}; {len(tl.pieces)} video clips and 1 gap on V1, no gaps you didn't expect.",
        "- [ ] No *Media Offline* frames.",
        f"- [ ] `{out.name}/RoughCut_selftest_preview.mp4` plays the same edit (it is rendered by ffmpeg from the same numbers).",
        "",
        "If anything is off, tell Claude which line and what you saw instead (timecode or frame count).",
        "",
    ]
    return "\n".join(L)


def run_selftest(
    ws: Workspace, footage: list[Path] | None = None, from_project: str | None = None, stills: bool = True
) -> dict[str, Path | None]:
    """Build the selftest timeline. Clips come from `footage` (files or folders) or an existing project."""
    if from_project:
        source = Project.load(ws, from_project)
        away = source.away_error()
        if away:
            raise ValueError(away[0].upper() + away[1:] + ".")
        pool = list(source.sources)
    else:
        from . import media

        pool = []
        for f in media.discover(list(footage or [])):
            try:
                pool.append(Source(id="", path=str(f), info=media.probe(f)))
            except media.ProbeError as e:
                log.warning("skipping %s: %s", f.name, e)
    picks = pick_clips(pool)

    root = ws.project_dir(PROJECT)
    plan_path = root / "plan.json"
    if (root / "project.json").exists():
        old = cachefile.read_json(plan_path)
        if not isinstance(old, dict) or old.get("title") != TITLE:
            raise ValueError(
                f"projects/{PROJECT} is a project of yours, and the selftest would replace it: rename that folder first"
            )
    proj = Project(name=PROJECT, root=root, workspace=ws, order="name")
    for k, s in enumerate(picks, start=1):
        proj.sources.append(Source(id=f"C{k:03d}", path=s.path, info=s.info))
    proj.footage = sorted({str(Path(s.path).parent) for s in proj.sources})
    root.mkdir(parents=True, exist_ok=True)
    cachefile.write_text(plan_path, json.dumps(make_plan(proj.sources), indent=1))
    proj.save()
    failed = pipeline.ingest(proj, transcribe=False) or {}
    if failed:
        raise RuntimeError("selftest clip could not be analysed: " + "; ".join(failed.values()))
    outputs = pipeline.build(proj, plan_path, reel=False)
    tl, _, _ = pipeline.check(proj, plan_path)
    fcp, report = outputs["fcpxml"], outputs["report"]
    assert fcp is not None and report is not None  # build always writes both
    out = fcp.parent
    (out / "frames").mkdir(exist_ok=True)
    report.write_text(checklist(tl, proj.sources, out, fcp.name, stills))
    return outputs
