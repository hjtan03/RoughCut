"""How much of a reference vlog has someone talking, read from its caption file."""

from __future__ import annotations

import json

import pytest

from roughcut import style

from . import synth

# YouTube's automatic captions: every line stays on screen until the next one replaces it, and each
# new word carries its own time. Here nobody says anything between 0:06 and 0:26.
AUTO = """WEBVTT
Kind: captions
Language: en

00:00:03.560 --> 00:00:05.550 align:start position:0%
·
the<00:00:03.800><c> best</c><00:00:04.040><c> tofu</c><00:00:04.240><c> ever</c>

00:00:05.550 --> 00:00:05.560 align:start position:0%
the best tofu ever
·

00:00:05.560 --> 00:00:26.000 align:start position:0%
the best tofu ever
honestly

00:00:26.000 --> 00:00:26.010 align:start position:0%
honestly
·

00:00:26.010 --> 00:00:30.000 align:start position:0%
honestly
[Music]<00:00:27.000><c> we</c><00:00:27.300><c> went</c><00:00:27.600><c> back</c>
""".replace("·", " ")  # those lines hold one space in the real files

WRITTEN = """WEBVTT

00:00:01.000 --> 00:00:03.000
The best tofu ever.

00:00:03.000 --> 00:00:20.000
[Music]

1:00:05.000 --> 1:00:07.500
<i>We went back.</i>
"""


def total(spans):
    return sum(e - s for s, e in spans)


def test_automatic_captions_are_read_word_by_word_not_by_how_long_a_line_stays_up():
    spans = style.subtitle_spans(AUTO)
    # Taken cue by cue this file says someone talks from 0:03.56 to 0:30 without a break.
    assert total(spans) < 4.0
    assert spans[0][0] == 3.56 and spans[0][1] < 5.0  # "the best tofu ever"
    assert not any(s < 20 < e for s, e in spans)  # the 20 quiet seconds
    assert spans[-1][0] == 27.0  # "we went back", not the "[Music]" before it


def test_a_long_word_before_a_silence_does_not_fill_the_silence():
    spans = style.subtitle_spans(AUTO)
    honestly = next((s, e) for s, e in spans if abs(s - 5.56) < 0.01)
    assert honestly[1] - honestly[0] < 1.0


def test_written_captions_count_each_line_for_as_long_as_it_is_shown():
    assert style.subtitle_spans(WRITTEN) == [(1.0, 3.0), (3605.0, 3607.5)]  # the music note is not talking


def test_no_captions_is_no_spans():
    assert style.subtitle_spans("WEBVTT\n\n") == []


def test_a_reference_measured_the_old_way_is_measured_again_from_the_files_it_has(tmp_path):
    """A reference added before this fix says 99% talking. Building the style reads its captions
    again: no download and no decoding of the video."""
    d = tmp_path / "ref"
    d.mkdir()
    synth.write_wav(d / "audio16k.wav", synth.mix(30.0, [(3.6, synth.voice(1.2)), (27.0, synth.voice(1.0))]))
    (d / "video.en.vtt").write_text(AUTO)
    (d / "metrics.json").write_text(json.dumps({"metrics": {"speech.share": 99.4, "pacing.median_shot": 2.1}}))
    assert style.refresh_speech(d) is True
    after = json.loads((d / "metrics.json").read_text())
    assert after["metrics"]["speech.share"] < 15
    assert after["metrics"]["pacing.median_shot"] == 2.1  # nothing else is touched
    assert style.refresh_speech(d) is False  # and it is done once


def test_a_reference_with_captions_knows_its_longest_stretch_without_talking(tmp_path):
    d = tmp_path / "ref"
    d.mkdir()
    synth.write_wav(d / "audio16k.wav", synth.mix(30.0, [(3.6, synth.voice(1.2)), (27.0, synth.voice(1.0))]))
    (d / "video.en.vtt").write_text(AUTO)
    spans = style.subtitle_spans(AUTO)
    m = style._speech_metrics(d)
    from roughcut.metrics import longest_quiet

    assert m["speech.longest_quiet"] == round(longest_quiet(spans, 30.0)[0], 1) and m["speech.longest_quiet"] > 5
    # Without captions talking is heard, not read: music would count, so no figure is given.
    (d / "video.en.vtt").unlink()
    assert "speech.longest_quiet" not in style._speech_metrics(d) and "speech.share" in style._speech_metrics(d)


