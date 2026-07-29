"""Blender editor preview camera helpers for imported GR2 models."""

import json
import math
import uuid

import bpy
from mathutils import Vector

from .gr2_addon_state import _gr2_mesh_objects

CONFIG_PROP = "gr2_camera_config"
CONFIG_VERSION = 1
CAMERA_NAME_PROP = "gr2_preview_camera"
TARGET_NAME_PROP = "gr2_preview_camera_target"
OWNER_ID_PROP = "gr2_camera_owner_id"
OWNER_LINK_PROP = "gr2_camera_armature_owner"
ROLE_PROP = "gr2_camera_role"

DEFAULT_CAMERA_CONFIG = {
    "version": CONFIG_VERSION,
    "projection": "PERSP",
    "distance": 8.0,
    "min_distance": 0.25,
    "max_distance": 100.0,
    "yaw": 45.0,
    "pitch": 20.0,
    "min_pitch": -89.0,
    "max_pitch": 89.0,
    "target": [0.0, 0.0, 0.0],
    "fov": 50.0,
    "near_plane": 0.01,
    "far_plane": 1000.0,
    "orbit_sensitivity": 1.0,
    "pan_sensitivity": 1.0,
    "zoom_sensitivity": 1.0,
    "ortho_scale": 5.0,
}

_PROPERTY_SYNCING = set()


def _object_key(obj):
    try:
        return obj.as_pointer()
    except Exception:
        return id(obj)


def _finite_float(value, default):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return float(default)
    if not math.isfinite(result):
        return float(default)
    return result


def _finite_vector(values, default=(0.0, 0.0, 0.0)):
    try:
        raw_values = list(values)
    except Exception:
        raw_values = list(default)
    result = []
    for index in range(3):
        fallback = default[index] if index < len(default) else 0.0
        value = raw_values[index] if index < len(raw_values) else fallback
        result.append(_finite_float(value, fallback))
    return result


def _clamp(value, minimum, maximum):
    return max(minimum, min(maximum, value))


def _normalized_config(config):
    merged = dict(DEFAULT_CAMERA_CONFIG)
    if isinstance(config, dict):
        merged.update(config)

    projection = str(merged.get("projection", "PERSP")).upper()
    merged["projection"] = "ORTHO" if projection == "ORTHO" else "PERSP"

    min_distance = max(0.001, _finite_float(merged.get("min_distance"), DEFAULT_CAMERA_CONFIG["min_distance"]))
    max_distance = max(0.001, _finite_float(merged.get("max_distance"), DEFAULT_CAMERA_CONFIG["max_distance"]))
    if max_distance < min_distance:
        min_distance, max_distance = max_distance, min_distance
    distance = _clamp(
        _finite_float(merged.get("distance"), DEFAULT_CAMERA_CONFIG["distance"]),
        min_distance,
        max_distance,
    )

    min_pitch = _clamp(_finite_float(merged.get("min_pitch"), DEFAULT_CAMERA_CONFIG["min_pitch"]), -89.9, 89.9)
    max_pitch = _clamp(_finite_float(merged.get("max_pitch"), DEFAULT_CAMERA_CONFIG["max_pitch"]), -89.9, 89.9)
    if max_pitch < min_pitch:
        min_pitch, max_pitch = max_pitch, min_pitch
    pitch = _clamp(_finite_float(merged.get("pitch"), DEFAULT_CAMERA_CONFIG["pitch"]), min_pitch, max_pitch)

    near_plane = max(0.0001, _finite_float(merged.get("near_plane"), DEFAULT_CAMERA_CONFIG["near_plane"]))
    far_plane = max(near_plane + 0.001, _finite_float(merged.get("far_plane"), DEFAULT_CAMERA_CONFIG["far_plane"]))

    merged.update({
        "version": CONFIG_VERSION,
        "distance": distance,
        "min_distance": min_distance,
        "max_distance": max_distance,
        "yaw": _finite_float(merged.get("yaw"), DEFAULT_CAMERA_CONFIG["yaw"]),
        "pitch": pitch,
        "min_pitch": min_pitch,
        "max_pitch": max_pitch,
        "target": _finite_vector(merged.get("target"), DEFAULT_CAMERA_CONFIG["target"]),
        "fov": _clamp(_finite_float(merged.get("fov"), DEFAULT_CAMERA_CONFIG["fov"]), 1.0, 179.0),
        "near_plane": near_plane,
        "far_plane": far_plane,
        "orbit_sensitivity": max(0.001, _finite_float(merged.get("orbit_sensitivity"), 1.0)),
        "pan_sensitivity": max(0.001, _finite_float(merged.get("pan_sensitivity"), 1.0)),
        "zoom_sensitivity": max(0.001, _finite_float(merged.get("zoom_sensitivity"), 1.0)),
        "ortho_scale": max(0.001, _finite_float(merged.get("ortho_scale"), DEFAULT_CAMERA_CONFIG["ortho_scale"])),
    })
    return merged


