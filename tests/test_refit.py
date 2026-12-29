"""Word times pulled off the silence they were stretched over, so pause removal can see the pause.
Audio is synthetic (tests/synth.py) and goes through the real analysis."""

from __future__ import annotations

import json

import numpy as np
import pytest

from roughcut import transcribe as tr
from roughcut.transcribe import Transcript, Word

from . import synth


def _t(*spec) -> Transcript:
    words = [Word(text=t, start=s, end=e, prob=0.95) for s, e, t in spec]
    return Transcript(words=words, segments=[list(range(len(words)))])


def _times(t: Transcript) -> list[tuple[float, float]]:
    return [(w.start, w.end) for w in t.words]


def test_pause_dragged_into_the_next_word_is_taken_out(tmp_path):
    """ "but [1.3 s pause] too much": the recogniser gives "too" the whole pause."""
    x = synth.mix(6.0, [(1.0, synth.voice(0.4)), (2.8, synth.voice(0.25, seed=2)), (3.05, synth.voice(0.5, seed=3))])
    feat = synth.features(tmp_path, x)
    t = _t((1.0, 1.4, "but"), (1.4, 3.05, "too"), (3.05, 3.55, "much"))
    changed = tr.refit_words(t, feat)
    assert [w.text for w, _, _ in changed] == ["too"] and changed[0][1:] == (1.4, 3.05)
    too = t.words[1]
    assert too.end == 3.05 and too.start == pytest.approx(2.8, abs=0.04)
    assert _times(t)[0] == (1.0, 1.4) and _times(t)[2] == (3.05, 3.55)
    assert t.refit == tr.REFIT_VERSION


def test_trailing_silence_is_taken_off_the_end(tmp_path):
    x = synth.mix(6.0, [(1.0, synth.voice(0.4)), (3.0, synth.voice(0.5, seed=3))])
    feat = synth.features(tmp_path, x)
    t = _t((1.0, 2.2, "okay"), (3.0, 3.5, "next"))
    tr.refit_words(t, feat)
    assert t.words[0].start == 1.0 and t.words[0].end == pytest.approx(1.4, abs=0.04)


@pytest.mark.parametrize("name", ["short-gap", "hiss", "held-vowel", "no-sound-at-all", "normal"])
def test_words_that_must_not_change(tmp_path, name):
    if name == "short-gap":  # 0.2 s of silence inside a word: a stop consonant, not a pause
        x = synth.mix(4.0, [(1.0, synth.voice(0.3)), (1.5, synth.voice(0.3, seed=2))])
        t = _t((1.0, 1.8, "upbeat"))
    elif name == "hiss":  # "sssso": 0.4 s with nothing in the voice band, but it is sound
        rng = np.random.default_rng(3)
        hiss = np.diff(rng.standard_normal(int(0.4 * synth.SR) + 2), 2) * 0.02  # energy up high
        x = synth.mix(4.0, [(1.0, hiss), (1.4, synth.voice(0.4)), (2.5, synth.voice(0.5, seed=5))])
        t = _t((1.0, 1.8, "so"), (2.5, 3.0, "then"))
    elif name == "held-vowel":  # "sooo" for a full second
        x = synth.mix(4.0, [(1.0, synth.hum(1.0)), (2.5, synth.voice(0.5, seed=5))])
        t = _t((1.0, 2.0, "sooo"), (2.5, 3.0, "then"))
    elif name == "no-sound-at-all":  # nothing under the word: not ours to move
        x = synth.mix(4.0, [(2.5, synth.voice(0.5, seed=5))])
        t = _t((1.0, 1.8, "ghost"), (2.5, 3.0, "then"))
    else:
        x = synth.mix(4.0, [(1.0, synth.voice(0.4)), (1.45, synth.voice(0.5, seed=2))])
        t = _t((1.0, 1.4, "hello"), (1.45, 1.95, "there"))
    before = _times(t)
    assert tr.refit_words(t, synth.features(tmp_path, x)) == []
    assert _times(t) == before


def test_refit_runs_once_and_survives_saving(tmp_path):
    x = synth.mix(6.0, [(1.0, synth.voice(0.4)), (2.8, synth.voice(0.25, seed=2))])
    feat = synth.features(tmp_path, x)
    t = _t((1.0, 1.4, "but"), (1.4, 3.05, "too"))
    assert len(tr.refit_words(t, feat)) == 1
    again = Transcript.from_dict(json.loads(json.dumps(t.to_dict())))
    assert again.refit == tr.REFIT_VERSION and _times(again) == _times(t)
    assert tr.refit_words(again, feat) == []
    assert Transcript.from_dict({"words": [[0, 1, "old"]]}).refit == 0  # transcripts from before


