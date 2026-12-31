"""`roughcut doctor`: is everything needed installed and working?"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from pathlib import Path

import click

from . import __version__
from .config import Settings, Workspace

YTDLP_SAFE = "2026.6.9"  # CVE-2026-50023


def ytdlp_version() -> str | None:
    """The version `style add` would run, or None if there is none."""
    from .style import _ytdlp

    try:
        out = subprocess.run(
            [*_ytdlp(), "--version"], capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=20
        )
    except (RuntimeError, OSError, subprocess.TimeoutExpired):
        return None
    return out.stdout.strip() or None


def _date(version: str) -> tuple[int, ...]:
    return tuple(int(n) for n in re.findall(r"\d+", version)[:3])


def _line(ok: bool | None, what: str, detail: str = "") -> None:
    mark = {
        True: click.style("ok ", fg="green"),
        False: click.style("!! ", fg="red"),
        None: click.style("-- ", fg="yellow"),
    }[ok]
    click.echo(f"{mark} {what}{(': ' + detail) if detail else ''}")


def encoders_used(setting: str, available: frozenset[str]) -> tuple[str, str, str]:
    """(encoder for proxies, encoder for preview and reel pieces, a warning or "") for a
    `video_encoder` setting, asked of the same code that builds the ffmpeg commands."""
    from .deliver import _piece_encoder
    from .media import h264_args

    proxy = h264_args(setting)[1]
    pieces = h264_args(_piece_encoder(setting))[1]
    warn = ""
    if setting not in ("auto", "libx264", "h264_videotoolbox"):
        warn = f'video_encoder = "{setting}" is not one of auto, libx264, h264_videotoolbox: using {proxy}'
    elif setting != "auto" and setting not in available:
        warn = f"this ffmpeg has no {setting}: using {proxy} instead"
    return proxy, pieces, warn


def model_cached(backend: str, model: str) -> tuple[str, bool | None]:
    """(where the Whisper model comes from, is it already on this machine?). None = cannot tell.
    Looks only at the disk: doctor never downloads anything."""
    if backend not in ("mlx", "faster-whisper"):
        return "", None
    if Path(model).expanduser().exists():
        return str(Path(model).expanduser()), True
    if backend == "mlx":
        repo = model if "/" in model else f"mlx-community/whisper-{model}"
    else:
        repo = model
        if "/" not in model:
            try:
                from faster_whisper.utils import _MODELS

                repo = _MODELS.get(model, "")
            except Exception:
                repo = ""
            if not repo:
                return model, None
    hub = os.environ.get("HF_HUB_CACHE") or os.path.join(
        os.environ.get("HF_HOME") or os.path.join(os.environ.get("XDG_CACHE_HOME") or "~/.cache", "huggingface"), "hub"
    )
    snapshots = Path(hub).expanduser() / ("models--" + repo.replace("/", "--")) / "snapshots"
    weights = ("weights.npz", "weights.safetensors", "model.safetensors", "model.bin")
    have = snapshots.is_dir() and any((snap / w).exists() for snap in snapshots.iterdir() for w in weights)
    return repo, have


def skill_state() -> tuple[bool | None, str]:
    """Is the skill Claude Code reads the one this version ships?"""
    installed = Path("~/.claude/skills/roughcut").expanduser()
    shipped = Path(__file__).parent / "skill_data" / "roughcut"
    if not (installed / "SKILL.md").is_file():
        return None, "not installed: run `roughcut skill install`"
    if installed.resolve() == shipped.resolve():
        return True, f"{installed} (linked to this install)"
    ours = {p.relative_to(shipped).as_posix(): p.read_bytes() for p in shipped.rglob("*.md")}
    theirs = {p.relative_to(installed).as_posix(): p.read_bytes() for p in installed.rglob("*.md")}
    if ours == theirs:
        return True, str(installed)
    changed = sorted(k for k in ours.keys() | theirs.keys() if ours.get(k) != theirs.get(k))
    return None, (
        f"{installed} is not the skill of roughcut {__version__} (differs: {', '.join(changed)}). "
        "Run `roughcut skill install` again"
    )


def run_checks(ws: Workspace | None) -> bool:
    good = True
    settings = ws.settings if ws else Settings()
    _line(True, "roughcut", __version__)
    _line(sys.version_info >= (3, 10), "python", platform.python_version())
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if path:
            ver = subprocess.run(
                [tool, "-version"], capture_output=True, text=True, stdin=subprocess.DEVNULL
            ).stdout.split("\n")[0]
            _line(True, tool, ver[:60])
        else:
            _line(False, tool, "missing: brew install ffmpeg")
            good = False
    if shutil.which("ffmpeg"):
        from .media import available_encoders

        enc = available_encoders()
        _line(
            "prores_ks" in enc,
            "ProRes 4444 encoder (labels)",
            "" if "prores_ks" in enc else "your ffmpeg lacks prores_ks",
        )
        good &= "prores_ks" in enc
        if not enc & {"libx264", "h264_videotoolbox"}:
            _line(
                False, "video encoders", "this ffmpeg has neither libx264 nor h264_videotoolbox: no proxies or previews"
            )
            good = False
        else:
            proxy, pieces, warn = encoders_used(settings.video_encoder, enc)
            _line(
                None if warn else True,
                "video encoders",
                f"proxies: {proxy} · preview and left-out reel: {pieces} "
                f'(video_encoder = "{settings.video_encoder}")' + (f". {warn}" if warn else ""),
            )
        filters = subprocess.run(
            ["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True, stdin=subprocess.DEVNULL
        ).stdout
        if not settings.normalize_loudness:
            _line(None, "dialogue loudness", "off (normalize_loudness = false): clips keep their recorded level")
        elif " ebur128 " in filters:
            _line(
                True,
                "dialogue loudness",
                f"talking levelled to {settings.loudness_target:g} LUFS, at most ±{settings.loudness_max_gain:g} dB, "
                f"true peak kept under {settings.loudness_peak_ceiling:g} dBTP",
            )
        else:
            _line(
                None,
                "dialogue loudness",
                "this ffmpeg has no ebur128 filter: true peaks cannot be measured, so the peak ceiling is not applied",
            )

    from . import transcribe as tr

    backend = tr.pick_backend(settings)
    if backend == "missing":
        hint = (
            "pip install 'roughcut[mlx]'"
            if platform.machine() == "arm64" and platform.system() == "Darwin"
            else "pip install 'roughcut[whisper]'"
        )
        _line(False, "transcription", f"no backend installed: {hint}")
        good = False
    elif backend == "none":
        _line(None, "transcription", 'off (transcriber = "none"): no words, so cuts follow pauses and sound only')
    elif backend == "sidecar":
        _line(
            True, "transcription", "sidecar: reads <clip>.words.json next to each clip; clips without one have no words"
        )
    else:
        repo, have = model_cached(backend, settings.whisper_model)
        state = {
            True: "on this machine",
            False: "not downloaded yet: the first ingest fetches it (about 1.5 GB "
            "for large-v3-turbo) and needs the internet",
            None: "could not check whether it is downloaded",
        }[have]
        _line(True if have else None, "transcription", f"{backend} · model {repo or settings.whisper_model}: {state}")

    words = ", ".join(settings.fillers[:4]) + ("…" if len(settings.fillers) > 4 else "")
    heard = (
        '"ummm"s with no word in the transcript are cut from the sound too (audio_fillers)'
        if settings.audio_fillers
        else "sound-only fillers are not cut (audio_fillers = false)"
    )
    if backend in ("none", "missing"):
        _line(None, "fillers", f"no transcript, so no filler words are found; {heard}")
    elif not settings.fillers:
        _line(None, "fillers", f"the filler word list is empty; {heard}")
    elif backend != "sidecar" and not settings.keep_disfluencies:
        _line(
            None, "fillers", f"keep_disfluencies = false lets Whisper drop most of them before they can be cut; {heard}"
        )
    else:
        _line(
            True,
            "fillers",
            f"{len(settings.fillers)} words ({words}); one heard with confidence under "
            f"{settings.filler_min_confidence:g} counts only with a voice under it; {heard}",
        )
    _line(
        True if settings.mic_sync else None,
        "separate mic",
        "audio files in the footage folder are lined up with their clips and the cleaner one is transcribed; "
        + (
            "the timeline plays the mic where it was the cleaner one"
            if settings.mic_in_timeline
            else "the timeline plays the camera's audio (mic_in_timeline = false)"
        )
        if settings.mic_sync
        else "off (mic_sync = false)",
    )

    try:
        import webrtcvad  # noqa: F401

        _line(True, "voice activity detection")
    except ImportError:
        _line(False, "voice activity detection", "pip install webrtcvad-wheels")
        good = False
    try:
        import cv2  # noqa: F401

        _line(True, "opencv (punch-in detection in references)")
    except ImportError:
        _line(None, "opencv", "optional: pip install opencv-python-headless")
    ytdlp = ytdlp_version()
    if ytdlp and _date(ytdlp) < _date(YTDLP_SAFE):
        note = f"update it: before {YTDLP_SAFE} a web page could make it write files of its choosing"
        _line(None, f"yt-dlp {ytdlp} (style references from YouTube links)", note)
    else:
        _line(
            bool(ytdlp) or None,
            f"yt-dlp{f' {ytdlp}' if ytdlp else ''} (style references from YouTube links)",
            "" if ytdlp else "optional: brew install yt-dlp",
        )

    from .fonts import emoji_font_path, find_font
    from .overlays import PRESETS

    missing = sorted({st["font"] for st in PRESETS.values() if st.get("font") and not find_font(st["font"])})
    _line(
        not missing or None,
        "label fonts",
        "all preset fonts found"
        if not missing
        else f"not installed (labels fall back to a system font): {', '.join(missing)}. Free at fonts.google.com; "
        "DIN Condensed ships with macOS",
    )
    _line(bool(emoji_font_path()) or None, "emoji font", emoji_font_path() or "none found; emoji in labels are skipped")

    if ws:
        _line(True, "workspace", str(ws.root))
        from .taste import lint

        for issue in lint(ws):
            _line(None, "taste", issue)
    else:
        _line(None, "workspace", "not inside one; run `roughcut init <folder>`")
    ok, detail = skill_state()
    _line(ok, "Claude Code skill", detail)
    return good
