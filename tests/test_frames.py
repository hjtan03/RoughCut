"""Frame treatments: small on black, widescreen bars, blurred sides for upright clips. What the plan
accepts, what the timeline gets, and (with ffmpeg) the real files: frame-exact, in the Resolve
timeline and in the preview."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path

import numpy as np
import pytest
from click.testing import CliRunner

from roughcut import frames
from roughcut.build import Piece
from roughcut.cli import main
from roughcut.frames import Frame, FrameCue
from roughcut.plan import Plan, PlanError
from roughcut.transcribe import Word

from .conftest import FakeProject
from .fcpxml_reader import read

needs_ffmpeg = pytest.mark.skipif(not shutil.which("ffmpeg"), reason="needs ffmpeg")


# ---------------------------------------------------------------- the plan


def item(**more) -> dict:
    return {"items": [{"clip": "C001", "in": 1, "out": 5, **more}]}


@pytest.mark.parametrize(
    "given, frame",
    [
        ("inset", Frame("inset")),
        ("bars", Frame("bars")),
        ("blur", Frame("blur")),
        ({"kind": "inset", "scale": 0.6, "border": 0.004}, Frame("inset", scale=0.6, border=0.004)),
        ({"kind": "bars", "ratio": 2}, Frame("bars", ratio=2.0)),
        (None, None),
    ],
)
def test_an_item_can_ask_for_a_frame(given, frame):
    assert Plan.from_dict(item(frame=given)).items[0].frame == frame


@pytest.mark.parametrize(
    "given, says",
    [
        ("round", "items[1].frame: must be one of inset, bars, blur, got 'round'"),
        (3, 'items[1].frame: one of inset, bars, blur, or an object like {"kind": "inset", "scale": 0.7}'),
        ({"scale": 0.5}, "items[1].frame.kind: must be one of inset, bars, blur, got None"),
        ({"kind": "inset", "scale": 1.5}, "items[1].frame.scale: a number from 0.2 to 0.95, got 1.5"),
        ({"kind": "inset", "scale": True}, "items[1].frame.scale: a number from 0.2 to 0.95, got True"),
        ({"kind": "bars", "scale": 0.5}, "items[1].frame: bars does not take scale (ratio)"),
        ({"kind": "blur", "sigma": 3}, "items[1].frame: blur does not take sigma (it has no options)"),
    ],
)
def test_a_frame_that_cannot_be_drawn_is_named(given, says):
    with pytest.raises(PlanError) as e:
        Plan.from_dict(item(frame=given))
    assert says in str(e.value)


def test_a_punch_in_and_an_inset_cannot_both_size_the_picture():
    with pytest.raises(PlanError, match="punch and frame inset both set the picture's size"):
        Plan.from_dict(item(frame="inset", punch=1.2))
    assert Plan.from_dict(item(frame="bars", punch=1.2)).items[0].punch == 1.2  # bars leave the size alone


def test_a_frame_is_written_back_the_way_the_plan_writes_it():
    assert Frame("blur").as_plan() == "blur"
    assert Frame("inset", scale=0.6).as_plan() == {"kind": "inset", "scale": 0.6}
    assert Frame("inset").name == "small on black (80%)" and Frame("bars").name == "widescreen bars (2.39:1)"


# ---------------------------------------------------------------- the timeline


def talk(*starts: float) -> list[Word]:
    return [Word(text=f"w{k}", start=s, end=s + 0.4) for k, s in enumerate(starts)]


def test_an_inset_is_the_clips_own_scale_and_is_never_punched_in(tmp_path):
    fake = FakeProject(tmp_path)
    # Talking with a pause that is cut out: without a frame, the second piece would be punched in.
    fake.add("C001", 20.0, talk(1.0, 1.5, 2.0, 6.0, 6.5, 7.0))
    tl = fake.builder(
        {"items": [{"clip": "C001", "in": 0.8, "out": 7.6, "frame": {"kind": "inset", "scale": 0.7}}]}
    ).build()
    assert len(tl.pieces) == 2 and [p.scale for p in tl.pieces] == [0.7, 0.7]
    assert tl.frames == []  # no outline asked for: nothing but the clip
    plain = fake.builder({"items": [{"clip": "C001", "in": 0.8, "out": 7.6}]}).build()
    assert plain.pieces[1].scale > 1.0


def test_one_set_of_bars_covers_a_stretch_of_items_that_share_them(tmp_path):
    fake = FakeProject(tmp_path)
    fake.add("C001", 30.0, [])
    plan = {
        "items": [
            {"clip": "C001", "in": 1, "out": 4, "frame": "bars"},
            {"clip": "C001", "in": 6, "out": 9, "frame": "bars"},
            {"clip": "C001", "in": 11, "out": 13},
            {"clip": "C001", "in": 15, "out": 18, "frame": {"kind": "bars", "ratio": 2.0}},
        ]
    }
    tl = fake.builder(plan).build()
    one, two = tl.frames
    assert one.items == [1, 2] and one.tl_start == 0 and one.tl_dur == tl.pieces[0].tl_dur + tl.pieces[1].tl_dur
    assert two.items == [4] and two.tl_start == tl.pieces[3].tl_start and two.frame.ratio == 2.0
    assert [p.scale for p in tl.pieces] == [1.0] * 4  # the footage itself is untouched


def test_an_outline_follows_the_shape_of_the_picture(tmp_path):
    fake = FakeProject(tmp_path)
    fake.add("C001", 30.0, [])
    tl = fake.builder(
        {"items": [{"clip": "C001", "in": 1, "out": 4, "frame": {"kind": "inset", "border": 0.005}}]}
    ).build()
    (cue,) = tl.frames
    assert cue.box == pytest.approx((0.1, 0.1, 0.8, 0.8))
    assert frames.picture_box(1080, 1920, 1920, 1080, 0.8) == pytest.approx((0.5 - 0.1265625, 0.1, 0.253125, 0.8))
    assert frames.picture_box(1920, 800, 1920, 1080) == pytest.approx((0.0, (1 - 800 / 1080) / 2, 1.0, 800 / 1080))


def test_blurred_sides_on_a_clip_that_fills_the_frame_are_left_out_with_a_reason(tmp_path):
    fake = FakeProject(tmp_path)
    fake.add("C001", 30.0, [])
    tl = fake.builder(
        {
            "items": [
                {"clip": "C001", "in": 1, "out": 4, "frame": "blur"},
                {"clip": "C001", "in": 6, "out": 9, "frame": {"kind": "bars", "ratio": 1.5}},
            ]
        }
    ).build()
    assert [p.frame for p in tl.pieces] == [None, None] and tl.frames == []
    w, h = tl.width, tl.height
    assert (
        f"item 1: blurred sides are for upright clips, and C001 ({w}×{h}) fills the {w}×{h} frame: shown as it is"
        in tl.warnings
    )
    assert any(x.startswith("item 2: bars for a 1.5:1 picture hide nothing") for x in tl.warnings)


def test_a_label_shown_under_bars_moves_inside_the_picture(tmp_path):
    fake = FakeProject(tmp_path)
    fake.add("C001", 30.0, [])
    plan = {
        "items": [{"clip": "C001", "in": 1, "out": 6, "frame": "bars"}, {"clip": "C001", "in": 8, "out": 13}],
        "labels": [
            {"text": "Shibuya", "at": {"item": 1, "offset": 1}, "dur": 2},
            {"text": "Ueno", "at": {"item": 2, "offset": 1}, "dur": 2},
        ],
    }
    tl = fake.builder(plan).build()
    under, plain = tl.overlays
    assert under.clear == pytest.approx(138 / 1080) and plain.clear == 0.0
    from roughcut.overlays import _moved, render_text, resolve_style

    st = resolve_style("place")
    img = render_text("Shibuya", st, 1920, 1080)
    rows = np.where(np.asarray(img.getchannel("A")).max(axis=1) > 128)[0]
    assert rows[-1] > 1080 - 138  # as drawn, its feet are on the bar
    moved = np.where(np.asarray(_moved(img, -138).getchannel("A")).max(axis=1) > 128)[0]
    assert moved[-1] == rows[-1] - 138 and moved[-1] < 1080 - 138  # moved up by the bar: inside the picture


def test_the_bars_leave_the_shape_that_was_asked_for():
    assert frames.bar_height(2.39, 1920, 1080) == 138 and frames.bar_height(16 / 9, 1920, 1080) == 0
    img = frames.overlay_image(FrameCue(Frame("bars"), 0, 30, [1]), 1920, 1080)
    alpha = np.asarray(img.getchannel("A"))
    assert alpha[:138].min() == 255 and alpha[-138:].min() == 255 and alpha[138:-138].max() == 0


def test_the_outline_is_drawn_around_the_picture_and_not_on_it():
    cue = FrameCue(Frame("inset", border=0.01), 0, 30, [1], box=(0.1, 0.1, 0.8, 0.8))
    alpha = np.asarray(frames.overlay_image(cue, 1000, 500).getchannel("A"))
    assert alpha[50:450, 100:900].max() == 0  # the picture itself is clear
    assert alpha[47, 500] == 255 and alpha[452, 500] == 255 and alpha[250, 97] == 255 and alpha[250, 902] == 255
    assert alpha[40, 500] == 0 and alpha[250, 90] == 0


class _Src:
    def __init__(self, fps: str, duration: float):
        self.info = type("Info", (), {"fps": Fraction(fps), "duration": duration})()


def piece(fps: str, duration: float, src_in_f: int, tl_dur: int) -> Piece:
    return Piece(
        item=1, clip="C001", src=_Src(fps, duration), src_in=0.0, src_out=0.0, src_in_f=src_in_f, tl_dur=tl_dur
    )  # type: ignore[arg-type]


def test_spare_footage_is_a_whole_number_of_frames_and_stays_inside_the_file():
    rate = Fraction(30000, 1001)
    # 59.94 on 29.97: two camera frames per timeline frame, a second (29 frames) to spare each side.
    assert frames.blur_span(piece("60000/1001", 20.0, 240, 60), rate) == (240 - 58, 29, 29 + 60 + 29)
    # 10 camera frames in: only 5 timeline frames before it exist.
    assert frames.blur_span(piece("60000/1001", 20.0, 10, 60), rate) == (0, 5, 5 + 60 + 29)
    # The piece ends at the end of the file: nothing after it.
    assert frames.blur_span(piece("30000/1001", 4.0, 60, 60), rate) == (31, 29, 29 + 60)
    # 24 on 29.97 has no whole number of camera frames per timeline frame: the piece alone, exact start.
    assert frames.blur_span(piece("24", 20.0, 48, 60), rate) == (48, 0, 60)


# ---------------------------------------------------------------- real files


def run(ws: Path, *args: str):
    cwd = os.getcwd()
    os.chdir(ws)
    try:
        return CliRunner().invoke(main, list(args), catch_exceptions=False)
    finally:
        os.chdir(cwd)


def make(path: Path, size: str, rate: str, when: str, level: str) -> None:
    """Five seconds of flat grey whose brightness is different on every frame, with a tone."""
    subprocess.run(
        [
            *("ffmpeg", "-y", "-v", "error", "-f", "lavfi", "-i", f"color=gray:s={size}:r={rate}:d=5"),
            *("-f", "lavfi", "-i", "sine=frequency=330:duration=5"),
            *("-vf", f"geq=lum='{level}':cb=128:cr=128"),
            *("-c:v", "libx264", "-preset", "veryfast", "-crf", "12", "-g", "15", "-pix_fmt", "yuv420p"),
            *("-c:a", "aac", "-ac", "2", "-metadata", f"creation_time={when}", str(path)),
        ],
        check=True,
    )
    Path(str(path) + ".words.json").write_text(json.dumps({"words": []}))


def grey(path: Path, n: int, crop: str = "") -> float:
    """The mean brightness of frame `n` (of a part of it: an ffmpeg crop)."""
    vf = f"select=eq(n\\,{n})" + (f",{crop}" if crop else "")
    raw = subprocess.run(
        [
            "ffmpeg",
            "-v",
            "error",
            "-i",
            str(path),
            "-vf",
            vf,
            "-frames:v",
            "1",
            "-f",
            "rawvideo",
            "-pix_fmt",
            "gray",
            "-",
        ],
        check=True,
        capture_output=True,
    ).stdout
    return float(np.frombuffer(raw, dtype=np.uint8).mean())


PLAN = {
    "title": "Frames",
    "items": [
        {"clip": "C001", "in": 1.0, "out": 3.0, "frame": "bars", "why": "wide"},
        {"clip": "C002", "in": 2.0, "out": 4.0, "frame": "blur", "why": "phone"},
        {
            "clip": "C001",
            "in": 3.2,
            "out": 4.4,
            "frame": {"kind": "inset", "scale": 0.5, "border": 0.01},
            "why": "small",
        },
    ],
    "labels": [{"text": "Shibuya", "at": {"item": 1, "offset": 0.3}, "dur": 1.0}],
}


@pytest.fixture(scope="module")
def built(tmp_path_factory):
    if not shutil.which("ffmpeg"):
        pytest.skip("needs ffmpeg")
    footage = tmp_path_factory.mktemp("frames_footage")
    # Wide: brightness climbs slowly. Upright, at twice the timeline's rate: a new level every frame.
    make(footage / "A_wide.mp4", "640x360", "30000/1001", "2026-07-03T10:00:00Z", "70+N/3")
    make(footage / "B_upright.mp4", "270x480", "60000/1001", "2026-07-03T11:00:00Z", "30+mod(N*37,200)")
    ws = tmp_path_factory.mktemp("frames_ws")
    assert run(ws, "init", ".").exit_code == 0
    toml = ws / "roughcut.toml"
    toml.write_text(toml.read_text().replace('transcriber = "auto"', 'transcriber = "sidecar"'))
    for cmd in (("new", "trip", str(footage)), ("ingest", "trip")):
        res = run(ws, *cmd)
        assert res.exit_code == 0, res.output
    root = ws / "projects" / "trip"
    (root / "plan.json").write_text(json.dumps(PLAN))
    res = run(ws, "build", "trip", "--no-reel")
    assert res.exit_code == 0, res.output
    return root, root / "out" / "v1", res.output, footage


def test_blurred_sides_are_a_rendered_clip_that_starts_on_the_right_frame(built):
    root, out, _log, footage = built
    tl = json.loads((out / "timeline.json").read_text())
    el = tl["elements"][1]
    assert el["frame"] == "blur" and el["rendered"].startswith("blur_C002_")
    clip = root / "frames" / el["rendered"]
    doc = read(next(out.glob("*.fcpxml")))
    placed = [p for p in doc["placed"] if p.lane == 0][1]
    asset = doc["assets"][placed.ref]
    assert asset.find("media-rep").get("src").endswith(f"/frames/{el['rendered']}")
    assert asset.get("start") == "0s" and asset.get("hasAudio") == "1"
    frame = doc["frame"]
    head = placed.src_in / frame  # timeline frames of spare footage before the piece
    assert head.denominator == 1 and head == 29  # a second to spare
    probe = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-select_streams",
            "v:0",
            "-count_frames",
            "-show_entries",
            "stream=nb_read_frames,width,height,r_frame_rate",
            "-of",
            "json",
            str(clip),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    stream = json.loads(probe.stdout)["streams"][0]
    assert (stream["width"], stream["height"], stream["r_frame_rate"]) == (
        1920,
        1080,
        "30000/1001",
    )  # the timeline's size and rate
    dur_frames = placed.duration / frame
    assert int(stream["nb_read_frames"]) == head + dur_frames + 29
    # Frame-exact: every timeline frame of the piece is the camera frame the cut says, two camera
    # frames apart. (Each camera frame has its own brightness; a frame early or late is 37 away.)
    first = round(el["src_in"] * 60000 / 1001)
    middle = "crop=300:900:810:90"  # inside the upright picture
    for k in (0, 1, 2, int(dur_frames) - 1):
        want = grey(footage / "B_upright.mp4", first + 2 * k)
        assert grey(clip, int(head) + k, middle) == pytest.approx(want, abs=4), k
    # The sides are a darker blur of the same picture, not black.
    side = grey(clip, int(head), "crop=360:900:60:90")
    centre = grey(clip, int(head), middle)
    assert 8 < side < centre


def test_bars_and_the_outline_are_clips_over_the_footage_with_labels_above_them(built):
    _root, out, _log, _footage = built
    fcp = next(out.glob("*.fcpxml"))
    xml = ET.parse(fcp).getroot()
    over = {c.get("name"): c for c in xml.iter("asset-clip") if c.get("lane") and int(c.get("lane")) > 0}
    assert sorted(over) == ["frame · outline", "frame · widescreen bars", "label · Shibuya"]
    assert over["frame · widescreen bars"].get("lane") == "1" and over["label · Shibuya"].get("lane") == "2"
    doc = read(fcp)
    spine = [p for p in doc["placed"] if p.lane == 0]
    bars = next(p for p in doc["placed"] if p.name == "frame · widescreen bars")
    assert bars.tl_start == spine[0].tl_start and bars.duration == spine[0].duration
    outline = next(p for p in doc["placed"] if p.name == "frame · outline")
    assert outline.tl_start == spine[2].tl_start and outline.duration == spine[2].duration
    # The inset is the clip's own scale; the wide clip under the bars has none.
    clips = [c for c in xml.iter("asset-clip") if c.get("lane") is None]
    assert clips[2].find("adjust-transform").get("scale") == "0.5000 0.5000"
    assert clips[0].find("adjust-transform") is None and clips[1].find("adjust-transform") is None
    assert clips[1].get("name") == "C002 · phone (blurred sides)"


def test_the_preview_shows_all_three(built):
    _root, out, _log, _footage = built
    preview = next(out.glob("*_preview.mp4"))
    tl = json.loads((out / "timeline.json").read_text())
    fps = 30000 / 1001

    def at(el, crop):
        return grey(preview, int((el["at"] + el["dur"] / 2) * fps), crop)

    wide, phone, small = tl["elements"]
    # 960×540 preview. Bars: 69 px of black above a 2.39:1 picture.
    assert (
        at(wide, "crop=960:50:0:5") < 20
        and at(wide, "crop=960:50:0:485") < 20
        and at(wide, "crop=600:200:180:170") > 50
    )
    # Blurred sides: the picture in the middle, and something that is not black beside it.
    assert at(phone, "crop=150:400:405:70") > 25 and at(phone, "crop=150:400:60:70") > 8
    # Small on black: black out to the edge, the picture in the middle, the white outline between.
    assert at(small, "crop=960:100:0:10") < 20 and at(small, "crop=300:150:330:195") > 50
    assert at(small, "crop=400:6:280:128") > 150


def test_the_label_over_the_bars_is_drawn_inside_the_picture(built):
    root, _out, _log, _footage = built
    from PIL import Image

    (png,) = (root / "labels").glob("label_shibuya_*.png")
    rows = np.where(np.asarray(Image.open(png).getchannel("A")).max(axis=1) > 128)[0]
    assert rows[-1] < 1080 - 138 and rows[0] > 1080 // 2


def test_the_report_says_what_each_one_is_in_resolve(built):
    _root, out, _log, _footage = built
    report = (out / "report.md").read_text()
    assert "## Frame treatments" in report
    assert "- item 1 (C001): widescreen bars (2.39:1). In Resolve: the bars are a clip on V2" in report
    assert "- item 2 (C002): blurred sides. In Resolve: rendered as a new clip (`frames/blur_C002_" in report
    assert "portrait clips in a landscape timeline" not in report  # the upright clip fills the frame now
    assert "- item 3 (C001): small on black (50%), outlined. In Resolve: the clip's Zoom is 0.50" in report


def test_a_second_build_reuses_the_rendered_files(built):
    root, _out, _log, _footage = built
    before = {p.name: p.stat().st_mtime_ns for p in (root / "frames").iterdir()}
    assert len(before) == 3 and not [n for n in before if ".part" in n]
    res = run(root.parent.parent, "build", "trip", "--no-reel", "--no-preview")
    assert res.exit_code == 0, res.output
    assert {p.name: p.stat().st_mtime_ns for p in (root / "frames").iterdir()} == before
