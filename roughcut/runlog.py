"""One log file per run, and what reaches the terminal.

Commands that do work on a project write `projects/<name>/logs/<time>-<command>.log`: the command,
the settings it ran with, every step with its time, warnings, skipped clips, how long each stage
took, and the traceback if it failed. The last 20 are kept. The terminal gets RoughCut's own
progress lines and nothing from the libraries it uses (Hugging Face logs every HTTP request).
"""

from __future__ import annotations

import logging
import os
import re
import shlex
import sys
import time
import traceback
from dataclasses import asdict
from datetime import datetime
from pathlib import Path

from . import __version__
from .config import Workspace
from .safety import own_folder
from .timebase import fmt_seconds

KEEP = 20
_NAME = re.compile(r"\d{8}-\d{6}-.*\.log")
_ENDING = re.compile(r"^\d{4}-\S+ \S+ \w+ +((done|failed: |stopped with ).*)$", re.M)
log = logging.getLogger("roughcut")
FILE_ONLY = {"file_only": True}  # `extra` of a message for the log file that the terminal gets another way


class _Terminal(logging.Handler):
    """RoughCut's messages on stderr. Libraries only when something is really wrong, or --verbose."""

    def __init__(self, verbose: bool, quiet: bool):
        super().__init__(logging.DEBUG if verbose else logging.WARNING if quiet else logging.INFO)
        self.verbose = verbose
        self.setFormatter(logging.Formatter("%(message)s"))

    def emit(self, record: logging.LogRecord) -> None:
        ours = record.name == "roughcut" or record.name.startswith("roughcut.")
        if getattr(record, "file_only", False) and not self.verbose:
            return
        if ours or self.verbose or record.levelno >= logging.ERROR:
            record = logging.makeLogRecord({**record.__dict__, "exc_info": None, "exc_text": None})
            print(self.format(record), file=sys.stderr)  # sys.stderr as it is now: tests replace it


def setup(verbose: bool = False, quiet: bool = False) -> None:
    root = logging.getLogger()
    for h in list(root.handlers):
        if isinstance(h, _Terminal):
            root.removeHandler(h)
    root.addHandler(_Terminal(verbose, quiet))
    root.setLevel(logging.INFO)
    log.setLevel(logging.DEBUG)
    logging.captureWarnings(True)


class RunLog:
    """The log of the command that is running. Nothing is written until `open`."""

    def __init__(self, command: str, argv: list[str]):
        self.command = command
        self.argv = argv
        self.path: Path | None = None
        self.started = time.perf_counter()
        self.warnings = 0
        self._file: logging.FileHandler | None = None
        self._root: Path | None = None

    def open(self, ws: Workspace, folder: Path) -> None:
        """Start writing, in `folder` (a project's logs folder). Never fails the command: a log that
        cannot be written is a warning."""
        if self._file is not None:
            return
        try:
            own_folder(folder)
            stem = f"{datetime.now():%Y%m%d-%H%M%S}-{self.command.replace(' ', '-')}"
            path = folder / f"{stem}.log"
            n = 2
            while path.exists():
                path, n = folder / f"{stem}-{n}.log", n + 1
            handler = logging.FileHandler(path, encoding="utf-8", errors="replace")
        except (OSError, ValueError) as e:
            log.warning("no log file for this run (%s)", e)
            return
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)-7s %(message)s"))
        handler.addFilter(self._count)
        self.path, self._file, self._root = path, handler, ws.root
        logging.getLogger().addHandler(handler)
        self._write(f"roughcut {__version__} · {shlex.join(self.argv)}")
        self._write("settings: " + ", ".join(f"{k}={v!r}" for k, v in sorted(asdict(ws.settings).items())))
        old = sorted(p for p in folder.iterdir() if _NAME.fullmatch(p.name) and not p.is_symlink())
        for p in old[:-KEEP]:
            p.unlink(missing_ok=True)

    def _count(self, record: logging.LogRecord) -> bool:
        self.warnings += record.levelno >= logging.WARNING and record.name != "run"
        return True

    def _write(self, text: str, level: int = logging.INFO) -> None:
        """A line for the file only."""
        if self._file is not None:
            self._file.handle(
                logging.makeLogRecord(
                    {"name": "run", "levelno": level, "msg": text, "levelname": logging.getLevelName(level)}
                )
            )

    def close(self, outcome: str, error: BaseException | None = None, stages: dict[str, float] | None = None) -> None:
        if self._file is None:
            return
        if error is not None:
            self._write("".join(traceback.format_exception(error)).rstrip(), logging.ERROR)
        if stages:
            top = sorted(stages.items(), key=lambda kv: -kv[1])
            self._write("time per stage (stages overlap): " + ", ".join(f"{k} {v:.1f}s" for k, v in top))
        warned = f", {self.warnings} warning{'s' if self.warnings != 1 else ''}" if self.warnings else ""
        outcome = " ".join(outcome.split())  # one line, which `last_run` reads back
        self._write(f"{outcome} after {fmt_seconds(time.perf_counter() - self.started)}{warned}")
        logging.getLogger().removeHandler(self._file)
        self._file.close()
        self._file = None

    @property
    def where(self) -> str:
        """The log's path as the user would type it from the workspace, or ""."""
        if self.path is None or self._root is None:
            return ""
        return os.path.relpath(self.path, self._root)


def logs_dir(project_root: Path) -> Path:
    return project_root / "logs"


def last_runs(project_root: Path, n: int = 1) -> list[Path]:
    folder = logs_dir(project_root)
    if not folder.is_dir():
        return []
    return sorted(p for p in folder.iterdir() if _NAME.fullmatch(p.name))[-n:]


def last_run(project_root: Path) -> tuple[Path, str, bool] | None:
    """(log file, how it ended, did it end well?) of the newest run that has a log file."""
    runs = last_runs(project_root)
    if not runs:
        return None
    try:
        endings = _ENDING.findall(runs[0].read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    if not endings:
        return runs[0], "did not finish (or is still running)", False
    return runs[0], endings[-1][0], endings[-1][1] == "done"