def _json_config_from_armature(armature):
    if not armature:
        return {}
    raw = armature.get(CONFIG_PROP, "")
    if not raw and hasattr(armature, "gr2_camera_config"):
        raw = getattr(armature, "gr2_camera_config", "")
    if not raw:
        return {}
    try:
        value = json.loads(raw)
    except Exception:
        return {}
    return value if isinstance(value, dict) else {}


def _object_property_value(armature, prop_name, config_key, fallback):
    default = DEFAULT_CAMERA_CONFIG[config_key]
    if hasattr(armature, prop_name):
        try:
            if armature.is_property_set(prop_name):
                return getattr(armature, prop_name)
        except Exception:
            return getattr(armature, prop_name)
    return fallback.get(config_key, default)


def camera_config_from_properties(armature):
    if not armature:
        return dict(DEFAULT_CAMERA_CONFIG)
    fallback = _json_config_from_armature(armature)
    config = {
        "projection": _object_property_value(armature, "gr2_camera_projection", "projection", fallback),
        "distance": _object_property_value(armature, "gr2_camera_distance", "distance", fallback),
        "min_distance": _object_property_value(armature, "gr2_camera_min_distance", "min_distance", fallback),
        "max_distance": _object_property_value(armature, "gr2_camera_max_distance", "max_distance", fallback),
        "yaw": _object_property_value(armature, "gr2_camera_yaw", "yaw", fallback),
        "pitch": _object_property_value(armature, "gr2_camera_pitch", "pitch", fallback),
        "min_pitch": _object_property_value(armature, "gr2_camera_min_pitch", "min_pitch", fallback),
        "max_pitch": _object_property_value(armature, "gr2_camera_max_pitch", "max_pitch", fallback),
        "target": _object_property_value(armature, "gr2_camera_target", "target", fallback),
        "fov": _object_property_value(armature, "gr2_camera_fov", "fov", fallback),
        "near_plane": _object_property_value(armature, "gr2_camera_near_plane", "near_plane", fallback),
        "far_plane": _object_property_value(armature, "gr2_camera_far_plane", "far_plane", fallback),
        "orbit_sensitivity": _object_property_value(armature, "gr2_camera_orbit_sensitivity", "orbit_sensitivity", fallback),
        "pan_sensitivity": _object_property_value(armature, "gr2_camera_pan_sensitivity", "pan_sensitivity", fallback),
        "zoom_sensitivity": _object_property_value(armature, "gr2_camera_zoom_sensitivity", "zoom_sensitivity", fallback),
        "ortho_scale": _object_property_value(armature, "gr2_camera_ortho_scale", "ortho_scale", fallback),
    }
    return _normalized_config(config)


def persist_camera_config(armature, config=None):
    if not armature:
        return {}
    config = _normalized_config(config or camera_config_from_properties(armature))
    text = json.dumps(config, sort_keys=True, separators=(",", ":"))
    try:
        armature.gr2_camera_config = text
    except Exception:
        armature[CONFIG_PROP] = text
    return config


def set_camera_properties_from_config(armature, config, persist=True):
    if not armature:
        return {}
    config = _normalized_config(config)
    key = _object_key(armature)
    _PROPERTY_SYNCING.add(key)
    try:
        if hasattr(armature, "gr2_camera_projection"):
            armature.gr2_camera_projection = config["projection"]
            armature.gr2_camera_distance = config["distance"]
            armature.gr2_camera_min_distance = config["min_distance"]
            armature.gr2_camera_max_distance = config["max_distance"]
            armature.gr2_camera_yaw = config["yaw"]
            armature.gr2_camera_pitch = config["pitch"]
            armature.gr2_camera_min_pitch = config["min_pitch"]
            armature.gr2_camera_max_pitch = config["max_pitch"]
            armature.gr2_camera_target = tuple(config["target"])
            armature.gr2_camera_fov = config["fov"]
            armature.gr2_camera_near_plane = config["near_plane"]
            armature.gr2_camera_far_plane = config["far_plane"]
            armature.gr2_camera_orbit_sensitivity = config["orbit_sensitivity"]
            armature.gr2_camera_pan_sensitivity = config["pan_sensitivity"]
            armature.gr2_camera_zoom_sensitivity = config["zoom_sensitivity"]
            armature.gr2_camera_ortho_scale = config["ortho_scale"]
    finally:
        _PROPERTY_SYNCING.discard(key)
    if persist:
        persist_camera_config(armature, config)
    return config


