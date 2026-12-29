import pytest

from roughcut.plan import Plan, PlanError


def test_minimal_plan():
    p = Plan.from_dict({"items": [{"clip": "C001", "in": 0, "out": 1}]})
    assert p.items[0].punch == "auto" and p.captions == "none"


@pytest.mark.parametrize(
    "bad,msg",
    [
        ({"items": []}, "non-empty"),
        ({"items": [{"clip": "C001", "in": "0", "out": 1}]}, "must be a number"),
        ({"items": [{"clip": "C001", "in": 0, "out": 1, "punch": 3}]}, "punch"),
        ({"items": [{"clip": "C001", "in": 0, "out": 1, "volume_db": "loud"}]}, "volume_db"),
        ({"items": [{"black": 0}]}, "between 0 and 30"),
        (
            {"items": [{"clip": "C001", "in": 0, "out": 1}], "labels": [{"text": "x", "at": {"clip": "C001"}}]},
            "t: source",
        ),
        (
            {"items": [{"clip": "C001", "in": 0, "out": 1}], "labels": [{"text": "", "at": {"item": 1}}]},
            "text: required",
        ),
        ({"items": [{"clip": "C001", "in": 0, "out": 1}], "captions": "all"}, "captions"),
        ({"items": [{"clip": "C001", "in": 0, "out": 1}], "colour": "x"}, "unknown top-level key"),
        ({"schema": "other", "items": [{"clip": "C001", "in": 0, "out": 1}]}, "schema"),
    ],
)
def test_errors_are_specific(bad, msg):
    with pytest.raises(PlanError) as e:
        Plan.from_dict(bad)
    assert msg in str(e.value)


def test_all_errors_reported_at_once():
    with pytest.raises(PlanError) as e:
        Plan.from_dict({"items": [{"clip": "C001", "in": 2, "out": 1}, {"clip": "", "in": 0, "out": 1, "x": 1}]})
    assert len(e.value.errors) >= 3


def test_mute_and_anchor_kinds():
    p = Plan.from_dict(
        {
            "items": [{"clip": "C001", "in": 0, "out": 1, "volume_db": "mute"}],
            "labels": [{"text": "a", "at": {"tl": 0.5}}, {"text": "b", "at": {"item": 1, "offset": 0.2}}],
            "captions": [{"text": "hi", "at": {"clip": "C001", "t": 0.3}, "dur": 1}],
        }
    )
    assert p.items[0].volume_db == -96.0
    assert p.labels[0].at.tl == 0.5 and p.labels[1].at.item == 1
    assert p.captions == "custom" and p.caption_lines[0][1] == "hi"
