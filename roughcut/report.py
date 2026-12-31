"""report.md: what was built, why, what needs a human look, and how it compares to your taste."""

from __future__ import annotations

from collections import defaultdict
from pathlib import Path
from typing import Any

from . import frames
from .build import Black, Timeline
from .metrics import compare, pace_lines
from .timebase import fmt_seconds, frames_to_timecode


def _cell(text: str) -> str:
    """Text for one table cell: on one line, and without ending the cell."""
    return " ".join(text.split()).replace("|", "\\|")


def _tc(tl: Timeline, frames: int) -> str:
    return frames_to_timecode(frames, tl.rate)


def cut_frames(tl: Timeline, clip: str, start: float, end: float) -> list[int]:
    """Timeline frames of the cut(s) left by removing clip[start:end]: where the piece that
    resumes after it begins (or, when the removal ran to the end of a range, where the piece
    before it ends). More than one if that part of the clip is used more than once."""
    after = [p.tl_start for p in tl.pieces if p.clip == clip and abs(p.src_in - end) < 0.06]
    if after:
        return sorted(after)
    return sorted(p.tl_start + p.tl_dur for p in tl.pieces if p.clip == clip and abs(p.src_out - start) < 0.06)


def filler_check_lines(tl: Timeline) -> list[str]:
    """Possible fillers that were left in because a word sits on them. Each has a REVIEW marker."""
    rows = []
    for chk in tl.filler_checks:
        frames = [
            p.tl_start + min(p.tl_dur - 1, round((chk.start - p.src_in) * float(tl.rate)))
            for p in tl.pieces
            if p.clip == chk.clip and p.src_in <= chk.start < p.src_out
        ]
        for f in frames:
            rows.append((f, f"| {chk.clip} | {chk.start:.2f}–{chk.end:.2f}s | “{chk.word}” | {_tc(tl, f)} |"))
    if not rows:
        return []
    return [
        "### Possible fillers left in",
        "",
        'A steady "uhh"-like sound inside a word that is much longer than its letters. It could be a filler '
        "run into the word or just a slow word, so it was not cut. Each has a REVIEW marker in the timeline.",
        "",
        "| clip | source time | inside | marker at |",
        "|---|---|---|---|",
        *[row for _f, row in sorted(rows)],
        "",
    ]


def left_out_lines(tl: Timeline) -> list[str]:
    """Transcript lines dropped as silence that the edit touched, so real speech can be caught here."""
    if not tl.left_out_lines:
        return []
    rows = []
    for d in tl.left_out_lines:
        frames = [
            p.tl_start + max(0, min(p.tl_dur - 1, round((d.start - p.src_in) * float(tl.rate))))
            for p in tl.pieces
            if p.clip == d.clip and p.src_in < d.end and d.start < p.src_out
        ]
        frames = frames or cut_frames(tl, d.clip, d.start, d.end)
        if not frames:  # inside a longer cut: the piece that picks up after it
            frames = [p.tl_start for p in tl.pieces if p.clip == d.clip and p.src_in >= d.end][:1]
        at = ", ".join(_tc(tl, f) for f in sorted(frames)) or "(not in the edit)"
        said = _cell(d.text)
        rows.append(
            (
                min(frames, default=1 << 60),
                f"| {d.clip} | {d.start:.2f}–{d.end:.2f}s | “{said}” | {d.reason} | {d.fate} | {at} |",
            )
        )
    return [
        "## Lines left out of the transcript",
        "",
        "The recogniser wrote these inside ranges this edit uses, but they were dropped (see why). The edit "
        "treated them as silence: no caption, and tightening may have cut them. If one was really said, "
        "listen at the time given and ask for it back by clip + time.",
        "",
        "| clip | source time | text | why dropped | in the edit | look at |",
        "|---|---|---|---|---|---|",
        *[row for _f, row in sorted(rows)],
        "",
    ]


