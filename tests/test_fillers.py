"""Filler words ("um", "uh") in talking: which ones the build cuts, and how it reports them.
Audio is synthetic (tests/synth.py) and goes through the real analysis."""
from __future__ import annotations

import pytest

from roughcut.report import cut_frames, filler_lines
from roughcut.transcribe import Word

from . import synth
from .conftest import FakeProject

#           start, end, text, confidence
BEFORE = [(1.00, 1.45, "so", 0.95), (1.50, 2.00, "today", 0.95)]
AFTER = [(3.60, 4.05, "the", 0.95), (4.10, 4.60, "market", 0.95), (4.65, 5.10, "is", 0.95), (5.15, 5.70, "huge", 0.95)]
UM = (2.55, 3.05)     # where the filler is (or where the recogniser says one is)


def _words(spec):
    return [Word(text=t, start=s, end=e, prob=p) for s, e, t, p in spec]


def _sound(spec, um=None, extra=()):
    parts = [(s, synth.voice(e - s, seed=i)) for i, (s, e, _t, _p) in enumerate(spec)]
    if um is not None:
        parts.append((UM[0], um))
    return synth.mix(8.0, parts + list(extra))


def _build(fake, tmp_path, spec, samples, refit=False, **item):
    from roughcut import audio, transcribe
    feat = synth.features(tmp_path, samples)
    words = _words(spec)
    if refit:       # what ingest does after transcription
        transcribe.refit_words(transcribe.Transcript(words=words), feat)
    fake.add("C001", 8.0, words)
    fake.audio["C001"] = feat
    fake.analyses["C001"].speech_level = round(feat.speech_level(), 1)
    fake.analyses["C001"].hums = audio.find_hums(samples, feat)
    plan = {"schema": "roughcut.plan/1", "title": "t", "captions": "spoken",
            "items": [{"clip": "C001", "in": 0.5, "out": 6.5, "why": "x", **item}]}
    return fake.builder(plan).build()


def _kept_words(tl):
    return [w.text for p in tl.pieces for w in p.words]


def _filler_removals(tl):
    return [r for r in tl.removed if r.reason.startswith("filler")]


def test_low_confidence_um_over_a_real_hum_is_cut(fake, tmp_path):
    """The real case: an audible "um" the recogniser gave 0.2. It used to stay in as its own shot."""
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    assert "Um," not in _kept_words(tl)
    assert len(tl.pieces) == 2
    gone = _filler_removals(tl)
    assert len(gone) == 1 and gone[0].start < UM[0] and gone[0].end > UM[1]     # the whole um is inside the cut
    assert all("um" not in c.text.lower() for c in tl.captions)


def test_low_confidence_um_over_silence_is_not_a_reason_to_cut(fake, tmp_path):
    """Made up by the recogniser: nothing was said there. It must not force a cut the pause
    rules would not make, and it must not be reported as a removed filler."""
    close = [(s - 1.3, e - 1.3, t, p) for s, e, t, p in AFTER]        # next word 0.3 s after "today": no real pause
    spec = BEFORE + [(2.05, 2.25, "um", 0.21)] + close
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + close))
    assert len(tl.pieces) == 1
    assert _filler_removals(tl) == []


def test_confident_um_is_cut_as_before(fake, tmp_path):
    spec = BEFORE + [(*UM, "um", 0.93)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    assert "um" not in _kept_words(tl) and len(_filler_removals(tl)) == 1


def test_a_voiced_blip_shorter_than_any_um_does_not_count(fake, tmp_path):
    close = [(s - 1.3, e - 1.3, t, p) for s, e, t, p in AFTER]
    spec = BEFORE + [(2.05, 2.25, "uh", 0.2)] + close
    samples = _sound(BEFORE + close, extra=[(2.12, synth.hum(0.06))])   # 60 ms: a click, not an "uh"
    tl = _build(fake, tmp_path, spec, samples)
    assert len(tl.pieces) == 1 and _filler_removals(tl) == []


def test_low_confidence_real_words_are_never_fillers(fake, tmp_path):
    spec = BEFORE + [(*UM, "yeah", 0.2)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.voice(UM[1] - UM[0], seed=7)))
    assert "yeah" in _kept_words(tl) and _filler_removals(tl) == []


def test_untightened_item_keeps_the_um_but_captions_skip_it(fake, tmp_path):
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])), tighten=False)
    assert "Um," in _kept_words(tl)
    assert all("um" not in c.text.lower() for c in tl.captions)