def test_an_older_reference_gets_its_opening_and_body_pace_from_its_stored_shots(tmp_path):
    d = tmp_path / "ref"
    d.mkdir()
    # 300 s: a cut every 2 s for two minutes, then every 6 s. One black beat among them.
    edges = [*range(0, 120, 2), *range(120, 300, 6), 300]
    shots = [[a, b, 80.0, 1.0] for a, b in zip(edges, edges[1:])]
    shots[70][2] = 3.0  # a black beat is not a shot
    (d / "metrics.json").write_text(
        json.dumps(
            {
                "speech_version": style.SPEECH_VERSION,
                "metrics": {"speech.share": 60.0},
                "shots": shots,
                "duration": 300.0,
            }
        )
    )
    assert style.refresh_pace(d) is True
    after = json.loads((d / "metrics.json").read_text())
    assert after["metrics"]["pacing.opening_cuts_per_min"] == 29.5  # 59 cuts in 2 minutes
    assert after["metrics"]["pacing.body_cuts_per_min"] == pytest.approx(9.7, abs=0.05)  # 29 cuts in 3 minutes
    assert after["metrics"]["speech.share"] == 60.0 and after["pace_version"] == style.PACE_VERSION
    assert style.refresh_pace(d) is False
    (d / "metrics.json").write_text(json.dumps({"metrics": {}, "shots": "broken", "duration": 300.0}))
    assert style.refresh_pace(d) is False  # nothing to work from: left alone


def _fake_ytdlp(monkeypatch, tmp_path, captions: str):
    """yt-dlp that writes a video, and for the captions does what `captions` says: "ok", "refused"."""
    calls = []

    def run(cmd, cwd=None, **kw):
        calls.append(cmd)
        if "--skip-download" in cmd:
            if captions == "refused":
                raise RuntimeError(
                    "yt-dlp failed (1): ERROR: Unable to download video subtitles for 'en': HTTP Error 429: Too Many Requests"
                )
            (cwd / "video.en.vtt").write_text(AUTO)
        else:
            (cwd / "video.mp4").write_bytes(b"video")

    monkeypatch.setattr(style, "_ytdlp", lambda: ["yt-dlp"])
    monkeypatch.setattr(style.media, "run", run)
    return calls


def test_a_refused_caption_request_does_not_lose_the_reference(monkeypatch, tmp_path, caplog):
    """YouTube answers caption requests with "429 Too Many Requests" while still serving the video.
    That used to fail the whole `style add`, after the video had been downloaded."""
    _fake_ytdlp(monkeypatch, tmp_path, "refused")
    with caplog.at_level("WARNING", logger="roughcut"):
        video = style._ytdlp_download("https://example.invalid/watch?v=x", tmp_path)
    assert video.name == "video.mp4"
    assert "429" in caplog.text and "again later" in caplog.text


def test_adding_the_same_link_again_fetches_only_the_missing_captions(monkeypatch, tmp_path):
    _fake_ytdlp(monkeypatch, tmp_path, "refused")
    style._ytdlp_download("https://example.invalid/watch?v=x", tmp_path)
    calls = _fake_ytdlp(monkeypatch, tmp_path, "ok")
    style._ytdlp_download("https://example.invalid/watch?v=x", tmp_path)
    assert len(calls) == 1 and "--skip-download" in calls[0]  # the video is not downloaded twice
    assert (tmp_path / "video.en.vtt").is_file()
    calls.clear()
    style._ytdlp_download("https://example.invalid/watch?v=x", tmp_path)
    assert calls == []  # and with both there, nothing is asked for


def test_captions_are_asked_for_by_name_not_by_pattern(monkeypatch, tmp_path):
    """ "en.*" also matched every machine translation into English: dozens of requests, which is
    what got the caption requests refused."""
    calls = _fake_ytdlp(monkeypatch, tmp_path, "ok")
    style._ytdlp_download("https://example.invalid/watch?v=x", tmp_path)
    langs = calls[1][calls[1].index("--sub-langs") + 1]
    assert "*" not in langs and "en" in langs.split(",")


def _ref(ws, slug: str, share: float, captions: bool, weight: float = 1.0) -> None:
    d = ws.taste_dir / "refs" / slug
    d.mkdir(parents=True)
    (d / "meta.json").write_text(
        json.dumps({"name": slug, "title": slug, "url": f"https://example.invalid/{slug}", "weight": weight})
    )
    (d / "metrics.json").write_text(
        json.dumps(
            {
                "speech_version": style.SPEECH_VERSION,
                "pace_version": style.PACE_VERSION,
                "metrics": {"speech.share": share, "pacing.cuts_per_min": 20.0 + len(slug)},
            }
        )
    )
    if captions:
        (d / "video.en.vtt").write_text(AUTO)


