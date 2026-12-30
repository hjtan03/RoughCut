import json

import pytest

from roughcut import taste
from roughcut.config import Workspace


@pytest.fixture
def ws(tmp_path):
    return Workspace.init(tmp_path / "ws")


def test_newer_keyed_rule_replaces_older(ws):
    r1 = taste.add_rule(ws, "short shots", key="pacing.median_shot", value=2.5)
    r2 = taste.add_rule(ws, "a bit longer", key="pacing.median_shot", value=3.0)
    eff = taste.effective(ws)
    assert eff["targets"]["pacing.median_shot"] == 3.0
    assert eff["origin"]["pacing.median_shot"] == f"rule {r2['id']}"
    data = taste.load(ws)
    old = next(r for r in data["rules"] if r["id"] == r1["id"])
    assert old["active"] is False and old["replaced_by"] == r2["id"]
    assert taste.lint(ws) == []


def test_unknown_key_rejected(ws):
    with pytest.raises(ValueError):
        taste.add_rule(ws, "x", key="pacing.vibes", value=1)


def test_rules_override_profile_and_settings(ws):
    (ws.taste_dir / "profile.json").write_text(
        json.dumps({"targets": {"punch.scale": 1.2, "pacing.median_shot": 2.0}, "references": []})
    )
    taste.add_rule(ws, "pauses", key="tighten.min_pause", value=0.6)
    s = taste.apply_to_settings(ws, ws.settings)
    assert s.punch_scale == pytest.approx(1.2)
    assert s.min_pause == pytest.approx(0.6)


def test_lint_finds_conflicts_and_duplicates(ws):
    data = {
        "rules": [
            {
                "id": "r1",
                "text": "captions small",
                "key": "captions.case",
                "value": "lower",
                "source": "user",
                "added": "x",
            },
            {
                "id": "r2",
                "text": "Captions  small",
                "key": "captions.case",
                "value": "upper",
                "source": "user",
                "added": "x",
            },
        ],
        "label_styles": {"place": {"sizee": 1}},
    }
    taste.save(ws, data)
    issues = "\n".join(taste.lint(ws))
    assert "2 active rules" in issues and "same text" in issues and "label style 'place'" in issues


def test_label_style_validated(ws):
    with pytest.raises(ValueError):
        taste.set_style(ws, "place", {"pos": "middle"})
    taste.set_style(ws, "place", {"size": 0.04})
    assert taste.load(ws)["label_styles"]["place"] == {"size": 0.04}


# ---------------------------------------------------------------- ranges, and rules for one way of editing


def test_a_range_is_stored_with_its_middle_as_the_value(ws):
    r = taste.add_rule(ws, "talking 70 to 80 percent", key="speech.share", span=(70, 80))
    assert (r["value"], r["range"]) == (75.0, [70, 80]) and "only" not in r
    eff = taste.effective(ws)
    assert eff["targets"]["speech.share"] == 75.0 and eff["ranges"] == {"speech.share": [70.0, 80.0]}
    assert taste.scope(r) == "70–80" and taste.lint(ws) == []


def test_inside_a_range_is_ok_and_outside_is_not_however_close():
    from roughcut.metrics import compare

    target, ranges = {"speech.share": 75.0}, {"speech.share": [70.0, 80.0]}

    def verdict(ours):
        ((_label, _ours, shown, v),) = compare({"speech.share": ours}, target, ranges)
        assert shown == "70–80"
        return v

    assert [verdict(x) for x in (70.0, 75.0, 80.0)] == ["ok", "ok", "ok"]
    assert [verdict(x) for x in (69.4, 38.0, 80.5, 150.0)] == ["lower", "much lower", "higher", "much higher"]
    # One number keeps its tolerance: 69.4 against 75 is close enough.
    assert compare({"speech.share": 69.4}, target)[0][2:] == (75.0, "ok")
    assert compare({"speech.share": 50.0}, target)[0][3] == "lower"


def test_a_rule_for_voiceover_edits_takes_the_key_out_of_the_other_edit(ws):
    """The references are narrated. An edit with no narration talks less, and was called too quiet."""
    (ws.taste_dir / "profile.json").write_text(
        json.dumps({"targets": {"speech.share": 69.0, "pacing.cuts_per_min": 21.0}, "references": []})
    )
    r = taste.add_rule(ws, "talking 70 to 80 percent", key="speech.share", span=(70, 80), only="voiceover")
    assert taste.scope(r) == "70–80, voiceover edits only"
    with_voice = taste.effective(ws, "voiceover")
    assert with_voice["targets"]["speech.share"] == 75.0 and with_voice["unchecked"] == {}
    without = taste.effective(ws, "no-voiceover")
    assert "speech.share" not in without["targets"]  # not the references' 69 either
    assert without["unchecked"] == {
        "speech.share": f"not checked in a no-voiceover edit: rule {r['id']} is for voiceover edits"
    }
    assert without["targets"]["pacing.cuts_per_min"] == 21.0  # everything else is still checked
    assert taste.effective(ws)["targets"]["speech.share"] == 75.0  # the taste as a whole shows the rule

    from roughcut.metrics import compare, unchecked_lines

    assert [row[0] for row in compare({"speech.share": 40.0, "pacing.cuts_per_min": 20.0}, without["targets"])] == [
        "cuts per minute (/min)"
    ]
    assert unchecked_lines(without["unchecked"]) == [
        f"time with someone talking: not checked in a no-voiceover edit: rule {r['id']} is for voiceover edits"
    ]