def _ensure_owner_id(armature):
    owner_id = armature.get(OWNER_ID_PROP, "")
    if not owner_id:
        owner_id = uuid.uuid4().hex
        armature[OWNER_ID_PROP] = owner_id
    return owner_id


def _safe_name(name):
    cleaned = "".join(ch if ch.isalnum() or ch in "._- " else "_" for ch in str(name or "")).strip()
    return cleaned or "GR2 Model"


def _linked_object_by_role(armature, object_type, role, name_prop):
    owner_id = armature.get(OWNER_ID_PROP, "")
    object_name = armature.get(name_prop, "")
    obj = bpy.data.objects.get(object_name) if object_name else None
    if obj and obj.type == object_type:
        if not owner_id or obj.get(OWNER_ID_PROP, "") == owner_id or obj.get(OWNER_LINK_PROP, "") == armature.name:
            return obj
    if owner_id:
        for candidate in bpy.data.objects:
            if (
                candidate.type == object_type
                and candidate.get(OWNER_ID_PROP, "") == owner_id
                and candidate.get(ROLE_PROP, "") == role
            ):
                return candidate
    for candidate in bpy.data.objects:
        if (
            candidate.type == object_type
            and candidate.get(OWNER_LINK_PROP, "") == armature.name
            and candidate.get(ROLE_PROP, "") == role
        ):
            return candidate
    return None


def find_preview_camera(armature):
    if not armature:
        return None
    return _linked_object_by_role(armature, 'CAMERA', "CAMERA", CAMERA_NAME_PROP)


def find_preview_target(armature):
    if not armature:
        return None
    return _linked_object_by_role(armature, 'EMPTY', "TARGET", TARGET_NAME_PROP)


def _link_object(context, armature, obj):
    if obj.users_collection:
        return
    collection = None
    if armature and armature.users_collection:
        collection = armature.users_collection[0]
    elif context and getattr(context, "collection", None):
        collection = context.collection
    elif context and getattr(context, "scene", None):
        collection = context.scene.collection
    if collection:
        collection.objects.link(obj)


def _tag_preview_object(obj, armature, role):
    owner_id = _ensure_owner_id(armature)
    obj[OWNER_ID_PROP] = owner_id
    obj[OWNER_LINK_PROP] = armature.name
    obj[ROLE_PROP] = role


def model_bounds(context, armature):
    points = []
    if context and armature:
        for obj in _gr2_mesh_objects(context, armature):
            try:
                points.extend(obj.matrix_world @ Vector(corner) for corner in obj.bound_box)
            except Exception:
                pass

    if not points and armature and armature.type == 'ARMATURE' and armature.data:
        for bone in armature.data.bones:
            points.append(armature.matrix_world @ bone.head_local)
            points.append(armature.matrix_world @ bone.tail_local)

    if not points and armature:
        points.append(armature.matrix_world.translation.copy())

    if not points:
        center = Vector((0.0, 0.0, 0.0))
        size = Vector((1.0, 1.0, 1.0))
        return center, size, 1.0

    min_corner = Vector((min(point.x for point in points), min(point.y for point in points), min(point.z for point in points)))
    max_corner = Vector((max(point.x for point in points), max(point.y for point in points), max(point.z for point in points)))
    size = max_corner - min_corner
    center = (min_corner + max_corner) * 0.5
    radius = max(size.length * 0.5, 0.1)
    return center, size, radius


