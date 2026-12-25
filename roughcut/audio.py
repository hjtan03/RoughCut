"""Audio analysis on a 16 kHz mono wav, in 10 ms frames.

- `voice_db`: energy in the 250-3800 Hz band (where speech lives), in dBFS.
- `total_db`: full-band energy.
- `vad`: WebRTC voice activity, one flag per 10 ms frame.

Cut points are chosen on `voice_db` (the quietest moment in the voice band),
which is more robust than a full-band threshold when there is wind, traffic or
music under the voice.
"""
from __future__ import annotations

import wave
from dataclasses import dataclass
from pathlib import Path

import numpy as np

HOP_S = 0.01           # analysis frame = 10 ms
_WIN = 480             # 30 ms window at 16 kHz
_HOP = 160
_SR = 16000
_FLOOR_DB = -96.0


@dataclass
class AudioFeatures:
    voice_db: np.ndarray   # float32, one value per 10 ms
    total_db: np.ndarray
    vad: np.ndarray        # bool
    duration: float

    @property
    def n(self) -> int:
        return len(self.voice_db)

    def idx(self, t: float) -> int:
        return int(min(max(round(t / HOP_S), 0), max(self.n - 1, 0)))

    def speech_level(self) -> float:
        """Typical voice-band level while someone talks (dBFS)."""
        v = self.voice_db[self.vad]
        if len(v) < 50:
            v = self.voice_db[self.voice_db > np.percentile(self.voice_db, 70)] if self.n else v
        return float(np.median(v)) if len(v) else -30.0

    def quiet_threshold(self) -> float:
        noise = float(np.percentile(self.voice_db, 10)) if self.n else _FLOOR_DB
        return max(noise + 6.0, self.speech_level() - 22.0)

    def silent(self) -> np.ndarray:
        """One flag per 10 ms: nothing is sounding. Quiet in the voice band AND across the whole
        band, so the unvoiced parts of words ("s", "t", "f": hiss above the voice band) are not
        mistaken for silence."""
        if not self.n:
            return np.zeros(0, bool)
        noise = float(np.percentile(self.total_db, 10))
        talking = self.total_db[self.vad]
        level = float(np.median(talking)) if len(talking) >= 50 else self.speech_level()
        return (self.voice_db <= self.quiet_threshold()) & (self.total_db <= max(noise + 6.0, level - 22.0))

    def silent_runs(self, lo: float, hi: float, min_len_s: float) -> list[tuple[float, float]]:
        """Unbroken silent stretches of at least `min_len_s` inside [lo, hi]."""
        a, b = self.idx(lo), self.idx(hi)
        if b <= a:
            return []
        flags = self.silent()[a:b + 1]
        out, start = [], None
        for i, on in enumerate([*flags, False]):
            if on and start is None:
                start = i
            elif not on and start is not None:
                if (i - start) * HOP_S >= min_len_s - 1e-9:
                    out.append(((a + start) * HOP_S, (a + i) * HOP_S))
                start = None
        return out

    def quietest(self, lo: float, hi: float) -> float:
        """Time of the quietest 10 ms frame in [lo, hi] (voice band, lightly smoothed)."""
        a, b = self.idx(lo), self.idx(hi)
        if b <= a:
            return lo
        seg = self.voice_db[a:b + 1]
        if len(seg) >= 3:
            seg = np.convolve(seg, np.ones(3) / 3, mode="same")
        # Prefer the centre among equally quiet frames, so cuts don't hug a word edge.
        quiet = np.flatnonzero(seg <= seg.min() + 1.0)
        pick = quiet[np.argmin(np.abs(quiet - (len(seg) - 1) / 2))]
        return (a + int(pick)) * HOP_S

    def is_quiet(self, lo: float, hi: float, thresh: float | None = None) -> bool:
        a, b = self.idx(lo), self.idx(hi)
        if b <= a:
            return True
        thresh = self.quiet_threshold() if thresh is None else thresh
        return float(np.percentile(self.voice_db[a:b + 1], 80)) <= thresh

    def voiced_run(self, lo: float, hi: float, level: float) -> float:
        """Longest unbroken stretch (seconds) inside [lo, hi] where the voice band is above `level`."""
        a, b = self.idx(lo), self.idx(hi)
        if b <= a or not self.n:
            return 0.0
        best = run = 0
        for on in self.voice_db[a:b + 1] > level:
            run = run + 1 if on else 0
            best = max(best, run)
        return best * HOP_S

    def loud_fraction(self, lo: float, hi: float, level: float) -> float:
        a, b = self.idx(lo), self.idx(hi)
        if b <= a:
            return 0.0
        return float(np.mean(self.total_db[a:b + 1] >= level))


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as wf:
        if wf.getsampwidth() != 2 or wf.getnchannels() != 1 or wf.getframerate() != _SR:
            raise ValueError(f"{path} must be 16 kHz mono PCM16")
        data = wf.readframes(wf.getnframes())
    return np.frombuffer(data, dtype=np.int16).astype(np.float32) / 32768.0


