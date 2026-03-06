import importlib.util
import types
import unittest
from pathlib import Path


def _import_generator_module() -> types.ModuleType:
    """
    Import `generate_board_outline.py` in a way that works from:
    - repo root (where `pcb.*` imports work), and
    - `pcb/libraries/scripts/` (where `pcb` is not on sys.path by default).

    Returns:
        The imported `generate_board_outline` module object.

    Raises:
        ModuleNotFoundError: If imports fail for reasons other than missing `pcb`.
        ImportError: If the file-based import cannot be constructed.
    """
    try:
        from pcb.libraries.scripts import generate_board_outline as module  # type: ignore
    except ModuleNotFoundError as e:
        if getattr(e, "name", None) != "pcb":
            raise
        script_path = Path(__file__).resolve().with_name("generate_board_outline.py")
        spec = importlib.util.spec_from_file_location("generate_board_outline", script_path)
        if spec is None or spec.loader is None:
            raise ImportError(f"Unable to load module from {script_path}")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    return module


gbo = _import_generator_module()


class TestFormatting(unittest.TestCase):
    def test_f_trims_trailing_zeros(self) -> None:
        self.assertEqual(gbo.f(2.0), "2")
        self.assertEqual(gbo.f(2.5), "2.5")
        self.assertEqual(gbo.f(2.25), "2.25")
        self.assertEqual(gbo.f(2.20), "2.2")

    def test_format_mm_0p1_rounds_half_up_and_trims_dot_zero(self) -> None:
        self.assertEqual(gbo.format_mm_0p1(50.0), "50")
        self.assertEqual(gbo.format_mm_0p1(50.04), "50")
        self.assertEqual(gbo.format_mm_0p1(50.05), "50.1")
        self.assertEqual(gbo.format_mm_0p1(50.06), "50.1")
        self.assertEqual(gbo.format_mm_0p1(50.10), "50.1")


class TestGeometry(unittest.TestCase):
    def test_board_bounds_centered(self) -> None:
        self.assertEqual(gbo.board_bounds(10, 20), (-5.0, -10.0, 5.0, 10.0))

    def test_point_in_rounded_rect_r0_is_plain_rect(self) -> None:
        x1, y1, x2, y2 = -5.0, -5.0, 5.0, 5.0
        self.assertTrue(gbo.point_in_rounded_rect(0.0, 0.0, x1=x1, y1=y1, x2=x2, y2=y2, r=0.0))
        self.assertTrue(gbo.point_in_rounded_rect(5.0, 5.0, x1=x1, y1=y1, x2=x2, y2=y2, r=0.0))
        self.assertFalse(gbo.point_in_rounded_rect(5.001, 0.0, x1=x1, y1=y1, x2=x2, y2=y2, r=0.0))

    def test_point_in_rounded_rect_corner_is_cut(self) -> None:
        x1, y1, x2, y2 = -5.0, -5.0, 5.0, 5.0
        r = 2.0
        self.assertFalse(gbo.point_in_rounded_rect(5.0, 5.0, x1=x1, y1=y1, x2=x2, y2=y2, r=r))
        self.assertTrue(gbo.point_in_rounded_rect(3.0, 5.0, x1=x1, y1=y1, x2=x2, y2=y2, r=r))
        self.assertTrue(gbo.point_in_rounded_rect(5.0, 3.0, x1=x1, y1=y1, x2=x2, y2=y2, r=r))

    def test_hole_centers_order_and_values(self) -> None:
        holes = gbo.hole_centers(10.0, 20.0, margin_mm=1.0)
        self.assertEqual(holes, [(-4.0, -9.0), (-4.0, 9.0), (4.0, -9.0), (4.0, 9.0)])


