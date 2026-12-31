"""Turn the analysis into something an editor (Claude or you) can read quickly:

- `analysis/footage.md`: every clip's transcript with times in seconds, pauses,
  camera cuts, loud non-speech moments, and low-confidence words marked `word?`.
- `analysis/sheets/<id>_NN.jpg`: contact sheets, one frame per shot plus one
  every few seconds in long shots, each labelled with its time and the words
  being said at that moment.
"""

from __future__ import annotations

import logging
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Any

from PIL import Image, ImageDraw

from . import cachefile, media, micsync
from .analyze import Analysis, SourceCache, analysis_error, load_analysis
from .broll import candidates
from .fonts import load_font
from .project import Project, Source
from .safety import own_file
from .scenes import coords, scene_of, scenes_for
from .scenes import lines as scene_lines
from .timebase import fmt_seconds
from .transcribe import Word, join_words

log = logging.getLogger("roughcut")

UTTERANCE_GAP = 0.6
SHOW_PAUSE = 0.6


def pack(project: Project, every: float = 4.0, sheets: bool = True) -> Path:
    out = project.analysis_dir
    (out / "sheets").mkdir(parents=True, exist_ok=True)
    lines = [
        f"# Footage: {project.name}",
        "",
        "Times are seconds from the start of each file (use them directly in plan.json).",
        "`word?` = low ASR confidence (check before quoting). `‖ 1.8s` = pause. "
        "`♪` = loud moment with no speech (laugh, cheer, music, traffic). `── cut ──` = camera cut inside the file. "
        '`~ filler?` = steady voice with no word on it (an "ummm" the transcript left out); '
        + (
            "tightening cuts it."
            if project.workspace.settings.audio_fillers
            else "left in, because `audio_fillers` is off in roughcut.toml: trim around it by hand if it should go."
        ),
        "`✗ left out` = a line the recogniser wrote where no voice was heard, so it is not in the transcript: "
        'usually its guess at a silence ("you.", "Thank you."), but listen if it reads like something said.',
        "`b-roll a–b: best c–d` = a stretch nobody talks over and the best-looking 1–3.5 s inside it, scored "
        "0–100 (higher is better): sharp = in focus, steady = no shake, exposure = no blown or crushed areas, "
        "smooth = even camera movement. Compare scores within a clip; across clips sharpness depends on the subject.",
        "Pictures: `overview_01.jpg` … in this folder show every clip at a glance (three frames each, 20 clips a "
        "page); `sheets/` has each clip's own sheets for a closer look.",
        "",
    ]
    total = 0.0
    talk = 0.0
    all_scenes = scenes_for(project)
    in_scene = scene_of(all_scenes)
    index = ["| clip | file | length | speech | shots | starts with |", "|---|---|---|---|---|---|"]
    body: list[str] = []
    unrecorded: list[str] = []
    said: list[tuple[str, float, str]] = []
    glance: dict[str, list[Any]] = {}
    glance_notes: dict[str, str] = {}
    for src in project.sources:
        if src.missing:
            body += [f"## {src.id} — {src.name} (MISSING: file moved or deleted)", ""]
            index.append(f"| {src.id} | {src.name} | missing | | | |")
            continue
        problem = analysis_error(project, src)
        if problem:
            body += [f"## {src.id} — {src.name} (NOT ANALYSED: {problem})", ""]
            index.append(f"| {src.id} | {src.name} | unreadable | | | |")
            continue
        a = load_analysis(project, src)
        total += a.duration
        talk += a.speech_ratio * a.duration
        sheet_paths = make_sheets(project, src, a, every, glance) if sheets else []
        if a.transcript.dropped is None and a.transcript.backend not in ("none", "sidecar"):
            unrecorded.append(src.id)
        body += clip_section(
            src,
            a,
            [p.relative_to(project.root).as_posix() for p in sheet_paths],
            [c.line() for c in candidates(project, src, a)],
            scene=in_scene[src.id].name if src.id in in_scene and len(all_scenes) > 1 else "",
            mic=micsync.describe(micsync.load_link(project, src)),
            settings=project.workspace.settings,
        )
        said += [
            (src.id, u[0].start, join_words(w.text for w in u)) for u in utterances(a.words, a.transcript.segments)
        ]
        first = join_words(w.text for w in a.words[:9])
        dark = a.shots and all(sh.luma < project.workspace.settings.dark_luma for sh in a.shots)
        glance_notes[src.id] = (
            f"{fmt_seconds(a.duration)} · "
            + (f"“{first[:40]}{'…' if len(first) > 40 else ''}”" if first else "no speech")
            + (" · dark" if dark else "")
        )
        index.append(
            f"| {src.id} | {src.name} | {fmt_seconds(a.duration)} | {a.speech_ratio:.0%} | {len(a.shots)} | "
            f"{('“' + first + '…”') if first else '(no speech)'} |"
        )
    lines += [
        f"{len(project.sources)} clips · {fmt_seconds(total)} total · {fmt_seconds(talk)} of speech",
        *_broll_line(project),
        "",
        *index,
        "",
        *(
            [
                f"Transcribed by an older RoughCut, which did not note the lines it left out: {', '.join(unrecorded)}. "
                f"To see them, transcribe again with `roughcut ingest {project.name} --force`.",
                "",
            ]
            if unrecorded
            else []
        ),
        *scene_section(project, all_scenes),
        *mic_section(project),
        *repeats_section(said),
        *body,
    ]
    if sheets:
        make_overview(project, glance, glance_notes)
    path = out / "footage.md"
    cachefile.write_text(path, "\n".join(lines))
    return path


