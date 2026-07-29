"""Focused Blender 5.2 tangent/binormal import-export fidelity probe."""

from __future__ import annotations

import math
from pathlib import Path
import sys

import bpy
from mathutils import Vector


BLENDER_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for module_name in tuple(sys.modules):
    if module_name == "BlenderGR2rs" or module_name.startswith("BlenderGR2rs."):
        del sys.modules[module_name]
sys.path.insert(0, str(BLENDER_PLUGIN_ROOT))

from BlenderGR2rs.gr2_exporter import Gr2Exporter  # noqa: E402
from BlenderGR2rs.gr2_importer_meshes import Gr2MeshImportMixin  # noqa: E402
from BlenderGR2rs import gr2_native  # noqa: E402


__all__ = ["main"]


class _ImportHarness(Gr2MeshImportMixin):
    @staticmethod
    def _rotate_normal(value):
        return Vector(value)


def _reset_scene() -> None:
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in tuple(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for mesh in tuple(bpy.data.meshes):
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _triangle(name: str):
    mesh = bpy.data.meshes.new(f"{name}Data")
    mesh.from_pydata(
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        (),
        ((0, 1, 2),),
    )
    uv = mesh.uv_layers.new(name="UVMap")
    uv.data[0].uv = (0.0, 0.0)
    uv.data[1].uv = (1.0, 0.0)
    uv.data[2].uv = (0.0, 1.0)
    mesh.update()
    obj = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(obj)
    return obj


def _export(obj):
    exporter = Gr2Exporter(
        bpy.context,
        "unused.gr2",
        export_scale=1.0,
        export_skeletons=False,
        export_materials=False,
        rotate_x=0.0,
    )
    try:
        result = exporter._convert_mesh(obj)
        if result is None:
            raise AssertionError("focused tangent mesh was not converted")
        return result
    finally:
        exporter._cleanup_temporary_meshes()


def _assert_vectors(actual, expected, label: str) -> None:
    if len(actual) != len(expected):
        raise AssertionError(f"{label} count {len(actual)} != {len(expected)}")
    for index, (left, right) in enumerate(zip(actual, expected)):
        if any(abs(float(a) - float(b)) > 1.0e-6 for a, b in zip(left, right)):
            raise AssertionError(f"{label}[{index}] {left!r} != {right!r}")


def scenario_source_channels_roundtrip_exactly() -> None:
    _reset_scene()
    obj = _triangle("SourceChannels")
    tangents = ((1.0, 0.0, 0.0),) * 3
    binormals = ((0.0, 1.0, 0.0),) * 3
    harness = _ImportHarness()
    if not harness._store_gr2_direction_attribute(
        obj.data,
        "gr2_tangent",
        tangents,
        obj.name,
    ):
        raise AssertionError("tangent source attribute was not stored")
    if not harness._store_gr2_direction_attribute(
        obj.data,
        "gr2_binormal",
        binormals,
        obj.name,
    ):
        raise AssertionError("binormal source attribute was not stored")

    converted = _export(obj)
    _assert_vectors(converted.tangents, tangents, "tangent")
    _assert_vectors(converted.binormals, binormals, "binormal")


def scenario_corner_channels_split_export_vertices() -> None:
    _reset_scene()
    mesh = bpy.data.meshes.new("CornerChannelsData")
    mesh.from_pydata(
        (
            (0.0, 0.0, 0.0),
            (1.0, 0.0, 0.0),
            (1.0, 1.0, 0.0),
            (0.0, 1.0, 0.0),
        ),
        (),
        ((0, 1, 2), (0, 2, 3)),
    )
    uv = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        coordinate = mesh.vertices[loop.vertex_index].co
        uv.data[loop.index].uv = (float(coordinate.x), float(coordinate.y))
    tangent = mesh.attributes.new(
        name="gr2_tangent",
        type="FLOAT_VECTOR",
        domain="CORNER",
    )
    binormal = mesh.attributes.new(
        name="gr2_binormal",
        type="FLOAT_VECTOR",
        domain="CORNER",
    )
    for index in range(6):
        if index < 3:
            tangent.data[index].vector = (1.0, 0.0, 0.0)
            binormal.data[index].vector = (0.0, 1.0, 0.0)
        else:
            tangent.data[index].vector = (0.0, 1.0, 0.0)
            binormal.data[index].vector = (-1.0, 0.0, 0.0)
    mesh["gr2_source_tangent_domain"] = "CORNER"
    mesh["gr2_source_binormal_domain"] = "CORNER"
    mesh.update()
    obj = bpy.data.objects.new("CornerChannels", mesh)
    bpy.context.scene.collection.objects.link(obj)

    converted = _export(obj)
    if len(converted.positions) != 6:
        raise AssertionError(
            "corner tangent seam did not split shared export vertices"
        )
    expected_tangents = (
        ((1.0, 0.0, 0.0),) * 3
        + ((0.0, 1.0, 0.0),) * 3
    )
    expected_binormals = (
        ((0.0, 1.0, 0.0),) * 3
        + ((-1.0, 0.0, 0.0),) * 3
    )
    _assert_vectors(
        converted.tangents,
        expected_tangents,
        "corner tangent",
    )
    _assert_vectors(
        converted.binormals,
        expected_binormals,
        "corner binormal",
    )


def scenario_new_mesh_computes_finite_frame() -> None:
    _reset_scene()
    obj = _triangle("ComputedChannels")
    converted = _export(obj)
    if len(converted.tangents) != len(converted.positions):
        raise AssertionError("new UV mesh did not compute per-vertex tangents")
    if len(converted.binormals) != len(converted.positions):
        raise AssertionError("new UV mesh did not compute per-vertex binormals")
    for tangent, binormal in zip(converted.tangents, converted.binormals):
        if not all(math.isfinite(float(value)) for value in (*tangent, *binormal)):
            raise AssertionError("computed tangent frame contains non-finite values")
    _assert_vectors(
        converted.tangents,
        ((1.0, 0.0, 0.0),) * 3,
        "computed tangent orientation",
    )
    _assert_vectors(
        converted.binormals,
        ((0.0, -1.0, 0.0),) * 3,
        "computed binormal orientation",
    )


def scenario_degenerate_uv_omits_computed_frame() -> None:
    _reset_scene()
    obj = _triangle("DegenerateComputedChannels")
    for value in obj.data.uv_layers.active.data:
        value.uv = (0.0, 0.0)
    converted = _export(obj)
    if converted.tangents or converted.binormals:
        raise AssertionError(
            "degenerate UVs emitted an invalid computed tangent frame"
        )


def scenario_source_absence_remains_absent() -> None:
    _reset_scene()
    obj = _triangle("AbsentChannels")
    harness = _ImportHarness()
    harness._store_gr2_direction_attribute(
        obj.data,
        "gr2_tangent",
        (),
        obj.name,
    )
    harness._store_gr2_direction_attribute(
        obj.data,
        "gr2_binormal",
        (),
        obj.name,
    )
    converted = _export(obj)
    if converted.tangents or converted.binormals:
        raise AssertionError("source-absent tangent frame was synthesized")


def scenario_blue_dragon_exposes_native_channels() -> None:
    source_path = (
        Path(__file__).resolve().parents[3]
        / "assets"
        / "m2_n2"
        / "blue_dragon"
        / "blue_dragon.gr2"
    )
    if not gr2_native.initialize():
        raise AssertionError("native library unavailable for blue_dragon probe")
    source = gr2_native.Gr2File.load_from_path(str(source_path))
    if source is None:
        raise AssertionError(f"could not load tangent probe asset {source_path}")
    try:
        for mesh_index in range(source.mesh_count):
            mesh_ptr = source.get_mesh(mesh_index)
            tangent_values = gr2_native.copy_mesh_tangents(mesh_ptr)
            binormal_values = gr2_native.copy_mesh_binormals(mesh_ptr)
            if not tangent_values and not binormal_values:
                continue
            vertex_count = gr2_native.get_mesh_vertex_count(mesh_ptr)
            if len(tangent_values) != vertex_count:
                raise AssertionError(
                    f"blue_dragon tangent count {len(tangent_values)} "
                    f"!= {vertex_count}"
                )
            if len(binormal_values) != vertex_count:
                raise AssertionError(
                    f"blue_dragon binormal count {len(binormal_values)} "
                    f"!= {vertex_count}"
                )
            if not all(
                math.isfinite(float(value))
                for vector in (*tangent_values, *binormal_values)
                for value in vector
            ):
                raise AssertionError("blue_dragon tangent frame is non-finite")
            if not any(
                abs(float(value)) > 1.0e-8
                for vector in (*tangent_values, *binormal_values)
                for value in vector
            ):
                continue
            _reset_scene()
            probe = _triangle("BlueDragonChannels")
            harness = _ImportHarness()
            harness._store_gr2_direction_attribute(
                probe.data,
                "gr2_tangent",
                tangent_values[:3],
                probe.name,
            )
            harness._store_gr2_direction_attribute(
                probe.data,
                "gr2_binormal",
                binormal_values[:3],
                probe.name,
            )
            converted = _export(probe)
            _assert_vectors(
                converted.tangents,
                tangent_values[:3],
                "blue_dragon tangent",
            )
            _assert_vectors(
                converted.binormals,
                binormal_values[:3],
                "blue_dragon binormal",
            )
            return
        raise AssertionError("blue_dragon exposed no tangent/binormal channel")
    finally:
        source.close()


def main() -> None:
    scenarios = (
        scenario_blue_dragon_exposes_native_channels,
        scenario_source_channels_roundtrip_exactly,
        scenario_corner_channels_split_export_vertices,
        scenario_new_mesh_computes_finite_frame,
        scenario_degenerate_uv_omits_computed_frame,
        scenario_source_absence_remains_absent,
    )
    for scenario in scenarios:
        scenario()
        print(f"PASS {scenario.__name__}")
    print(f"PASS headless_tangent_fidelity ({len(scenarios)} scenarios)")


if __name__ == "__main__":
    main()
