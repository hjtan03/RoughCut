"""Dialogue loudness: BS.1770 measurement on speech only, one levelling gain per clip, and the
rendered preview checked with ffmpeg's ebur128."""
from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner

from roughcut import loudness
from roughcut.cli import main
from roughcut.config import Settings

from .conftest import FakeProject, words_from

SR = 16000


def _sine(freq: float, seconds: float, amp: float) -> np.ndarray:
    return (amp * np.sin(2 * np.pi * freq * np.arange(int(seconds * SR)) / SR)).astype(np.float32)


def _voice(seconds: float, rms_db: float, seed: int = 0) -> np.ndarray:
    """Speech-band tones at a given RMS level."""
    t = np.arange(int(seconds * SR)) / SR
    x = sum(np.sin(2 * np.pi * f * t + seed + k) for k, f in enumerate((180, 420, 950, 1800)))
    return (x / np.sqrt(np.mean(x ** 2)) * 10 ** (rms_db / 20)).astype(np.float32)


def test_reference_sine_reads_minus_3():
    # BS.1770: a full-scale 997 Hz sine on one channel is -3.01 LKFS.
    blocks = loudness.block_loudness(_sine(997, 5, 1.0), SR)
    assert loudness.gated(blocks) == pytest.approx(-3.01, abs=0.1)


def test_level_change_is_tracked_db_for_db():
    a = loudness.speech_lufs(_voice(6, -30), SR, [(0, 6)])
    b = loudness.speech_lufs(_voice(6, -12), SR, [(0, 6)])
    assert b - a == pytest.approx(18.0, abs=0.05)


def test_wind_and_music_outside_speech_do_not_count():
    quiet_talk = _voice(4, -35)
    alone = loudness.speech_lufs(quiet_talk, SR, [(0, 4)])
    rng = np.random.default_rng(1)
    wind = (rng.standard_normal(6 * SR) * 0.3).astype(np.float32)        # about -10 dBFS, far louder
    music = _sine(330, 5, 0.5)
    x = np.concatenate([wind, quiet_talk, music])
    mixed = loudness.speech_lufs(x, SR, [(6.0, 10.0)])
    assert mixed == pytest.approx(alone, abs=0.5)
    # Measured over everything, the same file reads more than 15 LU louder.
    assert loudness.gated(loudness.block_loudness(x, SR)) > alone + 15


def test_pauses_between_words_are_gated_out():
    talk = _voice(3, -25)
    silence = np.zeros(3 * SR, np.float32)
    x = np.concatenate([talk, silence, talk])
    whole_span = loudness.speech_lufs(x, SR, [(0, 9)])           # VAD glued the pause in
    assert whole_span == pytest.approx(loudness.speech_lufs(talk, SR, [(0, 3)]), abs=0.3)


def test_too_little_speech_is_not_measured():
    assert loudness.speech_lufs(_voice(5, -20), SR, []) is None
    assert loudness.speech_lufs(_voice(5, -20), SR, [(1.0, 1.4)]) is None
    assert loudness.speech_lufs(np.zeros(5 * SR, np.float32), SR, [(0, 5)]) is None


def test_words_are_preferred_over_voice_activity():
    assert loudness.speech_regions([(1.0, 1.5), (1.52, 2.0)], [(0.0, 9.0)]) == [(0.95, 2.05)]
    assert loudness.speech_regions([], [(0.0, 2.0), (3.0, 4.0)]) == [(0.0, 2.0), (3.0, 4.0)]


def test_gain_is_capped_both_ways():
    assert loudness.gain_for(-30.0, -16.0, 12.0) == (12.0, True)
    assert loudness.gain_for(-2.0, -16.0, 12.0) == (-12.0, True)
    assert loudness.gain_for(-10.0, -16.0, 12.0) == (-6.0, False)
    assert loudness.gain_for(None, -16.0, 12.0) == (0.0, False)


# ---------------------------------------------------------------- build

def _plan(*items):
    return {"schema": "roughcut.plan/1", "title": "t", "items": list(items)}


def _two_clips(tmp_path, settings=None):
    fake = FakeProject(tmp_path, settings)
    for sid, lufs in (("C001", -30.0), ("C002", -10.0), ("C003", None)):
        words = words_from([(1.0, 1.5, "hello"), (1.6, 2.2, "there")]) if lufs is not None else []
        fake.add(sid, 10.0, words)
        fake.analyses[sid].speech_lufs = lufs
    return fake


def test_each_clip_gets_one_gain_towards_the_target(tmp_path):
    fake = _two_clips(tmp_path)
    tl = fake.builder(_plan({"clip": "C001", "in": 0.5, "out": 3.0, "why": "quiet mic"},
                            {"clip": "C002", "in": 0.5, "out": 3.0, "why": "hot mic"},
                            {"clip": "C003", "in": 0.5, "out": 3.0, "why": "b-roll"})).build()
    vol = {p.clip: p.volume_db for p in tl.pieces}
    assert vol == {"C001": 12.0, "C002": -6.0, "C003": None}
    assert tl.gains["C001"].capped and not tl.gains["C002"].capped
    assert tl.gains["C003"].lufs is None and tl.gains["C003"].gain_db == 0.0
    assert any("C001" in w and "limit" in w for w in tl.warnings)


