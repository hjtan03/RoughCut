"""ffprobe/ffmpeg helpers. Source media is only ever read, never modified or moved."""

from __future__ import annotations

import json
import logging
import os
import re
import shutil
import subprocess
from collections.abc import Iterable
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
    kw.setdefault("stdin", subprocess.DEVNULL)  # a stray "q" in the terminal would stop ffmpeg early, exit 0
    proc = subprocess.run(cmd, capture_output=True, text=kw.pop("text", True), **kw)
    if proc.returncode != 0:
        err = proc.stderr if isinstance(proc.stderr, str) else proc.stderr.decode(errors="replace")
        raise RuntimeError(f"{cmd[0]} failed ({proc.returncode}): {err.strip()[-1500:]}")
    return proc


def concat_line(path: Path) -> str:
    """One `file` line for an ffmpeg concat list. Inside single quotes ffmpeg treats everything
    literally except the quote itself, which has to be closed, escaped and reopened."""
    return "file '" + Path(path).as_posix().replace("'", "'\\''") + "'"


# Raise this when probe() starts reading a fact differently (a clip's length, its frame rate) or
# reads a new one. Projects keep what probe() said; ingest reads every clip again whose stored
# facts are older, so a fix here reaches projects made before it.
#   1: 2.0.0.   2: length from the picture, 30 fps phone clips as 30, colour transfer (HDR).
PROBE_VERSION = 2


@dataclass
class MediaInfo:
    path: str
    duration: float
    rate: str  # exact snapped rate, e.g. "30000/1001"
    rate_measured: float
    variable_rate: bool
    width: int  # display width (rotation applied)
    height: int
    rotation: int
    has_video: bool
    has_audio: bool
    audio_channels: int
    audio_rate: int
    timecode: str | None  # embedded start timecode, if any
    tc_frames: int  # start timecode as a frame count at `rate`
    creation_time: str | None  # ISO capture time, best available
    codec: str
    size: int
    mtime: float
    gps: list[float] | None = None  # [lat, lon] where it was shot; [] = the file has none; None = not looked at
    transfer: str = ""  # colour transfer of the picture, as ffprobe names it ("arib-std-b67" = HLG)
    probe_version: int = 1  # the PROBE_VERSION these facts were read with (1 = before it was recorded)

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
    def from_dict(cls, d: dict) -> MediaInfo:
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
    last = last.rsplit(": ", 1)[-1] if ": " in last else last  # drop "[mov @ 0x…] " and the path
    return last[:140]


def nominal_rate(r_rate: Fraction | None, avg_rate: Fraction | None) -> tuple[Fraction, float, bool]:
    """(nominal rate, measured rate, variable?) from ffprobe's two numbers.

    `avg_frame_rate` is frames / duration. `r_frame_rate` is the grid the timestamps sit on.
    - Average is exactly a standard rate: constant frame rate, that is the answer.
    - Otherwise the grid wins when it is a real standard rate. Phones record a 30 fps grid with a
      few frames missing, so the average reads 29.98 (or 29.5 in low light). That is nearer to 29.97
      than to 30, but the frames sit on the 30 grid, and treating the clip as 29.97 puts every
      frame number off by 0.1%: three frames after 90 s.
    - The grid is ignored when it is a container timescale and not a rate (600/1, 90000/1), which
      shows as a value far above the average.
    """
    measured_rate = avg_rate or r_rate or Fraction(25)
    variable = bool(r_rate and avg_rate and abs(float(r_rate) - float(avg_rate)) / float(r_rate) > 0.002)
    rate = timebase.snap_rate(measured_rate)
    if r_rate and avg_rate:
        exact = timebase.snap_rate(avg_rate, tolerance=0.00005)
        snapped_r = timebase.snap_rate(r_rate, tolerance=0.001)
        if (
            exact not in timebase.STANDARD_RATES
            and snapped_r in timebase.STANDARD_RATES
            and float(r_rate) <= 1.5 * float(avg_rate)
        ):
            rate = snapped_r
    return rate, float(measured_rate), variable