def test_report_lists_each_removed_filler_with_source_and_timeline_time(fake, tmp_path):
    spec = BEFORE + [(*UM, "Um,", 0.21)] + AFTER
    tl = _build(fake, tmp_path, spec, _sound(BEFORE + AFTER, um=synth.hum(UM[1] - UM[0])))
    r = _filler_removals(tl)[0]
    second = tl.pieces[1]
    assert cut_frames(tl, "C001", r.start, r.end) == [second.tl_start]
    lines = filler_lines(tl)
    assert lines[0] == "### Fillers removed"
    row = next(line for line in lines if line.startswith("| C001"))
    cells = [c.strip() for c in row.strip("|").split("|")]
    assert cells[1] == f"{r.start:.2f}–{r.end:.2f}s" and cells[3] == "Um,"
    from roughcut.timebase import frames_to_timecode
    assert cells[4] == frames_to_timecode(second.tl_start, tl.rate)


def test_no_fillers_no_section(fake, tmp_path):
    tl = _build(fake, tmp_path, BEFORE + AFTER, _sound(BEFORE + AFTER))
    assert filler_lines(tl) == []
    assert any("pause" in r.reason for r in tl.removed)       # the 1.6 s gap is still cut, as a pause


# ---------------------------------------------------------------- fillers the transcript left out

TIGHT_BEFORE = [(1.00, 1.45, "so", 0.95), (1.50, 2.00, "today", 0.95)]
TIGHT_AFTER = [(2.75, 3.20, "the", 0.95), (3.25, 3.75, "market", 0.95), (3.80, 4.30, "is", 0.95)]
TIGHT_HUM = (2.12, 2.62)      # 0.12 s of quiet on each side: no pause long enough to cut on its own


def _tight(extra=(), spec=None):
    spec = spec or TIGHT_BEFORE + TIGHT_AFTER
    return spec, _sound(spec, extra=list(extra))


def _cut_inside(tl, lo, hi):
    return [r for r in tl.removed if r.start < hi and r.end > lo]


def test_hum_with_no_word_on_it_is_cut_and_reported(fake, tmp_path):
    spec, samples = _tight([(TIGHT_HUM[0], synth.hum(0.5))])
    tl = _build(fake, tmp_path, spec, samples)
    assert fake.analyses["C001"].hums and len(tl.pieces) == 2
    gone = _filler_removals(tl)
    assert len(gone) == 1 and "heard" in gone[0].reason and "no word" in gone[0].reason
    assert gone[0].start <= TIGHT_HUM[0] + 0.03 and gone[0].end >= TIGHT_HUM[1] - 0.03     # all of the hum
    assert gone[0].start >= 2.0 and gone[0].end <= 2.75                                   # and none of the words
    assert _kept_words(tl) == ["so", "today", "the", "market", "is"]
    row = next(line for line in filler_lines(tl) if line.startswith("| C001"))
    assert "(heard" in row and "no word)" in row
    assert tl.filler_checks == []


def test_the_same_edit_without_the_setting_keeps_the_hum(tmp_path):
    from roughcut.config import Settings
    from .conftest import FakeProject
    spec, samples = _tight([(TIGHT_HUM[0], synth.hum(0.5))])
    tl = _build(FakeProject(tmp_path / "off", Settings(audio_fillers=False)), tmp_path, spec, samples)
    assert len(tl.pieces) == 1 and _filler_removals(tl) == []


def test_hum_running_straight_on_from_a_word_is_cut_where_the_hum_starts(fake, tmp_path):
    """ "today-uhhh ... the": no silence between the word and the filler."""
    spec, samples = _tight([(2.00, synth.hum(0.55))])
    tl = _build(fake, tmp_path, spec, samples)
    gone = _filler_removals(tl)
    assert len(gone) == 1
    assert 2.0 <= gone[0].start <= 2.1 and gone[0].end >= 2.5
    assert _kept_words(tl) == ["so", "today", "the", "market", "is"]


def test_filler_before_the_first_word_goes_with_the_dead_air(fake, tmp_path):
    spec = [(2.75, 3.20, "so", 0.95), (3.25, 3.75, "today", 0.95), (3.80, 4.30, "we", 0.95)]
    tl = _build(fake, tmp_path, spec, _sound(spec, extra=[(1.6, synth.hum(0.5))]))
    assert tl.pieces[0].src_in > 2.1                      # starts after the "ummm", on the first word
    assert any(r.reason.startswith("filler (heard") for r in tl.removed)