REPEAT_WORDS = 5  # shorter lines ("okay let's go") come back all the time and mean nothing
REPEAT_LIKE = 85  # how alike two lines are to count as one, 0-100
REPEAT_SHOW = 40


def repeated_lines(said: Sequence[tuple[str, float, str]]) -> list[tuple[str, list[tuple[str, float]]]]:
    """Lines said (nearly) alike in more than one clip: (text, [(clip, start)]), most repeated first."""
    from rapidfuzz import fuzz

    from .transcribe import normalize

    groups: list[tuple[str, list[tuple[str, float]], str]] = []  # words, places, text as first said
    exact: dict[str, int] = {}
    by_words: dict[tuple[str, ...], list[int]] = {}  # three words in a row -> groups that have them
    for clip, start, text in said:
        key = normalize(text)
        words = key.split()
        if len(words) < REPEAT_WORDS:
            continue
        runs = {tuple(words[i : i + 3]) for i in range(len(words) - 2)}
        g = exact.get(key)
        if g is None:
            near = sorted({n for r in runs for n in by_words.get(r, ())})
            g = next((n for n in near if fuzz.ratio(groups[n][0], key) >= REPEAT_LIKE), None)
        if g is None:
            g = len(groups)
            groups.append((key, [], text))
            for r in runs:
                by_words.setdefault(r, []).append(g)
        exact[key] = g
        groups[g][1].append((clip, start))
    found = [(text, places) for _key, places, text in groups if len({c for c, _t in places}) > 1]
    return sorted(found, key=lambda f: -len(f[1]))


def repeats_section(said: Sequence[tuple[str, float, str]]) -> list[str]:
    found = repeated_lines(said)
    if not found:
        return []
    out = [
        "## Said in more than one clip",
        "",
        "The same line, or nearly, in different clips. Pick the best take; the draft only compares takes inside one clip.",
        "",
    ]
    for text, places in found[:REPEAT_SHOW]:
        short = text if len(text) <= 80 else text[:79] + "…"
        where = ", ".join(f"{c} {t:.1f}" for c, t in places[:12])
        more = f" and {len(places) - 12} more" if len(places) > 12 else ""
        out.append(f"- “{short}”: {where}{more}")
    if len(found) > REPEAT_SHOW:
        out.append(f"- … and {len(found) - REPEAT_SHOW} more lines")
    return [*out, ""]


