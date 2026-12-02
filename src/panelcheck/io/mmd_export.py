"""Mirtec MV-2HTL part list (.mmd) export, for the machine's ATT teaching.

The layout is the one the machine's MMD Conversion Wizard writes, and the ATT loader reads:

- ASCII, CRLF, INI-like: ``[Part Info]``, ``Coordinate Transform=NO``, ``Part Count=N``.
- One row per part: ``#`` + 8-digit row number from 1, ``=``, then 7 tab-separated fields:
  X, Y, direction, part name, reference, feeder, header. Feeder and header are left empty.
- X and Y in micrometres, rounded to 0.1 µm, no trailing zeros. The machine uses them as written,
  in the job's own coordinates (X right, Y up), so they must already hold the panel position and
  the job's offset: ``machine µm = panel mm × 1000 + (Left, Top)``.

Verified: with one board and no offsets, the output equals a wizard-made file byte for byte (81
rows), and the machine placed that file's parts with a shift only.

Carried over from the wizard's file without knowing what the machine does with it:

- Direction is the Altium rotation, degrees counter-clockwise, as in the pick-and-place file (plus
  the board's rotation in the panel). How the machine uses its Angle when a part is taught is not
  known; every taught window in the sample job has angle 0.
- The part name is ``Comment_Footprint`` with spaces removed, the naming used for the wizard's
  input (C19's ``0.1uF 100V`` went in as ``0.1uF100V_0603``). Whether the machine accepts a space in
  a part name, and whether a name equal to a library part's name links to that part, is not known.
- ``Coordinate Transform=NO``: copied; its meaning is not known.
- Top side only. The bottom side needs mirrored coordinates that haven't been worked out.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from panelcheck.model.layers import Side
from panelcheck.model.placement import PlacedPart

_NEWLINE = "\r\n"
_DESIGNATOR_RX = re.compile(r"^(\D*)(\d*)")


def reference(designator: str, instance: int) -> str:
    """The row's reference: the designator on the first board, ``D3_2`` on the second, and so on."""
    return designator if instance == 0 else f"{designator}_{instance + 1}"


def part_name(comment: str, footprint: str) -> str:
    """``Comment_Footprint`` with white space removed (``0.1uF 100V`` + ``0603`` -> ``0.1uF100V_0603``)."""
    return "_".join(s for s in ("".join(comment.split()), "".join(footprint.split())) if s)


def _number(value: float, decimals: int) -> str:
    s = f"{value:.{decimals}f}".rstrip("0").rstrip(".")
    return "0" if s in ("-0", "") else s


def _sort_key(p: PlacedPart) -> tuple[int, str, int, str]:
    m = _DESIGNATOR_RX.match(p.part.designator)
    return p.instance, m.group(1), int(m.group(2) or -1), p.part.designator


def mmd_text(placed: Iterable[PlacedPart], left_um: float = 0.0, top_um: float = 0.0) -> str:
    """The .mmd text for the top-side parts in ``placed`` (panel mm, from ``place()``).

    ``left_um``, ``top_um`` is the job's offset: the panel's lower-left corner in machine
    coordinates. Bottom-side parts are left out. Pass only the parts to inspect; select the ones with
    paste pads with ``parts_with_paste`` before placing. Rows are board by board, each in designator
    order. The text has CRLF line ends: write it as bytes, ``text.encode("ascii")``.

    Raises ``ValueError`` for a name the file can't hold (a tab, a line break or a non-ASCII
    character) and for a reference that occurs twice.
    """
    rows = sorted((p for p in placed if p.part.side is Side.TOP), key=_sort_key)
    lines = ["[Part Info]", "Coordinate Transform=NO", f"Part Count={len(rows)}"]
    seen: set[str] = set()
    for n, p in enumerate(rows, start=1):
        ref = reference(p.part.designator, p.instance)
        name = part_name(p.part.comment, p.part.footprint)
        for what, value in (("reference", ref), ("part name", name)):
            if not value.isascii() or any(c in value for c in "\t\r\n"):
                raise ValueError(f"{p.part.designator}: the {what} {value!r} can't go in a .mmd file.")
        if ref in seen:
            raise ValueError(f"Reference {ref} occurs twice.")
        seen.add(ref)
        fields = (
            _number(p.x * 1000.0 + left_um, 1),
            _number(p.y * 1000.0 + top_um, 1),
            _number(p.rotation, 3),
            name,
            ref,
            "",  # feeder
            "",  # header
        )
        lines.append(f"#{n:08d}=" + "\t".join(fields))
    return _NEWLINE.join(lines) + _NEWLINE
