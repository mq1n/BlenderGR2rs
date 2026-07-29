from __future__ import annotations

import copy
import importlib.util
from pathlib import Path
import sys
import unittest
from unittest import mock
from types import SimpleNamespace


ADDON_DIRECTORY = Path(__file__).resolve().parents[1] / "BlenderGR2rs"
MODULE_PATH = ADDON_DIRECTORY / "gr2_customization.py"
SPEC = importlib.util.spec_from_file_location("gr2_customization_test_target", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load {MODULE_PATH}")
customization = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = customization
SPEC.loader.exec_module(customization)

PARSER_PATH = ADDON_DIRECTORY / "gr2_parser.py"
PARSER_SPEC = importlib.util.spec_from_file_location(
    "gr2_parser_test_target",
    PARSER_PATH,
)
if PARSER_SPEC is None or PARSER_SPEC.loader is None:
    raise RuntimeError(f"Cannot load {PARSER_PATH}")
parser = importlib.util.module_from_spec(PARSER_SPEC)
sys.modules[PARSER_SPEC.name] = parser
PARSER_SPEC.loader.exec_module(parser)


class FakeOwner(dict):
    name = "Fake"


def member(member_type: str, name: str | None, width: int = 1, reference_type=None):
    return {
        "member_type": member_type,
        "name": name,
        "reference_type": reference_type,
        "array_width": width,
        "extra": [0, 0, 0],
    }


def type_def(*members):
    return [*members, member("End", None, 0)]


def variant(type_members, values):
    return {
        "type_def": type_def(*type_members),
        "values": {"kind": "object", "value": values},
    }


def bone_owner(path: str, name: str, parent_index: int, offset: float = 0.0):
    return {
        "path": path,
        "name": name,
        "parent_index": parent_index,
        "local_transform": {
            "flags": 7,
            "position": [offset, 0.0, 0.0],
            "orientation": [0.0, 0.0, 0.0, 1.0],
            "scale_shear": [
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
            ],
        },
        "inverse_world_4x4": [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [-offset, 0.0, 0.0, 1.0],
        ],
        "lod_error": 0.25,
    }

def raw_curve(curve_format: str, data, degree: int = 1):
    return {
        "format": curve_format,
        "degree": degree,
        "data": {curve_format: data},
    }



def payload(source_id: str, owner_path: str, reflected):
    return customization.CustomizationPayload(
        source_id=source_id,
        source_name=f"{source_id}.gr2",
        owners=(customization.OwnerAssociation(owner_path, source_id),),
        reflected_metadata={f"{owner_path}.extended_data": reflected},
    )

def texture_payload(source_id: str, reflected):
    owner_path = "textures[0]"
    return customization.CustomizationPayload(
        source_id=source_id,
        source_name=f"{source_id}.gr2",
        owners=(
            customization.OwnerAssociation(
                owner_path,
                source_id,
                {
                    "texture_type": 0,
                    "width": 1,
                    "height": 1,
                    "encoding": 0,
                    "sub_format": 0,
                    "layout": {
                        "bytes_per_pixel": 1,
                        "shift_for_component": [0, 0, 0, 0],
                        "bits_for_component": [8, 0, 0, 0],
                    },
                    "images": [],
                },
            ),
        ),
        reflected_metadata={f"{owner_path}.extended_data": reflected},
    )


def native_projection():
    return {
        "version": 1,
        "source_name": None,
        "platform": {
            "pointer_size": 8,
            "little_endian": False,
            "compression": "none",
        },
        "source_metadata": {
            "art_tool_info": {
                "tool_name": "3ds Max",
                "major_version": 2024,
                "minor_version": 1,
                "revision": 7,
                "units_per_meter": 100.0,
                "origin": [0.0, 0.0, 0.0],
                "right_vector": [1.0, 0.0, 0.0],
                "up_vector": [0.0, 0.0, 1.0],
                "back_vector": [0.0, -1.0, 0.0],
            },
            "exporter_info": {
                "exporter_name": "Granny Exporter",
                "major_version": 2,
                "minor_version": 11,
                "customization": 17,
                "build_number": 42,
            },
        },
        "reflected_metadata": {},
        "models": [{"name": "Model", "skeleton_index": 0, "mesh_indices": [0]}],
        "owners": {
            "textures": [],
            "materials": [],
            "skeletons": [{
                "path": "skeletons[0]",
                "name": "Rig",
                "lod_type": 1,
                "bones": [
                    bone_owner("skeletons[0].bones[0]", "Root", -1),
                ],
            }],
            "meshes": [{
                "path": "meshes[0]",
                "name": "Body",
                "material_indices": [],
                "bone_bindings": [{
                    "bone_name": "Root",
                    "obb_min": [-1.0, -2.0, -3.0],
                    "obb_max": [1.0, 2.0, 3.0],
                    "triangle_indices": [0, 0],
                }],
            }],
            "models": [{
                "path": "models[0]",
                "name": "Model",
                "initial_placement": {
                    "flags": 0,
                    "position": [0.0, 0.0, 0.0],
                    "orientation": [0.0, 0.0, 0.0, 1.0],
                    "scale_shear": [
                        [1.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0],
                        [0.0, 0.0, 1.0],
                    ],
                },
            }],
            "track_groups": [{
                "path": "track_groups[0]",
                "name": "Main",
                "flags": 1,
                "initial_placement": {
                    "flags": 0,
                    "position": [0.0, 0.0, 0.0],
                    "orientation": [0.0, 0.0, 0.0, 1.0],
                    "scale_shear": [
                        [1.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0],
                        [0.0, 0.0, 1.0],
                    ],
                },
                "transform_lod_errors": [],
                "loop_translation": [0.0, 0.0, 0.0],
                "periodic_loop": None,
                "transform_tracks": [{
                    "path": "track_groups[0].transform_tracks[0]",
                    "name": "Root",
                    "flags": 0,
                    "position_keys": [],
                    "rotation_keys": [],
                    "scale_keys": [],
                }],
                "vector_tracks": [{
                    "path": "track_groups[0].vector_tracks[0]",
                    "name": "Weight",
                    "track_key": 7,
                    "dimension": 2,
                    "keys": [{"time": 0.0, "value": [0.25, 0.75]}],
                }],
                "text_tracks": [{
                    "path": "track_groups[0].text_tracks[0]",
                    "name": "Events",
                    "entries": [{"time": 0.0, "text": "start"}],
                }],
            }],
            "animations": [{
                "path": "animations[0]",
                "name": "Idle",
                "duration": 1.0,
                "time_step": 1.0 / 30.0,
                "oversampling": 2.5,
                "default_loop_count": -1,
                "flags": 42,
                "track_group_source_names": [None],
                "track_group_indices": [0],
            }],
        },
        "vendor_future": {"enabled": True},
    }


def fake_action():
    point = SimpleNamespace(
        co=(1.0, 2.0),
        handle_left=(0.75, 1.5),
        handle_right=(1.25, 2.5),
        interpolation="BEZIER",
        handle_left_type="AUTO",
        handle_right_type="AUTO",
        easing="AUTO",
        back=0.0,
        amplitude=0.0,
        period=0.0,
        type="KEYFRAME",
    )
    curve = SimpleNamespace(
        data_path='pose.bones["Root"].location',
        array_index=0,
        extrapolation="CONSTANT",
        group=SimpleNamespace(name="Root"),
        mute=False,
        modifiers=[],
        keyframe_points=[point],
    )
    action = FakeOwner()
    action.fcurves = [curve]
    action.layers = []
    action.slots = []
    action.id_root = "OBJECT"
    action.use_frame_range = False
    action.frame_start = 1.0
    action.frame_end = 10.0
    action.use_cyclic = False
    return action, curve, point


class CustomizationTests(unittest.TestCase):
    def test_imported_owner_identity_blocks_cross_source_routing(self):
        action = FakeOwner()
        same_source_rig = FakeOwner()
        other_source_rig = FakeOwner()
        customization.store_payload(
            action,
            payload("source-a", "file", variant([], {})),
        )
        customization.store_payload(
            same_source_rig,
            payload("source-a", "file", variant([], {})),
        )
        customization.store_payload(
            other_source_rig,
            payload("source-b", "file", variant([], {})),
        )

        self.assertTrue(
            customization.owner_sources_match(action, same_source_rig)
        )
        self.assertFalse(
            customization.owner_sources_match(action, other_source_rig)
        )
        self.assertFalse(customization.owner_sources_match(action, FakeOwner()))
        self.assertTrue(
            customization.owner_sources_match(FakeOwner(), other_source_rig)
        )

    def test_int8_range_is_rejected_at_exact_member_path(self):
        reflected = variant(
            [member("Int8", "Mode")],
            {"Mode": {"kind": "signed", "value": 300}},
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(payload("a", "meshes[0]", reflected))
        self.assertEqual(caught.exception.path, "meshes[0].extended_data.values.value.Mode")

    def test_duplicate_type_member_names_are_valid_and_preserved(self):
        reflected = variant(
            [
                member("Real32", "Channel"),
                member("Int32", "Channel"),
            ],
            {"Channel": {"kind": "signed", "value": 7}},
        )
        original = payload("duplicates", "materials[0]", reflected)
        restored = customization.loads_payload(
            customization.dumps_payload(original)
        )
        names = [
            entry["name"]
            for entry in restored.reflected_metadata[
                "materials[0].extended_data"
            ]["type_def"]
        ]
        self.assertEqual(names, ["Channel", "Channel", None])

    def test_nested_material_graph_metadata_roundtrips_and_remaps(self):
        reflected = variant(
            [member("String", "Vendor Tag")],
            {"Vendor Tag": {"kind": "string", "value": "keep"}},
        )
        source_path = (
            "materials[0].maps[0].material.maps[1].texture.extended_data"
        )
        original = customization.CustomizationPayload(
            source_id="nested",
            source_name="nested.gr2",
            owners=(
                customization.OwnerAssociation(
                    "materials[0]",
                    "Parent",
                    {
                        "maps": [{
                            "usage": "",
                            "texture": None,
                            "material": {
                                "name": "Child",
                                "maps": [
                                    {
                                        "usage": "",
                                        "texture": None,
                                        "material": None,
                                    },
                                    {
                                        "usage": "",
                                        "texture": {
                                            "name": "",
                                            "texture_type": 0,
                                            "width": 0,
                                            "height": 0,
                                            "encoding": 0,
                                            "sub_format": 0,
                                            "layout": {
                                                "bytes_per_pixel": 0,
                                                "shift_for_component": [0, 0, 0, 0],
                                                "bits_for_component": [0, 0, 0, 0],
                                            },
                                            "images": [],
                                        },
                                        "material": None,
                                    },
                                ],
                                "texture": None,
                            },
                        }],
                        "texture": None,
                    },
                ),
            ),
            reflected_metadata={source_path: reflected},
        )
        restored = customization.loads_payload(
            customization.dumps_payload(original)
        )
        self.assertEqual(restored.reflected_metadata[source_path], reflected)

        collected = customization.collect_reflected_metadata(
            (restored,),
            {("nested", "materials[0]"): ("materials[3]",)},
        )
        target_path = (
            "materials[3].maps[0].material.maps[1].texture.extended_data"
        )
        self.assertEqual(collected[target_path], reflected)

    def test_nested_material_graph_error_reports_exact_member_path(self):
        source_path = "materials[0].maps[0].material.extended_data"
        invalid = customization.CustomizationPayload(
            source_id="nested-invalid",
            owners=(
                customization.OwnerAssociation(
                    "materials[0]",
                    "Parent",
                    {"maps": [], "texture": None},
                ),
            ),
            reflected_metadata={
                source_path: variant(
                    [member("Int8", "Mode")],
                    {"Mode": {"kind": "signed", "value": 300}},
                ),
            },
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(invalid)
        self.assertEqual(
            caught.exception.path,
            f"{source_path}.values.value.Mode",
        )

    def test_nested_metadata_path_must_select_an_existing_graph_node(self):
        cases = (
            (
                "materials[0].maps[999].material.extended_data",
                "materials[0].maps[999]",
            ),
            (
                "materials[0].texture.extended_data",
                "materials[0].texture",
            ),
        )
        for source_path, expected_path in cases:
            with self.subTest(source_path=source_path):
                candidate = customization.CustomizationPayload(
                    source_id="nested-owner",
                    owners=(
                        customization.OwnerAssociation(
                            "materials[0]",
                            "Parent",
                            {"maps": [], "texture": None},
                        ),
                    ),
                    reflected_metadata={
                        source_path: variant([], {}),
                    },
                )
                with self.assertRaises(
                    customization.CustomizationError
                ) as caught:
                    customization.dumps_payload(candidate)
                self.assertEqual(caught.exception.path, expected_path)

    def test_recursive_type_identity_roundtrips_unchanged(self):
        recursive_type = {
            "$id": "Node",
            "members": type_def(
                member("Int32", "Value"),
                member(
                    "Reference",
                    "Next",
                    reference_type={"$ref": "Node"},
                ),
            ),
        }
        reflected = {
            "type_def": recursive_type,
            "values": {
                "kind": "object",
                "value": {
                    "Value": {"kind": "signed", "value": 1},
                    "Next": {
                        "kind": "object",
                        "value": {
                            "Value": {"kind": "signed", "value": 2},
                            "Next": {"kind": "null"},
                        },
                    },
                },
            },
        }
        original = payload("recursive", "meshes[0]", reflected)
        restored = customization.loads_payload(
            customization.dumps_payload(original)
        )
        self.assertEqual(restored.to_dict(), original.to_dict())

    def test_forward_type_identity_reference_is_resolved_in_two_passes(self):
        child_members = type_def(member("UInt32", "Value"))
        reflected = {
            "type_def": type_def(
                member(
                    "Reference",
                    "First",
                    reference_type={"$ref": "Child"},
                ),
                member(
                    "Reference",
                    "Second",
                    reference_type={
                        "$id": "Child",
                        "members": child_members,
                    },
                ),
            ),
            "values": {
                "kind": "object",
                "value": {
                    "First": {
                        "kind": "object",
                        "value": {
                            "Value": {"kind": "unsigned", "value": 1},
                        },
                    },
                    "Second": {
                        "kind": "object",
                        "value": {
                            "Value": {"kind": "unsigned", "value": 2},
                        },
                    },
                },
            },
        }
        original = payload("forward", "meshes[0]", reflected)
        restored = customization.loads_payload(
            customization.dumps_payload(original)
        )
        self.assertEqual(restored.to_dict(), original.to_dict())

    def test_duplicate_type_identity_reports_exact_second_id_path(self):
        reflected = {
            "type_def": type_def(
                member(
                    "Reference",
                    "First",
                    reference_type={
                        "$id": "Shared",
                        "members": type_def(member("Int32", "Value")),
                    },
                ),
                member(
                    "Reference",
                    "Second",
                    reference_type={
                        "$id": "Shared",
                        "members": type_def(member("Int32", "Value")),
                    },
                ),
            ),
            "values": {
                "kind": "object",
                "value": {
                    "First": {"kind": "null"},
                    "Second": {"kind": "null"},
                },
            },
        }
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(
                payload("duplicate-id", "meshes[0]", reflected)
            )
        self.assertEqual(
            caught.exception.path,
            "meshes[0].extended_data.type_def[1].reference_type.$id",
        )
        self.assertIn(
            "duplicate type identity 'Shared' (first at "
            "meshes[0].extended_data.type_def[0].reference_type.$id)",
            caught.exception.message,
        )

    def test_dangling_type_identity_reports_exact_ref_path(self):
        reflected = {
            "type_def": type_def(
                member(
                    "Reference",
                    "Missing",
                    reference_type={"$ref": "Nowhere"},
                ),
            ),
            "values": {
                "kind": "object",
                "value": {"Missing": {"kind": "null"}},
            },
        }
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(
                payload("dangling-id", "meshes[0]", reflected)
            )
        self.assertEqual(
            caught.exception.path,
            "meshes[0].extended_data.type_def[0].reference_type.$ref",
        )
        self.assertEqual(
            caught.exception.message,
            "unknown type identity 'Nowhere'",
        )

    def test_type_identity_marker_schema_and_id_are_exact(self):
        cases = (
            (
                {"$id": "", "members": type_def()},
                "$id",
                "type identity must be 1..128 UTF-8 bytes without NUL",
            ),
            (
                {"$ref": 7},
                "$ref",
                "expected string",
            ),
            (
                {"$id": "é" * 65, "members": type_def()},
                "$id",
                "type identity must be 1..128 UTF-8 bytes without NUL",
            ),
            (
                {
                    "$id": "Outer",
                    "members": {
                        "$id": "Inner",
                        "members": type_def(),
                    },
                },
                "members",
                "expected array",
            ),
            (
                {"$ref": "x", "future": True},
                "future",
                "unknown field",
            ),
            (
                {"$id": "x", "members": type_def(), "$ref": "x"},
                "$id",
                "unknown field",
            ),
        )
        for marker, suffix, message in cases:
            with self.subTest(marker=marker):
                reflected = {
                    "type_def": marker,
                    "values": {"kind": "object", "value": {}},
                }
                with self.assertRaises(
                    customization.CustomizationError
                ) as caught:
                    customization.dumps_payload(
                        payload("marker", "meshes[0]", reflected)
                    )
                self.assertEqual(
                    caught.exception.path,
                    f"meshes[0].extended_data.type_def.{suffix}",
                )
                self.assertEqual(caught.exception.message, message)

    def test_typed_variant_type_identity_namespace_is_independent(self):
        reflected = {
            "type_def": {
                "$id": "Outer",
                "members": type_def(
                    member("VariantReference", "Nested"),
                ),
            },
            "values": {
                "kind": "object",
                "value": {
                    "Nested": {
                        "kind": "typed_variant",
                        "value": {
                            "type_def": {"$ref": "Outer"},
                            "value": {"kind": "object", "value": {}},
                        },
                    },
                },
            },
        }
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(
                payload("nested-scope", "meshes[0]", reflected)
            )
        self.assertEqual(
            caught.exception.path,
            "meshes[0].extended_data.values.value.Nested."
            "value.type_def.$ref",
        )
        self.assertEqual(
            caught.exception.message,
            "unknown type identity 'Outer'",
        )

    def test_type_identity_markers_do_not_consume_extra_budget_nodes(self):
        recursive_type = {
            "$id": "Node",
            "members": type_def(
                member(
                    "Reference",
                    "Next",
                    reference_type={"$ref": "Node"},
                ),
            ),
        }
        budget = customization._Budget()
        context = customization._validate_type_def(
            recursive_type,
            "type_def",
            budget,
            0,
        )
        self.assertEqual(budget.nodes, 1)
        self.assertEqual(budget.allocation_bytes, 0)
        self.assertEqual(set(context.identities), {"Node"})

    def test_recursive_inline_type_has_no_finite_allocation_size(self):
        recursive_type = {
            "$id": "Loop",
            "members": type_def(
                member(
                    "Inline",
                    "Self",
                    reference_type={"$ref": "Loop"},
                ),
            ),
        }
        reflected = {
            "type_def": recursive_type,
            "values": {
                "kind": "object",
                "value": {"Self": {"kind": "object", "value": {}}},
            },
        }
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(
                payload("inline-cycle", "meshes[0]", reflected)
            )
        self.assertEqual(
            caught.exception.path,
            "meshes[0].extended_data.type_def.members[0]."
            "reference_type.$ref",
        )
        self.assertEqual(
            caught.exception.message,
            "inline type identity cycle has no finite size",
        )

    def test_referenced_identity_definition_is_size_checked(self):
        child_type = {
            "$id": "Huge",
            "members": type_def(
                member(
                    "UInt32",
                    "Values",
                    customization.MAX_REFLECTED_ALLOCATION_BYTES // 4 + 1,
                ),
            ),
        }
        reflected = {
            "type_def": type_def(
                member(
                    "Reference",
                    "Child",
                    reference_type=child_type,
                ),
            ),
            "values": {
                "kind": "object",
                "value": {"Child": {"kind": "null"}},
            },
        }
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(
                payload("huge-child", "meshes[0]", reflected)
            )
        self.assertEqual(
            caught.exception.path,
            "meshes[0].extended_data.type_def[0].reference_type."
            "members[0].array_width",
        )

    def test_compact_uint8_reference_arrays_roundtrip_unchanged(self):
        byte_type = type_def(member("UInt8", "UInt8"))
        for member_type in ("ReferenceToArray", "ArrayOfReferences"):
            with self.subTest(member_type=member_type):
                reflected = variant(
                    [member(member_type, "Pixels", reference_type=byte_type)],
                    {"Pixels": {"kind": "bytes", "value": "AAF//w=="}},
                )
                original = texture_payload("bytes", reflected)
                restored = customization.loads_payload(
                    customization.dumps_payload(original)
                )
                self.assertEqual(restored.to_dict(), original.to_dict())

    def test_pointer_arrays_require_canonical_lossless_shapes(self):
        object_value = {
            "kind": "object",
            "value": {"Value": {"kind": "signed", "value": 1}},
        }
        typed_value = {
            "kind": "typed_variant",
            "value": {
                "type_def": type_def(),
                "value": {"kind": "object", "value": {}},
            },
        }
        cases = (
            (
                member(
                    "ReferenceToArray",
                    "Items",
                    reference_type=type_def(member("Int32", "Value")),
                ),
                {"kind": "null"},
                "null array is not lossless; use an empty array or bytes",
            ),
            (
                member(
                    "ArrayOfReferences",
                    "Items",
                    reference_type=type_def(member("Int32", "Value")),
                ),
                {"kind": "array", "value": [object_value]},
                "one-element array wrapper is not canonical; "
                "use the scalar value",
            ),
            (
                member("ReferenceToVariantArray", "Items"),
                {"kind": "null"},
                "null variant array is not lossless; use an empty array",
            ),
            (
                member("ReferenceToVariantArray", "Items"),
                {"kind": "array", "value": [typed_value]},
                "one-element variant array wrapper is not canonical; "
                "use the scalar typed_variant",
            ),
        )
        for type_member, reflected_value, message in cases:
            with self.subTest(
                member_type=type_member["member_type"],
                kind=reflected_value["kind"],
            ):
                reflected = variant(
                    [type_member],
                    {"Items": reflected_value},
                )
                with self.assertRaises(
                    customization.CustomizationError
                ) as caught:
                    customization.dumps_payload(
                        payload("array-shape", "meshes[0]", reflected)
                    )
                self.assertEqual(
                    caught.exception.path,
                    "meshes[0].extended_data.values.value.Items",
                )
                self.assertEqual(caught.exception.message, message)

    def test_variant_array_fingerprint_ignores_graph_identity_labels(self):
        scalar_members = type_def(member("Int32", "Value"))
        recursive_members = type_def(
            member("Int32", "Value"),
            member(
                "Reference",
                "Next",
                reference_type={"$ref": "NodeA"},
            ),
        )
        cases = (
            (
                scalar_members,
                {"$id": "Scalar", "members": copy.deepcopy(scalar_members)},
                {"Value": {"kind": "signed", "value": 1}},
            ),
            (
                {"$id": "NodeA", "members": recursive_members},
                {
                    "$id": "NodeB",
                    "members": type_def(
                        member("Int32", "Value"),
                        member(
                            "Reference",
                            "Next",
                            reference_type={"$ref": "NodeB"},
                        ),
                    ),
                },
                {
                    "Value": {"kind": "signed", "value": 2},
                    "Next": {"kind": "null"},
                },
            ),
        )
        for first_type, second_type, fields in cases:
            with self.subTest(first_type=first_type):
                items = [
                    {
                        "kind": "typed_variant",
                        "value": {
                            "type_def": first_type,
                            "value": {
                                "kind": "object",
                                "value": copy.deepcopy(fields),
                            },
                        },
                    },
                    {
                        "kind": "typed_variant",
                        "value": {
                            "type_def": second_type,
                            "value": {
                                "kind": "object",
                                "value": copy.deepcopy(fields),
                            },
                        },
                    },
                ]
                reflected = variant(
                    [member("ReferenceToVariantArray", "Items")],
                    {"Items": {"kind": "array", "value": items}},
                )
                original = payload(
                    "variant-fingerprint",
                    "meshes[0]",
                    reflected,
                )
                restored = customization.loads_payload(
                    customization.dumps_payload(original)
                )
                self.assertEqual(restored.to_dict(), original.to_dict())

    def test_doubling_type_dags_have_bounded_fingerprint_and_size_work(self):
        def graph(prefix, member_type, leaf_members):
            node = {
                "$id": f"{prefix}63",
                "members": leaf_members,
            }
            for index in range(62, -1, -1):
                child_id = f"{prefix}{index + 1}"
                node = {
                    "$id": f"{prefix}{index}",
                    "members": type_def(
                        member(
                            member_type,
                            "Left",
                            reference_type=node,
                        ),
                        member(
                            member_type,
                            "Right",
                            reference_type={"$ref": child_id},
                        ),
                    ),
                }
            return node

        reference_graph = graph("R", "Reference", type_def())
        reference_context = customization._validate_type_def(
            reference_graph,
            "reference_type_def",
            customization._Budget(),
            0,
        )
        fingerprint = customization._type_definition_fingerprint(
            reference_graph,
            "reference_type_def",
            reference_context,
        )
        self.assertEqual(len(fingerprint), 16)

        zero_size_graph = graph("Z", "Inline", type_def())
        zero_size_context = customization._validate_type_def(
            zero_size_graph,
            "zero_size_type_def",
            customization._Budget(),
            0,
        )
        customization._check_type_graph_sizes(
            zero_size_graph,
            8,
            "zero_size_type_def",
            zero_size_context,
        )
        self.assertEqual(
            customization._checked_type_size(
                zero_size_graph,
                8,
                "zero_size_type_def",
                zero_size_context,
            ),
            0,
        )

        oversized_graph = graph(
            "O",
            "Inline",
            type_def(member("UInt8", "Value")),
        )
        oversized_context = customization._validate_type_def(
            oversized_graph,
            "oversized_type_def",
            customization._Budget(),
            0,
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization._check_type_graph_sizes(
                oversized_graph,
                8,
                "oversized_type_def",
                oversized_context,
            )
        self.assertEqual(
            caught.exception.message,
            "reflected object exceeds 64 MiB",
        )

    def test_compact_bytes_consume_one_node_and_their_byte_allocation(self):
        budget = customization._Budget()
        customization._validate_reflected_value(
            {"kind": "bytes", "value": "AAEC/w=="},
            "textures[0].extended_data.values.value.Pixels",
            budget,
            0,
        )
        self.assertEqual(budget.nodes, 1)
        self.assertEqual(budget.allocation_bytes, 4)

    def test_compact_bytes_reject_noncanonical_base64_at_value_path(self):
        invalid_values = (
            [0, -1],
            [0, True],
            [0, 256],
            [0, 1.0],
            [0, "1"],
            True,
            "not-base64",
            "AA",
            "AB==",
            "AA==\n",
        )
        for invalid in invalid_values:
            with self.subTest(invalid=invalid):
                with self.assertRaises(
                    customization.CustomizationError
                ) as caught:
                    customization._validate_reflected_value(
                        {"kind": "bytes", "value": invalid},
                        "pixels",
                        customization._Budget(),
                        0,
                    )
                expected_path = (
                    "pixels.value[1]"
                    if isinstance(invalid, list)
                    else "pixels.value"
                )
                self.assertEqual(caught.exception.path, expected_path)

    def test_indexed_texture_owners_survive_shared_blender_image(self):
        texture_fields = {
            "texture_type": 0,
            "width": 1,
            "height": 1,
            "encoding": 0,
            "sub_format": 0,
            "layout": {
                "bytes_per_pixel": 1,
                "shift_for_component": [0, 0, 0, 0],
                "bits_for_component": [8, 0, 0, 0],
            },
            "images": [],
        }
        reflected = variant(
            [member("Int8", "Mode")],
            {"Mode": {"kind": "signed", "value": 1}},
        )
        prepared = customization.CustomizationPayload(
            source_id="shared-image",
            owners=(
                customization.OwnerAssociation(
                    "textures[0]",
                    "First",
                    texture_fields,
                ),
                customization.OwnerAssociation(
                    "textures[1]",
                    "Second",
                    texture_fields,
                ),
            ),
            reflected_metadata={
                "textures[0].extended_data": reflected,
                "textures[1].extended_data": reflected,
            },
        )
        shared_image = FakeOwner()
        importer = SimpleNamespace(
            collection=FakeOwner(),
            meshes={},
            materials={},
            texture_images_by_index={
                0: shared_image,
                1: shared_image,
            },
            texture_cache={},
            armatures={},
            _imported_actions=[],
            context=SimpleNamespace(
                blend_data=SimpleNamespace(actions=[]),
            ),
            filepath="shared-image.gr2",
        )
        customization.attach_imported_customization(importer, prepared)
        stored = customization.payload_from_owner(shared_image)
        self.assertIsNotNone(stored)
        self.assertEqual(
            {owner.path for owner in stored.owners},
            {"textures[0]", "textures[1]"},
        )
        self.assertEqual(
            set(stored.reflected_metadata),
            {
                "textures[0].extended_data",
                "textures[1].extended_data",
            },
        )

    def test_compact_bytes_normalize_legacy_numeric_array_outward(self):
        legacy_value = {"kind": "bytes", "value": [0, 1, 2, 255]}
        budget = customization._Budget()
        customization._validate_reflected_value(
            legacy_value,
            "pixels",
            budget,
            0,
        )
        self.assertEqual(legacy_value["value"], "AAEC/w==")
        self.assertEqual(budget.allocation_bytes, 4)

        byte_type = type_def(member("UInt8", "UInt8"))
        reflected = variant(
            [
                member(
                    "ReferenceToArray",
                    "Pixels",
                    reference_type=byte_type,
                ),
            ],
            {"Pixels": {"kind": "bytes", "value": [0, 1, 2, 255]}},
        )
        encoded = customization.dumps_payload(
            texture_payload("legacy-bytes", reflected)
        )
        self.assertIn('"value":"AAEC/w=="', encoded)

    def test_compact_bytes_enforce_blob_limit(self):
        with mock.patch.object(customization, "MAX_BLOB_BYTES", 2):
            with self.assertRaises(customization.CustomizationError) as caught:
                customization._validate_reflected_value(
                    {"kind": "bytes", "value": "AAEC"},
                    "pixels",
                    customization._Budget(),
                    0,
                )
        self.assertEqual(caught.exception.path, "pixels.value")

    def test_compact_bytes_require_exact_scalar_uint8_reference_type(self):
        noncanonical_extra = type_def(member("UInt8", "UInt8"))
        noncanonical_extra[0]["extra"] = [1, 0, 0]
        invalid_types = (
            member("UInt8", "Pixels"),
            member(
                "ReferenceToArray",
                "Pixels",
                reference_type=type_def(member("UInt8", "Byte")),
            ),
            member(
                "ReferenceToArray",
                "Pixels",
                reference_type=type_def(member("UInt8", "UInt8", 2)),
            ),
            member(
                "ReferenceToArray",
                "Pixels",
                reference_type=noncanonical_extra,
            ),
            member(
                "ReferenceToArray",
                "Pixels",
                reference_type=type_def(member("NormalUInt8", "UInt8")),
            ),
            member(
                "ReferenceToArray",
                "Pixels",
                reference_type=type_def(
                    member("UInt8", "UInt8"),
                    member("UInt8", "Second"),
                ),
            ),
        )
        for invalid_member in invalid_types:
            with self.subTest(member_type=invalid_member["member_type"]):
                reflected = variant(
                    [invalid_member],
                    {"Pixels": {"kind": "bytes", "value": "AP8="}},
                )
                with self.assertRaises(customization.CustomizationError) as caught:
                    customization.dumps_payload(
                        texture_payload("bytes", reflected)
                    )
                self.assertEqual(
                    caught.exception.path,
                    "textures[0].extended_data.values.value.Pixels",
                )

    def test_fixed_array_width_and_member_presence_are_enforced(self):
        reflected = variant(
            [member("UInt16", "Channels", 2)],
            {"Channels": {"kind": "array", "value": [{"kind": "unsigned", "value": 1}]}},
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.dumps_payload(payload("a", "materials[0]", reflected))
        self.assertEqual(caught.exception.path, "materials[0].extended_data.values.value.Channels")

    def test_invalid_edit_does_not_mutate_stored_payload(self):
        reflected = variant(
            [member("Int8", "Mode")],
            {"Mode": {"kind": "signed", "value": 1}},
        )
        owner = FakeOwner()
        customization.store_payload(owner, payload("a", "meshes[0]", reflected))
        before = owner[customization.CUSTOMIZATION_PROPERTY]
        with self.assertRaises(customization.CustomizationError):
            customization.set_reflected_value(
                owner,
                "meshes[0].extended_data",
                ("Mode",),
                {"kind": "signed", "value": 300},
            )
        self.assertEqual(owner[customization.CUSTOMIZATION_PROPERTY], before)

    def test_raw_curve_fields_roundtrip_without_reencoding(self):
        projection = native_projection()
        transform_track = projection["owners"]["track_groups"][0][
            "transform_tracks"
        ][0]
        vector_track = projection["owners"]["track_groups"][0][
            "vector_tracks"
        ][0]
        transform_track["raw_position_curve"] = raw_curve(
            "DaIdentity",
            {"dimension": 3},
            degree=0,
        )
        transform_track["raw_orientation_curve"] = raw_curve(
            "D4Constant32f",
            {"controls": [0.0, 0.0, 0.0, 1.0]},
            degree=0,
        )
        transform_track["raw_scale_shear_curve"] = raw_curve(
            "D9i1K16uC16u",
            {
                "one_over_knot_scale_trunc": 0,
                "control_scale": 1.0,
                "control_offset": 0.0,
                "knots_controls": [0, 65535],
            },
        )
        vector_track["raw_value_curve"] = raw_curve(
            "DaK8uC8u",
            {
                "one_over_knot_scale_trunc": 3,
                "control_scale_offsets": [1.0, 0.0, 1.0, 0.0],
                "knots_controls": [0, 127, 255],
            },
        )
        prepared = customization.prepare_customization_projection(projection)
        roundtripped = customization.loads_payload(
            customization.dumps_payload(prepared)
        )
        owners = {owner.path: owner for owner in roundtripped.owners}
        self.assertEqual(
            owners[transform_track["path"]].extra_fields[
                "raw_scale_shear_curve"
            ],
            transform_track["raw_scale_shear_curve"],
        )
        self.assertEqual(
            owners[vector_track["path"]].extra_fields["raw_value_curve"],
            vector_track["raw_value_curve"],
        )

    def test_invalid_raw_curve_member_reports_exact_owner_path(self):
        projection = native_projection()
        vector_track = projection["owners"]["track_groups"][0][
            "vector_tracks"
        ][0]
        vector_track["raw_value_curve"] = raw_curve(
            "DaK8uC8u",
            {
                "one_over_knot_scale_trunc": 3,
                "control_scale_offsets": [1.0, 0.0],
                "knots_controls": [0, 256],
            },
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "track_groups[0].vector_tracks[0].raw_value_curve."
            "data.DaK8uC8u.knots_controls[1]",
        )

    def test_invalid_mesh_binding_bound_reports_exact_owner_path(self):
        projection = native_projection()
        projection["owners"]["meshes"][0]["bone_bindings"][0][
            "obb_max"
        ][2] = "invalid"
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "meshes[0].bone_bindings[0].obb_max[2]",
        )

    def test_invalid_binding_triangle_reports_exact_owner_path(self):
        projection = native_projection()
        projection["owners"]["meshes"][0]["bone_bindings"][0][
            "triangle_indices"
        ][1] = -1
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "meshes[0].bone_bindings[0].triangle_indices[1]",
        )

    def test_invalid_skeleton_lod_type_reports_exact_owner_path(self):
        projection = native_projection()
        projection["owners"]["skeletons"][0]["lod_type"] = "Estimated"
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "skeletons[0].lod_type",
        )

    def test_source_metadata_container_roundtrips_exactly_in_extra_fields(self):
        projection = native_projection()
        prepared = customization.prepare_customization_projection(projection)
        restored = customization.loads_payload(
            customization.dumps_payload(prepared)
        )
        self.assertEqual(
            restored.extra_fields["source_metadata"],
            projection["source_metadata"],
        )

        projection["source_metadata"] = {
            "art_tool_info": None,
            "exporter_info": None,
        }
        prepared = customization.prepare_customization_projection(projection)
        self.assertEqual(
            prepared.extra_fields["source_metadata"],
            projection["source_metadata"],
        )

    def test_source_metadata_schema_failure_reports_exact_member_path(self):
        projection = native_projection()
        del projection["source_metadata"]["exporter_info"]["customization"]
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "source_metadata.exporter_info.customization",
        )

        projection = native_projection()
        projection["source_metadata"]["exporter_info"][
            "customization"
        ] = "17"
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "source_metadata.exporter_info.customization",
        )

    def test_action_fingerprint_detects_handles_and_disables_modifier_passthrough(self):
        action, curve, point = fake_action()
        customization.store_action_fingerprint(action)
        self.assertTrue(customization.action_edit_state(action).unchanged)

        point.handle_right = (1.5, 3.0)
        state = customization.action_edit_state(action)
        self.assertFalse(state.regenerate_all)
        self.assertEqual(
            state.edited_curves,
            frozenset({("Root", "position")}),
        )

        customization.store_action_fingerprint(action)
        curve.modifiers.append(
            SimpleNamespace(type="NOISE", bl_rna=None)
        )
        self.assertTrue(
            customization.action_edit_state(action).regenerate_all
        )

    def test_action_range_edit_forces_raw_transform_regeneration(self):
        action, _curve, _point = fake_action()
        customization.store_action_fingerprint(action)
        action.frame_end = 20.0
        state = customization.action_edit_state(action)
        self.assertFalse(state.unchanged)
        self.assertTrue(state.regenerate_all)

    def test_runtime_source_fps_and_frame_start_are_fingerprinted(self):
        action, _curve, _point = fake_action()
        action["gr2_source_fps"] = 30.0
        action["gr2_frame_start"] = 1
        action["gr2_runtime_exact_playback"] = True
        customization.store_action_fingerprint(action)

        action["gr2_source_fps"] = 60.0
        self.assertTrue(
            customization.action_edit_state(action).regenerate_all
        )
        customization.store_action_fingerprint(action)

        action["gr2_frame_start"] = 2
        self.assertTrue(
            customization.action_edit_state(action).regenerate_all
        )

    def test_sampled_points_and_layer_state_are_fingerprinted(self):
        action, curve, _point = fake_action()
        sampled_point = SimpleNamespace(co=(1.0, 2.0))
        curve.keyframe_points = []
        curve.sampled_points = [sampled_point]
        layer = SimpleNamespace(
            name="Layer",
            mute=False,
            influence=1.0,
            mix_mode="REPLACE",
            strips=[],
        )
        action.layers = [layer]
        customization.store_action_fingerprint(action)

        sampled_point.co = (1.0, 3.0)
        state = customization.action_edit_state(action)
        self.assertEqual(
            state.edited_curves,
            frozenset({("Root", "position")}),
        )
        customization.store_action_fingerprint(action)

        layer.mute = True
        state = customization.action_edit_state(action)
        self.assertTrue(state.regenerate_all)

    def test_metadata_key_edit_is_scoped_to_exact_raw_curve_owner(self):
        projection = native_projection()
        transform_track = projection["owners"]["track_groups"][0][
            "transform_tracks"
        ][0]
        transform_track["position_keys"] = [
            {"time": 0.0, "value": [0.0, 0.0, 0.0]}
        ]
        transform_track["raw_position_curve"] = raw_curve(
            "DaIdentity",
            {"dimension": 3},
            degree=0,
        )
        prepared = customization.prepare_customization_projection(projection)
        action, _curve, _point = fake_action()
        customization.store_payload(action, prepared)
        customization.store_action_fingerprint(action)

        document = prepared.to_dict()
        for owner in document["owners"]:
            if owner["path"] == transform_track["path"]:
                owner["position_keys"][0]["value"][0] = 1.0
                break
        customization.store_payload(
            action,
            customization.CustomizationPayload.from_dict(document),
        )
        state = customization.action_edit_state(action)
        self.assertEqual(
            state.edited_owner_curves,
            frozenset({(transform_track["path"], "position")}),
        )
        self.assertFalse(state.regenerate_all)

    def test_namespaced_remap_keeps_same_local_owner_from_two_sources(self):
        first = payload(
            "a",
            "meshes[0]",
            variant([member("Int8", "Mode")], {"Mode": {"kind": "signed", "value": 1}}),
        )
        second = payload(
            "b",
            "meshes[0]",
            variant([member("Int8", "Mode")], {"Mode": {"kind": "signed", "value": 2}}),
        )
        result = customization.collect_reflected_metadata(
            (first, second),
            {
                ("a", "meshes[0]"): ("meshes[0]",),
                ("b", "meshes[0]"): ("meshes[1]",),
            },
        )
        self.assertEqual(result["meshes[0].extended_data"]["values"]["value"]["Mode"]["value"], 1)
        self.assertEqual(result["meshes[1].extended_data"]["values"]["value"]["Mode"]["value"], 2)

    def test_external_model_skeleton_association_is_preserved_unresolved(self):
        projection = native_projection()
        projection["owners"]["skeletons"] = []
        projection["models"][0]["skeleton_index"] = None
        projection["models"][0]["skeleton_source_name"] = "grannyRootBone"

        prepared = customization.prepare_customization_projection(projection)
        restored = customization.loads_payload(
            customization.dumps_payload(
                prepared,
                max_bytes=customization.MAX_TOTAL_METADATA_BYTES,
            )
        )

        self.assertIsNone(restored.models[0].skeleton_index)
        self.assertEqual(
            restored.models[0].skeleton_source_name,
            "grannyRootBone",
        )

    def test_external_animation_group_association_is_preserved_unresolved(self):
        projection = native_projection()
        projection["owners"]["track_groups"] = []
        animation = projection["owners"]["animations"][0]
        animation["track_group_indices"] = [None]
        animation["track_group_source_names"] = ["grannyRootBone"]

        prepared = customization.prepare_customization_projection(projection)
        self.assertEqual(
            customization._animation_group_indices(prepared),
            {0: []},
        )
        restored = customization.loads_payload(
            customization.dumps_payload(
                prepared,
                max_bytes=customization.MAX_TOTAL_METADATA_BYTES,
            )
        )
        animation_owner = next(
            owner for owner in restored.owners
            if owner.path == "animations[0]"
        )
        self.assertEqual(
            animation_owner.extra_fields["track_group_indices"],
            [None],
        )
        self.assertEqual(
            animation_owner.extra_fields["track_group_source_names"],
            ["grannyRootBone"],
        )

    def test_model_tables_are_returned_per_source_in_first_seen_order(self):
        first = customization.CustomizationPayload(
            source_id="a",
            source_name="a.gr2",
            owners=(customization.OwnerAssociation("file"),),
            models=(customization.ModelAssociation("A", 0, (0,)),),
        )
        second = customization.CustomizationPayload(
            source_id="b",
            source_name="b.gr2",
            owners=(customization.OwnerAssociation("file"),),
            models=(customization.ModelAssociation("B", None, (0,)),),
        )
        tables = customization.collect_model_associations((first, second, first))
        self.assertEqual([(source, models[0].name) for source, models in tables], [("a", "A"), ("b", "B")])

    def test_unknown_payload_fields_survive_file_transfer(self):
        source = FakeOwner()
        target = FakeOwner()
        customization.store_payload(
            source,
            customization.CustomizationPayload(
                source_id="a",
                source_name="a.gr2",
                owners=(customization.OwnerAssociation("file"),),
                extra_fields={"vendor_future": {"enabled": True}},
            ),
        )
        customization.transfer_file_payload(source, target)
        transferred = customization.payload_from_owner(target)
        self.assertEqual(transferred.extra_fields["vendor_future"], {"enabled": True})

    def test_decoder_recursion_is_reported_as_customization_error(self):
        raw = "[" * 2000 + "]" * 2000
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.loads_payload(raw, "file.customization")
        self.assertEqual(caught.exception.path, "file.customization")

    def test_bone_fidelity_fields_roundtrip_and_validate_exact_matrix_path(self):
        projection = native_projection()
        prepared = customization.prepare_customization_projection(projection)
        bone = next(
            owner
            for owner in prepared.owners
            if owner.path == "skeletons[0].bones[0]"
        )
        self.assertEqual(
            bone.extra_fields,
            {
                key: copy.deepcopy(value)
                for key, value in projection["owners"]["skeletons"][0][
                    "bones"
                ][0].items()
                if key not in {"path", "name"}
            },
        )
        restored = customization.loads_payload(
            customization.dumps_payload(prepared)
        )
        restored_bone = next(
            owner
            for owner in restored.owners
            if owner.path == "skeletons[0].bones[0]"
        )
        self.assertEqual(restored_bone.extra_fields, bone.extra_fields)

        malformed = native_projection()
        malformed["owners"]["skeletons"][0]["bones"][0][
            "inverse_world_4x4"
        ][2][3] = float("inf")
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(malformed)
        self.assertEqual(
            caught.exception.path,
            "skeletons[0].bones[0].inverse_world_4x4[2][3]",
        )

    def test_bone_attachments_use_source_indices_not_blender_order(self):
        projection = native_projection()
        projection["owners"]["skeletons"][0]["bones"].append(
            bone_owner("skeletons[0].bones[1]", "Child", 0, 1.0)
        )
        first = FakeOwner()
        first.name = "Child"
        first["gr2_source_bone_index"] = 1
        second = FakeOwner()
        second.name = "Root"
        second["gr2_source_bone_index"] = 0
        armature = FakeOwner()
        armature.name = "Rig"
        armature.data = SimpleNamespace(bones=[first, second])
        collection = FakeOwner()
        importer = SimpleNamespace(
            collection=collection,
            meshes={},
            materials={},
            texture_cache={},
            armatures={0: armature},
            _imported_actions=[],
            context=SimpleNamespace(
                blend_data=SimpleNamespace(actions=[]),
            ),
            filepath="identity.gr2",
        )

        customization.attach_imported_customization(
            importer,
            customization.prepare_customization_projection(projection),
        )

        self.assertEqual(
            customization.payload_from_owner(first).owners[0].path,
            "skeletons[0].bones[1]",
        )
        self.assertEqual(
            customization.payload_from_owner(second).owners[0].path,
            "skeletons[0].bones[0]",
        )

    def test_canonical_material_graph_roundtrips_with_exact_byte_path(self):
        projection = native_projection()
        texture = {
            "name": "dragon.dds",
            "texture_type": 0,
            "width": 1,
            "height": 1,
            "encoding": 1,
            "sub_format": 0,
            "layout": {
                "bytes_per_pixel": 4,
                "shift_for_component": [0, 8, 16, 24],
                "bits_for_component": [8, 8, 8, 8],
            },
            "images": [{
                "mip_levels": [{
                    "stride": 4,
                    "pixel_bytes_base64": "AQIDBA==",
                }],
            }],
        }
        projection["owners"]["materials"] = [{
            "path": "materials[0]",
            "name": "Parent",
            "maps": [{
                "usage": "Diffuse Color",
                "texture": None,
                "material": {
                    "name": "Child",
                    "maps": [],
                    "texture": texture,
                },
            }],
            "texture": None,
        }]
        prepared = customization.prepare_customization_projection(projection)
        material = next(
            owner
            for owner in prepared.owners
            if owner.path == "materials[0]"
        )
        restored = customization.loads_payload(
            customization.dumps_payload(prepared)
        )
        restored_material = next(
            owner
            for owner in restored.owners
            if owner.path == "materials[0]"
        )
        self.assertEqual(
            restored_material.extra_fields,
            material.extra_fields,
        )

        malformed = copy.deepcopy(projection)
        malformed["owners"]["materials"][0]["maps"][0]["material"][
            "texture"
        ]["images"][0]["mip_levels"][0]["pixel_bytes_base64"] = "not/base64!"
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(malformed)
        self.assertEqual(
            caught.exception.path,
            "materials[0].maps[0].material.texture.images[0]."
            "mip_levels[0].pixel_bytes_base64",
        )

    def test_mesh_material_source_index_error_reports_exact_binding_path(self):
        projection = copy.deepcopy(native_projection())
        projection["owners"]["meshes"][0]["material_indices"] = [True]
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "meshes[0].material_indices[0]",
        )

    def test_empty_material_map_usage_matches_native_contract(self):
        projection = native_projection()
        projection["owners"]["materials"] = [{
            "path": "materials[0]",
            "name": "",
            "maps": [{
                "usage": "",
                "texture": None,
                "material": None,
            }],
            "texture": None,
        }]
        prepared = customization.prepare_customization_projection(projection)
        material = next(
            owner
            for owner in prepared.owners
            if owner.path == "materials[0]"
        )
        self.assertEqual(material.extra_fields["maps"][0]["usage"], "")

    def test_material_rename_is_separate_from_graph_edit_fingerprint(self):
        owner = FakeOwner()
        owner.name = "Imported.001"
        customization.store_material_state_fingerprint(owner)
        baseline = customization.material_state_fingerprint(owner)
        self.assertFalse(customization.material_name_was_edited(owner))

        owner.name = "Renamed"
        self.assertEqual(
            customization.material_state_fingerprint(owner),
            baseline,
        )
        self.assertTrue(customization.material_name_was_edited(owner))
        customization.refresh_material_state_fingerprint(owner)
        self.assertTrue(customization.material_name_was_edited(owner))
        self.assertEqual(
            owner[customization.MATERIAL_IMPORTED_NAME_PROPERTY],
            "Imported.001",
        )

    def test_bone_rename_does_not_discard_source_bind_fidelity(self):
        root = FakeOwner()
        root.name = "Root"
        root.parent = None
        root.matrix_local = [[1.0, 0.0], [0.0, 1.0]]
        root[customization.SOURCE_BONE_INDEX_PROPERTY] = 0
        child = FakeOwner()
        child.name = "Child"
        child.parent = root
        child.matrix_local = [[1.0, 0.0], [0.0, 1.0]]
        child[customization.SOURCE_BONE_INDEX_PROPERTY] = 1
        armature = FakeOwner()
        armature.data = SimpleNamespace(bones=[root, child])

        baseline = customization.armature_state_fingerprint(armature)
        root.name = "RenamedRoot"
        child.name = "RenamedChild"
        self.assertEqual(
            customization.armature_state_fingerprint(armature),
            baseline,
        )

        child.parent = None
        self.assertNotEqual(
            customization.armature_state_fingerprint(armature),
            baseline,
        )

    def test_native_projection_flattens_nested_owners_and_has_stable_namespace(self):
        first = customization.prepare_customization_projection(native_projection())
        second = customization.prepare_customization_projection(native_projection())
        self.assertEqual(first.source_id, second.source_id)
        self.assertEqual(len(first.source_id), 64)
        self.assertEqual(
            {owner.path for owner in first.owners},
            {
                "file",
                "models[0]",
                "meshes[0]",
                "skeletons[0]",
                "skeletons[0].bones[0]",
                "track_groups[0]",
                "track_groups[0].transform_tracks[0]",
                "track_groups[0].vector_tracks[0]",
                "track_groups[0].text_tracks[0]",
                "animations[0]",
            },
        )
        restored = customization.loads_payload(customization.dumps_payload(first))
        self.assertEqual(restored.extra_fields["vendor_future"], {"enabled": True})

    def test_vector_track_dimension_error_reports_exact_owner_member_path(self):
        projection = copy.deepcopy(native_projection())
        projection["owners"]["track_groups"][0]["vector_tracks"][0]["keys"][0]["value"] = [1.0]
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "track_groups[0].vector_tracks[0].keys[0].value",
        )

    def test_one_source_owner_can_fan_out_without_losing_unknown_fields(self):
        source = payload(
            "a",
            "meshes[0]",
            variant(
                [member("Int8", "Mode")],
                {"Mode": {"kind": "signed", "value": 1}},
            ),
        )
        result = customization.collect_reflected_metadata(
            (source,),
            {("a", "meshes[0]"): ("meshes[0]", "meshes[1]")},
        )
        self.assertEqual(
            result["meshes[0].extended_data"],
            result["meshes[1].extended_data"],
        )

    def test_flat_row_major_transform_is_canonicalized(self):
        projection = copy.deepcopy(native_projection())
        projection["owners"]["track_groups"][0]["initial_placement"][
            "scale_shear"
        ] = [1.0, 0.0, 0.0, 0.0, 1.0, 0.0, 0.0, 0.0, 1.0]
        prepared = customization.prepare_customization_projection(projection)
        group = next(
            owner
            for owner in prepared.owners
            if owner.path == "track_groups[0]"
        )
        self.assertEqual(
            group.extra_fields["initial_placement"]["scale_shear"],
            [
                [1.0, 0.0, 0.0],
                [0.0, 1.0, 0.0],
                [0.0, 0.0, 1.0],
            ],
        )

    def test_missing_group_reference_reports_exact_animation_member(self):
        projection = copy.deepcopy(native_projection())
        projection["owners"]["animations"][0]["track_group_indices"] = [99]
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.prepare_customization_projection(projection)
        self.assertEqual(
            caught.exception.path,
            "animations[0].track_group_indices[0]",
        )

    def test_model_initial_placement_conflict_is_not_hidden_by_dataclass_equality(self):
        first_model = customization.ModelAssociation(
            "Model",
            0,
            (0,),
            {
                "initial_placement": {
                    "flags": 0,
                    "position": [0.0, 0.0, 0.0],
                    "orientation": [0.0, 0.0, 0.0, 1.0],
                    "scale_shear": [
                        [1.0, 0.0, 0.0],
                        [0.0, 1.0, 0.0],
                        [0.0, 0.0, 1.0],
                    ],
                },
            },
        )
        second_model = copy.deepcopy(first_model)
        second_model.extra_fields["initial_placement"]["position"][0] = 2.0
        first = customization.CustomizationPayload(
            source_id="shared",
            models=(first_model,),
        )
        second = customization.CustomizationPayload(
            source_id="shared",
            models=(second_model,),
        )
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.collect_model_associations((first, second))
        self.assertEqual(caught.exception.path, "sources.shared.models")

    def test_collect_payloads_merges_unique_owner_content_per_source(self):
        first_owner = FakeOwner()
        second_owner = FakeOwner()
        customization.store_payload(
            first_owner,
            payload("shared", "meshes[0]", variant([], {})),
        )
        customization.store_payload(
            second_owner,
            payload("shared", "meshes[1]", variant([], {})),
        )
        collected = customization.collect_payloads(
            (first_owner, second_owner)
        )
        self.assertEqual(len(collected), 1)
        self.assertEqual(
            {owner.path for owner in collected[0].owners},
            {"meshes[0]", "meshes[1]"},
        )

    def test_collect_payloads_does_not_deepcopy_for_every_duplicate_owner(self):
        encoded = customization.dumps_payload(
            payload("shared", "meshes[0]", variant([], {}))
        )
        owners = [FakeOwner() for _ in range(100)]
        for owner in owners:
            owner[customization.CUSTOMIZATION_PROPERTY] = encoded

        with mock.patch.object(
            customization,
            "_merged_payload",
            wraps=customization._merged_payload,
        ) as merge_mock:
            collected = customization.collect_payloads(owners)

        self.assertEqual(len(collected), 1)
        merge_mock.assert_not_called()

    def test_single_animation_without_action_remains_on_collection_fallback(self):
        collection = FakeOwner()
        importer = SimpleNamespace(
            collection=collection,
            meshes={},
            materials={},
            texture_cache={},
            armatures={},
            _imported_actions=[],
            context=SimpleNamespace(
                blend_data=SimpleNamespace(actions=[]),
            ),
            filepath="identity.gr2",
        )
        prepared = customization.prepare_customization_projection(
            native_projection()
        )
        customization.attach_imported_customization(importer, prepared)
        stored = customization.payload_from_owner(collection)
        self.assertIn(
            "animations[0]",
            {owner.path for owner in stored.owners},
        )
        self.assertIn(
            "track_groups[0]",
            {owner.path for owner in stored.owners},
        )

    def test_external_animation_action_retains_file_source_metadata(self):
        action = FakeOwner()
        action["gr2_animation_path"] = "identity.gr2"
        action["gr2_animation_index"] = 0
        context = SimpleNamespace(
            blend_data=SimpleNamespace(actions=[action]),
        )
        prepared = customization.prepare_customization_projection(
            native_projection()
        )
        customization.attach_animation_customization(
            context,
            "identity.gr2",
            prepared,
            actions=[action],
        )
        stored = customization.payload_from_owner(action)
        self.assertIn("file", {owner.path for owner in stored.owners})
        self.assertEqual(
            stored.extra_fields["source_metadata"],
            prepared.extra_fields["source_metadata"],
        )
        self.assertEqual(stored.export_options, prepared.export_options)
        self.assertEqual(stored.models, ())
        self.assertEqual(
            action[customization.SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY],
            "Fake",
        )
        action.name = "Renamed"
        customization.attach_animation_customization(
            context,
            "identity.gr2",
            prepared,
            actions=[action],
        )
        self.assertEqual(
            action[customization.SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY],
            "Fake",
        )

    def test_export_document_keeps_rigid_bounds_and_null_material(self):
        mesh = parser.MeshData(
            name="Rigid",
            positions=[(0.0, 0.0, 0.0)],
            bone_bindings=[3],
            bone_binding_bounds=[{
                "obb_min": [-1.0, -2.0, -3.0],
                "obb_max": [1.0, 2.0, 3.0],
                "triangle_indices": [0, 0],
            }],
            material_indices=[-1],
            skeleton_index=0,
        )
        document = parser.Gr2Writer()._document(
            "roundtrip.gr2",
            parser.Gr2Data(meshes=[mesh]),
        )
        exported = document["meshes"][0]
        self.assertEqual(exported["bone_indices"], [])
        self.assertEqual(exported["bone_weights"], [])
        self.assertEqual(exported["bone_bindings"], [3])
        self.assertEqual(
            exported["bone_binding_bounds"],
            mesh.bone_binding_bounds,
        )
        self.assertEqual(exported["material_indices"], [-1])

    def test_export_document_preserves_source_skeleton_lod_type(self):
        source = parser.Skeleton(name="Rig", lod_type=1)
        created = parser.Skeleton(name="New")
        document = parser.Gr2Writer()._document(
            "skeletons.gr2",
            parser.Gr2Data(skeletons=[source, created]),
        )
        self.assertEqual(document["skeletons"][0]["lod_type"], 1)
        self.assertNotIn("lod_type", document["skeletons"][1])

    def test_export_document_preserves_source_bone_inverse_and_lod_error(self):
        inverse = [
            [1.0, 0.0, 0.0, 0.0],
            [0.0, 1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0, 0.0],
            [-2.0, 3.0, -4.0, 1.0],
        ]
        source = parser.Bone(
            name="Root",
            inverse_world_transform=inverse,
            lod_error=0.75,
        )
        created = parser.Bone(name="Created")
        document = parser.Gr2Writer()._document(
            "bones.gr2",
            parser.Gr2Data(
                skeletons=[
                    parser.Skeleton(
                        name="Rig",
                        bones=[source, created],
                    )
                ]
            ),
        )
        bones = document["skeletons"][0]["bones"]
        self.assertEqual(bones[0]["inverse_world_4x4"], inverse)
        self.assertEqual(bones[0]["lod_error"], 0.75)
        self.assertNotIn("inverse_world_4x4", bones[1])
        self.assertNotIn("lod_error", bones[1])

    def test_export_document_uses_canonical_material_graph_exclusively(self):
        texture = {
            "texture_type": "ColorMap",
            "width": 0,
            "height": 0,
            "encoding": "Raw",
            "sub_format": 0,
            "from_file_name": "dragon.dds",
            "layout": {
                "bytes_per_pixel": 4,
                "shift_for_component": [0, 8, 16, 24],
                "bits_for_component": [8, 8, 8, 8],
            },
            "images": [],
            "extended_data": None,
        }
        graph = parser.Material(
            name="water_dragon",
            texture_maps={"diffuse": "must-not-leak.dds"},
            maps=[],
            texture=texture,
        )
        legacy = parser.Material(
            name="new",
            texture_maps={"diffuse": "new.dds"},
        )
        document = parser.Gr2Writer()._document(
            "materials.gr2",
            parser.Gr2Data(materials=[graph, legacy]),
        )
        self.assertEqual(
            document["materials"][0],
            {
                "name": "water_dragon",
                "maps": [],
                "texture": texture,
            },
        )
        self.assertEqual(
            document["materials"][1],
            {
                "name": "new",
                "texture_maps": {"diffuse": "new.dds"},
                "diffuse_color": [1.0, 1.0, 1.0, 1.0],
                "metallic": 0.0,
                "roughness": 0.5,
            },
        )

    def test_mesh_fingerprint_tracks_geometry_weights_bind_and_modifiers(self):
        groups = [
            SimpleNamespace(index=0, name="Root"),
            SimpleNamespace(index=1, name="Spine"),
        ]
        vertices = [
            SimpleNamespace(
                co=[0.0, 0.0, 0.0],
                groups=[
                    SimpleNamespace(group=0, weight=0.25),
                    SimpleNamespace(group=1, weight=0.75),
                ],
            ),
            SimpleNamespace(
                co=[1.0, 0.0, 0.0],
                groups=[SimpleNamespace(group=0, weight=1.0)],
            ),
        ]
        owner = FakeOwner()
        owner.data = SimpleNamespace(
            vertices=vertices,
            polygons=[SimpleNamespace(vertices=(0, 1, 0))],
            edges=[SimpleNamespace(vertices=(0, 1))],
        )
        owner.vertex_groups = groups
        owner.modifiers = []
        baseline = customization.mesh_state_fingerprint(owner)

        vertices[0].groups[0].weight *= 2.0
        vertices[0].groups[1].weight *= 2.0
        self.assertEqual(
            customization.mesh_state_fingerprint(owner),
            baseline,
        )
        vertices[1].co[0] = 2.0
        geometry_changed = customization.mesh_state_fingerprint(owner)
        self.assertNotEqual(geometry_changed, baseline)
        vertices[1].co[0] = 1.0
        owner["gr2_rigid_bind_matrix4x4"] = list(range(16))
        self.assertNotEqual(
            customization.mesh_state_fingerprint(owner),
            baseline,
        )
        del owner["gr2_rigid_bind_matrix4x4"]
        owner.modifiers = [
            SimpleNamespace(
                name="Mirror",
                type="MIRROR",
                show_viewport=True,
                show_render=True,
            )
        ]
        self.assertNotEqual(
            customization.mesh_state_fingerprint(owner),
            baseline,
        )

    def test_store_mesh_fingerprint_records_post_bind_baseline(self):
        owner = FakeOwner()
        owner.data = SimpleNamespace(
            vertices=[SimpleNamespace(co=[0.0, 0.0, 0.0], groups=[])],
            polygons=[],
            edges=[],
        )
        owner.vertex_groups = []
        owner.modifiers = []
        customization.store_mesh_state_fingerprint(owner)
        self.assertEqual(
            owner[customization.MESH_STATE_FINGERPRINT_PROPERTY],
            customization.mesh_state_fingerprint(owner),
        )

    def test_merge_rejects_conflicting_owner_extra_fields(self):
        target = FakeOwner()
        first = customization.CustomizationPayload(
            source_id="same",
            owners=(
                customization.OwnerAssociation(
                    "skeletons[0]",
                    "Rig",
                    {"lod_type": 0},
                ),
            ),
        )
        second = customization.CustomizationPayload(
            source_id="same",
            owners=(
                customization.OwnerAssociation(
                    "skeletons[0]",
                    "Rig",
                    {"lod_type": 1},
                ),
            ),
        )
        customization.store_payload(target, first)
        with self.assertRaises(customization.CustomizationError) as caught:
            customization.merge_payload(target, second)
        self.assertEqual(caught.exception.path, "skeletons[0]")

    def test_explicit_platform_options_resolve_conflicting_source_defaults(self):
        first_owner = FakeOwner()
        second_owner = FakeOwner()
        first = payload("a", "meshes[0]", variant([], {}))
        first.export_options = customization.ExportOptions(4, True, "none")
        second = payload("b", "meshes[0]", variant([], {}))
        second.export_options = customization.ExportOptions(8, False, "oodle1")
        customization.store_payload(first_owner, first)
        customization.store_payload(second_owner, second)
        with mock.patch.object(
            customization,
            "payload_from_owner",
            side_effect=AssertionError("explicit options must not decode metadata"),
        ):
            resolved = customization.resolve_export_options(
                (first_owner, second_owner),
                pointer_size=8,
                little_endian=True,
                compression="none",
            )
        self.assertEqual(resolved, customization.ExportOptions(8, True, "none"))


if __name__ == "__main__":
    unittest.main()
