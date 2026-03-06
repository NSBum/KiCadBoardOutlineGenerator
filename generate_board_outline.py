#!/usr/bin/env python3
"""
Generate KiCad 9 board outline footprints with optional M2 or M3 corner mounting holes.
Optionally generate rounded board corners (filleted rectangle) by specifying a corner radius.

Usage:
    python generate_board_outline.py WIDTH HEIGHT HOLE_TYPE
    python generate_board_outline.py 50 60 M3
    python generate_board_outline.py 40 50 M2
    python generate_board_outline.py 20 20 none
    python generate_board_outline.py 45 55 M2 --corner-radius
    python generate_board_outline.py 45 55 M2 --corner-radius 3
    python generate_board_outline.py 45 55 M2 --corner-radius 3 --group-elements

Output:
    Ojisan-BoardOutlines.pretty/{W}mm x {H}mm board outline with M{n} holes.kicad_mod
    Ojisan-BoardOutlines.pretty/{W}mm x {H}mm board outline with M{n} holes R{r}mm.kicad_mod (rounded)
"""

import argparse
from decimal import Decimal, ROUND_HALF_UP
import math
import sys
from pathlib import Path
from typing import Callable, Optional, Sequence
from uuid import uuid4


# Hole specs derived from existing Ojisan-BoardOutlines footprints
HOLE_SPECS: dict[str, dict[str, float]] = {
    "M2": {"margin": 2.75, "pad_size": 2.2, "drill": 2.2, "courtyard_extra": 1.35},
    "M3": {"margin": 3.75, "pad_size": 3.2, "drill": 3.2, "courtyard_extra": 1.85},
}

DEFAULT_CORNER_RADIUS_MM = 2.0

UuidFactory = Callable[[], str]


def u() -> str:
    """
    Generate a UUID string.

    Returns:
        A random UUID (v4) as a string.
    """
    return str(uuid4())


def f(n: float) -> str:
    """
    Format a float with up to 2 decimal places, trimming trailing zeros.

    This is used to keep KiCad S-expression output and filenames stable and readable.

    Args:
        n: Number to format.

    Returns:
        String representation with at most 2 decimal places, with trailing zeros and
        a trailing decimal point removed.
    """
    return f"{n:.2f}".rstrip("0").rstrip(".")


def format_mm_0p1(n: float) -> str:
    """
    Format a millimeter value rounded to 0.1mm.

    This is used for filenames and footprint names so fractional dimensions remain visible
    and stable. Rounding uses "half up" semantics (e.g. 10.05 -> 10.1).

    Args:
        n: Millimeter value.

    Returns:
        A string rounded to one decimal place, with a trailing ".0" removed.
    """
    q = Decimal("0.1")
    d = Decimal(str(n)).quantize(q, rounding=ROUND_HALF_UP)
    s = format(d, "f")
    if s.endswith(".0"):
        return s[:-2]
    return s


def validate_positive_dimensions(width_mm: float, height_mm: float) -> None:
    """
    Validate board dimensions for CLI usage.

    The footprint generator assumes a real, non-degenerate rectangle. For user-facing
    CLI errors we keep a single, stable message.

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.

    Raises:
        ValueError: If either dimension is <= 0.
    """
    if width_mm <= 0 or height_mm <= 0:
        raise ValueError("width and height must be positive")


def normalize_hole_type_arg(hole_type: str) -> str:
    """
    Normalize argparse `hole_type` into the internal representation used by this script.

    Args:
        hole_type: CLI argument value (e.g. "M2", "m3", "none").

    Returns:
        - "none" for no holes
        - "M2" or "M3" for hole variants
    """
    return hole_type.upper() if hole_type.lower() != "none" else "none"


def board_bounds(width_mm: float, height_mm: float) -> tuple[float, float, float, float]:
    """
    Return the board bounding box (x1, y1, x2, y2) for a rectangle centered at origin.

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.

    Returns:
        Tuple (x1, y1, x2, y2) where (x1, y1) is lower-left and (x2, y2) is upper-right.
    """
    return (-width_mm / 2, -height_mm / 2, width_mm / 2, height_mm / 2)


