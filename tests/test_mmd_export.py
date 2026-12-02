"""Mirtec .mmd export, and the paste-pad selection that feeds it."""

import re
import zipfile

import pytest

from conftest import MC60A, MIRTEC, PANEL, PANEL_ODB, TESTDATA, needs_mirtec, needs_testdata
from panelcheck.io.gerber_loader import SourceFile, load_layer
from panelcheck.io.mmd_export import mmd_text
from panelcheck.io.odb_panel import load_panel
from panelcheck.io.pnp_altium import parse_pnp
from panelcheck.model.geometry import Transform2D
from panelcheck.model.layers import Side
from panelcheck.model.placement import Footprint, Part, PlacedPart, parts_with_paste, place
from panelcheck.model.snap import targets_from_layer

# Reference doc 5.1: the Altium origin from the board house's board origin (the outline's lower-left).
ORIGIN_SHIFT = (3.683, 3.302)
# Reference doc 5: the panel's lower-left corner in machine µm, fitted over the 162 taught windows.
# (The job's settings.dat has Left, Top = 66794, 5524; the reference doc's prediction uses the fit.)
FITTED_LEFT_TOP = (66817.0, 5303.0)


def part(des, x, y, rot=0.0, side=Side.TOP, comment="10K", footprint="0603"):
    return Part(des, comment, side, footprint, x, y, rot)


def rows(text):
    """(x, y, direction, part name, reference) per row of a .mmd text."""
    out = []
    for line in text.splitlines():
        if line.startswith("#"):
            f = line.split("=", 1)[1].split("\t")
            out.append((float(f[0]), float(f[1]), f[2], f[3], f[4]))
    return out


# ---- layout --------------------------------------------------------------------------------------


def test_layout_numbers_and_line_ends():
    placed = place([part("R1", 35.8775, 17.018), part("D5", 29.845, -0.254, 270.0)], [Transform2D()])
    assert mmd_text(placed) == (
        "[Part Info]\r\n"
        "Coordinate Transform=NO\r\n"
        "Part Count=2\r\n"
        "#00000001=29845\t-254\t270\t10K_0603\tD5\t\t\r\n"
        "#00000002=35877.5\t17018\t0\t10K_0603\tR1\t\t\r\n"
    )


def test_offsets_are_added_in_micrometres_and_rounded_to_a_tenth():
    (row,) = rows(mmd_text(place([part("R1", 1.23456, -0.00004)], [Transform2D(5, 5)]), 66817, 5303))
    assert row[:2] == pytest.approx((66817 + 6234.6, 5303 + 5000.0), abs=1e-6)
    text = mmd_text(place([part("R1", 0.0, -0.00004)], [Transform2D()]))
    assert "=0\t0\t0\t" in text  # no "-0"


def test_designator_order_board_by_board_with_suffix():
    parts = [part(d, 0, 0) for d in ("R10", "CN3", "Q1B", "R2", "C15", "Q1", "C2")]
    refs = [
        r[4] for r in rows(mmd_text(place(parts, [Transform2D(), Transform2D(50, 0), Transform2D(100, 0)])))
    ]
    one = ["C2", "C15", "CN3", "Q1", "Q1B", "R2", "R10"]
    assert refs == one + [f"{d}_2" for d in one] + [f"{d}_3" for d in one]


def test_top_side_only():
    placed = place([part("R1", 1, 1), part("R2", 2, 2, side=Side.BOTTOM)], [Transform2D()])
    text = mmd_text(placed)
    assert "Part Count=1" in text and "R2" not in text


def test_direction_is_the_altium_rotation_plus_the_board_rotation():
    placed = place([part("R1", 1, 0, 270.0), part("R2", 0, 0, 22.5)], [Transform2D(), Transform2D(0, 0, 180)])
    assert [(r[4], r[2]) for r in rows(mmd_text(placed))] == [
        ("R1", "270"), ("R2", "22.5"), ("R1_2", "90"), ("R2_2", "202.5")]  # fmt: skip


