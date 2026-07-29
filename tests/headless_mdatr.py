"""Blender 5.2 headless scenarios for MDATR collision tooling.

Run from the repository root with Blender's factory startup, for example:
    blender --background --factory-startup --python plugins/blender/tests/headless_mdatr.py
"""

import json
import math
import sys
import tempfile
import traceback
from pathlib import Path

import bpy
from mathutils import Vector


BLENDER_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for module_name in tuple(sys.modules):
    if module_name == "BlenderGR2rs" or module_name.startswith("BlenderGR2rs."):
        del sys.modules[module_name]
sys.path.insert(0, str(BLENDER_PLUGIN_ROOT))

from BlenderGR2rs.gr2_mdatr import (  # noqa: E402
    CollisionRecord,
    CollisionType,
    HeightRecord,
    MDATR_HEADER,
    MdatrDocument,
    blender_to_game_position,
    collision_dimension_count,
    game_to_blender_position,
    game_to_blender_quaternion,
    parse_mdatr,
    serialize_mdatr,
)
from BlenderGR2rs.gr2_mdatr_operators import (  # noqa: E402
    CLASSES,
    cleanup_mdatr_collection,
    document_from_collection,
    find_mdatr_collection,
    import_mdatr_document,
    validate_mdatr_collection,
)


__all__ = ["main"]


_EPSILON = 2.0e-5


def _require(condition, message):
    if not condition:
        raise AssertionError(message)


def _require_close(label, actual, expected, tolerance=_EPSILON):
    if not math.isclose(float(actual), float(expected), rel_tol=tolerance, abs_tol=tolerance):
        raise AssertionError(f"{label}: expected {expected!r}, got {actual!r}")


def _require_vector_close(label, actual, expected, tolerance=_EPSILON):
    actual_values = tuple(float(value) for value in actual)
    expected_values = tuple(float(value) for value in expected)
    if len(actual_values) != len(expected_values):
        raise AssertionError(
            f"{label}: expected {len(expected_values)} components, got {len(actual_values)}"
        )
    for index, (actual_value, expected_value) in enumerate(zip(actual_values, expected_values)):
        _require_close(f"{label}[{index}]", actual_value, expected_value, tolerance)


def _require_quaternion_equivalent(label, actual_xyzw, expected_xyzw):
    actual = tuple(float(value) for value in actual_xyzw)
    expected = tuple(float(value) for value in expected_xyzw)
    direct_error = max(abs(left - right) for left, right in zip(actual, expected))
    negated_error = max(abs(left + right) for left, right in zip(actual, expected))
    if min(direct_error, negated_error) > _EPSILON:
        raise AssertionError(f"{label}: expected quaternion {expected!r}, got {actual!r}")


def _fixture_document():
    collisions = (
        CollisionRecord(
            type=CollisionType.PLANE,
            name="plane",
            position=(1.0, 2.0, 3.0),
            dimensions=(4.0, 5.0),
            rotation=(0.0, 0.0, 0.0, 1.0),
        ),
        CollisionRecord(
            type=CollisionType.BOX,
            name="box",
            position=(-2.0, 1.5, 0.25),
            dimensions=(2.0, 3.0, 4.0),
            rotation=(0.0, 0.0, 0.0, 1.0),
        ),
        CollisionRecord(
            type=CollisionType.SPHERE,
            name="sphere",
            position=(6.0, -1.0, 2.0),
            dimensions=(1.75,),
            rotation=(0.0, 0.0, 0.0, 1.0),
        ),
        CollisionRecord(
            type=CollisionType.CYLINDER,
            name="cylinder",
            position=(0.0, 8.0, -2.0),
            dimensions=(2.25, 7.5),
            rotation=(0.0, 0.0, 0.0, 1.0),
        ),
        CollisionRecord(
            type=CollisionType.AABB,
            name="aabb",
            position=(-5.0, -4.0, 3.0),
            dimensions=(3.0, 6.0, 9.0),
            rotation=(0.0, 0.0, 0.0, 1.0),
        ),
        CollisionRecord(
            type=CollisionType.OBB,
            name="obb",
            position=(7.0, 2.0, -1.0),
            dimensions=(2.0, 4.0, 6.0),
            rotation=(0.0, 0.0, 0.3826834323650898, 0.9238795325112867),
        ),
    )
    vertices = (
        (-2.0, -1.0, 0.0),
        (2.0, -1.0, 0.0),
        (2.0, 1.0, 0.25),
        (-2.0, -1.0, 0.0),
        (2.0, 1.0, 0.25),
        (-2.0, 1.0, 0.5),
        (9.0, 8.0, 7.0),
        (10.0, 8.0, 7.25),
        (9.0, 9.0, 7.5),
    )
    return MdatrDocument(
        collisions=collisions,
        heights=(HeightRecord(name="height_order", vertices=vertices),),
    )


