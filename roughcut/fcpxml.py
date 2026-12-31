"""FCPXML 1.9 writer (imports into DaVinci Resolve, free or Studio, via File > Import > Timeline).

Written by hand rather than through a generic adapter so we control exactly
what Resolve receives:
- each source's own frame rate and embedded start timecode (Resolve links media
  by timecode, so a wrong asset start shifts every cut);
- punch-ins as clip scale, mute/gain as clip volume;
- REVIEW/notes as clip markers (Final Cut shows them; Resolve 21 drops them, so report.md
  lists them too: see docs/resolve-compatibility.md);
- labels (ProRes 4444 with alpha) as connected clips on V2, music on its own audio lane;
- black beats as gaps.

Times are exact rationals. Every spine offset/duration sits on the timeline
frame grid, and every clip start on its own source frame grid.
"""

from __future__ import annotations

import os
import re
import xml.etree.ElementTree as ET
from fractions import Fraction
from pathlib import Path
from typing import Any

from .build import Black, MarkerCue, Piece, Timeline, mic_in
from .media import MediaInfo, probe
from .timebase import fcp_time, frames_to_seconds, is_drop_timecode

STANDARD_FORMAT_NAMES = {
    (1920, 1080): "1080p",
    (3840, 2160): "2160p",
    (1280, 720): "720p",
}


def _format_name(w: int, h: int, rate: Fraction) -> str | None:
    base = STANDARD_FORMAT_NAMES.get((w, h))
    if not base:
        return None
    code = {
        Fraction(24000, 1001): "2398",
        Fraction(24): "24",
        Fraction(25): "25",
        Fraction(30000, 1001): "2997",
        Fraction(30): "30",
        Fraction(50): "50",
        Fraction(60000, 1001): "5994",
        Fraction(60): "60",
    }.get(rate)
    return f"FFVideoFormat{base}{code}" if code else None


# What XML 1.0 has no way to write, not even escaped: control characters, half surrogate pairs.
_NOT_XML = re.compile("[^\t\n\r\x20-\ud7ff\ue000-\ufffd\U00010000-\U0010ffff]")


class _Resources:
    def __init__(self, root: ET.Element):
        self.el = ET.SubElement(root, "resources")
        self.formats: dict[tuple[Any, ...], str] = {}
        self.assets: dict[str, str] = {}
        self._n = 0

    def _id(self) -> str:
        self._n += 1
        return f"r{self._n}"

    def format(self, w: int, h: int, rate: Fraction) -> str:
        key = (w, h, rate)
        if key not in self.formats:
            fid = self._id()
            attrs = {"id": fid}
            name = _format_name(w, h, rate)
            if name:
                attrs["name"] = name
            attrs.update(frameDuration=fcp_time(1 / rate), width=str(w), height=str(h))
            # formats must come before assets that reference them
            self.el.insert(len(self.formats), ET.Element("format", attrs))
            self.formats[key] = fid
        return self.formats[key]

    def video_asset(self, path: str, name: str, info: MediaInfo) -> str:
        if path in self.assets:
            return self.assets[path]
        rate = info.fps
        fmt = self.format(info.width or 1920, info.height or 1080, rate)
        aid = self._id()
        frames = int(round(info.duration * float(rate)))
        attrs = {
            "id": aid,
            "name": name,
            "start": fcp_time(info.tc_seconds),
            "duration": fcp_time(frames_to_seconds(frames, rate)),
            "hasVideo": "1",
            "format": fmt,
            "videoSources": "1",
        }
        if info.has_audio:
            attrs.update(
                hasAudio="1",
                audioSources="1",
                audioChannels=str(info.audio_channels or 2),
                audioRate=str(info.audio_rate or 48000),
            )
        asset = ET.SubElement(self.el, "asset", attrs)
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": Path(path).resolve().as_uri()})
        self.assets[path] = aid
        return aid

    def overlay_asset(self, path: Path, rate: Fraction, w: int, h: int, frames: int) -> str:
        key = str(path)
        if key in self.assets:
            return self.assets[key]
        fmt = self.format(w, h, rate)
        aid = self._id()
        asset = ET.SubElement(
            self.el,
            "asset",
            {
                "id": aid,
                "name": path.name,
                "start": "0s",
                "duration": fcp_time(frames_to_seconds(frames, rate)),
                "hasVideo": "1",
                "format": fmt,
                "videoSources": "1",
            },
        )
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": path.resolve().as_uri()})
        self.assets[key] = aid
        return aid

    def rendered_asset(self, path: Path, rate: Fraction, w: int, h: int, has_audio: bool) -> str:
        """A clip RoughCut rendered (a frame treatment): the timeline's size and rate, no timecode."""
        key = str(path)
        if key in self.assets:
            return self.assets[key]
        fmt = self.format(w, h, rate)
        aid = self._id()
        info = probe(path)
        attrs = {
            "id": aid,
            "name": path.name,
            "start": "0s",
            "duration": fcp_time(frames_to_seconds(int(round(info.duration * float(rate))), rate)),
            "hasVideo": "1",
            "format": fmt,
            "videoSources": "1",
        }
        if has_audio:
            attrs.update(hasAudio="1", audioSources="1", audioChannels="2", audioRate="48000")
        asset = ET.SubElement(self.el, "asset", attrs)
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": path.resolve().as_uri()})
        self.assets[key] = aid
        return aid

    def audio_asset(self, path: Path, info: MediaInfo) -> str:
        key = str(path)
        if key in self.assets:
            return self.assets[key]
        aid = self._id()
        asset = ET.SubElement(
            self.el,
            "asset",
            {
                "id": aid,
                "name": path.name,
                "start": "0s",
                "duration": fcp_time(Fraction(round(info.duration * 48000), 48000)),
                "hasAudio": "1",
                "audioSources": "1",
                "audioChannels": str(info.audio_channels or 2),
                "audioRate": str(info.audio_rate or 48000),
            },
        )
        ET.SubElement(asset, "media-rep", {"kind": "original-media", "src": path.resolve().as_uri()})
        self.assets[key] = aid
        return aid