def mic_section(project: Project) -> list[str]:
    rows = micsync.report(project)
    if not rows:
        return []
    return [
        "## Separate audio",
        "",
        "Audio files found in the footage folder, lined up with the clips they were recording during. "
        "Transcripts come from whichever of the two is cleaner. Where that is the mic and someone talks, "
        "the timeline plays the mic too, with the camera clip muted under it (report.md says for which "
        "clips, and why not for the others).",
        "",
        *rows,
        "",
    ]


def scene_section(project: Project, all_scenes: list) -> list[str]:
    if not all_scenes:
        return []
    located = sum(1 for sc in all_scenes for src in sc.clips if src.info.gps)
    clips = sum(len(sc.clips) for sc in all_scenes)
    how = (
        "capture time and GPS position"
        if located == clips
        else f"capture time (GPS position on {located} of {clips} clips)"
        if located
        else "capture time only (no clip has a GPS position)"
    )
    return [
        "## Scenes",
        "",
        f"Clips shot in one place at one time, from {how}. A scene called `Scene N` or `Scene N, lat lon` "
        f'has no name yet: look at its clips, then `roughcut scenes {project.name} --name N "the place"`. '
        "The draft uses scenes as sections, chapters and place labels.",
        "",
        *scene_lines(all_scenes),
        "",
    ]


def _broll_line(project: Project) -> list[str]:
    """What there is to cut to when nobody talks: the number an honest target length starts from."""
    from .broll import usable

    bright, dark = usable(project)
    if not bright and not dark:
        return []
    secs = sum(c.end - c.start for c in bright)
    line = f"b-roll: {fmt_seconds(secs)} in {len(bright)} stretch{'es' if len(bright) != 1 else ''} nobody talks over"
    if dark:
        line += f", and {len(dark)} more too dark to use"
    return [line]


def clip_section(
    src: Source,
    a: Analysis,
    sheets: list[str],
    broll: Sequence[str] = (),
    scene: str = "",
    mic: str = "",
    settings=None,
) -> list[str]:
    info = src.info
    when = ""
    if info.creation_time:
        try:
            when = datetime.fromisoformat(info.creation_time).strftime("%Y-%m-%d %H:%M UTC · ")
        except ValueError:
            pass
    fps = float(info.fps)
    flags = []
    if info.width < info.height:
        flags.append("portrait")
    if info.variable_rate:
        flags.append("VFR")
    if not info.has_audio:
        flags.append("no audio")
    if info.hdr:
        flags.append(f"HDR ({info.hdr})")
    dark = [s for s in a.shots if s.luma < 35]
    head = (
        f"{when}{a.duration:.1f}s ({fmt_seconds(a.duration)}) · {fps:.3f} fps · {info.width}x{info.height}"
        f" · speech {a.speech_ratio:.0%} · {len(a.shots)} shot{'s' if len(a.shots) != 1 else ''}"
    )
    if a.speech_lufs is not None:
        head += f" · talking {a.speech_lufs:.0f} LUFS"
    if flags:
        head += " · " + ", ".join(flags)
    if scene:
        head += f" · scene: {scene}"
    if info.gps:
        head += f" · {coords(info.gps)}"
    out = [f"## {src.id} — {src.name}", head]
    if mic:
        out.append(mic)
    if sheets:
        out.append("sheets: " + ", ".join(sheets))
    if dark:
        out.append("dark shots: " + ", ".join(f"{s.start:.1f}–{s.end:.1f}" for s in dark))
    out += list(broll)
    out.append("")
    out += timeline_lines(a, settings)
    out.append("")
    return out