def analyze_wav(path: Path, vad_aggressiveness: int = 2) -> AudioFeatures:
    x = read_wav(path)
    duration = len(x) / _SR
    n = int(np.ceil(len(x) / _HOP)) if len(x) else 0
    voice = np.full(n, _FLOOR_DB, dtype=np.float32)
    total = np.full(n, _FLOOR_DB, dtype=np.float32)
    if n:
        pad = np.concatenate([np.zeros(_WIN // 2, np.float32), x, np.zeros(_WIN, np.float32)])
        freqs = np.fft.rfftfreq(_WIN, 1 / _SR)
        band = (freqs >= 250) & (freqs <= 3800)
        window = np.hanning(_WIN).astype(np.float32)
        norm = float(np.sum(window ** 2))
        chunk = 6000  # frames per FFT batch (60 s) keeps memory flat on long files
        for start in range(0, n, chunk):
            stop = min(n, start + chunk)
            idx = np.arange(start, stop)[:, None] * _HOP + np.arange(_WIN)[None, :]
            frames = pad[idx] * window
            power = np.abs(np.fft.rfft(frames, axis=1)) ** 2 / norm
            total[start:stop] = 10 * np.log10(np.maximum(power.sum(axis=1) * 2 / _WIN, 1e-10))
            voice[start:stop] = 10 * np.log10(np.maximum(power[:, band].sum(axis=1) * 2 / _WIN, 1e-10))
    vad = _vad_flags(x, n, vad_aggressiveness)
    return AudioFeatures(voice_db=voice, total_db=total, vad=vad, duration=duration)


def _vad_flags(x: np.ndarray, n: int, aggressiveness: int) -> np.ndarray:
    try:
        import webrtcvad
    except ImportError:  # pragma: no cover - dependency is required, but degrade gracefully
        return np.zeros(n, dtype=bool)
    vad = webrtcvad.Vad(aggressiveness)
    pcm = (np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes()
    step = 480 * 2  # 30 ms
    flags = np.zeros(n, dtype=bool)
    for k, off in enumerate(range(0, len(pcm) - step + 1, step)):
        if vad.is_speech(pcm[off:off + step], _SR):
            flags[k * 3:k * 3 + 3] = True
    return flags[:n]


def intervals(mask: np.ndarray, min_len_s: float = 0.0, merge_gap_s: float = 0.0) -> list[tuple[float, float]]:
    """Runs of True in a 10 ms mask, as (start, end) seconds."""
    if not len(mask):
        return []
    m = np.concatenate([[False], mask.astype(bool), [False]])
    edges = np.flatnonzero(np.diff(m.astype(np.int8)))
    runs = [(s * HOP_S, e * HOP_S) for s, e in zip(edges[::2], edges[1::2])]
    merged: list[tuple[float, float]] = []
    for s, e in runs:
        if merged and s - merged[-1][1] <= merge_gap_s:
            merged[-1] = (merged[-1][0], e)
        else:
            merged.append((s, e))
    return [(round(s, 2), round(e, 2)) for s, e in merged if e - s >= min_len_s]


def loud_events(feat: AudioFeatures, word_spans: list[tuple[float, float]]) -> list[tuple[float, float, float]]:
    """Loud stretches nobody is talking in (laughs, cheers, music, traffic): (start, end, peak_db)."""
    if not feat.n:
        return []
    # Loud relative to the voice AND to this clip's own background (street noise isn't an event).
    floor = float(np.percentile(feat.total_db, 30))
    level = max(feat.speech_level() - 6.0, floor + 10.0)
    mask = feat.total_db >= level
    for s, e in word_spans:
        mask[feat.idx(s - 0.08):feat.idx(e + 0.08) + 1] = False
    out = []
    for s, e in intervals(mask, min_len_s=0.35, merge_gap_s=0.2):
        a, b = feat.idx(s), feat.idx(e)
        out.append((s, e, round(float(feat.total_db[a:b + 1].max()), 1)))
    return out


def save(feat: AudioFeatures, path: Path) -> None:
    np.savez_compressed(path, voice_db=feat.voice_db.astype(np.float16), total_db=feat.total_db.astype(np.float16),
                        vad=feat.vad, duration=np.array([feat.duration]))


def load(path: Path) -> AudioFeatures:
    d = np.load(path)
    return AudioFeatures(voice_db=d["voice_db"].astype(np.float32), total_db=d["total_db"].astype(np.float32),
                         vad=d["vad"].astype(bool), duration=float(d["duration"][0]))


def silent_features(duration: float) -> AudioFeatures:
    n = int(np.ceil(duration / HOP_S))
    return AudioFeatures(voice_db=np.full(n, _FLOOR_DB, np.float32), total_db=np.full(n, _FLOOR_DB, np.float32),
                         vad=np.zeros(n, bool), duration=duration)