def test_a_newer_rule_for_every_edit_brings_the_key_back(ws):
    taste.add_rule(ws, "talking", key="speech.share", span=(70, 80), only="voiceover")
    taste.add_rule(ws, "talking, any edit", key="speech.share", value=60)
    eff = taste.effective(ws, "no-voiceover")
    assert eff["targets"]["speech.share"] == 60 and eff["unchecked"] == {} and eff["ranges"] == {}


@pytest.mark.parametrize(
    "kwargs,message",
    [
        ({"key": "tighten.min_pause", "span": (0.3, 0.6)}, "needs a key an edit is measured on"),
        ({"key": "punch.scale", "value": 1.1, "only": "voiceover"}, "needs a key an edit is measured on"),
        ({"key": "audio.integrated_lufs", "span": (-16, -14)}, "needs a key an edit is measured on"),
        ({"span": (1, 2)}, "needs a key an edit is measured on"),
        ({"key": "speech.share", "span": (80, 70)}, "from the lower number to the higher one, not 80 to 70"),
        ({"key": "speech.share", "span": (70, 80), "value": 90}, "is not inside the range 70 to 80"),
        ({"key": "speech.share", "value": 75, "only": "podcast"}, "only: voiceover or no-voiceover"),
    ],
)
def test_ranges_and_scopes_that_make_no_sense_are_refused(ws, kwargs, message):
    with pytest.raises(ValueError, match=message):
        taste.add_rule(ws, "x", **kwargs)
    assert taste.load(ws)["rules"] == []


def test_lint_reads_a_range_somebody_typed_by_hand(ws):
    taste.add_rule(ws, "talking", key="speech.share", span=(70, 80), only="voiceover")
    data = taste.load(ws)
    data["rules"][0].update(range=[80, 70], only="podcast")
    taste.save(ws, data)
    issues = "\n".join(taste.lint(ws))
    assert "r1: its range is not two numbers, low then high" in issues and "r1: only 'podcast'" in issues
    assert taste.effective(ws, "no-voiceover")["targets"]["speech.share"] == 75.0  # a broken scope hides nothing
    assert taste.effective(ws)["ranges"] == {}


def test_taste_add_takes_a_range_and_a_scope_on_the_command_line(ws, monkeypatch):
    from click.testing import CliRunner

    from roughcut.cli import main

    monkeypatch.chdir(ws.root)
    run = CliRunner().invoke
    res = run(main, ["taste", "add", "talking", "--key", "speech.share", "--range", "70", "80", "--only", "voiceover"])
    assert res.exit_code == 0 and res.output.strip() == "added r1: speech.share = 70–80, voiceover edits only"
    shown = run(main, ["taste", "show"]).output
    assert "speech.share = 70–80, voiceover edits only   (rule r1)" in shown
    assert "[speech.share=70–80, voiceover edits only]" in shown
    bad = run(main, ["taste", "add", "pauses", "--key", "tighten.min_pause", "--range", "0.3", "0.6"])
    assert bad.exit_code != 0 and "needs a key an edit is measured on" in bad.output and "Traceback" not in bad.output


def test_check_and_report_leave_the_talking_out_of_a_no_voiceover_edit(fake, monkeypatch):
    """End to end: the same plan, checked as each of the two edits."""
    from click.testing import CliRunner

    from roughcut import cli as cli_mod
    from roughcut import mode, pipeline
    from roughcut.metrics import timeline_metrics

    from .conftest import words_from

    fake.add("C001", 60.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    proj = fake.project
    proj.root.mkdir(parents=True, exist_ok=True)
    (proj.workspace.root / "taste").mkdir(exist_ok=True)
    proj.plan_file.write_text(
        json.dumps({"items": [{"clip": "C001", "in": 0.0, "out": 40.0, "tighten": False, "snap": False}]})
    )
    taste.add_rule(proj.workspace, "talking", key="speech.share", span=(70, 80), only="voiceover")

    def check(p, plan_path=None):
        tl = fake.builder(json.loads(p.plan_file.read_text())).build()
        return tl, timeline_metrics(tl), taste.effective(p.workspace, mode.read(p))

    monkeypatch.setattr(cli_mod, "_proj", lambda name, need_clips=False: proj)
    monkeypatch.setattr(pipeline, "check", check)
    said = {}
    for how in mode.MODES:
        monkeypatch.setattr(mode, "read", lambda p, how=how: how)
        said[how] = CliRunner().invoke(cli_mod.main, ["check", "t"]).output
    assert "· time with someone talking (%): 2.0 vs 70–80 (much lower)" in said["voiceover"], said["voiceover"]
    assert "time with someone talking (%)" not in said["no-voiceover"]
    assert (
        "– time with someone talking: not checked in a no-voiceover edit: rule r1 is for voiceover edits"
        in said["no-voiceover"]
    )
