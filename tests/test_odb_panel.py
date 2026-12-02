"""Panel step-and-repeat from a board-house ODB++ job."""

import pytest

from conftest import PANEL_ODB
from panelcheck.io.odb_components import OdbError
from panelcheck.io.odb_panel import load_panel, parse_stephdr
from panelcheck.model.geometry import MM_PER_INCH, Transform2D

needs_panel = pytest.mark.skipif(not PANEL_ODB.is_file(), reason="DK's JLC panel files are not in testdata/")

PLAIN = (
    "X_DATUM=0\nY_DATUM=0\nX_ORIGIN=0\nY_ORIGIN=0\n\n"
    "TOP_ACTIVE=0\nONLINE_DRC_NAME=\nONLINE_DRC_MODE=DISABLED\n"
)


def repeat(name, x, y, dx=0, dy=0, nx=1, ny=1, angle=0, mirror="NO"):
    return (
        "STEP-REPEAT {\n"
        f"\t\tNAME={name}\n\t\tX={x}\n\t\tY={y}\n\t\tDX={dx}\n\t\tDY={dy}\n"
        f"\t\tNX={nx}\n\t\tNY={ny}\n\t\tANGLE={angle}\n\t\tMIRROR={mirror}\n"
        "}\n\n"
    )


def write_job(root, steps, info=""):
    """``steps``: step name -> stephdr text."""
    (root / "matrix").mkdir(parents=True)
    (root / "matrix" / "matrix").write_text("STEP {\n    NAME=SET\n}\n")
    (root / "misc").mkdir()
    (root / "misc" / "info").write_text(info)
    for name, text in steps.items():
        (root / "steps" / name).mkdir(parents=True)
        (root / "steps" / name / "stephdr").write_text(text)
    return root


def origins(panel):
    return [(t.origin_x, t.origin_y, t.theta) for t in panel.instances]


# ---- DK's real panel -----------------------------------------------------------------------------


@needs_panel
def test_jlc_two_up_panel():
    panel = load_panel(PANEL_ODB)
    assert panel.step == "set"
    assert panel.board_steps == ["edit", "edit"]
    assert panel.warnings == []
    left, right = panel.instances
    assert (left.origin_x, left.origin_y, left.theta) == pytest.approx((5.0, 5.0, 0.0), abs=1e-6)
    assert (right.origin_x, right.origin_y, right.theta) == pytest.approx((90.979, 5.0, 0.0), abs=1e-4)
    assert right.origin_x == pytest.approx(3.5818494 * MM_PER_INCH)


@needs_panel
def test_jlc_panel_instances_land_on_both_boards_holes():
    """Altium NPTH at (76.835, 18.034): instance + origin shift puts it on a drill hit on each board."""
    from conftest import PANEL
    from panelcheck.io.gerber_loader import SourceFile, load_layer
    from panelcheck.model.snap import SnapIndex

    drl = load_layer(SourceFile("drl", (PANEL / "ok" / "drl").read_bytes()))
    idx = SnapIndex.from_layers([drl])
    for inst in load_panel(PANEL_ODB).instances:
        x, y = inst.pre_translate(3.683, 3.302).apply(76.835, 18.034)
        t = idx.nearest(x, y, 0.5)
        assert t is not None and (t.x, t.y) == pytest.approx((x, y), abs=0.01)


# ---- synthetic jobs ------------------------------------------------------------------------------


def test_inches_when_the_job_names_no_units(tmp_path):
    job = write_job(tmp_path / "job", {"set": PLAIN + repeat("EDIT", 1, 2), "edit": PLAIN})
    assert origins(load_panel(job)) == [pytest.approx((25.4, 50.8, 0))]


def test_units_from_the_step_header_then_misc_info(tmp_path):
    a = write_job(tmp_path / "a", {"set": "UNITS=MM\n" + PLAIN + repeat("edit", 1, 2), "edit": PLAIN})
    assert origins(load_panel(a)) == [(1, 2, 0)]
    b = write_job(tmp_path / "b", {"set": PLAIN + repeat("edit", 1, 2), "edit": PLAIN}, info="UNITS=MM\n")
    assert origins(load_panel(b)) == [(1, 2, 0)]