def test_pause_hidden_in_a_word_is_now_cut_by_the_build(fake, tmp_path):
    """End to end on the build: before the re-fit the 1.4 s pause sits inside "too" and stays in
    the edit; after it, tighten removes it like any other pause."""
    spec = [(1.0, 1.4, "but"), (1.4, 3.05, "too"), (3.05, 3.55, "much"), (3.6, 4.1, "stuff")]
    x = synth.mix(
        6.0,
        [
            (1.0, synth.voice(0.4)),
            (2.8, synth.voice(0.25, seed=2)),
            (3.05, synth.voice(0.5, seed=3)),
            (3.6, synth.voice(0.5, seed=4)),
        ],
    )
    feat = synth.features(tmp_path, x)

    def build(refit: bool):
        t = _t(*spec)
        if refit:
            tr.refit_words(t, feat)
        sid = "C001" if refit else "C002"
        fake.add(sid, 6.0, t.words)
        fake.audio[sid] = feat
        fake.analyses[sid].speech_level = round(feat.speech_level(), 1)
        return fake.builder(
            {"schema": "roughcut.plan/1", "title": "t", "items": [{"clip": sid, "in": 0.8, "out": 4.3, "why": "x"}]}
        ).build()

    stretched = build(refit=False)
    assert len(stretched.pieces) == 1  # the bug: the pause is kept
    fixed = build(refit=True)
    assert len(fixed.pieces) == 2
    pause = [r for r in fixed.removed if "pause" in r.reason]
    assert len(pause) == 1 and 1.4 < pause[0].start < 1.7 and 2.55 < pause[0].end <= 2.8
    assert [w.text for p in fixed.pieces for w in p.words] == ["but", "too", "much", "stuff"]


def test_ingest_refits_new_and_already_cached_transcripts(tmp_path, monkeypatch):
    import os
    import shutil
    import subprocess

    from click.testing import CliRunner

    from roughcut import analyze
    from roughcut.cli import main

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    footage = tmp_path / "footage"
    footage.mkdir()
    wav = synth.write_wav(
        tmp_path / "a.wav",
        synth.mix(6.0, [(1.0, synth.voice(0.4)), (2.8, synth.voice(0.25, seed=2)), (3.05, synth.voice(0.5, seed=3))]),
    )
    clip = footage / "a.mp4"
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            "testsrc2=s=320x180:r=30:d=6",
            "-i",
            str(wav),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "pcm_s16le",
            str(clip.with_suffix(".mov")),
        ],
        check=True,
    )
    clip = clip.with_suffix(".mov")
    stretched = [[1.0, 1.4, "but", 0.9], [1.4, 3.05, "too", 0.9], [3.05, 3.55, "much", 0.9]]
    clip.with_name(clip.name + ".words.json").write_text(json.dumps({"words": stretched}))
    root = tmp_path / "ws"
    root.mkdir()

    def rc(*args):
        cwd = os.getcwd()
        os.chdir(root)
        try:
            res = CliRunner().invoke(main, list(args), catch_exceptions=False)
        finally:
            os.chdir(cwd)
        assert res.exit_code == 0, res.output

    rc("init", ".")
    toml = root / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    rc("new", "trip", str(footage))
    rc("ingest", "trip")
    tjson = next((root / ".cache").glob("*/transcript.json"))
    d = json.loads(tjson.read_text())
    assert d["refit"] == tr.REFIT_VERSION
    assert d["words"][1][0] == pytest.approx(2.8, abs=0.05) and d["words"][1][1] == 3.05

    # A transcript cached by an older version: stretched times, no "refit" mark.
    d["words"] = stretched
    del d["refit"]
    tjson.write_text(json.dumps(d))
    monkeypatch.setattr(analyze.tr, "transcribe", lambda *a, **k: pytest.fail("transcribed again"))
    rc("ingest", "trip")
    d = json.loads(tjson.read_text())
    assert d["refit"] == tr.REFIT_VERSION and d["words"][1][0] == pytest.approx(2.8, abs=0.05)
    rc("pack", "trip", "--no-sheets")
    md = (root / "projects" / "trip" / "analysis" / "footage.md").read_text()
    assert "‖ 1.4s" in md or "‖ 1.3s" in md or "‖ 1.5s" in md  # the pause is now visible to whoever edits
