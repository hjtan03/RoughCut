"""Audio from a separate mic, lined up with the camera's by cross-correlation."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import wave
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner

from roughcut import analyze, micsync
from roughcut.cli import main

SR = 16000
FRAME = 1 / 60  # the tightest frame the tool handles
needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


def voice(seconds: float, seed: int) -> np.ndarray:
    """Something shaped like speech: syllable-length bursts of a buzzy source through formants,
    with short gaps between syllables and longer pauses between phrases."""
    r = np.random.default_rng(seed)
    n = int(seconds * SR)
    t = np.arange(n) / SR
    f0 = 110 + 25 * np.sin(2 * np.pi * 0.3 * t + r.uniform(0, 6)) + r.normal(0, 1, n).cumsum() * 0.002
    source = np.sign(np.sin(2 * np.pi * np.cumsum(f0) / SR)) * 0.5 + r.normal(0, 0.3, n)
    env = np.zeros(n)
    pos = 0
    while pos < n:
        syl = int(r.uniform(0.08, 0.28) * SR)
        gap = int((r.uniform(0.02, 0.12) if r.random() > 0.15 else r.uniform(0.4, 1.5)) * SR)
        burst = np.hanning(syl) * r.uniform(0.3, 1.0)
        env[pos : pos + syl] = burst[: max(0, min(syl, n - pos))]
        pos += syl + gap
    freqs = np.fft.rfftfreq(n, 1 / SR)
    shape = (
        1 / (1 + ((freqs - 700) / 500) ** 2)
        + 0.6 / (1 + ((freqs - 1800) / 600) ** 2)
        + 0.2 / (1 + ((freqs - 3000) / 800) ** 2)
    )
    x = np.fft.irfft(np.fft.rfft(source * env) * shape, n)
    return (x / np.abs(x).max() * 0.6).astype(np.float32)


def heard_by_camera(x: np.ndarray, seed: int, snr_db: float = 5.0) -> np.ndarray:
    """The same sound at the camera: further away (duller, with room echo) and under street noise."""
    r = np.random.default_rng(seed)
    n = len(x)
    freqs = np.fft.rfftfreq(n, 1 / SR)
    y = np.fft.irfft(np.fft.rfft(x) / (1 + (freqs / 2500) ** 2), n)
    echo = np.zeros(int(0.25 * SR))
    echo[0] = 1
    k = r.integers(200, len(echo), 30)
    echo[k] += r.normal(0, 0.25, 30) * np.exp(-k / (0.08 * SR))
    y = np.convolve(y, echo)[:n]
    noise = np.fft.irfft(np.fft.rfft(r.normal(0, 1, n)) / (1 + (freqs / 600) ** 2), n)
    y = y + noise / noise.std() * y.std() / 10 ** (snr_db / 20)
    return (y / np.abs(y).max() * 0.5).astype(np.float32)


def clip_from(mic: np.ndarray, offset: float, seconds: float, seed: int = 7, snr_db: float = 5.0) -> np.ndarray:
    """Camera audio of a clip that starts `offset` seconds into the mic recording (before it, if negative)."""
    i, n = int(round(offset * SR)), int(seconds * SR)
    clean = mic[max(i, 0) : max(i, 0) + n - max(-i, 0)]
    if i < 0:  # the camera was already rolling when the mic started
        clean = np.concatenate([voice(-i / SR + 0.1, 99)[:-i], clean])
    if len(clean) < n:  # ... or kept rolling after it stopped
        clean = np.concatenate([clean, voice((n - len(clean)) / SR + 0.1, 98)[: n - len(clean)]])
    return heard_by_camera(clean, seed, snr_db)


@pytest.fixture(scope="module")
def mic() -> np.ndarray:
    return voice(300.0, 1)  # five minutes


# ------------------------------------------------------------------------------- the offset


@pytest.mark.parametrize(
    "offset,seconds,snr_db",
    [
        (73.4567, 40, 5.0),
        (201.01234, 60, 0.0),  # minutes in, speech no louder than the street
        (0.0, 30, 5.0),
        (12.3, 150, -5.0),  # street louder than the speech
        (-4.321, 30, 5.0),  # the mic was switched on 4.3 s into the clip
        (288.5, 30, 5.0),  # the mic stopped 11.5 s into the clip
        (150.0041, 4, 5.0),  # a four second clip
        (100.0, 20, -10.0),  # speech 10 dB under the street
    ],
)
def test_offset_is_found_to_well_within_a_frame(mic, offset, seconds, snr_db):
    got = micsync.sync(clip_from(mic, offset, seconds, snr_db=snr_db), mic)
    assert got.ok, got
    assert abs(got.offset - offset) < FRAME, got
    assert got.fine and abs(got.offset - offset) < 0.001  # in practice: under a millisecond
    assert got.confidence in ("high", "medium")


def test_too_little_to_go_on_is_no_match_rather_than_a_guess(mic):
    assert not micsync.sync(clip_from(mic, 150.0, 1.5), mic).ok  # a second and a half
    assert not micsync.sync(clip_from(mic, -19.0, 20), mic).ok  # the mic caught the last second only


def test_overlap_is_reported(mic):
    assert micsync.sync(clip_from(mic, 73.0, 40), mic).overlap == pytest.approx(40, abs=0.1)
    assert micsync.sync(clip_from(mic, -4.321, 30), mic).overlap == pytest.approx(25.68, abs=0.1)
    assert micsync.sync(clip_from(mic, 288.5, 30), mic).overlap == pytest.approx(11.5, abs=0.1)


def test_unrelated_audio_is_not_matched(mic):
    for seed in (55, 56, 57):
        got = micsync.sync(heard_by_camera(voice(40, seed), 8), mic)
        assert not got.ok and got.confidence == "no match", got
    assert not micsync.sync(np.zeros(SR * 20, np.float32), mic).ok  # a silent clip
    assert not micsync.sync(clip_from(mic, 10, 20), np.zeros(SR * 60, np.float32)).ok  # a silent mic
    hiss = np.random.default_rng(3).normal(0, 0.1, SR * 30).astype(np.float32)
    assert not micsync.sync(hiss, mic).ok
    assert not micsync.sync(np.zeros(100, np.float32), mic).ok  # next to nothing


def test_a_repeating_sound_is_not_trusted(mic):
    """A steady beat lines up equally well every beat: no single answer, so no match."""
    t = np.arange(SR * 60) / SR
    beat = (np.sin(2 * np.pi * 220 * t) * (np.mod(t, 0.5) < 0.05)).astype(np.float32)
    got = micsync.sync(beat[SR * 10 : SR * 30].copy(), beat)
    assert not got.ok and got.lead < micsync.MIN_LEAD, got


def test_clock_drift_is_measured(mic):
    """Two recorders' clocks never agree exactly. 200 parts per million is 30 ms over 150 s."""
    n = len(mic)
    slow = np.interp(np.arange(int(n * (1 + 200e-6))) / (1 + 200e-6), np.arange(n), mic).astype(np.float32)
    got = micsync.sync(clip_from(mic, 20.0, 150), slow)
    assert got.ok and got.drift_ppm == pytest.approx(200, abs=40), got
    steady = micsync.sync(clip_from(mic, 20.0, 150), mic)
    assert steady.drift_ppm == pytest.approx(0, abs=10)
    assert micsync.sync(clip_from(mic, 20.0, 40), mic).drift_ppm is None  # too short to tell


