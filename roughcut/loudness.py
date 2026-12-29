"""Speech loudness per clip (ITU-R BS.1770 integrated, gated), measured on speech only.

Clips from different devices arrive at very different levels. Ingest measures how loud the
*talking* in each clip is; wind, traffic and room music between the words are left out so
they cannot skew the number. The build then sets one gain per clip so dialogue lands near
the target.

Method: 400 ms blocks with 75% overlap, K-weighting applied to each block's power spectrum
(the frequency response of the two BS.1770 filters, evaluated at the analysis sample rate),
only blocks that sit mostly on speech, then the standard absolute (-70 LUFS) and relative
(-10 LU) gates.

The value matches what ffmpeg's `ebur128` reports for the clip's audio mixed to mono, which is
also what it reports for the preview (ffmpeg up-mixes mono to stereo at -3 dB per channel, so the
loudness is unchanged). A mono clip on a stereo track in Resolve can read up to 3 LU higher,
depending on the track's pan law; the gain between clips is right either way.
"""
from __future__ import annotations

import math

import numpy as np

BLOCK_S = 0.4
STEP_S = 0.1
ABS_GATE = -70.0
REL_GATE = -10.0
MIN_SPEECH_S = 1.0          # below this there is too little talking to measure


def _k_weight_power(freqs: np.ndarray, sr: int) -> np.ndarray:
    """|H(f)|^2 of the BS.1770 pre-filter (high shelf) followed by the RLB high-pass, for sample rate `sr`."""
    def biquad(b, a):
        z = np.exp(-2j * np.pi * freqs / sr)
        return (b[0] + b[1] * z + b[2] * z ** 2) / (a[0] + a[1] * z + a[2] * z ** 2)

    # Stage 1: high shelf, +4 dB above ~1.5 kHz (head model).
    f0, gain_db, q = 1681.974450955533, 3.999843853973347, 0.7071752369554196
    k = np.tan(np.pi * f0 / sr)
    vh = 10 ** (gain_db / 20)
    vb = vh ** 0.4996667741545416
    a0 = 1 + k / q + k * k
    shelf = biquad([(vh + vb * k / q + k * k) / a0, 2 * (k * k - vh) / a0, (vh - vb * k / q + k * k) / a0],
                   [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0])
    # Stage 2: RLB high-pass at ~38 Hz.
    f0, q = 38.13547087602444, 0.5003270373238773
    k = np.tan(np.pi * f0 / sr)
    a0 = 1 + k / q + k * k
    highpass = biquad([1.0, -2.0, 1.0], [1.0, 2 * (k * k - 1) / a0, (1 - k / q + k * k) / a0])
    return np.abs(shelf * highpass) ** 2


def block_loudness(x: np.ndarray, sr: int) -> np.ndarray:
    """K-weighted loudness (LUFS, one channel) of each 400 ms block, stepping 100 ms."""
    size, step = int(round(BLOCK_S * sr)), int(round(STEP_S * sr))
    n = (len(x) - size) // step + 1 if len(x) >= size else 0
    out = np.full(max(n, 0), -np.inf, dtype=np.float64)
    if n <= 0:
        return out
    weight = _k_weight_power(np.fft.rfftfreq(size, 1 / sr), sr)
    weight[1:] *= 2.0   # one-sided spectrum: every bin but DC (and Nyquist, negligible) counts twice
    chunk = 2000        # blocks per FFT batch keeps memory flat on long files
    for start in range(0, n, chunk):
        stop = min(n, start + chunk)
        idx = np.arange(start, stop)[:, None] * step + np.arange(size)[None, :]
        power = np.abs(np.fft.rfft(x[idx], axis=1)) ** 2
        mean_square = (power * weight).sum(axis=1) / (size * size)
        out[start:stop] = -0.691 + 10 * np.log10(np.maximum(mean_square, 1e-12))
    return out


def gated(blocks: np.ndarray) -> float | None:
    """BS.1770 integrated loudness of a set of block loudness values."""
    blocks = blocks[blocks > ABS_GATE]
    if not len(blocks):
        return None
    energy = 10 ** ((blocks + 0.691) / 10)
    rel = -0.691 + 10 * np.log10(energy.mean()) + REL_GATE
    kept = energy[blocks > rel]
    if not len(kept):
        return None
    return float(-0.691 + 10 * np.log10(kept.mean()))


def speech_lufs(x: np.ndarray, sr: int, speech: list[tuple[float, float]]) -> float | None:
    """Integrated loudness of the speech in `x` (mono float samples), or None if there is too little.

    `speech` is where someone talks, in seconds. Only blocks at least half covered by speech count."""
    if not speech or sum(e - s for s, e in speech) < MIN_SPEECH_S:
        return None
    covered = np.zeros(len(x) + 1, dtype=np.float64)
    for s, e in speech:
        a, b = max(0, int(s * sr)), min(len(x), int(e * sr))
        if b > a:
            covered[a] += 1
            covered[b] -= 1
    on = np.cumsum(covered[:-1]) > 0
    # Silence everything that is not speech first: a block that straddles the edge of a word must not
    # pick up the wind or music next to it (one loud neighbour would outweigh the whole quiet line).
    blocks = block_loudness(np.where(on, x, 0.0).astype(np.float32), sr)
    if not len(blocks):
        return None
    csum = np.concatenate([[0], np.cumsum(on)])
    size, step = int(round(BLOCK_S * sr)), int(round(STEP_S * sr))
    starts = np.arange(len(blocks)) * step
    share = (csum[starts + size] - csum[starts]) / size
    value = gated(blocks[share >= 0.5])
    return None if value is None else round(value, 2)


def speech_regions(words: list[tuple[float, float]], vad: list[tuple[float, float]],
                   pad: float = 0.05) -> list[tuple[float, float]]:
    """Where to measure: transcribed words when there are any (voice activity alone also fires on
    wind and on singing in background music), otherwise voice activity."""
    spans = sorted((max(0.0, s - pad), e + pad) for s, e in words) if words else sorted(vad)
    merged: list[tuple[float, float]] = []
    for s, e in spans:
        if merged and s <= merged[-1][1]:
            merged[-1] = (merged[-1][0], max(merged[-1][1], e))
        else:
            merged.append((s, e))
    return merged


# A clip that lands this close to the target is on it as far as anyone can hear (a level step has
# to be about 1 dB before it is noticed). A limit that costs less than this is not reported: a list
# of clips that are "0.1 dB quiet" buries the ones that really are.
AUDIBLE_MISS_DB = 0.5


def gain_for(lufs: float | None, target: float, max_gain: float, peak: float | None = None,
             ceiling: float = -1.0) -> tuple[float, str]:
    """(gain in dB, limit hit) that moves `lufs` to `target`.

    Two limits: never more than +/- max_gain, and never so much that the clip's true peak (`peak`,
    dBTP; None = unknown) ends above `ceiling`. The limit is "" (none), "gain" or "peak"; when both
    would apply it names the one that decided the result. A limit is only named when it leaves the
    clip audibly off the target (more than AUDIBLE_MISS_DB); the gain is held back either way."""
    if lufs is None:
        return 0.0, ""
    want = target - lufs
    gain, limit = min(max_gain, max(-max_gain, want)), ""
    if abs(want - gain) > 1e-9:
        limit = "gain"
    if peak is not None and peak + gain > ceiling + 1e-9:
        # Round down, so the peak really stays at or under the ceiling.
        gain, limit = math.floor((ceiling - peak) * 10 + 1e-6) / 10, "peak"
    else:
        gain = round(gain, 1)
    return gain, (limit if abs(want - gain) > AUDIBLE_MISS_DB + 1e-6 else "")