def max_corner_radius(width_mm: float, height_mm: float) -> float:
    """
    Maximum valid fillet radius for a W×H rectangle centered at the origin.

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.

    Returns:
        The maximum radius in mm (min(width, height) / 2).
    """
    return min(width_mm, height_mm) / 2.0


def validate_corner_radius(corner_radius_mm: float, *, width_mm: float, height_mm: float) -> float:
    """
    Validate a corner radius against board dimensions.

    Raises ValueError with messages that are used by the generator when called as a library.

    Args:
        corner_radius_mm: Requested radius in mm.
        width_mm: Board width in mm.
        height_mm: Board height in mm.

    Returns:
        The validated radius as a float.

    Raises:
        ValueError: If radius is negative or exceeds the geometric maximum for the board.
    """
    r = float(corner_radius_mm)
    if r < 0:
        raise ValueError("corner radius must be >= 0")
    max_r = max_corner_radius(width_mm, height_mm)
    if r > max_r + 1e-9:
        raise ValueError(f"corner radius too large (max {f(max_r)}mm for {f(width_mm)}x{f(height_mm)}mm)")
    return r


def hole_centers(width_mm: float, height_mm: float, *, margin_mm: float) -> list[tuple[float, float]]:
    """
    Compute 4 symmetric hole centers at a fixed margin from the board edges.

    Returns points in the same order the generator historically used:
    (x-,y-), (x-,y+), (x+,y-), (x+,y+).

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.
        margin_mm: Margin from the board edge to the hole center in mm.

    Returns:
        List of (x, y) hole centers in mm.
    """
    hx_neg = -(width_mm / 2 - margin_mm)
    hx_pos = width_mm / 2 - margin_mm
    hy_neg = -(height_mm / 2 - margin_mm)
    hy_pos = height_mm / 2 - margin_mm
    return [
        (hx_neg, hy_neg),
        (hx_neg, hy_pos),
        (hx_pos, hy_neg),
        (hx_pos, hy_pos),
    ]


def ensure_holes_clear_rounded_outline(
    holes: list[tuple[float, float]],
    *,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    corner_radius_mm: float,
    pad_radius_mm: float,
    hole_type: str,
) -> None:
    """
    Ensure the NPTH hole drills do not intersect a rounded rectangle outline.

    This checks each hole center against a rounded rectangle "shrunk" by the hole radius,
    matching the generator's previous behavior and error messages.

    Args:
        holes: List of hole center points (x, y) in mm.
        x1: Board lower-left X in mm.
        y1: Board lower-left Y in mm.
        x2: Board upper-right X in mm.
        y2: Board upper-right Y in mm.
        corner_radius_mm: Rounded corner radius in mm.
        pad_radius_mm: Hole radius in mm (half the NPTH pad size).
        hole_type: Hole type label for error messages (e.g. "M2" / "M3").

    Raises:
        ValueError: If any hole would intersect the Edge.Cuts outline.
    """
    r = float(corner_radius_mm)
    pad_radius = float(pad_radius_mm)

    x1s, x2s = x1 + pad_radius, x2 - pad_radius
    y1s, y2s = y1 + pad_radius, y2 - pad_radius
    rs = max(r - pad_radius, 0.0)
    for hx, hy in holes:
        if not point_in_rounded_rect(hx, hy, x1=x1s, y1=y1s, x2=x2s, y2=y2s, r=rs):
            raise ValueError(
                f"corner radius {f(r)}mm causes {hole_type.upper()} hole at ({f(hx)}, {f(hy)}) to intersect Edge.Cuts; "
                f"use a smaller radius"
            )


def build_output_filename(width_mm: float, height_mm: float, *, hole_type: str, corner_radius_mm: float) -> str:
    """
    Build the output `.kicad_mod` filename, matching the script's historical naming.

    Note: Width/height are formatted as whole millimeters in the filename.

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.
        hole_type: "none", "M2", or "M3".
        corner_radius_mm: Corner radius in mm; if > 0, an `R{r}mm` suffix is added.

    Returns:
        The filename (not including directory).
    """
    w = format_mm_0p1(width_mm)
    h = format_mm_0p1(height_mm)
    if hole_type == "none":
        filename = f"{w}mm x {h}mm board outline no holes"
    else:
        filename = f"{w}mm x {h}mm board outline with {hole_type} holes"
    if corner_radius_mm > 0:
        filename += f" R{f(corner_radius_mm)}mm"
    return filename + ".kicad_mod"