# None of these may be cut as a filler.

EDGE = [(2.75, 3.20, "so", 0.95), (3.25, 3.75, "today", 0.95), (3.80, 4.30, "we", 0.95)]


def test_hum_running_into_the_first_word_is_cut_whole_not_in_half(fake, tmp_path):
    """ "ummm-so today": no silence between the hum (1.95–2.75) and "so". The lead-in was measured
    by walking back from the word, which stopped 0.3 s into the hum, so the first half of the hum
    went as "dead air before first word" and the second half stayed in front of "so"."""
    tl = _build(fake, tmp_path, EDGE, _sound(EDGE, extra=[(1.95, synth.hum(0.8))]))
    (hs, he, _hz), = fake.analyses["C001"].hums
    assert tl.pieces[0].src_in == pytest.approx(he, abs=0.05)          # starts on "so", after all of the hum
    lead = [r for r in tl.removed if r.start < 1.0]
    assert len(lead) == 1 and lead[0].end == pytest.approx(he, abs=0.05) and lead[0].reason.startswith("filler (heard")
    assert _kept_words(tl) == ["so", "today", "we"]


def test_hum_running_on_from_the_last_word_is_cut_whole_not_in_half(fake, tmp_path):
    tl = _build(fake, tmp_path, EDGE, _sound(EDGE, extra=[(4.34, synth.hum(0.8))]))
    (hs, he, _hz), = fake.analyses["C001"].hums
    assert 4.25 <= hs <= 4.35 and he > 5.0                             # joined to "we" (ends 4.30), no silence
    assert tl.pieces[-1].src_out == pytest.approx(hs, abs=0.05)        # ends with "we", before any of the hum
    tail = [r for r in tl.removed if r.end > 6.0]
    assert len(tail) == 1 and tail[0].reason.startswith("filler (heard")
    assert _kept_words(tl) == ["so", "today", "we"]


def test_without_a_hum_the_breath_around_the_words_is_still_kept(fake, tmp_path):
    tl = _build(fake, tmp_path, EDGE, _sound(EDGE))
    assert 2.75 - tl.pieces[0].src_in > 0.1 and tl.pieces[-1].src_out - 4.30 > 0.1
    assert {r.reason for r in tl.removed} == {"dead air before first word", "dead air after last word"}


def test_held_vowel_inside_a_real_word_is_not_cut(fake, tmp_path):
    """ "sooo": the recogniser put a word on it, so it is the speaker's word, however long."""
    spec = TIGHT_BEFORE + [(2.10, 3.10, "sooo", 0.9)] + [(s + 0.5, e + 0.5, t, p) for s, e, t, p in TIGHT_AFTER]
    samples = _sound(TIGHT_BEFORE + [(s + 0.5, e + 0.5, t, p) for s, e, t, p in TIGHT_AFTER],
                     extra=[(2.10, synth.voice(0.15, seed=11)), (2.25, synth.hum(0.85))])
    tl = _build(fake, tmp_path, spec, samples, refit=True)
    assert _filler_removals(tl) == [] and _cut_inside(tl, 2.10, 3.10) == []
    assert "sooo" in _kept_words(tl)


def test_steady_vowel_in_an_ordinary_word_is_ignored_entirely(fake, tmp_path):
    spec = TIGHT_BEFORE + [(2.10, 2.45, "my", 0.9)] + TIGHT_AFTER
    tl = _build(fake, tmp_path, spec, _sound(TIGHT_BEFORE + TIGHT_AFTER, extra=[(2.10, synth.hum(0.35))]))
    assert fake.analyses["C001"].hums                         # it does look like a hum
    assert _filler_removals(tl) == [] and tl.filler_checks == [] and len(tl.pieces) == 1
    assert not any("filler" in m.note for m in tl.markers)


@pytest.mark.parametrize("hz", [100, 150, 200])
@pytest.mark.parametrize("amp", [0.02, 0.05, 0.1], ids=["faint", "clear", "as-loud-as-the-voice"])
def test_steady_drone_under_speech_is_not_a_filler(fake, tmp_path, hz, amp):
    """A train or air conditioner running under the whole clip: steady pitch in every gap."""
    spec, samples = _tight([(0.0, synth.drone(8.0, amp=amp, f0=hz))])
    tl = _build(fake, tmp_path, spec, samples)
    assert _filler_removals(tl) == [] and tl.filler_checks == []
    assert _kept_words(tl) == ["so", "today", "the", "market", "is"]


