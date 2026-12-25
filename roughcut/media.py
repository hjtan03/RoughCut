"""ffprobe/ffmpeg helpers. Source media is only ever read, never modified or moved."""
from __future__ import annotations

import json
import logging
import os
import shutil
import subprocess
from dataclasses import asdict, dataclass, fields
from datetime import datetime, timezone
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

from . import timebase
from .config import SKIP_DIR_NAMES, SKIP_EXTENSIONS, VIDEO_EXTENSIONS

log = logging.getLogger("roughcut")


class FFmpegNotFound(RuntimeError):
    pass


class ProbeError(RuntimeError):
    pass


def require_ffmpeg() -> None:
    if shutil.which("ffmpeg") is None or shutil.which("ffprobe") is None:
        raise FFmpegNotFound("ffmpeg/ffprobe not found on PATH. Install with `brew install ffmpeg`.")


def run(cmd: list[str], **kw) -> subprocess.CompletedProcess:
    """Run a command, raising with its stderr on failure."""
    proc = subprocess.run(cmd, capture_output=True, text=kw.pop("text", True), **kw)
    if proc.returncode != 0:
        err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode(errors="replace")
        raise RuntimeError(f"{cmd[0]} failed ({proc.returncode}): {err.strip()[-1500:]}")
    return proc


@dataclass
class MediaInfo:
    path: str
    duration: float
    rate: str                 # exact snapped rate, e.g. "30000/1001"
    rate_measured: float
    variable_rate: bool
    width: int                # display width (rotation applied)
    height: int
    rotation: int
    has_video: bool
    has_audio: bool
    audio_channels: int
    audio_rate: int
    timecode: str | None      # embedded start timecode, if any
    tc_frames: int            # start timecode as a frame count at `rate`
    creation_time: str | None # ISO capture time, best available
    codec: str
    size: int
    mtime: float
    transfer: str = ""        # colour transfer of the picture, as ffprobe names it ("arib-std-b67" = HLG)

    @property
    def hdr(self) -> str:
        """ "HLG" or "PQ" for HDR footage (iPhone HDR video is HLG), else ""."""
        return {"arib-std-b67": "HLG", "smpte2084": "PQ"}.get(self.transfer, "")

    @property
    def fps(self) -> Fraction:
        return Fraction(self.rate)

    @property
    def tc_seconds(self) -> Fraction:
        return Fraction(self.tc_frames) / self.fps

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, d: dict) -> "MediaInfo":
        known = {f.name for f in fields(cls)}
        return cls(**{k: v for k, v in d.items() if k in known})


def _why_unreadable(stderr: str) -> str:
    """One plain line from ffprobe's complaint."""
    text = stderr.lower()
    if "moov atom not found" in text:
        return "not a complete video file (the recording or copy was cut off, or it is not a video)"
    if "invalid data found" in text:
        return "not a media file ffmpeg can read"
    if "permission denied" in text:
        return "no permission to read it"
    if "no such file" in text:
        return "the file is not there"
    lines = [ln.strip() for ln in stderr.splitlines() if ln.strip()]
    last = lines[-1] if lines else "ffprobe could not read it"
    last = last.rsplit(": ", 1)[-1] if ": " in last else last          # drop "[mov @ 0x…] " and the path
    return last[:140]


