"""ODB++ panel step-and-repeat: where the board house put each board in the panel.

Reads ``steps/<step>/stephdr`` of a board-house panel job (folder, .tgz or .zip) and returns one
:class:`Transform2D` per board instance, mapping the board step's own coordinates to panel mm.

The board step's origin is the board house's, not Altium's. JLC re-zeroes the board to the outline's
lower-left corner, so pick-and-place coordinates need the origin shift first:
``instance.pre_translate(shift_x, shift_y)``.

Verified on JLC's job for the MC60A 2-up panel (jlccam pro v3.2.3, ODB++ 6.1): step ``set`` holds
two ``STEP-REPEAT`` records for step ``edit``, both NX=NY=1, ANGLE=0, MIRROR=NO, all datums 0, and
no ``UNITS`` line (inches). The rest follows the ODB++ specification and has not been checked against
a real panel; :attr:`OdbPanel.warnings` says so whenever a job uses it:

- NX/NY above 1 (copies spaced DX, DY along the panel's axes),
- ANGLE other than 0 (taken as clockwise, like every ODB++ rotation),
- a board step with a non-zero datum (the datum is the point placed at X, Y),
- nested step-and-repeat (panel > set > board).

MIRROR=YES and FLIP=YES are refused: a mirrored board can't be a ``Transform2D``.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from pathlib import Path

from panelcheck.io.odb_components import OdbError, open_job
from panelcheck.model.geometry import MM_PER_INCH, Transform2D, normalize_angle

_BLOCK_RX = re.compile(r"STEP-REPEAT\s*\{(.*?)\}", re.DOTALL | re.IGNORECASE)
_KEY_RX = re.compile(r"^[ \t]*([A-Za-z_]+)[ \t]*=[ \t]*(.*?)[ \t\r]*$", re.MULTILINE)
_STEPHDR_RX = re.compile(r"^steps/([^/]+)/stephdr$")
_MAX_DEPTH = 8


@dataclass
class OdbPanel:
    path: Path
    step: str  # the panel step the instances were read from, e.g. "set"
    instances: list[Transform2D]  # one per board: board-step coordinates -> panel mm
    board_steps: list[str]  # the board step of each instance, e.g. "edit"
    warnings: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class _Repeat:
    name: str
    x: float  # mm
    y: float
    dx: float
    dy: float
    nx: int
    ny: int
    angle: float  # degrees, as in the file
    mirrored: bool


@dataclass(frozen=True)
class _StepHeader:
    datum: tuple[float, float]  # mm
    repeats: tuple[_Repeat, ...]


def _units_scale(text: str) -> float | None:
    """mm per file unit from a ``UNITS=`` line, or None when the file doesn't say."""
    m = re.search(r"^\s*UNITS\s*=\s*(\w+)", text, re.MULTILINE | re.IGNORECASE)
    if m is None:
        return None
    return 1.0 if m.group(1).upper() == "MM" else MM_PER_INCH


def _yes(value: str) -> bool:
    return value.strip().upper() in ("YES", "Y", "TRUE", "1")


def parse_stephdr(text: str, default_scale: float = MM_PER_INCH) -> _StepHeader:
    """One step header. Lengths are in the header's own ``UNITS``, else ``default_scale`` mm."""
    top_level = _BLOCK_RX.sub("", text)
    scale = _units_scale(top_level) or default_scale
    top = {k.upper(): v for k, v in _KEY_RX.findall(top_level)}
    try:
        datum = (float(top.get("X_DATUM") or 0) * scale, float(top.get("Y_DATUM") or 0) * scale)
        repeats = []
        for block in _BLOCK_RX.findall(text):
            kv = {k.upper(): v for k, v in _KEY_RX.findall(block)}
            repeats.append(
                _Repeat(
                    name=kv["NAME"].lower(),
                    x=float(kv["X"]) * scale,
                    y=float(kv["Y"]) * scale,
                    dx=float(kv.get("DX") or 0) * scale,
                    dy=float(kv.get("DY") or 0) * scale,
                    nx=int(kv.get("NX") or 1),
                    ny=int(kv.get("NY") or 1),
                    angle=float(kv.get("ANGLE") or 0),
                    mirrored=_yes(kv.get("MIRROR", "")) or _yes(kv.get("FLIP", "")),
                )
            )
    except (KeyError, ValueError) as e:
        raise OdbError(f"Bad step header: {e!r}") from e
    return _StepHeader(datum, tuple(repeats))


