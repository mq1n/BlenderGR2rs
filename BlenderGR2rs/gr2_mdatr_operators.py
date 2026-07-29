"""Blender scene mapping and operators for MDATR collision data."""

import base64
import hashlib
import json
import math
import os
import struct
import tempfile
import zlib
import uuid
from dataclasses import dataclass
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
from bpy_extras.io_utils import ExportHelper, ImportHelper
from mathutils import Matrix, Vector

from .gr2_mdatr import (
    CollisionRecord,
    CollisionType,
    HeightRecord,
    MdatrDocument,
    blender_to_game_position,
    blender_to_game_quaternion,
    collision_dimension_count,
    game_to_blender_position,
    game_to_blender_quaternion,
    game_to_blender_vector,
    parse_mdatr,
    serialize_mdatr,
)


__all__ = [
    "MdatrSceneError",
    "MdatrValidationIssue",
    "import_mdatr_document",
    "load_mdatr_file",
    "document_from_collection",
    "serialize_mdatr_collection",
    "write_mdatr_collection",
    "validate_mdatr_collection",
    "find_mdatr_collection",
    "select_mdatr_records",
    "set_mdatr_visibility",
    "isolate_mdatr_collection",
    "restore_mdatr_isolation",
    "cleanup_mdatr_collection",
    "edit_collision_properties",
    "GR2_OT_mdatr_import",
    "GR2_OT_mdatr_export",
    "GR2_OT_mdatr_validate",
    "GR2_OT_mdatr_select",
    "GR2_OT_mdatr_visibility",
    "GR2_OT_mdatr_isolate",
    "GR2_OT_mdatr_edit_collision",
    "GR2_OT_mdatr_cleanup",
    "CLASSES",
]


_SCHEMA_VERSION = 1
_COLLECTION_STATE_KEY = "gr2_mdatr"
_COLLISION_META_KEY = "gr2_mdatr_collision"
_HEIGHT_META_KEY = "gr2_mdatr_height"
_VALIDATION_REPORT_KEY = "gr2_mdatr_validation"
_ISOLATION_STATE_KEY = "gr2_mdatr_isolation"
_COLLECTION_ID_KEY = "gr2_mdatr_collection_identity"
_FLOAT_TOLERANCE = 2.0e-5
_CYLINDER_SEGMENTS = 16

_COLLISION_COLORS = {
    CollisionType.PLANE: (0.15, 0.55, 1.0, 1.0),
    CollisionType.BOX: (0.95, 0.55, 0.10, 1.0),
    CollisionType.SPHERE: (0.20, 0.85, 0.35, 1.0),
    CollisionType.CYLINDER: (0.75, 0.30, 0.95, 1.0),
    CollisionType.AABB: (1.0, 0.25, 0.25, 1.0),
    CollisionType.OBB: (0.95, 0.85, 0.15, 1.0),
}
_COLLISION_TYPE_ITEMS = tuple(
    (
        collision_type.name,
        collision_type.name.replace("_", " ").title(),
        f"Use an MDATR {collision_type.name} collision primitive",
        int(collision_type),
    )
    for collision_type in CollisionType
)


class MdatrSceneError(RuntimeError):
    """Raised when Blender scene data cannot represent a valid MDATR document."""


@dataclass(frozen=True, slots=True)
class MdatrValidationIssue:
    """One actionable validation failure associated with a Blender ID when possible."""

    severity: str
    code: str
    message: str
    object_name: str = ""

    def format(self):
        target = f" [{self.object_name}]" if self.object_name else ""
        return f"{self.severity} {self.code}{target}: {self.message}"


def _compact_json(payload):
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def _read_json_property(id_block, key, label):
    raw = id_block.get(key)
    if not isinstance(raw, str) or not raw:
        raise MdatrSceneError(f"{label} is missing versioned MDATR metadata property {key!r}")
    try:
        payload = json.loads(raw)
    except (TypeError, ValueError) as exc:
        raise MdatrSceneError(f"{label} has invalid JSON in {key!r}: {exc}") from exc
    if not isinstance(payload, dict):
        raise MdatrSceneError(f"{label} metadata {key!r} must be a JSON object")
    version = payload.get("v")
    if version != _SCHEMA_VERSION:
        raise MdatrSceneError(
            f"{label} metadata {key!r} has schema version {version!r}; "
            f"expected {_SCHEMA_VERSION}"
        )
    return payload


def _write_json_property(id_block, key, payload):
    value = dict(payload)
    value["v"] = _SCHEMA_VERSION
    id_block[key] = _compact_json(value)


def _finite_float(value, label):
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise MdatrSceneError(f"{label} must be numeric, got {value!r}") from exc
    if not math.isfinite(number):
        raise MdatrSceneError(f"{label} must be finite, got {number!r}")
    return number


def _finite_tuple(values, size, label):
    try:
        result = tuple(_finite_float(value, f"{label}[{index}]") for index, value in enumerate(values))
    except TypeError as exc:
        raise MdatrSceneError(f"{label} must be an iterable with {size} values") from exc
    if len(result) != size:
        raise MdatrSceneError(f"{label} must contain {size} values, got {len(result)}")
    return result


def _record_dimensions(values, collision_type, label):
    return _finite_tuple(values, collision_dimension_count(collision_type), label)


def _float32_token(value, label):
    number = _finite_float(value, label)
    try:
        return struct.pack("<f", number).hex()
    except OverflowError as exc:
        raise MdatrSceneError(f"{label} is outside the finite float32 range: {number!r}") from exc


def _matrix_payload(obj):
    return [
        _float32_token(obj.matrix_world[row][column], f"{obj.name} matrix[{row}][{column}]")
        for row in range(4)
        for column in range(4)
    ]


def _mesh_vertex_digest(mesh):
    digest = hashlib.sha256()
    digest.update(struct.pack("<I", len(mesh.vertices)))
    for vertex in mesh.vertices:
        for component in vertex.co:
            digest.update(struct.pack("<f", _finite_float(component, f"{mesh.name} vertex")))
    return digest.hexdigest()


def _mesh_geometry_digest(mesh):
    digest = hashlib.sha256()
    digest.update(bytes.fromhex(_mesh_vertex_digest(mesh)))
    digest.update(struct.pack("<I", len(mesh.polygons)))
    for polygon in mesh.polygons:
        indices = tuple(int(index) for index in polygon.vertices)
        digest.update(struct.pack("<I", len(indices)))
        for index in indices:
            digest.update(struct.pack("<I", index))
    return digest.hexdigest()