def probe(path: Path, need_video: bool = False) -> MediaInfo:
    """Read a file's properties. Every failure is a ProbeError whose message is one line starting
    with the file name. `need_video`: an audio-only file is a failure too."""
    require_ffmpeg()
    try:
        size = path.stat().st_size
    except OSError as e:
        raise ProbeError(f"{path.name}: {e.strerror or e}")
    if size == 0:
        raise ProbeError(f"{path.name}: empty file (0 bytes)")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True, text=True,
    )
    if proc.returncode != 0:
        raise ProbeError(f"{path.name}: {_why_unreadable(proc.stderr)}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ProbeError(f"{path.name}: ffprobe gave no readable description of it")

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next((s for s in streams if s.get("codec_type") == "video"
                  and not s.get("disposition", {}).get("attached_pic")), None)
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    duration = _float(fmt.get("duration")) or (_float(video.get("duration")) if video else None)
    if need_video and video is None:
        raise ProbeError(f"{path.name}: no picture in it (audio only)")
    if not duration or duration <= 0:
        raise ProbeError(f"{path.name}: zero length")
    if video is not None and not (int(video.get("width") or 0) and int(video.get("height") or 0)):
        raise ProbeError(f"{path.name}: its video has no picture size")

    rate = Fraction(25)
    measured = 25.0
    variable = False
    width = height = rotation = 0
    codec = ""
    if video:
        r_rate = timebase.parse_rate(video.get("r_frame_rate"))
        avg_rate = timebase.parse_rate(video.get("avg_frame_rate"))
        measured_rate = avg_rate or r_rate or Fraction(25)
        measured = float(measured_rate)
        # Phones record VFR: avg drifts off nominal while r_frame_rate holds the nominal value.
        if r_rate and avg_rate and abs(float(r_rate) - float(avg_rate)) / float(r_rate) > 0.002:
            variable = True
        base = avg_rate or r_rate or Fraction(25)
        rate = timebase.snap_rate(base)
        if variable and r_rate and avg_rate:
            # iPhones write r_frame_rate=30/1 with an average of 29.98: the nominal rate is r_frame_rate,
            # as long as it is a real standard rate and not a timescale artefact (600/1, 90000/1).
            snapped_r = timebase.snap_rate(r_rate, tolerance=0.001)
            if snapped_r in timebase.STANDARD_RATES and float(r_rate) <= 1.5 * float(avg_rate):
                rate = snapped_r
        width = int(video.get("width") or 0)
        height = int(video.get("height") or 0)
        rotation = _rotation(video)
        if rotation in (90, 270):
            width, height = height, width
        codec = video.get("codec_name", "")

    timecode = (fmt.get("tags", {}) or {}).get("timecode")
    for s in streams:
        timecode = timecode or (s.get("tags", {}) or {}).get("timecode")
    tc_frames = 0
    if timecode:
        try:
            tc_frames = timebase.timecode_to_frames(timecode, rate)
        except ValueError:
            log.warning("%s: ignoring unparseable timecode %r", path.name, timecode)
            timecode = None

    stat = path.stat()
    return MediaInfo(
        path=str(path.resolve()), duration=float(duration), rate=f"{rate.numerator}/{rate.denominator}",
        rate_measured=round(measured, 4), variable_rate=variable, width=width, height=height,
        rotation=rotation, has_video=video is not None, has_audio=audio is not None,
        audio_channels=int(audio.get("channels") or 0) if audio else 0,
        audio_rate=int(audio.get("sample_rate") or 0) if audio else 0,
        timecode=timecode, tc_frames=tc_frames, creation_time=_creation_time(fmt, streams, stat.st_mtime),
        codec=codec, size=stat.st_size, mtime=stat.st_mtime,
        transfer=(video.get("color_transfer") or "") if video else "",
    )


def _float(v) -> float | None:
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _rotation(stream: dict) -> int:
    rot = (stream.get("tags", {}) or {}).get("rotate")
    for sd in stream.get("side_data_list", []) or []:
        if "rotation" in sd:
            rot = sd["rotation"]
    try:
        return int(round(float(rot))) % 360 if rot is not None else 0
    except (TypeError, ValueError):
        return 0


def _creation_time(fmt: dict, streams: list[dict], mtime: float) -> str:
    """Best capture time: Apple's local creationdate, then container creation_time, then file mtime."""
    tags = fmt.get("tags", {}) or {}
    for key in ("com.apple.quicktime.creationdate", "creation_time", "date"):
        val = tags.get(key)
        if val:
            dt = _parse_dt(val)
            if dt:
                return dt.astimezone(timezone.utc).isoformat()
    for s in streams:
        val = (s.get("tags", {}) or {}).get("creation_time")
        dt = _parse_dt(val) if val else None
        if dt:
            return dt.astimezone(timezone.utc).isoformat()
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat()


def _parse_dt(val: str) -> datetime | None:
    val = val.strip().replace("Z", "+00:00")
    for candidate in (val, val[:19]):
        try:
            dt = datetime.fromisoformat(candidate)
            if dt.year < 1990:  # cameras with unset clocks write 1904/1970
                return None
            return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)
        except ValueError:
            continue
    return None


