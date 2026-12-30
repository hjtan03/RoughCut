"""Workspace + settings.

A workspace is a folder with a `roughcut.toml` at its root (like a git repo).
It holds your taste (style references + rules), your projects, and the
analysis cache. Footage can live anywhere; projects point at it.

    my-vlogs/
      roughcut.toml
      taste/        taste.json, profile.json, refs/<name>/...
      projects/     <project>/project.json, plan.json, analysis/, out/
      .cache/       per-source analysis keyed by file identity
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field, fields, replace
from pathlib import Path
from typing import Any

from .safety import plain_name
from .timebase import parse_rate

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib

CONFIG_NAME = "roughcut.toml"

VIDEO_EXTENSIONS = (".mp4", ".mov", ".m4v", ".mxf", ".mts", ".m2ts", ".avi", ".mkv", ".insv", ".360")
# Folders that hold derived media, never original footage.
SKIP_DIR_NAMES = {
    "cacheclip",
    "proxymedia",
    "optimizedmedia",
    ".gallery",
    "render cache",
    "renders",
    "__macosx",
    ".cache",
    "roughcut-out",
    "out",
    "analysis",
}
# GoPro/DJI low-res sidecars and thumbnails are not footage.
SKIP_EXTENSIONS = {".lrv", ".thm", ".lrf"}
# Sound recorded on its own (an external mic's internal recording).
AUDIO_EXTENSIONS = (".wav", ".m4a", ".mp3", ".aac", ".flac", ".aif", ".aiff")

# Only true disfluencies. Words like "like", "you know", "I mean" are real
# words most of the time; removing them automatically breaks sentences.
DEFAULT_FILLERS = ("um", "umm", "uh", "uhh", "uhm", "erm", "er", "hmm", "mm", "mhm", "ah")

# Prompt that nudges Whisper to keep disfluencies instead of cleaning them up.
DISFLUENCY_PROMPT = "Umm, so, uh, I was like, hmm... okay, um, let's go. Uh, yeah."


# Values a number may take: (lowest, highest), None = no limit on that side. Only what would crash,
# divide by zero or mean nothing is shut out; these are not recommendations.
MIN_SIZE, MAX_SIZE = 16, 16384  # a side of the timeline, in pixels
LIMITS: dict[str, tuple[float | None, float | None]] = {
    "timeline_width": (MIN_SIZE, MAX_SIZE),
    "timeline_height": (MIN_SIZE, MAX_SIZE),
    "min_pause": (0.05, None),
    "pause_keep": (0, None),
    "lead_in": (0, None),
    "tail_out": (0, None),
    "snap_window": (0, None),
    "min_piece": (0, None),
    "min_shot": (0, None),
    "sliver": (0, None),
    "filler_min_confidence": (0, 1),
    "loudness_target": (-70, 0),
    "loudness_max_gain": (0, 60),
    "loudness_peak_ceiling": (-20, 0),
    "punch_scale": (1, 2),
    "retake_similarity": (0, 1),
    "retake_window_s": (0, None),
    "retake_lookahead": (1, None),
    "scene_gap_minutes": (0.1, None),
    "scene_distance_m": (1, None),
    "render_workers": (0, 64),
    "ingest_workers": (0, 64),
    "broll_max": (0.1, None),
    "broll_min": (0.1, None),
    "dark_luma": (0, 255),
    "cut_threshold": (0.01, 2),
    "sheet_columns": (1, 20),
    "sheet_rows": (1, 20),
    "sheet_thumb_width": (32, 1920),
    "proxy_height": (90, 2160),
    "min_free_gb": (0, None),
    "captions_max_words": (1, 50),
    "captions_max_seconds": (0.2, None),
    "voiceover_wpm": (60, 300),
    "voiceover_lead": (0, 5),
    "voiceover_gap": (0, 30),
    "voiceover_tail": (0, 5),
    "voiceover_min_shot": (0.1, None),
    "voiceover_duck_db": (-96, 0),
    "voiceover_music_db": (-96, 0),
}
# Text settings with a fixed set of values. (`transcriber` is checked when it is used, with advice
# on what to install.)
CHOICES: dict[str, tuple[str, ...]] = {
    "video_encoder": ("auto", "libx264", "h264_videotoolbox"),
}


def _in_range(name: str, value: Any) -> None:
    if name in CHOICES and value not in CHOICES[name]:
        raise ValueError(f'{name} must be one of {", ".join(CHOICES[name])}, got "{value}"')
    if name not in LIMITS:
        return
    lo, hi = LIMITS[name]
    if (lo is not None and value < lo) or (hi is not None and value > hi):
        want = (
            f"between {lo:g} and {hi:g}"
            if lo is not None and hi is not None
            else (f"{lo:g} or more" if lo is not None else f"{hi:g} or less")
        )
        raise ValueError(f"{name} must be {want}, got {value:g}")


def _coerce(name: str, kind: str, value: Any) -> Any:
    """Check one setting against the type of its field, so a wrong type is one clear line when the
    workspace loads and not a traceback deep inside a build. TOML has real types: `30` is a number
    and `"30"` is text."""

    def bad(want: str) -> ValueError:
        shown = f'"{value}"' if isinstance(value, str) else str(value).lower() if isinstance(value, bool) else value
        return ValueError(f"{name} must be {want}, got {shown}")

    is_number = isinstance(value, (int, float)) and not isinstance(value, bool)
    if name == "timeline_fps":
        # Writing the rate as a number is the natural thing to do: accept it.
        text = str(value) if is_number else value
        if not isinstance(text, str) or (text != "auto" and parse_rate(text) is None):
            raise bad('"auto" or a frame rate such as "29.97", "30" or "30000/1001"')
        return text
    if kind == "bool":
        if not isinstance(value, bool):
            raise bad("true or false")
    elif kind == "int":
        if not is_number or int(value) != value:
            raise bad("a whole number")
        return int(value)
    elif kind == "float":
        if not is_number:
            raise bad("a number (no quotes)")
        return float(value)
    elif kind == "list[str]":
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise bad('a list of text values, like ["a", "b"]')
    elif kind == "str":
        if not isinstance(value, str):
            raise bad("text in quotes")
    elif kind == "str | None":
        if not isinstance(value, str):
            raise bad("text in quotes (leave the line out for the default)")
    return value


# Settings that no longer exist. A roughcut.toml that still has one loads as before; the value did
# nothing (`fcpxml_version` was never read: the timeline is always FCPXML 1.9).
RETIRED = {"fcpxml_version"}


@dataclass
class Settings:
    # --- timeline ---
    timeline_fps: str = "auto"  # "auto" = most common source rate, or e.g. "30", "29.97", "24"
    timeline_width: int = 1920
    timeline_height: int = 1080

    # --- transcription ---
    transcriber: str = "auto"  # auto | mlx | faster-whisper | sidecar | none
    whisper_model: str = "large-v3-turbo"
    whisper_language: str | None = None  # None = auto-detect
    whisper_device: str = "auto"
    whisper_compute_type: str = "int8"
    keep_disfluencies: bool = True

    # --- pause tightening / cut snapping ---
    min_pause: float = 0.45  # pauses inside talking at least this long get removed
    pause_keep: float = 0.12  # breath kept on each side of a removed pause
    lead_in: float = 0.10  # kept before the first word of a talking item
    tail_out: float = 0.18  # kept after its last word
    snap_window: float = 0.30  # search window for the quietest cut frame
    min_piece: float = 0.30  # tightened pieces shorter than this merge into neighbours
    min_shot: float = 0.75  # shorter shots get a warning (flash risk)
    sliver: float = 0.20  # source left before/after a camera cut that is trimmed off
    fillers: list[str] = field(default_factory=lambda: list(DEFAULT_FILLERS))
    filler_min_confidence: float = 0.50
    audio_fillers: bool = True  # also cut "ummm"s the recogniser left out (steady voice, no word on it)

    # --- dialogue loudness ---
    normalize_loudness: bool = True  # one gain per clip so talking lands near the target
    loudness_target: float = -16.0  # LUFS integrated, measured on speech only
    loudness_max_gain: float = 12.0  # never boost or cut a clip by more than this (dB)
    loudness_peak_ceiling: float = -1.0  # and never boost a clip's true peak above this (dBTP)

    # --- voiceover ---
    voiceover_wpm: float = 145.0  # reading speed used to reserve time for a line before it is recorded
    voiceover_lead: float = 0.3  # the picture starts this long before the line
    voiceover_gap: float = 0.35  # pause between two lines
    voiceover_tail: float = 0.4  # the picture stays this long after the last line
    voiceover_min_shot: float = 1.2  # a picture under a line is never trimmed shorter than this
    voiceover_duck_db: float = -15.0  # camera sound under a line
    voiceover_music_db: float = -24.0  # music under a line, when the plan gives it no gain_db

    # --- punch-ins ---
    punch_scale: float = 1.12

    # --- draft heuristics ---
    retake_similarity: float = 0.82
    retake_window_s: float = 90.0
    retake_lookahead: int = 6
    scene_gap_minutes: float = 20.0  # camera off this long = a new scene
    scene_distance_m: float = 400.0  # moved this far (clips with GPS) = a new scene
    render_workers: int = 0  # preview / reel pieces rendered at once; 0 = half the cores (2 to 8)
    ingest_workers: int = 0  # clips whose picture is processed at once; 0 = 4 (2 on small machines)
    broll_max: float = 3.5
    broll_min: float = 0.9
    dark_luma: float = 22.0

    # --- analysis ---
    cut_threshold: float = 0.55  # histogram distance for camera cuts (0..2)
    sheet_columns: int = 6
    sheet_rows: int = 5
    sheet_thumb_width: int = 320
    proxy_height: int = 540
    min_free_gb: float = 10.0  # a big ingest stops before it starts if it would leave less than this free
    video_encoder: str = "auto"  # auto | libx264 | h264_videotoolbox

    # --- output ---
    preview: bool = True
    cut_reel: bool = True
    captions_max_words: int = 6
    captions_max_seconds: float = 2.6

    # --- paths ---
    music_dirs: list[str] = field(default_factory=list)
    mic_sync: bool = True  # line audio files in the footage folder up with their clips
    font_dirs: list[str] = field(default_factory=list)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> Settings:
        data = {k: v for k, v in data.items() if k not in RETIRED}
        valid = {f.name for f in fields(cls)}
        unknown = sorted(set(data) - valid)
        if unknown:
            raise ValueError(f"Unknown setting(s) in {CONFIG_NAME}: {', '.join(unknown)}")
        kinds = {f.name: str(f.type) for f in fields(cls)}
        clean: dict[str, Any] = {}
        problems: list[str] = []
        for name, value in data.items():
            try:
                clean[name] = _coerce(name, kinds[name], value)
                _in_range(name, clean[name])
            except ValueError as e:
                problems.append(str(e))
        if problems:
            raise ValueError(f"{CONFIG_NAME}: " + "; ".join(problems))
        return cls(**clean)

    def merged(self, overrides: dict[str, Any]) -> Settings:
        return replace(self, **{k: v for k, v in overrides.items() if v is not None})


DEFAULT_TOML = """# RoughCut workspace settings. Every key is optional; these are the defaults.

