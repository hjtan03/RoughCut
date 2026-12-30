"""The two ways to edit a project: with the user's voiceover, or without.

`plan.json` is always the edit of the current mode. Changing the mode parks it in
`plans/<mode>.json` and brings the other mode's plan back, so neither edit is lost and nothing has to
be worked out twice. The storyboard, the script and the recordings are not touched.
"""

from __future__ import annotations

import os
from pathlib import Path

from . import cachefile
from .project import Project
from .safety import own_folder

MODES = ("voiceover", "no-voiceover")


def state_file(proj: Project) -> Path:
    return proj.root / "edit.json"


def parked(proj: Project, mode: str) -> Path:
    return proj.root / "plans" / f"{mode}.json"


def read(proj: Project) -> str | None:
    """The project's mode, None if none was chosen (a project from before there were two)."""
    data = cachefile.read_json(state_file(proj))
    mode = data.get("mode") if isinstance(data, dict) else None
    return mode if mode in MODES else None


def last_build_in(proj: Project, mode: str) -> Path | None:
    """The newest out/vN that was built in `mode`, or None. A build made before versions recorded
    their mode belongs to neither."""
    folders = [p for p in proj.out_dir.glob("v*") if p.is_dir() and p.name[1:].isdigit()]
    for folder in sorted(folders, key=lambda p: int(p.name[1:]), reverse=True):
        data = cachefile.read_json(folder / "timeline.json")
        if isinstance(data, dict) and data.get("mode") == mode:
            return folder
    return None


def switch(proj: Project, new: str) -> list[str]:
    """Make `new` the project's mode. Returns what happened, in lines for the user."""
    if new not in MODES:
        raise ValueError(f"{new!r} is not a mode. Use one of: {', '.join(MODES)}.")
    old = read(proj)
    plan = proj.plan_file
    out: list[str] = []
    if old == new and (plan.is_file() or not parked(proj, new).is_file()):
        return [f"{proj.name} is already in {new} mode"]
    if old is not None and old != new and plan.is_file():
        own_folder(parked(proj, old).parent)
        os.replace(plan, parked(proj, old))
        out.append(f"parked the {old} plan in plans/{old}.json")
    if parked(proj, new).is_file():  # also after a switch that was stopped half way
        os.replace(parked(proj, new), plan)
        out.append(f"plan.json is the {new} plan again")
    elif plan.is_file():
        out.append(f"plan.json is kept as the {new} plan")
    else:
        where = f" (times and cuts: plans/{old}.json)" if old and old != new and parked(proj, old).is_file() else ""
        out.append(f"there is no {new} plan yet: write plan.json from storyboard.json{where}")
    built = last_build_in(proj, new)
    if built is not None:
        # That edit's own last build is the current one again: `frames`, `where` and `status` read it,
        # and nothing has to be built twice to get back to where the user was.
        cachefile.write_text(proj.out_dir / "LATEST", built.name + "\n")
        out.append(f"{built.name} is the last {new} build, and the current one again")
    if new == "no-voiceover":
        kept = [n for n in ("script.md", "takes.json", "voiceover") if (proj.root / n).exists()]
        if kept:
            out.append(f"kept for the voiceover edit, untouched: {', '.join(kept)}")
    cachefile.write_json(state_file(proj), {"mode": new})
    return [f"{proj.name} is now in {new} mode", *out]