def test_mic_on_the_clips_clock():
    xm = np.arange(1, 11, dtype=np.float32) / 100
    cut = micsync.aligned(xm, 4 / SR, 4)
    assert cut.tolist() == pytest.approx([0.05, 0.06, 0.07, 0.08])
    late = micsync.aligned(xm, -3 / SR, 6)  # mic started 3 samples into the clip
    assert late.tolist() == pytest.approx([0, 0, 0, 0.01, 0.02, 0.03])
    short = micsync.aligned(xm, 8 / SR, 5)  # mic stopped before the clip did
    assert short.tolist() == pytest.approx([0.09, 0.10, 0, 0, 0])
    assert micsync.aligned(xm, 50 / SR, 4).tolist() == [0, 0, 0, 0]


# ------------------------------------------------------------------------------- real files


def write_wav(path: Path, x: np.ndarray, rate: int = SR) -> Path:
    with wave.open(str(path), "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(rate)
        wf.writeframes((np.clip(x, -1, 1) * 32767).astype(np.int16).tobytes())
    return path


def film(path: Path, sound: np.ndarray, tmp: Path) -> Path:
    wav = write_wav(tmp / (path.stem + "_cam.wav"), sound)
    seconds = len(sound) / SR
    subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-y",
            "-f",
            "lavfi",
            "-i",
            f"testsrc2=s=320x180:r=30:d={seconds}",
            "-i",
            str(wav),
            "-c:v",
            "libx264",
            "-preset",
            "ultrafast",
            "-pix_fmt",
            "yuv420p",
            "-c:a",
            "aac",
            "-b:a",
            "128k",
            "-shortest",
            str(path),
        ],
        check=True,
        capture_output=True,
    )
    return path