def timeline_lines(a: Analysis, settings=None) -> list[str]:
    """Merge utterances, pauses, cuts and loud events into one chronological list."""
    from .config import Settings
    from .transcribe import normalize

    settings = settings or Settings()
    fillers = {normalize(f) for f in settings.fillers}
    events: list[tuple[float, int, str]] = []
    for i, shot in enumerate(a.shots):
        motion = "still" if shot.motion < 2 else ("moving" if shot.motion < 8 else "fast motion")
        desc = f"shot {i + 1}: {shot.start:.1f}–{shot.end:.1f}s, {motion}, brightness {shot.luma:.0f}"
        if i == 0:
            if len(a.shots) > 1:
                events.append((0.0, -1, f"── {desc} ──"))
            continue
        events.append((shot.start, 0, f"── cut {shot.start:.2f} · {desc} ──"))
    for s, e, db in a.loud:
        events.append((s, 1, f"   ♪ {s:.1f}–{e:.1f} loud, no speech ({db:.0f} dB)"))
    for s, e in a.free_hums(fillers):  # the same test the build cuts by
        events.append((s, 1, f"   ~ {s:.1f}–{e:.1f} filler?" + ("" if settings.audio_fillers else " (left in)")))
    for d in a.transcript.dropped or []:
        events.append((d.start, 3, f"   ✗ [{d.start:.2f}–{d.end:.2f}] left out: “{d.text}” ({d.reason})"))
    utts = utterances(a.words, a.transcript.segments)
    prev_end = None
    for utt in utts:
        start, end = utt[0].start, utt[-1].end
        if prev_end is not None and start - prev_end >= SHOW_PAUSE:
            events.append((prev_end + 0.001, 2, f"   ‖ {start - prev_end:.1f}s"))
        text = join_words(_word(w) for w in utt)
        events.append((start, 3, f"[{start:.2f}–{end:.2f}] {text}"))
        prev_end = end
    if not utts:
        events.append((0.0, -2, "(no speech)"))
    events.sort(key=lambda e: (e[0], e[1]))
    return [e[2] for e in events]


def _word(w: Word) -> str:
    return f"{w.text}?" if w.prob < 0.5 else w.text


def utterances(words: list[Word], segments: list[list[int]], gap: float = UTTERANCE_GAP) -> list[list[Word]]:
    """Group words into utterances: split on ASR segment boundaries and on pauses >= gap."""
    seg_of = {}
    for k, seg in enumerate(segments):
        for i in seg:
            seg_of[i] = k
    out: list[list[Word]] = []
    for i, w in enumerate(words):
        if out and (w.start - words[i - 1].end < gap) and seg_of.get(i) == seg_of.get(i - 1):
            out[-1].append(w)
        else:
            out.append([w])
    return out