def _collision_metadata(obj):
    payload = _read_json_property(obj, _COLLISION_META_KEY, f"Object {obj.name!r}")
    if payload.get("kind") != "collision":
        raise MdatrSceneError(f"Object {obj.name!r} collision metadata has an invalid kind")
    try:
        index = int(payload["index"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MdatrSceneError(f"Object {obj.name!r} collision metadata has no valid index") from exc
    if index < 0:
        raise MdatrSceneError(f"Object {obj.name!r} collision index must not be negative")
    type_name = payload.get("type")
    try:
        collision_type = CollisionType[str(type_name)]
    except (KeyError, TypeError) as exc:
        raise MdatrSceneError(
            f"Object {obj.name!r} collision metadata has unsupported type {type_name!r}"
        ) from exc
    name = payload.get("name")
    if not isinstance(name, str):
        raise MdatrSceneError(f"Object {obj.name!r} collision record name must be text")
    dimensions = _record_dimensions(
        payload.get("dimensions", ()), collision_type, f"Object {obj.name!r} dimensions"
    )
    geometry = payload.get("geometry")
    if not isinstance(geometry, str) or len(geometry) != 64:
        raise MdatrSceneError(f"Object {obj.name!r} collision metadata has no geometry fingerprint")
    return {
        "index": index,
        "type": collision_type,
        "name": name,
        "dimensions": dimensions,
        "geometry": geometry,
    }


def _height_metadata(obj):
    payload = _read_json_property(obj, _HEIGHT_META_KEY, f"Object {obj.name!r}")
    if payload.get("kind") != "height":
        raise MdatrSceneError(f"Object {obj.name!r} height metadata has an invalid kind")
    try:
        index = int(payload["index"])
    except (KeyError, TypeError, ValueError) as exc:
        raise MdatrSceneError(f"Object {obj.name!r} height metadata has no valid index") from exc
    if index < 0:
        raise MdatrSceneError(f"Object {obj.name!r} height index must not be negative")
    name = payload.get("name")
    if not isinstance(name, str):
        raise MdatrSceneError(f"Object {obj.name!r} height record name must be text")
    return {"index": index, "name": name}


def _collection_state(collection):
    payload = _read_json_property(collection, _COLLECTION_STATE_KEY, f"Collection {collection.name!r}")
    if payload.get("kind") != "document":
        raise MdatrSceneError(f"Collection {collection.name!r} is not an MDATR document collection")
    baseline = payload.get("baseline")
    original_sha256 = payload.get("original_sha256")
    original_zlib = payload.get("original_zlib")
    source_path = payload.get("source_path", "")
    record_baselines = payload.get("record_baselines")
    if not isinstance(baseline, str) or len(baseline) != 64:
        raise MdatrSceneError(f"Collection {collection.name!r} has no valid scene baseline digest")
    if not isinstance(original_sha256, str) or len(original_sha256) != 64:
        raise MdatrSceneError(f"Collection {collection.name!r} has no valid original-byte digest")
    if not isinstance(original_zlib, str) or not original_zlib:
        raise MdatrSceneError(f"Collection {collection.name!r} has no persisted original bytes")
    if not isinstance(source_path, str):
        raise MdatrSceneError(f"Collection {collection.name!r} source path metadata must be text")
    if not isinstance(record_baselines, dict):
        raise MdatrSceneError(f"Collection {collection.name!r} has no per-record baselines")
    for key in ("collisions", "heights"):
        values = record_baselines.get(key)
        if not isinstance(values, list) or any(
            not isinstance(value, str) or len(value) != 64 for value in values
        ):
            raise MdatrSceneError(
                f"Collection {collection.name!r} has invalid {key} record baselines"
            )
    return payload


def _encode_original_bytes(data):
    if not isinstance(data, bytes):
        raise TypeError(f"MDATR original data must be bytes, got {type(data).__name__}")
    return base64.b64encode(zlib.compress(data, level=9)).decode("ascii")


def _decode_original_bytes(collection, state):
    try:
        compressed = base64.b64decode(state["original_zlib"].encode("ascii"), validate=True)
        data = zlib.decompress(compressed)
    except (KeyError, UnicodeError, ValueError, zlib.error) as exc:
        raise MdatrSceneError(
            f"Collection {collection.name!r} has corrupt persisted original MDATR bytes: {exc}"
        ) from exc
    actual_digest = hashlib.sha256(data).hexdigest()
    expected_digest = state["original_sha256"]
    if actual_digest != expected_digest:
        raise MdatrSceneError(
            f"Collection {collection.name!r} original MDATR byte digest mismatch: "
            f"expected {expected_digest}, got {actual_digest}"
        )
    return data


def _new_collection_state(
    source_path,
    original_bytes,
    baseline,
    record_baselines,
):
    return {
        "baseline": baseline,
        "kind": "document",
        "original_sha256": hashlib.sha256(original_bytes).hexdigest(),
        "original_zlib": _encode_original_bytes(original_bytes),
        "record_baselines": record_baselines,
        "source_path": str(source_path or ""),
    }


def _collision_mesh_data(collision_type, dimensions):
    dimensions = _record_dimensions(dimensions, collision_type, f"{collision_type.name} dimensions")
    game_vertices = []
    faces = []

    if collision_type == CollisionType.PLANE:
        half_x, half_y = dimensions[0] * 0.5, dimensions[1] * 0.5
        game_vertices = [
            (-half_x, -half_y, 0.0),
            (half_x, -half_y, 0.0),
            (half_x, half_y, 0.0),
            (-half_x, half_y, 0.0),
        ]
        faces = [(0, 1, 2, 3)]
    elif collision_type in {CollisionType.BOX, CollisionType.AABB, CollisionType.OBB}:
        half_x, half_y, half_z = (value * 0.5 for value in dimensions)
        game_vertices = [
            (-half_x, -half_y, -half_z),
            (half_x, -half_y, -half_z),
            (half_x, half_y, -half_z),
            (-half_x, half_y, -half_z),
            (-half_x, -half_y, half_z),
            (half_x, -half_y, half_z),
            (half_x, half_y, half_z),
            (-half_x, half_y, half_z),
        ]
        faces = [
            (0, 3, 2, 1),
            (4, 5, 6, 7),
            (0, 1, 5, 4),
            (1, 2, 6, 5),
            (2, 3, 7, 6),
            (3, 0, 4, 7),
        ]
    elif collision_type == CollisionType.SPHERE:
        radius = dimensions[0]
        game_vertices = [
            (radius, 0.0, 0.0),
            (-radius, 0.0, 0.0),
            (0.0, radius, 0.0),
            (0.0, -radius, 0.0),
            (0.0, 0.0, radius),
            (0.0, 0.0, -radius),
        ]
        faces = [
            (4, 0, 2),
            (4, 2, 1),
            (4, 1, 3),
            (4, 3, 0),
            (5, 2, 0),
            (5, 1, 2),
            (5, 3, 1),
            (5, 0, 3),
        ]
    elif collision_type == CollisionType.CYLINDER:
        radius, height = dimensions
        half_height = height * 0.5
        for index in range(_CYLINDER_SEGMENTS):
            angle = (math.tau * index) / _CYLINDER_SEGMENTS
            x = radius * math.cos(angle)
            y = radius * math.sin(angle)
            game_vertices.append((x, y, -half_height))
            game_vertices.append((x, y, half_height))
        for index in range(_CYLINDER_SEGMENTS):
            next_index = (index + 1) % _CYLINDER_SEGMENTS
            faces.append((index * 2, next_index * 2, next_index * 2 + 1, index * 2 + 1))
        faces.append(tuple(index * 2 for index in reversed(range(_CYLINDER_SEGMENTS))))
        faces.append(tuple(index * 2 + 1 for index in range(_CYLINDER_SEGMENTS)))
    else:
        raise MdatrSceneError(f"Unsupported collision primitive {collision_type!r}")

    blender_vertices = [tuple(game_to_blender_vector(vertex)) for vertex in game_vertices]
    return blender_vertices, faces


def _height_mesh_data(record):
    vertices = [tuple(game_to_blender_position(vertex)) for vertex in record.vertices]
    faces = [(index, index + 1, index + 2) for index in range(0, len(vertices) - 2, 3)]
    return vertices, faces


def _new_mesh_object(collection, name, vertices, faces):
    mesh = bpy.data.meshes.new(f"{name} Mesh")
    try:
        mesh.from_pydata(vertices, [], faces)
        mesh.update()
        obj = bpy.data.objects.new(name, mesh)
        collection.objects.link(obj)
    except Exception:
        if mesh.users == 0:
            bpy.data.meshes.remove(mesh)
        raise
    return obj


def _set_collision_display(obj, collision_type):
    obj.color = _COLLISION_COLORS[collision_type]
    obj.display_type = 'WIRE'
    obj.show_in_front = True
    obj.hide_render = True


def _collision_object_name(index, record_name):
    return f"MDATR Collision {index:03d} {record_name}"


def _height_object_name(index, record_name):
    return f"MDATR Height {index:03d} {record_name}"


def _create_collision_object(collection, index, record):
    if not isinstance(record.type, CollisionType):
        raise MdatrSceneError(
            f"Collision {index} has type {record.type!r}, expected a CollisionType value"
        )
    dimensions = _record_dimensions(record.dimensions, record.type, f"Collision {index} dimensions")
    vertices, faces = _collision_mesh_data(record.type, dimensions)
    obj = _new_mesh_object(
        collection,
        _collision_object_name(index, record.name),
        vertices,
        faces,
    )
    obj.location = _finite_tuple(
        game_to_blender_position(record.position), 3, f"Collision {index} Blender position"
    )
    obj.rotation_mode = 'QUATERNION'
    obj.rotation_quaternion = _finite_tuple(
        game_to_blender_quaternion(record.rotation),
        4,
        f"Collision {index} Blender rotation",
    )
    obj.scale = (1.0, 1.0, 1.0)
    _set_collision_display(obj, record.type)
    _write_json_property(
        obj,
        _COLLISION_META_KEY,
        {
            "dimensions": list(dimensions),
            "geometry": _mesh_geometry_digest(obj.data),
            "index": index,
            "kind": "collision",
            "name": record.name,
            "type": record.type.name,
        },
    )
    return obj


def _create_height_object(collection, index, record):
    vertices, faces = _height_mesh_data(record)
    obj = _new_mesh_object(collection, _height_object_name(index, record.name), vertices, faces)
    obj.display_type = 'WIRE'
    obj.show_in_front = False
    obj.hide_render = True
    _write_json_property(
        obj,
        _HEIGHT_META_KEY,
        {"index": index, "kind": "height", "name": record.name},
    )
    return obj


def _remove_collection_contents(collection):
    meshes = []
    for obj in list(collection.objects):
        data = obj.data if isinstance(obj.data, bpy.types.Mesh) else None
        bpy.data.objects.remove(obj, do_unlink=True)
        if data is not None:
            meshes.append(data)
    for mesh in meshes:
        if mesh.users == 0 and mesh.name in bpy.data.meshes:
            bpy.data.meshes.remove(mesh)
    if collection.name in bpy.data.collections:
        bpy.data.collections.remove(collection)


def _ensure_flat_collection(collection):
    if collection.children:
        child_names = ", ".join(sorted(child.name for child in collection.children))
        raise MdatrSceneError(
            f"Collection {collection.name!r} contains child collection(s) {child_names}; "
            "MDATR records must remain directly in their dedicated collection"
        )


def _ensure_object_mode_for_scene_read(collection):
    editing = sorted(obj.name for obj in collection.objects if obj.mode != 'OBJECT')
    if editing:
        raise MdatrSceneError(
            "Exit Edit Mode before validating or exporting MDATR objects: "
            + ", ".join(editing)
        )


def _object_scene_payload(obj):
    has_collision = isinstance(obj.get(_COLLISION_META_KEY), str)
    has_height = isinstance(obj.get(_HEIGHT_META_KEY), str)
    if has_collision and has_height:
        raise MdatrSceneError(
            f"Object {obj.name!r} is tagged as both collision and height data"
        )
    if has_collision:
        metadata = _collision_metadata(obj)
        if not isinstance(obj.data, bpy.types.Mesh):
            raise MdatrSceneError(f"Collision object {obj.name!r} must own a mesh")
        return {
            "dimensions": [
                _float32_token(value, f"{obj.name} dimension")
                for value in metadata["dimensions"]
            ],
            "geometry": _mesh_geometry_digest(obj.data),
            "index": metadata["index"],
            "kind": "collision",
            "matrix": _matrix_payload(obj),
            "name": metadata["name"],
            "type": metadata["type"].name,
        }
    if has_height:
        metadata = _height_metadata(obj)
        if not isinstance(obj.data, bpy.types.Mesh):
            raise MdatrSceneError(f"Height object {obj.name!r} must own a mesh")
        return {
            "index": metadata["index"],
            "kind": "height",
            "matrix": _matrix_payload(obj),
            "name": metadata["name"],
            "vertices": _mesh_vertex_digest(obj.data),
        }
    return {"kind": "untagged", "name": obj.name}


def _object_scene_digest(obj):
    encoded = _compact_json(_object_scene_payload(obj)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def _scene_payload(collection):
    _ensure_flat_collection(collection)
    _ensure_object_mode_for_scene_read(collection)
    payload = [_object_scene_payload(obj) for obj in collection.objects]
    payload.sort(key=lambda item: (item["kind"], int(item.get("index", -1)), item.get("name", "")))
    return payload


def _record_baselines(collection):
    collision_objects = _ordered_tagged_objects(
        collection, _COLLISION_META_KEY, _collision_metadata, "collision"
    )
    height_objects = _ordered_tagged_objects(
        collection, _HEIGHT_META_KEY, _height_metadata, "height"
    )
    return {
        "collisions": [_object_scene_digest(obj) for obj in collision_objects],
        "heights": [_object_scene_digest(obj) for obj in height_objects],
    }


def _scene_digest(collection):
    encoded = _compact_json(_scene_payload(collection)).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def import_mdatr_document(
    context,
    document,
    *,
    source_path="",
    source_bytes=None,
    collection_name="",
):
    """Create one isolated Blender collection for a parsed MDATR document."""

    if not isinstance(document, MdatrDocument):
        raise TypeError(f"document must be MdatrDocument, got {type(document).__name__}")
    if context is None or context.scene is None:
        raise MdatrSceneError("MDATR import requires an active Blender scene")
    if source_bytes is None:
        source_bytes = serialize_mdatr(document)
    if not isinstance(source_bytes, bytes):
        raise TypeError(f"source_bytes must be bytes, got {type(source_bytes).__name__}")
    source_document = parse_mdatr(source_bytes)
    serialized_document = parse_mdatr(serialize_mdatr(document))
    if source_document != serialized_document:
        raise MdatrSceneError(
            "source_bytes are semantically different from the MdatrDocument supplied for import"
        )

    source_stem = Path(source_path).stem if source_path else "Untitled"
    requested_name = collection_name or f"MDATR {source_stem}"
    collection = bpy.data.collections.new(requested_name)
    context.scene.collection.children.link(collection)
    collection.hide_render = True
    try:
        for index, record in enumerate(document.collisions):
            _create_collision_object(collection, index, record)
        for index, record in enumerate(document.heights):
            _create_height_object(collection, index, record)
        context.view_layer.update()
        baseline = _scene_digest(collection)
        record_baselines = _record_baselines(collection)
        _write_json_property(
            collection,
            _COLLECTION_STATE_KEY,
            _new_collection_state(
                source_path,
                source_bytes,
                baseline,
                record_baselines,
            ),
        )
    except Exception:
        _remove_collection_contents(collection)
        raise
    return collection


def load_mdatr_file(context, filepath, *, collection_name=""):
    """Parse an MDATR file and create its dedicated Blender collection."""

    resolved_path = Path(bpy.path.abspath(str(filepath or ""))).resolve()
    if not resolved_path.is_file():
        raise MdatrSceneError(f"MDATR source file does not exist: {resolved_path}")
    data = resolved_path.read_bytes()
    document = parse_mdatr(data)
    return import_mdatr_document(
        context,
        document,
        source_path=str(resolved_path),
        source_bytes=data,
        collection_name=collection_name,
    )


def _matrix_has_shear(matrix, tolerance=_FLOAT_TOLERANCE):
    axes = [
        Vector((matrix[0][column], matrix[1][column], matrix[2][column]))
        for column in range(3)
    ]
    for axis in axes:
        if axis.length <= tolerance:
            return True
    normalized = [axis.normalized() for axis in axes]
    return any(
        abs(normalized[left].dot(normalized[right])) > tolerance
        for left in range(3)
        for right in range(left + 1, 3)
    )

def _game_axis_scale_factors(blender_scale):
    factors = []
    blender_scale = _finite_tuple(blender_scale, 3, "Blender object scale")
    for axis_index in range(3):
        game_axis = [0.0, 0.0, 0.0]
        game_axis[axis_index] = 1.0
        blender_axis = Vector(game_to_blender_vector(tuple(game_axis)))
        if blender_axis.length == 0.0:
            raise MdatrSceneError(
                f"Coordinate conversion mapped game axis {axis_index} to a zero vector"
            )
        scaled_axis = Vector(
            (
                blender_axis.x * blender_scale[0],
                blender_axis.y * blender_scale[1],
                blender_axis.z * blender_scale[2],
            )
        )
        factors.append(scaled_axis.length / blender_axis.length)
    return tuple(factors)


def _close_scale(left, right):
    return math.isclose(left, right, rel_tol=_FLOAT_TOLERANCE, abs_tol=_FLOAT_TOLERANCE)


def _effective_dimensions(obj, collision_type, base_dimensions, blender_scale):
    scale_x, scale_y, scale_z = _game_axis_scale_factors(blender_scale)
    if min(scale_x, scale_y, scale_z) <= 0.0:
        raise MdatrSceneError(f"Collision object {obj.name!r} has a zero scale axis")

    if collision_type == CollisionType.PLANE:
        return (base_dimensions[0] * scale_x, base_dimensions[1] * scale_y)
    if collision_type == CollisionType.SPHERE:
        if not (_close_scale(scale_x, scale_y) and _close_scale(scale_x, scale_z)):
            raise MdatrSceneError(
                f"Sphere collision {obj.name!r} requires uniform scale; "
                f"got ({scale_x:.6g}, {scale_y:.6g}, {scale_z:.6g})"
            )
        uniform_scale = (scale_x + scale_y + scale_z) / 3.0
        return (base_dimensions[0] * uniform_scale,)
    if collision_type == CollisionType.CYLINDER:
        if not _close_scale(scale_x, scale_y):
            raise MdatrSceneError(
                f"Cylinder collision {obj.name!r} requires equal radial X/Y scale; "
                f"got ({scale_x:.6g}, {scale_y:.6g})"
            )
        radial_scale = (scale_x + scale_y) * 0.5
        return (base_dimensions[0] * radial_scale, base_dimensions[1] * scale_z)
    return tuple(
        base_dimensions[index] * (scale_x, scale_y, scale_z)[index]
        for index in range(3)
    )


def _collision_record_from_object(obj, *, require_canonical_geometry=True):
    if obj.type != 'MESH' or not isinstance(obj.data, bpy.types.Mesh):
        raise MdatrSceneError(f"Collision object {obj.name!r} must be a mesh object")
    if obj.mode != 'OBJECT':
        raise MdatrSceneError(
            f"Exit Edit Mode before reading collision object {obj.name!r}"
        )
    metadata = _collision_metadata(obj)
    current_geometry = _mesh_geometry_digest(obj.data)
    if require_canonical_geometry and current_geometry != metadata["geometry"]:
        raise MdatrSceneError(
            f"Collision object {obj.name!r} mesh geometry was edited directly; "
            "use the MDATR collision property editor so dimensions remain serializable"
        )

    matrix = obj.matrix_world
    if _matrix_has_shear(matrix):
        raise MdatrSceneError(
            f"Collision object {obj.name!r} has a zero-scale or sheared world transform; "
            "MDATR supports translation, quaternion rotation, and primitive dimensions only"
        )
    determinant = matrix.to_3x3().determinant()
    if determinant <= 0.0:
        raise MdatrSceneError(
            f"Collision object {obj.name!r} has a mirrored transform; apply a positive scale"
        )
    location, rotation, scale = matrix.decompose()
    dimensions = _effective_dimensions(
        obj, metadata["type"], metadata["dimensions"], tuple(scale)
    )
    position = _finite_tuple(
        blender_to_game_position(tuple(location)), 3, f"Collision {obj.name!r} position"
    )
    game_rotation = _finite_tuple(
        blender_to_game_quaternion(tuple(rotation)), 4, f"Collision {obj.name!r} rotation"
    )
    return CollisionRecord(
        type=metadata["type"],
        name=metadata["name"],
        position=position,
        dimensions=dimensions,
        rotation=game_rotation,
    )


def _height_record_from_object(obj):
    if obj.type != 'MESH' or not isinstance(obj.data, bpy.types.Mesh):
        raise MdatrSceneError(f"Height object {obj.name!r} must be a mesh object")
    if obj.mode != 'OBJECT':
        raise MdatrSceneError(
            f"Exit Edit Mode before reading height object {obj.name!r}"
        )
    metadata = _height_metadata(obj)
    vertices = []
    matrix = obj.matrix_world
    for vertex in obj.data.vertices:
        world_position = matrix @ vertex.co
        vertices.append(
            _finite_tuple(
                blender_to_game_position(tuple(world_position)),
                3,
                f"Height {obj.name!r} vertex {vertex.index}",
            )
        )
    return HeightRecord(name=metadata["name"], vertices=tuple(vertices))


def _ordered_tagged_objects(collection, metadata_key, metadata_reader, kind_label):
    indexed = []
    for obj in collection.objects:
        if isinstance(obj.get(metadata_key), str):
            metadata = metadata_reader(obj)
            indexed.append((metadata["index"], obj))
    indexed.sort(key=lambda item: item[0])
    actual_indices = [index for index, _obj in indexed]
    expected_indices = list(range(len(indexed)))
    if actual_indices != expected_indices:
        raise MdatrSceneError(
            f"Collection {collection.name!r} {kind_label} indices must be contiguous from zero; "
            f"got {actual_indices!r}"
        )
    return [obj for _index, obj in indexed]


def document_from_collection(collection):
    """Reconstruct an MDATR document while retaining raw bytes for untouched records."""

    _ensure_flat_collection(collection)
    _ensure_object_mode_for_scene_read(collection)
    state = _collection_state(collection)
    original = parse_mdatr(_decode_original_bytes(collection, state))
    for obj in collection.objects:
        has_collision = isinstance(obj.get(_COLLISION_META_KEY), str)
        has_height = isinstance(obj.get(_HEIGHT_META_KEY), str)
        if has_collision == has_height:
            if has_collision:
                raise MdatrSceneError(
                    f"Object {obj.name!r} is tagged as both collision and height data"
                )
            raise MdatrSceneError(
                f"Collection {collection.name!r} contains untagged object {obj.name!r}; "
                "move it out of the dedicated MDATR collection before export"
            )

    collision_objects = _ordered_tagged_objects(
        collection, _COLLISION_META_KEY, _collision_metadata, "collision"
    )
    height_objects = _ordered_tagged_objects(
        collection, _HEIGHT_META_KEY, _height_metadata, "height"
    )
    baselines = state["record_baselines"]
    if (
        len(collision_objects) != len(original.collisions)
        or len(collision_objects) != len(baselines["collisions"])
        or len(height_objects) != len(original.heights)
        or len(height_objects) != len(baselines["heights"])
    ):
        raise MdatrSceneError(
            f"Collection {collection.name!r} record counts no longer match its persisted baseline"
        )

    collisions = []
    for index, obj in enumerate(collision_objects):
        if _object_scene_digest(obj) == baselines["collisions"][index]:
            collisions.append(original.collisions[index])
        else:
            collisions.append(_collision_record_from_object(obj))
    heights = []
    for index, obj in enumerate(height_objects):
        if _object_scene_digest(obj) == baselines["heights"][index]:
            heights.append(original.heights[index])
        else:
            heights.append(_height_record_from_object(obj))
    return MdatrDocument(
        collisions=tuple(collisions),
        heights=tuple(heights),
        trailing_bytes=original.trailing_bytes,
    )


def validate_mdatr_collection(collection):
    """Return all actionable scene and core-serialization failures for one collection."""

    issues = []
    try:
        state = _collection_state(collection)
        _decode_original_bytes(collection, state)
    except Exception as exc:
        issues.append(MdatrValidationIssue("ERROR", "COLLECTION_METADATA", str(exc)))

    if collection.children:
        child_names = ", ".join(sorted(child.name for child in collection.children))
        issues.append(
            MdatrValidationIssue(
                "ERROR",
                "CHILD_COLLECTION",
                f"Move records out of child collection(s) before export: {child_names}",
            )
        )

    collision_indices = []
    height_indices = []
    for obj in collection.objects:
        if obj.mode != 'OBJECT':
            issues.append(
                MdatrValidationIssue(
                    "ERROR",
                    "EDIT_MODE",
                    "Exit Edit Mode before validating or exporting this MDATR object",
                    obj.name,
                )
            )
            continue
        has_collision = isinstance(obj.get(_COLLISION_META_KEY), str)
        has_height = isinstance(obj.get(_HEIGHT_META_KEY), str)
        if has_collision and has_height:
            issues.append(
                MdatrValidationIssue(
                    "ERROR",
                    "AMBIGUOUS_OBJECT",
                    "Object is tagged as both collision and height data",
                    obj.name,
                )
            )
            continue
        if not has_collision and not has_height:
            issues.append(
                MdatrValidationIssue(
                    "ERROR",
                    "UNTAGGED_OBJECT",
                    "Move this object out of the dedicated MDATR collection before export",
                    obj.name,
                )
            )
            continue
        try:
            if has_collision:
                metadata = _collision_metadata(obj)
                collision_indices.append(metadata["index"])
                _collision_record_from_object(obj)
            else:
                metadata = _height_metadata(obj)
                height_indices.append(metadata["index"])
                _height_record_from_object(obj)
        except Exception as exc:
            issues.append(MdatrValidationIssue("ERROR", "INVALID_RECORD", str(exc), obj.name))

    for label, indices in (("collision", collision_indices), ("height", height_indices)):
        sorted_indices = sorted(indices)
        expected = list(range(len(indices)))
        if sorted_indices != expected:
            issues.append(
                MdatrValidationIssue(
                    "ERROR",
                    "NONCONTIGUOUS_INDICES",
                    f"{label.title()} indices must be contiguous from zero; got {sorted_indices!r}",
                )
            )

    if not issues:
        try:
            document = document_from_collection(collection)
            serialize_mdatr(document)
        except Exception as exc:
            issues.append(
                MdatrValidationIssue(
                    "ERROR",
                    "CORE_SERIALIZATION",
                    f"MDATR core rejected the reconstructed document: {exc}",
                )
            )
    return tuple(issues)


def serialize_mdatr_collection(collection):
    """Serialize scene data, reusing exact imported bytes when semantic state is untouched."""

    issues = validate_mdatr_collection(collection)
    if issues:
        details = "; ".join(issue.format() for issue in issues[:8])
        if len(issues) > 8:
            details += f"; and {len(issues) - 8} more issue(s)"
        raise MdatrSceneError(f"Cannot export collection {collection.name!r}: {details}")

    state = _collection_state(collection)
    current_digest = _scene_digest(collection)
    if current_digest == state["baseline"]:
        return _decode_original_bytes(collection, state)
    return serialize_mdatr(document_from_collection(collection))


def _atomic_write(filepath, data):
    target = Path(filepath)
    if not target.parent.is_dir():
        raise MdatrSceneError(f"MDATR export directory does not exist: {target.parent}")
    descriptor, temporary_path = tempfile.mkstemp(
        prefix=f".{target.name}.", suffix=".tmp", dir=str(target.parent)
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_path, target)
    except Exception:
        try:
            os.unlink(temporary_path)
        except FileNotFoundError:
            pass
        raise


def write_mdatr_collection(collection, filepath):
    """Atomically export one MDATR collection and advance its exact-byte baseline."""

    resolved_path = Path(bpy.path.abspath(str(filepath or ""))).resolve()
    data = serialize_mdatr_collection(collection)
    _atomic_write(resolved_path, data)
    baseline = _scene_digest(collection)
    record_baselines = _record_baselines(collection)
    _write_json_property(
        collection,
        _COLLECTION_STATE_KEY,
        _new_collection_state(
            str(resolved_path),
            data,
            baseline,
            record_baselines,
        ),
    )
    return data


def _scene_collections(scene):
    result = []
    visited = set()

    def visit(parent):
        for child in parent.children:
            pointer = child.as_pointer()
            if pointer in visited:
                continue
            visited.add(pointer)
            result.append(child)
            visit(child)

    visit(scene.collection)
    return result


def _is_mdatr_collection(collection):
    return collection is not None and isinstance(collection.get(_COLLECTION_STATE_KEY), str)


def find_mdatr_collection(context, target_collection=""):
    """Resolve a target collection from an explicit name, active object, or unique scene state."""

    if target_collection:
        collection = bpy.data.collections.get(target_collection)
        if collection is None:
            raise MdatrSceneError(f"MDATR collection does not exist: {target_collection!r}")
        if not _is_mdatr_collection(collection):
            raise MdatrSceneError(f"Collection {target_collection!r} is not an MDATR collection")
        return collection

    active = getattr(context, "active_object", None) or getattr(context, "object", None)
    if active is not None:
        candidates = sorted(
            (collection for collection in active.users_collection if _is_mdatr_collection(collection)),
            key=lambda collection: collection.name,
        )
        if candidates:
            return candidates[0]

    context_collection = getattr(context, "collection", None)
    if _is_mdatr_collection(context_collection):
        return context_collection

    scene = getattr(context, "scene", None)
    candidates = [
        collection for collection in (_scene_collections(scene) if scene else ())
        if _is_mdatr_collection(collection)
    ]
    if len(candidates) == 1:
        return candidates[0]
    if len(candidates) > 1:
        raise MdatrSceneError(
            "Multiple MDATR collections are present; select an MDATR object or specify a collection"
        )
    return None


def _objects_for_scope(collection, scope):
    scope = str(scope or "ALL").upper()
    objects = []
    for obj in collection.objects:
        is_collision = isinstance(obj.get(_COLLISION_META_KEY), str)
        is_height = isinstance(obj.get(_HEIGHT_META_KEY), str)
        if scope == 'ALL' and (is_collision or is_height):
            objects.append(obj)
        elif scope == 'COLLISIONS' and is_collision:
            objects.append(obj)
        elif scope == 'HEIGHTS' and is_height:
            objects.append(obj)
    if scope not in {'ALL', 'COLLISIONS', 'HEIGHTS'}:
        raise MdatrSceneError(f"Unsupported MDATR object scope {scope!r}")
    return objects


def select_mdatr_records(
    context,
    collection,
    *,
    record_kind='ALL',
    record_index=-1,
    extend=False,
):
    """Select deterministic MDATR records transactionally in the active view layer."""

    scope = {'ALL': 'ALL', 'COLLISION': 'COLLISIONS', 'HEIGHT': 'HEIGHTS'}.get(
        str(record_kind or "ALL").upper()
    )
    if scope is None:
        raise MdatrSceneError(f"Unsupported MDATR record kind {record_kind!r}")
    candidates = _objects_for_scope(collection, scope)
    if record_index >= 0:
        selected = []
        for obj in candidates:
            metadata = (
                _collision_metadata(obj)
                if isinstance(obj.get(_COLLISION_META_KEY), str)
                else _height_metadata(obj)
            )
            if metadata["index"] == record_index:
                selected.append(obj)
        candidates = selected
    if not candidates:
        suffix = f" at index {record_index}" if record_index >= 0 else ""
        raise MdatrSceneError(f"Collection {collection.name!r} has no {record_kind} record{suffix}")
    candidates.sort(
        key=lambda obj: (
            0 if isinstance(obj.get(_COLLISION_META_KEY), str) else 1,
            (
                _collision_metadata(obj)["index"]
                if isinstance(obj.get(_COLLISION_META_KEY), str)
                else _height_metadata(obj)["index"]
            ),
        )
    )

    unavailable = [obj.name for obj in candidates if obj.name not in context.view_layer.objects]
    if unavailable:
        raise MdatrSceneError(
            "MDATR target object(s) are excluded from the active view layer: "
            + ", ".join(unavailable)
        )

    previous_active = context.view_layer.objects.active
    previous_mode = previous_active.mode if previous_active is not None else 'OBJECT'
    previous_selected = tuple(context.selected_objects)
    previous_hidden = {obj.name: bool(obj.hide_viewport) for obj in candidates}
    try:
        if previous_active is not None and previous_mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        if not extend:
            for obj in tuple(context.selected_objects):
                obj.select_set(False)
        for obj in candidates:
            obj.hide_viewport = False
            obj.select_set(True)
            if not obj.select_get():
                raise MdatrSceneError(
                    f"MDATR object {obj.name!r} is hidden by the active view layer"
                )
        context.view_layer.objects.active = candidates[0]
    except Exception:
        active = context.view_layer.objects.active
        if active is not None and active.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for obj in tuple(context.selected_objects):
            obj.select_set(False)
        for obj in candidates:
            if obj.name in bpy.data.objects:
                obj.hide_viewport = previous_hidden[obj.name]
        for obj in previous_selected:
            if obj.name in context.view_layer.objects:
                obj.select_set(True)
        if previous_active is not None and previous_active.name in context.view_layer.objects:
            context.view_layer.objects.active = previous_active
            if previous_mode != 'OBJECT':
                bpy.ops.object.mode_set(mode=previous_mode)
        raise
    return tuple(candidates)


def set_mdatr_visibility(collection, *, scope='ALL', action='TOGGLE'):
    """Set viewport visibility for collision or height records in one MDATR collection."""

    objects = _objects_for_scope(collection, scope)
    if not objects:
        raise MdatrSceneError(f"Collection {collection.name!r} has no objects in scope {scope!r}")
    action = str(action or "TOGGLE").upper()
    if action == 'SHOW':
        hidden = False
    elif action == 'HIDE':
        hidden = True
    elif action == 'TOGGLE':
        hidden = not all(obj.hide_viewport for obj in objects)
    else:
        raise MdatrSceneError(f"Unsupported MDATR visibility action {action!r}")
    for obj in objects:
        obj.hide_viewport = hidden
    return len(objects)


def _collection_identity(collection):
    raw = collection.get(_COLLECTION_ID_KEY)
    if isinstance(raw, str) and raw:
        payload = _read_json_property(
            collection,
            _COLLECTION_ID_KEY,
            f"Collection {collection.name!r}",
        )
        identity = payload.get("id")
        if isinstance(identity, str) and len(identity) == 32:
            return identity
        raise MdatrSceneError(
            f"Collection {collection.name!r} has malformed stable identity metadata"
        )
    identity = uuid.uuid4().hex
    try:
        _write_json_property(collection, _COLLECTION_ID_KEY, {"id": identity})
    except Exception as exc:
        raise MdatrSceneError(
            f"Cannot persist a rename-stable identity on collection {collection.name!r}: {exc}"
        ) from exc
    return identity


def _layer_collection_entries(view_layer):
    entries = []

    def visit(parent, parent_path):
        for child in parent.children:
            identity = _collection_identity(child.collection)
            path = parent_path + (identity,)
            entries.append((path, child))
            visit(child, path)

    visit(view_layer.layer_collection, ())
    return entries


def _isolation_state(view_layer):
    raw = view_layer.get(_ISOLATION_STATE_KEY)
    if not isinstance(raw, str) or not raw:
        return None
    return _read_json_property(
        view_layer,
        _ISOLATION_STATE_KEY,
        f"View layer {view_layer.name!r}",
    )


def _restore_view_layer_isolation(view_layer):
    state = _isolation_state(view_layer)
    if state is None:
        return False
    snapshots = state.get("layers")
    if not isinstance(snapshots, list):
        raise MdatrSceneError(
            f"View layer {view_layer.name!r} has malformed MDATR isolation metadata"
        )
    current = {path: layer for path, layer in _layer_collection_entries(view_layer)}
    resolved = []
    for snapshot in snapshots:
        if not isinstance(snapshot, dict):
            raise MdatrSceneError(
                f"View layer {view_layer.name!r} has malformed isolation entry"
            )
        raw_path = snapshot.get("path")
        if (
            not isinstance(raw_path, list)
            or not raw_path
            or any(not isinstance(value, str) for value in raw_path)
        ):
            raise MdatrSceneError(
                f"View layer {view_layer.name!r} has malformed isolation path"
            )
        path = tuple(raw_path)
        layer = current.get(path)
        if layer is None:
            raise MdatrSceneError(
                "Cannot restore MDATR isolation because the collection hierarchy changed"
            )
        resolved.append((layer, bool(snapshot.get("exclude")), bool(snapshot.get("hide"))))
    for layer, exclude, hide in resolved:
        layer.exclude = exclude
        layer.hide_viewport = hide
    del view_layer[_ISOLATION_STATE_KEY]
    return True


def restore_mdatr_isolation(owner):
    """Restore layer-scoped visibility by persisted collection identity."""

    if isinstance(owner, bpy.types.ViewLayer):
        return _restore_view_layer_isolation(owner)
    if isinstance(owner, bpy.types.Scene):
        restored = False
        for view_layer in owner.view_layers:
            restored = _restore_view_layer_isolation(view_layer) or restored
        return restored
    raise TypeError("restore_mdatr_isolation expects a ViewLayer or Scene")


def isolate_mdatr_collection(view_layer, collection):
    """Isolate one MDATR collection in one view layer without global visibility leaks."""

    if not isinstance(view_layer, bpy.types.ViewLayer):
        raise TypeError("isolate_mdatr_collection expects an active ViewLayer")
    if _isolation_state(view_layer) is not None:
        _restore_view_layer_isolation(view_layer)
    entries = _layer_collection_entries(view_layer)
    target_identity = _collection_identity(collection)
    target_paths = [path for path, layer in entries if layer.collection == collection]
    if not target_paths:
        raise MdatrSceneError(
            f"Collection {collection.name!r} is not linked into view layer {view_layer.name!r}"
        )
    snapshots = [
        {
            "exclude": bool(layer.exclude),
            "hide": bool(layer.hide_viewport),
            "path": list(path),
        }
        for path, layer in entries
    ]
    _write_json_property(
        view_layer,
        _ISOLATION_STATE_KEY,
        {"layers": snapshots, "target": target_identity},
    )

    keep_paths = set()
    for target_path in target_paths:
        keep_paths.update(target_path[:index] for index in range(1, len(target_path) + 1))
        keep_paths.update(
            path for path, _layer in entries if path[: len(target_path)] == target_path
        )
    target_path_set = set(target_paths)
    for path, layer in entries:
        if path in keep_paths:
            if path in target_path_set or any(
                target_path[: len(path)] == path for target_path in target_paths
            ):
                layer.exclude = False
                layer.hide_viewport = False
        else:
            layer.exclude = True
    return True


def cleanup_mdatr_collection(collection):
    """Remove one imported MDATR collection and only the object/mesh data it owns."""

    _collection_state(collection)
    _ensure_flat_collection(collection)
    target_identity = _collection_identity(collection)
    for scene in bpy.data.scenes:
        for view_layer in scene.view_layers:
            state = _isolation_state(view_layer)
            if state is not None and state.get("target") == target_identity:
                _restore_view_layer_isolation(view_layer)

    removed_objects = 0
    removed_meshes = 0
    for obj in list(collection.objects):
        is_owned = isinstance(obj.get(_COLLISION_META_KEY), str) or isinstance(
            obj.get(_HEIGHT_META_KEY), str
        )
        if not is_owned:
            continue
        mesh = obj.data if isinstance(obj.data, bpy.types.Mesh) else None
        bpy.data.objects.remove(obj, do_unlink=True)
        removed_objects += 1
        if mesh is not None and mesh.users == 0 and mesh.name in bpy.data.meshes:
            bpy.data.meshes.remove(mesh)
            removed_meshes += 1
    collection_name = collection.name
    bpy.data.collections.remove(collection)
    return {
        "collection": collection_name,
        "collections": 1,
        "objects": removed_objects,
        "meshes": removed_meshes,
    }


def _replace_collision_geometry(obj, collision_type, dimensions):
    if obj.mode != 'OBJECT':
        raise MdatrSceneError(
            f"Exit Edit Mode before rebuilding collision object {obj.name!r}"
        )
    vertices, faces = _collision_mesh_data(collision_type, dimensions)
    obj.data.clear_geometry()
    obj.data.from_pydata(vertices, [], faces)
    obj.data.update()


def edit_collision_properties(obj, *, collision_type, name, dimensions):
    """Apply typed properties, repairing geometry and baking effective world scale."""

    if not isinstance(collision_type, CollisionType):
        raise TypeError(
            f"collision_type must be CollisionType, got {type(collision_type).__name__}"
        )
    if obj.mode != 'OBJECT':
        raise MdatrSceneError(
            f"Exit Edit Mode before editing collision object {obj.name!r}"
        )
    metadata = _collision_metadata(obj)
    _collision_record_from_object(obj, require_canonical_geometry=False)
    if not isinstance(name, str):
        raise MdatrSceneError("MDATR collision name must be text")
    dimensions = _record_dimensions(
        dimensions, collision_type, f"Collision {obj.name!r} dimensions"
    )

    if obj.parent is not None:
        parent_matrix = obj.parent.matrix_world
        if _matrix_has_shear(parent_matrix) or parent_matrix.to_3x3().determinant() <= 0.0:
            raise MdatrSceneError(
                f"Apply the parent transform before editing collision {obj.name!r}"
            )
        _parent_location, _parent_rotation, parent_scale = parent_matrix.decompose()
        if not (
            _close_scale(parent_scale.x, parent_scale.y)
            and _close_scale(parent_scale.x, parent_scale.z)
        ):
            raise MdatrSceneError(
                f"Apply non-uniform parent scale before editing collision {obj.name!r}"
            )

    location, rotation, _scale = obj.matrix_world.decompose()
    test_record = CollisionRecord(
        type=collision_type,
        name=name,
        position=_finite_tuple(
            blender_to_game_position(tuple(location)), 3, f"Collision {obj.name!r} position"
        ),
        dimensions=dimensions,
        rotation=_finite_tuple(
            blender_to_game_quaternion(tuple(rotation)), 4, f"Collision {obj.name!r} rotation"
        ),
    )
    serialize_mdatr(MdatrDocument(collisions=(test_record,)))

    unscaled_world = Matrix.Translation(location) @ rotation.to_matrix().to_4x4()
    _replace_collision_geometry(obj, collision_type, dimensions)
    obj.matrix_world = unscaled_world
    if obj.name in bpy.context.view_layer.objects:
        bpy.context.view_layer.update()
    obj.name = _collision_object_name(metadata["index"], name)
    _set_collision_display(obj, collision_type)
    _write_json_property(
        obj,
        _COLLISION_META_KEY,
        {
            "dimensions": list(dimensions),
            "geometry": _mesh_geometry_digest(obj.data),
            "index": metadata["index"],
            "kind": "collision",
            "name": name,
            "type": collision_type.name,
        },
    )
    return obj


def _resolve_collision_object(context, target_object=""):
    obj = bpy.data.objects.get(target_object) if target_object else getattr(context, "object", None)
    if obj is None:
        raise MdatrSceneError("Select an MDATR collision object")
    if not isinstance(obj.get(_COLLISION_META_KEY), str):
        raise MdatrSceneError(f"Object {obj.name!r} is not an MDATR collision object")
    if obj.mode != 'OBJECT':
        raise MdatrSceneError(
            f"Exit Edit Mode before editing collision object {obj.name!r}"
        )
    return obj


def _store_validation_report(collection, issues):
    _write_json_property(
        collection,
        _VALIDATION_REPORT_KEY,
        {
            "issues": [
                {
                    "code": issue.code,
                    "message": issue.message,
                    "object": issue.object_name,
                    "severity": issue.severity,
                }
                for issue in issues
            ],
            "status": "ERROR" if issues else "PASS",
        },
    )


class GR2_OT_mdatr_import(bpy.types.Operator, ImportHelper):
    """Import collision and height data into an isolated collection"""

    bl_idname = "import_scene.mdatr"
    bl_label = "Import MDATR"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".mdatr"
    filter_glob: StringProperty(default="*.mdatr", options={'HIDDEN'})

    def execute(self, context):
        collection = None
        try:
            collection = load_mdatr_file(context, self.filepath)
            if collection.objects:
                selected = select_mdatr_records(
                    context,
                    collection,
                    record_kind='ALL',
                    record_index=-1,
                    extend=False,
                )
            else:
                selected = ()
        except Exception as exc:
            if collection is not None and collection.name in bpy.data.collections:
                _remove_collection_contents(collection)
            self.report({'ERROR'}, f"MDATR import failed: {exc}")
            return {'CANCELLED'}
        self.report(
            {'INFO'},
            f"Imported {len(selected)} MDATR record(s) into {collection.name!r}",
        )
        return {'FINISHED'}


class GR2_OT_mdatr_export(bpy.types.Operator, ExportHelper):
    """Export the active isolated MDATR collection"""

    bl_idname = "export_scene.mdatr"
    bl_label = "Export MDATR"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".mdatr"
    filter_glob: StringProperty(default="*.mdatr", options={'HIDDEN'})
    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        try:
            collection = find_mdatr_collection(context, self.target_collection)
            if collection is None:
                raise MdatrSceneError("No MDATR collection is active")
            data = write_mdatr_collection(collection, self.filepath)
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR export failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Exported {len(data)} bytes from {collection.name!r}")
        return {'FINISHED'}


class GR2_OT_mdatr_validate(bpy.types.Operator):
    """Validate the active MDATR collection and persist an actionable report"""

    bl_idname = "gr2.mdatr_validate"
    bl_label = "Validate MDATR"
    bl_options = {'REGISTER'}

    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        try:
            collection = find_mdatr_collection(context, self.target_collection)
            if collection is None:
                raise MdatrSceneError("No MDATR collection is active")
            issues = validate_mdatr_collection(collection)
            _store_validation_report(collection, issues)
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR validation failed: {exc}")
            return {'CANCELLED'}
        if issues:
            self.report({'ERROR'}, issues[0].format())
            return {'CANCELLED'}
        self.report({'INFO'}, f"MDATR validation passed for {collection.name!r}")
        return {'FINISHED'}


class GR2_OT_mdatr_select(bpy.types.Operator):
    """Select one or all MDATR collision/height records"""

    bl_idname = "gr2.mdatr_select"
    bl_label = "Select MDATR Record"
    bl_options = {'REGISTER'}

    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )
    record_kind: EnumProperty(
        name="Record Kind",
        items=(
            ('ALL', "All", "Select collision and height records"),
            ('COLLISION', "Collision", "Select collision records"),
            ('HEIGHT', "Height", "Select height records"),
        ),
        default='ALL',
    )
    record_index: IntProperty(
        name="Record Index",
        description="Negative selects every record in the requested kind",
        default=-1,
        min=-1,
    )
    extend: BoolProperty(
        name="Extend Selection",
        default=False,
    )

    def execute(self, context):
        try:
            collection = find_mdatr_collection(context, self.target_collection)
            if collection is None:
                raise MdatrSceneError("No MDATR collection is active")
            selected = select_mdatr_records(
                context,
                collection,
                record_kind=self.record_kind,
                record_index=self.record_index,
                extend=self.extend,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR selection failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Selected {len(selected)} MDATR record(s)")
        return {'FINISHED'}


class GR2_OT_mdatr_visibility(bpy.types.Operator):
    """Show, hide, or toggle MDATR collision/height objects"""

    bl_idname = "gr2.mdatr_visibility"
    bl_label = "MDATR Visibility"
    bl_options = {'REGISTER', 'UNDO'}

    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )
    scope: EnumProperty(
        name="Scope",
        items=(
            ('ALL', "All", "Change all MDATR records"),
            ('COLLISIONS', "Collisions", "Change collision primitives only"),
            ('HEIGHTS', "Heights", "Change height meshes only"),
        ),
        default='ALL',
    )
    action: EnumProperty(
        name="Action",
        items=(
            ('SHOW', "Show", "Show scoped records"),
            ('HIDE', "Hide", "Hide scoped records"),
            ('TOGGLE', "Toggle", "Toggle scoped record visibility"),
        ),
        default='TOGGLE',
    )

    def execute(self, context):
        try:
            collection = find_mdatr_collection(context, self.target_collection)
            if collection is None:
                raise MdatrSceneError("No MDATR collection is active")
            changed = set_mdatr_visibility(
                collection,
                scope=self.scope,
                action=self.action,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR visibility failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Updated visibility for {changed} MDATR record(s)")
        return {'FINISHED'}


class GR2_OT_mdatr_isolate(bpy.types.Operator):
    """Isolate an MDATR collection or restore the previous collection visibility state"""

    bl_idname = "gr2.mdatr_isolate"
    bl_label = "Isolate MDATR Collection"
    bl_options = {'REGISTER', 'UNDO'}

    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )
    action: EnumProperty(
        name="Action",
        items=(
            ('ISOLATE', "Isolate", "Hide collections outside the target MDATR collection"),
            ('RESTORE', "Restore", "Restore collection visibility from before isolation"),
            ('TOGGLE', "Toggle", "Isolate or restore depending on current state"),
        ),
        default='TOGGLE',
    )

    def execute(self, context):
        try:
            action = self.action
            existing = _isolation_state(context.view_layer)
            if action == 'RESTORE' or (action == 'TOGGLE' and existing is not None):
                if not restore_mdatr_isolation(context.view_layer):
                    raise MdatrSceneError("The scene has no active MDATR isolation state")
                message = "Restored collection visibility"
            else:
                collection = find_mdatr_collection(context, self.target_collection)
                if collection is None:
                    raise MdatrSceneError("No MDATR collection is active")
                isolate_mdatr_collection(context.view_layer, collection)
                message = f"Isolated {collection.name!r}"
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR isolation failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, message)
        return {'FINISHED'}


class GR2_OT_mdatr_edit_collision(bpy.types.Operator):
    """Edit the serializable type, name, and dimensions of a collision primitive"""

    bl_idname = "gr2.mdatr_edit_collision"
    bl_label = "Edit MDATR Collision"
    bl_options = {'REGISTER', 'UNDO'}

    target_object: StringProperty(
        name="Collision Object",
        default="",
        options={'HIDDEN'},
    )
    collision_type: EnumProperty(
        name="Primitive",
        items=_COLLISION_TYPE_ITEMS,
        default='BOX',
    )
    record_name: StringProperty(
        name="Name",
        default="collision",
    )
    dimension_0: FloatProperty(name="Dimension 1", default=1.0)
    dimension_1: FloatProperty(name="Dimension 2", default=1.0)
    dimension_2: FloatProperty(name="Dimension 3", default=1.0)

    def invoke(self, context, _event):
        try:
            obj = _resolve_collision_object(context, self.target_object)
            record = _collision_record_from_object(
                obj,
                require_canonical_geometry=False,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"Cannot edit MDATR collision: {exc}")
            return {'CANCELLED'}
        self.target_object = obj.name
        self.collision_type = record.type.name
        self.record_name = record.name
        values = tuple(record.dimensions) + (1.0, 1.0, 1.0)
        self.dimension_0, self.dimension_1, self.dimension_2 = values[:3]
        return context.window_manager.invoke_props_dialog(self)

    def execute(self, context):
        try:
            obj = _resolve_collision_object(context, self.target_object)
            collision_type = CollisionType[self.collision_type]
            count = collision_dimension_count(collision_type)
            dimensions = (self.dimension_0, self.dimension_1, self.dimension_2)[:count]
            edit_collision_properties(
                obj,
                collision_type=collision_type,
                name=self.record_name,
                dimensions=dimensions,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR collision edit failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Updated MDATR collision {self.record_name!r}")
        return {'FINISHED'}

    def draw(self, _context):
        layout = self.layout
        layout.prop(self, "collision_type")
        layout.prop(self, "record_name")
        collision_type = CollisionType[self.collision_type]
        if collision_type == CollisionType.PLANE:
            layout.prop(self, "dimension_0", text="Width")
            layout.prop(self, "dimension_1", text="Length")
        elif collision_type == CollisionType.SPHERE:
            layout.prop(self, "dimension_0", text="Radius")
        elif collision_type == CollisionType.CYLINDER:
            layout.prop(self, "dimension_0", text="Radius")
            layout.prop(self, "dimension_1", text="Height")
        else:
            layout.prop(self, "dimension_0", text="Size X")
            layout.prop(self, "dimension_1", text="Size Y")
            layout.prop(self, "dimension_2", text="Size Z")


class GR2_OT_mdatr_cleanup(bpy.types.Operator):
    """Remove an imported MDATR collection and its owned mesh data"""

    bl_idname = "gr2.mdatr_cleanup"
    bl_label = "Remove MDATR Collection"
    bl_options = {'REGISTER', 'UNDO'}

    target_collection: StringProperty(
        name="MDATR Collection",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        try:
            collection = find_mdatr_collection(context, self.target_collection)
            if collection is None:
                raise MdatrSceneError("No MDATR collection is active")
            counts = cleanup_mdatr_collection(collection)
        except Exception as exc:
            self.report({'ERROR'}, f"MDATR cleanup failed: {exc}")
            return {'CANCELLED'}
        self.report(
            {'INFO'},
            f"Removed {counts['objects']} MDATR object(s) and {counts['meshes']} mesh(es)",
        )
        return {'FINISHED'}


CLASSES = (
    GR2_OT_mdatr_import,
    GR2_OT_mdatr_export,
    GR2_OT_mdatr_validate,
    GR2_OT_mdatr_select,
    GR2_OT_mdatr_visibility,
    GR2_OT_mdatr_isolate,
    GR2_OT_mdatr_edit_collision,
    GR2_OT_mdatr_cleanup,
)
