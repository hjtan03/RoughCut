"""A dish label: local name, plain English and price as three lines of one label, each its own size;
and a name in a script the label's font does not have is still drawn."""

from __future__ import annotations

import numpy as np
import pytest

from roughcut import fonts, overlays
from roughcut.overlays import _line_style, render_text, resolve_style
from roughcut.plan import Plan, PlanError

W, H = 1280, 720


def bands(img) -> list[tuple[int, int]]:
    """The rows of the picture that hold text, as (top, bottom) per line."""
    rows = np.asarray(img.getchannel("A")).max(axis=1) > 128
    out, start = [], None
    for y, on in enumerate(rows):
        if on and start is None:
            start = y
        elif not on and start is not None:
            out.append((start, y))
            start = None
    return out


def colour_of(img, band) -> tuple[int, int, int]:
    px = np.asarray(img)[band[0] : band[1]]
    solid = px[px[..., 3] > 250]
    return tuple(int(v) for v in np.median(solid[:, :3], axis=0))


def test_the_dish_preset_draws_three_lines_in_three_looks():
    st = resolve_style("dish")
    # No shadow: only the letters count. The same capital letters on every line, so heights compare.
    img = render_text("HEHE\nHEHE\nHEHE", {**st, "shadow": 0}, W, H)
    one, two, three = bands(img)
    h = [b - a for a, b in (one, two, three)]
    assert h[1] == pytest.approx(h[0] * 0.62, abs=2) and h[2] == pytest.approx(h[1], abs=1)
    assert one[1] < two[0] and two[1] < three[0]  # no line touches the next
    assert colour_of(img, one) == (255, 255, 255)
    r, g, b = colour_of(img, three)
    assert r > 240 and g > 200 and b < 110  # the price is yellow
    assert three[1] <= H - int(0.06 * H) + 4  # the block sits on the bottom margin


def test_a_dish_with_two_lines_uses_the_first_two_looks():
    img = render_text("HEHE\nHEHE", {**resolve_style("dish"), "shadow": 0}, W, H)
    one, two = bands(img)
    assert (two[1] - two[0]) == pytest.approx((one[1] - one[0]) * 0.62, abs=2)


def test_the_dish_keeps_capitals_and_the_other_presets_are_untouched():
    assert resolve_style("dish")["case"] == "none"
    for name in ("place", "day", "title", "note", "caption", "time", "reaction"):
        st = resolve_style(name)
        assert st["lines"] is None and _line_style(st, 0) == st and _line_style(st, 5) == st


def test_one_line_can_change_its_size_font_colour_and_case():
    st = resolve_style({"preset": "caption", "lines": [{"scale": 2, "case": "upper"}, {"color": "#FF0000"}]})
    assert _line_style(st, 0)["size"] == pytest.approx(st["size"] * 2) and _line_style(st, 0)["case"] == "upper"
    assert _line_style(st, 1)["color"] == "#FF0000" and _line_style(st, 1)["size"] == st["size"]
    assert _line_style(st, 2)["color"] == st["color"]  # past the list: the label's own look
    img = render_text("HEHE\nHEHE", {**st, "shadow": 0}, W, H)
    one, two = bands(img)
    assert (one[1] - one[0]) == pytest.approx(2 * (two[1] - two[0]), abs=3)
    assert colour_of(img, two)[0] > 240 and colour_of(img, two)[1] < 40


@pytest.mark.parametrize(
    "lines, says",
    [
        ("big", "style lines must be a list with one object per line"),
        ([{"size": 0.1}], "style lines[1]: unknown key(s) size (allowed: case, color, font, scale, variation)"),
        ([{}, {"scale": 0}], "style lines[2].scale must be a number from 0.1 to 5, got 0"),
        ([{"color": "red"}], "colour must be #RRGGBB or #RRGGBBAA, got red"),
        ([{"case": "shout"}], "style case must be one of lower, upper, title, none"),
    ],
)
def test_bad_lines_are_named(lines, says):
    with pytest.raises(ValueError) as e:
        resolve_style({"preset": "dish", "lines": lines})
    assert says in str(e.value)


def test_typing_a_label_on_goes_through_its_lines_in_order():
    st = {**resolve_style("dish"), "shadow": 0}
    assert len(bands(render_text("HEHE\nHEHE\nHEHE", st, W, H, chars=3))) == 1
    assert len(bands(render_text("HEHE\nHEHE\nHEHE", st, W, H, chars=7))) == 2
    assert len(bands(render_text("HEHE\nHEHE\nHEHE", st, W, H, chars=14))) == 3