def _metadata_object(collection, key, index):
    matches = []
    for obj in collection.objects:
        raw = obj.get(key)
        if not isinstance(raw, str):
            continue
        payload = json.loads(raw)
        if int(payload.get("index", -1)) == index:
            matches.append(obj)
    if len(matches) != 1:
        raise AssertionError(
            f"{collection.name}: expected exactly one {key} object at index {index}, "
            f"found {[obj.name for obj in matches]!r}"
        )
    return matches[0]


def _collision_object(collection, index):
    return _metadata_object(collection, "gr2_mdatr_collision", index)


def _height_object(collection, index):
    return _metadata_object(collection, "gr2_mdatr_height", index)


def _layer_collection_for(view_layer, collection):
    pending = [view_layer.layer_collection]
    while pending:
        layer = pending.pop()
        if layer.collection == collection:
            return layer
        pending.extend(layer.children)
    raise AssertionError(
        f"Collection {collection.name!r} is not present in view layer {view_layer.name!r}"
    )


def _cleanup_remaining_mdatr_collections():
    for collection in list(bpy.data.collections):
        if isinstance(collection.get("gr2_mdatr"), str):
            cleanup_mdatr_collection(collection)


def _scenario_every_primitive_and_binary_identity(root):
    source_path = root / "all_collision_types.mdatr"
    untouched_path = root / "all_collision_types.untouched.mdatr"
    edited_path = root / "all_collision_types.edited.mdatr"
    canonical_bytes = bytearray(serialize_mdatr(_fixture_document()))
    first_record_start = len(MDATR_HEADER) + 8
    first_name_start = first_record_start + 4
    canonical_bytes[first_name_start + len("plane") + 1] = 0xA5
    original_bytes = bytes(canonical_bytes)
    original_document = parse_mdatr(original_bytes)
    first_record_size = 4 + 32 + 12 + (
        collision_dimension_count(CollisionType.PLANE) * 4
    ) + 16
    source_path.write_bytes(original_bytes)

    result = bpy.ops.import_scene.mdatr(filepath=str(source_path))
    _require(result == {'FINISHED'}, f"MDATR import operator returned {result!r}")
    collection = find_mdatr_collection(bpy.context)
    _require(collection is not None, "Import did not create a discoverable MDATR collection")

    try:
        collision_objects = [
            obj for obj in collection.objects if isinstance(obj.get("gr2_mdatr_collision"), str)
        ]
        height_objects = [
            obj for obj in collection.objects if isinstance(obj.get("gr2_mdatr_height"), str)
        ]
        _require(
            len(collision_objects) == len(CollisionType),
            f"Expected {len(CollisionType)} collision objects, got {len(collision_objects)}",
        )
        _require(len(height_objects) == 1, f"Expected one height object, got {len(height_objects)}")

        result = bpy.ops.gr2.mdatr_validate(target_collection=collection.name)
        _require(result == {'FINISHED'}, f"Valid imported MDATR reported {result!r}")
        issues = validate_mdatr_collection(collection)
        _require(not issues, f"Valid imported MDATR produced issues: {[issue.format() for issue in issues]!r}")

        result = bpy.ops.export_scene.mdatr(
            filepath=str(untouched_path),
            target_collection=collection.name,
        )
        _require(result == {'FINISHED'}, f"Untouched MDATR export returned {result!r}")
        exported_bytes = untouched_path.read_bytes()
        _require(
            exported_bytes == original_bytes,
            "Untouched import/export changed binary bytes; exact identity contract was violated",
        )

        reparsed = parse_mdatr(exported_bytes)
        _require(
            tuple(record.type for record in reparsed.collisions) == tuple(CollisionType),
            "Reparsed collision type order does not contain PLANE through OBB exactly once",
        )
        scene_document = document_from_collection(collection)
        for index, (actual, expected) in enumerate(
            zip(scene_document.collisions, original_document.collisions)
        ):
            _require(actual.type == expected.type, f"Collision {index} type changed")
            _require(actual.name == expected.name, f"Collision {index} name changed")
            _require_vector_close(f"Collision {index} position", actual.position, expected.position)
            _require_vector_close(f"Collision {index} dimensions", actual.dimensions, expected.dimensions)
            _require_quaternion_equivalent(
                f"Collision {index} rotation", actual.rotation, expected.rotation
            )
        sphere = _collision_object(collection, 2)
        result = bpy.ops.gr2.mdatr_edit_collision(
            target_object=sphere.name,
            collision_type='SPHERE',
            record_name=sphere.get("name", "sphere"),
            dimension_0=2.5,
            dimension_1=1.0,
            dimension_2=1.0,
        )
        _require(result == {'FINISHED'}, f"Noncanonical preservation edit returned {result!r}")
        result = bpy.ops.export_scene.mdatr(
            filepath=str(edited_path),
            target_collection=collection.name,
        )
        _require(result == {'FINISHED'}, f"Noncanonical edited export returned {result!r}")
        edited_bytes = edited_path.read_bytes()
        first_record_end = first_record_start + first_record_size
        _require(
            edited_bytes[first_record_start:first_record_end]
            == original_bytes[first_record_start:first_record_end],
            "Editing another record canonicalized untouched noncanonical collision bytes",
        )
    finally:
        if collection.name in bpy.data.collections:
            cleanup_mdatr_collection(collection)


