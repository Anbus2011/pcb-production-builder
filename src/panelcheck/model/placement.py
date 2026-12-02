"""Pick-and-place data: parts with board-coordinate centroids (mm, Y-up, Altium origin)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from panelcheck.model.geometry import Transform2D, point_in_polygon
from panelcheck.model.layers import Side


@dataclass(frozen=True)
class Part:
    designator: str
    comment: str
    side: Side  # TOP or BOTTOM
    footprint: str
    x: float  # mm, board coordinates; bottom-side X is as seen from the top (verified, MC60A_HV)
    y: float
    rotation: float  # degrees CCW, [0, 360)
    description: str = ""

    def describe(self) -> str:
        bits = [self.designator, self.comment, self.footprint, self.side.value, f"{self.rotation:g}°"]
        return "  ".join(b for b in bits if b)


@dataclass
class PnPFile:
    path: Path
    parts: list[Part]
    coord_set: str  # the column set the centroids came from: "Center", "Mid", "Ref" or "Pad"
    coord_sets: list[str]  # every complete X/Y column set in the file
    source_unit: str  # "mm", "mil", "in" or "mixed"
    header_line: int  # 1-based line number of the column header row
    info: dict[str, str] = field(default_factory=dict)  # "Key: value" lines from the preamble
    warnings: list[str] = field(default_factory=list)

    def count(self, side: Side) -> int:
        return sum(1 for p in self.parts if p.side is side)


Point = tuple[float, float]
Polygon = tuple[Point, ...]


@dataclass(frozen=True)
class Footprint:
    """A part's footprint geometry (from ODB++), in board or panel mm."""

    package: str
    side: Side
    outline: tuple[Polygon, ...]  # body contour, or the pads' bounding box (see outline_is_body)
    outline_is_body: bool
    pads: tuple[Polygon, ...]
    pin1: Point | None  # center of pin 1's pad

    def transformed(self, t: Transform2D) -> Footprint:
        def poly(p: Polygon) -> Polygon:
            return tuple(t.apply(x, y) for x, y in p)

        return Footprint(
            package=self.package,
            side=self.side,
            outline=tuple(poly(p) for p in self.outline),
            outline_is_body=self.outline_is_body,
            pads=tuple(poly(p) for p in self.pads),
            pin1=t.apply(*self.pin1) if self.pin1 is not None else None,
        )


@dataclass(frozen=True)
class PlacedPart:
    """One part of one board instance, in panel coordinates."""

    part: Part
    instance: int
    x: float
    y: float
    rotation: float
    footprint: Footprint | None = None


def parts_with_paste(
    parts: Iterable[Part],
    paste_points: Iterable[Point],
    side: Side = Side.TOP,
    footprints: Mapping[str, Footprint] | None = None,
) -> set[str]:
    """Designators of the ``side`` parts that have solder paste: the SMT parts an AOI inspects.

    ``paste_points`` are the centres of that side's paste apertures, in the parts' coordinates.
    Each aperture goes to one part:

    - the part whose footprint pad (``footprints``, from ODB++) contains it; otherwise
    - the nearest centroid among the parts without a footprint.

    The second rule is a heuristic for when there is no ODB++. It adds a part that has no paste when
    its centroid is nearer to a neighbour's pad than the neighbour's own centroid is. Checked on
    MC60A_HV: for V8 it gives exactly the 81 parts taught on the machine; for V8E it gives the
    footprint rule's 83 parts plus the heatsink H1, whose centroid is 0.5 mm from one of C33's pads.
    """
    footprints = footprints or {}
    mine = [p for p in parts if p.side is side]
    boxed: list[tuple[Part, Polygon, tuple[float, float, float, float]]] = []
    loose: list[Part] = []
    for p in mine:
        fp = footprints.get(p.designator)
        if fp is None or fp.side is not p.side or not fp.pads:
            loose.append(p)
            continue
        for pad in fp.pads:
            xs, ys = [q[0] for q in pad], [q[1] for q in pad]
            boxed.append((p, pad, (min(xs), min(ys), max(xs), max(ys))))
    found: set[str] = set()
    for x, y in paste_points:
        owner = next(
            (
                p
                for p, pad, (x0, y0, x1, y1) in boxed
                if x0 <= x <= x1 and y0 <= y <= y1 and point_in_polygon(x, y, pad)
            ),
            None,
        )
        if owner is None and loose:
            owner = min(loose, key=lambda p: (p.x - x) ** 2 + (p.y - y) ** 2)
        if owner is not None:
            found.add(owner.designator)
    return found


def place(
    parts: list[Part], instances: list[Transform2D], footprints: dict[str, Footprint] | None = None
) -> list[PlacedPart]:
    footprints = footprints or {}
    out = []
    for n, t in enumerate(instances):
        for p in parts:
            x, y = t.apply(p.x, p.y)
            fp = footprints.get(p.designator)
            fp = fp.transformed(t) if fp is not None and fp.side is p.side else None
            out.append(PlacedPart(p, n, x, y, t.rotate_angle(p.rotation), fp))
    return out
