"""Reading and writing cache files so that an interrupted run can never leave a broken one.

Every cache file is written to a temporary name in the same folder and renamed into place when
complete (a rename is atomic). A file that still cannot be read (written by an older version that
did not do this, disk trouble) counts as not there: the caller makes it again.
"""

from __future__ import annotations

import json
import os
import zipfile
from pathlib import Path
from typing import Any

import numpy as np

# What reading a damaged json/npz cache file can raise.
DAMAGED = (OSError, ValueError, KeyError, EOFError, zipfile.BadZipFile)


def _tmp(path: Path) -> Path:
    return path.with_name(f".{path.name}.{os.getpid()}.part")


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp(path)
    try:
        tmp.write_text(text)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def write_json(path: Path, data: Any) -> None:
    write_text(path, json.dumps(data))


def read_json(path: Path) -> Any | None:
    """The parsed file, or None if it is missing or damaged."""
    try:
        return json.loads(path.read_text())
    except DAMAGED:
        return None


def load_object(path: Path, fix: str) -> dict[str, Any]:
    """A JSON file a person or a program may have edited. Unreadable or not an object: ValueError
    naming the file and what to do (`fix`)."""
    try:
        data = json.loads(path.read_text())
    except (OSError, ValueError) as e:
        raise ValueError(f"{path} cannot be read ({e}). {fix}") from e
    if not isinstance(data, dict):
        raise ValueError(f"{path} is not what RoughCut writes there. {fix}")
    return data


def write_npz(path: Path, **arrays) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = _tmp(path)
    try:
        with open(tmp, "wb") as f:  # a file object, so numpy does not add ".npz" to the name
            np.savez_compressed(f, **arrays)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)
