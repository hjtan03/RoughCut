"""roughcut.toml values of the wrong type are one clear line at load, never a traceback in a build."""

from __future__ import annotations

import os
from dataclasses import fields

import pytest
from click.testing import CliRunner

from roughcut.cli import main
from roughcut.config import DEFAULT_TOML, Settings, Workspace

from .conftest import FakeProject, words_from


@pytest.mark.parametrize(
    "value, stored",
    [(30, "30"), (29.97, "29.97"), (24, "24"), ("30000/1001", "30000/1001"), ("auto", "auto"), ("59.94", "59.94")],
)
def test_timeline_fps_may_be_written_as_a_number(value, stored):
    assert Settings.from_dict({"timeline_fps": value}).timeline_fps == stored


def test_unquoted_timeline_fps_builds(tmp_path):
    fake = FakeProject(tmp_path, Settings.from_dict({"timeline_fps": 30}))
    fake.add("C001", 10.0, words_from([(1.0, 1.5, "hello")]))
    tl = fake.builder(
        {"schema": "roughcut.plan/1", "title": "t", "items": [{"clip": "C001", "in": 0.5, "out": 3.0, "why": "x"}]}
    ).build()
    assert str(tl.rate) == "30"


@pytest.mark.parametrize(
    "data, says",
    [
        ({"timeline_fps": "fast"}, 'timeline_fps must be "auto" or a frame rate'),
        ({"timeline_fps": 0}, "timeline_fps must be"),
        ({"timeline_fps": True}, "timeline_fps must be"),
        ({"min_pause": "0.4"}, 'min_pause must be a number (no quotes), got "0.4"'),
        ({"min_pause": True}, "min_pause must be a number (no quotes), got true"),
        ({"timeline_width": "1920"}, 'timeline_width must be a whole number, got "1920"'),
        ({"timeline_width": 1920.5}, "timeline_width must be a whole number, got 1920.5"),
        ({"preview": "yes"}, 'preview must be true or false, got "yes"'),
        ({"preview": 1}, "preview must be true or false, got 1"),
        ({"fillers": "um"}, "fillers must be a list of text values"),
        ({"fillers": ["um", 3]}, "fillers must be a list of text values"),
        ({"transcriber": 3}, "transcriber must be text in quotes, got 3"),
        ({"whisper_language": 3}, "whisper_language must be text in quotes"),
    ],
)
def test_wrong_types_are_named(data, says):
    with pytest.raises(ValueError) as e:
        Settings.from_dict(data)
    assert says in str(e.value) and str(e.value).startswith("roughcut.toml: ")


def test_all_problems_are_reported_together():
    with pytest.raises(ValueError) as e:
        Settings.from_dict({"min_pause": "x", "preview": 3, "timeline_width": 1280})
    assert "min_pause" in str(e.value) and "preview" in str(e.value) and "timeline_width" not in str(e.value)


def test_numbers_are_stored_in_the_field_type():
    s = Settings.from_dict({"min_pause": 1, "timeline_width": 1280.0, "punch_scale": 1.2})
    assert isinstance(s.min_pause, float) and s.min_pause == 1.0
    assert isinstance(s.timeline_width, int) and s.timeline_width == 1280


def test_every_field_type_is_one_the_check_knows():
    # A new setting with a new kind of type must be added to the check, not slip through unchecked.
    assert {f.type for f in fields(Settings)} <= {"str", "int", "float", "bool", "list[str]", "str | None"}


def test_default_toml_and_cli_message(tmp_path):
    (tmp_path / "roughcut.toml").write_text(DEFAULT_TOML)
    assert Workspace.load(tmp_path).settings == Settings()

    (tmp_path / "roughcut.toml").write_text('min_pause = "0.4"\n')
    cwd = os.getcwd()
    os.chdir(tmp_path)
    try:
        res = CliRunner().invoke(main, ["check", "trip"])
    finally:
        os.chdir(cwd)
    assert res.exit_code != 0 and "Traceback" not in res.output
    assert 'min_pause must be a number (no quotes), got "0.4"' in res.output
    assert len(res.output.strip().splitlines()) == 1


@pytest.mark.parametrize(
    "data, says",
    [
        (
            {"timeline_height": 0},
            "timeline_height must be between 16 and 16384, got 0",
        ),  # was: ZeroDivisionError in build
        ({"sheet_thumb_width": 0}, "sheet_thumb_width must be between 32 and 1920, got 0"),  # was: traceback in pack
        ({"sheet_columns": 0}, "sheet_columns must be between 1 and 20, got 0"),  # was: range() arg 3 must not be zero
        (
            {"ingest_workers": -1},
            "ingest_workers must be between 0 and 64, got -1",
        ),  # was: max_workers must be greater than 0
        ({"render_workers": -1}, "render_workers must be between 0 and 64, got -1"),
        ({"loudness_max_gain": -6}, "loudness_max_gain must be between 0 and 60, got -6"),  # was: accepted
        ({"video_encoder": "x265"}, 'video_encoder must be one of auto, libx264, h264_videotoolbox, got "x265"'),
        ({"min_pause": 0}, "min_pause must be 0.05 or more, got 0"),
        ({"punch_scale": 0.5}, "punch_scale must be between 1 and 2, got 0.5"),
        ({"filler_min_confidence": 1.5}, "filler_min_confidence must be between 0 and 1, got 1.5"),
    ],
)
def test_values_that_cannot_work_are_named(data, says):
    with pytest.raises(ValueError) as e:
        Settings.from_dict(data)
    assert says in str(e.value) and str(e.value).startswith("roughcut.toml: ")


def test_every_default_and_every_limit_name_is_valid():
    from dataclasses import fields

    from roughcut.config import CHOICES, LIMITS

    names = {f.name for f in fields(Settings)}
    assert set(LIMITS) <= names and set(CHOICES) <= names
    Settings.from_dict(
        {f.name: getattr(Settings(), f.name) for f in fields(Settings) if getattr(Settings(), f.name) is not None}
    )
    Settings.from_dict({"ingest_workers": 0, "render_workers": 0, "loudness_max_gain": 0, "pause_keep": 0})


def test_a_toml_syntax_error_names_the_file(tmp_path):
    """A setting written twice gave "Error: Cannot overwrite a value (at end of document)": no file."""
    from roughcut.config import Workspace

    (tmp_path / "roughcut.toml").write_text("min_pause = 0.4\nmin_pause = 0.5\n")
    with pytest.raises(ValueError) as e:
        Workspace.load(tmp_path)
    assert str(e.value).startswith("roughcut.toml cannot be read: ") and "Traceback" not in str(e.value)


def test_a_retired_setting_in_an_old_workspace_is_ignored():
    assert Settings.from_dict({"fcpxml_version": "1.9", "whisper_model": "small"}).whisper_model == "small"
