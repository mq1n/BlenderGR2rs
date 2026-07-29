from __future__ import annotations

import importlib.util
import math
from pathlib import Path
import sys
import unittest


MODULE_PATH = (
    Path(__file__).resolve().parents[1]
    / "BlenderGR2rs"
    / "gr2_image_export.py"
)
SPEC = importlib.util.spec_from_file_location("gr2_image_export_test_target", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load {MODULE_PATH}")
image_export = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = image_export
SPEC.loader.exec_module(image_export)


class ImageExportTests(unittest.TestCase):
    def test_rgba8_encoding_clamps_and_preserves_pixel_order(self) -> None:
        pixels = (
            -1.0,
            0.5,
            1.0,
            0.25,
            0.1,
            0.9,
            2.0,
            0.0,
        )

        encoded = image_export.rgba8_bytes(
            pixels,
            width=2,
            height=1,
            image_name="Pixels",
        )

        self.assertEqual(encoded, bytes((0, 128, 255, 64, 26, 230, 255, 0)))

    def test_rgba8_encoding_rejects_non_finite_components(self) -> None:
        for value in (math.nan, math.inf, -math.inf):
            with self.subTest(value=value):
                with self.assertRaisesRegex(
                    ValueError,
                    r"^image 'Finite' pixel component 2 is non-finite$",
                ):
                    image_export.rgba8_bytes(
                        (0.0, 0.0, value, 1.0),
                        width=1,
                        height=1,
                        image_name="Finite",
                    )

    def test_dimensions_reject_zero_stride_and_payload_overflow_exactly(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            r"^image 'Zero' has invalid dimensions 0x4; width and height must be positive$",
        ):
            image_export.checked_rgba_component_count(0, 4, "Zero")

        with self.assertRaisesRegex(
            ValueError,
            r"^image 'Huge' dimensions 536870912x1 exceed the GR2 RGBA8 allocation limit$",
        ):
            image_export.checked_rgba_component_count(536_870_912, 1, "Huge")
        with self.assertRaisesRegex(
            ValueError,
            r"^image 'Area' dimensions 32768x16384 exceed the GR2 RGBA8 allocation limit$",
        ):
            image_export.checked_rgba_component_count(32_768, 16_384, "Area")

    def test_rgba8_encoding_requires_exact_component_count(self) -> None:
        with self.assertRaisesRegex(
            ValueError,
            r"^image 'Short' exposes 3 pixel components; expected exactly 4 for 1x1 RGBA$",
        ):
            image_export.rgba8_bytes(
                (0.0, 0.0, 0.0),
                width=1,
                height=1,
                image_name="Short",
            )


if __name__ == "__main__":
    unittest.main()