def discover(paths: list[Path]) -> list[Path]:
    """Find video files under the given files/folders, skipping derived-media folders."""
    found: list[Path] = []
    for p in paths:
        p = p.expanduser()
        if p.is_file():
            if p.suffix.lower() in VIDEO_EXTENSIONS:
                found.append(p.resolve())
            continue
        if not p.is_dir():
            raise FileNotFoundError(p)
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(d for d in dirnames if not d.startswith(".") and d.lower() not in SKIP_DIR_NAMES)
            for name in sorted(filenames):
                if name.startswith("._") or name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext in VIDEO_EXTENSIONS and ext not in SKIP_EXTENSIONS:
                    found.append(Path(dirpath, name).resolve())
    seen: set[Path] = set()
    unique = []
    for f in found:
        if f not in seen:
            seen.add(f)
            unique.append(f)
    return unique


def extract_audio(src: Path, dst: Path, sample_rate: int = 16000) -> Path:
    """Mono PCM16 wav for analysis/transcription."""
    require_ffmpeg()
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_suffix(".part.wav")
    run(["ffmpeg", "-y", "-v", "error", "-i", str(src), "-map", "0:a:0", "-vn", "-ac", "1",
         "-ar", str(sample_rate), "-sample_fmt", "s16", str(tmp)])
    tmp.replace(dst)
    return dst


@lru_cache(maxsize=1)
def available_encoders() -> frozenset[str]:
    try:
        out = run(["ffmpeg", "-hide_banner", "-encoders"]).stdout
    except Exception:
        return frozenset()
    names = set()
    for line in out.splitlines():
        parts = line.split()
        if len(parts) >= 2 and len(parts[0]) == 6:
            names.add(parts[1])
    return frozenset(names)


def h264_args(preference: str = "auto", quality: int = 24) -> list[str]:
    """Fast H.264 encoder args for proxies/previews. No B-frames: segments then join frame-exactly
    (B-frame reordering adds per-file start offsets that a stream-copy join would ignore)."""
    enc = available_encoders()
    if preference in ("auto", "h264_videotoolbox") and "h264_videotoolbox" in enc and preference != "libx264":
        return ["-c:v", "h264_videotoolbox", "-q:v", str(max(1, min(100, 100 - quality * 2))), "-bf", "0",
                "-pix_fmt", "yuv420p"]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(quality), "-bf", "0", "-pix_fmt", "yuv420p"]


def hw_decode() -> list[str]:
    """Hardware video decoding on macOS (VideoToolbox); falls back to software automatically."""
    import platform
    return ["-hwaccel", "videotoolbox"] if platform.system() == "Darwin" else []


def make_proxy(src: Path, dst: Path, height: int, encoder: str = "auto") -> Path:
    """Small H.264 proxy with a keyframe every second (fast, accurate seeks). Keeps the source fps."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(dst.stem + ".part.mp4")
    vf = f"scale=-2:{height}:flags=bilinear,format=yuv420p"
    run(["ffmpeg", "-y", "-v", "error", *hw_decode(), "-i", str(src), "-map", "0:v:0", "-map", "0:a:0?",
         "-vf", vf, *h264_args(encoder, 26), "-g", "30", "-keyint_min", "1",
         "-c:a", "aac", "-b:a", "96k", "-ac", "2", "-movflags", "+faststart", str(tmp)])
    tmp.replace(dst)
    return dst


def grab_frames(src: Path, times: list[float], width: int) -> list:
    """Grab one frame per timestamp (accurate seek), scaled to `width`."""
    from PIL import Image
    import io

    images = []
    for t in times:
        proc = subprocess.run(
            ["ffmpeg", "-v", "error", "-ss", f"{max(0.0, t):.3f}", "-i", str(src), "-frames:v", "1",
             "-vf", f"scale={width}:-2", "-f", "image2pipe", "-vcodec", "png", "-"],
            capture_output=True,
        )
        if proc.returncode != 0 or not proc.stdout:
            images.append(Image.new("RGB", (width, width * 9 // 16), (40, 0, 0)))
            continue
        images.append(Image.open(io.BytesIO(proc.stdout)).convert("RGB"))
    return images