def test_part_name_passes_through_and_copes_with_an_empty_field():
    parts = [
        part("U7", 0, 0, comment="MCP9700AT-E/TT", footprint="SOT-23-TT3_N"),
        part("U8", 0, 0, comment=""),
        part("U9", 0, 0, comment="0.1uF 100V"),  # spaces go, as in the list made for the wizard
    ]
    names = [r[3] for r in rows(mmd_text(place(parts, [Transform2D()])))]
    assert names == ["MCP9700AT-E/TT_SOT-23-TT3_N", "0603", "0.1uF100V_0603"]


def test_names_the_file_cannot_hold_are_refused():
    for bad in (part("R1", 0, 0, comment="1µF"), part("R1\tx", 0, 0)):
        with pytest.raises(ValueError, match="R1"):
            mmd_text(place([bad], [Transform2D()]))
    twice = [PlacedPart(part("R1", 0, 0), 0, 0, 0, 0), PlacedPart(part("R1", 0, 0), 0, 1, 1, 0)]
    with pytest.raises(ValueError, match="twice"):
        mmd_text(twice)


# ---- paste-pad selection -------------------------------------------------------------------------


def square(cx, cy, h=0.4):
    return ((cx - h, cy - h), (cx + h, cy - h), (cx + h, cy + h), (cx - h, cy + h))


def test_paste_goes_to_the_nearest_centroid_without_footprints():
    parts = [part("R1", 0, 0), part("J1", 10, 0), part("R9", 0, 0.5, side=Side.BOTTOM)]
    paste = [(-0.8, 0), (0.8, 0)]
    assert parts_with_paste(parts, paste) == {"R1"}
    assert parts_with_paste(parts, paste, side=Side.BOTTOM) == {"R9"}
    assert parts_with_paste(parts, []) == set()


def test_paste_goes_to_the_footprint_pad_that_contains_it():
    # J1 is a through-hole part whose centroid is the nearest to R1's left pad.
    parts = [part("R1", 0, 0), part("J1", -1.0, 0)]
    paste = [(-0.8, 0), (0.8, 0)]
    assert parts_with_paste(parts, paste) == {"R1", "J1"}  # the heuristic's known weakness
    fps = {
        "R1": Footprint("0603", Side.TOP, (), False, (square(-0.8, 0), square(0.8, 0)), None),
        "J1": Footprint("HDR", Side.TOP, (), False, (square(-1.0, 2.0),), None),
    }
    assert parts_with_paste(parts, paste, footprints=fps) == {"R1"}
    # Paste on no known pad goes to the nearest part that has no footprint.
    parts.append(part("X1", 5, 5))
    assert parts_with_paste(parts, [*paste, (5.5, 5)], footprints=fps) == {"R1", "X1"}


# ---- DK's real files -----------------------------------------------------------------------------


def paste_points(data: bytes, name: str):
    layer = load_layer(SourceFile(name, data))
    assert layer.kind.side is Side.TOP and layer.parsed is not None
    return [(t.x, t.y) for t in targets_from_layer(layer)]


def v8_inspected_parts():
    """The V8 pick-and-place parts that have top paste on the V8D board the panel was made from."""
    pnp = parse_pnp(MIRTEC / "Pick Place for MC60A_HV_V8.csv")
    assert pnp.warnings == []
    with zipfile.ZipFile(PANEL / "YG" / "2267606a_y512.zip") as z:
        (gtp,) = [n for n in z.namelist() if n.upper().endswith(".GTP")]
        paste = paste_points(z.read(gtp), gtp)
    keep = parts_with_paste(pnp.parts, paste)
    return pnp, [p for p in pnp.parts if p.designator in keep]