def test_references_without_captions_stay_out_of_the_talking_target_only(tmp_path):
    """Read from the sound, a video with music under it says 97 % talking. Four of those among
    sixteen references pulled the blended target from about 70 to 77."""
    from roughcut.config import Workspace

    ws = Workspace.init(tmp_path / "ws")
    _ref(ws, "a", 62.0, True)
    _ref(ws, "bb", 70.0, True)
    _ref(ws, "ccc", 97.0, False, weight=2.0)
    _ref(ws, "dddd", 98.0, False, weight=2.0)
    prof = style.build_profile(ws)
    assert prof["targets"]["speech.share"] == 62.0 and prof["range"]["speech.share"] == [62.0, 70.0]
    assert prof["left_out"] == {"speech.share": ["ccc", "dddd"]}
    assert prof["range"]["pacing.cuts_per_min"] == [21.0, 24.0]  # all four count for the rest
    assert [r["slug"] for r in prof["references"]] == ["a", "bb", "ccc", "dddd"]


def test_with_no_captions_anywhere_the_sound_is_all_there_is(tmp_path):
    from roughcut.config import Workspace

    ws = Workspace.init(tmp_path / "ws")
    _ref(ws, "a", 80.0, False)
    _ref(ws, "bb", 90.0, False)
    prof = style.build_profile(ws)
    assert prof["targets"]["speech.share"] == 80.0 and prof["left_out"] == {}


def test_style_build_says_which_references_it_left_out(tmp_path, monkeypatch):
    from click.testing import CliRunner

    from roughcut.cli import main
    from roughcut.config import Workspace

    ws = Workspace.init(tmp_path / "ws")
    monkeypatch.chdir(ws.root)
    _ref(ws, "a", 62.0, True)
    _ref(ws, "music-video", 97.0, False)
    out = CliRunner().invoke(main, ["style", "build"]).output
    assert "speech.share = 62.0" in out
    assert (
        "speech.share: from the references with captions only. Left out of this one number, kept for the rest: music-video"
        in out
    )


def test_a_measured_reference_whose_video_was_deleted_is_not_downloaded_again(monkeypatch, tmp_path):
    """The video is only needed to measure. Asking for the same link again, to get captions that
    were refused, used to download and measure it all over."""
    from roughcut.config import Workspace

    ws = Workspace.init(tmp_path / "ws")
    d = ws.taste_dir / "refs" / "trip"
    d.mkdir(parents=True)
    url = "https://example.invalid/watch?v=x"
    (d / "meta.json").write_text(json.dumps({"name": "trip", "title": "Trip", "url": url, "weight": 2.0}))
    (d / "notes.md").write_text("my notes")
    synth.write_wav(d / "audio16k.wav", synth.mix(30.0, [(3.6, synth.voice(1.2)), (27.0, synth.voice(1.0))]))
    (d / "metrics.json").write_text(
        json.dumps({"metrics": {"speech.share": 97.0, "pacing.median_shot": 2.1}, "shots": []})
    )
    calls = _fake_ytdlp(monkeypatch, tmp_path, "ok")
    monkeypatch.setattr(style, "_ytdlp_info", lambda url: {"title": "Trip", "channel": "Somebody"})
    assert style.add_reference(ws, url, name="trip") == d
    assert len(calls) == 1 and "--skip-download" in calls[0]  # captions only
    after = json.loads((d / "metrics.json").read_text())["metrics"]
    assert after["speech.share"] < 15 and "speech.longest_quiet" in after  # read from the captions now
    assert after["pacing.median_shot"] == 2.1 and (d / "notes.md").read_text() == "my notes"
    assert not list(d.glob("video.mp4"))
    assert json.loads((d / "meta.json").read_text())["weight"] == 2.0
    # And the command does not ask for notes that are already written.
    from click.testing import CliRunner

    from roughcut.cli import main

    monkeypatch.chdir(ws.root)
    out = CliRunner().invoke(main, ["style", "add", url, "--name", "trip"]).output
    assert "Its notes are kept as they are. Next: `roughcut style build`." in out and "fill in notes.md" not in out
