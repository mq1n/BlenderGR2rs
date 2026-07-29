from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest


ADDON_DIR = Path(__file__).resolve().parents[1] / "BlenderGR2rs"
MODULE_PATH = ADDON_DIR / "gr2_material_usage.py"
_SPEC = importlib.util.spec_from_file_location("gr2_material_usage_test", MODULE_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError(f"could not load {MODULE_PATH}")
material_usage = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = material_usage
_SPEC.loader.exec_module(material_usage)


class MaterialUsageTests(unittest.TestCase):
    def test_canonical_granny_emission_remains_color_data(self) -> None:
        self.assertEqual(
            material_usage.classify_material_usage("Self-Illumination"),
            "emissive",
        )
        self.assertTrue(
            material_usage.material_usage_uses_color_space("Self-Illumination")
        )

    def test_canonical_granny_bump_is_a_normal_map(self) -> None:
        self.assertEqual(
            material_usage.classify_material_usage("Bump"),
            "normal",
        )
        self.assertFalse(material_usage.material_usage_uses_color_space("Bump"))

    def test_height_is_not_conflated_with_normal_data(self) -> None:
        self.assertEqual(
            material_usage.classify_material_usage("Height"),
            "height",
        )
    def test_ambient_occlusion_labels_remain_data_maps(self) -> None:
        for label in ("Ambient Color", "Ambient Occlusion", "occlusion", "AO"):
            with self.subTest(label=label):
                self.assertEqual(
                    material_usage.classify_material_usage(label),
                    "ambient_occlusion",
                )
                self.assertFalse(
                    material_usage.material_usage_uses_color_space(label)
                )

    def test_imported_labels_merge_to_strict_export_keys(self) -> None:
        self.assertEqual(
            material_usage.merge_material_usages(
                "Self-Illumination",
                {"emissive", "diffuse"},
            ),
            {"emissive", "diffuse"},
        )
        self.assertEqual(
            material_usage.merge_material_usages("Diffuse Color", set()),
            {"diffuse"},
        )
        self.assertEqual(
            material_usage.merge_material_usages("Specular Color", set()),
            {"specular"},
        )



if __name__ == "__main__":
    unittest.main()