@pytest.mark.parametrize("hz", [100, 150, 200])
def test_steady_drone_under_silence_is_not_a_filler(fake, tmp_path, hz):
    from roughcut import audio
    samples = synth.mix(8.0, [(0.0, synth.drone(8.0, f0=hz))])
    assert audio.find_hums(samples, synth.features(tmp_path, samples)) == []
    # ... and a drone that comes and goes (a train passing for a second) between two words.
    spec, samples = _tight([(2.05, synth.drone(0.6, f0=hz))])
    tl = _build(fake, tmp_path, spec, samples)
    assert _filler_removals(tl) == []


@pytest.mark.parametrize("seconds", [0.06, 0.10, 0.13])
def test_hum_shorter_than_any_um_is_not_a_filler(fake, tmp_path, seconds):
    # Words 0.4 s apart: too short a gap to be cut as a pause, so only a filler could cut here.
    spec = TIGHT_BEFORE + [(s - 0.35, e - 0.35, t, p) for s, e, t, p in TIGHT_AFTER]
    tl = _build(fake, tmp_path, spec, _sound(spec, extra=[(2.13, synth.hum(seconds))]))
    assert not [h for h in fake.analyses["C001"].hums if 2.0 < h[0] < 2.4]
    assert _filler_removals(tl) == [] and len(tl.pieces) == 1


def test_laugh_between_words_is_kept(fake, tmp_path):
    spec = TIGHT_BEFORE + [(s + 0.6, e + 0.6, t, p) for s, e, t, p in TIGHT_AFTER]
    tl = _build(fake, tmp_path, spec, _sound(spec, extra=[(2.15, synth.noise(1.0))]))
    assert not [h for h in fake.analyses["C001"].hums if h[1] > 2.1 and h[0] < 3.2]
    assert _filler_removals(tl) == [] and _cut_inside(tl, 2.15, 3.15) == []


def test_long_held_note_is_not_a_filler(fake, tmp_path):
    spec = TIGHT_BEFORE + [(s + 1.5, e + 1.5, t, p) for s, e, t, p in TIGHT_AFTER]
    tl = _build(fake, tmp_path, spec, _sound(spec, extra=[(2.1, synth.hum(2.0))]))     # singing, a horn
    assert not [h for h in fake.analyses["C001"].hums if h[1] > 2.05 and h[0] < 4.15]
    assert _filler_removals(tl) == []


# A filler the recogniser folded into the next word.

def test_filler_split_from_its_word_by_a_silence_is_cut_after_the_refit(fake, tmp_path):
    """ "uhhh [0.4 s] I think": one 1.2 s word "I" for the recogniser. Re-fitting the word to the
    sound frees the hum, and then no word is on it."""
    spec = TIGHT_BEFORE + [(2.10, 3.30, "I", 0.9), (3.30, 3.80, "think", 0.95)]
    samples = synth.mix(8.0, [(1.00, synth.voice(0.45)), (1.50, synth.voice(0.5, seed=1)), (2.15, synth.hum(0.5)),
                              (3.05, synth.voice(0.25, seed=2)), (3.30, synth.voice(0.5, seed=3))])
    kept_whole = _build(fake, tmp_path, spec, samples, refit=False)
    assert _filler_removals(kept_whole) == []                          # a word is on it: not ours to cut

    from .conftest import FakeProject
    tl = _build(FakeProject(tmp_path / "refit"), tmp_path, spec, samples, refit=True)
    gone = _filler_removals(tl)
    assert len(gone) == 1 and gone[0].start <= 2.2 and gone[0].end >= 2.6 and gone[0].end <= 3.05
    assert _kept_words(tl) == ["so", "today", "I", "think"]
    assert tl.filler_checks == []


