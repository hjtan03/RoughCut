"""Edit metrics, computed the same way for a reference vlog and for your edit,
so "does my cut feel like theirs" becomes a side-by-side comparison."""

from __future__ import annotations

import statistics
from dataclasses import dataclass

# key -> (label, unit, direction note)
METRICS: dict[str, tuple[str, str]] = {
    "pacing.median_shot": ("median shot length", "s"),
    "pacing.mean_shot": ("mean shot length", "s"),
    "pacing.share_under_1_5s": ("shots under 1.5 s", "%"),
    "pacing.share_over_8s": ("shots over 8 s", "%"),
    "pacing.cuts_per_min": ("cuts per minute", "/min"),
    "pacing.teaser_shot": ("median shot in the first minute", "s"),
    "punch.per_min": ("punch-ins per minute", "/min"),
    "punch.scale": ("typical punch-in scale", "x"),
    "structure.black_per_10min": ("black beats per 10 min", ""),
    "speech.share": ("time with someone talking", "%"),
    "audio.integrated_lufs": ("loudness", "LUFS"),
    "audio.music_bed": ("non-speech time with sound/music", "%"),
}


@dataclass
class ShotList:
    durations: list[float]
    starts: list[float]
    punch_scales: list[float]
    black_beats: int
    total: float


def shot_metrics(sl: ShotList) -> dict[str, float]:
    d = [x for x in sl.durations if x > 0]
    if not d or sl.total <= 0:
        return {}
    minutes = sl.total / 60
    first = [dur for dur, st in zip(sl.durations, sl.starts) if st < 60]
    out = {
        "pacing.median_shot": round(statistics.median(d), 2),
        "pacing.mean_shot": round(statistics.fmean(d), 2),
        "pacing.share_under_1_5s": round(100 * sum(x < 1.5 for x in d) / len(d), 1),
        "pacing.share_over_8s": round(100 * sum(x > 8 for x in d) / len(d), 1),
        "pacing.cuts_per_min": round((len(d) - 1) / minutes, 1) if minutes > 0 else 0.0,
        "pacing.teaser_shot": round(statistics.median(first), 2) if first else 0.0,
        "punch.per_min": round(len(sl.punch_scales) / minutes, 2) if minutes > 0 else 0.0,
        "structure.black_per_10min": round(sl.black_beats / minutes * 10, 2) if minutes > 0 else 0.0,
    }
    if sl.punch_scales:
        out["punch.scale"] = round(statistics.median(sl.punch_scales), 3)
    return out


def timeline_metrics(tl) -> dict[str, float]:
    """Metrics of a built timeline. A visible cut is a change of piece; black beats count separately."""
    from .build import Black

    rate = float(tl.rate)
    durations, starts, punches = [], [], []
    blacks = 0
    talk = 0.0
    for el in tl.elements:
        secs = el.tl_dur / rate
        if isinstance(el, Black):
            blacks += 0 if el.card else 1  # a text card is something to read, not a pause
            continue
        durations.append(secs)
        starts.append(el.tl_start / rate)
        if el.scale > 1.001:
            punches.append(el.scale)
        if el.under_voice:
            continue  # what is heard there is the voiceover; the camera's own words are lowered under it
        for w in el.words:
            talk += max(0.0, min(w.end, el.src_out) - max(w.start, el.src_in))
    for cue in tl.voice:
        length = cue.tl_dur / rate
        talk += sum(min(e, length) - s for s, e, _ in cue.words if s < length) if cue.words else length
    m = shot_metrics(ShotList(durations, starts, punches, blacks, tl.duration))
    if tl.duration > 0:
        m["speech.share"] = round(100 * talk / tl.duration, 1)
    return m


AUDIO_KEYS = {"audio.integrated_lufs", "audio.music_bed"}


def label_for(key: str) -> str:
    label, unit = METRICS[key]
    return f"{label} ({unit})" if unit else label


def audio_notes(target: dict) -> list[str]:
    """Targets a plan can't be measured against: turn them into instructions for the Resolve mix."""
    notes = []
    lufs = target.get("audio.integrated_lufs")
    if isinstance(lufs, (int, float)):
        notes.append(
            f"Master the final mix to about {lufs:.0f} LUFS integrated like your references (YouTube plays "
            "everything at -14): watch Fairlight's loudness meter and put a limiter at -1 dBTP on the main bus."
        )
    bed = target.get("audio.music_bed")
    if isinstance(bed, (int, float)):
        notes.append(
            f"Your references have sound/music under {bed:.0f}% of the moments nobody talks: "
            + ("keep a music bed under b-roll and montages." if bed >= 50 else "leave quiet moments natural.")
        )
    return notes


def compare(ours: dict[str, float], target: dict[str, float]) -> list[tuple[str, float, float, str]]:
    """(label, ours, target, verdict) for every measurable metric the target defines."""
    rows = []
    for key, tval in target.items():
        if key not in METRICS or key in AUDIO_KEYS or not isinstance(tval, (int, float)) or isinstance(tval, bool):
            continue
        label = label_for(key)
        ov = ours.get(key)
        if ov is None:
            continue
        if tval == 0:
            verdict = "ok" if abs(ov) < 0.5 else "higher"
        else:
            ratio = ov / tval
            verdict = (
                "ok"
                if 0.75 <= ratio <= 1.33
                else ("much higher" if ratio > 1.8 else "higher")
                if ratio > 1
                else ("much lower" if ratio < 0.55 else "lower")
            )
        rows.append((label, ov, tval, verdict))
    return rows