def probe(path: Path, need_video: bool = False) -> MediaInfo:
    """Read a file's properties. Every failure is a ProbeError whose message is one line starting
    with the file name. `need_video`: an audio-only file is a failure too."""
    require_ffmpeg()
    try:
        size = path.stat().st_size
    except OSError as e:
        raise ProbeError(f"{path.name}: {e.strerror or e}") from e
    if size == 0:
        raise ProbeError(f"{path.name}: empty file (0 bytes)")
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_format", "-show_streams", str(path)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if proc.returncode != 0:
        raise ProbeError(f"{path.name}: {_why_unreadable(proc.stderr)}")
    try:
        data = json.loads(proc.stdout)
    except json.JSONDecodeError:
        raise ProbeError(f"{path.name}: ffprobe gave no readable description of it") from None

    fmt = data.get("format", {})
    streams = data.get("streams", [])
    video = next(
        (s for s in streams if s.get("codec_type") == "video" and not s.get("disposition", {}).get("attached_pic")),
        None,
    )
    audio = next((s for s in streams if s.get("codec_type") == "audio"), None)

    if need_video and video is None:
        raise ProbeError(f"{path.name}: no picture in it (audio only)")
    # A clip is as long as its picture. The container's duration is that of its longest stream, and
    # camera audio often outlasts the video by a fraction of a frame (or more): going by the
    # container, a piece that runs to the end of the clip asks for a frame that does not exist.
    duration = (_stream_duration(video) if video else None) or _float(fmt.get("duration"))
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
        rate, measured, variable = nominal_rate(
            timebase.parse_rate(video.get("r_frame_rate")), timebase.parse_rate(video.get("avg_frame_rate"))
        )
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
        path=str(canonical_path(path)),
        duration=float(duration),
        rate=f"{rate.numerator}/{rate.denominator}",
        rate_measured=round(measured, 4),
        variable_rate=variable,
        width=width,
        height=height,
        rotation=rotation,
        has_video=video is not None,
        has_audio=audio is not None,
        audio_channels=int(audio.get("channels") or 0) if audio else 0,
        audio_rate=int(audio.get("sample_rate") or 0) if audio else 0,
        timecode=timecode,
        tc_frames=tc_frames,
        creation_time=_creation_time(fmt, streams, stat.st_mtime),
        codec=codec,
        size=stat.st_size,
        mtime=stat.st_mtime,
        gps=gps_from_tags(fmt, streams),
        transfer=(video.get("color_transfer") or "") if video else "",
        probe_version=PROBE_VERSION,
    )


def _stream_duration(stream: dict) -> float | None:
    """A stream's own duration in seconds: the `duration` field (mp4/mov), or the DURATION tag
    Matroska writes ("00:00:04.004000000")."""
    d = _float(stream.get("duration"))
    if d and d > 0:
        return d
    tag = (stream.get("tags", {}) or {}).get("DURATION") or (stream.get("tags", {}) or {}).get("duration")
    if isinstance(tag, str):
        try:
            h, m, sec = tag.strip().split(":")
            d = int(h) * 3600 + int(m) * 60 + float(sec)
            return d if d > 0 else None
        except ValueError:
            return None
    return None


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


_ISO6709 = re.compile(r"^\s*([+-]\d{2,6}(?:\.\d+)?)([+-]\d{3,7}(?:\.\d+)?)([+-]\d+(?:\.\d+)?)?(?:CRS[\w-]*)?/?\s*$")
GPS_TAGS = ("com.apple.quicktime.location.ISO6709", "location", "location-eng", "com.android.location", "xyz")


def _degrees(text: str, whole: int) -> float:
    """ISO 6709 angle: ±DD.DDD, ±DDMM.MMM or ±DDMMSS.SSS (`whole` = digits of degrees, 2 or 3)."""
    sign = -1.0 if text[0] == "-" else 1.0
    digits, _, frac = text[1:].partition(".")
    frac = "0." + frac if frac else "0"
    if len(digits) <= whole:
        return sign * (int(digits) + float(frac))
    if len(digits) == whole + 2:
        return sign * (int(digits[:whole]) + (int(digits[whole:]) + float(frac)) / 60.0)
    return sign * (
        int(digits[:whole]) + int(digits[whole : whole + 2]) / 60.0 + (int(digits[whole + 2 :]) + float(frac)) / 3600.0
    )