def test_filler_run_into_its_word_is_marked_for_review_and_left_in(fake, tmp_path):
    """ "uhhhI think" with no gap: sound alone cannot say whether that is a filler or a slow word."""
    spec = TIGHT_BEFORE + [(2.30, 3.10, "I", 0.9), (3.10, 3.60, "think", 0.95), (3.65, 4.15, "so", 0.95)]
    samples = synth.mix(8.0, [(1.00, synth.voice(0.45)), (1.50, synth.voice(0.5, seed=1)), (2.30, synth.hum(0.6)),
                              (2.90, synth.voice(0.2, seed=2)), (3.10, synth.voice(0.5, seed=3)),
                              (3.65, synth.voice(0.5, seed=4))])
    tl = _build(fake, tmp_path, spec, samples, refit=True)
    assert _filler_removals(tl) == [] and _cut_inside(tl, 2.30, 3.10) == []
    assert len(tl.filler_checks) == 1
    chk = tl.filler_checks[0]
    assert chk.word == "I" and chk.start == pytest.approx(2.30, abs=0.05)
    marks = [m for m in tl.markers if "possible filler" in m.note]
    assert len(marks) == 1 and marks[0].note.startswith("REVIEW: possible filler inside “I” (C001 2.3")
    piece = next(p for p in tl.pieces if p.src_in <= chk.start < p.src_out)
    assert marks[0].tl_frame == piece.tl_start + round((chk.start - piece.src_in) * float(tl.rate))
    from roughcut.report import filler_check_lines
    from roughcut.timebase import frames_to_timecode
    lines = filler_check_lines(tl)
    assert lines[0] == "### Possible fillers left in"
    row = next(line for line in lines if line.startswith("| C001"))
    assert "“I”" in row and frames_to_timecode(marks[0].tl_frame, tl.rate) in row


def test_footage_md_shows_wordless_hums_only(fake, tmp_path):
    from roughcut.pack import timeline_lines
    spec = TIGHT_BEFORE + [(2.80, 3.15, "my", 0.9)] + [(s + 0.6, e + 0.6, t, p) for s, e, t, p in TIGHT_AFTER]
    samples = _sound(TIGHT_BEFORE + [(s + 0.6, e + 0.6, t, p) for s, e, t, p in TIGHT_AFTER],
                     extra=[(2.12, synth.hum(0.5)), (2.80, synth.hum(0.35))])
    _build(fake, tmp_path, spec, samples)
    lines = [line.strip() for line in timeline_lines(fake.analyses["C001"]) if "filler?" in line]
    assert len(lines) == 1 and lines[0].startswith("~ 2.1–2.6 filler?")


def test_footage_md_says_left_in_when_the_setting_is_off(tmp_path):
    """footage.md promised "tightening cuts it" for every wordless hum while `audio_fillers = false`
    meant the build would leave each one in: the editor was told about a cut that never happens."""
    from roughcut.pack import timeline_lines
    spec, samples = _tight([(2.12, synth.hum(0.5))])
    for on, mark in ((True, "filler?"), (False, "filler? (left in)")):
        from roughcut.config import Settings
        (tmp_path / str(on)).mkdir()
        fake = FakeProject(tmp_path / str(on), Settings(audio_fillers=on))
        tl = _build(fake, tmp_path / str(on), spec, samples)
        lines = [ln.strip() for ln in timeline_lines(fake.analyses["C001"], fake.project.workspace.settings) if "filler?" in ln]
        assert len(lines) == 1 and lines[0].endswith(mark)
        assert bool(_filler_removals(tl)) is on                    # and the build does what the line says


def test_footage_md_marks_exactly_the_hums_the_build_would_cut(fake, tmp_path):
    """One test for both. A hum right next to a transcribed "um" is that um: footage.md marked it
    as a second, wordless filler; the build never treated it as one."""
    from roughcut.pack import timeline_lines
    spec = TIGHT_BEFORE + [(2.75, 2.95, "um", 0.9)] + [(s + 0.6, e + 0.6, t, p) for s, e, t, p in TIGHT_AFTER]
    samples = _sound(TIGHT_BEFORE + [(s + 0.6, e + 0.6, t, p) for s, e, t, p in TIGHT_AFTER],
                     extra=[(2.12, synth.hum(0.55))])
    _build(fake, tmp_path, spec, samples)
    a = fake.analyses["C001"]
    near = [h for h in a.hums if h[0] < 2.5]
    assert len(near) == 1 and near[0][1] <= 2.75 + 0.05            # ends where the "um" starts, not on it
    builder = fake.builder({"title": "t", "items": [{"clip": "C001", "in": 0.5, "out": 6.5, "why": "x"}]})
    marked = [ln for ln in timeline_lines(a, fake.project.workspace.settings) if "filler?" in ln]
    assert a.free_hums(builder.fillers) == [] and marked == []