# Timeline
timeline_fps = "auto"        # "auto" picks the most common source frame rate
timeline_width = 1920
timeline_height = 1080

# Transcription: "auto" uses mlx-whisper on Apple Silicon if installed, else faster-whisper
transcriber = "auto"
whisper_model = "large-v3-turbo"
# whisper_language = "en"

# A new scene starts when the camera was off this long, or moved this far (clips with GPS)
# scene_gap_minutes = 20
# scene_distance_m = 400
# How much runs at once. 0 = decide from the machine (ingest: 4 clips; rendering: half the cores).
# ingest_workers = 0
# render_workers = 0
# H.264 encoder for proxies, the preview and the left-out reel. "auto" = hardware for proxies when the
# Mac has it, x264 for preview and reel pieces. Or "libx264" / "h264_videotoolbox" for everything.
# video_encoder = "auto"
# An ingest that writes 1 GB or more says so first, and stops before it starts if that would leave less
# than this many GB free on the workspace's disk (0 = never stop for this).
# min_free_gb = 10

# Pause tightening inside talking shots
min_pause = 0.45
pause_keep = 0.12
# Also cut "ummm"s the transcript left out (steady voice with no word on it). Each one is listed in report.md.
audio_fillers = true

# Dialogue loudness: one gain per clip so talking lands near the target (LUFS, speech only)
normalize_loudness = true
loudness_target = -16.0
loudness_max_gain = 12.0
loudness_peak_ceiling = -1.0

