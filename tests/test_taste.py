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