def rc(ws: Path, *args, code: int = 0) -> str:
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        res = CliRunner().invoke(main, [str(a) for a in args])
    finally:
        os.chdir(cwd)
    assert res.exit_code == code, res.output
    assert "Traceback" not in res.output
    return res.output


def workspace(tmp_path: Path, extra: str = "", music: list[str] | None = None) -> tuple[Path, Path]:
    music = music or []
    footage, ws = tmp_path / "footage", tmp_path / "ws"
    footage.mkdir()
    ws.mkdir()
    rc(ws, "init", ".")
    toml = ws / "roughcut.toml"
    text = toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"')
    assert "music_dirs = []" in text
    toml.write_text(text.replace("music_dirs = []", f"music_dirs = {json.dumps(music)}") + extra)
    return footage, ws


def link_of(ws: Path, clip: int = 0) -> dict:
    project = json.loads((ws / "projects" / "p" / "project.json").read_text())
    from roughcut.media import MediaInfo
    from roughcut.project import source_key

    key = source_key(MediaInfo.from_dict(project["sources"][clip]["info"]))
    return json.loads((ws / ".cache" / key / "mic.json").read_text())["link"]


def sidecar(video: Path) -> None:
    video.with_name(video.name + ".words.json").write_text(
        json.dumps({"words": [[1.0, 1.4, "hello"], [1.5, 1.9, "there"]]})
    )