def load_panel(path: str | Path, step: str | None = None) -> OdbPanel:
    """Board instances of a panel ODB++ job, in the order the job lists them.

    ``step`` names the panel step. By default it is the one step that repeats other steps and is not
    itself repeated; a job with several such steps needs ``step``.
    """
    path = Path(path)
    job = open_job(path)
    job_scale = (_units_scale(job.text("misc/info")) if job.has("misc/info") else None) or MM_PER_INCH
    headers: dict[str, _StepHeader] = {}
    for rel in job.files:
        if m := _STEPHDR_RX.match(rel):
            headers[m.group(1)] = parse_stephdr(job.text(rel), job_scale)
    if not headers:
        raise OdbError(f"{path.name} has no step headers (steps/<step>/stephdr).")

    if step is None:
        repeating = sorted(s for s, h in headers.items() if h.repeats)
        if not repeating:
            raise OdbError(f"{path.name} has no step-and-repeat: it is a single board, not a panel.")
        repeated = {r.name for s in repeating for r in headers[s].repeats}
        roots = [s for s in repeating if s not in repeated]
        if len(roots) != 1:
            raise OdbError(
                f"{path.name} has several panel steps ({', '.join(roots or repeating)}); name one."
            )
        step = roots[0]
    else:
        step = step.lower()
        if step not in headers:
            raise OdbError(f"{path.name} has no step '{step}' (has {', '.join(sorted(headers))}).")
        if not headers[step].repeats:
            raise OdbError(f"Step '{step}' in {path.name} has no step-and-repeat.")

    instances: list[Transform2D] = []
    board_steps: list[str] = []
    unverified: dict[str, None] = {}  # ordered set of notes

    def expand(name: str, outer: Transform2D, depth: int) -> None:
        header = headers[name]
        if not header.repeats:
            instances.append(outer)
            board_steps.append(name)
            return
        if depth >= _MAX_DEPTH:
            raise OdbError(f"{path.name}: step-and-repeat nests too deep at '{name}' (a loop?).")
        if depth:
            unverified[f"nested step-and-repeat ('{name}' is itself repeated)"] = None
        for r in header.repeats:
            child = headers.get(r.name)
            if child is None:
                raise OdbError(f"{path.name}: step '{name}' repeats '{r.name}', which the job lacks.")
            if r.mirrored:
                raise OdbError(f"{path.name}: step '{name}' places '{r.name}' mirrored; not supported.")
            if r.nx < 1 or r.ny < 1:
                raise OdbError(f"{path.name}: step '{name}' repeats '{r.name}' {r.nx} x {r.ny} times.")
            if r.angle % 360:
                unverified[f"ANGLE={r.angle:g} (taken as clockwise)"] = None
            if r.nx > 1 or r.ny > 1:
                unverified[f"NX={r.nx}, NY={r.ny} (copies spaced DX, DY along the panel axes)"] = None
            if child.datum != (0.0, 0.0):
                unverified[f"step '{r.name}' has a non-zero datum"] = None
            theta = normalize_angle(-r.angle)  # ODB++ angles are clockwise, Transform2D's are CCW
            for j in range(r.ny):
                for i in range(r.nx):
                    placed = Transform2D(r.x + i * r.dx, r.y + j * r.dy, theta)
                    placed = placed.pre_translate(-child.datum[0], -child.datum[1])
                    expand(r.name, outer.compose(placed), depth + 1)

    expand(step, Transform2D(), 0)
    warnings = [
        f"The panel uses {note}. That follows the ODB++ specification but has not been checked "
        "against a real panel: check the overlay on every board."
        for note in unverified
    ]
    return OdbPanel(path, step, instances, board_steps, warnings)