# Punch-in scale used to hide jump cuts
punch_scale = 1.12

# Voiceover: the reading speed that reserves time for a line before you record it (words a minute),
# and how far camera sound and music drop under your voice (dB)
# voiceover_wpm = 145
# voiceover_duck_db = -15
# voiceover_music_db = -24

# Audio files in the footage folder (an external mic's own recording) are lined up with their clips
# mic_sync = true

# Where your licensed music lives (used when a plan asks for music)
music_dirs = []
# Extra font folders for on-screen labels
font_dirs = []
"""


@dataclass
class Workspace:
    root: Path
    settings: Settings

    @property
    def taste_dir(self) -> Path:
        return self.root / "taste"

    @property
    def projects_dir(self) -> Path:
        return self.root / "projects"

    @property
    def cache_dir(self) -> Path:
        return self.root / ".cache"

    def project_dir(self, name: str) -> Path:
        return self.projects_dir / plain_name(name, "project name")

    def project_files(self) -> list[Path]:
        """Every project.json under projects/, at any depth (names with a slash were allowed once)."""
        found = []
        for dirpath, dirnames, files in os.walk(self.projects_dir):
            if "project.json" in files:
                found.append(Path(dirpath, "project.json"))
                dirnames.clear()
        return sorted(found)

    @classmethod
    def find(cls, start: Path | None = None) -> Workspace:
        here = (start or Path.cwd()).resolve()
        for candidate in (here, *here.parents):
            cfg = candidate / CONFIG_NAME
            if cfg.is_file():
                return cls.load(candidate)
        raise WorkspaceNotFound(
            f"No {CONFIG_NAME} found in {here} or its parents. Run `roughcut init <folder>` first, "
            "or cd into your RoughCut workspace."
        )

    @classmethod
    def load(cls, root: Path) -> Workspace:
        cfg = root / CONFIG_NAME
        data: dict[str, Any] = {}
        if cfg.is_file():
            try:
                with open(cfg, "rb") as f:
                    data = tomllib.load(f)
            except tomllib.TOMLDecodeError as e:
                # The parser's message alone ("Cannot overwrite a value (at line 12, column 1)") does
                # not say which file.
                raise ValueError(
                    f"{CONFIG_NAME} cannot be read: {e}. Check that line; a setting written "
                    "twice and text without quotes are the usual causes."
                ) from None
        return cls(root=root.resolve(), settings=Settings.from_dict(data))

    @classmethod
    def init(cls, root: Path) -> Workspace:
        root.mkdir(parents=True, exist_ok=True)
        cfg = root / CONFIG_NAME
        if not cfg.exists():
            cfg.write_text(DEFAULT_TOML)
        for sub in ("taste/refs", "projects", ".cache"):
            (root / sub).mkdir(parents=True, exist_ok=True)
        gitignore = root / ".gitignore"
        if not gitignore.exists():
            gitignore.write_text(
                ".cache/\nprojects/*/out/\nprojects/*/analysis/\nprojects/*/logs/\nlogs/\ntaste/refs/*/video.*\n"
            )
        return cls.load(root)


class WorkspaceNotFound(RuntimeError):
    pass