@needs_ffmpeg
def test_a_mic_file_in_the_footage_folder_is_synced_and_transcribed_from(tmp_path, mic, monkeypatch):
    footage, ws = workspace(tmp_path, music=[str(tmp_path / "footage" / "songs")])
    (footage / "songs").mkdir()
    film(footage / "a.mp4", clip_from(mic, 17.3004, 20), tmp_path)
    film(footage / "b.mp4", clip_from(mic, 41.25, 12, seed=9), tmp_path)  # the mic kept recording
    film(footage / "c.mp4", heard_by_camera(voice(10, 70), 3), tmp_path)  # shot without the mic
    write_wav(footage / "REC001.wav", mic[: SR * 60], rate=SR)
    write_wav(footage / "voice memo.wav", voice(20, 80))  # something else
    write_wav(footage / "songs" / "track.wav", mic[: SR * 60])  # music is not a mic
    (footage / "broken.wav").write_bytes(b"RIFF nothing here")
    for name in ("a.mp4", "b.mp4", "c.mp4"):
        sidecar(footage / name)
    heard = []
    real = analyze.tr.transcribe

    def spy(wav, video, settings):
        heard.append((Path(video).name, Path(wav).name))
        return real(wav, video, settings)

    monkeypatch.setattr(analyze.tr, "transcribe", spy)
    rc(ws, "new", "p", footage, "--order", "name")
    out = rc(ws, "ingest", "p", "--no-proxy")
    assert "Traceback" not in out

    a, b, c = link_of(ws, 0), link_of(ws, 1), link_of(ws, 2)
    assert Path(a["mic"]).name == "REC001.wav" and abs(a["offset"] - 17.3004) < 1 / 30, a  # one frame of the clip
    assert Path(b["mic"]).name == "REC001.wav" and abs(b["offset"] - 41.25) < 1 / 30, b
    assert a["confidence"] in ("high", "medium") and a["covers"] > 0.99
    assert c["mic"] == "" and "no audio file matches" in c["why"]
    assert a["transcribe_from"] == "mic" and a["snr_mic"] > a["snr_camera"]
    assert sorted(heard) == [("a.mp4", "mic16k.wav"), ("b.mp4", "mic16k.wav"), ("c.mp4", "audio16k.wav")]

    listing = rc(ws, "mics", "p")
    assert "| REC001.wav | C001 a.mp4 | 17.3" in listing and "| REC001.wav | C002 b.mp4 | 41.2" in listing
    assert "| voice memo.wav | none | | no clip matches it | |" in listing
    assert "track.wav" not in listing and "| broken.wav | none |" in listing
    assert "C001: mic REC001.wav: clip starts 17.3" in listing and "transcribed from the mic" in listing

    rc(ws, "pack", "p", "--no-sheets")
    md = (ws / "projects" / "p" / "analysis" / "footage.md").read_text()
    assert "## Separate audio" in md and "mic REC001.wav: clip starts 17.3" in md
    assert "the timeline plays the mic too, with the camera clip muted under it" in md

    # Nothing is redone on a second run ...
    heard.clear()
    rc(ws, "ingest", "p", "--no-proxy")
    assert heard == []
    # ... and taking the mic file away goes back to the camera's audio.
    (footage / "REC001.wav").unlink()
    rc(ws, "ingest", "p", "--no-proxy")
    assert sorted(heard) == [("a.mp4", "audio16k.wav"), ("b.mp4", "audio16k.wav")]
    assert link_of(ws, 0)["mic"] == ""


def heard(path: Path) -> np.ndarray:
    """A file's sound, 16 kHz mono floats."""
    raw = subprocess.run(
        ["ffmpeg", "-v", "error", "-i", str(path), "-vn", "-ac", "1", "-ar", str(SR), "-f", "f32le", "-"],
        check=True,
        capture_output=True,
    ).stdout
    return np.frombuffer(raw, np.float32)


def likeness(a: np.ndarray, b: np.ndarray, slack: float = 0.05) -> tuple[float, float]:
    """(how alike two sounds are, 0 to 1; how many seconds `a` is behind `b`), trying shifts up to `slack`."""
    n = min(len(a), len(b)) - 2 * int(slack * SR)
    ref = b[int(slack * SR) :][:n]
    best = (0.0, 0.0)
    for lag in range(-int(slack * SR), int(slack * SR) + 1):
        x = a[int(slack * SR) + lag :][:n]
        c = float(np.dot(x, ref) / (np.linalg.norm(x) * np.linalg.norm(ref) + 1e-12))
        if c > best[0]:
            best = (c, lag / SR)
    return best