def default_output_dir(script_file: Path) -> Path:
    """
    Default output directory for generated footprints, relative to this repo.

    Args:
        script_file: Path to the running script (`__file__`).

    Returns:
        A `Path` to `pcb/libraries/footprints/Ojisan-BoardOutlines.pretty`.
    """
    script_dir = script_file.resolve().parent
    return script_dir.parent / "footprints" / "Ojisan-BoardOutlines.pretty"


def build_arg_parser() -> argparse.ArgumentParser:
    """
    Build the CLI argument parser.

    Kept separate from `main()` so unit tests can validate argument parsing behavior.

    Returns:
        Configured `argparse.ArgumentParser`.
    """
    parser = argparse.ArgumentParser(
        description="Generate KiCad 9 board outline footprints with optional M2/M3 corner holes and optional rounded corners."
    )
    parser.add_argument(
        "width",
        type=float,
        help="Board width in mm (X dimension)",
    )
    parser.add_argument(
        "height",
        type=float,
        help="Board height in mm (Y dimension)",
    )
    parser.add_argument(
        "hole_type",
        choices=["M2", "m2", "M3", "m3", "NONE", "none", "None"],
        help="Corner mounting holes: M2, M3, or none",
    )
    parser.add_argument(
        "-o",
        "--output-dir",
        type=Path,
        default=None,
        help="Output directory (default: Ojisan-BoardOutlines.pretty)",
    )
    parser.add_argument(
        "--corner-radius",
        nargs="?",
        type=float,
        const=DEFAULT_CORNER_RADIUS_MM,
        default=0.0,
        metavar="MM",
        help=(
            "Enable rounded corners. Optionally specify the corner radius in mm; "
            f"if omitted, uses the default radius ({DEFAULT_CORNER_RADIUS_MM}mm)."
        ),
    )
    # Back-compat alias (deprecated): --rounded == --corner-radius (default radius)
    parser.add_argument(
        "--rounded",
        action="store_const",
        dest="corner_radius",
        const=DEFAULT_CORNER_RADIUS_MM,
        default=argparse.SUPPRESS,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--group-elements",
        action="store_true",
        help="Group generated elements into a KiCad group (off by default)",
    )
    return parser


def parse_cli_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    """
    Parse CLI arguments.

    Args:
        argv: Argument list excluding program name. If None, argparse uses `sys.argv[1:]`.

    Returns:
        Parsed arguments.
    """
    return build_arg_parser().parse_args(argv)


def add_edgecuts_rect(lines: list[str], uid: UuidFactory, x1: float, y1: float, x2: float, y2: float) -> None:
    """
    Append a KiCad `fp_rect` on `Edge.Cuts`.

    Args:
        lines: Output line buffer to append to.
        uid: UUID factory used to emit deterministic-per-call UUID strings.
        x1: Lower-left X in mm.
        y1: Lower-left Y in mm.
        x2: Upper-right X in mm.
        y2: Upper-right Y in mm.
    """
    lines.extend([
        "\t(fp_rect",
        f"\t\t(start {f(x1)} {f(y1)})",
        f"\t\t(end {f(x2)} {f(y2)})",
        "\t\t(stroke (width 0.05) (type solid))",
        "\t\t(fill no)",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])


