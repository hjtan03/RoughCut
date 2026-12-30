"""Text cards: a sentence on black that the edit needs and nobody says."""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import pytest
from PIL import ImageFont

from roughcut import fcpxml, overlays, pipeline, report
from roughcut.build import Black
from roughcut.metrics import timeline_metrics
from roughcut.plan import Plan, PlanError, card_seconds

from .conftest import words_from

CLIP = {"clip": "C001", "in": 1.0, "out": 5.0, "tighten": False, "snap": False}


@pytest.fixture
def one(fake):
    fake.add("C001", 60.0, words_from([(1.0, 1.4, "so"), (3.0, 3.4, "good")]))
    return fake


def build(fake, *items, **extra):
    return fake.builder({"items": list(items), **extra}).build()


def test_a_card_is_a_black_beat_with_its_text_over_all_of_it(one):
    tl = build(one, CLIP, {"card": "Day two. I overslept.", "dur": 2.0, "why": "bridge", "section": "day2"}, CLIP)
    first, card, last = tl.elements
    assert isinstance(card, Black) and card.card == "Day two. I overslept." and card.section == "day2"
    assert card.tl_dur == 60  # 2 s at 29.97
    (ov,) = tl.overlays
    assert (ov.text, ov.tl_start, ov.tl_dur, ov.style) == ("Day two. I overslept.", card.tl_start, card.tl_dur, "card")
    assert ov.card == 2 and ov.name == "the card of item 2"
    assert last.tl_start == card.tl_start + card.tl_dur


def test_without_a_length_a_card_stays_long_enough_to_read(one):
    assert card_seconds("Closed.") == 1.8
    assert card_seconds("Day two. I overslept and missed the market.") == pytest.approx(3.4)
    assert card_seconds(" ".join(["word"] * 40)) == 6.0
    tl = build(one, CLIP, {"card": "Day two. I overslept and missed the market."})
    assert tl.secs(tl.elements[1].tl_dur) == pytest.approx(3.4, abs=0.02)


def test_a_card_keeps_its_own_number_beside_the_plans_labels(one):
    tl = build(
        one,
        CLIP,
        {"card": "Closed on Sundays."},
        labels=[{"text": "market", "at": {"item": 1}, "dur": 1.0}],
    )
    label, card = sorted(tl.overlays, key=lambda o: o.number)
    assert (label.number, label.card, label.name) == (1, 0, "labels[1]")
    assert (card.number, card.card) == (2, 2)


@pytest.mark.parametrize(
    "item, said",
    [
        ({"card": ""}, "items[1].card: the text of the card"),
        ({"card": "x", "dur": 0}, "items[1].dur: must be between 0 and 30 s"),
        ({"card": "x", "dur": "2"}, "items[1].dur: must be a number of seconds"),
        ({"card": "x", "clip": "C001"}, "items[1]: unknown key 'clip'"),
        ({"card": "x", "style": 3}, "items[1].style: a preset name or an object"),
    ],
)
def test_a_bad_card_is_a_plan_error_that_names_it(item, said):
    with pytest.raises(PlanError) as e:
        Plan.from_dict({"items": [item]})
    assert said in "\n".join(e.value.errors)


def test_an_unknown_card_style_stops_the_build_with_its_item(one):
    from roughcut.build import BuildError

    with pytest.raises(BuildError, match=r"items\[2\].style: unknown label style 'neon'"):
        build(one, CLIP, {"card": "x", "style": "neon"})


def test_a_long_card_and_too_many_cards_are_warnings(one):
    long = "this card goes on for a good deal longer than anyone can read in passing honestly"
    tl = build(one, CLIP, {"card": long})
    assert any("item 2: the card has 16 words" in w for w in tl.warnings)
    tl = build(one, CLIP, {"card": "one"}, {"card": "two"}, {"card": "three"})
    assert any("3 text cards in" in w for w in tl.warnings)
    tl = build(one, CLIP, {"card": "one"}, {"card": "two"})
    assert not any("text cards" in w for w in tl.warnings)