@needs_ffmpeg
def test_a_build_plays_the_mic_in_the_timeline_and_the_preview_with_the_camera_muted(tmp_path, mic):
    import xml.etree.ElementTree as ET

    footage, ws = workspace(tmp_path)
    camera = clip_from(mic, 17.3004, 20)
    film(footage / "a.mp4", camera, tmp_path)
    write_wav(footage / "REC001.wav", mic[: SR * 60], rate=SR)
    sidecar(footage / "a.mp4")
    rc(ws, "new", "p", footage)
    rc(ws, "ingest", "p", "--no-proxy")
    assert link_of(ws)["transcribe_from"] == "mic"
    proj = ws / "projects" / "p"
    item = {"clip": "C001", "in": 0.5, "out": 4.5, "tighten": False, "snap": False}
    (proj / "plan.json").write_text(json.dumps({"items": [item, {**item, "in": 9.0, "out": 12.0}]}))
    rc(ws, "build", "p", "--preview", "--no-reel")
    out = proj / "out" / "v1"

    spine = ET.parse(next(out.glob("*.fcpxml"))).getroot().find("./library/event/project/sequence/spine")
    starts = []
    for clip in spine:
        assert clip.find("adjust-volume").get("amount") == "-96.0dB"
        (m,) = clip.findall("asset-clip")
        assert m.get("lane") == "-3" and m.get("name").startswith("mic · C001 · REC001")
        starts.append(float(Fraction(m.get("start").rstrip("s"))))
    assert starts == pytest.approx([0.5 + 17.3004, 9.0 + 17.3004], abs=0.5 / 30 + 1e-6)  # half a timeline frame

    report_md = (out / "report.md").read_text()
    assert "## Separate mic" in report_md and "| C001 | REC001.wav | **the mic** |" in report_md
    assert "| C001 (mic) |" in report_md  # the level is the mic's

    # The preview plays what the timeline plays: the mic's recording of those seconds, in step with the picture.
    sound = heard(next(out.glob("*preview*.mp4")))
    first = sound[: 4 * SR]
    from_mic = mic[int(round((0.5 + 17.3004) * SR)) :][: 4 * SR]
    from_camera = camera[int(0.5 * SR) :][: 4 * SR]
    alike, late = likeness(first, from_mic)
    assert alike > 0.99 and abs(late) <= 0.5 / 30 + 0.001, (alike, late)
    assert likeness(first, from_camera)[0] < alike - 0.1  # and it is not the camera's noisier take of them

    # Switched off, the timeline is the camera's again and nothing of the mic is in it.
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text() + "\nmic_in_timeline = false\n")
    rc(ws, "build", "p", "--no-preview", "--no-reel")
    text = next((proj / "out" / "v2").glob("*.fcpxml")).read_text()
    assert 'lane="-3"' not in text and "REC001" not in text and "-96.0dB" not in text
    assert (
        "| C001 | REC001.wav | the camera | `mic_in_timeline` is off" in (proj / "out" / "v2" / "report.md").read_text()
    )


@needs_ffmpeg
def test_a_recorders_wav_with_a_start_time_stays_out_of_the_timeline(tmp_path, mic):
    footage, ws = workspace(tmp_path)
    film(footage / "a.mp4", clip_from(mic, 17.3004, 20), tmp_path)
    plain = write_wav(tmp_path / "plain.wav", mic[: SR * 60], rate=SR)
    stamped = footage / "ZOOM0001.wav"  # a field recorder: the time of day it started, in the file
    subprocess.run(
        ["ffmpeg", "-v", "error", "-y", "-i", str(plain), "-write_bext", "1"]
        + ["-metadata", f"time_reference={SR * 68766}", str(stamped)],
        check=True,
    )
    sidecar(footage / "a.mp4")
    rc(ws, "new", "p", footage)
    rc(ws, "ingest", "p", "--no-proxy")
    assert link_of(ws)["transcribe_from"] == "mic"  # lined up and transcribed as before
    proj = ws / "projects" / "p"
    item = {"clip": "C001", "in": 0.5, "out": 4.5, "tighten": False, "snap": False}
    (proj / "plan.json").write_text(json.dumps({"items": [item]}))
    rc(ws, "build", "p", "--no-preview", "--no-reel")
    out = proj / "out" / "v1"
    text = next(out.glob("*.fcpxml")).read_text()
    assert 'lane="-3"' not in text and "ZOOM0001" not in text
    report_md = (out / "report.md").read_text()
    assert "| C001 | ZOOM0001.wav | the camera | it carries a start time of its own (19.1 h" in report_md


