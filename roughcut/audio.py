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
SAMPLE_RATE = _SR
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
    # 1e-9: the times are products of 0.01, so a run exactly `min_len_s` long can come out a hair
    # under it depending on where it starts.
    return [(round(s, 2), round(e, 2)) for s, e in merged if e - s >= min_len_s - 1e-9]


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


# --- steady voiced stretches ("ummm") --------------------------------------------------------
HUM_MIN_S = 0.15            # shorter than any spoken "uh"
HUM_MAX_S = 1.2             # longer is a held note, a drone, music: not a hesitation
HUM_PERIODICITY = 0.45      # normalised autocorrelation peak: there is a pitch
HUM_PITCH_HZ = (70.0, 400.0)
HUM_MEDIAN_DEV = 0.5        # semitones from the stretch's own median pitch (half of them within this)
HUM_P90_DEV = 1.5           # ... and nine in ten within this: speech melody and laughter move more
HUM_MAX_FLUX = 0.08         # mean frame-to-frame spectral change (0 = identical, 1 = unrelated)
HUM_BELOW_SPEECH_DB = 12.0  # at most this far under the clip's talking level: said, not background
_PWIN = 640                 # 40 ms pitch window


def _pitch_track(x: np.ndarray) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Per 10 ms frame (centred like the energy frames): periodicity 0..1, pitch in Hz, and
    spectral change against the previous frame."""
    n = int(np.ceil(len(x) / _HOP)) if len(x) else 0
    per = np.zeros(n, np.float32)
    f0 = np.zeros(n, np.float32)
    flux = np.zeros(n, np.float32)
    if not n:
        return per, f0, flux
    pad = np.concatenate([np.zeros(_PWIN // 2, np.float32), x, np.zeros(_PWIN, np.float32)])
    window = np.hanning(_PWIN).astype(np.float32)
    lo, hi = int(_SR / HUM_PITCH_HZ[1]), int(_SR / HUM_PITCH_HZ[0])
    top = int(3200 / (_SR / 2048))                  # compare spectra up to 3.2 kHz
    prev = None
    for start in range(0, n, 4000):
        stop = min(n, start + 4000)
        idx = np.arange(start, stop)[:, None] * _HOP + np.arange(_PWIN)[None, :]
        frames = pad[idx]
        frames = (frames - frames.mean(axis=1, keepdims=True)) * window
        spec = np.fft.rfft(frames, 2048, axis=1)
        ac = np.fft.irfft(np.abs(spec) ** 2, axis=1)[:, :hi + 1]
        ac = ac / np.maximum(ac[:, :1], 1e-12)
        lag = lo + np.argmax(ac[:, lo:hi + 1], axis=1)
        per[start:stop] = ac[np.arange(stop - start), lag]
        f0[start:stop] = _SR / lag
        mag = np.abs(spec[:, :top])
        mag = mag / (np.linalg.norm(mag, axis=1, keepdims=True) + 1e-9)
        ext = mag if prev is None else np.concatenate([prev[None, :], mag])
        d = 1.0 - np.sum(ext[1:] * ext[:-1], axis=1)
        flux[start + (1 if prev is None else 0):stop] = d
        prev = mag[-1]
    return per, f0, flux


def find_hums(x: np.ndarray, feat: AudioFeatures) -> list[tuple[float, float, float]]:
    """Steady voiced stretches: (start, end, pitch Hz). What a held "ummm" or "uhhh" looks like:
    a clear pitch that stays put, a spectrum that barely changes, at talking level, for 0.15–1.2 s.

    This finds the sound, not the meaning: the vowel of an ordinary word can look the same. Whether
    a stretch is a filler is decided where the words are known (the build): only a stretch no
    word accounts for is one. Laughs (noisy, pitch jumping), speech melody, music with moving
    notes, and a constant background hum (which raises the floor the level test starts from) do
    not pass."""
    if not feat.n or not len(x):
        return []
    per, f0, flux = _pitch_track(x)
    n = min(len(per), feat.n)
    level = max(feat.quiet_threshold(), feat.speech_level() - HUM_BELOW_SPEECH_DB)
    voiced = (per[:n] >= HUM_PERIODICITY) & (feat.voice_db[:n] > level)
    # A filler often runs straight into (or out of) a word with no break in the voice, so a voiced
    # run is not judged whole: frames where the pitch has left its neighbourhood or the spectrum is
    # changing fast end a stretch. Each stretch is then checked as a whole below.
    tone = 12 * np.log2(np.maximum(f0[:n], 1.0))
    k = 10                                              # +/- 100 ms
    padded = np.pad(tone, k, mode="edge")
    local = np.median(np.lib.stride_tricks.sliding_window_view(padded, 2 * k + 1), axis=1)
    on = voiced & (np.abs(tone - local) <= HUM_P90_DEV) & (flux[:n] <= 2 * HUM_MAX_FLUX)
    out: list[tuple[float, float, float]] = []
    for s, e in intervals(on, min_len_s=HUM_MIN_S, merge_gap_s=0.03):
        if e - s > HUM_MAX_S:
            continue
        a, b = int(round(s / HOP_S)), int(round(e / HOP_S))
        # The run may begin or end on the neighbouring word's own pitch: trim the ends back to the
        # frames that sit at the run's pitch.
        for _ in range(2):
            mid = float(np.median(tone[a:b][on[a:b]])) if on[a:b].any() else 0.0
            while a < b and (not on[a] or abs(tone[a] - mid) > HUM_P90_DEV):
                a += 1
            while b > a and (not on[b - 1] or abs(tone[b - 1] - mid) > HUM_P90_DEV):
                b -= 1
        if (b - a) * HOP_S < HUM_MIN_S - 1e-9:
            continue
        s, e = a * HOP_S, b * HOP_S
        kept = on[a:b]
        pitch = f0[a:b][kept]
        if len(pitch) < 3:
            continue
        mid = float(np.median(pitch))
        dev = np.abs(12 * np.log2(pitch / mid))
        if np.median(dev) > HUM_MEDIAN_DEV or np.percentile(dev, 90) > HUM_P90_DEV:
            continue
        if float(flux[a:b][kept].mean()) > HUM_MAX_FLUX:
            continue
        out.append((round(float(s), 2), round(float(e), 2), round(mid, 1)))
    return out


def save(feat: AudioFeatures, path: Path) -> None:
    from .cachefile import write_npz
    write_npz(path, voice_db=feat.voice_db.astype(np.float16), total_db=feat.total_db.astype(np.float16),
              vad=feat.vad, duration=np.array([feat.duration]))


def load(path: Path) -> AudioFeatures:
    d = np.load(path)
    return AudioFeatures(voice_db=d["voice_db"].astype(np.float32), total_db=d["total_db"].astype(np.float32),
                         vad=d["vad"].astype(bool), duration=float(d["duration"][0]))


def silent_features(duration: float) -> AudioFeatures:
    n = int(np.ceil(duration / HOP_S))
    return AudioFeatures(voice_db=np.full(n, _FLOOR_DB, np.float32), total_db=np.full(n, _FLOOR_DB, np.float32),
                         vad=np.zeros(n, bool), duration=duration)