def _clip_name(pc: Piece) -> str:
    why = pc.why.strip()
    if len(why) > 60:
        why = why[:59] + "…"
    return f"{pc.clip} · {why}" if why else pc.clip


def write(tl: Timeline, path: Path, event_name: str = "RoughCut") -> Path:
    rate = tl.rate
    fd = 1 / rate
    root = ET.Element("fcpxml", {"version": "1.9"})
    res = _Resources(root)
    seq_fmt = res.format(tl.width, tl.height, rate)

    library = ET.SubElement(root, "library")
    event = ET.SubElement(library, "event", {"name": event_name})
    project = ET.SubElement(event, "project", {"name": tl.title})
    seq = ET.SubElement(
        project,
        "sequence",
        {
            "format": seq_fmt,
            "duration": fcp_time(tl.total_frames * fd),
            "tcStart": "0s",
            "tcFormat": "NDF",
            "audioLayout": "stereo",
            "audioRate": "48k",
        },
    )
    spine = ET.SubElement(seq, "spine")

    # Which spine element hosts each connected item / marker: the one under its first frame.
    def host_index(frame: int) -> int:
        for k, el in enumerate(tl.elements):
            if el.tl_start <= frame < el.tl_start + el.tl_dur:
                return k
        return len(tl.elements) - 1

    # Give overlapping labels separate lanes so nothing lands on top of another clip.
    # Bars and outlines go first, so they take the lowest lane and a label is drawn over them.
    lanes: dict[int, int] = {}
    lane_end: list[int] = []
    on_top: list[Any] = [*sorted(tl.frames, key=lambda o: o.tl_start), *sorted(tl.overlays, key=lambda o: o.tl_start)]
    for ov in on_top:
        for li, end in enumerate(lane_end):
            if end <= ov.tl_start:
                lane_end[li] = ov.tl_start + ov.tl_dur
                lanes[id(ov)] = li + 1
                break
        else:
            lane_end.append(ov.tl_start + ov.tl_dur)
            lanes[id(ov)] = len(lane_end)

    connected: dict[int, list[tuple[str, Any]]] = {}
    for fc in tl.frames:
        if fc.file is not None:
            connected.setdefault(host_index(fc.tl_start), []).append(("frame", fc))
    for ov in tl.overlays:
        if ov.file is not None:
            connected.setdefault(host_index(ov.tl_start), []).append(("overlay", ov))
    for mu in tl.music:
        connected.setdefault(host_index(mu.tl_start), []).append(("music", mu))
    for vc in tl.voice:
        # Only a recording of the user's is ever written: `file` is never the preview's scratch voice.
        if vc.file is not None and vc.info is not None:
            connected.setdefault(host_index(vc.tl_start), []).append(("voice", vc))
    markers: dict[int, list[MarkerCue]] = {}
    for mk in tl.markers:
        markers.setdefault(host_index(mk.tl_frame), []).append(mk)

    for k, el in enumerate(tl.elements):
        offset = el.tl_start * fd
        duration = el.tl_dur * fd
        if isinstance(el, Piece) and el.rendered is not None:
            # A rendered frame treatment stands in for the camera file: the timeline's own size and
            # rate, and no timecode, so its times are counted from its first frame.
            info = el.src.info
            aid = res.rendered_asset(el.rendered, rate, tl.width, tl.height, info.has_audio)
            local0 = el.rendered_in * fd
            node = ET.SubElement(
                spine,
                "asset-clip",
                {
                    "ref": aid,
                    "offset": fcp_time(offset),
                    "name": f"{_clip_name(el)} (blurred sides)",
                    "start": fcp_time(local0),
                    "duration": fcp_time(duration),
                    "format": seq_fmt,
                    "tcFormat": "NDF",
                },
            )
            heard = -96.0 if el.mic is not None else el.volume_db  # with a separate mic the clip's own sound is off
            if heard is not None and info.has_audio:
                ET.SubElement(node, "adjust-volume", {"amount": f"{max(-96.0, heard):.1f}dB"})
        elif isinstance(el, Piece):
            info = el.src.info
            aid = res.video_asset(el.src.path, el.src.filename, info)
            local0 = info.tc_seconds + frames_to_seconds(el.src_in_f, info.fps)
            node = ET.SubElement(
                spine,
                "asset-clip",
                {
                    "ref": aid,
                    "offset": fcp_time(offset),
                    "name": _clip_name(el),
                    "start": fcp_time(local0),
                    "duration": fcp_time(duration),
                    "format": res.formats[(info.width or 1920, info.height or 1080, info.fps)],
                    "tcFormat": "DF" if info.timecode and is_drop_timecode(info.timecode, info.fps) else "NDF",
                },
            )
            if el.scale and abs(el.scale - 1.0) > 1e-4:
                ET.SubElement(node, "adjust-transform", {"scale": f"{el.scale:.4f} {el.scale:.4f}"})
            heard = -96.0 if el.mic is not None else el.volume_db  # with a separate mic the clip's own sound is off
            if heard is not None and info.has_audio:
                ET.SubElement(node, "adjust-volume", {"amount": f"{max(-96.0, heard):.1f}dB"})
        else:
            assert isinstance(el, Black)
            local0 = Fraction(0)
            node = ET.SubElement(
                spine,
                "gap",
                {
                    "name": f"card · {el.card[:60]}" if el.card else (f"black · {el.why}" if el.why else "black"),
                    "offset": fcp_time(offset),
                    "start": "0s",
                    "duration": fcp_time(duration),
                },
            )

        # Connected clips first (DTD order: anchor items before markers).
        if isinstance(el, Piece) and el.mic is not None:
            # The mic's recording of this piece: an audio-only clip under it on a track of its own,
            # written the way the voiceover is. The camera clip above stays, muted, so going back to
            # its sound in Resolve is one volume and one delete.
            mnode = ET.SubElement(
                node,
                "asset-clip",
                {
                    "ref": res.audio_asset(el.mic.file, el.mic.info),
                    "lane": "-3",
                    "offset": fcp_time(local0),
                    "name": f"mic · {el.clip} · {el.mic.file.stem[:40]}",
                    "start": fcp_time(mic_in(el, rate)),
                    "duration": fcp_time(duration),
                    "audioRole": "dialogue",
                },
            )
            if el.volume_db is not None and abs(el.volume_db) > 0.05:
                ET.SubElement(mnode, "adjust-volume", {"amount": f"{max(-96.0, el.volume_db):.1f}dB"})
        for kind, cue in connected.get(k, []):
            local = local0 + (cue.tl_start - el.tl_start) * fd
            if kind in ("overlay", "frame"):
                oid = res.overlay_asset(cue.file, rate, tl.width, tl.height, cue.tl_dur)
                shown = " / ".join(cue.text.split("\n"))[:40]
                ET.SubElement(
                    node,
                    "asset-clip",
                    {
                        "ref": oid,
                        "lane": str(lanes.get(id(cue), 1)),
                        "offset": fcp_time(local),
                        "name": f"{kind if kind == 'frame' else 'label'} · {shown}",
                        "start": "0s",
                        "duration": fcp_time(cue.tl_dur * fd),
                        "format": seq_fmt,
                    },
                )
            elif kind == "voice":
                vid = res.audio_asset(cue.file, cue.info)
                file_in = Fraction(round(cue.file_in * float(rate)), 1) * fd
                vnode = ET.SubElement(
                    node,
                    "asset-clip",
                    {
                        "ref": vid,
                        "lane": "-2",
                        "offset": fcp_time(local),
                        "name": f"voiceover · line {cue.line}",
                        "start": fcp_time(file_in),
                        "duration": fcp_time(cue.tl_dur * fd),
                        "audioRole": "dialogue",
                    },
                )
                if abs(cue.gain_db) > 0.05:
                    ET.SubElement(vnode, "adjust-volume", {"amount": f"{cue.gain_db:.1f}dB"})
            else:
                mid = res.audio_asset(cue.file, cue.info)
                file_in = Fraction(round(cue.file_in * float(rate)), 1) * fd
                mnode = ET.SubElement(
                    node,
                    "asset-clip",
                    {
                        "ref": mid,
                        "lane": "-1",
                        "offset": fcp_time(local),
                        "name": f"music · {cue.file.stem[:40]}",
                        "start": fcp_time(file_in),
                        "duration": fcp_time(cue.tl_dur * fd),
                        "audioRole": "music",
                    },
                )
                ET.SubElement(mnode, "adjust-volume", {"amount": f"{cue.gain_db:.1f}dB"})
        for mk in markers.get(k, []):
            local = local0 + (mk.tl_frame - el.tl_start) * fd
            ET.SubElement(node, "marker", {"start": fcp_time(local), "duration": fcp_time(fd), "value": mk.note[:250]})

    for xml in root.iter():
        for key, value in xml.attrib.items():
            xml.set(key, _NOT_XML.sub("", value))
    ET.indent(root, space="  ")
    body = ET.tostring(root, encoding="unicode")
    tmp = path.with_name(f".{path.name}.{os.getpid()}.part")
    try:
        tmp.write_text('<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE fcpxml>\n' + body + "\n", encoding="utf-8")
        verify(tmp, tl)
        tmp.replace(path)
    finally:
        tmp.unlink(missing_ok=True)
    return path