def _scenario_property_edit_export_reparse(root):
    document = _fixture_document()
    source_bytes = serialize_mdatr(document)
    collection = import_mdatr_document(
        bpy.context,
        document,
        source_path=str(root / "property_edit_source.mdatr"),
        source_bytes=source_bytes,
    )
    export_path = root / "property_edit_result.mdatr"
    scale_parent = bpy.data.objects.new("MDATR Uniform Scale Parent", None)
    bpy.context.scene.collection.objects.link(scale_parent)
    scale_parent.scale = (2.0, 2.0, 2.0)

    try:
        sphere = _collision_object(collection, 2)
        sphere.data.vertices[0].co.x += 0.01
        result = bpy.ops.gr2.mdatr_edit_collision(
            target_object=sphere.name,
            collision_type='SPHERE',
            record_name="sphere_edited",
            dimension_0=4.25,
            dimension_1=1.0,
            dimension_2=1.0,
        )
        _require(result == {'FINISHED'}, f"Collision property editor returned {result!r}")
        box = _collision_object(collection, 1)
        box.parent = scale_parent
        bpy.context.view_layer.update()
        result = bpy.ops.gr2.mdatr_edit_collision(
            target_object=box.name,
            collision_type='BOX',
            record_name="box",
            dimension_0=4.0,
            dimension_1=6.0,
            dimension_2=8.0,
        )
        _require(result == {'FINISHED'}, f"World-scale collision bake returned {result!r}")

        obb = _collision_object(collection, 5)
        edited_position = (11.0, -7.0, 3.5)
        edited_rotation = (0.0, 0.0, 0.7071067811865476, 0.7071067811865476)
        obb.location = game_to_blender_position(edited_position)
        obb.rotation_mode = 'QUATERNION'
        obb.rotation_quaternion = game_to_blender_quaternion(edited_rotation)
        obb.scale = (1.5, 0.5, 2.0)
        bpy.context.view_layer.update()

        result = bpy.ops.export_scene.mdatr(
            filepath=str(export_path),
            target_collection=collection.name,
        )
        _require(result == {'FINISHED'}, f"Edited MDATR export returned {result!r}")
        edited_bytes = export_path.read_bytes()
        _require(edited_bytes != source_bytes, "Edited MDATR unexpectedly reused untouched source bytes")

        reparsed = parse_mdatr(edited_bytes)
        edited_sphere = reparsed.collisions[2]
        _require(edited_sphere.name == "sphere_edited", "Edited sphere name was not serialized")
        _require_vector_close("Edited sphere radius", edited_sphere.dimensions, (4.25,))

        _require_vector_close(
            "World-scale baked box dimensions",
            reparsed.collisions[1].dimensions,
            (4.0, 6.0, 8.0),
        )
        edited_obb = reparsed.collisions[5]
        _require_vector_close("Edited OBB position", edited_obb.position, edited_position)
        _require_vector_close("Edited OBB dimensions", edited_obb.dimensions, (3.0, 2.0, 12.0))
        _require_quaternion_equivalent("Edited OBB rotation", edited_obb.rotation, edited_rotation)
    finally:
        if collection.name in bpy.data.collections:
            cleanup_mdatr_collection(collection)
        if scale_parent.name in bpy.data.objects:
            bpy.data.objects.remove(scale_parent, do_unlink=True)


