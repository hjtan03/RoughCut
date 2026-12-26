"""`--help` works on every command, and the things an install must carry are there."""
from __future__ import annotations

import importlib
import pkgutil
import re
import sys
from pathlib import Path

import click
import pytest
from click.testing import CliRunner

import roughcut
from roughcut.cli import main
from roughcut.config import DEFAULT_TOML, Settings

if sys.version_info >= (3, 11):
    import tomllib
else:  # pragma: no cover
    import tomli as tomllib


def _commands(group: click.Group, prefix: tuple[str, ...] = ()) -> list[tuple[str, ...]]:
    out = []
    for name, cmd in group.commands.items():
        out.append((*prefix, name))
        if isinstance(cmd, click.Group):
            out += _commands(cmd, (*prefix, name))
    return out


@pytest.mark.parametrize("path", _commands(main), ids=" ".join)
def test_help_on_every_command_is_not_an_error(path):
    """`roughcut ingest --help` used to print "Error: 0" and exit 1: click ends a help page by raising
    Exit, which is a RuntimeError, and the group turned every RuntimeError into an error message."""
    res = CliRunner().invoke(main, [*path, "--help"])
    assert res.exit_code == 0, res.output
    assert res.output.startswith("Usage: ") and "Error" not in res.output


def test_a_real_error_is_still_one_clean_line(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    res = CliRunner().invoke(main, ["pack", "nothing"])
    assert res.exit_code == 1 and res.output.startswith("Error: ") and "Traceback" not in res.output


def test_every_module_imports():
    for mod in pkgutil.iter_modules(roughcut.__path__):
        importlib.import_module(f"roughcut.{mod.name}")


def test_the_skill_ships_inside_the_package():
    skill = Path(roughcut.__file__).parent / "skill_data" / "roughcut"
    text = (skill / "SKILL.md").read_text()
    linked = set(re.findall(r"\]\((references/[\w.-]+\.md)\)", text))
    assert linked, "SKILL.md links to its references"
    for rel in linked:
        assert (skill / rel).is_file(), f"SKILL.md links to {rel}, which is not in the package"
    on_disk = {f"references/{p.name}" for p in (skill / "references").glob("*.md")}
    assert on_disk <= linked, f"references SKILL.md never points to: {sorted(on_disk - linked)}"


def test_version_is_the_same_everywhere():
    pyproject = tomllib.loads((Path(roughcut.__file__).parent.parent / "pyproject.toml").read_text())
    assert pyproject["project"]["version"] == roughcut.__version__


def test_the_settings_file_init_writes_loads():
    Settings.from_dict(tomllib.loads(DEFAULT_TOML))
    commented = re.findall(r"^# (\w+) = (.+?)(?:\s+#.*)?$", DEFAULT_TOML, flags=re.M)
    assert commented
    Settings.from_dict(tomllib.loads("\n".join(f"{k} = {v}" for k, v in commented)))    # the commented-out examples too