def filler_lines(tl: Timeline) -> list[str]:
    """Every filler that was cut, with where it was in the clip and where the cut is in the edit,
    so each one can be checked in the preview or brought back by clip + time."""
    fillers = [r for r in tl.removed if r.reason.startswith("filler")]
    if not fillers:
        return []
    L = [
        "### Fillers removed",
        "",
        "Source time is in the clip; the cut is where to look in the preview or in Resolve.",
        "",
        "| clip | source time | removed | what | cut at |",
        "|---|---|---|---|---|",
    ]
    for r in sorted(fillers, key=lambda r: (cut_frames(tl, r.clip, r.start, r.end) or [1 << 60])[0]):
        at = ", ".join(_tc(tl, f) for f in cut_frames(tl, r.clip, r.start, r.end)) or "(not in the edit)"
        L.append(
            f"| {r.clip} | {r.start:.2f}–{r.end:.2f}s | {r.end - r.start:.2f}s | "
            f"{r.reason.removeprefix('filler').strip() or 'filler'} | {at} |"
        )
    L.append("")
    return L


def loudness_lines(tl: Timeline) -> list[str]:
    """The "Dialogue loudness" section: one row per clip, with the limit it hit, if any."""
    if not tl.gains:
        return []
    L: list[str] = []
    L += [
        "## Dialogue loudness",
        "",
        "One gain per clip so talking lands near the target (measured on speech only, BS.1770 gated). "
        "It is the clip volume in Resolve; change it there like any other. A gain is held back by two "
        "limits: the largest change allowed, and the clip's own true peak, which must stay at or under the "
        "ceiling. ⚑ marks clips that hit one, so their talking is off the target.",
        "",
        "| clip | talking | true peak | gain | lands at | limit hit |",
        "|---|---|---|---|---|---|",
    ]
    limits = {"gain": "⚑ gain limit", "peak": "⚑ true-peak ceiling"}
    for g in sorted(tl.gains.values(), key=lambda g: (g.clip, g.mic)):
        peak = "" if g.peak is None else f"{g.peak:.1f} dBTP"
        clip = f"{g.clip} (mic)" if g.mic else g.clip
        if g.lufs is None:
            L.append(f"| {clip} | no speech | {peak} | unchanged | | |")
        else:
            L.append(
                f"| {clip} | {g.lufs:.1f} LUFS | {peak} | {g.gain_db:+.1f} dB | "
                f"{g.lufs + g.gain_db:.1f} LUFS | {limits.get(g.limit, '')} |"
            )
    if any(g.mic for g in tl.gains.values()):
        L += ["", "(mic): measured on the separate mic's recording, and applied to its clip in Resolve."]
    L.append("")
    return L


def mic_lines(tl: Timeline) -> list[str]:
    """The "Separate mic" section: which clips play a mic's recording in the timeline, which keep
    the camera's sound and why, and how to go back."""
    if not tl.mics:
        return []
    playing = {p.clip for p in tl.pieces if p.mic is not None}
    L = ["## Separate mic", "", "| clip | audio file | the timeline plays | |", "|---|---|---|---|"]
    for clip, (name, why) in sorted(tl.mics.items()):
        if clip in playing:
            L.append(f"| {clip} | {name} | **the mic** | the camera clip is still there, muted |")
        else:
            L.append(
                f"| {clip} | {name} | the camera | {why or 'in this edit it is only under voiceover lines, or muted'} |"
            )
    if playing:
        L += [
            "",
            "Where the timeline plays the mic, its recording is a clip of its own under the picture, on its own "
            "audio track (`mic · …`), at the level the table above gives, and the camera clip's volume is at "
            "-96 dB. To go back to the camera's sound for one clip in Resolve: delete the mic clip and set the "
            "camera clip's volume to 0. For the whole edit: `mic_in_timeline = false` in roughcut.toml, and build "
            "again. A piece under a voiceover line keeps the camera's sound, lowered as always: there the clip is "
            "a picture and the sound of its place. The preview plays what the timeline plays.",
            "",
            "**Not seen in Resolve yet.** The mic is lined up to within half a frame, and in Resolve 21 a clip "
            "written this way (the voiceover) played in the right place. Lip sync on a mic clip is the one thing "
            "nobody has looked at: play the first one and watch the mouth. If it is off, say by how much.",
        ]
    L.append("")
    return L