def test_a_font_named_for_one_line_is_reported_when_missing():
    from types import SimpleNamespace

    style = {"preset": "dish", "font": None, "lines": [{}, {"font": "Zzyzxq Nobody Has"}]}
    tl = SimpleNamespace(overlays=[SimpleNamespace(style=style)])
    assert overlays.missing_fonts(tl) == ["Zzyzxq Nobody Has"]


# ---------------------------------------------------------------- the plan


def label(text) -> dict:
    return {
        "items": [{"clip": "C001", "in": 1, "out": 5}],
        "labels": [{"text": text, "at": {"item": 1}, "style": "dish"}],
    }


def test_a_label_takes_its_lines_as_a_list():
    plan = Plan.from_dict(label(["豚骨ラーメン", " Tonkotsu ramen ", "", "¥980"]))
    assert plan.labels[0].text == "豚骨ラーメン\nTonkotsu ramen\n¥980"
    assert Plan.from_dict(label("a\nb")).labels[0].text == "a\nb"


def test_a_list_of_lines_must_be_text():
    with pytest.raises(PlanError, match=r"labels\[1\].text: a list of lines must hold only text"):
        Plan.from_dict(label(["Ramen", 980]))


# ---------------------------------------------------------------- names in other scripts


def test_text_is_cut_into_runs_by_the_font_that_can_draw_them(monkeypatch):
    monkeypatch.setattr(fonts, "has_glyph", lambda path, ch: ch.isascii())
    monkeypatch.setattr(fonts, "glyph_fallback", lambda ch: "/fonts/cjk.ttc" if ch != "☃" else None)
    assert fonts.split_by_font("豚骨 ramen ラーメン", "/fonts/latin.ttf") == [
        ("豚骨 ", "/fonts/cjk.ttc"),
        ("ramen ", None),
        ("ラーメン", "/fonts/cjk.ttc"),
    ]
    assert fonts.split_by_font("a☃b", "/fonts/latin.ttf") == [("a☃b", None)]  # nobody has it: the label's own font
    assert fonts.split_by_font("plain", None) == [("plain", None)]


def test_a_font_knows_which_characters_it_can_draw():
    path = fonts.find_font(None)
    if path is None:
        pytest.skip("no system font found")
    assert fonts.has_glyph(path, "A") and fonts.has_glyph(path, " ")
    assert not fonts.has_glyph(path, "\U000f1234")  # a private-use character no text font draws


def test_a_japanese_name_is_drawn_and_not_as_boxes():
    """Every character of the name is a different shape. Boxes for missing characters are all alike."""
    latin = fonts.find_font(None)
    if latin is None or fonts.has_glyph(latin, "豚") or fonts.glyph_fallback("豚") is None:
        pytest.skip("needs a Latin default font and an installed font with Japanese")
    st = {**resolve_style("dish"), "shadow": 0, "font": None}
    img = render_text("豚骨", st, W, H)
    (band,) = bands(img)
    alpha = np.asarray(img.getchannel("A"))[band[0] : band[1]]
    cols = np.where(alpha.max(axis=0) > 128)[0]
    mid = (cols[0] + cols[-1]) // 2
    left, right = alpha[:, cols[0] : mid], alpha[:, mid : cols[-1] + 1]
    n = min(left.shape[1], right.shape[1])
    assert np.abs(left[:, :n].astype(int) - right[:, :n].astype(int)).mean() > 10
    # And it stands on the same baseline as Latin text beside it.
    both = render_text("豚 H", st, W, H)
    (b2,) = bands(both)
    assert abs(b2[1] - band[1]) <= max(3, (band[1] - band[0]) // 6)


def test_the_clip_in_resolve_is_named_on_one_line(tmp_path):
    import shutil

    from roughcut import fcpxml

    from .conftest import FakeProject

    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    fake = FakeProject(tmp_path)
    fake.add("C001", 20.0, [])
    tl = fake.builder(label(["豚骨ラーメン", "Tonkotsu ramen", "¥980"])).build()
    assert tl.overlays[0].text == "豚骨ラーメン\nTonkotsu ramen\n¥980"
    assert overlays.render_all(tl, tmp_path / "labels") == []
    xml = fcpxml.write(tl, tmp_path / "t.fcpxml").read_text()
    assert 'name="label · 豚骨ラーメン / Tonkotsu ramen / ¥980"' in xml