def test_nx_ny_grid_in_row_order_with_warning(tmp_path):
    hdr = "UNITS=MM\n" + PLAIN + repeat("edit", 5, 5, dx=50, dy=30, nx=3, ny=2)
    panel = load_panel(write_job(tmp_path / "job", {"set": hdr, "edit": PLAIN}))
    assert origins(panel) == [(5, 5, 0), (55, 5, 0), (105, 5, 0), (5, 35, 0), (55, 35, 0), (105, 35, 0)]
    assert len(panel.warnings) == 1 and "NX=3, NY=2" in panel.warnings[0]


def test_angle_is_clockwise_with_warning(tmp_path):
    hdr = "UNITS=MM\n" + PLAIN + repeat("edit", 100, 10, angle=90)
    panel = load_panel(write_job(tmp_path / "job", {"set": hdr, "edit": PLAIN}))
    (t,) = panel.instances
    assert t.theta == 270
    # 90° clockwise: the board's +X axis points down the panel.
    assert t.apply(10, 0) == pytest.approx((100, 0))
    assert "ANGLE=90" in panel.warnings[0]


def test_board_datum_is_the_placed_point(tmp_path):
    board = PLAIN.replace("X_DATUM=0", "X_DATUM=2").replace("Y_DATUM=0", "Y_DATUM=3")
    hdr = "UNITS=MM\n" + PLAIN + repeat("edit", 10, 10)
    panel = load_panel(write_job(tmp_path / "job", {"set": hdr, "edit": "UNITS=MM\n" + board}))
    assert panel.instances[0].apply(2, 3) == pytest.approx((10, 10))
    assert "datum" in panel.warnings[0]


def test_nested_step_repeat(tmp_path):
    steps = {
        "panel": "UNITS=MM\n" + PLAIN + repeat("set", 10, 10) + repeat("set", 10, 110),
        "set": "UNITS=MM\n" + PLAIN + repeat("edit", 1, 2) + repeat("edit", 51, 2),
        "edit": PLAIN,
    }
    panel = load_panel(write_job(tmp_path / "job", steps))
    assert panel.step == "panel"
    assert origins(panel) == [(11, 12, 0), (61, 12, 0), (11, 112, 0), (61, 112, 0)]
    assert any("nested" in w for w in panel.warnings)
    # A named step reads just that level.
    assert origins(load_panel(tmp_path / "job", step="SET")) == [(1, 2, 0), (51, 2, 0)]


def test_refusals(tmp_path):
    single = write_job(tmp_path / "single", {"pcb": PLAIN})
    with pytest.raises(OdbError, match="single board"):
        load_panel(single)
    mirrored = write_job(
        tmp_path / "mirrored", {"set": PLAIN + repeat("edit", 0, 0, mirror="YES"), "edit": PLAIN}
    )
    with pytest.raises(OdbError, match="mirrored"):
        load_panel(mirrored)
    two = write_job(
        tmp_path / "two",
        {"set": PLAIN + repeat("edit", 0, 0), "array": PLAIN + repeat("edit", 1, 1), "edit": PLAIN},
    )
    with pytest.raises(OdbError, match="several panel steps"):
        load_panel(two)
    assert len(load_panel(two, step="array").instances) == 1
    with pytest.raises(OdbError, match="no step 'nope'"):
        load_panel(two, step="nope")
    lost = write_job(tmp_path / "lost", {"set": PLAIN + repeat("edit", 0, 0)})
    with pytest.raises(OdbError, match="lacks"):
        load_panel(lost)


def test_stephdr_keys_with_empty_values_do_not_swallow_the_next_line():
    h = parse_stephdr("ONLINE_DRC_NAME=\nX_DATUM=1\nY_DATUM=0\n")
    assert h.datum == (MM_PER_INCH, 0.0) and h.repeats == ()


def test_transform_helpers():
    outer = Transform2D(100, 0, 90)
    inner = Transform2D(10, 0, 0)
    both = outer.compose(inner)
    assert both.apply(1, 0) == pytest.approx(outer.apply(*inner.apply(1, 0)))
    assert both.theta == 90
    shifted = outer.pre_translate(3, 4)
    assert shifted.apply(1, 1) == pytest.approx(outer.apply(4, 5))
    home = Transform2D(5, 5).pre_translate(3.683, 3.302)
    assert (home.origin_x, home.origin_y, home.theta) == pytest.approx((8.683, 8.302, 0))