def _style_name(style: str | dict[str, Any]) -> str:
    if isinstance(style, str):
        return style
    changed = ", ".join(k for k in style if k != "preset")
    return (
        f"{style['preset']} (changed: {changed})"
        if style.get("preset") and changed
        else style.get("preset", "own style")
    )


def first_pass_lines(project) -> list[str]:
    """The question the edit answers, how it is told, and what the editor assumed without asking."""
    from . import mode, storyboard

    try:
        sb = storyboard.load(project)
    except storyboard.StoryboardError:
        sb = None
    how = mode.read(project)
    if sb is None and how is None:
        return []
    out = []
    if sb is not None:
        out += [f"**The question:** {sb.question}", ""]
    if how is not None:
        told = "with your voiceover" if how == "voiceover" else "without a voiceover"
        out += [f"Edited {told} (`roughcut mode {project.name}` changes that; each mode keeps its own plan).", ""]
    if sb is not None and sb.confirmed:
        out += ["## What you told me", ""] + [f"- {a}" for a in sb.confirmed] + [""]
    if sb is not None and sb.assumed(how):
        out += ["## Assumptions", "", "Decided without asking. Say which to change.", ""]
        out += [f"- {a}" for a in sb.assumed(how)] + [""]
    return out


def voiceover_lines(project, tl: Timeline) -> list[str]:
    """Where the voiceover stands in this version, and what it changed in the edit."""
    if not tl.voice and not tl.voice_notes:
        return []
    rate = float(tl.rate)
    said = sum(v.tl_dur for v in tl.voice) / rate
    recorded = [v for v in tl.voice if v.state == "recorded"]
    waiting = len(tl.voice) - len(recorded)
    wpm = project.workspace.settings.voiceover_wpm
    L = ["## Voiceover", ""]
    if tl.carry_over:
        L += [f"**{tl.carry_over}**", ""]
    head = f"{len(tl.voice)} line{'s' if len(tl.voice) != 1 else ''}, {fmt_seconds(said)} of voice. "
    if not recorded:
        head += (
            f"None recorded yet: each line has the time it takes to read at {wpm:g} words a minute, and the "
            "pictures under it are sized to that. The Resolve timeline has those pictures and no voice yet."
        )
    elif waiting:
        head += f"{len(recorded)} recorded; {waiting} still at the reading speed of {wpm:g} words a minute."
    else:
        unread = [str(ln.number) for ln in tl.script.values() if ln.unrecorded]
        head += (
            f"Line {', '.join(unread)} not recorded, and left out; the rest is recorded: "
            if unread
            else "All recorded: "
        ) + "the pictures are timed to your reading, and your voice is not stretched or squeezed."
    if recorded:
        quiet = max((ln.quiet_by for ln in tl.script.values() if ln.file is not None), default=0.0)
        level = (
            f"about {quiet:g} dB under the dialogue target, because its loudest moments leave no room to turn it up "
            '(see "Check these")'
            if quiet > 0
            else "levelled to the dialogue target"
        )
        head += (
            f" The voice is on its own audio track in the Resolve timeline, {level}; camera sound and music are "
            "lowered under it."
        )
    L += [head, ""]
    if any(v.scratch for v in tl.voice):
        L += [
            "The voice in the preview is a computer reading, there to judge the timing. It is in the preview only: "
            "the Resolve timeline does not contain it.",
            "",
        ]
    L += ["| line | at | time | items under it | |", "|---|---|---|---|---|"]
    for v in tl.voice:
        state = "to record"
        if v.state == "recorded":
            state = {
                "changed": f"recorded, worded differently: “{_cell(v.heard)}”",
                "uncertain": f"**uncertain, check it**: “{_cell(v.heard)}”",
            }.get(v.match, "recorded")
        if v.short:
            state += f" · **no picture for {v.short / rate:.1f} s**"
        items = ", ".join(str(i) for i in v.items)
        L.append(f"| {v.line} | {_tc(tl, v.tl_start)} | {v.tl_dur / rate:.1f} s | {items} | {state} |")
    voiced = {v.line for v in tl.voice}
    for ln in tl.script.values():  # every line of the script has a row: none goes missing without a word
        if ln.number in voiced:
            continue
        fate = (
            f"shown as text: “{_cell(ln.card)}”"
            if ln.use == "card"
            else "**not recorded: left out**"
            if ln.unrecorded
            else "left out (the plan skips it)"
            if ln.use == "skip"
            else "no pictures in the plan"
        )
        L.append(f"| {ln.number} | | | | {fate} |")
    L.append("")
    if tl.voice_notes:
        L += ["Changed to fit the voice:", ""] + [f"- {n}" for n in tl.voice_notes] + [""]
    L += _unused_speech(project)
    if waiting:
        L += [
            f"To record: open `projects/{project.name}/recording-page.html`, read the lines, and put the recording "
            f"in `projects/{project.name}/voiceover/` (one long take or many files, in any order, retakes welcome).",
            "",
        ]
    return L


