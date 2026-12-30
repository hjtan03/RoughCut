"""The documentation and the program agree: nothing undocumented, nothing documented that is not there."""

from __future__ import annotations

import json
import re
import shlex
from dataclasses import fields
from pathlib import Path

import click
import pytest

import roughcut
from roughcut.cli import main
from roughcut.config import Settings

from .test_cli_help import _commands

ROOT = Path(roughcut.__file__).parent.parent
SKILL = sorted((ROOT / "roughcut" / "skill_data" / "roughcut").rglob("*.md"))
DOCS = [ROOT / "README.md", *sorted((ROOT / "docs").glob("*.md")), *SKILL]


def _lookup(path: tuple[str, ...]) -> click.Command:
    cmd: click.Command = main
    for name in path:
        assert isinstance(cmd, click.Group)
        cmd = cmd.commands[name]
    return cmd


LEAVES = [p for p in _commands(main) if not isinstance(_lookup(p), click.Group)]


def _section(text: str, heading: str) -> str:
    return text.split(f"\n## {heading}\n", 1)[1].split("\n## ", 1)[0]


@pytest.mark.parametrize("path", LEAVES, ids=" ".join)
def test_every_command_is_in_the_readme_table_and_explains_itself(path):
    table = _section((ROOT / "README.md").read_text(), "Commands").replace("\\|", "|")
    group, name = " ".join(path[:-1]), path[-1]
    # Commands of a group share a row: `roughcut taste show|add|rm`, or `style build` / `style list`.
    row = rf"`(?:roughcut )?{group} (?:[\w-]+\|)*{name}\b" if group else rf"`roughcut {name}\b"
    assert re.search(row, table), f"`roughcut {' '.join(path)}` is missing from README > Commands"
    cmd = _lookup(path)
    assert cmd.help, f"{' '.join(path)} has no help text"


@pytest.mark.parametrize("name", [f.name for f in fields(Settings)])
def test_every_setting_is_in_the_architecture_table(name):
    table = _section((ROOT / "docs" / "architecture.md").read_text(), "Settings")
    first_cells = [ln.split("|")[1] for ln in table.splitlines() if ln.startswith("| ")]
    assert any(f"`{name}`" in cell for cell in first_cells), f"{name} is missing from docs/architecture.md > Settings"


def test_the_settings_table_names_only_real_settings():
    table = _section((ROOT / "docs" / "architecture.md").read_text(), "Settings")
    named = {n for ln in table.splitlines() if ln.startswith("| `") for n in re.findall(r"`(\w+)`", ln.split("|")[1])}
    assert named == {f.name for f in fields(Settings)}


def _examples(text: str) -> list[str]:
    """Every `roughcut …` in backticks or in a code block."""
    inline = re.findall(r"`(roughcut [^`\n]+)`", text)
    blocks = re.findall(
        r"^(?:> )?(?:cd \S+ && )?(roughcut .+)$", "\n".join(re.findall(r"```\w*\n(.*?)```", text, re.S)), re.M
    )
    return [re.sub(r"\s+#.*$", "", e) for e in inline + blocks]


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_every_command_and_option_a_document_shows_exists(doc):
    for example in _examples(doc.read_text().replace("\\|", "|")):
        try:
            words = shlex.split(example.replace("…", ""))[1:]
        except ValueError:
            words = example.split()[1:]
        cmd: click.Command = main
        while isinstance(cmd, click.Group) and words and not words[0].startswith(("-", "<", "[")):
            names = words.pop(0).split("|")
            for name in names:
                assert name in cmd.commands, f"{doc.name}: `{example}`: no command {name!r}"
            cmd = cmd.commands[names[0]]
        known = {o for p in cmd.params for o in (*p.opts, *p.secondary_opts)} | {"--help", "--version"}
        for option in re.findall(r"(?<![\w-])(--?[a-z][\w-]*)", " ".join(words)):
            assert option in known, f"{doc.name}: `{example}`: {option} is not an option of that command"


@pytest.mark.parametrize("doc", DOCS, ids=lambda p: p.name)
def test_links_between_documents_work(doc):
    for target in re.findall(r"\]\((?!https?://|#)([^)#\s]+)", doc.read_text()):
        assert (doc.parent / target).exists(), f"{doc.name} links to {target}"


def test_every_module_is_in_the_architecture_table():
    table = _section((ROOT / "docs" / "architecture.md").read_text(), "Modules")
    for f in (ROOT / "roughcut").glob("[a-z]*.py"):
        assert f"`{f.stem}`" in table, f"{f.name} is missing from docs/architecture.md > Modules"


# ---------------------------------------------------------------- the skill's examples really work

SKILL_DIR = ROOT / "roughcut" / "skill_data" / "roughcut"


def _blocks(text: str, kind: str) -> list[str]:
    return re.findall(rf"```{kind}\n(.*?)```", text, flags=re.DOTALL)


def test_the_storyboard_the_skill_shows_is_one_roughcut_accepts():
    from roughcut import storyboard

    text = (SKILL_DIR / "references" / "two-ways-to-edit.md").read_text()
    sb = storyboard.from_dict(json.loads(_blocks(text, "json")[0]))
    assert [b.id for b in sb.beats] == ["hook", "arrival", "history", "night"]
    assert [b.id for b in sb.beats_in("no-voiceover")] == ["hook", "arrival", "night"]  # "history" is dropped


def test_the_script_the_skill_shows_is_one_roughcut_reads():
    from roughcut.voiceover import parse_script

    text = (SKILL_DIR / "references" / "two-ways-to-edit.md").read_text()
    lines = parse_script(_blocks(text, "markdown")[0])
    assert [(ln.number, ln.beat) for ln in lines] == [(1, "hook"), (2, "hook"), (3, "history")]
    assert lines[2].blanks == ["[BLANK: when did it open?]"]


def test_the_voiceover_keys_the_plan_reference_shows_are_ones_the_plan_accepts():
    from roughcut.plan import Plan

    text = (SKILL_DIR / "references" / "plan-schema.md").read_text()
    section = text.split("## voiceover")[1].split("\n## ")[0]
    items, options = _blocks(section, "json")
    plan = Plan.from_dict(json.loads("{" + f'"items": [{items}], {options}' + "}"))
    assert [it.vo for it in plan.items] == [(3,), (3,), (4, 5)]
    assert {n: o.use for n, o in plan.voiceover.items()} == {3: "voice", 7: "card", 9: "skip", 12: "voice"}


def test_the_skill_starts_the_workflow_and_knows_both_modes():
    skill = (SKILL_DIR / "SKILL.md").read_text()
    head = skill.split("---")[1]
    for phrase in ("edit my Tokyo trip", "no voiceover", "I'm feeling lazy"):
        assert phrase in head, f"the skill's description does not mention “{phrase}”"
    assert "at most 8 short questions" in skill and "[BLANK:" in skill
    two = (SKILL_DIR / "references" / "two-ways-to-edit.md").read_text()
    assert "ask nothing at all" in two and "changes they made in Resolve to an earlier version are not in it" in two