def add_edgecuts_rounded_rect(
    lines: list[str],
    uid: UuidFactory,
    *,
    x1: float,
    y1: float,
    x2: float,
    y2: float,
    radius: float,
) -> None:
    """
    Emit a rounded-rectangle outline on Edge.Cuts using 4 lines + 4 quarter-circle arcs.

    Args:
        lines: Output line buffer to append to.
        uid: UUID factory used to emit deterministic-per-call UUID strings.
        x1: Lower-left X in mm.
        y1: Lower-left Y in mm.
        x2: Upper-right X in mm.
        y2: Upper-right Y in mm.
        radius: Corner radius in mm (assumed validated by caller).
    """
    r = float(radius)
    a = r / math.sqrt(2.0)

    # Top edge
    lines.extend([
        "\t(fp_line",
        f"\t\t(start {f(x1 + r)} {f(y2)})",
        f"\t\t(end {f(x2 - r)} {f(y2)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Top-right corner arc: (x2-r, y2) -> (x2, y2-r)
    lines.extend([
        "\t(fp_arc",
        f"\t\t(start {f(x2 - r)} {f(y2)})",
        f"\t\t(mid {f(x2 - r + a)} {f(y2 - r + a)})",
        f"\t\t(end {f(x2)} {f(y2 - r)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Right edge
    lines.extend([
        "\t(fp_line",
        f"\t\t(start {f(x2)} {f(y2 - r)})",
        f"\t\t(end {f(x2)} {f(y1 + r)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Bottom-right corner arc: (x2, y1+r) -> (x2-r, y1)
    lines.extend([
        "\t(fp_arc",
        f"\t\t(start {f(x2)} {f(y1 + r)})",
        f"\t\t(mid {f(x2 - r + a)} {f(y1 + r - a)})",
        f"\t\t(end {f(x2 - r)} {f(y1)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Bottom edge
    lines.extend([
        "\t(fp_line",
        f"\t\t(start {f(x2 - r)} {f(y1)})",
        f"\t\t(end {f(x1 + r)} {f(y1)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Bottom-left corner arc: (x1+r, y1) -> (x1, y1+r)
    lines.extend([
        "\t(fp_arc",
        f"\t\t(start {f(x1 + r)} {f(y1)})",
        f"\t\t(mid {f(x1 + r - a)} {f(y1 + r - a)})",
        f"\t\t(end {f(x1)} {f(y1 + r)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Left edge
    lines.extend([
        "\t(fp_line",
        f"\t\t(start {f(x1)} {f(y1 + r)})",
        f"\t\t(end {f(x1)} {f(y2 - r)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])

    # Top-left corner arc: (x1, y2-r) -> (x1+r, y2)
    lines.extend([
        "\t(fp_arc",
        f"\t\t(start {f(x1)} {f(y2 - r)})",
        f"\t\t(mid {f(x1 + r - a)} {f(y2 - r + a)})",
        f"\t\t(end {f(x1 + r)} {f(y2)})",
        "\t\t(stroke (width 0.05) (type solid))",
        '\t\t(layer "Edge.Cuts")',
        f'\t\t(uuid "{uid()}")',
        "\t)",
    ])


def point_in_rounded_rect(px: float, py: float, *, x1: float, y1: float, x2: float, y2: float, r: float) -> bool:
    """
    Test if a point lies inside a rounded rectangle defined by [x1..x2] x [y1..y2] with corner radius r.

    Args:
        px: Point X in mm.
        py: Point Y in mm.
        x1: Lower-left X in mm.
        y1: Lower-left Y in mm.
        x2: Upper-right X in mm.
        y2: Upper-right Y in mm.
        r: Corner radius in mm. If <= 0, this degenerates to a plain rectangle check.

    Returns:
        True if the point is inside or on the rounded rectangle boundary.
    """
    if px < x1 or px > x2 or py < y1 or py > y2:
        return False
    if r <= 0:
        return True

    ix1 = x1 + r
    ix2 = x2 - r
    iy1 = y1 + r
    iy2 = y2 - r

    if ix1 > ix2:
        midx = (x1 + x2) / 2.0
        ix1 = ix2 = midx
    if iy1 > iy2:
        midy = (y1 + y2) / 2.0
        iy1 = iy2 = midy

    dx = 0.0
    if px < ix1:
        dx = ix1 - px
    elif px > ix2:
        dx = px - ix2

    dy = 0.0
    if py < iy1:
        dy = iy1 - py
    elif py > iy2:
        dy = py - iy2

    return (dx * dx + dy * dy) <= (r * r + 1e-12)


def generate_footprint(
    width_mm: float,
    height_mm: float,
    hole_type: str,
    *,
    corner_radius_mm: float = 0.0,
    group_elements: bool = False,
) -> str:
    """
    Generate a KiCad 9 `.kicad_mod` footprint as an S-expression string.

    The resulting footprint is centered at the origin. Geometry is emitted on:
    - `Edge.Cuts` for the outline
    - optional NPTH pads for holes (plus helper graphics)

    Args:
        width_mm: Board width in mm.
        height_mm: Board height in mm.
        hole_type: "none", "M2", or "M3" (case-insensitive accepted by CLI; callers should normalize).
        corner_radius_mm: Corner radius in mm; 0 disables rounding.
        group_elements: If True, emit a KiCad `(group ...)` block containing all generated primitives.

    Returns:
        Footprint file content (UTF-8 text).

    Raises:
        ValueError: If radius is invalid, or if rounded corners would intersect hole drills.
    """
    uuids: list[str] = []

    def uid() -> str:
        uuids.append(u())
        return uuids[-1]

    # Determine footprint metadata
    has_holes = hole_type.upper() != "NONE"
    r = validate_corner_radius(corner_radius_mm, width_mm=width_mm, height_mm=height_mm)
    rounded = r > 0
    rounded_suffix = f" R{f(r)}mm" if rounded else ""
    width_label = format_mm_0p1(width_mm)
    height_label = format_mm_0p1(height_mm)
    if has_holes:
        spec = HOLE_SPECS[hole_type.upper()]
        name = f"{width_label}mm x {height_label}mm board outline with {hole_type.upper()} holes{rounded_suffix}"
        desc = f"{width_label} x {height_label} board outline with {hole_type.upper()} holes" + (
            f" (rounded corners r={f(r)}mm)" if rounded else ""
        )
        attr = "(attr smd board_only exclude_from_bom)"
    else:
        name = f"{width_label}mm x {height_label}mm board outline no holes{rounded_suffix}"
        desc = f"{width_label} x {height_label} board outline without mounting holes" + (
            f" (rounded corners r={f(r)}mm)" if rounded else ""
        )
        attr = "(attr smd)"

    # Board rect (centered at origin)
    x1, y1, x2, y2 = board_bounds(width_mm, height_mm)

    lines = [
        f'(footprint "{name}"',
        "\t(version 20241229)",
        '\t(generator "pcbnew")',
        '\t(generator_version "9.0")',
        '\t(layer "F.Cu")',
        f'\t(descr "{desc}")',
        '\t(tags "ojisan outline board")',
        '\t(property "Reference" "REF**"',
        "\t\t(at 0 -0.5 0)",
        "\t\t(unlocked yes)",
        '\t\t(layer "F.SilkS")',
        "\t\t(hide yes)",
        f'\t\t(uuid "{uid()}")',
        "\t\t(effects",
        "\t\t\t(font (size 1 1) (thickness 0.1))",
        "\t\t)",
        "\t)",
        f'\t(property "Value" "{name}"',
        f"\t\t(at 0 {f(height_mm / 2 - 0.5)} 0)",
        "\t\t(unlocked yes)",
        '\t\t(layer "F.Fab")',
        f'\t\t(uuid "{uid()}")',
        "\t\t(effects",
        "\t\t\t(font (size 1 1) (thickness 0.15))",
        "\t\t)",
        "\t)",
        '\t(property "Datasheet" ""',
        "\t\t(at 0 0 0)",
        "\t\t(unlocked yes)",
        '\t\t(layer "F.Fab")',
        "\t\t(hide yes)",
        f'\t\t(uuid "{uid()}")',
        "\t\t(effects",
        "\t\t\t(font (size 1 1) (thickness 0.15))",
        "\t\t)",
        "\t)",
        f'\t(property "Description" "{desc}"',
        "\t\t(at 0 0 0)",
        "\t\t(unlocked yes)",
        '\t\t(layer "F.Fab")',
        "\t\t(hide yes)",
        f'\t\t(uuid "{uid()}")',
        "\t\t(effects",
        "\t\t\t(font (size 1 1) (thickness 0.15))",
        "\t\t)",
        "\t)",
        f"\t{attr}",
    ]

    if has_holes:
        margin = spec["margin"]
        pad_size = spec["pad_size"]
        drill = spec["drill"]
        pad_radius = pad_size / 2
        crtyd_radius = pad_radius + spec["courtyard_extra"]

        holes = hole_centers(width_mm, height_mm, margin_mm=margin)

        # fp_circle Cmts.User (4 corners)
        for hx, hy in holes:
            ex = hx + pad_radius if hx < 0 else hx - pad_radius
            lines.extend([
                "\t(fp_circle",
                f"\t\t(center {f(hx)} {f(hy)})",
                f"\t\t(end {f(ex)} {f(hy)})",
                "\t\t(stroke (width 0.15) (type solid))",
                "\t\t(fill no)",
                '\t\t(layer "Cmts.User")',
                f'\t\t(uuid "{uid()}")',
                "\t)",
            ])

    # Board outline on Edge.Cuts
    if r <= 0:
        add_edgecuts_rect(lines, uid, x1, y1, x2, y2)
    else:
        add_edgecuts_rounded_rect(lines, uid, x1=x1, y1=y1, x2=x2, y2=y2, radius=r)
        if has_holes:
            ensure_holes_clear_rounded_outline(
                holes,
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                corner_radius_mm=r,
                pad_radius_mm=pad_radius,
                hole_type=hole_type,
            )

    if has_holes:
        # fp_circle F.CrtYd (4 corners)
        for hx, hy in holes:
            ex = hx - crtyd_radius if hx < 0 else hx + crtyd_radius
            lines.extend([
                "\t(fp_circle",
                f"\t\t(center {f(hx)} {f(hy)})",
                f"\t\t(end {f(ex)} {f(hy)})",
                "\t\t(stroke (width 0.05) (type solid))",
                "\t\t(fill no)",
                '\t\t(layer "F.CrtYd")',
                f'\t\t(uuid "{uid()}")',
                "\t)",
            ])

        # fp_text REFERENCE (4 corners)
        for hx, hy in holes:
            lines.extend([
                '\t(fp_text user "${REFERENCE}"',
                f"\t\t(at {f(hx)} {f(hy)} 0)",
                '\t\t(layer "F.Fab")',
                f'\t\t(uuid "{uid()}")',
                "\t\t(effects (font (size 1 1) (thickness 0.15)))",
                "\t)",
            ])

        # pads (4 corners)
        for hx, hy in holes:
            lines.extend([
                '\t(pad "" np_thru_hole circle',
                f"\t\t(at {f(hx)} {f(hy)})",
                f"\t\t(size {pad_size} {pad_size})",
                f"\t\t(drill {drill})",
                '\t\t(layers "*.Cu" "*.Mask")',
                f'\t\t(uuid "{uid()}")',
                "\t)",
            ])

    if group_elements:
        members = ' '.join(f'"{u}"' for u in uuids)
        lines.extend([
            '\t(group ""',
            f'\t\t(uuid "{uid()}")',
            f"\t\t(members {members})",
            "\t)",
        ])

    lines.extend([
        "\t(embedded_fonts no)",
        ")",
    ])

    return "\n".join(lines)


def main(argv: Optional[Sequence[str]] = None) -> int:
    """
    CLI entry point.

    Args:
        argv: Optional argument list excluding program name. If None, uses `sys.argv[1:]`.

    Returns:
        Process exit code (0 on success, non-zero on error).
    """
    args = parse_cli_args(argv)

    try:
        validate_positive_dimensions(args.width, args.height)
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    hole_type = normalize_hole_type_arg(args.hole_type)
    corner_radius = float(args.corner_radius)
    if corner_radius < 0:
        print("Error: --corner-radius must be >= 0", file=sys.stderr)
        return 1

    # Default output: same directory as existing footprints
    if args.output_dir is None:
        args.output_dir = default_output_dir(Path(__file__))

    args.output_dir.mkdir(parents=True, exist_ok=True)

    try:
        content = generate_footprint(
            args.width,
            args.height,
            hole_type,
            corner_radius_mm=corner_radius,
            group_elements=args.group_elements,
        )
    except ValueError as e:
        print(f"Error: {e}", file=sys.stderr)
        return 1

    filename = build_output_filename(args.width, args.height, hole_type=hole_type, corner_radius_mm=corner_radius)

    out_path = args.output_dir / filename
    out_path.write_text(content, encoding="utf-8")
    print(f"Wrote {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