def parse_iso6709(text: str | None) -> list[float] | None:
    """ "+35.6595+139.7005+040.000/" (iPhone) or "+35.6595+139.7005/" (DJI, Android) -> [lat, lon].
    None when it is not a position, or is the 0,0 cameras write when they have no fix."""
    m = _ISO6709.match(text or "")
    if not m:
        return None
    try:
        lat, lon = _degrees(m[1], 2), _degrees(m[2], 3)
    except ValueError:
        return None
    if not (-90.0 <= lat <= 90.0 and -180.0 <= lon <= 180.0) or (abs(lat) < 1e-6 and abs(lon) < 1e-6):
        return None
    return [round(lat, 6), round(lon, 6)]


def gps_from_tags(fmt: dict, streams: list[dict]) -> list[float]:
    """Where the file says it was shot, or [] when it does not say."""
    for tags in [fmt.get("tags") or {}, *[(s.get("tags") or {}) for s in streams]]:
        lowered = {k.lower(): v for k, v in tags.items()}
        for key in GPS_TAGS:
            pos = parse_iso6709(lowered.get(key.lower()))
            if pos:
                return pos
    return []


def read_gps(path: Path) -> list[float]:
    """Just the position, for files probed before positions were read."""
    proc = subprocess.run(
        ["ffprobe", "-v", "error", "-print_format", "json", "-show_entries", "format_tags:stream_tags", str(path)],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    try:
        data = json.loads(proc.stdout) if proc.returncode == 0 else {}
    except json.JSONDecodeError:
        data = {}
    return gps_from_tags(data.get("format", {}), data.get("streams", []))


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


def canonical_path(path: Path) -> Path:
    """The one true spelling of a path: absolute, symlinks followed, and with the upper/lower case
    and Unicode form the disk itself uses. On a case-insensitive disk (the macOS default)
    `Footage/A.MP4` and `footage/a.mp4` are the same file, but `Path.resolve()` keeps whatever was
    typed, so the same clip could enter a project twice and be analysed twice."""
    resolved = Path(os.path.realpath(path))
    try:
        import fcntl

        if not hasattr(fcntl, "F_GETPATH"):  # only macOS can ask the kernel for the real name
            return resolved
        fd = os.open(resolved, os.O_RDONLY)
        try:
            raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)
        finally:
            os.close(fd)
        name = raw.split(b"\0", 1)[0].decode()
        return Path(os.path.realpath(name)) if name else resolved
    except (ImportError, OSError, UnicodeDecodeError):
        return resolved