def _scenario_height_order_and_object_transform(root):
    document = _fixture_document()
    collection = import_mdatr_document(
        bpy.context,
        document,
        source_path=str(root / "height_transform.mdatr"),
        source_bytes=serialize_mdatr(document),
    )

    try:
        height = _height_object(collection, 0)
        source_vertices = document.heights[0].vertices
        _require(
            len(height.data.vertices) == len(source_vertices),
            f"Height vertex count changed from {len(source_vertices)} to {len(height.data.vertices)}",
        )
        _require(
            len(height.data.polygons) == len(source_vertices) // 3,
            "Height visualization did not create one triangle per complete vertex triple",
        )
        for index, (vertex, expected_game) in enumerate(zip(height.data.vertices, source_vertices)):
            _require_vector_close(
                f"Height local vertex {index}", vertex.co, game_to_blender_position(expected_game)
            )

        height.location = (1.25, -0.5, 2.0)
        height.rotation_euler = (0.0, 0.0, math.radians(30.0))
        height.scale = (1.5, 0.75, 2.0)
        bpy.context.view_layer.update()

        transformed = document_from_collection(collection).heights[0]
        _require(
            len(transformed.vertices) == len(source_vertices),
            "Height transform changed raw vertex count/order",
        )
        for index, (source_game, actual_game) in enumerate(
            zip(source_vertices, transformed.vertices)
        ):
            source_blender = Vector(game_to_blender_position(source_game))
            expected_game = blender_to_game_position(height.matrix_world @ source_blender)
            _require_vector_close(
                f"Height transformed vertex {index}", actual_game, expected_game
            )
    finally:
        if collection.name in bpy.data.collections:
            cleanup_mdatr_collection(collection)


def _scenario_collection_isolation_selection_visibility(root):
    document = _fixture_document()
    collection = import_mdatr_document(
        bpy.context,
        document,
        source_path=str(root / "isolation.mdatr"),
        source_bytes=serialize_mdatr(document),
    )
    visible_collection = bpy.data.collections.new("MDATR Test Unrelated Visible")
    hidden_collection = bpy.data.collections.new("MDATR Test Unrelated Hidden")
    bpy.context.scene.collection.children.link(visible_collection)
    bpy.context.scene.collection.children.link(hidden_collection)
    target_layer = _layer_collection_for(bpy.context.view_layer, collection)
    visible_layer = _layer_collection_for(bpy.context.view_layer, visible_collection)
    hidden_layer = _layer_collection_for(bpy.context.view_layer, hidden_collection)
    hidden_layer.hide_viewport = True
    mesh = bpy.data.meshes.new("MDATR Test Unrelated Mesh")
    unrelated = bpy.data.objects.new("MDATR Test Unrelated Object", mesh)
    visible_collection.objects.link(unrelated)

    try:
        result = bpy.ops.gr2.mdatr_isolate(
            target_collection=collection.name,
            action='ISOLATE',
        )
        _require(result == {'FINISHED'}, f"MDATR isolate operator returned {result!r}")
        _require(
            not target_layer.exclude and not target_layer.hide_viewport,
            "Target MDATR layer collection stayed hidden or excluded while isolated",
        )
        _require(visible_layer.exclude, "Visible unrelated layer collection was not isolated")
        _require(hidden_layer.exclude, "Hidden unrelated layer collection was not isolated")
        _require(
            not visible_collection.hide_viewport and not hidden_collection.hide_viewport,
            "Layer isolation leaked into global Collection.hide_viewport state",
        )

        visible_collection.name = "MDATR Test Unrelated Renamed"
        result = bpy.ops.gr2.mdatr_isolate(
            target_collection=collection.name,
            action='RESTORE',
        )
        _require(result == {'FINISHED'}, f"MDATR isolation restore returned {result!r}")
        _require(
            not visible_layer.exclude and not visible_layer.hide_viewport,
            "Rename-stable isolation restore did not restore the visible layer collection",
        )
        _require(
            not hidden_layer.exclude and hidden_layer.hide_viewport,
            "Isolation restore did not preserve the hidden layer collection state",
        )

        result = bpy.ops.gr2.mdatr_visibility(
            target_collection=collection.name,
            scope='COLLISIONS',
            action='HIDE',
        )
        _require(result == {'FINISHED'}, f"Collision hide operator returned {result!r}")
        _require(
            all(_collision_object(collection, index).hide_viewport for index in range(len(CollisionType))),
            "Collision visibility action left at least one primitive visible",
        )
        _require(not _height_object(collection, 0).hide_viewport, "Collision hide also hid height data")

        result = bpy.ops.gr2.mdatr_visibility(
            target_collection=collection.name,
            scope='COLLISIONS',
            action='SHOW',
        )
        _require(result == {'FINISHED'}, f"Collision show operator returned {result!r}")

        unrelated.select_set(True)
        bpy.context.view_layer.objects.active = unrelated
        result = bpy.ops.gr2.mdatr_select(
            target_collection=collection.name,
            record_kind='COLLISION',
            record_index=3,
            extend=False,
        )
        _require(result == {'FINISHED'}, f"MDATR select operator returned {result!r}")
        target = _collision_object(collection, 3)
        _require(bpy.context.view_layer.objects.active == target, "Select did not activate collision 3")
        _require(target.select_get(), "Select did not select collision 3")
        _require(not unrelated.select_get(), "Non-extended MDATR select retained unrelated selection")
    finally:
        if collection.name in bpy.data.collections:
            cleanup_mdatr_collection(collection)
        bpy.data.collections.remove(visible_collection)
        bpy.data.collections.remove(hidden_collection)
        if unrelated.name in bpy.data.objects:
            bpy.data.objects.remove(unrelated, do_unlink=True)
        if mesh.name in bpy.data.meshes:
            bpy.data.meshes.remove(mesh)


