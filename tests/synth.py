"""Synthetic speech-like audio for tests: real samples through the real analysis, no recordings.

- `voice(...)`: a harmonic tone with moving pitch and a moving formant, like a spoken word.
- `hum(...)`: the same harmonics held steady, like "ummm" or a sustained vowel.
- `drone(...)`: a low steady tone with few harmonics, like a train or air conditioning.
- `noise(...)`: a burst of noise, like a laugh or a clap.
"""
from __future__ import annotations

import wave
from pathlib import Path

import numpy as np

from roughcut import audio

SR = 16000


def _t(seconds: float) -> np.ndarray:
    return np.arange(int(round(seconds * SR))) / SR


def _fade(x: np.ndarray, ms: float = 15.0) -> np.ndarray:
    n = min(len(x) // 2, int(SR * ms / 1000))
    if n:
        ramp = np.linspace(0, 1, n)
        x[:n] *= ramp
        x[-n:] *= ramp[::-1]
    return x


def _harmonics(f0: np.ndarray, formant: np.ndarray, amp: float) -> np.ndarray:
    """Sum of harmonics of a (possibly moving) pitch, shaped by one (possibly moving) formant."""
    phase = 2 * np.pi * np.cumsum(f0) / SR
    x = np.zeros(len(f0))
    for k in range(1, 30):
        fk = k * f0
        gain = np.exp(-0.5 * ((fk - formant) / 400.0) ** 2) + 0.08 / k
        x += np.where(fk < SR / 2 - 200, gain, 0.0) * np.sin(k * phase)
    return _fade(amp * x / max(1e-9, np.sqrt(np.mean(x ** 2))))


def voice(seconds: float, amp: float = 0.1, f0: float = 130.0, seed: int = 0) -> np.ndarray:
    """A spoken word: pitch glides and the formant sweeps (syllables), so the spectrum keeps changing."""
    t = _t(seconds)
    rng = np.random.default_rng(seed)
    pitch = f0 * (1 + 0.12 * np.sin(2 * np.pi * (2.5 + rng.random()) * t + rng.random() * 6))
    formant = 1100 + 700 * np.sin(2 * np.pi * (4 + 2 * rng.random()) * t + rng.random() * 6)
    return _harmonics(pitch, formant, amp)


def hum(seconds: float, amp: float = 0.1, f0: float = 120.0, formant: float = 600.0) -> np.ndarray:
    """A held "ummm": steady pitch, steady spectrum."""
    t = _t(seconds)
    return _harmonics(np.full(len(t), f0), np.full(len(t), formant), amp)


def drone(seconds: float, amp: float = 0.05, f0: float = 150.0) -> np.ndarray:
    """A train or air conditioner: a low steady tone and its first few harmonics, no formant."""
    t = _t(seconds)
    x = sum(np.sin(2 * np.pi * f0 * k * t) / k ** 2 for k in (1, 2, 3))
    return amp * x / np.sqrt(np.mean(x ** 2))


def noise(seconds: float, amp: float = 0.15, seed: int = 1) -> np.ndarray:
    """A laugh-like burst: broadband, pulsing, no steady pitch."""
    t = _t(seconds)
    x = np.random.default_rng(seed).standard_normal(len(t)) * (0.6 + 0.4 * np.sin(2 * np.pi * 6 * t))
    return _fade(amp * x / np.sqrt(np.mean(x ** 2)))


def mix(duration: float, parts: list[tuple[float, np.ndarray]], floor: float = 0.0005, seed: int = 9) -> np.ndarray:
    """Place sounds at their start times on a quiet noise floor."""
    out = np.random.default_rng(seed).standard_normal(int(round(duration * SR))) * floor
    for start, x in parts:
        a = int(round(start * SR))
        b = min(len(out), a + len(x))
        out[a:b] += x[: b - a]
    return np.clip(out, -1, 1).astype(np.float32)


def write_wav(path: Path, x: np.ndarray) -> Path:
    with wave.open(str(path), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SR)
        w.writeframes((x * 32767).astype(np.int16).tobytes())
    return path


def features(tmp: Path, x: np.ndarray, name: str = "a.wav") -> audio.AudioFeatures:
    """The real analysis (voice-band energy, VAD) of synthetic samples."""
    return audio.analyze_wav(write_wav(tmp / name, x))
