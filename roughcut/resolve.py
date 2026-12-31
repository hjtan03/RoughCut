"""What DaVinci Resolve drops or may read differently from our FCPXML, as warnings.

From our own import into Resolve 21, from documents and from other people's import tests:
docs/resolve-compatibility.md says which is which and how sure each one is. Only things that would
lose something or move a cut.
"""

from __future__ import annotations

import json
import subprocess
from fractions import Fraction
from pathlib import Path

from .build import Piece, Timeline


def _ntsc(rate: Fraction) -> bool:
    return rate.denominator == 1001


def _twins(clip: Fraction, timeline: Fraction) -> bool:
    """A 29.97 clip on a 30 timeline (or 59.94 on 30, 23.976 on 24): the same count of frames, a
    different second, and one report of Resolve counting the clip at the rounded rate.

    Not the other way round. A 30 fps clip on a 59.94 timeline was exact in Resolve 21, 10 s and
    500 s into the clip: the rounded rate of a whole-rate clip is its own."""
    if not _ntsc(clip) or _ntsc(timeline):
        return False
    a, b = round(clip), round(timeline)
    return max(a, b) % min(a, b) == 0


def _start_in_wav(path: Path) -> float:
    """Seconds since midnight a field recorder wrote into a WAV, 0 when there is none."""
    if path.suffix.lower() not in (".wav", ".bwf"):
        return 0.0
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format_tags=time_reference:stream=sample_rate", "-of", "json"]
    try:
        out = subprocess.run([*cmd, str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        d = json.loads(out.stdout)
        return int(d["format"]["tags"]["time_reference"]) / int(d["streams"][0]["sample_rate"])
    except (OSError, ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        return 0.0


STANDING = "Resolve does not show markers from an FCPXML"


def is_standing(warning: str) -> bool:
    """A note that is true of every plan with a marker in it: nothing in the plan can clear it, so it
    is not counted with the warnings that can."""
    return warning.startswith(STANDING)


def warnings(tl: Timeline) -> list[str]:
    out: list[str] = []
    if tl.markers:
        n = len(tl.markers)
        out.append(
            f"{STANDING}: {'this note is' if n == 1 else f'these {n} notes are'} in the markers .edl "
            "written beside it. report.md says how to import it, and lists them by timecode"
        )
    out += _rates(tl)
    named: dict[str, set[Path]] = {}
    for f in [*(Path(p.src.path) for p in tl.pieces), *(m.file for m in tl.music)]:
        named.setdefault(f.name.lower(), set()).add(f)
    same = sorted(next(iter(fs)).name for fs in named.values() if len(fs) > 1)
    if same:
        out.append(
            f"different files with the same name ({', '.join(same)}): Resolve can link the wrong one. After the "
            "import, check those clips show the right picture"
        )
    for f in sorted({m.file for m in tl.music}):
        start = _start_in_wav(f)
        if start:
            out.append(
                f"{f.name} carries a recorder's start time ({start / 3600:.1f} h): Resolve may show it offline. "
                "Export it again as a plain WAV or an AAC file if it does"
            )
    return out


def _rates(tl: Timeline) -> list[str]:
    late: dict[str, tuple[Piece, float]] = {}
    for p in tl.pieces:
        if _twins(p.src.info.fps, tl.rate):
            off = 0.001 * (float(p.src.info.tc_seconds) + p.src_in) * float(tl.rate)
            if off >= 0.5 and off > late.get(p.clip, (p, 0.0))[1]:
                late[p.clip] = (p, off)
    if not late:
        return []
    worst, off = max(late.values(), key=lambda v: v[1])
    fps = f"{float(worst.src.info.fps):.5g}"
    ids = sorted(late)
    many = f"{', '.join(ids[:6])}{'…' if len(ids) > 6 else ''}"
    amount = f"{max(1, round(off))} frame(s)" if off < 1000 else f"{off / float(tl.rate):.0f} s"
    return [
        f"{many}: shot at {fps} fps, on a {float(tl.rate):.5g} fps timeline. Resolve may count these clips' "
        f"frames at the other rate and put cuts up to {amount} off. Check the first cut of {worst.clip} after the "
        f"import, or set the "
        f'timeline to the clips\' own rate ("timeline": {{"fps": "{fps}"}} in plan.json)'
    ]