def file_identity(path: Path | str) -> tuple[int, int] | None:
    """What a path points at (device, inode), however it is spelled or linked. None if it is gone."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return (st.st_dev, st.st_ino)


def drive_of(path: Path) -> tuple[str, Path] | None:
    """(name, where it is mounted) of the removable drive a path is on, judged from the path alone:
    /Volumes/NAME on a Mac, /media/USER/NAME, /run/media/USER/NAME or /mnt/NAME on Linux."""
    parts = path.parts
    for root, depth in (("/Volumes", 1), ("/run/media", 2), ("/media", 2), ("/mnt", 1)):
        head = Path(root).parts
        if parts[: len(head)] == head and len(parts) > len(head) + depth - 1:
            mount = Path(*parts[: len(head) + depth])
            return mount.name, mount
    return None


def away(path: Path) -> tuple[str, Path] | None:
    """Why a path that is not there is not there, when the reason is bigger than the one file:
    ("drive", where it mounts) if its drive is not connected, ("folder", the highest folder that is
    gone) if its folder is. None when the folder is there and only the file is missing."""
    if path.exists():
        return None
    drive = drive_of(path)
    if drive and not drive[1].exists():
        return "drive", drive[1]
    gone = path
    while gone.parent != gone and not gone.parent.exists():
        gone = gone.parent
    return None if gone == path else ("folder", gone)


def not_there(path: Path) -> str:
    """One sentence for a file or folder the user pointed at that cannot be reached."""
    why = away(path)
    if why and why[0] == "drive":
        return f"The drive “{why[1].name}” is not connected ({path}). Connect it and run this again."
    return f"{path} is not there. Check the path, and that the drive it is on is connected."


def discover(paths: list[Path], skip: Iterable[Path] = ()) -> list[Path]:
    """Find video files under the given files/folders, skipping derived-media folders. Each file
    is returned once, under its canonical path, even when the folders overlap or reach it through
    different spellings or links. `skip`: folders not to walk into (the workspace's own output)."""
    own = {ident for ident in map(file_identity, skip) if ident}
    found: list[Path] = []
    for p in paths:
        p = p.expanduser()
        if p.is_file():
            if p.suffix.lower() in VIDEO_EXTENSIONS:
                found.append(p)
            continue
        if not p.is_dir():
            raise FileNotFoundError(not_there(p))
        for dirpath, dirnames, filenames in os.walk(p):
            dirnames[:] = sorted(
                d
                for d in dirnames
                if not d.startswith(".")
                and d.lower() not in SKIP_DIR_NAMES
                and file_identity(os.path.join(dirpath, d)) not in own
            )
            for name in sorted(filenames):
                if name.startswith("._") or name.startswith("."):
                    continue
                ext = os.path.splitext(name)[1].lower()
                if ext in VIDEO_EXTENSIONS and ext not in SKIP_EXTENSIONS:
                    if os.path.isfile(os.path.join(dirpath, name)):  # opening a named pipe would wait forever
                        found.append(Path(dirpath, name))
    seen: set = set()
    unique = []
    for f in found:
        ident = file_identity(f) or f
        if ident not in seen:
            seen.add(ident)
            unique.append(canonical_path(f))
    return unique


def extract_audio(src: Path, dst: Path, sample_rate: int = 16000) -> Path:
    """Mono PCM16 wav for analysis/transcription."""
    require_ffmpeg()
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.stem}.{os.getpid()}.part.wav")
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            "-i",
            str(src),
            "-map",
            "0:a:0",
            "-vn",
            "-ac",
            "1",
            "-ar",
            str(sample_rate),
            "-sample_fmt",
            "s16",
            str(tmp),
        ]
    )
    tmp.replace(dst)
    return dst


def recorder_start(path: Path) -> float:
    """Seconds since midnight a field recorder wrote into a WAV (its BWF time reference), 0 when
    there is none. ffprobe does not show it as timecode, and Resolve places the file by it."""
    if path.suffix.lower() not in (".wav", ".bwf"):
        return 0.0
    cmd = ["ffprobe", "-v", "error", "-show_entries", "format_tags=time_reference:stream=sample_rate", "-of", "json"]
    try:
        out = subprocess.run([*cmd, str(path)], capture_output=True, text=True, stdin=subprocess.DEVNULL)
        d = json.loads(out.stdout)
        return int(d["format"]["tags"]["time_reference"]) / int(d["streams"][0]["sample_rate"])
    except (OSError, ValueError, KeyError, IndexError, TypeError, ZeroDivisionError):
        return 0.0


def true_peak(src: Path, start: float | None = None, duration: float | None = None) -> float | None:
    """True peak of a file's audio in dBTP (BS.1770 oversampled peak, loudest channel), or None if
    it cannot be measured (no audio, digital silence, unreadable). `start` and `duration` measure
    one stretch of it."""
    part = ([] if start is None else ["-ss", f"{max(0.0, start):.3f}"]) + (
        [] if duration is None else ["-t", f"{duration:.3f}"]
    )
    res = subprocess.run(
        [
            "ffmpeg",
            "-hide_banner",
            "-nostats",
            *part,
            "-i",
            str(src),
            "-vn",
            "-map",
            "0:a:0",
            "-af",
            "ebur128=peak=true",
            "-f",
            "null",
            "-",
        ],
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )
    if res.returncode != 0:
        return None
    found = re.findall(r"True peak:\s*Peak:\s*(-?[\d.]+|-?inf) dBFS", res.stderr)
    if not found or "inf" in found[-1]:
        return None
    return round(float(found[-1]), 2)


