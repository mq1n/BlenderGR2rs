"""Focused Blender 5.2 GR2 scale/axis and idempotence probe."""

from __future__ import annotations

import math
from pathlib import Path
import sys
import tempfile

import bpy
from mathutils import Vector


BLENDER_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for module_name in tuple(sys.modules):
    if module_name == "BlenderGR2rs" or module_name.startswith("BlenderGR2rs."):
        del sys.modules[module_name]
sys.path.insert(0, str(BLENDER_PLUGIN_ROOT))

from BlenderGR2rs import gr2_native  # noqa: E402
from BlenderGR2rs import gr2_addon_state  # noqa: E402
from BlenderGR2rs.gr2_exporter import export_gr2  # noqa: E402
from BlenderGR2rs.gr2_importer import import_gr2  # noqa: E402


__all__ = ["main"]


SOURCE_VERTICES = (
    (-0.50098, 0.27529, -0.98757),
    (0.625, -0.375, 0.125),
    (0.125, 0.875, 0.625),
)
TOLERANCE = 1.0e-5


def _reset_scene() -> None:
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in tuple(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for datablocks in (
        bpy.data.meshes,
        bpy.data.armatures,
        bpy.data.materials,
        bpy.data.actions,
    ):
        for datablock in tuple(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)


def _create_source_mesh() -> bpy.types.Object:
    mesh = bpy.data.meshes.new("CoordinateMeshData")
    mesh.from_pydata(SOURCE_VERTICES, (), ((0, 1, 2),))
    mesh.update()
    mesh.polygons[0].use_smooth = True
    material = bpy.data.materials.new("CoordinateMaterial")
    mesh.materials.append(material)
    mesh.polygons[0].material_index = 0
    obj = bpy.data.objects.new("CoordinateMesh", mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj
def _create_source_armature() -> bpy.types.Object:
    data = bpy.data.armatures.new("CoordinateRigData")
    obj = bpy.data.objects.new("CoordinateRig", data)
    bpy.context.scene.collection.objects.link(obj)
    bpy.context.view_layer.objects.active = obj
    obj.select_set(True)
    bpy.ops.object.mode_set(mode="EDIT")
    bone = data.edit_bones.new("Root")
    bone.head = (0.25, -0.5, 0.75)
    bone.tail = (0.25, -0.5, 1.75)
    bpy.ops.object.mode_set(mode="OBJECT")

    action = bpy.data.actions.new("CoordinateAction")
    obj.animation_data_create()
    obj.animation_data.action = action
    pose_bone = obj.pose.bones["Root"]
    pose_bone.location = (0.0, 0.0, 0.0)
    pose_bone.keyframe_insert(data_path="location", frame=1.0, group="Root")
    pose_bone.location = (0.125, -0.25, 0.375)
    pose_bone.keyframe_insert(data_path="location", frame=5.0, group="Root")
    bpy.context.scene.frame_set(1)
    bpy.context.view_layer.update()
    return obj


def _single_armature() -> bpy.types.Object:
    armatures = tuple(
        obj
        for obj in bpy.context.scene.objects
        if obj.type == "ARMATURE"
    )
    if len(armatures) != 1:
        raise AssertionError(
            f"expected one armature object, found {len(armatures)}"
        )
    return armatures[0]


def _rest_head_world(armature: bpy.types.Object) -> tuple[float, float, float]:
    return tuple(
        float(component)
        for component in (
            armature.matrix_world
            @ armature.data.bones["Root"].head_local
        )
    )


def _pose_origin_world(armature: bpy.types.Object) -> tuple[float, float, float]:
    return tuple(
        float(component)
        for component in (
            armature.matrix_world
            @ armature.pose.bones["Root"].matrix
            @ Vector((0.0, 0.0, 0.0))
        )
    )




def _single_mesh() -> bpy.types.Object:
    meshes = tuple(obj for obj in bpy.context.scene.objects if obj.type == "MESH")
    if len(meshes) != 1:
        raise AssertionError(f"expected one mesh object, found {len(meshes)}")
    return meshes[0]


def _world_positions(obj: bpy.types.Object) -> tuple[tuple[float, float, float], ...]:
    return tuple(
        tuple(float(component) for component in (obj.matrix_world @ vertex.co))
        for vertex in obj.data.vertices
    )
def _first_world_normal(obj: bpy.types.Object) -> tuple[float, float, float]:
    normal_matrix = obj.matrix_world.to_3x3().inverted().transposed()
    normal = normal_matrix @ obj.data.polygons[0].normal
    normal.normalize()
    return tuple(float(component) for component in normal)




def _assert_vectors_close(actual, expected, label: str) -> None:
    if len(actual) != len(expected):
        raise AssertionError(f"{label} count {len(actual)} != {len(expected)}")
    for index, (left, right) in enumerate(zip(actual, expected)):
        for axis, (a, b) in enumerate(zip(left, right)):
            if not math.isclose(
                float(a),
                float(b),
                rel_tol=TOLERANCE,
                abs_tol=TOLERANCE,
            ):
                raise AssertionError(
                    f"{label}[{index}][{axis}] {a!r} != {b!r}"
                )


def _export(filepath: Path) -> None:
    result = export_gr2(bpy.context, str(filepath))
    if "FINISHED" not in result or not filepath.is_file():
        raise AssertionError(f"GR2 export returned {sorted(result)!r}")


def _import(filepath: Path) -> bpy.types.Object:
    result = import_gr2(bpy.context, str(filepath))
    if "FINISHED" not in result:
        raise AssertionError(f"GR2 import returned {sorted(result)!r}")
    bpy.context.view_layer.update()
    return _single_mesh()


def scenario_scale_axis_and_reexport_are_idempotent() -> None:
    _reset_scene()
    source = _create_source_mesh()
    expected_world = _world_positions(source)
    expected_normal = _first_world_normal(source)

    with tempfile.TemporaryDirectory(prefix="gr2_coordinates_") as directory:
        first_path = Path(directory) / "first.gr2"
        second_path = Path(directory) / "second.gr2"
        _export(first_path)

        _reset_scene()
        imported = _import(first_path)
        _assert_vectors_close(
            _world_positions(imported),
            expected_world,
            "first import world position",
        )
        _assert_vectors_close(
            (_first_world_normal(imported),),
            (expected_normal,),
            "first import world normal",
        )
        _assert_vectors_close(
            (tuple(abs(float(value)) for value in imported.scale),),
            ((0.1, 0.1, 0.1),),
            "first import object scale",
        )
        if len(imported.data.polygons) != 1:
            raise AssertionError("first import changed first-triangle topology")
        polygon = imported.data.polygons[0]
        if polygon.material_index != 0 or not polygon.use_smooth:
            raise AssertionError(
                "first import changed first-triangle material_index/use_smooth"
            )
        print(
            "COORDINATE_PROBE "
            f"source_local={tuple(SOURCE_VERTICES[0])!r} "
            f"source_world={expected_world[0]!r} "
            f"source_world_normal={expected_normal!r} "
            f"reimport_local={tuple(imported.data.vertices[0].co)!r} "
            f"reimport_world={_world_positions(imported)[0]!r} "
            f"reimport_local_normal={tuple(imported.data.polygons[0].normal)!r} "
            f"reimport_world_normal={_first_world_normal(imported)!r} "
            f"material_index={polygon.material_index} "
            f"use_smooth={polygon.use_smooth}"
        )

        _export(second_path)
        _reset_scene()
        reimported = _import(second_path)
        _assert_vectors_close(
            _world_positions(reimported),
            expected_world,
            "re-export world position",
        )
        _assert_vectors_close(
            (_first_world_normal(reimported),),
            (expected_normal,),
            "re-export world normal",
        )
        _assert_vectors_close(
            (tuple(abs(float(value)) for value in reimported.scale),),
            ((0.1, 0.1, 0.1),),
            "re-export object scale",
        )


def scenario_armature_and_action_share_root_coordinate_transform() -> None:
    _reset_scene()
    source = _create_source_armature()
    expected_rest = _rest_head_world(source)
    bpy.context.scene.frame_set(5)
    bpy.context.view_layer.update()
    expected_pose = _pose_origin_world(source)

    with tempfile.TemporaryDirectory(prefix="gr2_armature_coordinates_") as directory:
        filepath = Path(directory) / "armature.gr2"
        _export(filepath)
        _reset_scene()
        result = import_gr2(bpy.context, str(filepath))
        if "FINISHED" not in result:
            raise AssertionError(f"GR2 import returned {sorted(result)!r}")
        bpy.context.view_layer.update()
        imported = _single_armature()
        _assert_vectors_close(
            (_rest_head_world(imported),),
            (expected_rest,),
            "armature rest head",
        )
        _assert_vectors_close(
            (tuple(abs(float(value)) for value in imported.scale),),
            ((0.1, 0.1, 0.1),),
            "armature object scale",
        )
        if imported.animation_data is None or imported.animation_data.action is None:
            raise AssertionError("imported armature has no active action")
        bpy.context.scene.frame_set(5)
        gr2_addon_state._apply_runtime_exact_action(
            bpy.context.scene,
            imported,
            imported.animation_data.action,
        )
        bpy.context.view_layer.update()
        _assert_vectors_close(
            (_pose_origin_world(imported),),
            (expected_pose,),
            "armature animated pose origin",
        )


SCENARIOS = (
    scenario_scale_axis_and_reexport_are_idempotent,
    scenario_armature_and_action_share_root_coordinate_transform,
)


def main() -> None:
    if not gr2_native.initialize():
        raise AssertionError("worktree native library is unavailable")
    for scenario in SCENARIOS:
        scenario()
        print(f"PASS {scenario.__name__}")
    print(f"PASS headless_coordinates ({len(SCENARIOS)} scenario)")


if __name__ == "__main__":
    main()
