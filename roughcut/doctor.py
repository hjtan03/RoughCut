"""`roughcut doctor`: is everything needed installed and working?"""
from __future__ import annotations

import platform
import shutil
import subprocess
import sys

import click

from .config import Workspace


def _line(ok: bool | None, what: str, detail: str = "") -> None:
    mark = {True: click.style("ok ", fg="green"), False: click.style("!! ", fg="red"), None: click.style("-- ", fg="yellow")}[ok]
    click.echo(f"{mark} {what}{(': ' + detail) if detail else ''}")


def run_checks(ws: Workspace | None) -> bool:
    good = True
    _line(sys.version_info >= (3, 10), "python", platform.python_version())
    for tool in ("ffmpeg", "ffprobe"):
        path = shutil.which(tool)
        if path:
            ver = subprocess.run([tool, "-version"], capture_output=True, text=True).stdout.split("\n")[0]
            _line(True, tool, ver[:60])
        else:
            _line(False, tool, "missing: brew install ffmpeg")
            good = False
    if shutil.which("ffmpeg"):
        from .media import available_encoders
        enc = available_encoders()
        _line("prores_ks" in enc, "ProRes 4444 encoder (labels)", "" if "prores_ks" in enc else "your ffmpeg lacks prores_ks")
        good &= "prores_ks" in enc
        _line(True, "preview encoder", "h264_videotoolbox (hardware)" if "h264_videotoolbox" in enc else "libx264")
        filters = subprocess.run(["ffmpeg", "-hide_banner", "-filters"], capture_output=True, text=True).stdout
        _line(" drawtext " in filters, "drawtext filter (left-out reel labels)",
              "" if " drawtext " in filters else "reinstall ffmpeg with freetype; reel will have no labels")

    from .config import Settings
    from . import transcribe as tr
    settings = ws.settings if ws else Settings()
    backend = tr.pick_backend(settings)
    if backend == "missing":
        hint = "pip install 'roughcut[mlx]'" if platform.machine() == "arm64" and platform.system() == "Darwin" \
            else "pip install 'roughcut[whisper]'"
        _line(False, "transcription", f"no backend installed: {hint}")
        good = False
    else:
        _line(True, "transcription", f"{backend} · model {settings.whisper_model} (downloads once on first use)")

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
    ytdlp = shutil.which("yt-dlp")
    if not ytdlp:
        try:
            import yt_dlp  # noqa: F401
            ytdlp = "python module"
        except ImportError:
            pass
    _line(bool(ytdlp) or None, "yt-dlp (style references from YouTube links)",
          "" if ytdlp else "optional: brew install yt-dlp")

    from .fonts import emoji_font_path, find_font
    from .overlays import PRESETS
    missing = sorted({st["font"] for st in PRESETS.values() if st.get("font") and not find_font(st["font"])})
    _line(not missing or None, "label fonts",
          "all preset fonts found" if not missing else
          f"not installed (labels fall back to a system font): {', '.join(missing)}. Free at fonts.google.com; "
          "DIN Condensed ships with macOS")
    _line(bool(emoji_font_path()) or None, "emoji font", emoji_font_path() or "none found; emoji in labels are skipped")

    if ws:
        _line(True, "workspace", str(ws.root))
        from .taste import lint
        for issue in lint(ws):
            _line(None, "taste", issue)
    else:
        _line(None, "workspace", "not inside one; run `roughcut init <folder>`")
    from pathlib import Path
    skill = Path("~/.claude/skills/roughcut/SKILL.md").expanduser()
    _line(skill.is_file() or None, "Claude Code skill", str(skill) if skill.is_file() else "run `roughcut skill install`")
    return good