class FCPXMLCheckError(RuntimeError):
    pass


def verify(path: Path, tl: Timeline) -> None:
    """Self-check the written file: contiguous spine, frame-aligned times, every ref resolves."""
    tree = ET.parse(path)
    root = tree.getroot()
    ids = {e.get("id") for e in root.iter() if e.get("id")}
    fd = 1 / tl.rate
    pos = Fraction(0)
    problems = []
    spine = root.find("./library/event/project/sequence/spine")
    if spine is None:
        raise FCPXMLCheckError("no spine written")
    for el in spine:
        off = _t(el.get("offset"))
        dur = _t(el.get("duration"))
        if off != pos:
            problems.append(f"{el.get('name')}: offset {off} != expected {pos}")
        if dur <= 0 or (dur / fd).denominator != 1 or (off / fd).denominator != 1:
            problems.append(f"{el.get('name')}: offset/duration not on the timeline frame grid")
        if el.get("ref") and el.get("ref") not in ids:
            problems.append(f"{el.get('name')}: dangling ref {el.get('ref')}")
        for child in el:
            if child.get("ref") and child.get("ref") not in ids:
                problems.append(f"{child.get('name')}: dangling ref")
        pos = off + dur
    seq = root.find("./library/event/project/sequence")
    total = _t(seq.get("duration") if seq is not None else None)
    if pos != total:
        problems.append(f"spine ends at {pos} but sequence duration is {total}")
    if problems:
        raise FCPXMLCheckError("FCPXML self-check failed:\n  " + "\n  ".join(problems[:20]))


def _t(s: str | None) -> Fraction:
    if not s:
        return Fraction(0)
    s = s.rstrip("s")
    return Fraction(s)
