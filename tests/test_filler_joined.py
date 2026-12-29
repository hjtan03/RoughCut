"""A filler joined to a neighbouring word with no silence between them is cut whole, whether the
recogniser wrote it down ("um") or it was only heard."""

from __future__ import annotations

import pytest

from roughcut import audio
from roughcut.transcribe import Word

from . import synth
from .conftest import FakeProject, words_from

PAUSE_KEEP = 0.12


def test_um_running_on_from_the_word_before_is_not_left_in(fake):
    """The piece ran to 3.80 s, 0.4 s into the "um", while report.md listed the um as removed."""
    words = [
        (1.0, 1.4, "so"),
        (1.45, 1.9, "today"),
        (2.85, 3.4, "taipei"),
        (3.4, 3.9, "um"),
        (4.6, 5.0, "the"),
        (5.05, 5.5, "market"),
    ]
    fake.add("C001", 12.0, words_from(words))
    tl = fake.builder({"items": [{"clip": "C001", "in": 2.5, "out": 6.0}]}).build()
    first = tl.pieces[0]
    assert first.src_out <= 3.4 + PAUSE_KEEP + 0.04, f"piece runs to {first.src_out:.2f}s; the um is 3.40–3.90"


def test_um_running_into_the_word_after_is_not_left_in(fake):
    words = [(1.0, 1.4, "so"), (1.45, 1.9, "today"), (2.85, 3.4, "um"), (3.4, 3.9, "the"), (3.95, 4.5, "market")]
    fake.add("C001", 12.0, words_from(words))
    tl = fake.builder({"items": [{"clip": "C001", "in": 0.5, "out": 6.0}]}).build()
    second = tl.pieces[1]
    assert second.src_in >= 3.4 - PAUSE_KEEP - 0.04, f"piece starts at {second.src_in:.2f}s; the um is 2.85–3.40"


def test_um_before_the_first_word_is_not_left_in(fake):
    fake.add("C001", 12.0, words_from([(2.0, 2.5, "um"), (2.5, 2.9, "so"), (2.95, 3.4, "today")]))
    tl = fake.builder({"items": [{"clip": "C001", "in": 0.5, "out": 6.0}]}).build()
    assert tl.pieces[0].src_in >= 2.5 - 0.10 - 0.04, f"piece starts at {tl.pieces[0].src_in:.2f}s; the um is 2.00–2.50"
    assert any(r.reason.startswith("filler") for r in tl.removed)


def test_the_same_sound_is_cut_the_same_whether_or_not_the_recogniser_wrote_um(tmp_path):
    """Real analysis of synthetic audio: "today-ummm ... the market"."""
    spec = [(1.00, 1.45, "so"), (1.50, 2.00, "today"), (2.00, 2.55, "um"), (3.2, 3.65, "the"), (3.7, 4.2, "market")]
    parts = [(s, synth.voice(e - s, seed=i)) for i, (s, e, t) in enumerate(spec) if t != "um"]
    samples = synth.mix(8.0, parts + [(2.0, synth.hum(0.55))])
    feat = synth.features(tmp_path, samples)
    starts = {}
    for label, said in (("transcribed", spec), ("heard", [w for w in spec if w[2] != "um"])):
        fake = FakeProject(tmp_path / label)
        fake.add("C001", 8.0, [Word(text=t, start=s, end=e, prob=0.9) for s, e, t in said])
        fake.audio["C001"] = feat
        fake.analyses["C001"].speech_level = round(feat.speech_level(), 1)
        fake.analyses["C001"].hums = audio.find_hums(samples, feat)
        tl = fake.builder({"items": [{"clip": "C001", "in": 0.5, "out": 6.5}]}).build()
        starts[label] = next(r.start for r in tl.removed if r.reason.startswith("filler"))
    assert starts["transcribed"] == pytest.approx(starts["heard"], abs=0.05), starts


def test_heard_filler_joined_to_the_words_on_both_sides_is_cut(fake):
    """The same walks, a third way (build.py:486-489): with no silence on either side of a hum
    shorter than 0.6 s, the walk out of "today" and the walk back from "the" cross inside the hum,
    `g1 <= g0`, and the gap is skipped before the lines that would clamp them (494-498) are reached.
    _heard_fillers has returned the hum as a filler no word accounts for; nothing cuts it."""
    words = [(1.0, 1.45, "so"), (1.5, 2.0, "today"), (2.5, 2.95, "the"), (3.0, 3.5, "market")]
    fake.add("C001", 8.0, words_from(words), speech_spans=[(1.0, 1.45), (1.5, 2.95), (3.0, 3.5)])
    fake.analyses["C001"].hums = [(2.0, 2.5, 120.0)]  # "today-uhhh-the", one unbroken voice
    tl = fake.builder({"items": [{"clip": "C001", "in": 0.9, "out": 3.6}]}).build()
    gone = [(r.start, r.end) for r in tl.removed if r.reason.startswith("filler")]
    assert gone and gone[0][0] <= 2.05 and gone[0][1] >= 2.45, (
        f"removed: {[(r.start, r.end, r.reason) for r in tl.removed]}"
    )