def _scenario_empty_document_and_source_guard(root):
    empty_document = MdatrDocument()
    empty_bytes = serialize_mdatr(empty_document)
    before_collections = {collection.name for collection in bpy.data.collections}
    try:
        import_mdatr_document(
            bpy.context,
            _fixture_document(),
            source_path=str(root / "mismatched.mdatr"),
            source_bytes=empty_bytes,
        )
    except Exception as exc:
        _require(
            "semantically different" in str(exc).lower(),
            f"Source/document mismatch was not actionable: {exc}",
        )
    else:
        raise AssertionError("Mismatched source bytes were accepted as an untouched baseline")
    _require(
        {collection.name for collection in bpy.data.collections} == before_collections,
        "Rejected source/document mismatch leaked a Blender collection",
    )

    source_path = root / "empty.mdatr"
    export_path = root / "empty.exported.mdatr"
    source_path.write_bytes(empty_bytes)
    result = bpy.ops.import_scene.mdatr(filepath=str(source_path))
    _require(result == {'FINISHED'}, f"Empty MDATR import returned {result!r}")
    collection = find_mdatr_collection(bpy.context)
    _require(collection is not None, "Empty MDATR import did not create its collection")
    try:
        _require(not collection.objects, "Empty MDATR import created unexpected objects")
        result = bpy.ops.export_scene.mdatr(
            filepath=str(export_path),
            target_collection=collection.name,
        )
        _require(result == {'FINISHED'}, f"Empty MDATR export returned {result!r}")
        _require(
            export_path.read_bytes() == empty_bytes,
            "Empty MDATR import/export changed binary identity",
        )
    finally:
        if collection.name in bpy.data.collections:
            cleanup_mdatr_collection(collection)