def _unused_speech(project) -> list[str]:
    """What was said in the recordings and is in no take that is used (retakes and false starts aside)."""
    from . import recording

    takes = recording.load(project)
    rest = [
        u
        for u in (takes or {}).get("unused", [])
        if isinstance(u, dict) and not str(u.get("why", "")).startswith(("an earlier take", "a false start"))
    ]
    if not rest:
        return []
    return [
        "Said in the recording but not used:",
        "",
        *[
            f"- `{u.get('file')}` at {fmt_seconds(float(u.get('in', 0)))}: “{_cell(str(u.get('heard', '')))}” ({u.get('why')})"
            for u in rest
        ],
        "",
    ]


def write_report(
    project,
    tl: Timeline,
    path: Path,
    outputs: dict[str, Path | None],
    metrics: dict,
    targets: dict,
    origin: dict,
    unused: list,
    fonts_missing: list[str],
    ranges: dict[str, list[float]] | None = None,
    unchecked: dict[str, str] | None = None,
) -> Path:
    L: list[str] = [f"# {tl.title}", ""]
    pieces = tl.pieces
    L += [
        f"**{fmt_seconds(tl.duration)}** long · {len(pieces)} shots from "
        f"{len({p.clip for p in pieces})} clips · {float(tl.rate):.3f} fps · {tl.width}x{tl.height}",
        "",
    ]

    L += first_pass_lines(project)
    L += voiceover_lines(project, tl)
    L += ["## Files", ""]
    names = {
        "page": "the recording page, in the project folder: every line with its pictures, and a script-only view",
        "fcpxml": "Resolve timeline",
        "srt": "captions (subtitle track)",
        "markers": "the notes as timeline markers for Resolve (step 3 below)",
        "chapters": "YouTube chapters",
        "preview": "preview of the edit",
        "reel": "everything left out, labelled with clip + time",
        "stats": "machine-readable stats",
    }
    for k, p in outputs.items():
        if p:
            L.append(f"- `{p.name}` — {names.get(k, k)}")
    L.append("")

    fcp, srt = outputs.get("fcpxml"), outputs.get("srt")
    L += [
        "## Import into DaVinci Resolve",
        "",
        f"1. **File → Import → Timeline…** and pick `{fcp.name if fcp else 'timeline.fcpxml'}`.",
        "   Keep *Automatically import source clips into media pool* ticked. If Resolve asks, set the timeline",
        f"   frame rate to {float(tl.rate):.3f} fps.",
        "2. Clips link to your original files (full quality, nothing re-encoded). Labels sit on V2 as normal",
        "   clips you can move, trim or delete; music (if any) is on its own audio track.",
    ]
    edl = outputs.get("markers")
    if tl.markers and edl:
        L += [
            f"3. Notes: Resolve leaves them out of the timeline file, so they are in `{edl.name}`. In the Media",
            "   Pool, right-click the timeline you just imported → **Timelines → Import → Timeline Markers from",
            "   EDL…** and pick it. REVIEW notes come in red, repeated footage yellow, your own markers blue; the",
            "   note is the marker's text. Its timecodes count from 00:00:00:00, which is where an imported",
            "   timeline starts in Resolve 21: if yours starts elsewhere, set **Timelines → Starting Timecode…**",
            "   to 00:00:00:00 first. The same notes are listed under **Markers** below.",
        ]
    elif tl.markers:
        L += [
            "3. Resolve does not show the notes from this file as markers. They are listed under **Markers** below:",
            "   go through them by timecode. An imported timeline starts at 00:00:00:00 in Resolve 21, so these",
            "   are the timecodes you see there.",
        ]
    else:
        L.append("3. There are no notes to go through in this edit.")
    if srt:
        first = round(tl.captions[0].start * float(tl.rate)) if tl.captions else 0
        L += [
            f"4. Captions: **File → Import → Subtitle…**, pick `{srt.name}`. In the Media Pool, right-click it and",
            "   choose **Insert Selected Subtitles to Timeline Using Timecode** (right if the timeline starts at",
            f"   00:00:00:00). Or drag it so that it starts at **{_tc(tl, first)}** of the edit, where the first caption",
            "   is said: dropped at the very start, every caption would be early. Restyle on the subtitle track.",
        ]
    L += [
        "",
        "Tip: select all audio edit points and press **Shift+T** to add short audio crossfades if any cut pops.",
        "",
    ]

    issues = list(tl.warnings)
    if fonts_missing:
        issues.append("fonts not installed, labels used a fallback: " + ", ".join(sorted(set(fonts_missing))))
    # An upright clip with blurred sides was rendered to fill the frame: nothing is pillarboxed there.
    blurred = {id(p) for p in pieces if p.frame is not None and p.frame.kind == "blur"}
    portrait = sorted({p.clip for p in pieces if p.src.info.width < p.src.info.height and id(p) not in blurred})
    if portrait and tl.width > tl.height:
        issues.append(
            f"portrait clips in a landscape timeline ({', '.join(portrait)}): Resolve will pillarbox them; "
            'give the item `"frame": "blur"` for blurred sides, or scale them in Resolve'
        )
    vfr = sorted({p.clip for p in pieces if p.src.info.variable_rate})
    if vfr:
        issues.append(
            f"variable-frame-rate clips ({', '.join(vfr)}): conformed to "
            f"{', '.join(sorted({p.src.info.rate for p in pieces if p.src.info.variable_rate}))} fps; "
            "check sync on long takes"
        )
    if issues:
        L += ["## Check these", ""] + [f"- {w}" for w in issues] + [""]

    pace = pace_lines(tl, metrics)
    if pace:
        L += ["## Pace", "", *pace, ""]

    from .metrics import METRICS, audio_notes, label_for, unchecked_lines

    rows = compare(metrics, targets, ranges)
    left_out = unchecked_lines(unchecked or {})
    if rows or left_out:
        keys = {label_for(k): k for k in METRICS}
        L += ["## Style check (your edit vs your taste)", ""]
        if rows:
            L += ["| metric | this edit | target | | from |", "|---|---|---|---|---|"]
        for label, ours, target, verdict in rows:
            flag = "✓" if verdict == "ok" else f"**{verdict}**"
            L.append(f"| {label} | {ours} | {target} | {flag} | {origin.get(keys.get(label, ''), '')} |")
        L += [""] + [f"- Left out: {n}." for n in left_out]
        L += [f"- {n}" for n in audio_notes(targets)] + [""]

    L += ["## Timeline", "", "| # | at | len | clip | source | why | |", "|---|---|---|---|---|---|---|"]
    above = 0  # item number of the row above: only a later piece of the same item goes without its why
    for el in tl.elements:
        at = _tc(tl, el.tl_start)
        same_item, above = el.item == above, el.item
        ln = f"{el.tl_dur / float(tl.rate):.1f}s"
        if isinstance(el, Black):
            what = f"card: “{_cell(el.card)}”" if el.card else "**no picture**" if el.short_for else "black"
            L.append(f"| {el.item} | {at} | {ln} | — | {what} | {_cell(el.why)} | |")
            continue
        flags = []
        if el.scale > 1.001:
            flags.append(f"{el.scale:.2f}x")
        if el.volume_db is not None:
            flags.append("muted" if el.volume_db <= -90 else f"{el.volume_db:+.1f} dB")
        if el.review:
            flags.append("⚑ " + _cell(el.review))
        why = "" if same_item else _cell(el.why)
        L.append(
            f"| {el.item} | {at} | {ln} | {el.clip} | {el.src_in:.2f}–{el.src_out:.2f} | {why} | {' · '.join(flags)} |"
        )
    L.append("")

    L += loudness_lines(tl)
    L += mic_lines(tl)

    framed = frames.notes(tl)
    if framed:
        L += ["## Frame treatments", "", *framed, ""]

    if tl.overlays:
        L += (
            ["## Labels", ""]
            + [
                f"- {_tc(tl, ov.tl_start)} ({ov.tl_dur / float(tl.rate):.1f}s) “{' / '.join(ov.text.split(chr(10)))}” · "
                f"{'text card, ' if ov.card else ''}{_style_name(ov.style)}"
                for ov in tl.overlays
            ]
            + [""]
        )
    if tl.markers:
        L += ["## Markers", ""] + [f"- {_tc(tl, m.tl_frame)} {m.note}" for m in tl.markers] + [""]

    if tl.removed:
        by_reason: dict[str, float] = defaultdict(float)
        for r in tl.removed:
            kind = "pauses" if "pause" in r.reason else ("fillers" if "filler" in r.reason else r.reason)
            by_reason[kind] += r.end - r.start
        L += [
            "## Tightened",
            "",
            "Removed inside the kept ranges: "
            + ", ".join(f"{k} {v:.1f}s" for k, v in sorted(by_reason.items(), key=lambda kv: -kv[1])),
            "",
        ]
        L += filler_lines(tl)
    L += filler_check_lines(tl)
    L += left_out_lines(tl)

    if unused:
        total = sum(b - a for _, a, b in unused)
        L += [
            f"## Not used ({fmt_seconds(total)})",
            "",
            (
                "Everything here is in the left-out reel. Ask for any of it back by clip + time."
                if outputs.get("reel")
                else "No left-out reel was made for this build (`roughcut build "
                f"{project.name} --reel` makes one). Ask for any of this back by clip + time."
            ),
            "",
        ]
        for src, a, b in unused[:80]:
            L.append(f"- {src.id} {a:.1f}–{b:.1f}s ({b - a:.1f}s)")
        if len(unused) > 80:
            L.append(f"- … and {len(unused) - 80} more")
        L.append("")
    from .deliver import unusable_sources

    unusable = unusable_sources(project)
    if unusable:
        L += [
            "## Not in the edit or the reel",
            "",
            "These clips could not be used at all, so they are not in the left-out reel either.",
            "",
        ]
        L += [f"- {src.id} ({src.name}): {why}" for src, why in unusable]
        L.append("")
    path.write_text("\n".join(L))
    return path