@needs_mirtec
def test_one_board_no_offsets_equals_the_wizards_file_byte_for_byte():
    pnp, parts = v8_inspected_parts()
    assert pnp.count(Side.TOP) == 100 and len(parts) == 81
    left_out = sorted(p.designator for p in pnp.parts if p.side is Side.TOP and p not in parts)
    assert left_out == sorted(
        ["C7", "C12", "C38", "C39", "CN1", "CN1A", "CN4", "CN5", "CN6", "CN7"]
        + [f"M{n}" for n in range(1, 10)]
    )
    text = mmd_text(place(parts, [Transform2D()]), 0, 0)
    assert text.encode("ascii") == (MIRTEC / "MC60A_top.mmd").read_bytes()


def panel_text():
    _, parts = v8_inspected_parts()
    instances = [t.pre_translate(*ORIGIN_SHIFT) for t in load_panel(PANEL_ODB).instances]
    return mmd_text(place(parts, instances), *FITTED_LEFT_TOP)


@needs_mirtec
def test_left_board_is_a_constant_shift_from_the_hand_aligned_file():
    generated = rows(panel_text())
    assert len(generated) == 162
    aligned = rows((MIRTEC / "mc60a_top_aligned.mmd").read_text(encoding="ascii"))
    assert len(aligned) == 81
    dxs, dys = [], []
    for g, a in zip(generated[:81], aligned, strict=True):
        assert re.sub(r"_COMP_\d+_$", "", a[4]) == g[4] and a[3] == g[3] and float(a[2]) == float(g[2])
        dxs.append(g[0] - a[0])
        dys.append(g[1] - a[1])
    # One shift on every row (the aligned file has 2 decimals, ours 1): about (0.18, 0.06) mm.
    assert max(dxs) - min(dxs) < 0.11 and max(dys) - min(dys) < 0.11
    assert (sum(dxs) / 81, sum(dys) / 81) == pytest.approx((184.0, 58.0), abs=0.1)


@needs_mirtec
def test_panel_file_has_both_boards():
    text = panel_text()
    assert "Part Count=162\r\n" in text
    generated = rows(text)
    refs = [r[4] for r in generated]
    assert len(set(refs)) == 162 and "D3" in refs and "D3_2" in refs
    pitch = (3.5818494 - 0.1968504) * 25.4 * 1000  # µm between the two boards, from the stephdr
    for a, b in zip(generated[:81], generated[81:], strict=True):
        assert b[4] == a[4] + "_2" and b[2:4] == a[2:4]
        assert (b[0] - a[0], b[1] - a[1]) == pytest.approx((pitch, 0.0), abs=0.11)
    # C15 on the left board: Altium (35.8775, 17.018) + shift + (5, 5), in µm, + the fitted Left/Top.
    c15 = generated[refs.index("C15")]
    assert c15[:2] == pytest.approx((35877.5 + 3683 + 5000 + 66817, 17018 + 3302 + 5000 + 5303), abs=0.05)


@needs_testdata
def test_v8e_paste_selection_by_footprint_matches_mount_type_and_the_heuristic_adds_h1():
    from panelcheck.io.odb_components import load_odb

    pnp = parse_pnp(TESTDATA / "Pick Place for MC60A_HV_V8E.csv")
    paste = paste_points((MC60A / "MC60A_HV_V8E.GTP").read_bytes(), "MC60A_HV_V8E.GTP")
    job = load_odb(TESTDATA / "odb")
    fps = {d: c.footprint for d, c in job.components.items() if c.footprint is not None}
    by_footprint = parts_with_paste(pnp.parts, paste, footprints=fps)
    by_centroid = parts_with_paste(pnp.parts, paste)
    smt_top = {d for d, c in job.components.items() if c.side is Side.TOP and c.mount_type == "smt"}
    assert len(by_footprint) == 83  # V8E made CN4 and CN7 surface-mount: two more than V8's 81
    assert by_footprint == smt_top & {p.designator for p in pnp.parts}
    # Without footprints the heatsink is picked up too: its centroid is 0.5 mm from a pad of C33.
    assert by_centroid == by_footprint | {"H1"}
