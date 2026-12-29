"""A small, independent FCPXML reader that follows Apple's rules, used to check what we write:

- spine items are placed by `offset`/`duration` on the sequence timeline;
- an asset-clip's media time is `start`; its source position = start - asset.start;
- an anchored item's `offset` is in its parent's media time (parent.start + local position).
"""

from __future__ import annotations

import xml.etree.ElementTree as ET
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path


def t(v: str | None) -> Fraction:
    return Fraction(v.rstrip("s")) if v else Fraction(0)


@dataclass
class Placed:
    name: str
    ref: str | None
    lane: int
    tl_start: Fraction
    duration: Fraction
    src_in: Fraction  # seconds from the start of the media file
    scale: float = 1.0
    volume: str | None = None


def read(path: Path):
    root = ET.parse(path).getroot()
    assets = {a.get("id"): a for a in root.iter("asset")}
    formats = {f.get("id"): f for f in root.iter("format")}
    seq = root.find("./library/event/project/sequence")
    spine = seq.find("spine")
    placed: list[Placed] = []
    markers: list[tuple[Fraction, str]] = []
    for el in spine:
        off, dur = t(el.get("offset")), t(el.get("duration"))
        start = t(el.get("start"))
        ref = el.get("ref")
        asset_start = t(assets[ref].get("start")) if ref else Fraction(0)
        tr = el.find("adjust-transform")
        vol = el.find("adjust-volume")
        placed.append(
            Placed(
                el.get("name"),
                ref,
                0,
                off,
                dur,
                start - asset_start,
                float(tr.get("scale").split()[0]) if tr is not None else 1.0,
                vol.get("amount") if vol is not None else None,
            )
        )
        for child in el:
            if child.tag == "asset-clip":
                c_off = t(child.get("offset"))
                cref = child.get("ref")
                placed.append(
                    Placed(
                        child.get("name"),
                        cref,
                        int(child.get("lane")),
                        off + (c_off - start),
                        t(child.get("duration")),
                        t(child.get("start")) - t(assets[cref].get("start")),
                    )
                )
            elif child.tag == "marker":
                markers.append((off + (t(child.get("start")) - start), child.get("value")))
    return {
        "sequence_duration": t(seq.get("duration")),
        "frame": t(formats[seq.get("format")].get("frameDuration")),
        "placed": placed,
        "markers": markers,
        "assets": assets,
    }
