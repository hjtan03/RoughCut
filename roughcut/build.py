"""Plan -> exact timeline.

This is where the craft rules live, so a plan never has to get them right by hand:

- cuts land on the quietest frame near the requested time and never inside a word;
- pauses and true filler sounds inside talking are removed (laughs and other loud
  non-speech moments are kept);
- a range that crosses a camera cut is split there, and slivers of the
  neighbouring shot are trimmed so no flash frames get through;
- jump cuts inside talking alternate between 100% and a punch-in to hide them;
- labels/captions are anchored to source time, so they move with the edit and
  can never appear before the words they belong to;
- everything is quantised to whole frames once, without drift.
"""

from __future__ import annotations

import logging
import math
from collections import defaultdict
from dataclasses import dataclass, field
from fractions import Fraction
from pathlib import Path
from typing import Any

from . import frames, loudness, timebase
from .analyze import HUM_WORD_OVERLAP, Analysis, analysis_error, load_analysis, load_audio
from .audio import AudioFeatures
from .config import Settings
from .frames import Frame, FrameCue
from .media import MediaInfo, probe
from .plan import CARD_MAX_WORDS, Anchor, BlackItem, CardItem, ClipItem, Plan
from .project import Project, Source, with_fix
from .transcribe import Word, join_words, normalize
from .voiceover import VoiceLine, fit, spread_words

log = logging.getLogger("roughcut")

MUTE_DB = -90.0  # plan volume at or below this is a mute

# The shortest "uh" anyone says is about 0.15 s. A low-confidence filler word needs at least this
# much unbroken voice under it (a little less, for 10 ms frame edges) to count as really said.
FILLER_MIN_VOICED = 0.12

# A word is "stretched" when it lasts this long and takes this many times the clip's usual time
# per letter: more sound than its letters account for.
STRETCHED_MIN_S = 0.6
STRETCHED_FACTOR = 2.5


# A voiceover line shown as text sits over its pictures, where plain white text can vanish.
VOICE_CARD = {"preset": "card", "bg": "#000000B3"}

# Sections that may show footage used again later: an opening promises what is coming.
OPENINGS = ("teaser", "hook", "cold open", "intro", "preview")


@dataclass
class Piece:
    item: int
    clip: str
    src: Source
    src_in: float
    src_out: float
    scale: float = 1.0
    volume_db: float | None = None
    words: list[Word] = field(default_factory=list)
    why: str = ""
    section: str = ""
    review: str = ""
    jump: bool = False  # continues the previous piece's shot after removed material
    tl_start: int = 0  # timeline frames
    tl_dur: int = 0
    src_in_f: int = 0  # source frames from file start (not including timecode)
    vo: tuple[int, ...] = ()  # the voiceover lines this picture plays under
    under_voice: bool = False  # a line is spoken over it: its own sound is lowered, its words are not the talking
    want_frames: int | None = None  # the exact length a voiceover line needs it to have
    frame: Frame | None = None  # a frame treatment (see frames.py)
    rendered: Path | None = None  # the clip made for it, when the treatment has to be rendered
    rendered_in: int = 0  # timeline frames into that clip where this piece starts
    mic: Any = None  # a micsync.MicUse: the piece's sound is the mic's recording, and the camera clip is muted

    @property
    def is_talk(self) -> bool:
        return bool(self.words)


@dataclass
class Black:
    item: int
    seconds: float
    why: str = ""
    section: str = ""
    tl_start: int = 0
    tl_dur: int = 0
    card: str = ""  # the text of a text card; "" = a plain black beat
    short_for: int = 0  # the voiceover line whose picture ran out here; 0 = a beat the plan asked for
    want_frames: int | None = None


Element = Piece | Black


def mic_in(pc: Piece, rate: Fraction) -> Fraction:
    """Where in the mic's audio file this piece starts, on the timeline's frame grid: Resolve cuts
    sound on frames, so the timeline and the preview both use this, and neither is more than half a
    frame from the exact spot."""
    exact = pc.mic.at(float(timebase.frames_to_seconds(pc.src_in_f, pc.src.info.fps)))
    return max(Fraction(0), Fraction(round(exact * float(rate))) / rate)


@dataclass
class OverlayCue:
    number: int
    text: str
    style: str | dict[str, Any]
    tl_start: int
    tl_dur: int
    chapter: bool = False
    file: Path | None = None
    card: int = 0  # the item number of the text card this is; 0 = a label of the plan

    @property
    def name(self) -> str:
        """What messages call it."""
        return f"the card of item {self.card}" if self.card else f"labels[{self.number}]"

    clear: float = 0.0  # share of the frame height, top and bottom, under widescreen bars while it shows


@dataclass
class CaptionCue:
    start: float  # timeline seconds
    end: float
    text: str


@dataclass
class MusicCue:
    number: int
    file: Path
    info: MediaInfo
    tl_start: int
    tl_dur: int
    file_in: float
    gain_db: float


@dataclass
class VoiceCue:
    """One voiceover line on the timeline."""

    line: int
    text: str
    tl_start: int
    tl_dur: int
    state: str = "reserved"  # reserved (no recording yet: the time is kept free) | recorded
    items: list[int] = field(default_factory=list)  # the plan items whose pictures are under it
    short: int = 0  # frames of the line that have no picture under them
    tone: str = ""
    beat: str = ""
    file: Path | None = None  # the user's recording; never the scratch voice
    info: MediaInfo | None = None  # that file, as probed
    file_in: float = 0.0
    gain_db: float = 0.0
    match: str = ""  # ok | changed | uncertain
    heard: str = ""  # what the take says
    words: list[tuple[float, float, str]] = field(default_factory=list)  # (start, end, word) from the line's start
    scratch: Path | None = None  # a synthetic reading for the preview only


@dataclass
class _Block:
    """The pictures under one or more lines, sized together."""

    vo: tuple[int, ...]
    pieces: list[Piece] = field(default_factory=list)
    lines: list[VoiceLine] = field(default_factory=list)
    rel: dict[int, int] = field(default_factory=dict)  # line -> its first frame, from the group's start
    frames: dict[int, int] = field(default_factory=dict)  # line -> its length
    offset: int = 0  # where the block starts, from the group's start
    need: int = 0


@dataclass
class MarkerCue:
    tl_frame: int
    note: str
    kind: str = "review"  # review | note | warning


@dataclass
class ClipGain:
    """Loudness levelling for one source clip."""

    clip: str
    lufs: float | None  # measured speech loudness; None = no speech, left alone
    gain_db: float
    limit: str = ""  # "" | "gain" (the +/- dB limit) | "peak" (the true-peak ceiling)
    peak: float | None = None  # the clip's true peak before the gain (dBTP); None = unknown
    mic: str = ""  # the audio file these levels are of, when the clip plays a separate mic

    @property
    def capped(self) -> bool:
        return bool(self.limit)


@dataclass
class Removed:
    clip: str
    start: float
    end: float
    reason: str


@dataclass
class FillerCheck:
    """A possible filler that was left in because a word sits on it: for the editor to listen to."""

    clip: str
    start: float
    end: float
    word: str


@dataclass
class LeftOutLine:
    """A transcript line dropped as "nobody spoke here", inside a range the plan asked for."""

    clip: str
    start: float
    end: float
    text: str
    reason: str
    fate: str  # what the edit did with that stretch: "kept", "partly cut" or "cut"


@dataclass
class Timeline:
    title: str
    rate: Fraction
    width: int
    height: int
    elements: list[Element] = field(default_factory=list)
    overlays: list[OverlayCue] = field(default_factory=list)
    captions: list[CaptionCue] = field(default_factory=list)
    music: list[MusicCue] = field(default_factory=list)
    voice: list[VoiceCue] = field(default_factory=list)
    script: dict[int, VoiceLine] = field(default_factory=dict)  # every line of script.md, by number
    voice_notes: list[str] = field(default_factory=list)  # what the voiceover changed in the edit
    carry_over: str = ""  # set by a rebuild: changes made in Resolve to an earlier version are not in this one
    markers: list[MarkerCue] = field(default_factory=list)
    frames: list[FrameCue] = field(default_factory=list)  # bars and outlines, as clips over the picture
    removed: list[Removed] = field(default_factory=list)
    filler_checks: list[FillerCheck] = field(default_factory=list)
    left_out_lines: list[LeftOutLine] = field(default_factory=list)
    gains: dict[str, ClipGain] = field(default_factory=dict)
    mics: dict[str, tuple[str, str]] = field(default_factory=dict)  # clip -> (audio file, "" or why the camera stays)
    warnings: list[str] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)

    @property
    def total_frames(self) -> int:
        return sum(e.tl_dur for e in self.elements)

    @property
    def duration(self) -> float:
        return self.total_frames / float(self.rate)

    @property
    def pieces(self) -> list[Piece]:
        return [e for e in self.elements if isinstance(e, Piece)]

    def secs(self, frames: int) -> float:
        return frames / float(self.rate)


