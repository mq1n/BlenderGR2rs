"""Pure deterministic bone-mapping contracts for gr2_rigging."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
__all__ = ["BoneMappingTests"]



_MODULE_PATH = Path(__file__).resolve().parents[1] / "BlenderGR2rs" / "gr2_rigging.py"
_SPEC = importlib.util.spec_from_file_location("gr2_rigging_pure_tests", _MODULE_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError(f"could not load {_MODULE_PATH}")
rigging = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = rigging
_SPEC.loader.exec_module(rigging)

BoneSpec = rigging.BoneSpec


class BoneMappingTests(unittest.TestCase):
    def test_override_has_priority_over_normalized_exact_name(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("Hip", head=(0.0, 0.0, 0.0))],
            [
                BoneSpec("hip", head=(0.0, 0.0, 0.0)),
                BoneSpec("Pelvis", head=(2.0, 0.0, 0.0)),
            ],
            overrides={"Hip": "Pelvis"},
        )

        self.assertEqual(result.mapping, {"Hip": "Pelvis"})
        self.assertEqual(result.method_for("Hip"), rigging.MATCH_OVERRIDE)
        self.assertFalse(result.ambiguities)

    def test_normalized_exact_name_ignores_namespace_case_and_separators(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("mixamorig:Upper_Arm.L")],
            [BoneSpec("upper-arm_l")],
        )

        self.assertEqual(result.mapping, {"mixamorig:Upper_Arm.L": "upper-arm_l"})
        self.assertEqual(
            result.method_for("mixamorig:Upper_Arm.L"),
            rigging.MATCH_NORMALIZED_EXACT,
        )

    def test_hierarchy_alias_uses_mapped_parent_to_choose_candidate(self) -> None:
        source = [
            BoneSpec("Pelvis"),
            BoneSpec("Collar", parent="Pelvis"),
        ]
        target = [
            BoneSpec("Hips"),
            BoneSpec("Shoulder", parent="Hips"),
            BoneSpec("Clavicle", parent=None),
        ]

        result = rigging.map_bones(source, target)

        self.assertEqual(result.mapping["Pelvis"], "Hips")
        self.assertEqual(result.mapping["Collar"], "Shoulder")
        self.assertEqual(result.method_for("Pelvis"), rigging.MATCH_HIERARCHY_ALIAS)
        self.assertEqual(result.method_for("Collar"), rigging.MATCH_HIERARCHY_ALIAS)

    def test_spatial_fallback_uses_nearest_hierarchy_eligible_target(self) -> None:
        source = [
            BoneSpec("SourceRoot", head=(0.0, 0.0, 0.0)),
            BoneSpec("SourceChild", parent="SourceRoot", head=(0.0, 1.02, 0.0)),
        ]
        target = [
            BoneSpec("TargetRoot", head=(0.01, 0.0, 0.0)),
            BoneSpec("TargetChild", parent="TargetRoot", head=(0.0, 1.0, 0.0)),
            BoneSpec("WrongParentChild", head=(0.0, 1.019, 0.0)),
        ]

        result = rigging.map_bones(source, target, spatial_tolerance=0.05)

        self.assertEqual(
            result.mapping,
            {"SourceChild": "TargetChild", "SourceRoot": "TargetRoot"},
        )
        self.assertEqual(result.method_for("SourceRoot"), rigging.MATCH_SPATIAL)
        self.assertEqual(result.method_for("SourceChild"), rigging.MATCH_SPATIAL)

    def test_equal_spatial_candidates_are_an_explicit_ambiguity(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("Unknown", head=(0.0, 0.0, 0.0))],
            [
                BoneSpec("CandidateA", head=(-0.01, 0.0, 0.0)),
                BoneSpec("CandidateB", head=(0.01, 0.0, 0.0)),
            ],
            spatial_tolerance=0.1,
            ambiguity_epsilon=1.0e-9,
        )

        self.assertEqual(result.mapping, {})
        self.assertTrue(result.has_ambiguity)
        self.assertEqual(result.ambiguities[0].code, "spatial_tie")
        self.assertEqual(result.ambiguities[0].candidates, ("CandidateA", "CandidateB"))
        self.assertIn("spatial ambiguity", result.format_diagnostics())

    def test_normalized_name_collision_refuses_arbitrary_first_match(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("Arm.L")],
            [BoneSpec("arm_l"), BoneSpec("ARM-L")],
        )

        self.assertEqual(result.mapping, {})
        self.assertEqual(result.ambiguities[0].code, "normalized_name_collision")
        self.assertEqual(result.ambiguities[0].candidates, ("ARM-L", "arm_l"))

    def test_unmapped_diagnostic_includes_out_of_tolerance_distance(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("NoMatch", head=(0.0, 0.0, 0.0))],
            [BoneSpec("FarAway", head=(10.0, 0.0, 0.0))],
            spatial_tolerance=0.25,
        )

        self.assertFalse(result.matches)
        self.assertFalse(result.ambiguities)
        self.assertEqual(result.unmapped[0].code, "no_match")
        self.assertEqual(result.unmapped[0].distance, 10.0)
        self.assertIn("beyond tolerance", result.unmapped[0].message)

    def test_invalid_override_target_is_diagnostic_and_does_not_fall_through(self) -> None:
        result = rigging.map_bones(
            [BoneSpec("Hip", head=(0.0, 0.0, 0.0))],
            [BoneSpec("hip", head=(0.0, 0.0, 0.0))],
            overrides={"Hip": "Missing"},
        )

        self.assertEqual(result.mapping, {})
        self.assertEqual(result.unmapped[0].code, "override_target_missing")

    def test_results_do_not_depend_on_input_order(self) -> None:
        source = [
            BoneSpec("Pelvis"),
            BoneSpec("Collar", parent="Pelvis"),
            BoneSpec("Mystery", parent="Collar", head=(0.0, 2.0, 0.0)),
        ]
        target = [
            BoneSpec("Hips"),
            BoneSpec("Shoulder", parent="Hips"),
            BoneSpec("Joint", parent="Shoulder", head=(0.0, 2.01, 0.0)),
        ]

        forward = rigging.map_bones(source, target, spatial_tolerance=0.05)
        reversed_inputs = rigging.map_bones(
            reversed(source),
            reversed(target),
            spatial_tolerance=0.05,
        )

        self.assertEqual(forward, reversed_inputs)
        self.assertEqual(forward.mapping["Mystery"], "Joint")
        self.assertTrue(forward.is_complete)


if __name__ == "__main__":
    unittest.main()