def sample_times(a: Analysis, every: float) -> list[float]:
    """One frame per shot (its middle), plus one every `every` seconds within long shots."""
    times: list[float] = []
    for shot in a.shots:
        d = shot.duration
        if d <= 0:
            continue
        n = max(1, int(d // every))
        step = d / n
        times += [shot.start + step * (k + 0.5) for k in range(n)]
    return [round(min(t, a.duration - 0.05), 2) for t in times]


def shot_marks(a: Analysis, times: list[float]) -> set[int]:
    """Which of the sampled frames (by position in `times`) is the first one shown of its shot."""
    seen: set[float] = set()
    out: set[int] = set()
    for i, t in enumerate(times):
        shot = a.shot_at(t)
        if shot is not None and shot.start not in seen:
            seen.add(shot.start)
            out.add(i)
    return out


OVERVIEW_ROWS = 10  # clips down a page, two across: 20 clips an image


def make_overview(project: Project, glance: dict[str, list[Any]], notes: dict[str, str]) -> list[Path]:
    """Every clip at a glance: three frames each, 20 clips a page, in footage order. For a project
    of a hundred clips this is what gets looked at first; a clip's own sheets are the closer look."""
    folder = project.analysis_dir
    for old in folder.glob("overview_*.jpg"):
        old.unlink()
    ids = [src.id for src in project.sources if src.id in glance]
    if len(ids) < 2:
        return []  # one clip: its own sheet is the overview
    tw = max(32, project.workspace.settings.sheet_thumb_width * 2 // 3)
    th = tw * 9 // 16
    gap, head = 4, 20
    block_w, block_h = 3 * (tw + gap) + 10, th + head + 8
    font, small = load_font(None, 14), load_font(None, 12)
    per_page = 2 * OVERVIEW_ROWS
    paths = []
    for k in range(0, len(ids), per_page):
        page = ids[k : k + per_page]
        rows = (len(page) + 1) // 2
        sheet = Image.new("RGB", (2 * block_w + 6, rows * block_h + 6), (18, 18, 18))
        draw = ImageDraw.Draw(sheet)
        for j, cid in enumerate(page):
            x0 = 6 + (j % 2) * block_w
            y0 = 6 + (j // 2) * block_h
            draw.text((x0 + 2, y0 + 2), cid, fill=(255, 220, 0), font=font)
            draw.text((x0 + 50, y0 + 3), notes.get(cid, ""), fill=(210, 210, 210), font=small)
            for n, (t, img) in enumerate(glance[cid]):
                small_img = img.copy()
                small_img.thumbnail((tw, th))
                x = x0 + n * (tw + gap)
                sheet.paste(small_img, (x + (tw - small_img.width) // 2, y0 + head + (th - small_img.height) // 2))
                stamp = f"{t:.1f}s"
                draw.rectangle([x, y0 + head, x + 6 + 7 * len(stamp), y0 + head + 15], fill=(0, 0, 0))
                draw.text((x + 3, y0 + head + 1), stamp, fill=(255, 220, 0), font=small)
        path = folder / f"overview_{k // per_page + 1:02d}.jpg"
        sheet.save(own_file(path), quality=82)
        paths.append(path)
    return paths


def make_sheets(
    project: Project, src: Source, a: Analysis, every: float, glance: dict[str, list[Any]] | None = None
) -> list[Path]:
    """The clip's contact sheets. `glance` is given three of its frames (start, middle, end), each
    `(seconds, image)`, for the overview pages."""
    s = project.workspace.settings
    cache = SourceCache(project, src)
    video = cache.proxy or Path(src.path)
    if not src.info.has_video:
        return []
    times = sample_times(a, every)
    per_sheet = s.sheet_columns * s.sheet_rows
    tw = s.sheet_thumb_width
    box = (tw, tw * 9 // 16)

    def thumb(t: float):
        img = media.grab_frames(video, [t], tw)[0]
        img.thumbnail(box)  # portrait frames fit the same 16:9 cell
        return img

    with ThreadPoolExecutor(max_workers=4) as pool:
        thumbs = list(pool.map(thumb, times))
    if glance is not None and times:
        picks = sorted({0, len(times) // 2, len(times) - 1})
        glance[src.id] = [(times[i], thumbs[i]) for i in picks]
    marks = shot_marks(a, times)  # the first frame shown of every shot, however short
    font = load_font(None, 15)
    small = load_font(None, 13)
    paths = []
    for k in range(0, len(times), per_sheet):
        chunk = list(zip(times[k : k + per_sheet], thumbs[k : k + per_sheet]))
        th = max(img.height for _, img in chunk)
        cell_h = th + 40
        cols = min(s.sheet_columns, len(chunk))  # a short clip's sheet is as wide as its frames
        rows = (len(chunk) + cols - 1) // cols
        sheet = Image.new("RGB", (cols * (tw + 6) + 6, rows * (cell_h + 6) + 6), (18, 18, 18))
        draw = ImageDraw.Draw(sheet)
        for j, (t, img) in enumerate(chunk):
            x = 6 + (j % cols) * (tw + 6)
            y = 6 + (j // cols) * (cell_h + 6)
            sheet.paste(img, (x + (tw - img.width) // 2, y + (th - img.height) // 2))
            label = f"{src.id} {t:.1f}s"
            draw.rectangle([x, y, x + 8 + 9 * len(label), y + 20], fill=(0, 0, 0))
            draw.text((x + 4, y + 2), label, fill=(255, 220, 0), font=font)
            said = join_words(w.text for w in a.words_in(t - 1.2, t + 1.2))
            if said:
                said = said if len(said) <= 44 else said[:43] + "…"
                draw.text((x + 2, y + th + 4), f"“{said}”", fill=(210, 210, 210), font=small)
            shot = a.shot_at(t)
            if shot and k + j in marks:
                draw.text(
                    (x + 2, y + th + 21), f"shot {shot.start:.1f}–{shot.end:.1f}s", fill=(120, 170, 255), font=small
                )
        path = project.analysis_dir / "sheets" / f"{src.id}_{k // per_sheet + 1:02d}.jpg"
        sheet.save(own_file(path), quality=82)
        paths.append(path)
    return paths