class BuildError(RuntimeError):
    def __init__(self, errors: list[str]):
        super().__init__("\n".join(errors))
        self.errors = errors


# ----------------------------------------------------------------------------------------------


class Builder:
    def __init__(
        self, project: Project, plan: Plan, settings: Settings | None = None, punch_scale: float | None = None
    ):
        self.p = project
        self.plan = plan
        if settings is None:
            from .taste import settings_for

            settings = settings_for(project)
        self.s = settings
        self.punch_scale = punch_scale or self.s.punch_scale
        self._analysis: dict[str, Analysis] = {}
        self._audio: dict[str, AudioFeatures] = {}
        self.fillers = {normalize(f) for f in self.s.fillers}
        self.label_styles: dict[str, Any] = {}
        self.voice: dict[int, VoiceLine] | None = None  # the lines of script.md, when the plan has voiceover
        self._voice_blocks: list[_Block] = []
        self._voice_gone: set[int] = set()  # items whose pictures went with a skipped line
        self._voice_short: list[tuple[str, float, str]] = []  # (clip, seconds missing, what to say about it)
        self._voice_files: dict[Path, MediaInfo] = {}
        self._mic: dict[str, Any] = {}  # clip -> micsync.MicUse or None
        self._overlay_n = len(plan.labels)  # cards are numbered after the plan's labels

    def analysis(self, src: Source) -> Analysis:
        if src.id not in self._analysis:
            self._analysis[src.id] = load_analysis(self.p, src)
        return self._analysis[src.id]

    def audio(self, src: Source) -> AudioFeatures:
        if src.id not in self._audio:
            self._audio[src.id] = load_audio(self.p, src)
        return self._audio[src.id]

    # ------------------------------------------------------------------
    def build(self) -> Timeline:
        tl = Timeline(
            title=self.plan.title,
            rate=self._timeline_rate(),
            width=int(self.plan.width or self.s.timeline_width),
            height=int(self.plan.height or self.s.timeline_height),
        )
        self.tl = tl
        away = self.p.away()
        for it in self.plan.items:
            if isinstance(it, BlackItem):
                tl.elements.append(Black(item=it.number, seconds=it.dur, why=it.why, section=it.section))
                continue
            if isinstance(it, CardItem):
                tl.elements.append(Black(item=it.number, seconds=it.dur, why=it.why, section=it.section, card=it.text))
                continue
            try:
                src = self.p.source(it.clip)
            except KeyError as e:
                tl.errors.append(f"item {it.number}: {e.args[0]}")
                continue
            if src.missing:
                why = next((text for text, clips in away if src.id in clips), None)
                if why is None:
                    tl.errors.append(f"item {it.number}: {src.id} file is missing ({src.path})")
                elif with_fix(why) not in tl.errors:
                    tl.errors.append(with_fix(why))  # said once, not for every item that uses the drive
                continue
            if src.id not in self._analysis and analysis_error(self.p, src):
                tl.errors.append(
                    f"item {it.number}: {src.id} could not be analysed "
                    f"({analysis_error(self.p, src)}); take it out of the plan"
                )
                continue
            tl.elements.extend(self._clip_pieces(it, src))
        if tl.errors:
            raise BuildError(tl.errors)
        if not tl.elements:
            raise BuildError(["the plan produced an empty timeline"])
        self._voice_layout(tl)
        self._unused_mics(tl)
        if tl.errors:
            raise BuildError(tl.errors)
        self._assign_punch(tl)
        self._quantise(tl)
        frames.check(tl)
        tl.frames = frames.cues(tl)
        self._check_repeats(tl)
        self._check_short(tl)
        self._check_dark(tl)
        self._voice_cues(tl)
        self._overlays(tl)
        frames.keep_labels_clear(tl)
        self._markers(tl)
        self._captions(tl)
        self._music(tl)
        self._left_out_lines(tl)
        if tl.errors:
            raise BuildError(tl.errors)
        hdr = sorted({f"{p.clip} ({p.src.info.hdr})" for p in tl.pieces if p.src.info.hdr})
        if hdr:
            tl.warnings.append(
                f"HDR footage: {', '.join(hdr)}. The preview shows it without tone mapping, so it can "
                "look washed out there; the timeline itself is unaffected. In Resolve, turn on colour "
                "management (or add a colour space transform) for these clips."
            )
        return tl

    def _left_out_lines(self, tl: Timeline) -> None:
        """Dropped transcript lines that touched the edit. The build took those stretches for silence:
        it may have tightened them away, and they have no caption."""
        asked: dict[str, list[tuple[float, float]]] = {}
        for it in self.plan.items:
            if isinstance(it, ClipItem):
                asked.setdefault(self.p.source(it.clip).id, []).append((it.tin, it.tout))
        for clip, ranges in asked.items():
            kept = [(p.src_in, p.src_out) for p in tl.pieces if p.clip == clip]
            for d in self.analysis(self.p.source(clip)).transcript.dropped or []:
                if not any(d.start < b and a < d.end for a, b in ranges + kept):
                    continue
                shown, upto = 0.0, d.start
                for a, b in sorted(kept):  # pieces of one clip can overlap: count each moment once
                    a, b = max(a, upto), min(b, d.end)
                    if b > a:
                        shown, upto = shown + b - a, b
                fate = "cut" if shown < 0.05 else ("kept" if shown > d.end - d.start - 0.05 else "partly cut")
                tl.left_out_lines.append(LeftOutLine(clip, d.start, d.end, d.text, d.reason, fate))

    def _timeline_rate(self) -> Fraction:
        want = self.plan.fps or self.s.timeline_fps
        if want and want != "auto":
            r = timebase.parse_rate(want)
            if r is None:
                raise BuildError([f"timeline fps {want!r} is not a frame rate"])
            return timebase.snap_rate(r)
        weights: defaultdict[str, float] = defaultdict(float)
        for it in self.plan.items:
            if isinstance(it, ClipItem):
                try:
                    weights[self.p.source(it.clip).info.rate] += max(0.0, it.tout - it.tin)
                except KeyError:
                    pass
        if not weights:
            for src in self.p.sources:
                weights[src.info.rate] += 1
        return Fraction(max(weights, key=lambda rate: weights[rate])) if weights else Fraction(30)

    # ------------------------------------------------------------------
    def _clip_pieces(self, it: ClipItem, src: Source) -> list[Piece]:
        a = self.analysis(src)
        feat = self.audio(src)
        tl = self.tl
        dur = src.info.duration
        tin, tout = it.tin, it.tout
        if tin >= dur:
            tl.errors.append(f"item {it.number}: in {tin:.2f}s is past the end of {src.id} ({dur:.2f}s)")
            return []
        if tout > dur + 0.05:
            tl.warnings.append(f"item {it.number}: out {tout:.2f}s is past the end of {src.id}; clamped to {dur:.2f}s")
        tin, tout = max(0.0, tin), min(dur, tout)

        speech_words = [w for w in a.words_in(tin, tout) if normalize(w.text) not in self.fillers]
        tighten = it.tighten if it.tighten is not None else bool(speech_words)
        if it.vo:  # a picture under a voiceover line: its length is the line's, not its own words'
            tighten = False

        if it.snap and not it.vo:
            tin, tout = self._snap_edges(it, src, a, feat, tin, tout)

        # Never cross a camera cut; trim slivers of the neighbouring shot.
        ranges = self._split_at_cuts(it, a, tin, tout)

        pieces: list[Piece] = []
        for k, (r0, r1) in enumerate(ranges):
            kept = self._tighten(it, src, a, feat, r0, r1) if tighten else [(r0, r1)]
            for j, (k0, k1) in enumerate(kept):
                words = [w for w in a.words if w.start >= k0 - 0.02 and w.end <= k1 + 0.02]
                mic = self._mic_under(it, src, a, k0, k1)
                pieces.append(
                    Piece(
                        item=it.number,
                        clip=src.id,
                        src=src,
                        src_in=k0,
                        src_out=k1,
                        volume_db=self._volume(it, src, a, camera=mic is None),
                        mic=mic,
                        words=words,
                        why=it.why,
                        section=it.section,
                        review=it.review if (k == 0 and j == 0) else "",
                        jump=j > 0,
                        vo=it.vo,
                    )
                )
        if not pieces:
            tl.warnings.append(
                f"item {it.number}: nothing left after removing pauses ({src.id} {it.tin:.2f}–{it.tout:.2f})"
            )
        for pc in pieces:
            pc.scale = self._item_scale(it)
            pc.frame = it.frame
        return pieces

    def _mic_for(self, src: Source, a: Analysis) -> Any:
        """The separate mic this clip plays in the timeline (a micsync.MicUse), or None: the camera's
        own sound. Looked up once a clip; the reason, either way, goes into the report."""
        if src.id not in self._mic:
            from . import micsync

            use, name, why = micsync.timeline_use(self.p, src, a) if src.info.has_audio else (None, "", "")
            self._mic[src.id] = use
            if name:
                self.tl.mics[src.id] = (name, why)
        return self._mic[src.id]

    def _unused_mics(self, tl: Timeline) -> None:
        """A mic's level is measured when a clip's pieces are cut. If every one of them then went under
        a voiceover line, nothing plays the mic: its row and its warning do not belong in the report."""
        playing = {p.clip for p in tl.pieces if p.mic is not None}
        for key, g in list(tl.gains.items()):
            if g.mic and g.clip not in playing:
                del tl.gains[key]
                tl.warnings = [w for w in tl.warnings if not w.startswith(f"{g.clip} (mic {g.mic}): talking measures")]

    def _mic_under(self, it: ClipItem, src: Source, a: Analysis, t0: float, t1: float) -> Any:
        """The mic for one piece: none when the plan mutes the item (nothing is heard), and none for
        a stretch the audio file does not reach."""
        if it.volume_db is not None and it.volume_db <= MUTE_DB:
            return None
        use = self._mic_for(src, a)
        if use is None or use.covers(t0, t1):
            return use
        return None

    def _volume(self, it: ClipItem, src: Source, a: Analysis, camera: bool = False) -> float | None:
        """Clip volume: the levelling gain that brings this clip's talking to the target, plus any
        change the plan asks for. A mute in the plan stays a mute. For a clip that plays a separate
        mic it is the level of the mic's recording, measured on the mic; `camera` asks for the
        camera's own level all the same (a piece of such a clip that plays the camera)."""
        if it.volume_db is not None and it.volume_db <= MUTE_DB:
            return it.volume_db
        s = self.s
        gain = 0.0
        if s.normalize_loudness and src.info.has_audio:
            use = None if camera else self._mic_for(src, a)
            key = src.id if use is None else f"{src.id} (mic)"
            if key not in self.tl.gains:
                lufs, peak = (use.lufs, use.peak) if use is not None else (a.speech_lufs, a.true_peak)
                g, limit = loudness.gain_for(
                    lufs, s.loudness_target, s.loudness_max_gain, peak, s.loudness_peak_ceiling
                )
                self.tl.gains[key] = ClipGain(src.id, lufs, g, limit, peak, use.file.name if use is not None else "")
                if limit and lufs is not None:  # nothing limits a clip nobody talks in
                    why = (
                        f"the {s.loudness_max_gain:g} dB gain limit"
                        if limit == "gain"
                        else f"its {peak:.1f} dBTP peak (ceiling {s.loudness_peak_ceiling:g} dBTP)"
                    )
                    who = f"{src.id} (mic {use.file.name})" if use is not None else src.id
                    self.tl.warnings.append(
                        f"{who}: talking measures {lufs:.1f} LUFS; {why} holds the gain at {g:+.1f} dB, "
                        f"so it lands at {lufs + g:.1f} LUFS instead of {s.loudness_target:.0f}"
                    )
            gain = self.tl.gains[key].gain_db
        if it.volume_db is None and abs(gain) < 0.05:
            return None
        return round(gain + (it.volume_db or 0.0), 1)

    def _item_scale(self, it: ClipItem) -> float:
        if it.frame is not None and it.frame.kind == "inset":
            return it.frame.scale
        if isinstance(it.punch, (int, float)):
            return float(it.punch)
        return 1.0  # "auto" decided in _assign_punch, "none" stays 1.0

    def _snap_edges(
        self, it: ClipItem, src: Source, a: Analysis, feat: AudioFeatures, tin: float, tout: float
    ) -> tuple[float, float]:
        """Move in/out to the quietest nearby frame, inside the same shot and never inside a word.
        Edges with no speech nearby (b-roll) are left exactly where the plan put them."""
        win = self.s.snap_window
        words = a.words
        dur = src.info.duration

        def near_speech(t: float) -> bool:
            return any(w.start - 1.0 < t < w.end + 1.0 for w in words)

        def shot_bounds(t: float) -> tuple[float, float]:
            sh = a.shot_at(t)
            return (sh.start, sh.end) if sh else (0.0, dur)

        def gap_around(t: float) -> tuple[float, float]:
            prv = max((w.end for w in words if w.end <= t), default=0.0)
            nxt = min((w.start for w in words if w.start >= t), default=dur)
            return prv, nxt

        def inside_word(t: float) -> Word | None:
            return next((w for w in words if w.start + 0.03 < t < w.end - 0.03), None)

        def snap(t: float, edge: str) -> float:
            if not words or not near_speech(t) or not feat.n:
                return t
            lo_shot, hi_shot = shot_bounds(t if edge == "in" else max(0.0, t - 1e-3))
            w = inside_word(t)
            if w:
                # Closer to the word's start: cut before it. Closer to its end: cut after it.
                before = (t - w.start) <= (w.end - t)
                anchor = w.start if before else w.end
                prv, nxt = gap_around(w.start if before else w.end)
                lo, hi = (max(prv, anchor - win), anchor) if before else (anchor, min(nxt, anchor + win))
                lo, hi = max(lo, lo_shot), min(hi, hi_shot)
                new = feat.quietest(lo, hi) if hi > lo else anchor
                self.tl.warnings.append(
                    f'item {it.number}: {edge} point {t:.2f}s was inside "{w.text}"; moved to {new:.2f}s '
                    f"({'before' if before else 'after'} the word)"
                )
                return new
            # A point within 30 ms inside a word's edge is on that edge (word times are no finer),
            # and must be looked at from there: from just inside, the word it sits in is neither
            # the one before nor the one after, and the search would run into it.
            # A word can be shorter than that itself (the recogniser guessed): then an in point is
            # on its start and an out point on its end, or the word asked for would be cut off.
            starts = [w.start for w in words if w.start <= t <= w.start + 0.03]
            ends = [w.end for w in words if w.end - 0.03 <= t <= w.end]
            t = next(iter(starts + ends if edge == "in" else ends + starts), t)
            prv, nxt = gap_around(t)
            lo, hi = max(prv, t - win), min(nxt, t + win)
            if edge == "in" and nxt - t < win + self.s.lead_in:  # keep a breath before the first word
                hi = min(hi, nxt - min(self.s.lead_in, max(0.0, nxt - lo) / 2))
            if edge == "out" and t - prv < win + self.s.tail_out:  # and after the last one
                lo = max(lo, prv + min(self.s.tail_out, max(0.0, hi - prv) / 2))
            lo, hi = max(lo, lo_shot), min(hi, hi_shot)
            return feat.quietest(lo, hi) if hi > lo else t

        tin = snap(tin, "in")
        tout = min(snap(tout, "out"), dur)
        if tout <= tin:
            tout = min(dur, tin + 0.5)
        return tin, tout

    def _split_at_cuts(self, it: ClipItem, a: Analysis, tin: float, tout: float) -> list[tuple[float, float]]:
        sliver = self.s.sliver
        cuts = a.cut_times
        for c in cuts:  # trim slivers at the edges
            if tin < c <= tin + sliver and tout - c > sliver:
                tin = c
            if tout - sliver <= c < tout and c - tin > sliver:
                tout = c
        inner = [c for c in cuts if tin + 1e-3 < c < tout - 1e-3]
        bounds = [tin, *inner, tout]
        ranges = []
        for r0, r1 in zip(bounds, bounds[1:]):
            if r1 - r0 < max(sliver, 0.2):
                self.tl.warnings.append(
                    f"item {it.number}: dropped a {r1 - r0:.2f}s sliver at {r0:.2f}s (camera cut inside the range)"
                )
                continue
            ranges.append((r0, r1))
        if inner and ranges:
            self.tl.warnings.append(
                f"item {it.number}: range crosses {len(inner)} camera cut(s) at "
                f"{', '.join(f'{c:.2f}s' for c in inner)}; split into {len(ranges)} shots"
            )
        return ranges

    # ------------------------------------------------------------------
    def _tighten(
        self, it: ClipItem, src: Source, a: Analysis, feat: AudioFeatures, r0: float, r1: float
    ) -> list[tuple[float, float]]:
        s = self.s
        words = [w for w in a.words if w.end > r0 + 0.02 and w.start < r1 - 0.02]
        content = [w for w in words if not self._is_filler(w, feat)]
        heard = self._heard_fillers(src, a, r0, r1)
        if not content:
            # No words, but a reaction (laugh, cheer): keep the reaction with a little air, drop the dead air.
            loud = [(ls, le) for ls, le, _db in a.loud if le > r0 and ls < r1]
            if not loud:
                return [(r0, r1)]
            k0 = max(r0, loud[0][0] - 0.25)
            k1 = min(r1, loud[-1][1] + 0.35)
            if k0 - r0 > 0.25:
                self.tl.removed.append(Removed(src.id, r0, k0, "dead air before a reaction"))
            else:
                k0 = r0
            if r1 - k1 > 0.25:
                self.tl.removed.append(Removed(src.id, k1, r1, "dead air after a reaction"))
            else:
                k1 = r1
            return [(k0, k1)]
        thr = feat.quiet_threshold()
        loud_level = a.speech_level - 6.0
        removals: list[tuple[float, float, str]] = []

        # Leading / trailing dead air.
        first, last = content[0], content[-1]

        # A filler before the first word or after the last ("Um, so today…") goes with the dead air
        # around it. Without one, anything loud there is a reaction and the stretch is kept.
        def fillers_between(lo: float, hi: float) -> list[tuple[float, float, str]]:
            said = [
                (w.start, w.end, w.text)
                for w in words
                if self._is_filler(w, feat) and w.start >= lo - 0.05 and w.end <= hi + 0.05
            ]
            return sorted(said + [(hs, he, "") for hs, he in heard if hs >= lo - 0.05 and he <= hi + 0.05])

        def quiet_apart_from(lo: float, hi: float, spans: list[tuple[float, float, str]]) -> bool:
            edges = [lo, *[t for hs, he, _ in spans for t in (max(lo, hs - 0.1), min(hi, he + 0.1))], hi]
            rest = [(a0, a1) for a0, a1 in zip(edges[::2], edges[1::2]) if a1 - a0 > 0.05]
            total = sum(a1 - a0 for a0, a1 in rest)
            loud = sum(feat.loud_fraction(a0, a1, loud_level) * (a1 - a0) for a0, a1 in rest)
            return total <= 0 or loud / total < 0.3

        lead_end = self._speech_start(feat, first.start, thr) - s.lead_in
        tail_start = self._speech_end(feat, last.end, thr) + s.tail_out
        for lo, hi, plain in (
            (r0, lead_end, "dead air before first word"),
            (tail_start, r1, "dead air after last word"),
        ):
            if hi - lo <= 0.25:
                continue
            found = fillers_between(lo, hi)
            if found and quiet_apart_from(lo, hi, found):
                removals.append((lo, hi, self._filler_reason(found)))
            elif feat.loud_fraction(lo, hi, loud_level) < 0.3:
                removals.append((lo, hi, plain))

        # Gaps between content words (fillers count as part of the gap).
        for w0, w1 in zip(content, content[1:]):
            g0 = self._speech_end(feat, w0.end, thr)
            g1 = self._speech_start(feat, w1.start, thr)
            if g1 <= g0:
                continue
            fillers_in_gap = [
                (w.start, w.end, w.text)
                for w in words
                if self._is_filler(w, feat) and w0.end <= w.start and w.end <= w1.start
            ]
            hums_in_gap = [
                (hs, he, "")
                for hs, he in heard
                if hs >= w0.end - HUM_WORD_OVERLAP and he <= w1.start + HUM_WORD_OVERLAP
            ]
            if hums_in_gap:
                # The voice was followed out of the word before and back from the word after; neither
                # walk may stop inside the filler itself.
                g0 = min(g0, max(w0.end, hums_in_gap[0][0]))
                g1 = max(g1, min(w1.start, hums_in_gap[-1][1]))
            fillers_in_gap = sorted(fillers_in_gap + hums_in_gap)
            gap = g1 - g0
            if gap < s.min_pause and not fillers_in_gap:
                continue
            if feat.loud_fraction(g0, g1, loud_level) > 0.45 and not fillers_in_gap:
                continue  # a laugh / reaction: keep it
            c0, c1 = g0 + s.pause_keep, g1 - s.pause_keep
            if hums_in_gap:
                # The breath kept on each side never comes out of the filler.
                c0, c1 = min(c0, hums_in_gap[0][0]), max(c1, hums_in_gap[-1][1])
            if c1 - c0 < 0.12:
                continue
            if not hums_in_gap:
                c0 = feat.quietest(max(g0 + 0.04, c0 - 0.05), min(c1, c0 + 0.05)) if feat.n else c0
                c1 = feat.quietest(max(c0 + 0.08, c1 - 0.05), min(g1 - 0.04, c1 + 0.05)) if feat.n else c1
            if c1 - c0 < 0.12:
                continue
            why = self._filler_reason(fillers_in_gap) if fillers_in_gap else f"{gap:.1f}s pause"
            removals.append((c0, c1, why))

        removals.sort()
        kept: list[tuple[float, float]] = []
        cursor = r0
        for c0, c1, why in removals:
            c0, c1 = max(c0, cursor), min(c1, r1)
            if c1 <= c0:
                continue
            if c0 > cursor:
                kept.append((cursor, c0))
            self.tl.removed.append(Removed(src.id, c0, c1, why))
            cursor = c1
        if cursor < r1:
            kept.append((cursor, r1))
        # Merge wordless crumbs (a breath between two cuts) into nothing; keep any piece with a word.
        result = []
        for k0, k1 in kept:
            has_word = any(w.start < k1 and w.end > k0 for w in content)
            if k1 - k0 < s.min_piece and not has_word:
                self.tl.removed.append(Removed(src.id, k0, k1, "crumb between cuts"))
                continue
            result.append((k0, k1))
        return result

    @staticmethod
    def _filler_reason(found: list[tuple[float, float, str]]) -> str:
        """ "filler Um," for a transcribed one, "filler (heard 25.17–25.53s, no word)" for one only
        the audio shows."""
        return "filler " + " + ".join(text or f"(heard {hs:.2f}–{he:.2f}s, no word)" for hs, he, text in found)

    def _heard_fillers(self, src: Source, a: Analysis, r0: float, r1: float) -> list[tuple[float, float]]:
        """Steady voiced stretches in [r0, r1] that no word accounts for: "ummm"s the recogniser
        left out. Only these are cut.

        A stretch under an ordinary word is that word's vowel and is ignored. One that fills most of
        a word far longer than its letters explain ("I" lasting 0.8 s: maybe "uhh I", maybe a slow
        "Iii") cannot be told apart by sound, so it is not cut; it is noted for the editor. (When the
        filler and the word were separated by a silence, re-fitting the word times has already
        freed the stretch, and it is cut like any other.)"""
        if not self.s.audio_fillers:
            return []
        free = [(hs, he) for hs, he in a.free_hums(self.fillers) if hs >= r0 - 0.02 and he <= r1 + 0.02]
        for hs, he, _hz in a.hums:
            if he <= r0 or hs >= r1:
                continue
            over = a.words_under_hum(hs, he, self.fillers)
            if not over:
                continue
            if len(over) == 1 and self._stretched(over[0], a):
                w = over[0]
                at_edge = hs - w.start <= 0.1 or w.end - he <= 0.1
                known = any(c.clip == src.id and abs(c.start - hs) < 0.01 for c in self.tl.filler_checks)
                if at_edge and (he - hs) >= 0.4 * (w.end - w.start) and not known:
                    self.tl.filler_checks.append(FillerCheck(src.id, hs, he, w.text))
        return free

    def _stretched(self, w: Word, a: Analysis) -> bool:
        def letters(word: Word) -> int:
            return max(1, sum(ch.isalnum() for ch in word.text))

        if w.end - w.start < STRETCHED_MIN_S:
            return False
        rates = sorted((x.end - x.start) / letters(x) for x in a.words if x.end > x.start)
        if not rates:
            return False
        usual = rates[len(rates) // 2]
        return (w.end - w.start) / letters(w) >= STRETCHED_FACTOR * usual

    def _is_filler(self, w: Word, feat: AudioFeatures | None = None) -> bool:
        """A filler word ("um", "uh") that was really said.

        The recogniser's confidence alone is the wrong test: it is routinely low on a real "um"
        (0.2 on a plainly audible one), because fillers are exactly what it was trained to leave
        out. What the confidence gate is there to stop is an "um" it made up over silence or
        noise. So a low-confidence filler still counts when there is voice under it."""
        if normalize(w.text) not in self.fillers:
            return False
        if w.prob >= self.s.filler_min_confidence:
            return True
        if feat is None or not feat.n:
            return False
        # Word edges are loose by a tenth of a second or so; look just around the word.
        return feat.voiced_run(w.start - 0.1, w.end + 0.1, feat.quiet_threshold()) >= FILLER_MIN_VOICED

    @staticmethod
    def _speech_end(feat: AudioFeatures, t: float, thr: float, max_ext: float = 0.3) -> float:
        """Whisper often ends a word early; follow the voice energy until it is really quiet."""
        if not feat.n:
            return t
        i, stop = feat.idx(t), feat.idx(t + max_ext)
        quiet_run = 0
        while i < stop:
            quiet_run = quiet_run + 1 if feat.voice_db[i] <= thr else 0
            if quiet_run >= 4:
                return (i - 3) * 0.01
            i += 1
        return t + max_ext

    @staticmethod
    def _speech_start(feat: AudioFeatures, t: float, thr: float, max_ext: float = 0.3) -> float:
        if not feat.n:
            return t
        i, stop = feat.idx(t), feat.idx(t - max_ext)
        quiet_run = 0
        while i > stop:
            quiet_run = quiet_run + 1 if feat.voice_db[i] <= thr else 0
            if quiet_run >= 4:
                return (i + 4) * 0.01
            i -= 1
        return t - max_ext

    # ------------------------------------------------------------------ voiceover
    def _voice_layout(self, tl: Timeline) -> None:
        """Size the pictures under each voiceover line to the time the line takes.

        Only items marked `vo` change: talking on camera, music sequences and everything else keep
        the length the plan gave them. A picture grows into the footage around it (its own camera
        shot, or the item's `room`), never into footage used elsewhere; it is trimmed from its end.
        When the footage runs out, a gap of the missing length is left and reported."""
        items = {it.number: it for it in self.plan.items if isinstance(it, ClipItem)}
        tl.script = self.voice or {}
        if not any(it.vo for it in items.values()):
            return
        if self.voice is None:
            tl.errors.append(
                'items have "vo" (pictures under voiceover lines), but there is no script.md to take the lines from'
            )
            return
        s, rate = self.s, float(tl.rate)

        def frames(seconds: float) -> int:
            return max(0, timebase.seconds_to_frames(seconds, tl.rate))

        # A block is a run of pictures under the same lines; a group is blocks with nothing between them.
        groups: list[list[_Block]] = []
        last_vo: tuple[int, ...] = ()
        for el in tl.elements:
            if not isinstance(el, Piece) or not el.vo:
                last_vo = ()
                continue
            if not last_vo:
                groups.append([])
            if el.vo != last_vo:
                groups[-1].append(_Block(vo=el.vo))
            groups[-1][-1].pieces.append(el)
            last_vo = el.vo

        placed: dict[int, _Block] = {}
        for g in groups:
            for b in g:
                for n in b.vo:
                    if n in placed:
                        tl.errors.append(
                            f"voiceover line {n} has pictures in two places (items "
                            f"{_items_of(placed[n].pieces)} and {_items_of(b.pieces)}): a line is said once. "
                            "Put its pictures next to each other"
                        )
                    placed[n] = b
        missing = sorted(n for n in placed if n not in self.voice)
        if missing:
            many = len(missing) != 1
            tl.warnings.append(
                f"voiceover line{'s' if many else ''} {_numbers(missing)} {'are' if many else 'is'} not in "
                f"script.md: the pictures planned for {'them' if many else 'it'} are left out"
            )
        tl.warnings += [ln.problem for ln in self.voice.values() if ln.problem]
        unplaced = [n for n, ln in self.voice.items() if n not in placed and ln.use != "skip"]
        if unplaced:
            many = len(unplaced) != 1
            tl.warnings.append(
                f"script line{'s' if many else ''} {_numbers(unplaced)} {'have' if many else 'has'} no pictures "
                f"in plan.json, so {'they are' if many else 'it is'} not in the edit: give items "
                '"vo": <line>, or delete the line'
            )
        if tl.errors:
            return

        gone: list[Piece] = []
        for g in groups:
            for b in g:
                b.lines = [self.voice[n] for n in b.vo if n in self.voice and self.voice[n].use != "skip"]
                if not b.lines:
                    gone += b.pieces
                    skipped = [n for n in b.vo if n in self.voice]
                    if skipped:
                        many = len(skipped) != 1
                        unread = all(self.voice[n].unrecorded for n in skipped)
                        tl.voice_notes.append(
                            f"line{'s' if many else ''} {_numbers(skipped)} "
                            + (f"{'were' if many else 'was'} not recorded" if unread else "skipped")
                            + f": item{'' if len({p.item for p in b.pieces}) == 1 else 's'} {_items_of(b.pieces)} "
                            "left out, the gap is closed"
                            + (
                                f' (to keep the point as text: {{"line": {skipped[0]}, "use": "card", "card": "…"}} '
                                'under "voiceover")'
                                if unread
                                else ""
                            )
                        )
            blocks = [b for b in g if b.lines]
            if not blocks:
                continue
            lead, tail = frames(s.voiceover_lead), frames(s.voiceover_tail)
            pos, pause = lead, 0
            bounds = [0]
            for k, b in enumerate(blocks):
                if k:  # the picture changes a moment before the next line starts
                    bounds.append(pos - min(lead, pause))
                for ln in b.lines:
                    b.rel[ln.number] = pos
                    b.frames[ln.number] = max(1, math.ceil(ln.seconds * rate - 1e-6))
                    pause = frames(ln.gap if ln.gap is not None else s.voiceover_gap)
                    pos += b.frames[ln.number] + pause
            bounds.append(pos - pause + tail)
            for k, b in enumerate(blocks):
                b.offset, b.need = bounds[k], bounds[k + 1] - bounds[k]
                gone += self._fit_block(tl, b, items)
                self._voice_blocks.append(b)
        if gone:
            out = {id(p) for p in gone}
            tl.elements = [e for e in tl.elements if id(e) not in out]
            left = {e.item for e in tl.elements}
            self._voice_gone = {p.item for p in gone} - left
        for clip, seconds, text in self._voice_short:
            spare = self._spare(tl, clip, seconds)
            tl.warnings.append(
                text + (f"Not used yet nearby: {', '.join(spare)}" if spare else "No unused b-roll was found nearby")
            )

    def _fit_block(self, tl: Timeline, b: _Block, items: dict[int, ClipItem]) -> list[Piece]:
        """Give the block's pictures the lengths its lines need. Returns the pictures left out."""
        s, rate = self.s, float(tl.rate)
        planned = [max(1, round((p.src_out - p.src_in) * rate)) for p in b.pieces]
        least = [min(c, max(1, timebase.seconds_to_frames(s.voiceover_min_shot, tl.rate))) for c in planned]
        back, fwd = [], []
        for p in b.pieces:
            lo, hi = self._room(tl, p, items[p.item])
            back.append(max(0, math.floor((p.src_in - lo) * rate + 1e-6)))
            fwd.append(max(0, math.floor((hi - p.src_out) * rate + 1e-6)))
        got, short = fit(planned, least, [x + y for x, y in zip(back, fwd)], b.need)
        names = _numbers([ln.number for ln in b.lines])
        gone, kept = [], []
        for p, n, c, f in zip(b.pieces, got, planned, fwd):
            if n == 0:
                gone.append(p)
                continue
            change = n - c
            ahead = min(change, f) if change > 0 else change
            p.src_out += ahead / rate
            p.src_in = max(0.0, p.src_in - (change - ahead) / rate)
            p.want_frames = n
            kept.append(p)
        if gone:
            one = len(b.lines) == 1
            tl.voice_notes.append(
                f"line{'' if one else 's'} {names} {'is' if one else 'are'} shorter than "
                f"{'its' if one else 'their'} pictures: item{'' if len({p.item for p in gone}) == 1 else 's'} "
                f"{_items_of(gone)} left out"
            )
        if len(kept) == 1 and got[0] < least[0]:
            tl.warnings.append(
                f"voiceover line{'' if len(b.lines) == 1 else 's'} {names}: the picture (item {kept[0].item}) is on screen for only "
                f"{got[0] / rate:.1f} s, the length of the line"
            )
        b.pieces = kept
        if any(ln.use == "voice" for ln in b.lines):
            for p in kept:
                p.under_voice = True
                asked = items[p.item].volume_db
                if p.mic is not None:
                    # Under a line the clip is a picture and the sound of its place: that is the
                    # camera's, lowered as it always was. The mic is for the clip's own talking.
                    p.mic = None
                    p.volume_db = self._volume(items[p.item], p.src, self.analysis(p.src), camera=True)
                if asked is None or asked > MUTE_DB:  # a mute in the plan stays a mute
                    p.volume_db = round((p.volume_db or 0.0) + s.voiceover_duck_db, 1)
        if short:
            last = kept[-1]
            line = b.lines[-1].number
            gap = Black(
                item=last.item,
                seconds=short / rate,
                why=f"no picture for voiceover line {line}",
                section=last.section,
                short_for=line,
                want_frames=short,
            )
            tl.elements.insert(tl.elements.index(last) + 1, gap)
            one = len(kept) == 1
            # The advice is finished once every line is fitted: only then is it known what is unused.
            self._voice_short.append(
                (
                    last.clip,
                    short / rate,
                    f"voiceover line{'' if len(b.lines) == 1 else 's'} {names} "
                    f"need{'s' if len(b.lines) == 1 else ''} {b.need / rate:.1f} s of picture and "
                    f"item{'' if one else 's'} {_items_of(kept)} can give {sum(got) / rate:.1f} s (the footage "
                    f"around {'it' if one else 'them'} is used up or ends): {short / rate:.1f} s is left as a gap. "
                    f'Add an item with "vo": {line}, widen "room", or shorten the line. ',
                )
            )
        return gone

    def _spare(self, tl: Timeline, clip: str, need: float, count: int = 3) -> list[str]:
        """Wordless footage the edit does not use, from the clips shot closest to `clip`: what could
        fill a gap under a voiceover line."""
        from .broll import free_spans

        sources = self.p.sources
        here = next((k for k, s in enumerate(sources) if s.id == clip), 0)
        used: dict[str, list[tuple[float, float]]] = defaultdict(list)
        for p in tl.pieces:
            used[p.clip].append((p.src_in, p.src_out))
        found: list[tuple[int, float, str]] = []
        for k, src in sorted(enumerate(sources), key=lambda ks: abs(ks[0] - here)):
            if abs(k - here) > 6 or len(found) >= 4 * count:
                break
            try:
                a = self.analysis(src)
            except (BuildError, OSError, ValueError, KeyError):
                continue
            for shot in a.shots:
                for lo, hi in free_spans(shot.start, shot.end, a.words_in(shot.start, shot.end)):
                    for u0, u1 in sorted(used[src.id]):  # what is left after the parts already in the edit
                        if u0 < hi and lo < u1:
                            if u0 - lo >= self.s.broll_min:
                                found.append((abs(k - here), -(u0 - lo), f"{src.id} {lo:.1f}–{u0:.1f}"))
                            lo = max(lo, u1)
                    if hi - lo >= self.s.broll_min:
                        found.append((abs(k - here), -(hi - lo), f"{src.id} {lo:.1f}–{hi:.1f}"))
        # Nearest clip first; among those, a stretch long enough on its own before a longer search.
        found.sort(key=lambda f: (f[0], -f[1] < need, f[1]))
        return [text for _, _, text in found[:count]]

    def _room(self, tl: Timeline, p: Piece, it: ClipItem) -> tuple[float, float]:
        """The stretch of its clip a picture under a line may grow into: the item's `room`, or its
        camera shot; never footage that another part of the edit shows."""
        a = self.analysis(p.src)
        if it.room is not None:
            lo, hi = it.room
        else:
            shot = a.shot_at(p.src_in + 1e-3)
            lo, hi = (shot.start, shot.end) if shot else (0.0, p.src.info.duration)
        lo, hi = max(0.0, lo), min(p.src.info.duration, hi)
        items = {x.number: x for x in self.plan.items if isinstance(x, ClipItem)}
        for q in tl.pieces:
            if q is p or q.clip != p.clip:
                continue
            other = items[q.item]
            if other.allow_repeat or other.section.lower() in OPENINGS:
                continue  # a teaser may show what comes later
            if q.src_out <= p.src_in + 1e-3:
                lo = max(lo, q.src_out)
            elif q.src_in >= p.src_out - 1e-3:
                hi = min(hi, q.src_in)
        return min(lo, p.src_in), max(hi, p.src_out)

    def _voice_info(self, file: Path) -> MediaInfo:
        if file not in self._voice_files:
            self._voice_files[file] = probe(file)
        return self._voice_files[file]

    def _voice_cues(self, tl: Timeline) -> None:
        """Where each line sits on the finished timeline, and whether there is picture under all of it."""
        for b in self._voice_blocks:
            start = b.pieces[0].tl_start
            covered = start + sum(p.tl_dur for p in b.pieces)
            for ln in b.lines:
                at = start + b.rel[ln.number] - b.offset
                n = b.frames[ln.number]
                if ln.use == "card":
                    self._overlay_n += 1
                    tl.overlays.append(
                        OverlayCue(
                            number=self._overlay_n,
                            text=ln.card,
                            style=dict(VOICE_CARD),  # over a picture, not on black: it needs a backing
                            tl_start=at,
                            tl_dur=n,
                            card=b.pieces[0].item,
                        )
                    )
                    continue
                cue = VoiceCue(
                    line=ln.number,
                    text=ln.text,
                    tl_start=at,
                    tl_dur=n,
                    state=ln.state,
                    items=sorted({p.item for p in b.pieces}),
                    short=max(0, at + n - max(at, covered)),
                    tone=ln.tone,
                    beat=ln.beat,
                    file=ln.file,
                    info=self._voice_info(ln.file) if ln.file else None,
                    file_in=ln.file_in,
                    gain_db=ln.gain_db,
                    words=ln.words,
                    match=ln.match,
                    heard=ln.heard,
                )
                tl.voice.append(cue)
                if ln.match == "uncertain":
                    tl.markers.append(
                        MarkerCue(at, f"VOICEOVER: is this line {ln.number}? Heard: “{ln.heard[:120]}”", "review")
                    )
                if cue.short:
                    tl.markers.append(
                        MarkerCue(
                            max(at, covered),
                            f"VOICEOVER: line {ln.number} has no picture for {tl.secs(cue.short):.1f} s",
                            "warning",
                        )
                    )
                if ln.blanks:
                    tl.warnings.append(f"script line {ln.number} still has a blank to fill in: {', '.join(ln.blanks)}")

    # ------------------------------------------------------------------
    def _assign_punch(self, tl: Timeline) -> None:
        """Alternate 100% / punch-in across jump cuts in talking, so the jump reads as a camera change."""
        items = {it.number: it for it in self.plan.items if isinstance(it, ClipItem)}
        prev: Piece | None = None
        for el in tl.elements:
            if not isinstance(el, Piece):
                prev = None
                continue
            it = items[el.item]
            if it.frame is not None and it.frame.kind != "bars":
                prev = el  # its size is the treatment's: no punch-in on top of it
                continue
            if it.punch == "auto" and el.is_talk and prev is not None and self._is_jump(prev, el):
                el.jump = True
                el.scale = 1.0 if prev.scale > 1.0 else self.punch_scale
            elif it.punch == "auto":
                el.scale = 1.0
            prev = el

    def _is_jump(self, a: Piece, b: Piece) -> bool:
        if a.clip != b.clip or not a.is_talk:
            return False
        if not (a.src_out - 0.02 <= b.src_in <= a.src_out + 45.0):
            return False
        shots = self.analysis(a.src).shots
        sa = next((s for s in shots if s.start <= a.src_out - 0.01 < s.end), None)
        sb = next((s for s in shots if s.start <= b.src_in + 0.01 < s.end), None)
        return sa is not None and sa is sb

    def _quantise(self, tl: Timeline) -> None:
        pos = 0
        for el in tl.elements:
            el.tl_start = pos
            if isinstance(el, Piece):
                r = el.src.info.fps
                el.src_in_f = timebase.seconds_to_frames(el.src_in, r)
                src_out_f = timebase.seconds_to_frames(el.src_out, r)
                # A camera cut within a frame of an edge: put the edge exactly on the cut frame,
                # so rounding can never show one frame of the neighbouring shot.
                # With two cuts a frame apart (a flash), each edge goes to the cut it was made at, the
                # nearest in time: stepping from one cut to the next would let the flash frame through.
                cuts = [(c, timebase.seconds_to_frames(c, r)) for c in self.analysis(el.src).cut_times]
                in_f, out_f = el.src_in_f, src_out_f
                ends = [(abs(c - el.src_out), cf) for c, cf in cuts if abs(out_f - cf) <= 1 and in_f < cf]
                if ends:
                    src_out_f = min(ends)[1]
                starts = [(abs(c - el.src_in), cf) for c, cf in cuts if abs(in_f - cf) <= 1 and src_out_f > cf]
                if starts:
                    el.src_in_f = min(starts)[1]
                # Never past the last frame of the file (rounding can otherwise reach one frame beyond it).
                last = int(el.src.info.duration * float(r) + 1e-6)
                src_out_f = min(src_out_f, last)
                el.src_in_f = min(el.src_in_f, last - 1)
                # Derive the timeline length from frame-exact source edges so pieces never drift.
                src_out_f = max(el.src_in_f + 1, src_out_f)
                ideal = (src_out_f - el.src_in_f) / r * tl.rate
                room = (last - el.src_in_f) / r * tl.rate  # what the file has left from the in point
                want = round(ideal) if el.want_frames is None else el.want_frames
                el.tl_dur = max(1, min(want, int(room + 1e-9)))
                el.src_in = float(timebase.frames_to_seconds(el.src_in_f, r))
                el.src_out = el.src_in + el.tl_dur / float(tl.rate)
            elif el.want_frames is not None:
                el.tl_dur = max(1, el.want_frames)
            else:
                el.tl_dur = max(1, timebase.seconds_to_frames(el.seconds, tl.rate))
            pos += el.tl_dur

    def _check_dark(self, tl: Timeline) -> None:
        """Say which items show a shot too dark to read: sometimes the moment is worth it, and then
        the person grading has to know."""
        limit = self.p.workspace.settings.dark_luma
        dark: dict[int, str] = {}
        for pc in tl.pieces:
            if pc.item in dark or pc.src.missing:
                continue
            try:
                shots = self.analysis(pc.src).shots
            except FileNotFoundError:
                continue
            for sh in shots:
                inside = min(pc.src_out, sh.end) - max(pc.src_in, sh.start)
                if sh.luma < limit and inside > 0.5 * (pc.src_out - pc.src_in):
                    dark[pc.item] = f"item {pc.item} ({pc.clip} {sh.start:.1f}–{sh.end:.1f}, brightness {sh.luma:.0f})"
                    break
        if dark:
            tl.warnings.append(
                f"very dark picture (under {limit:g} of 255): {'; '.join(dark.values())}. Keep it only if the "
                "moment needs it, and tell the user it will need lifting in Resolve."
            )

    def _check_repeats(self, tl: Timeline) -> None:
        items = {it.number: it for it in self.plan.items if isinstance(it, ClipItem)}
        used: dict[str, list[Piece]] = {}
        for pc in tl.pieces:
            it = items[pc.item]
            repeat_ok = it.allow_repeat or it.section.lower() in OPENINGS
            for other in used.get(pc.clip, []):
                overlap = min(pc.src_out, other.src_out) - max(pc.src_in, other.src_in)
                if overlap > 0.25 and not repeat_ok:
                    tl.warnings.append(
                        f"item {pc.item}: {pc.clip} {pc.src_in:.2f}–{pc.src_out:.2f}s plays footage already used in "
                        f'item {other.item} ({overlap:.1f}s overlap). Set "allow_repeat": true if intended; an opening that '
                        f"shows what comes later is a section named {', '.join(OPENINGS[:2])}, intro or preview."
                    )
                    tl.markers.append(MarkerCue(pc.tl_start, f"REPEAT: same footage as item {other.item}", "warning"))
                    break
            if not repeat_ok:
                used.setdefault(pc.clip, []).append(pc)

    def _check_short(self, tl: Timeline) -> None:
        for pc in tl.pieces:
            secs = tl.secs(pc.tl_dur)
            if secs < self.s.min_shot and not pc.jump and not pc.is_talk:
                tl.warnings.append(f"item {pc.item}: {pc.clip} shot is only {secs:.2f}s on screen (reads as a flash)")

    # ------------------------------------------------------------------
    def resolve(self, tl: Timeline, at: Anchor, what: str) -> int | None:
        """Anchor -> timeline frame (or None + an error). The frame is never before the start of the
        timeline: a negative offset that reaches past frame 0 is an error, not a negative frame (which
        the FCPXML writer would hang on the last clip)."""
        f = self._resolve(tl, at, what)
        if f is not None and f < 0:
            tl.errors.append(
                f"{what}: {at.describe()} lands {tl.secs(-f):.2f}s before the start of the "
                f"timeline (offset {at.offset:+.2f}s)"
            )
            return None
        return f

    def _resolve(self, tl: Timeline, at: Anchor, what: str) -> int | None:
        if at.tl is not None:
            f = timebase.seconds_to_frames(at.tl, tl.rate)
            if f > tl.total_frames:
                tl.errors.append(f"{what}: timeline time {at.tl:.2f}s is past the end ({tl.duration:.2f}s)")
                return None
            return f
        if at.clip is not None and at.t is not None:
            want = at.t
            cands = [p for p in tl.pieces if p.clip == at.clip and (at.item is None or p.item == at.item)]
            hit = next((p for p in cands if p.src_in - 1e-3 <= want < p.src_out), None)
            if hit is None:
                # Inside a removed pause? Snap forward to the next kept frame of the same item.
                later = [p for p in cands if p.src_in > want and p.src_in - want <= 1.5]
                if later:
                    hit = min(later, key=lambda p: p.src_in)
                    t = hit.src_in
                elif at.item in self._voice_gone:
                    return self._after_gone(tl, at.item)
                else:
                    used = ", ".join(f"{p.src_in:.1f}–{p.src_out:.1f}" for p in cands[:8]) or "none"
                    tl.errors.append(f"{what}: {at.describe()} is not in the edit (kept ranges of {at.clip}: {used})")
                    return None
            else:
                t = want
            return (
                hit.tl_start
                + min(hit.tl_dur - 1, timebase.seconds_to_frames(t - hit.src_in, tl.rate))
                + timebase.seconds_to_frames(at.offset, tl.rate)
            )
        first = next((e for e in tl.elements if e.item == at.item), None)
        if first is None and at.item in self._voice_gone:
            return self._after_gone(tl, at.item)
        if first is None:
            tl.errors.append(f"{what}: item {at.item} does not exist or was removed entirely")
            return None
        return first.tl_start + timebase.seconds_to_frames(at.offset, tl.rate)

    @staticmethod
    def _after_gone(tl: Timeline, item: int | None) -> int:
        """Where an item's pictures would have been, had they not gone with a skipped voiceover line."""
        following = next((e for e in tl.elements if item is not None and e.item > item), None)
        return following.tl_start if following is not None else tl.total_frames

    def _overlays(self, tl: Timeline) -> None:
        from .overlays import resolve_style

        for lb in self.plan.labels:
            try:
                resolve_style(lb.style, self.label_styles)
            except ValueError as e:
                tl.errors.append(f"labels[{lb.number}]: {e}")
                continue
            if lb.at.item in self._voice_gone:
                tl.warnings.append(
                    f"labels[{lb.number}] “{lb.text}”: item {lb.at.item} was left out with its voiceover line, "
                    "so the label is left out too"
                )
                continue
            f = self.resolve(tl, lb.at, f"labels[{lb.number}]")
            if f is None:
                continue
            dur = max(1, timebase.seconds_to_frames(lb.dur, tl.rate))
            if f + dur > tl.total_frames:
                dur = tl.total_frames - f
                if dur <= 0:
                    tl.errors.append(f"labels[{lb.number}]: starts at the very end of the timeline")
                    continue
            tl.overlays.append(
                OverlayCue(number=lb.number, text=lb.text, style=lb.style, tl_start=f, tl_dur=dur, chapter=lb.chapter)
            )
        self._cards(tl)
        self._check_label_overlap(tl)

    def _cards(self, tl: Timeline) -> None:
        """A text card is a black beat with its text over all of it."""
        from .overlays import resolve_style

        cards = {it.number: it for it in self.plan.items if isinstance(it, CardItem)}
        for el in tl.elements:
            if not isinstance(el, Black) or not el.card:
                continue
            it = cards[el.item]
            try:
                resolve_style(it.style, self.label_styles)
            except ValueError as e:
                tl.errors.append(f"items[{it.number}].style: {e}")
                continue
            self._overlay_n += 1
            tl.overlays.append(
                OverlayCue(
                    number=self._overlay_n,
                    text=it.text,
                    style=it.style,
                    tl_start=el.tl_start,
                    tl_dur=el.tl_dur,
                    card=it.number,
                )
            )
            words = len(it.text.split())
            if words > CARD_MAX_WORDS:
                tl.warnings.append(
                    f"item {it.number}: the card has {words} words. A card is read in passing: keep it to "
                    f"{CARD_MAX_WORDS} or fewer, or make it two"
                )
        minutes = tl.duration / 60
        if len(cards) > max(2.0, minutes * 1.5):
            tl.warnings.append(
                f"{len(cards)} text cards in {tl.duration:.0f} s: more than about one a minute reads as slides. "
                "Keep the ones the story needs"
            )

    def _check_label_overlap(self, tl: Timeline) -> None:
        from .overlays import resolve_style

        def pos(ov: OverlayCue) -> Any:
            return resolve_style(ov.style, self.label_styles)["pos"]

        cues = sorted(tl.overlays, key=lambda o: o.tl_start)
        for i, a in enumerate(cues):
            for b in cues[i + 1 :]:
                if b.tl_start >= a.tl_start + a.tl_dur:
                    break
                pa, pb = pos(a), pos(b)
                if pa and pa == pb:
                    tl.warnings.append(
                        f"{a.name} and {b.name} are on screen together in the same "
                        f"position ({pa}); move one or change its timing"
                    )

    def _markers(self, tl: Timeline) -> None:
        for pc in tl.pieces:
            if pc.review:
                tl.markers.append(MarkerCue(pc.tl_start, f"REVIEW: {pc.review}", "review"))
        for chk in tl.filler_checks:
            for pc in tl.pieces:
                if pc.clip == chk.clip and pc.src_in <= chk.start < pc.src_out:
                    f = pc.tl_start + min(pc.tl_dur - 1, timebase.seconds_to_frames(chk.start - pc.src_in, tl.rate))
                    tl.markers.append(
                        MarkerCue(
                            f,
                            f"REVIEW: possible filler inside “{chk.word}” "
                            f"({chk.clip} {chk.start:.2f}–{chk.end:.2f}s), left in",
                            "review",
                        )
                    )
        for mk in self.plan.markers:
            frame = self.resolve(tl, mk.at, f"markers[{mk.number}]")
            if frame is not None:
                tl.markers.append(MarkerCue(min(frame, tl.total_frames - 1), mk.note, "note"))
        tl.markers.sort(key=lambda m: m.tl_frame)

    def _captions(self, tl: Timeline) -> None:
        if self.plan.captions == "custom":
            for at, text, dur in self.plan.caption_lines:
                f = self.resolve(tl, at, "captions")
                if f is not None:
                    s = tl.secs(f)
                    tl.captions.append(CaptionCue(s, min(tl.duration, s + dur), text))
            return
        if self.plan.captions != "spoken":
            return
        rate = float(tl.rate)
        said: list[tuple[tuple[float, float, str], int]] = []  # each word, and what it belongs to
        for pc in tl.pieces:
            if pc.under_voice:
                continue  # the voiceover is what is heard there, not the lowered camera sound
            base = pc.tl_start / rate
            for w in pc.words:
                if self._is_filler(w, self.audio(pc.src)):
                    continue
                s = base + (w.start - pc.src_in)
                e = base + (min(w.end, pc.src_out) - pc.src_in)
                said.append(((max(base, s), max(s + 0.05, e), w.text), pc.item))
        for cue in tl.voice:
            base, length = cue.tl_start / rate, cue.tl_dur / rate
            for ws, we, text in cue.words or spread_words(cue.text, length):
                if normalize(text) not in self.fillers:
                    # A line is its own run of captions: numbered apart from every plan item.
                    said.append(((base + ws, base + max(ws + 0.05, min(we, length)), text), -cue.line))
        said.sort(key=lambda x: x[0][0])
        tl.captions = chunk_captions(
            [w for w, _ in said], self.s.captions_max_words, self.s.captions_max_seconds, [i for _, i in said]
        )

    def _music(self, tl: Timeline) -> None:
        for mu in self.plan.music:
            path = find_music(mu.file, self.s.music_dirs, self.p.workspace.root)
            if path is None:
                tl.errors.append(
                    f"music[{mu.number}]: file {mu.file!r} not found (searched music_dirs in roughcut.toml)"
                )
                continue
            try:
                info = probe(path)
            except RuntimeError as e:  # ProbeError: not audio, damaged, zero-length
                reason = (str(e).strip().splitlines() or ["unreadable"])[-1]
                tl.errors.append(f"music[{mu.number}]: {path.name} cannot be read as audio ({reason[:160]})")
                continue
            f0 = self.resolve(tl, mu.start, f"music[{mu.number}].from")
            if f0 is None:
                continue
            f1 = self.resolve(tl, mu.end, f"music[{mu.number}].to") if mu.end else tl.total_frames
            if f1 is None:
                continue
            avail = timebase.seconds_to_frames(max(0.0, info.duration - mu.file_in), tl.rate)
            dur = min(f1 - f0, avail)
            if dur <= 0:
                tl.errors.append(f"music[{mu.number}]: ends before it starts")
                continue
            if f1 - f0 > avail:
                tl.warnings.append(
                    f"music[{mu.number}]: {path.name} is shorter than its span; it stops "
                    f"{tl.secs(f1 - f0 - avail):.1f}s early"
                )
            gain = mu.gain_db
            if not mu.gain_set and any(v.tl_start < f0 + dur and f0 < v.tl_start + v.tl_dur for v in tl.voice):
                gain = self.s.voiceover_music_db  # under a voice: a bed, not a song
            tl.music.append(MusicCue(mu.number, path, info, f0, dur, mu.file_in, gain))


def _numbers(ns: list[int]) -> str:
    """ "3", "3 and 4", "3, 4 and 7"."""
    parts = [str(n) for n in ns]
    return parts[0] if len(parts) == 1 else f"{', '.join(parts[:-1])} and {parts[-1]}"


def _items_of(pieces: list[Piece]) -> str:
    return _numbers(sorted({p.item for p in pieces}))


def chunk_captions(
    words: list[tuple[float, float, str]], max_words: int, max_seconds: float, items: list[int] | None = None
) -> list[CaptionCue]:
    """Group words into caption lines: break at sentence ends, pauses and between plan items (`items`
    names each word's; two items cut tightly together are still two thoughts, often from two clips),
    then split each run into evenly sized lines (no one-word orphans), each at most `max_words`
    words and ~`max_seconds` long."""
    runs: list[list[tuple[float, float, str]]] = []
    for i, w in enumerate(words):
        same_item = items is None or i == 0 or items[i] == items[i - 1]
        if (
            runs
            and runs[-1]
            and same_item
            and w[0] - runs[-1][-1][1] <= 0.5
            and not runs[-1][-1][2].endswith((".", "?", "!"))
        ):
            runs[-1].append(w)
        else:
            runs.append([w])
    cues: list[CaptionCue] = []
    for run in runs:
        n = len(run)
        span = run[-1][1] - run[0][0]
        k = max(math.ceil(n / max_words), math.ceil(span / max_seconds) if n > 1 else 1, 1)
        k = min(k, n)
        size, extra = divmod(n, k)
        i = 0
        for j in range(k):
            m = size + (1 if j < extra else 0)
            part = run[i : i + m]
            i += m
            cues.append(CaptionCue(part[0][0], part[-1][1], join_words(x[2] for x in part)))
    # No overlaps, and give very short lines a readable minimum.
    for a, b in zip(cues, cues[1:]):
        a.end = min(max(a.end, a.start + 0.7), b.start)
    if cues:
        cues[-1].end = max(cues[-1].end, cues[-1].start + 0.7)
    return cues


def find_music(name: str, dirs: list[str], root: Path) -> Path | None:
    p = Path(name).expanduser()
    if not p.is_absolute():
        p = root / p
    if p.is_file():
        return p
    needle = name.lower()
    for d in dirs:
        base = Path(d).expanduser()
        if not base.is_absolute():
            base = root / base
        if not base.is_dir():
            continue
        for f in sorted(base.rglob("*")):
            if f.suffix.lower() in (".mp3", ".wav", ".m4a", ".aif", ".aiff", ".flac") and needle in f.name.lower():
                return f
    return None
