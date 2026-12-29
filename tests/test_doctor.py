"""`roughcut doctor` reports what will really be used, from the workspace's own settings."""

from __future__ import annotations

import os
import shutil
from pathlib import Path

import pytest
from click.testing import CliRunner

import roughcut
from roughcut import doctor, media
from roughcut.cli import main

BOTH = frozenset({"libx264", "h264_videotoolbox", "prores_ks"})
needs_ffmpeg = pytest.mark.skipif(shutil.which("ffmpeg") is None, reason="needs ffmpeg")


@pytest.fixture
def encoders(monkeypatch):
    def use(names):
        monkeypatch.setattr(media, "available_encoders", lambda: frozenset(names))

    use(BOTH)
    return use


def test_auto_means_hardware_proxies_and_x264_preview_pieces(encoders):
    """The line used to say the preview encoder was hardware. On "auto" only proxies are."""
    assert doctor.encoders_used("auto", BOTH) == ("h264_videotoolbox", "libx264", "")


def test_a_named_encoder_is_used_for_everything(encoders):
    assert doctor.encoders_used("libx264", BOTH) == ("libx264", "libx264", "")
    assert doctor.encoders_used("h264_videotoolbox", BOTH) == ("h264_videotoolbox", "h264_videotoolbox", "")


def test_without_a_hardware_encoder_everything_is_x264(encoders):
    only = frozenset({"libx264", "prores_ks"})
    encoders(only)
    assert doctor.encoders_used("auto", only) == ("libx264", "libx264", "")
    proxy, pieces, warn = doctor.encoders_used("h264_videotoolbox", only)
    assert (proxy, pieces) == ("libx264", "libx264") and "no h264_videotoolbox" in warn


def test_an_ffmpeg_without_x264_falls_back_and_says_so(encoders):
    only = frozenset({"h264_videotoolbox", "prores_ks"})
    encoders(only)
    proxy, pieces, warn = doctor.encoders_used("libx264", only)
    assert (proxy, pieces) == ("h264_videotoolbox", "h264_videotoolbox") and "no libx264" in warn


def test_an_unknown_encoder_name_is_called_out(encoders):
    _proxy, _pieces, warn = doctor.encoders_used("hevc", BOTH)
    assert 'video_encoder = "hevc" is not one of' in warn


def test_model_is_looked_for_on_disk_only(tmp_path, monkeypatch):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    assert doctor.model_cached("mlx", "large-v3-turbo") == ("mlx-community/whisper-large-v3-turbo", False)
    snap = tmp_path / "hub" / "models--mlx-community--whisper-large-v3-turbo" / "snapshots" / "abc"
    snap.mkdir(parents=True)
    assert doctor.model_cached("mlx", "large-v3-turbo")[1] is False  # a folder with no weights: not there yet
    (snap / "weights.safetensors").write_bytes(b"x")
    assert doctor.model_cached("mlx", "large-v3-turbo") == ("mlx-community/whisper-large-v3-turbo", True)
    assert doctor.model_cached("mlx", "someone/their-model") == ("someone/their-model", False)
    local = tmp_path / "my-model"
    local.mkdir()
    assert doctor.model_cached("faster-whisper", str(local)) == (str(local), True)
    assert doctor.model_cached("sidecar", "large-v3-turbo") == ("", None)


def test_skill_that_is_missing_or_out_of_date_is_reported(tmp_path, monkeypatch):
    monkeypatch.setenv("HOME", str(tmp_path))
    ok, detail = doctor.skill_state()
    assert ok is None and "roughcut skill install" in detail
    shipped = Path(roughcut.__file__).parent / "skill_data" / "roughcut"
    installed = tmp_path / ".claude" / "skills" / "roughcut"
    shutil.copytree(shipped, installed)
    assert doctor.skill_state()[0] is True
    (installed / "references" / "feedback.md").write_text("an older copy")
    ok, detail = doctor.skill_state()
    assert ok is None and "references/feedback.md" in detail and "install` again" in detail
    shutil.rmtree(installed)
    installed.symlink_to(shipped, target_is_directory=True)
    ok, detail = doctor.skill_state()
    assert ok is True and "linked" in detail


def _doctor(tmp_path: Path, toml: str) -> str:
    (tmp_path / "roughcut.toml").write_text(toml)
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        return CliRunner().invoke(main, ["doctor"]).output
    finally:
        os.chdir(cwd)


@needs_ffmpeg
def test_doctor_reads_the_workspace_settings(tmp_path, monkeypatch, encoders):
    monkeypatch.setenv("HOME", str(tmp_path))
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path / "hub"))
    out = _doctor(tmp_path, "")
    assert 'proxies: h264_videotoolbox · preview and left-out reel: libx264 (video_encoder = "auto")' in out
    assert "talking levelled to -16 LUFS, at most ±12 dB, true peak kept under -1 dBTP" in out
    assert "are cut from the sound too (audio_fillers)" in out
    assert "separate mic: audio files in the footage folder are lined up" in out
    assert f"roughcut: {roughcut.__version__}" in out

    out = _doctor(
        tmp_path,
        'video_encoder = "h264_videotoolbox"\naudio_fillers = false\nmic_sync = false\n'
        'normalize_loudness = false\ntranscriber = "none"\n',
    )
    assert "preview and left-out reel: h264_videotoolbox" in out
    assert (
        "sound-only fillers are not cut (audio_fillers = false)" in out and "no transcript, so no filler words" in out
    )
    assert "separate mic: off (mic_sync = false)" in out
    assert "dialogue loudness: off (normalize_loudness = false)" in out
    assert 'transcription: off (transcriber = "none")' in out

    out = _doctor(tmp_path, 'transcriber = "mlx"\nkeep_disfluencies = false\n')
    assert "mlx-community/whisper-large-v3-turbo: not downloaded yet" in out
    assert "keep_disfluencies = false lets Whisper drop most of them" in out
