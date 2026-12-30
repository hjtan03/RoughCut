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
    "pacing.opening_cuts_per_min": ("cuts per minute in the first 2 minutes", "/min"),
    "pacing.body_cuts_per_min": ("cuts per minute after the first 2 minutes", "/min"),
    "pacing.teaser_shot": ("median shot in the first minute", "s"),
    "punch.per_min": ("punch-ins per minute", "/min"),
    "punch.scale": ("typical punch-in scale", "x"),
    "structure.black_per_10min": ("black beats per 10 min", ""),
    "speech.share": ("time with someone talking", "%"),
    "speech.longest_quiet": ("longest stretch without talking", "s"),
    "audio.integrated_lufs": ("loudness", "LUFS"),
    "audio.music_bed": ("non-speech time with sound/music", "%"),
}


OPENING_S = 120.0  # "the opening": the first two minutes
MIN_BODY_S = 30.0  # less than this after the opening is too little to call a pace


def pace_metrics(starts: list[float], total: float) -> dict[str, float]:
    """Cuts per minute in the opening and after it. `starts`: when each shot begins; a cut is the
    start of every shot but the first. A video no longer than the opening has no body pace."""
    if total <= 0 or not starts:
        return {}
    cuts = sorted(starts)[1:]
    opening = min(OPENING_S, total)
    out = {"pacing.opening_cuts_per_min": round(sum(t < OPENING_S for t in cuts) / (opening / 60), 1)}
    if total - OPENING_S >= MIN_BODY_S:
        out["pacing.body_cuts_per_min"] = round(sum(t >= OPENING_S for t in cuts) / ((total - OPENING_S) / 60), 1)
    return out


def longest_quiet(talk: list[tuple[float, float]], total: float) -> tuple[float, float]:
    """The longest stretch with nobody talking: (seconds, where it starts). `talk`: (start, end) of
    everything said, in any order, overlapping or not. Before the first word and after the last count."""
    best, at, said_until = 0.0, 0.0, 0.0
    for start, end in sorted((max(0.0, s), min(total, e)) for s, e in talk):
        if end <= start:
            continue
        if start - said_until > best:
            best, at = start - said_until, said_until
        said_until = max(said_until, end)
    if total - said_until > best:
        best, at = total - said_until, said_until
    return max(0.0, best), at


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
    out.update(pace_metrics([st for dur, st in zip(sl.durations, sl.starts) if dur > 0], sl.total))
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
        m["speech.longest_quiet"] = round(longest_quiet(talk_spans(tl), tl.duration)[0], 1)
    return m


def talk_spans(tl) -> list[tuple[float, float]]:
    """When somebody is talking, in timeline seconds: every word that is in the edit."""
    from .build import Black

    rate = float(tl.rate)
    out = []
    for el in tl.elements:
        if isinstance(el, Black):
            continue
        if el.under_voice:
            continue  # what is heard there is the voiceover
        t0 = el.tl_start / rate
        for w in el.words:
            start, end = max(w.start, el.src_in), min(w.end, el.src_out)
            if end > start:
                out.append((t0 + start - el.src_in, t0 + end - el.src_in))
    for cue in tl.voice:  # a voiceover line is talking: word by word once recorded, the whole line until then
        t0, length = cue.tl_start / rate, cue.tl_dur / rate
        if cue.words:
            out += [(t0 + s, t0 + min(e, length)) for s, e, _ in cue.words if s < length]
        else:
            out.append((t0, t0 + length))
    return out


def pace_lines(tl, metrics: dict[str, float]) -> list[str]:
    """The pace of an edit in words, for report.md."""
    total = tl.duration
    if total <= 0 or "pacing.opening_cuts_per_min" not in metrics:
        return []
    from .timebase import fmt_seconds

    opening = metrics["pacing.opening_cuts_per_min"]
    out = []
    if total <= OPENING_S:
        out.append(
            f"- Opening pace: **{opening:g} cuts a minute** over the whole edit "
            f"({fmt_seconds(total)}; it is shorter than the 2 minutes an opening is measured over, so there is no body pace)."
        )
    else:
        out.append(f"- Opening pace (first 2 minutes): **{opening:g} cuts a minute**.")
        body = metrics.get("pacing.body_cuts_per_min")
        if body is None:
            out.append(f"- Body pace: not given; only {fmt_seconds(total - OPENING_S)} follows the opening.")
        else:
            out.append(f"- Body pace (after that): **{body:g} cuts a minute**.")
    quiet, at = longest_quiet(talk_spans(tl), total)
    if not talk_spans(tl):
        out.append("- Nobody talks in this edit.")
    else:
        out.append(
            f"- Longest stretch without talking: **{quiet:.0f} s**, from {fmt_seconds(at)} to {fmt_seconds(at + quiet)}."
        )
    return out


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


def _verdict(ours: float, low: float, high: float) -> str:
    """Against one number, a quarter under to a third over is close enough. A range the user
    gave is taken at its word: inside it is ok."""
    if low == high:
        if low == 0:
            return "ok" if abs(ours) < 0.5 else "higher"
        ratio = ours / low
        if 0.75 <= ratio <= 1.33:
            return "ok"
    elif low <= ours <= high:
        return "ok"
    if ours > high:
        return "much higher" if high > 0 and ours / high > 1.8 else "higher"
    return "much lower" if low > 0 and ours / low < 0.55 else "lower"


def compare(
    ours: dict[str, float], target: dict[str, float], ranges: dict[str, list[float]] | None = None
) -> list[tuple[str, float, float | str, str]]:
    """(label, ours, target, verdict) for every measurable metric the target defines. A metric with
    a range is compared with the range, and its target reads "70–80"."""
    rows: list[tuple[str, float, float | str, str]] = []
    for key, tval in target.items():
        if key not in METRICS or key in AUDIO_KEYS or not isinstance(tval, (int, float)) or isinstance(tval, bool):
            continue
        ov = ours.get(key)
        if ov is None:
            continue
        span = (ranges or {}).get(key)
        if span:
            rows.append((label_for(key), ov, f"{span[0]:g}–{span[1]:g}", _verdict(ov, span[0], span[1])))
        else:
            rows.append((label_for(key), ov, tval, _verdict(ov, tval, tval)))
    return rows


def unchecked_lines(unchecked: dict[str, str]) -> list[str]:
    """What the style check left out on purpose, in words."""
    return [f"{METRICS[key][0]}: {why}" for key, why in unchecked.items() if key in METRICS]