@needs_ffmpeg
def test_the_camera_is_used_when_it_is_the_cleaner_one_or_the_mic_stops_early(tmp_path, mic):
    footage, ws = workspace(tmp_path)
    clean = mic[SR * 30 : SR * 50]
    film(footage / "a.mp4", (clean * 0.8).astype(np.float32), tmp_path)  # camera heard it cleanly
    hissy = clean + np.random.default_rng(4).normal(0, 0.08, len(clean)).astype(np.float32)
    write_wav(footage / "pocket.wav", np.concatenate([voice(5, 31), hissy, voice(5, 32)]))
    film(footage / "b.mp4", clip_from(mic, 100.0, 20), tmp_path)
    write_wav(footage / "short.wav", mic[SR * 95 : SR * 110])  # stops halfway through b
    rc(ws, "new", "p", footage, "--order", "name")
    rc(ws, "ingest", "p", "--no-proxy")
    a, b = link_of(ws, 0), link_of(ws, 1)
    assert Path(a["mic"]).name == "pocket.wav" and abs(a["offset"] - 5.0) < 1 / 30
    assert a["transcribe_from"] == "camera" and "camera's audio is cleaner" in a["why"]
    assert Path(b["mic"]).name == "short.wav" and abs(b["offset"] - 5.0) < 1 / 30
    assert b["transcribe_from"] == "camera" and "covers only 50% of the clip" in b["why"]


@needs_ffmpeg
def test_no_audio_files_changes_nothing_and_sync_can_be_turned_off(tmp_path, mic):
    footage, ws = workspace(tmp_path, "\nmic_sync = false\n")
    film(footage / "a.mp4", clip_from(mic, 17.3, 8), tmp_path)
    rc(ws, "new", "p", footage)
    rc(ws, "ingest", "p", "--no-proxy")
    assert "no audio files in the footage folder" in rc(ws, "mics", "p")
    rc(ws, "pack", "p", "--no-sheets")
    assert "Separate audio" not in (ws / "projects" / "p" / "analysis" / "footage.md").read_text()
    write_wav(footage / "REC001.wav", mic[: SR * 40])
    rc(ws, "ingest", "p", "--no-proxy")
    assert link_of(ws)["mic"] == ""  # switched off
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace("mic_sync = false", "mic_sync = true"))
    rc(ws, "ingest", "p", "--no-proxy")
    assert Path(link_of(ws)["mic"]).name == "REC001.wav"


@needs_ffmpeg
def test_nothing_is_lined_up_when_nothing_will_be_transcribed(tmp_path, mic):
    """`ingest --no-transcribe` (and selftest, and transcriber = "none") read and correlated every
    audio file in the footage folder, then said "transcribed from the mic" about a clip that has no
    transcript at all."""
    footage, ws = workspace(tmp_path)
    film(footage / "a.mp4", clip_from(mic, 17.3, 8), tmp_path)
    write_wav(footage / "REC001.wav", mic[: SR * 40])
    rc(ws, "new", "p", footage)
    rc(ws, "ingest", "p", "--no-proxy", "--no-transcribe")
    assert not list((ws / ".cache").glob("mic-*")) and not list((ws / ".cache").glob("*/mic.json"))
    out = rc(ws, "mics", "p")
    assert "REC001.wav" in out and "not lined up yet: nothing has been transcribed" in out
    assert "transcribed from the" not in out and "no clip matches it" not in out

    sidecar(footage / "a.mp4")
    rc(ws, "ingest", "p", "--no-proxy")  # now it is wanted
    assert Path(link_of(ws)["mic"]).name == "REC001.wav"


@needs_ffmpeg
def test_the_mic_cache_belongs_to_the_project_whose_footage_holds_the_file(tmp_path, mic):
    """`clean --cache` listed the mic's audio as "analysis of 1 file no project uses" and
    `clean --all` deleted it, so the next ingest read the whole recording again."""
    footage, ws = workspace(tmp_path)
    sidecar(film(footage / "a.mp4", clip_from(mic, 17.3, 8), tmp_path))
    write_wav(footage / "REC001.wav", mic[: SR * 40])
    rc(ws, "new", "p", footage)
    rc(ws, "ingest", "p", "--no-proxy")
    kept = [p.name for p in (ws / ".cache").glob("mic-*")]
    assert len(kept) == 1
    assert "no project uses" not in rc(ws, "clean", "--cache")
    rc(ws, "clean", "--all")
    assert [p.name for p in (ws / ".cache").glob("mic-*")] == kept

    (footage / "REC001.wav").unlink()  # the recording is gone:
    assert "analysis of 1 file no project uses" in rc(ws, "clean", "--cache")  # now it really is unused
    rc(ws, "clean", "--all")
    assert not list((ws / ".cache").glob("mic-*"))
