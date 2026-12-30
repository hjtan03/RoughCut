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
        out.append(f"there is no {new} plan yet: write plan.json from storyboard.json")
    cachefile.write_json(state_file(proj), {"mode": new})
    return [f"{proj.name} is now in {new} mode", *out]