def test_a_card_is_not_counted_as_a_black_beat(one):
    with_card = timeline_metrics(build(one, CLIP, {"card": "Closed."}, CLIP))
    with_black = timeline_metrics(build(one, CLIP, {"black": 1.8}, CLIP))
    assert with_card["structure.black_per_10min"] == 0
    assert with_black["structure.black_per_10min"] > 0


def test_the_timeline_file_names_the_gap_and_hangs_the_text_on_it(one, tmp_path):
    tl = build(one, CLIP, {"card": "Closed on Sundays.", "dur": 2.0})
    tl.overlays[0].file = tmp_path / "labels" / "card.mov"
    root = ET.parse(fcpxml.write(tl, tmp_path / "t.fcpxml")).getroot()
    gap = root.find("./library/event/project/sequence/spine/gap")
    assert gap.get("name") == "card · Closed on Sundays."
    (text,) = gap.findall("asset-clip")
    assert (text.get("lane"), text.get("offset"), text.get("duration")) == ("1", "0s", gap.get("duration"))


def test_where_and_the_report_call_it_a_card(one, tmp_path):
    tl = build(one, CLIP, {"card": "Closed on Sundays.", "dur": 2.0})
    el = pipeline._el_dict(tl, tl.elements[1])
    assert el["black"] is True and el["card"] == "Closed on Sundays."
    out = tmp_path / "out" / "v1"
    out.mkdir(parents=True)
    stats = {
        "duration": tl.duration,
        "fps": str(tl.rate),
        "elements": [pipeline._el_dict(tl, e) for e in tl.elements],
        "labels": [],
    }
    (out / "timeline.json").write_text(json.dumps(stats))
    (tmp_path / "out" / "LATEST").write_text("v1\n")
    one.project.root = tmp_path
    assert "(text card: “Closed on Sundays.”)" in pipeline.where(one.project, "4.5")
    text = report.write_report(one.project, tl, tmp_path / "report.md", {}, {}, {}, {}, [], []).read_text()
    assert "| 2 | 00:00:04:00 | 2.0s | — | card: “Closed on Sundays.” |" in text
    assert "“Closed on Sundays.” · text card, card" in text


# ---------------------------------------------------------------- how a card is drawn


def test_the_card_style_is_centred_and_keeps_what_was_typed():
    st = overlays.resolve_style("card")
    assert (st["pos"], st["align"], st["case"], st["max_width"]) == ("center", "center", None, 0.7)


def test_long_text_is_wrapped_to_the_width_and_keeps_its_length():
    font = ImageFont.load_default(size=40)
    text = "Day two. I overslept and missed the market by an hour."
    wrapped = overlays.wrap(text, font, 400)
    assert len(wrapped) == len(text) and wrapped.replace("\n", " ") == text
    lines = wrapped.split("\n")
    assert len(lines) > 1 and all(font.getlength(ln) <= 400 for ln in lines)


def test_line_breaks_that_were_typed_are_kept_and_one_long_word_is_not_broken():
    font = ImageFont.load_default(size=40)
    assert overlays.wrap("one\ntwo", font, 4000) == "one\ntwo"
    assert overlays.wrap("Llanfairpwllgwyngyll", font, 50) == "Llanfairpwllgwyngyll"


def test_a_wrapped_card_is_drawn_inside_the_frame():
    st = overlays.resolve_style("card")
    img = overlays.render_text("Day two. I overslept and missed the market by a whole hour, again.", st, 640, 360)
    left, top, right, bottom = img.getbbox()
    assert left > 640 * 0.1 and right < 640 * 0.9  # no wider than 70% of the frame, plus its soft edge
    assert bottom - top > 0.058 * 360 * 1.5  # more than one line


def test_a_label_without_max_width_is_drawn_exactly_as_before():
    st = overlays.resolve_style("place")
    assert st["max_width"] is None
    one_line = overlays.render_text("a very long place name that used to run off the frame", st, 320, 180)
    assert one_line.getbbox()[3] - one_line.getbbox()[1] < 0.052 * 180 * 2.2  # still a single line


def test_max_width_is_checked_like_every_style_value():
    with pytest.raises(ValueError, match="style max_width must be a number from 0.05 to 1"):
        overlays.resolve_style({"preset": "card", "max_width": 3})