def test_plan_mute_wins_and_plan_change_adds(tmp_path):
    fake = _two_clips(tmp_path)
    tl = fake.builder(_plan({"clip": "C002", "in": 0.5, "out": 3.0, "why": "a", "volume_db": "mute"},
                            {"clip": "C002", "in": 4.0, "out": 6.0, "why": "b", "volume_db": -3},
                            {"clip": "C003", "in": 0.5, "out": 3.0, "why": "c", "volume_db": -3})).build()
    assert [p.volume_db for p in tl.pieces] == [-96.0, -9.0, -3.0]


def test_target_and_switch_come_from_settings(tmp_path):
    fake = _two_clips(tmp_path, Settings(loudness_target=-20.0, loudness_max_gain=20.0))
    tl = fake.builder(_plan({"clip": "C001", "in": 0.5, "out": 3.0, "why": "a"})).build()
    assert tl.pieces[0].volume_db == 10.0
    off = _two_clips(tmp_path / "off", Settings(normalize_loudness=False))
    tl = off.builder(_plan({"clip": "C001", "in": 0.5, "out": 3.0, "why": "a"})).build()
    assert tl.pieces[0].volume_db is None and not tl.gains


# ---------------------------------------------------------------- rendered preview, measured with ebur128

def _ebur128(path: Path, start: float | None = None, dur: float | None = None) -> float:
    cmd = ["ffmpeg", "-hide_banner", "-nostats"]
    if start is not None:
        cmd += ["-ss", f"{start:.3f}", "-t", f"{dur:.3f}"]
    cmd += ["-i", str(path), "-vn", "-af", "ebur128", "-f", "null", "-"]
    err = subprocess.run(cmd, capture_output=True, text=True, check=True).stderr
    return float(re.findall(r"I:\s+(-?[\d.]+) LUFS", err)[-1])


def _make_clip(path: Path, lufs: float, seconds: float = 6.0) -> None:
    """A test clip whose audio measures `lufs` (speech-band tones; two passes: measure, then correct)."""
    tones = "+".join(f"sin(2*PI*{f}*t)" for f in (180, 420, 950, 1800))
    raw = path.with_suffix(".raw.wav")
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"aevalsrc=0.02*({tones}):s=48000:d={seconds}",
                    str(raw)], check=True)
    fix = lufs - _ebur128(raw)
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=s=320x180:r=30:d={seconds}",
                    "-i", str(raw), "-af", f"volume={fix:.2f}dB", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "pcm_s16le", "-shortest", str(path)], check=True)
    raw.unlink()
    assert _ebur128(path) == pytest.approx(lufs, abs=0.2)
    # Sidecar transcript: someone "talks" for the whole clip.
    words = [[round(0.2 + 0.5 * k, 2), round(0.6 + 0.5 * k, 2), "word", 0.99] for k in range(int((seconds - 0.4) / 0.5))]
    path.with_name(path.name + ".words.json").write_text(json.dumps({"words": words}))


@pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")
def test_quiet_and_hot_clips_land_together_in_the_preview(tmp_path):
    footage = tmp_path / "footage"
    footage.mkdir()
    levels = {"a_quiet.mov": -30.0, "b_hot.mov": -10.0, "c_soft.mov": -26.0}
    for name, lufs in levels.items():
        _make_clip(footage / name, lufs)
    ws = tmp_path / "ws"
    ws.mkdir()
    runner = CliRunner()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(ws)
        try:
            res = runner.invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output
        return res.output

    rc("init", ".")
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    rc("new", "mix", str(footage))
    rc("ingest", "mix")
    proj = ws / "projects" / "mix"
    sources = {Path(s["path"]).name: s["id"] for s in json.loads((proj / "project.json").read_text())["sources"]}
    order = ["a_quiet.mov", "b_hot.mov", "c_soft.mov"]
    plan = {"schema": "roughcut.plan/1", "title": "mix", "items": [
        {"clip": sources[n], "in": 0.5, "out": 5.5, "why": n, "tighten": False, "snap": False, "punch": "none"}
        for n in order]}
    (proj / "plan.json").write_text(json.dumps(plan))

    def build_and_measure():
        rc("build", "mix")
        out = proj / "out" / (proj / "out" / "LATEST").read_text().strip()
        st = json.loads((out / "timeline.json").read_text())
        got = {}
        for name, el in zip(order, st["elements"]):
            got[name] = _ebur128(out / "mix_preview.mp4", el["at"] + 0.3, el["dur"] - 0.6)
        return got, st, (out / "report.md").read_text()

    got, st, report = build_and_measure()
    # Inside the +/-12 dB limit, clips 16 LU apart come out together, at the target.
    assert got["b_hot.mov"] == pytest.approx(-16.0, abs=0.7)
    assert got["c_soft.mov"] == pytest.approx(-16.0, abs=0.7)
    assert abs(got["b_hot.mov"] - got["c_soft.mov"]) < 1.0
    # -30 needs +14 dB; the limit gives +12, so it lands at -18 and the report says so.
    assert got["a_quiet.mov"] == pytest.approx(-18.0, abs=0.7)
    gains = st["gains"]
    assert gains[sources["a_quiet.mov"]]["capped"] and gains[sources["a_quiet.mov"]]["gain_db"] == 12.0
    assert gains[sources["b_hot.mov"]]["gain_db"] == pytest.approx(-6.0, abs=0.3)
    assert "## Dialogue loudness" in report and "(limit)" in report

    # With the limit raised, -30 and -10 come out within 1 LU of each other.
    toml.write_text(toml.read_text().replace("loudness_max_gain = 12.0", "loudness_max_gain = 15.0"))
    got, _, _ = build_and_measure()
    assert abs(got["a_quiet.mov"] - got["b_hot.mov"]) < 1.0