def _scenario_validation_and_cleanup(root):
    document = _fixture_document()
    collection = import_mdatr_document(
        bpy.context,
        document,
        source_path=str(root / "validation_cleanup.mdatr"),
        source_bytes=serialize_mdatr(document),
    )
    unrelated_mesh = bpy.data.meshes.new("MDATR Cleanup Sentinel Mesh")
    unrelated = bpy.data.objects.new("MDATR Cleanup Sentinel", unrelated_mesh)
    bpy.context.scene.collection.objects.link(unrelated)
    imported_object_names = {obj.name for obj in collection.objects}
    imported_mesh_names = {
        obj.data.name for obj in collection.objects if isinstance(obj.data, bpy.types.Mesh)
    }
    collection_name = collection.name
    child_collection = None

    try:
        child_collection = bpy.data.collections.new("MDATR Unsupported Child")
        collection.children.link(child_collection)
        issues = validate_mdatr_collection(collection)
        _require(
            any(issue.code == "CHILD_COLLECTION" for issue in issues),
            "Nested MDATR collection was not rejected before export",
        )
        collection.children.unlink(child_collection)
        bpy.data.collections.remove(child_collection)
        child_collection = None

        height = _height_object(collection, 0)
        for selected in tuple(bpy.context.selected_objects):
            selected.select_set(False)
        height.select_set(True)
        bpy.context.view_layer.objects.active = height
        bpy.ops.object.mode_set(mode='EDIT')
        issues = validate_mdatr_collection(collection)
        _require(
            any(issue.code == "EDIT_MODE" for issue in issues),
            "Edit Mode MDATR geometry was read without a synchronization preflight",
        )
        bpy.ops.object.mode_set(mode='OBJECT')
        sphere = _collision_object(collection, 2)
        sphere.scale = (1.0, 2.0, 1.0)
        bpy.context.view_layer.update()
        issues = validate_mdatr_collection(collection)
        issue_text = "\n".join(issue.format() for issue in issues)
        _require(issues, "Non-uniform sphere scale unexpectedly passed validation")
        _require(
            "sphere" in issue_text.lower() and "uniform" in issue_text.lower(),
            f"Sphere validation failure was not actionable: {issue_text!r}",
        )
        try:
            result = bpy.ops.gr2.mdatr_validate(target_collection=collection.name)
        except RuntimeError as exc:
            operator_error = str(exc)
            normalized_error = operator_error.lower()
            _require(
                "invalid_record" in normalized_error
                and "sphere" in normalized_error
                and "uniform" in normalized_error,
                f"Validation operator RuntimeError was not actionable: {operator_error!r}",
            )
        else:
            _require(result == {'CANCELLED'}, f"Invalid MDATR validate operator returned {result!r}")

        sphere.scale = (1.0, 1.0, 1.0)
        bpy.context.view_layer.update()
        _require(
            not validate_mdatr_collection(collection),
            "Restoring a valid sphere transform did not clear validation issues",
        )

        result = bpy.ops.gr2.mdatr_cleanup(target_collection=collection_name)
        _require(result == {'FINISHED'}, f"MDATR cleanup operator returned {result!r}")
        _require(collection_name not in bpy.data.collections, "Cleanup left the MDATR collection")
        for object_name in imported_object_names:
            _require(object_name not in bpy.data.objects, f"Cleanup left imported object {object_name!r}")
        for mesh_name in imported_mesh_names:
            _require(mesh_name not in bpy.data.meshes, f"Cleanup left imported mesh {mesh_name!r}")
        _require(unrelated.name in bpy.data.objects, "Cleanup removed an unrelated scene object")
        _require(unrelated_mesh.name in bpy.data.meshes, "Cleanup removed an unrelated mesh")
    finally:
        if child_collection is not None and child_collection.name in bpy.data.collections:
            if child_collection.name in collection.children:
                collection.children.unlink(child_collection)
            bpy.data.collections.remove(child_collection)
        if collection_name in bpy.data.collections:
            cleanup_mdatr_collection(collection)
        if unrelated.name in bpy.data.objects:
            bpy.data.objects.remove(unrelated, do_unlink=True)
        if unrelated_mesh.name in bpy.data.meshes:
            bpy.data.meshes.remove(unrelated_mesh)


def main():
    bpy.ops.wm.read_factory_settings(use_empty=True)
    registered = []
    failures = []
    try:
        for cls in CLASSES:
            bpy.utils.register_class(cls)
            registered.append(cls)

        scenarios = (
            ("every primitive and untouched binary identity", _scenario_every_primitive_and_binary_identity),
            ("property edit, object transform, export, and reparse", _scenario_property_edit_export_reparse),
            ("height vertex order and object transform", _scenario_height_order_and_object_transform),
            ("collection isolation, selection, and visibility", _scenario_collection_isolation_selection_visibility),
            ("empty document and source-byte guard", _scenario_empty_document_and_source_guard),
            ("actionable validation and cleanup", _scenario_validation_and_cleanup),
        )
        with tempfile.TemporaryDirectory(prefix="gr2_mdatr_headless_") as temporary_directory:
            root = Path(temporary_directory)
            for name, scenario in scenarios:
                try:
                    scenario(root)
                except Exception as exc:
                    failures.append((name, exc, traceback.format_exc()))
                    print(f"MDATR HEADLESS FAIL: {name}: {exc}")
                else:
                    print(f"MDATR HEADLESS PASS: {name}")
                finally:
                    _cleanup_remaining_mdatr_collections()
    finally:
        _cleanup_remaining_mdatr_collections()
        for cls in reversed(registered):
            bpy.utils.unregister_class(cls)

    if failures:
        details = "\n\n".join(
            f"Scenario: {name}\nError: {exc}\n{trace}" for name, exc, trace in failures
        )
        raise RuntimeError(f"{len(failures)} MDATR headless scenario(s) failed:\n\n{details}")
    print("MDATR HEADLESS: all scenarios passed")


if __name__ == "__main__":
    main()