def _ensure_preview_objects(context, armature):
    camera = find_preview_camera(armature)
    target = find_preview_target(armature)
    base_name = _safe_name(armature.name)

    if camera is None:
        camera_data = bpy.data.cameras.new(f"{base_name} GR2 Preview Camera")
        camera = bpy.data.objects.new(f"{base_name} GR2 Preview Camera", camera_data)
        _link_object(context, armature, camera)
    if target is None:
        target = bpy.data.objects.new(f"{base_name} GR2 Camera Target", None)
        target.empty_display_type = 'SPHERE'
        _link_object(context, armature, target)

    _link_object(context, armature, camera)
    _link_object(context, armature, target)
    target.empty_display_type = 'SPHERE'
    _tag_preview_object(camera, armature, "CAMERA")
    _tag_preview_object(target, armature, "TARGET")
    armature[CAMERA_NAME_PROP] = camera.name
    armature[TARGET_NAME_PROP] = target.name
    return camera, target


def _orbit_location(target, distance, yaw_degrees, pitch_degrees):
    yaw = math.radians(yaw_degrees)
    pitch = math.radians(pitch_degrees)
    cos_pitch = math.cos(pitch)
    offset = Vector((
        math.sin(yaw) * cos_pitch,
        -math.cos(yaw) * cos_pitch,
        math.sin(pitch),
    ))
    return target + (offset * distance)


def apply_preview_camera(context, armature, create=False):
    if not armature:
        return None, None

    if create:
        camera, target_empty = _ensure_preview_objects(context, armature)
    else:
        camera = find_preview_camera(armature)
        target_empty = find_preview_target(armature)
        if camera is None or target_empty is None:
            persist_camera_config(armature)
            return None, None

    config = persist_camera_config(armature)
    target = Vector(config["target"])
    center, size, radius = model_bounds(context, armature)
    del center

    target_empty.location = target
    target_empty.empty_display_size = max(0.05, min(radius * 0.08, 2.0))
    target_empty.hide_render = True

    camera.location = _orbit_location(target, config["distance"], config["yaw"], config["pitch"])
    direction = target - camera.location
    if direction.length <= 1e-6:
        direction = Vector((0.0, 0.0, -1.0))
    camera.rotation_euler = direction.to_track_quat('-Z', 'Y').to_euler()
    camera.show_name = True

    camera_data = camera.data
    camera_data.type = 'ORTHO' if config["projection"] == "ORTHO" else 'PERSP'
    camera_data.clip_start = config["near_plane"]
    camera_data.clip_end = config["far_plane"]
    if camera_data.type == 'ORTHO':
        fallback_scale = max(size.x, size.y, size.z, radius * 2.0, 0.1) * 1.25
        camera_data.ortho_scale = max(0.001, config.get("ortho_scale") or fallback_scale)
    else:
        camera_data.angle = math.radians(config["fov"])

    _tag_preview_object(camera, armature, "CAMERA")
    _tag_preview_object(target_empty, armature, "TARGET")
    armature[CAMERA_NAME_PROP] = camera.name
    armature[TARGET_NAME_PROP] = target_empty.name
    return camera, target_empty


def create_or_update_preview_camera(context, armature):
    return apply_preview_camera(context, armature, create=True)


def update_existing_preview_camera(context, armature):
    return apply_preview_camera(context, armature, create=False)


def snap_target_to_model_bounds(context, armature):
    center, _size, _radius = model_bounds(context, armature)
    config = camera_config_from_properties(armature)
    config["target"] = [center.x, center.y, center.z]
    set_camera_properties_from_config(armature, config)
    update_existing_preview_camera(context, armature)
    return center


def frame_model_with_preview_camera(context, armature):
    center, size, radius = model_bounds(context, armature)
    config = camera_config_from_properties(armature)
    config["target"] = [center.x, center.y, center.z]

    if config["projection"] == "ORTHO":
        config["ortho_scale"] = max(size.x, size.y, size.z, radius * 2.0, 0.1) * 1.25
    else:
        half_fov = max(math.radians(config["fov"]) * 0.5, math.radians(0.5))
        framed_distance = (radius / max(math.sin(half_fov), 0.001)) * 1.15
        config["max_distance"] = max(config["max_distance"], framed_distance)
        config["distance"] = framed_distance

    set_camera_properties_from_config(armature, config)
    return create_or_update_preview_camera(context, armature)


def reset_camera_config(armature):
    return set_camera_properties_from_config(armature, dict(DEFAULT_CAMERA_CONFIG))


def _update_gr2_camera_config(self, context):
    if not self or _object_key(self) in _PROPERTY_SYNCING:
        return
    if getattr(self, "type", None) != 'ARMATURE':
        return
    persist_camera_config(self)
    update_existing_preview_camera(context, self)