class TestValidation(unittest.TestCase):
    def test_validate_positive_dimensions(self) -> None:
        gbo.validate_positive_dimensions(1.0, 1.0)
        with self.assertRaisesRegex(ValueError, "width and height must be positive"):
            gbo.validate_positive_dimensions(0.0, 1.0)
        with self.assertRaisesRegex(ValueError, "width and height must be positive"):
            gbo.validate_positive_dimensions(1.0, -1.0)

    def test_validate_corner_radius_negative(self) -> None:
        with self.assertRaisesRegex(ValueError, "corner radius must be >= 0"):
            gbo.validate_corner_radius(-0.01, width_mm=10.0, height_mm=10.0)

    def test_validate_corner_radius_too_large(self) -> None:
        with self.assertRaisesRegex(ValueError, r"corner radius too large"):
            gbo.validate_corner_radius(6.0, width_mm=10.0, height_mm=10.0)

    def test_ensure_holes_clear_rounded_outline_fails_for_large_radius(self) -> None:
        # Deterministic failure case (also exercised by generate_footprint internally).
        width_mm, height_mm = 45.0, 55.0
        x1, y1, x2, y2 = gbo.board_bounds(width_mm, height_mm)
        spec = gbo.HOLE_SPECS["M2"]
        holes = gbo.hole_centers(width_mm, height_mm, margin_mm=spec["margin"])
        pad_radius = spec["pad_size"] / 2.0
        with self.assertRaisesRegex(ValueError, r"to intersect Edge\.Cuts"):
            gbo.ensure_holes_clear_rounded_outline(
                holes,
                x1=x1,
                y1=y1,
                x2=x2,
                y2=y2,
                corner_radius_mm=7.0,
                pad_radius_mm=pad_radius,
                hole_type="M2",
            )


class TestCliParsing(unittest.TestCase):
    def test_default_corner_radius_is_sharp(self) -> None:
        args = gbo.parse_cli_args(["45", "55", "M2"])
        self.assertEqual(args.corner_radius, 0.0)
        self.assertFalse(args.group_elements)

    def test_corner_radius_flag_without_value_uses_default(self) -> None:
        args = gbo.parse_cli_args(["45", "55", "M2", "--corner-radius"])
        self.assertEqual(args.corner_radius, gbo.DEFAULT_CORNER_RADIUS_MM)

    def test_corner_radius_flag_with_value(self) -> None:
        args = gbo.parse_cli_args(["45", "55", "M2", "--corner-radius", "3"])
        self.assertEqual(args.corner_radius, 3.0)

    def test_rounded_alias_sets_default_corner_radius(self) -> None:
        args = gbo.parse_cli_args(["45", "55", "M2", "--rounded"])
        self.assertEqual(args.corner_radius, gbo.DEFAULT_CORNER_RADIUS_MM)

    def test_group_elements_flag(self) -> None:
        args = gbo.parse_cli_args(["45", "55", "M2", "--group-elements"])
        self.assertTrue(args.group_elements)


class TestOutput(unittest.TestCase):
    def test_build_output_filename(self) -> None:
        self.assertEqual(
            gbo.build_output_filename(20.0, 20.0, hole_type="none", corner_radius_mm=0.0),
            "20mm x 20mm board outline no holes.kicad_mod",
        )
        self.assertEqual(
            gbo.build_output_filename(45.0, 55.0, hole_type="M2", corner_radius_mm=0.0),
            "45mm x 55mm board outline with M2 holes.kicad_mod",
        )
        self.assertEqual(
            gbo.build_output_filename(45.0, 55.0, hole_type="M2", corner_radius_mm=2.0),
            "45mm x 55mm board outline with M2 holes R2mm.kicad_mod",
        )
        self.assertEqual(
            gbo.build_output_filename(45.05, 55.04, hole_type="M2", corner_radius_mm=0.0),
            "45.1mm x 55mm board outline with M2 holes.kicad_mod",
        )

    def test_group_elements_affects_output(self) -> None:
        text_no_group = gbo.generate_footprint(30.0, 40.0, "none", corner_radius_mm=0.0, group_elements=False)
        text_group = gbo.generate_footprint(30.0, 40.0, "none", corner_radius_mm=0.0, group_elements=True)
        self.assertNotIn("(group", text_no_group)
        self.assertIn("(group", text_group)


if __name__ == "__main__":
    unittest.main()