@lru_cache(maxsize=1)
def available_encoders() -> frozenset[str]:
    """The encoders this ffmpeg has. Asked once per run: every proxy and every preview piece needs
    the answer, and it cannot change while the program runs."""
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
    if preference == "libx264" and "libx264" not in enc and "h264_videotoolbox" in enc:
        preference = "h264_videotoolbox"  # an ffmpeg built without x264
    if preference in ("auto", "h264_videotoolbox") and "h264_videotoolbox" in enc and preference != "libx264":
        return [
            "-c:v",
            "h264_videotoolbox",
            "-q:v",
            str(max(1, min(100, 100 - quality * 2))),
            "-bf",
            "0",
            "-pix_fmt",
            "yuv420p",
        ]
    return ["-c:v", "libx264", "-preset", "veryfast", "-crf", str(quality), "-bf", "0", "-pix_fmt", "yuv420p"]


PROXY = "proxy.mp4"  # the name of every proxy in the cache


def hw_decode() -> list[str]:
    """Hardware video decoding on macOS (VideoToolbox); falls back to software automatically.

    For camera files. A proxy is decoded faster without it: the Mac has one hardware decoder, and a
    small picture spends its time waiting in line behind the 4K ones. The pictures are the same.

    Four threads: ffmpeg otherwise takes one per core and each holds full-size frames, 1 GB for one
    4K clip instead of 0.35 GB, for no gain in speed."""
    import platform

    return ["-hwaccel", "videotoolbox", "-threads", "4"] if platform.system() == "Darwin" else []


def decode_args(path: Path) -> list[str]:
    """How to decode this file for analysis: a camera file in hardware, one of our proxies in software."""
    return [] if path.name == PROXY else hw_decode()


def make_proxy(src: Path, dst: Path, height: int, encoder: str = "auto") -> Path:
    """Small H.264 proxy with a keyframe every second (fast, accurate seeks). Keeps the source fps."""
    dst.parent.mkdir(parents=True, exist_ok=True)
    tmp = dst.with_name(f"{dst.stem}.{os.getpid()}.part.mp4")
    vf = f"scale=-2:{height}:flags=bilinear,format=yuv420p"
    run(
        [
            "ffmpeg",
            "-y",
            "-v",
            "error",
            *hw_decode(),
            "-i",
            str(src),
            "-map",
            "0:v:0",
            "-map",
            "0:a:0?",
            "-vf",
            vf,
            *h264_args(encoder, 26),
            "-g",
            "30",
            "-keyint_min",
            "1",
            "-c:a",
            "aac",
            "-b:a",
            "96k",
            "-ac",
            "2",
            "-movflags",
            "+faststart",
            str(tmp),
        ]
    )
    tmp.replace(dst)
    return dst


def grab_frames(src: Path, times: list[float], width: int) -> list:
    """Grab one frame per timestamp (accurate seek), scaled to `width`."""
    import io

    from PIL import Image

    images = []
    for t in times:
        proc = subprocess.run(
            [
                "ffmpeg",
                "-v",
                "error",
                "-ss",
                f"{max(0.0, t):.3f}",
                "-i",
                str(src),
                "-frames:v",
                "1",
                "-vf",
                f"scale={width}:-2",
                "-f",
                "image2pipe",
                "-vcodec",
                "png",
                "-",
            ],
            capture_output=True,
            stdin=subprocess.DEVNULL,
        )
        if proc.returncode != 0 or not proc.stdout:
            images.append(Image.new("RGB", (width, width * 9 // 16), (40, 0, 0)))
            continue
        images.append(Image.open(io.BytesIO(proc.stdout)).convert("RGB"))
    return images
