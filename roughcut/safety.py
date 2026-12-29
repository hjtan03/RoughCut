"""Keeping every write and delete inside what RoughCut owns.

Names typed by a person or written by a model (projects, versions, style references) become folder
names, so each must be one plain folder name: `..`, `/abs/path` and `` would point somewhere else.
A workspace that came from someone else can also hold links; files are therefore written beside
their target and renamed into place, which replaces a link instead of writing through it.
"""

from __future__ import annotations

from pathlib import Path

_PATH_CHARACTERS = "/\\:~"  # `:` separates folders in Finder, `~` is somebody's home folder


def plain_name(name: str, what: str) -> str:
    """`name`, if it is a single plain folder name. ValueError otherwise."""
    if not isinstance(name, str) or not name.strip():
        raise ValueError(f"{what} is empty: give it a name like `tokyo`")
    if name.startswith(".") or any(c in name for c in _PATH_CHARACTERS) or not name.isprintable():
        raise ValueError(
            f"{what} {name!r} cannot be used: it becomes a folder name, so it must be a plain name like "
            "`tokyo` (no leading dot, none of / \\ : ~)"
        )
    if len(name.encode()) > 200:
        raise ValueError(f"{what} is too long ({len(name)} characters): it becomes a folder name")
    return name


def own_file(path: Path) -> Path:
    """`path`, with a link standing in its place removed, for writers that open the name directly."""
    if path.is_symlink():
        path.unlink()
    return path


def own_folder(path: Path) -> Path:
    """`path` as a real folder (made if missing). A link there is refused: files in this folder are
    replaced and deleted by name, and that must not happen in some other folder."""
    if path.is_symlink():
        raise ValueError(f"{path} is a link to another folder. Remove the link; RoughCut makes this folder itself.")
    path.mkdir(parents=True, exist_ok=True)
    return path
