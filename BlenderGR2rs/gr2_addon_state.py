"""Runtime state, reset, playlist, attachment, and asset UI helpers for BlenderGR2rs."""

import json
import math
import os
import traceback

import bpy
from mathutils import Matrix, Vector

from . import gr2_importer
from . import gr2_metadata
from . import gr2_native
from .gr2_asset_baselines import snapshot_gr2_asset_baselines

__all__ = ['DEFAULT_FILE_BROWSER_DIR', '_PENDING_PLAYLIST_UI_SYNC', '_PENDING_ATTACHMENT_UI_SYNC', '_PENDING_ASSET_UI_SYNC', '_PENDING_DISPLAY_SYNC', '_active_armature', '_resolve_armature', '_gr2_action_items', '_bone_items_for_armature', '_attachment_import_bone_items', '_preferred_attachment_bone_names', '_preferred_attachment_bone', '_looks_like_hair_attachment_path', '_same_path', '_default_file_browser_dir', '_set_file_browser_directory', '_addon_module_name', '_notice', '_operator_notice', '_playlist_display_name', '_sync_playlist_ui', '_queue_playlist_ui_sync', '_attachment_display_name', '_attachment_control_object', '_attachment_target_armature', '_attachment_bind_bone_items', '_set_attachment_bind_bone_value', '_rebind_attachment_to_bone', '_reset_object_local_rotation', '_reset_object_delta_transform', '_idprop_vector', '_reset_object_gr2_import_transform', '_is_gr2_action', '_clear_gr2_animation_data', '_json_idprop', '_gr2_material_by_uuid', '_gr2_material_backup_by_uuid', '_set_id_name', '_restore_gr2_image_baseline', '_restore_or_create_gr2_material_baseline', '_restore_gr2_mesh_baseline', '_restore_gr2_asset_settings', '_matrix4x4_flat', '_active_gr2_socket_action', '_granny_source_bone_matrix', '_bone_parent_zero_world_matrix', '_attachment_socket_local_matrix', '_snap_attachment_to_bone', '_update_attachment_bind_bone', '_attachment_records', '_sync_attachment_ui', '_queue_attachment_ui_sync', '_selected_attachment_object', '_attachment_removal_depth', '_attachment_removal_objects', '_attachment_objects_for_armature', '_gr2_mesh_objects', '_material_texture_images', '_gr2_submodel_records', '_gr2_mesh_records', '_gr2_material_records', '_gr2_texture_records', '_sync_asset_ui', '_queue_asset_ui_sync', '_sync_asset_ui_after_scene_change', '_sync_gr2_display_flags_for_scene', '_queue_gr2_display_sync', '_selected_gr2_submodel', '_selected_gr2_mesh', '_selected_gr2_material', '_selected_gr2_texture', '_new_attachment_control_for_import', '_action_for_motion', '_motion_base_fps', '_motion_preview_fps', '_store_scene_fps', '_restore_scene_fps_if_idle', '_apply_motion_speed', '_update_motion_speed', '_update_motion_fps', '_cancel_screen_playback', '_start_screen_playback', '_stop_motion_state', '_clear_playlist_state', '_clear_attachment_state', '_reset_gr2_object_transforms', '_reset_gr2_pose_state', '_reset_gr2_scene_timing', '_gr2_cleanup_armatures', '_clear_gr2_scene_changes', '_gr2_motion_frame_handler']

#: Optional starting directory for GR2 import/export file browsers.  Empty by
#: default so no machine-specific path is baked into the add-on; override per
#: machine with the ``GR2_ASSET_BROWSER_DIR`` environment variable.
DEFAULT_FILE_BROWSER_DIR = ""
_PENDING_PLAYLIST_UI_SYNC = set()
_PENDING_ATTACHMENT_UI_SYNC = set()
_PENDING_ASSET_UI_SYNC = set()
_PENDING_DISPLAY_SYNC = set()
_RUNTIME_EXACT_CACHE = {}
_PLAYLIST_UI_SCHEMA_VERSION = 3
_ASSET_UI_SCHEMA_VERSION = 3
_SYNCING_ASSET_UI = set()
_ASSET_INDEX_LOOKUP_CACHE = {}
_MOUNT_BIND_BONE_NAMES = (
    "saddle",
    "Saddle",
    "Bip01 Saddle",
    "mount",
    "ride",
)


def _matrix4x4_is_identity(values, epsilon=1e-6):
    if not values or len(values) != 16:
        return True
    identity = (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    )
    return all(abs(float(values[index]) - identity[index]) <= epsilon for index in range(16))


def _gr2_source_path(obj):
    return obj.get("gr2_source_path", "") if obj else ""


def _has_gr2_animation_state(obj):
    if not obj:
        return False
    if obj.get("gr2_active_animation", "") or obj.get("gr2_animation_playlist", ""):
        return True
    action = obj.animation_data.action if obj.animation_data else None
    return bool(action and action.get("gr2_animation_path", ""))


def _root_armature_score(obj):
    if not obj or obj.type != 'ARMATURE':
        return -1
    score = 0
    if _has_gr2_animation_state(obj):
        score += 100000
    model_name = str(obj.get("gr2_model_name", "") or obj.name).lower()
    if model_name.endswith(":root") or model_name == "root" or obj.name.lower().endswith(":root"):
        score += 10000
    try:
        score += min(5000, len(obj.data.bones))
    except Exception:
        pass
    try:
        metadata = json.loads(obj.get("gr2_metadata_json", "") or "{}")
        counters = metadata.get("counters", {})
        score += min(5000, int(counters.get("mesh_binding_bones", 0) or 0))
        if str(counters.get("type", "")).lower() == "skinned model":
            score += 1000
    except Exception:
        pass
    return score


def _root_armature_for_candidate(context, candidate):
    if not context or not candidate or candidate.type != 'ARMATURE':
        return candidate
    source_path = _gr2_source_path(candidate)
    if not source_path:
        return candidate
    matches = [
        obj for obj in context.scene.objects
        if obj.type == 'ARMATURE' and _same_path(_gr2_source_path(obj), source_path)
    ]
    if not matches:
        return candidate
    return max(matches, key=_root_armature_score)


def _active_armature(context):
    active = context.view_layer.objects.active
    if active and active.type == 'ARMATURE':
        return _root_armature_for_candidate(context, active)
    if active:
        target_name = active.get("gr2_attachment_target", "")
        root_name = active.get("gr2_attachment_root", "")
        root = bpy.data.objects.get(root_name) if root_name else None
        if not target_name and root:
            target_name = root.get("gr2_attachment_target", "")
        if target_name:
            target = bpy.data.objects.get(target_name)
            if target and target.type == 'ARMATURE':
                return _root_armature_for_candidate(context, target)
        if active.parent and active.parent.type == 'ARMATURE':
            return _root_armature_for_candidate(context, active.parent)
        if active.type == 'MESH':
            for mod in active.modifiers:
                if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
                    return _root_armature_for_candidate(context, mod.object)
    for obj in context.selected_objects:
        if obj.type == 'ARMATURE':
            return _root_armature_for_candidate(context, obj)
        target_name = obj.get("gr2_attachment_target", "")
        root_name = obj.get("gr2_attachment_root", "")
        root = bpy.data.objects.get(root_name) if root_name else None
        if not target_name and root:
            target_name = root.get("gr2_attachment_target", "")
        if target_name:
            target = bpy.data.objects.get(target_name)
            if target and target.type == 'ARMATURE':
                return _root_armature_for_candidate(context, target)
        if obj.parent and obj.parent.type == 'ARMATURE':
            return _root_armature_for_candidate(context, obj.parent)
        if obj.type == 'MESH':
            for mod in obj.modifiers:
                if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
                    return _root_armature_for_candidate(context, mod.object)
    candidates = [
        obj for obj in context.scene.objects
        if obj.type == 'ARMATURE' and _gr2_source_path(obj)
    ]
    return max(candidates, key=_root_armature_score) if candidates else None


def _resolve_armature(name, context):
    if name:
        obj = bpy.data.objects.get(name)
        if obj and obj.type == 'ARMATURE':
            return _root_armature_for_candidate(context, obj)
    return _active_armature(context)


def _gr2_action_items(self, context):
    items = []
    seen = set()
    armature = _resolve_armature(getattr(self, "target_armature", ""), context)
    if armature:
        for entry in gr2_importer._armature_playlist(armature):
            action_name = entry.get("action", "")
            action = bpy.data.actions.get(action_name)
            if action and action.name not in seen:
                path = entry.get("path", "") or action.get("gr2_animation_path", "")
                items.append((action.name, action.name, path))
                seen.add(action.name)

    for action in bpy.data.actions:
        if not action.get("gr2_animation_path") or action.name in seen:
            continue
        items.append((action.name, action.name, action.get("gr2_animation_path", "")))
        seen.add(action.name)

    if not items:
        return [('__NONE__', "No GR2 actions", "Import one or more GR2 animations first")]
    return items


def _bone_items_for_armature(armature, include_none=True):
    items = []
    if include_none:
        items.append(('__NONE__', "No Bone", "Do not bind this attachment to a bone"))
    if armature and armature.type == 'ARMATURE':
        items.extend((bone.name, bone.name, "") for bone in armature.data.bones)
    if not items:
        items.append(('__NONE__', "No Bones", "Select a target armature with bones"))
    return items


def _normalized_gr2_path(filepath=""):
    return str(filepath or "").replace("\\", "/").lower()


def _looks_like_rigid_attachment_path(filepath=""):
    normalized = _normalized_gr2_path(filepath)
    return any(token in normalized for token in (
        "/item/weapon/",
        "/weapon/",
        "/item/shield/",
        "/shield/",
    ))


def _looks_like_hair_attachment_path(filepath=""):
    normalized = _normalized_gr2_path(filepath)
    basename = os.path.basename(normalized)
    return "/hair/" in normalized or basename.startswith("hair_")


def _looks_like_mount_path(filepath=""):
    normalized = _normalized_gr2_path(filepath)
    return any(token in normalized for token in (
        "/npc_mount/",
        "/horse/",
        "/mount/",
        "npc_mount",
        "horse",
    ))


def _bone_name_lookup(armature):
    if not armature or armature.type != 'ARMATURE':
        return {}, {}
    exact = {bone.name: bone.name for bone in armature.data.bones}
    folded = {bone.name.lower(): bone.name for bone in armature.data.bones}
    return exact, folded


def _first_matching_bone(armature, preferred_names):
    exact, folded = _bone_name_lookup(armature)
    for name in preferred_names:
        if name in exact:
            return exact[name]
        match = folded.get(str(name).lower())
        if match:
            return match
    return ""


def _is_mount_bind_bone_name(bone_name):
    normalized = str(bone_name or "").lower()
    return normalized in {name.lower() for name in _MOUNT_BIND_BONE_NAMES}


def _is_mount_armature(armature):
    if not armature or armature.type != 'ARMATURE':
        return False
    if _first_matching_bone(armature, _MOUNT_BIND_BONE_NAMES):
        return True
    if _looks_like_mount_path(armature.get("gr2_source_path", "")):
        return True
    model_name = str(armature.get("gr2_model_name", "") or armature.name).lower()
    return "horse" in model_name or "mount" in model_name


def _is_mount_attachment_candidate(context, target_armature, control, source_path):
    if not control or control.type != 'ARMATURE' or control == target_armature:
        return False
    if not _is_mount_armature(target_armature):
        return False
    if control.parent == target_armature and control.parent_type == 'BONE':
        return True
    if control.get("gr2_attachment_target", "") == target_armature.name:
        return True
    selected = set(getattr(context, "selected_objects", []) or []) if context else set()
    return bool(source_path and control in selected)


def _attachment_mode_for_bind(obj, bone_name):
    if obj and obj.type == 'ARMATURE' and _is_mount_bind_bone_name(bone_name):
        return 'MOUNT'
    return 'BONE'


def _attachment_import_bone_items(self, context):
    armature = _resolve_armature(getattr(self, "target_armature", ""), context)
    return _bone_items_for_armature(armature)


def _preferred_attachment_bone_names(filepath=""):
    normalized = _normalized_gr2_path(filepath)
    is_mount = _looks_like_mount_path(normalized)
    is_weapon = "/item/weapon/" in normalized or "/weapon/" in normalized
    is_left_hand = any(token in normalized for token in (
        "/item/shield/",
        "/shield/",
        "left",
    ))

    if is_mount:
        return _MOUNT_BIND_BONE_NAMES

    if _looks_like_hair_attachment_path(normalized):
        return (
            "Bip01 Head",
            "Bip01 HeadNub",
            "Bip01 Neck",
            "Head",
            "head",
            "Bip01 Spine2",
            "Bip01",
        )

    if is_left_hand:
        return (
            "equip_left_hand",
            "equip_left_weapon",
            "equip_left",
            "Bip01 L Hand",
            "Bip01 L Finger0",
            "Bip01 L Forearm",
        )

    if is_weapon:
        return (
            "equip_right_hand",
            "equip_right_weapon",
            "equip_right",
            "Bip01 R Hand",
            "Bip01 R Finger0",
            "Bip01 R Forearm",
        )

    return (
        "equip_right_hand",
        "equip_right_weapon",
        "equip_right",
        "equip_left_hand",
        "equip_left_weapon",
        "equip_left",
        "Bip01 R Hand",
        "Bip01 R Finger0",
        "Bip01 R Forearm",
        "Bip01 L Hand",
        "Bip01 Head",
        "Bip01 Spine2",
        "Bip01",
    )


def _preferred_attachment_bone(armature, filepath=""):
    if not armature or armature.type != 'ARMATURE':
        return ""
    if _is_mount_armature(armature) and not _looks_like_rigid_attachment_path(filepath):
        mount_bone = _first_matching_bone(armature, _MOUNT_BIND_BONE_NAMES)
        if mount_bone:
            return mount_bone
    preferred = _first_matching_bone(armature, _preferred_attachment_bone_names(filepath))
    if preferred:
        return preferred
    for bone in armature.data.bones:
        return bone.name
    return ""


def _same_path(left, right):
    if not left or not right:
        return False
    try:
        left_abs = os.path.abspath(bpy.path.abspath(left))
        right_abs = os.path.abspath(bpy.path.abspath(right))
        return os.path.normcase(left_abs) == os.path.normcase(right_abs)
    except Exception:
        return False


def _asset_lookup_key(filepath):
    if not filepath:
        return None
    path = os.path.abspath(bpy.path.abspath(filepath))
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (os.path.normcase(path), int(stat.st_mtime_ns), int(stat.st_size))


def _asset_name_keys(name):
    if not name:
        return []
    text = str(name).replace("\\", "/")
    base = text.rsplit("/", 1)[-1]
    stem = base.rsplit(".", 1)[0] if "." in base else base
    values = [text, base, stem]
    return [value.lower() for value in values if value]


def _gr2_asset_index_lookups(filepath):
    key = _asset_lookup_key(filepath)
    if not key:
        return {"materials": {}, "textures": {}}
    cached = _ASSET_INDEX_LOOKUP_CACHE.get(key)
    if cached is not None:
        return cached

    lookups = {"materials": {}, "textures": {}}
    gr2_file = None
    try:
        gr2_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(filepath))
        for index in range(max(0, int(gr2_file.material_count))):
            mat_ptr = gr2_file.get_material(index)
            mat_name = gr2_native.get_material_name(mat_ptr) or f"Material_{index}"
            for name_key in _asset_name_keys(mat_name):
                lookups["materials"].setdefault(name_key, index)
        for index in range(max(0, int(gr2_file.texture_count))):
            tex_ptr = gr2_file.get_texture(index)
            tex_name = gr2_native.get_texture_name(tex_ptr) or f"Texture_{index}"
            for name_key in _asset_name_keys(tex_name):
                lookups["textures"].setdefault(name_key, index)
    except Exception as exc:
        print(f"BlenderGR2rs: asset index lookup failed for '{filepath}': {exc}")
    finally:
        if gr2_file:
            try:
                gr2_file.close()
            except Exception:
                pass

    _ASSET_INDEX_LOOKUP_CACHE[key] = lookups
    return lookups


def _asset_index_from_lookup(armature, kind, name):
    source_path = armature.get("gr2_source_path", "") if armature else ""
    lookup = _gr2_asset_index_lookups(source_path).get(kind, {})
    for name_key in _asset_name_keys(name):
        if name_key in lookup:
            return int(lookup[name_key])
    return -1


def _default_file_browser_dir():
    configured = (
        os.environ.get("GR2_ASSET_BROWSER_DIR", "").strip()
        or str(DEFAULT_FILE_BROWSER_DIR or "").strip()
    )
    if configured:
        directory = os.path.abspath(bpy.path.abspath(configured))
        if os.path.isdir(directory):
            return directory
    return os.path.expanduser("~")


def _set_file_browser_directory(operator, filename=""):
    directory = _default_file_browser_dir()
    if hasattr(operator, "directory") and not getattr(operator, "directory", ""):
        operator.directory = os.path.join(directory, "")
    if hasattr(operator, "filepath") and not getattr(operator, "filepath", ""):
        operator.filepath = os.path.join(directory, filename)


def _addon_module_name():
    return (__package__ or __name__).split(".")[0]


def _notice(context, message, title="GR2", icon='INFO'):
    print(f"BlenderGR2rs: {message}")


def _operator_notice(operator, context, message, level='INFO', icon='INFO'):
    try:
        operator.report({level}, message)
    except Exception:
        pass
    _notice(context, message, icon=icon)


def _playlist_source_folder(entry):
    folder = str(entry.get("folder", "") or "").strip()
    if folder:
        return folder

    for key in ("path", "motlist_msa_path"):
        path = entry.get(key, "")
        if not path:
            continue
        try:
            resolved_path = os.path.abspath(bpy.path.abspath(path))
        except Exception:
            resolved_path = str(path)
        folder = os.path.basename(os.path.dirname(resolved_path))
        if folder:
            return folder
    return ""


def _foldered_playlist_display_name(entry, name):
    name = str(name or "").strip()
    if not name or "/" in name or "\\" in name:
        return name
    folder = _playlist_source_folder(entry)
    if not folder:
        return name
    return f"{folder}/{name}"


def _playlist_display_name(entry):
    display_name = entry.get("display_name", "")
    if display_name:
        return _foldered_playlist_display_name(entry, display_name)
    motlist_name = entry.get("motlist_name", "")
    if motlist_name:
        mode = entry.get("motlist_mode", "")
        return _foldered_playlist_display_name(entry, f"{mode} {motlist_name}".strip())
    path = entry.get("path", "")
    if path:
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem:
            return _foldered_playlist_display_name(entry, stem)
    action_name = entry.get("action", "")
    return _foldered_playlist_display_name(entry, os.path.splitext(os.path.basename(action_name))[0] or action_name)


def _playlist_ui_signature(playlist):
    return json.dumps({
        "version": _PLAYLIST_UI_SCHEMA_VERSION,
        "playlist": playlist,
    }, sort_keys=True)


def _playlist_entry_float(entry, key, default=0.0):
    try:
        return float(entry.get(key, default) or default)
    except Exception:
        return float(default)


def _playlist_entry_int(entry, key, default=0):
    try:
        return int(entry.get(key, default) or default)
    except Exception:
        return int(default)


def _playlist_entry_frame_range(entry, action):
    start = _playlist_entry_int(entry, "frame_start", 0)
    end = _playlist_entry_int(entry, "frame_end", 0)
    if action:
        if start <= 0:
            try:
                start = int(action.get("gr2_frame_start", 0) or 0)
            except Exception:
                start = 0
        if end <= 0 or end < start:
            try:
                end = int(action.get("gr2_frame_end", 0) or 0)
            except Exception:
                end = 0
        if start <= 0 or end <= 0 or end < start:
            frame_start, frame_end = action.frame_range
            start = int(round(frame_start))
            end = int(round(frame_end))
    return start, max(start, end)


def _playlist_entry_fps(entry, action, scene=None):
    fps = _playlist_entry_float(entry, "source_fps", 0.0)
    if fps <= 0.0:
        fps = _playlist_entry_float(entry, "fps", 0.0)
    if fps <= 0.0 and action:
        fps = _action_metadata_fps(action, scene)
    if fps <= 0.0:
        fps = _playlist_entry_float(entry, "update_fps", 0.0)
    return max(0.0, fps)


def _playlist_entry_duration(entry, action, frame_start, frame_end, fps):
    duration = _playlist_entry_float(entry, "duration", 0.0)
    if duration <= 0.0 and action:
        try:
            duration = float(action.get("gr2_duration", 0.0) or 0.0)
        except Exception:
            duration = 0.0
    if duration <= 0.0 and fps > 0.0:
        duration = max(0.0, float(frame_end - frame_start) / fps)
    return max(0.0, duration)


def _sync_playlist_ui(armature, select_action=""):
    if not armature or armature.type != 'ARMATURE' or not hasattr(armature, "gr2_playlist_items"):
        return

    playlist = gr2_importer._armature_playlist(armature)
    signature = _playlist_ui_signature(playlist)
    if armature.get("gr2_playlist_ui_signature", "") != signature:
        armature.gr2_playlist_items.clear()
        for index, entry in enumerate(playlist):
            action_name = entry.get("action", "")
            action = bpy.data.actions.get(action_name) if action_name else None
            if not action_name or not action:
                continue
            frame_start, frame_end = _playlist_entry_frame_range(entry, action)
            fps = _playlist_entry_fps(entry, action)
            item = armature.gr2_playlist_items.add()
            item.action_name = action_name
            item.display_name = _playlist_display_name(entry)
            item.path = entry.get("path", "")
            item.duration = _playlist_entry_duration(entry, action, frame_start, frame_end, fps)
            item.source_fps = fps
            item.fps = int(round(fps)) if fps > 0.0 else 0
            item.update_fps = _playlist_entry_int(entry, "update_fps", int(action.get("gr2_update_fps", 0) or 0))
            item.frame_start = frame_start
            item.frame_end = frame_end
            item.exact_cache = bool(entry.get("exact_cache", False))
            item.index = index
        armature["gr2_playlist_ui_signature"] = signature

    if select_action:
        for index, item in enumerate(armature.gr2_playlist_items):
            if item.action_name == select_action:
                armature.gr2_playlist_index = index
                break
    elif armature.gr2_playlist_items:
        armature.gr2_playlist_index = max(0, min(armature.gr2_playlist_index, len(armature.gr2_playlist_items) - 1))
    else:
        armature.gr2_playlist_index = 0


def _queue_playlist_ui_sync(armature):
    if not armature or armature.type != 'ARMATURE':
        return
    armature_name = armature.name
    if armature_name in _PENDING_PLAYLIST_UI_SYNC:
        return
    _PENDING_PLAYLIST_UI_SYNC.add(armature_name)

    def run_sync():
        try:
            obj = bpy.data.objects.get(armature_name)
            if obj:
                _sync_playlist_ui(obj)
        except Exception as exc:
            print(f"BlenderGR2rs: playlist UI sync failed: {exc}")
            traceback.print_exc()
        finally:
            _PENDING_PLAYLIST_UI_SYNC.discard(armature_name)
        return None

    bpy.app.timers.register(run_sync, first_interval=0.01)


def _attachment_display_name(obj):
    path = obj.get("gr2_attachment_path", "")
    if path:
        stem = os.path.splitext(os.path.basename(path))[0]
        if stem:
            return stem
    return obj.name


def _attachment_control_object(obj):
    if not obj:
        return None
    root_name = obj.get("gr2_attachment_root", "")
    root = bpy.data.objects.get(root_name) if root_name else None
    return root or obj


def _attachment_target_armature(obj, context=None):
    if not obj:
        return None
    target_name = obj.get("gr2_attachment_target", "")
    if not target_name:
        root = _attachment_control_object(obj)
        if root and root != obj:
            target_name = root.get("gr2_attachment_target", "")
    if target_name:
        armature = bpy.data.objects.get(target_name)
        if armature and armature.type == 'ARMATURE':
            return armature
    parent = obj.parent
    if parent and parent.type == 'ARMATURE':
        return parent
    root = _attachment_control_object(obj)
    if root and root.parent and root.parent.type == 'ARMATURE':
        return root.parent
    return _active_armature(context) if context else None


def _attachment_target_armature_with_bone(obj, bone_name, context=None):
    armature = _attachment_target_armature(obj, context)
    if armature and bone_name in armature.data.bones:
        return armature

    root = _attachment_control_object(obj)
    candidates = []
    for candidate in (
        obj.parent if obj else None,
        root.parent if root else None,
        _active_armature(context) if context else None,
    ):
        if (
            candidate
            and candidate.type == 'ARMATURE'
            and candidate not in candidates
        ):
            candidates.append(candidate)

    if context:
        for candidate in context.scene.objects:
            if (
                candidate.type == 'ARMATURE'
                and candidate not in candidates
                and bone_name in candidate.data.bones
            ):
                candidates.append(candidate)

    for candidate in candidates:
        if bone_name in candidate.data.bones:
            return candidate
    return armature


def _attachment_bind_bone_items(self, context):
    armature = _attachment_target_armature(self, context)
    return _bone_items_for_armature(armature)


def _set_attachment_bind_bone_value(obj, bone_name):
    if not obj or not hasattr(obj, "gr2_attachment_bind_bone"):
        return
    obj["_gr2_attachment_bind_update_guard"] = True
    try:
        obj.gr2_attachment_bind_bone = bone_name or '__NONE__'
    except Exception:
        pass
    finally:
        try:
            del obj["_gr2_attachment_bind_update_guard"]
        except Exception:
            pass


def _rebind_attachment_to_bone(context, attachment_obj, bone_name, preserve_world=True):
    obj = _attachment_control_object(attachment_obj)
    if not obj or bone_name in {'', '__NONE__'}:
        return False, "Select a bind bone"

    armature = _attachment_target_armature_with_bone(obj, bone_name, context)
    if not armature:
        return False, "Select a target armature"
    if bone_name not in armature.data.bones:
        return False, f"Bone not found on {armature.name}: {bone_name}"

    attachment_mode = _attachment_mode_for_bind(obj, bone_name)
    world_matrix = obj.matrix_world.copy()
    affected = [obj]
    if attachment_mode != 'MOUNT':
        stack = list(obj.children)
        while stack:
            child = stack.pop()
            affected.append(child)
            stack.extend(child.children)

    for affected_obj in affected:
        if affected_obj.type == 'MESH':
            for mod in affected_obj.modifiers:
                if mod.type == 'ARMATURE' and mod.object == armature:
                    mod.show_viewport = False
                    mod.show_render = False
                    affected_obj["gr2_disabled_armature_modifier_for_bone_attachment"] = True
        affected_obj["gr2_attachment_target"] = armature.name
        affected_obj["gr2_attachment_bone"] = bone_name
        affected_obj["gr2_attachment_mode"] = attachment_mode
        if attachment_mode == 'MOUNT':
            affected_obj["gr2_mount_attachment"] = True

    obj.parent = armature
    obj.parent_type = 'BONE'
    obj.parent_bone = bone_name
    if preserve_world:
        obj.matrix_world = world_matrix
    else:
        obj.matrix_parent_inverse = Matrix.Identity(4)
    _set_attachment_bind_bone_value(obj, bone_name)
    return True, f"Attachment bound to {bone_name}"


def _reset_object_local_rotation(obj):
    if obj.rotation_mode == 'QUATERNION':
        obj.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    elif obj.rotation_mode == 'AXIS_ANGLE':
        obj.rotation_axis_angle = (0.0, 0.0, 0.0, 1.0)
    else:
        obj.rotation_euler = (0.0, 0.0, 0.0)


def _reset_object_delta_transform(obj):
    obj.delta_location = (0.0, 0.0, 0.0)
    try:
        obj.delta_rotation_euler = (0.0, 0.0, 0.0)
    except Exception:
        pass
    try:
        obj.delta_rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
    except Exception:
        pass
    obj.delta_scale = (1.0, 1.0, 1.0)


def _idprop_vector(value, size, default):
    if value is None:
        return tuple(default)
    try:
        result = tuple(float(value[index]) for index in range(size))
    except Exception:
        return tuple(default)
    return result


def _reset_object_gr2_import_transform(obj):
    if not obj:
        return
    _reset_object_delta_transform(obj)

    placement_location = _idprop_vector(
        obj.get("gr2_placement_location", None),
        3,
        (0.0, 0.0, 0.0),
    )
    placement_rotation = _idprop_vector(
        obj.get("gr2_placement_rotation", None),
        3,
        (0.0, 0.0, 0.0),
    )
    placement_scale = _idprop_vector(
        obj.get("gr2_placement_scale", None),
        3,
        (1.0, 1.0, 1.0),
    )
    import_scale = float(obj.get("gr2_import_scale", 0.0) or 0.0)
    base_scale = import_scale if import_scale > 0.0 else 1.0

    obj.location = placement_location
    if any(abs(value) > 1e-8 for value in placement_rotation):
        obj.rotation_mode = 'XYZ'
        obj.rotation_euler = placement_rotation
    else:
        _reset_object_local_rotation(obj)
    obj.scale = tuple(base_scale * value for value in placement_scale)


def _is_gr2_action(action):
    return bool(
        action
        and (
            action.get("gr2_animation_path", "")
            or action.get("gr2_model_path", "")
            or action.get("gr2_armature_action", "")
            or action.get("gr2_shape_key_actions", "")
        )
    )


def _clear_gr2_animation_data(id_data, force_action=False):
    animation_data = getattr(id_data, "animation_data", None)
    if not animation_data:
        return
    if animation_data.action and (force_action or _is_gr2_action(animation_data.action)):
        animation_data.action = None
    for track in list(animation_data.nla_tracks):
        if any(_is_gr2_action(strip.action) for strip in track.strips):
            animation_data.nla_tracks.remove(track)


def _json_idprop(id_data, key, default=None):
    if default is None:
        default = {}
    if not id_data:
        return default
    raw = id_data.get(key, "")
    if not raw:
        return default
    try:
        value = json.loads(raw)
    except Exception:
        return default
    return value if isinstance(value, dict) else default


def _gr2_material_by_uuid(asset_uuid):
    if not asset_uuid:
        return None
    for material in bpy.data.materials:
        if (
            material.get("gr2_asset_uuid", "") == asset_uuid
            and material.get("gr2_asset_kind", "") != "MATERIAL_BACKUP"
        ):
            return material
    return None


def _gr2_material_backup_by_uuid(asset_uuid, backup_name=""):
    if backup_name:
        backup = bpy.data.materials.get(backup_name)
        if backup:
            return backup
    for material in bpy.data.materials:
        if (
            material.get("gr2_asset_kind", "") == "MATERIAL_BACKUP"
            and material.get("gr2_material_backup_for_uuid", "") == asset_uuid
        ):
            return material
    return None


def _set_id_name(id_data, name):
    if id_data and name and id_data.name != name:
        try:
            id_data.name = name
        except Exception:
            pass


def _restore_gr2_image_baseline(image):
    baseline = _json_idprop(image, "gr2_image_baseline")
    if not image or not baseline:
        return False

    _set_id_name(image, baseline.get("name", ""))
    for attr in ("filepath", "filepath_raw", "alpha_mode", "source"):
        value = baseline.get(attr, None)
        if value is None:
            continue
        try:
            setattr(image, attr, value)
        except Exception:
            pass

    colorspace = baseline.get("colorspace", "")
    if colorspace and getattr(image, "colorspace_settings", None):
        try:
            image.colorspace_settings.name = colorspace
        except Exception:
            pass

    try:
        image.use_fake_user = bool(baseline.get("use_fake_user", False))
    except Exception:
        pass

    if (getattr(image, "filepath", "") or getattr(image, "filepath_raw", "")) and not image.packed_file:
        try:
            image.reload()
        except Exception:
            pass
    return True


def _restore_or_create_gr2_material_baseline(asset_uuid, fallback_name=""):
    if not asset_uuid:
        return bpy.data.materials.get(fallback_name) if fallback_name else None

    material = _gr2_material_by_uuid(asset_uuid)
    baseline = _json_idprop(material, "gr2_material_baseline") if material else {}
    backup_name = baseline.get("backup_name", "")
    backup = _gr2_material_backup_by_uuid(asset_uuid, backup_name)
    if not baseline and backup:
        baseline = {
            "uuid": asset_uuid,
            "name": fallback_name or backup.name,
            "backup_name": backup.name,
            "diffuse_color": [float(v) for v in backup.diffuse_color],
            "use_nodes": bool(backup.use_nodes),
            "use_fake_user": False,
        }

    if backup:
        restored = backup.copy()
        if material:
            material.name = f"__GR2ResetDiscard_{asset_uuid[:12]}"
        _set_id_name(restored, baseline.get("name", fallback_name))
        restored["gr2_asset_kind"] = "MATERIAL"
        restored["gr2_asset_uuid"] = asset_uuid
        restored["gr2_material_backup_name"] = backup.name
        restored["gr2_material_baseline"] = json.dumps(baseline, sort_keys=True)
        try:
            restored.use_fake_user = bool(baseline.get("use_fake_user", False))
        except Exception:
            pass
        if material:
            material.user_remap(restored)
            if material.users == 0 and bpy.data.materials.get(material.name) is material:
                try:
                    bpy.data.materials.remove(material)
                except Exception:
                    pass
        return restored

    if material and baseline:
        _set_id_name(material, baseline.get("name", fallback_name))
        if "diffuse_color" in baseline:
            try:
                material.diffuse_color = baseline["diffuse_color"]
            except Exception:
                pass
        for attr in ("blend_method", "surface_render_method"):
            value = baseline.get(attr, "")
            if value:
                try:
                    setattr(material, attr, value)
                except Exception:
                    pass
        if "show_transparent_back" in baseline:
            try:
                material.show_transparent_back = bool(baseline["show_transparent_back"])
            except Exception:
                pass
        if "use_nodes" in baseline:
            try:
                material.use_nodes = bool(baseline["use_nodes"])
            except Exception:
                pass
        try:
            material.use_fake_user = bool(baseline.get("use_fake_user", False))
        except Exception:
            pass
        return material

    return material or (bpy.data.materials.get(fallback_name) if fallback_name else None)


def _restore_gr2_mesh_baseline(obj):
    baseline = _json_idprop(obj, "gr2_mesh_baseline")
    if not obj or obj.type != 'MESH' or not baseline:
        return False

    baseline_version = int(baseline.get("version", 0) or 0)
    if baseline_version < 2:
        baseline["version"] = 2
        baseline["hide_viewport"] = False
        baseline["hide_render"] = False
        baseline["display_type"] = "TEXTURED"
        obj["gr2_mesh_baseline"] = json.dumps(baseline, sort_keys=True)
    if baseline_version < 3:
        baseline["version"] = 3
        baseline["smooth_shading"] = True
        obj["gr2_mesh_baseline"] = json.dumps(baseline, sort_keys=True)

    _set_id_name(obj, baseline.get("name", ""))
    if obj.data:
        _set_id_name(obj.data, baseline.get("data_name", ""))

    obj.hide_viewport = bool(baseline.get("hide_viewport", False))
    obj.hide_render = bool(baseline.get("hide_render", False))
    try:
        obj.display_type = baseline.get("display_type", "TEXTURED") or "TEXTURED"
    except Exception:
        obj.display_type = 'TEXTURED'

    if obj.data:
        obj.data.materials.clear()
        for slot in baseline.get("material_slots", []):
            material = _restore_or_create_gr2_material_baseline(
                slot.get("material_uuid", ""),
                slot.get("material_name", ""),
            )
            if material:
                obj.data.materials.append(material)

        material_count = max(1, len(obj.data.materials))
        for poly, material_index in zip(obj.data.polygons, baseline.get("polygon_material_indices", [])):
            poly.material_index = max(0, min(int(material_index), material_count - 1))
        smooth_shading = bool(baseline.get("smooth_shading", True))
        for poly in obj.data.polygons:
            poly.use_smooth = smooth_shading
        obj.data["gr2_smooth_shading_applied"] = smooth_shading
        obj.data.update()

    try:
        obj.active_material_index = max(0, int(baseline.get("active_material_index", 0)))
    except Exception:
        pass
    return True


def _restore_gr2_asset_settings(context, armature):
    mesh_objects = _gr2_mesh_objects(context, armature)

    # Legacy scenes opened after this feature cannot know older import-time
    # settings. Adopt the first observed state as the baseline instead of
    # destructively guessing from source files.
    missing = [obj for obj in mesh_objects if not obj.get("gr2_mesh_baseline", "")]
    if missing:
        snapshot_gr2_asset_baselines(missing)

    material_uuids = set()
    images = set()
    for obj in mesh_objects:
        baseline = _json_idprop(obj, "gr2_mesh_baseline")
        for slot in baseline.get("material_slots", []):
            material_uuid = slot.get("material_uuid", "")
            if material_uuid:
                material_uuids.add(material_uuid)
                material = _gr2_material_by_uuid(material_uuid)
                backup = _gr2_material_backup_by_uuid(material_uuid)
                for source_material in (material, backup):
                    if source_material:
                        images.update(_material_texture_images(source_material))

    image_count = 0
    for image in images:
        if image.get("gr2_image_baseline", ""):
            image_count += int(_restore_gr2_image_baseline(image))

    mesh_count = 0
    for obj in mesh_objects:
        mesh_count += int(_restore_gr2_mesh_baseline(obj))

    _sync_asset_ui_after_scene_change(context, armature)
    return mesh_count, len(material_uuids), image_count


def _matrix4x4_flat(matrix):
    return [float(matrix[row][col]) for row in range(4) for col in range(4)]


def _active_gr2_socket_action(armature):
    if not armature:
        return None
    if armature.animation_data and armature.animation_data.action:
        action = armature.animation_data.action
        if action.get("gr2_animation_path"):
            return action
    active_name = armature.get("gr2_active_animation", "")
    action = bpy.data.actions.get(active_name) if active_name else None
    return action if action and action.get("gr2_animation_path") else None


def _granny_source_bone_matrix(context, armature, bone_name):
    """Return the source Granny bone matrix in Blender armature-local space."""
    if not context or not armature or armature.type != 'ARMATURE' or not bone_name:
        return None
    if bone_name not in armature.data.bones:
        return None

    if not gr2_native.is_available():
        gr2_native.initialize()
    if not gr2_native.is_available():
        return None

    action = _active_gr2_socket_action(armature)
    model_path = ""
    animation_path = ""
    if action:
        model_path = action.get("gr2_model_path", "")
        animation_path = action.get("gr2_animation_path", "")
    model_path = model_path or armature.get("gr2_source_path", "")
    if not model_path:
        return None

    model_file = None
    animation_file = None
    try:
        model_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(model_path))
        if not model_file or model_file.skeleton_count <= 0:
            return None

        skeleton_index = int(armature.get("gr2_skeleton_index", 0))
        if skeleton_index < 0 or skeleton_index >= model_file.skeleton_count:
            skeleton_index = 0
        skeleton_ptr = model_file.get_skeleton(skeleton_index)
        if not skeleton_ptr:
            return None

        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
        bone_index = -1
        for index in range(bone_count):
            if gr2_native.get_bone_name(skeleton_ptr, index) == bone_name:
                bone_index = index
                break
        if bone_index < 0:
            return None

        source_matrix = None
        if action and animation_path and model_file.model_count > 0:
            animation_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(animation_path))
            if animation_file and animation_file.animation_count > 0:
                model_index = int(armature.get("gr2_model_index", 0))
                if model_index < 0 or model_index >= model_file.model_count:
                    model_index = 0
                model_ptr = model_file.get_model(model_index)
                animation_ptr = animation_file.get_animation(0)
                if model_ptr and animation_ptr:
                    fps = float(action.get("gr2_fps", context.scene.render.fps or 30) or context.scene.render.fps or 30)
                    fps = max(fps, 1.0)
                    frame_start, frame_end = action.frame_range
                    frame = min(max(float(context.scene.frame_current), float(frame_start)), float(frame_end))
                    time_seconds = max(0.0, (frame - float(frame_start)) / fps)
                    duration = float(action.get("gr2_duration", 0.0) or 0.0)
                    if duration > 0.0:
                        time_seconds = min(time_seconds, duration)
                    with gr2_native.ModelAnimationSampler(model_ptr, animation_ptr, bone_count) as sampler:
                        matrices = sampler.sample_world_matrices(time_seconds)
                    raw_matrix = matrices[bone_index] if bone_index < len(matrices) else None
                    if raw_matrix:
                        converter = gr2_importer.Gr2Importer(
                            context=context,
                            filepath=model_path,
                            import_scale=float(armature.get("gr2_import_scale", 0.1)),
                            rotate_x=float(armature.get("gr2_rotate_x", 0.0)),
                            import_meshes=False,
                            import_skeletons=False,
                            import_animations=False,
                            import_materials=False,
                        )
                        source_matrix = converter._granny_row_major_to_blender_matrix(raw_matrix)

        if source_matrix is None:
            inverse_world = gr2_native.get_bone_inverse_world(skeleton_ptr, bone_index)
            if not inverse_world or len(inverse_world) != 16:
                return None
            converter = gr2_importer.Gr2Importer(
                context=context,
                filepath=model_path,
                import_scale=float(armature.get("gr2_import_scale", 0.1)),
                rotate_x=float(armature.get("gr2_rotate_x", 0.0)),
                import_meshes=False,
                import_skeletons=False,
                import_animations=False,
                import_materials=False,
            )
            source_matrix = converter._granny_row_major_to_blender_matrix(inverse_world).inverted()

        rotate_x = float(armature.get("gr2_rotate_x", 0.0))
        if abs(rotate_x) > 0.001:
            source_matrix = Matrix.Rotation(math.radians(rotate_x), 4, 'X') @ source_matrix
        return source_matrix
    except Exception as exc:
        print(f"BlenderGR2rs: socket matrix sampling failed for '{bone_name}': {exc}")
        traceback.print_exc()
        return None
    finally:
        if animation_file:
            animation_file.close()
        if model_file:
            model_file.close()


def _bone_parent_zero_world_matrix(context, armature, bone_name):
    temp = bpy.data.objects.new("__GR2_BoneParentZero__", None)
    try:
        context.scene.collection.objects.link(temp)
        temp.parent = armature
        temp.parent_type = 'BONE'
        temp.parent_bone = bone_name
        temp.location = (0.0, 0.0, 0.0)
        temp.rotation_euler = (0.0, 0.0, 0.0)
        temp.scale = (1.0, 1.0, 1.0)
        context.view_layer.update()
        return temp.matrix_world.copy()
    finally:
        if temp.name in bpy.data.objects:
            bpy.data.objects.remove(temp, do_unlink=True)


def _attachment_socket_local_matrix(context, armature, bone_name):
    source_matrix = _granny_source_bone_matrix(context, armature, bone_name)
    if source_matrix is None:
        return None
    parent_zero = _bone_parent_zero_world_matrix(context, armature, bone_name)
    desired_world = armature.matrix_world @ source_matrix
    return parent_zero.inverted() @ desired_world


def _attachment_scale_for_bone_parent(local_scale, target_armature, socket_matrix=None, compensate_target_scale=False):
    if not compensate_target_scale or not target_armature:
        return local_scale
    inherited_scale = target_armature.matrix_world.to_scale()
    if socket_matrix is not None:
        socket_scale = socket_matrix.to_scale()
        inherited_scale = Vector((
            inherited_scale[0] * socket_scale[0],
            inherited_scale[1] * socket_scale[1],
            inherited_scale[2] * socket_scale[2],
        ))
    compensated = []
    for axis in range(3):
        inherited = inherited_scale[axis]
        value = local_scale[axis]
        if abs(inherited) > 1e-8:
            compensated.append(value / inherited)
        else:
            compensated.append(value)
    return Vector(compensated)


def _snap_attachment_to_bone(context, attachment_obj, bone_name, compensate_target_scale=False):
    obj = _attachment_control_object(attachment_obj)
    if not obj:
        return False, "No attachment selected"

    local_scale = obj.scale.copy()
    ok, message = _rebind_attachment_to_bone(context, obj, bone_name, preserve_world=False)
    if not ok:
        return ok, message

    target_armature = _attachment_target_armature(obj, context)
    attachment_mode = _attachment_mode_for_bind(obj, bone_name)
    compensate_target_scale = compensate_target_scale or (
        attachment_mode == 'MOUNT' and obj.type == 'ARMATURE'
    )
    use_socket_matrix = attachment_mode == 'MOUNT' and obj.type == 'ARMATURE'
    socket_matrix = (
        _attachment_socket_local_matrix(context, target_armature, bone_name)
        if use_socket_matrix
        else None
    )
    desired_scale = local_scale
    if compensate_target_scale and obj.type == 'ARMATURE':
        import_scale = float(obj.get("gr2_import_scale", 0.0) or 0.0)
        if import_scale > 0.0:
            desired_scale = Vector((import_scale, import_scale, import_scale))
    if socket_matrix is not None:
        adjusted_scale = _attachment_scale_for_bone_parent(
            desired_scale,
            target_armature,
            socket_matrix=socket_matrix,
            compensate_target_scale=compensate_target_scale,
        )
        scale_matrix = Matrix.Diagonal((float(adjusted_scale[0]), float(adjusted_scale[1]), float(adjusted_scale[2]), 1.0))
        obj.matrix_basis = socket_matrix @ scale_matrix
        obj["gr2_attachment_socket_corrected"] = True
        obj["gr2_attachment_socket_bone"] = bone_name
        obj["gr2_attachment_socket_matrix4x4"] = _matrix4x4_flat(socket_matrix)
        if compensate_target_scale:
            obj["gr2_attachment_compensates_armature_scale"] = True
    else:
        obj.location = (0.0, 0.0, 0.0)
        _reset_object_local_rotation(obj)
        obj.scale = _attachment_scale_for_bone_parent(
            desired_scale,
            target_armature,
            compensate_target_scale=compensate_target_scale,
        )
        obj["gr2_attachment_socket_corrected"] = False
        for key in (
            "gr2_attachment_socket_bone",
            "gr2_attachment_socket_matrix4x4",
            "gr2_attachment_compensates_armature_scale",
        ):
            if key in obj:
                del obj[key]
    obj["gr2_attachment_snap_to_bone"] = True
    obj["gr2_attachment_bone"] = bone_name
    obj["gr2_attachment_mode"] = attachment_mode
    _set_attachment_bind_bone_value(obj, bone_name)
    return True, f"Attachment snapped to {bone_name}"


def _update_attachment_bind_bone(self, context):
    if self.get("_gr2_attachment_bind_update_guard", False):
        return
    bone_name = getattr(self, "gr2_attachment_bind_bone", "")
    if not bone_name or bone_name == '__NONE__':
        return
    if _gr2_attachment_mode(self) == 'SKINNED':
        self["gr2_attachment_bone"] = bone_name
        armature = _attachment_target_armature(self, context)
        if armature:
            armature["gr2_attachment_ui_signature"] = ""
            _queue_attachment_ui_sync(armature)
        return
    ok, _message = _snap_attachment_to_bone(context, self, bone_name)
    if ok:
        armature = _attachment_target_armature(self, context)
        if armature:
            armature["gr2_attachment_ui_signature"] = ""
            _queue_attachment_ui_sync(armature)


def _attachment_records(context, armature, sync_bone_props=True):
    if not context or not armature or armature.type != 'ARMATURE':
        return []

    records = []
    seen = set()
    armature_source_path = armature.get("gr2_source_path", "")
    for obj in context.scene.objects:
        control = _attachment_control_object(obj)
        if not control or control.name in seen:
            continue

        mode = control.get("gr2_attachment_mode", obj.get("gr2_attachment_mode", ""))
        explicit_attachment_path = (
            control.get("gr2_attachment_path", "")
            or obj.get("gr2_attachment_path", "")
        )
        source_path = (
            control.get("gr2_source_path", "")
            or obj.get("gr2_source_path", "")
        )
        path = explicit_attachment_path or source_path
        target = control.get("gr2_attachment_target", obj.get("gr2_attachment_target", ""))
        source_owner = _mesh_source_owner_armature(control, source_path)
        if source_owner and (
            source_owner != armature
            or _same_path(source_path, armature_source_path)
        ):
            continue
        root_name = obj.get("gr2_attachment_root", "")
        has_attachment_marker = bool(mode or explicit_attachment_path or root_name)
        has_armature_modifier = control.type == 'MESH' and any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in control.modifiers
        )
        mount_candidate = _is_mount_attachment_candidate(context, armature, control, source_path)
        untracked_attachment = (
            bool(source_path)
            and not _same_path(source_path, armature_source_path)
            and (control.type in {'EMPTY', 'MESH'} or mount_candidate)
            and control != armature
            and not control.get("gr2_animation_path", "")
            and (not target or target == armature.name)
        )
        targets_armature = (
            (
                (target == armature.name or control.parent == armature or has_armature_modifier)
                and has_attachment_marker
            )
            or untracked_attachment
            or mount_candidate
        )

        if not targets_armature:
            continue
        if not has_attachment_marker and not untracked_attachment:
            continue

        if not mode:
            if mount_candidate:
                mode = 'MOUNT'
            else:
                mode = 'BONE' if control.parent_type == 'BONE' else 'OBJECT'
        bone = control.get("gr2_attachment_bone", "")
        if not bone and control.parent == armature and control.parent_type == 'BONE':
            bone = control.parent_bone
        if not bone and mount_candidate:
            bone = _preferred_attachment_bone(armature, path)
        if sync_bone_props:
            if untracked_attachment:
                control["gr2_attachment_mode"] = mode
                control["gr2_attachment_target"] = armature.name
                control["gr2_attachment_path"] = path
            if mode in {'BONE', 'SKINNED'} and bone:
                _set_attachment_bind_bone_value(control, bone)

        records.append({
            "object_name": control.name,
            "display_name": _attachment_display_name(control),
            "mode": mode,
            "target_armature": armature.name,
            "bind_bone": bone,
            "path": path,
        })
        seen.add(control.name)

    records.sort(key=lambda item: (item["mode"], item["display_name"], item["object_name"]))
    return records


def _sync_attachment_ui(context, armature):
    if not armature or armature.type != 'ARMATURE' or not hasattr(armature, "gr2_attachment_items"):
        return

    records = _attachment_records(context, armature)
    signature = json.dumps(records, sort_keys=True)
    if armature.get("gr2_attachment_ui_signature", "") != signature:
        armature.gr2_attachment_items.clear()
        for record in records:
            item = armature.gr2_attachment_items.add()
            item.object_name = record["object_name"]
            item.display_name = record["display_name"]
            item.mode = record["mode"]
            item.target_armature = record["target_armature"]
            item.bind_bone = record["bind_bone"]
            item.path = record["path"]
        armature["gr2_attachment_ui_signature"] = signature

    if armature.gr2_attachment_items:
        armature.gr2_attachment_index = max(0, min(armature.gr2_attachment_index, len(armature.gr2_attachment_items) - 1))
    else:
        armature.gr2_attachment_index = 0


def _queue_attachment_ui_sync(armature):
    if not armature or armature.type != 'ARMATURE':
        return
    armature_name = armature.name
    if armature_name in _PENDING_ATTACHMENT_UI_SYNC:
        return
    _PENDING_ATTACHMENT_UI_SYNC.add(armature_name)

    def run_sync():
        try:
            obj = bpy.data.objects.get(armature_name)
            if obj:
                _sync_attachment_ui(bpy.context, obj)
        except Exception as exc:
            print(f"BlenderGR2rs: attachment UI sync failed: {exc}")
            traceback.print_exc()
        finally:
            _PENDING_ATTACHMENT_UI_SYNC.discard(armature_name)
        return None

    bpy.app.timers.register(run_sync, first_interval=0.01)


def _selected_attachment_object(context, armature, sync=True):
    if not armature or not hasattr(armature, "gr2_attachment_items"):
        return None
    if sync:
        _sync_attachment_ui(context, armature)
    if not armature.gr2_attachment_items:
        return None
    index = max(0, min(armature.gr2_attachment_index, len(armature.gr2_attachment_items) - 1))
    return bpy.data.objects.get(armature.gr2_attachment_items[index].object_name)


def _attachment_removal_depth(obj, removal_set):
    depth = 0
    parent = obj.parent
    while parent in removal_set:
        depth += 1
        parent = parent.parent
    return depth


def _mesh_source_owner_armature(obj, source_path=""):
    if not obj or obj.type != 'MESH' or not source_path:
        return None
    candidates = []
    if obj.parent and obj.parent.type == 'ARMATURE':
        candidates.append(obj.parent)
    for mod in obj.modifiers:
        if mod.type == 'ARMATURE' and mod.object and mod.object.type == 'ARMATURE':
            candidates.append(mod.object)
    for candidate in candidates:
        if _same_path(candidate.get("gr2_source_path", ""), source_path):
            return candidate
    return None


def _attachment_removal_protected_objects(root, owner_armature=None):
    protected = set()
    if owner_armature and owner_armature.type == 'ARMATURE':
        protected.add(owner_armature)
    target_name = root.get("gr2_attachment_target", "") if root else ""
    target = bpy.data.objects.get(target_name) if target_name else None
    if target and target.type == 'ARMATURE':
        protected.add(target)
    return protected


def _attachment_removal_objects(root, owner_armature=None):
    if not root:
        return set()
    protected = _attachment_removal_protected_objects(root, owner_armature)
    objects = set()
    stack = [root]
    while stack:
        obj = stack.pop()
        if obj in protected:
            continue
        objects.add(obj)
        stack.extend(obj.children)
    return objects


def _attachment_objects_for_armature(context, armature):
    objects = set()
    for record in _attachment_records(context, armature):
        obj = bpy.data.objects.get(record.get("object_name", ""))
        if not obj:
            continue
        objects.update(_attachment_removal_objects(obj, armature))
    return objects


def _gr2_mesh_objects(context, armature):
    if not context or not armature or armature.type != 'ARMATURE':
        return []

    objects = []
    seen = set()
    for obj in context.scene.objects:
        if obj.type != 'MESH' or obj.name in seen:
            continue

        root = _attachment_control_object(obj)
        target_name = (
            obj.get("gr2_attachment_target", "")
            or (root.get("gr2_attachment_target", "") if root else "")
        )
        has_target_armature = (
            obj.parent == armature
            or target_name == armature.name
            or (root and root.parent == armature)
            or any(
                mod.type == 'ARMATURE' and mod.object == armature
                for mod in obj.modifiers
            )
        )
        has_gr2_marker = bool(
            obj.get("gr2_source_path", "")
            or obj.get("gr2_attachment_path", "")
            or obj.get("gr2_attachment_root", "")
            or obj.get("gr2_mesh_index", None) is not None
            or obj.get("gr2_exact_mesh_cache", False)
        )
        if has_target_armature and has_gr2_marker:
            objects.append(obj)
            seen.add(obj.name)

    objects.sort(key=lambda item: item.name.lower())
    return objects


def _gr2_source_mesh_objects(context, armature):
    if not context or not armature or armature.type != 'ARMATURE':
        return []
    source_path = armature.get("gr2_source_path", "")
    if not source_path:
        return _gr2_mesh_objects(context, armature)

    objects = []
    seen = set()
    for obj in context.scene.objects:
        if obj.type != 'MESH' or obj.name in seen:
            continue
        path = (
            obj.get("gr2_source_path", "")
            or obj.get("gr2_attachment_path", "")
            or (_attachment_control_object(obj).get("gr2_source_path", "") if _attachment_control_object(obj) else "")
        )
        has_gr2_marker = bool(
            path
            or obj.get("gr2_mesh_index", None) is not None
            or obj.get("gr2_exact_mesh_cache", False)
        )
        if has_gr2_marker and _same_path(path, source_path):
            objects.append(obj)
            seen.add(obj.name)

    objects.sort(key=lambda item: item.name.lower())
    return objects


def _gr2_view3d_spaces(context=None):
    screens = []
    if context and getattr(context, "screen", None):
        screens.append(context.screen)
    screens.extend(screen for screen in bpy.data.screens if screen not in screens)

    spaces = []
    for screen in screens:
        for area in screen.areas:
            if area.type != 'VIEW_3D':
                continue
            for space in area.spaces:
                if space.type == 'VIEW_3D':
                    spaces.append(space)
    return spaces


def _set_hidden(obj, hidden):
    obj.hide_viewport = hidden
    try:
        obj.hide_set(hidden)
    except RuntimeError:
        pass


def _set_overlay_flag(context, names, value):
    for space in _gr2_view3d_spaces(context):
        overlay = getattr(space, "overlay", None)
        if not overlay:
            continue
        for name in names:
            if hasattr(overlay, name):
                setattr(overlay, name, value)


def _gr2_display_helper_name(armature, kind):
    return f"GR2_{kind}_{armature.name}"


def _remove_gr2_display_helpers(armature, kind=None):
    target_name = armature.name if armature else ""
    for obj in list(bpy.data.objects):
        if not obj.get("gr2_display_helper", ""):
            continue
        if kind and obj.get("gr2_display_helper", "") != kind:
            continue
        if target_name and obj.get("gr2_display_target", "") != target_name:
            continue
        mesh = obj.data if obj.type == 'MESH' else None
        bpy.data.objects.remove(obj, do_unlink=True)
        if mesh and mesh.users == 0:
            bpy.data.meshes.remove(mesh)


def _gr2_helper_object(context, armature, kind):
    name = _gr2_display_helper_name(armature, kind)
    obj = bpy.data.objects.get(name)
    if obj and obj.type != 'MESH':
        bpy.data.objects.remove(obj, do_unlink=True)
        obj = None
    if not obj:
        mesh = bpy.data.meshes.new(f"{name}Mesh")
        obj = bpy.data.objects.new(name, mesh)
        context = context or bpy.context
        collection = context.collection if context.collection else context.scene.collection
        collection.objects.link(obj)

    obj["gr2_display_helper"] = kind
    obj["gr2_display_target"] = armature.name
    obj.hide_render = True
    obj.hide_select = True
    obj.display_type = 'WIRE'
    obj.show_in_front = True
    obj.color = (0.1, 0.75, 1.0, 1.0) if kind == "Normals" else (0.0, 0.0, 0.0, 1.0)
    _set_hidden(obj, False)
    return obj


def _set_helper_mesh(obj, vertices, edges):
    mesh = obj.data
    mesh.clear_geometry()
    mesh.from_pydata([tuple(vertex) for vertex in vertices], edges, [])
    mesh.update()


def _evaluated_mesh_vertices(context, objects):
    depsgraph = context.evaluated_depsgraph_get()
    for obj in objects:
        evaluated = obj.evaluated_get(depsgraph)
        mesh = evaluated.to_mesh()
        if not mesh:
            continue
        try:
            yield obj, evaluated, mesh
        finally:
            evaluated.to_mesh_clear()


def _combined_mesh_bounds(context, objects):
    min_corner = Vector((float("inf"), float("inf"), float("inf")))
    max_corner = Vector((float("-inf"), float("-inf"), float("-inf")))
    found = False

    for _obj, evaluated, mesh in _evaluated_mesh_vertices(context, objects):
        for vertex in mesh.vertices:
            co = evaluated.matrix_world @ vertex.co
            min_corner.x = min(min_corner.x, co.x)
            min_corner.y = min(min_corner.y, co.y)
            min_corner.z = min(min_corner.z, co.z)
            max_corner.x = max(max_corner.x, co.x)
            max_corner.y = max(max_corner.y, co.y)
            max_corner.z = max(max_corner.z, co.z)
            found = True

    return (min_corner, max_corner) if found else (None, None)


def _update_gr2_bbox_helper(context, armature, objects, visible):
    for obj in objects:
        if hasattr(obj, "show_bounds"):
            obj.show_bounds = False
        if hasattr(obj, "display_bounds_type"):
            obj.display_bounds_type = 'BOX'
        if obj.display_type == 'BOUNDS':
            obj.display_type = 'TEXTURED'

    if not visible:
        _remove_gr2_display_helpers(armature, "BBox")
        return

    min_corner, max_corner = _combined_mesh_bounds(context, objects)
    if min_corner is None or max_corner is None:
        _remove_gr2_display_helpers(armature, "BBox")
        return

    x0, y0, z0 = min_corner
    x1, y1, z1 = max_corner
    vertices = [
        Vector((x0, y0, z0)),
        Vector((x1, y0, z0)),
        Vector((x1, y1, z0)),
        Vector((x0, y1, z0)),
        Vector((x0, y0, z1)),
        Vector((x1, y0, z1)),
        Vector((x1, y1, z1)),
        Vector((x0, y1, z1)),
    ]
    edges = [
        (0, 1), (1, 2), (2, 3), (3, 0),
        (4, 5), (5, 6), (6, 7), (7, 4),
        (0, 4), (1, 5), (2, 6), (3, 7),
    ]
    _set_helper_mesh(_gr2_helper_object(context, armature, "BBox"), vertices, edges)


def _update_gr2_normals_helper(context, armature, objects, visible):
    if not visible:
        _remove_gr2_display_helpers(armature, "Normals")
        return

    min_corner, max_corner = _combined_mesh_bounds(context, objects)
    if min_corner is None or max_corner is None:
        _remove_gr2_display_helpers(armature, "Normals")
        return

    diagonal = (max_corner - min_corner).length
    normal_length = max(0.05, diagonal * 0.015)
    vertices = []
    edges = []
    max_segments = 900
    total_faces = 0
    sampled_faces = 0

    face_counts = []
    for _obj, _evaluated, mesh in _evaluated_mesh_vertices(context, objects):
        face_counts.append(len(mesh.polygons))
    total_face_count = max(1, sum(face_counts))
    sample_step = max(1, total_face_count // max_segments)

    for _obj, evaluated, mesh in _evaluated_mesh_vertices(context, objects):
        normal_matrix = evaluated.matrix_world.to_3x3().inverted().transposed()
        for polygon in mesh.polygons:
            total_faces += 1
            if total_faces % sample_step:
                continue
            if not polygon.vertices:
                continue
            center = Vector((0.0, 0.0, 0.0))
            for vertex_index in polygon.vertices:
                center += mesh.vertices[vertex_index].co
            center /= len(polygon.vertices)
            world_center = evaluated.matrix_world @ center
            world_normal = normal_matrix @ polygon.normal
            if world_normal.length == 0.0:
                continue
            world_normal.normalize()
            start_index = len(vertices)
            vertices.extend([world_center, world_center + (world_normal * normal_length)])
            edges.append((start_index, start_index + 1))
            sampled_faces += 1
            if sampled_faces >= max_segments:
                break
        if sampled_faces >= max_segments:
            break

    if not edges:
        _remove_gr2_display_helpers(armature, "Normals")
        return
    _set_helper_mesh(_gr2_helper_object(context, armature, "Normals"), vertices, edges)


def _set_mesh_polygon_smoothing(obj, smooth):
    if not obj or obj.type != 'MESH' or not obj.data:
        return False
    changed = False
    for polygon in obj.data.polygons:
        if polygon.use_smooth != smooth:
            polygon.use_smooth = smooth
            changed = True
    if not changed:
        return False
    obj.data["gr2_smooth_shading_applied"] = bool(smooth)
    obj.data.update()
    if hasattr(obj.data, "update_gpu_tag"):
        obj.data.update_gpu_tag()
    return True


def _gr2_attachment_mode(obj):
    root = _attachment_control_object(obj)
    return (
        obj.get("gr2_attachment_mode", "")
        or (root.get("gr2_attachment_mode", "") if root else "")
    )


def _armature_modifier_can_be_display_controlled(obj):
    return _gr2_attachment_mode(obj) != 'BONE' and not obj.get(
        "gr2_disabled_armature_modifier_for_bone_attachment",
        False,
    )


def _set_target_armature_modifier_state(obj, armature, show_viewport, show_render):
    changed = False
    for modifier in obj.modifiers:
        if modifier.type != 'ARMATURE' or modifier.object != armature:
            continue
        if modifier.show_viewport != show_viewport:
            modifier.show_viewport = show_viewport
            changed = True
        if modifier.show_render != show_render:
            modifier.show_render = show_render
            changed = True
    return changed


def _clear_gr2_cache_shape_values(obj):
    key_data = getattr(obj.data, "shape_keys", None)
    if not key_data:
        return False
    changed = False
    for key_block in key_data.key_blocks:
        if key_block.name.startswith("GR2Cache_") and abs(key_block.value) > 1e-8:
            key_block.value = 0.0
            changed = True
    return changed


def _set_gr2_shape_key_action(obj, action_name):
    key_data = getattr(obj.data, "shape_keys", None)
    if not key_data:
        return False

    key_data.animation_data_create()
    next_action = bpy.data.actions.get(action_name) if action_name else None
    current_action = key_data.animation_data.action
    if current_action == next_action:
        return False
    key_data.animation_data.action = next_action
    return True


def _apply_gr2_display_flags(armature, context=None):
    if not armature or armature.type != 'ARMATURE':
        return

    context = context or bpy.context
    meshes = _gr2_mesh_objects(context, armature)

    show_meshes = bool(getattr(armature, "gr2_show_meshes", True))
    for obj in meshes:
        orphan_hidden = bool(obj.get("gr2_orphan_mesh", False))
        _set_hidden(obj, (not show_meshes) or orphan_hidden)
        if orphan_hidden:
            obj.hide_render = True

    show_skeleton = bool(getattr(armature, "gr2_show_skeleton", True))
    _set_hidden(armature, not show_skeleton)
    armature.show_in_front = False

    show_bones = bool(getattr(armature, "gr2_show_bones", False))
    _set_overlay_flag(context, ("show_bones",), show_skeleton)
    for space in _gr2_view3d_spaces(context):
        overlay = getattr(space, "overlay", None)
        if not overlay:
            continue
        overlay.show_overlays = True
        if hasattr(overlay, "show_xray_bone"):
            overlay.show_xray_bone = show_skeleton
        if hasattr(overlay, "xray_alpha_bone"):
            overlay.xray_alpha_bone = 0.25
        if hasattr(overlay, "bone_wire_alpha"):
            overlay.bone_wire_alpha = 0.65
    if armature.data:
        if "gr2_default_armature_display_type" not in armature.data:
            armature.data["gr2_default_armature_display_type"] = armature.data.display_type
        default_display = armature.data.get("gr2_default_armature_display_type", "OCTAHEDRAL")
        if default_display == 'WIRE':
            default_display = 'OCTAHEDRAL'
        armature.data.display_type = default_display if show_bones else 'WIRE'
    if armature.data:
        armature.data.show_names = bool(getattr(armature, "gr2_show_bone_names", False))

    show_wireframe = bool(getattr(armature, "gr2_show_wireframe", False))
    for obj in meshes:
        if hasattr(obj, "show_wire"):
            obj.show_wire = show_wireframe
        if hasattr(obj, "show_in_front"):
            obj.show_in_front = show_wireframe
    _set_overlay_flag(context, ("show_wireframes",), show_wireframe)

    smooth_polygons = bool(getattr(armature, "gr2_smooth_polygons", True))
    smoothing_changed = False
    for obj in meshes:
        smoothing_changed = _set_mesh_polygon_smoothing(obj, smooth_polygons) or smoothing_changed
    if smoothing_changed:
        context.view_layer.update()

    show_deform = bool(getattr(armature, "gr2_show_deform", True))
    action = _action_for_motion(armature)
    uses_runtime_exact = bool(action and action.get("gr2_runtime_exact_playback", False))
    shape_key_actions = _json_idprop(action, "gr2_shape_key_actions", {}) if action else {}

    skinning_changed = False
    if armature.data:
        pose_position = 'POSE' if show_deform else 'REST'
        if armature.data.pose_position != pose_position:
            armature.data.pose_position = pose_position
            skinning_changed = True

    for obj in meshes:
        exact_cache_action = shape_key_actions.get(obj.name, "")
        uses_exact_cache = bool(exact_cache_action and getattr(obj.data, "shape_keys", None))
        can_control_modifier = _armature_modifier_can_be_display_controlled(obj)

        if obj.get("gr2_orphan_mesh", False):
            if can_control_modifier:
                skinning_changed = _set_target_armature_modifier_state(
                    obj,
                    armature,
                    False,
                    False,
                ) or skinning_changed
            continue

        uses_runtime_exact_mesh_cache = (
            uses_runtime_exact
            and show_deform
            and not bool(obj.get("gr2_recovered_model_mesh", False))
            and not bool(obj.get("gr2_runtime_exact_native_armature", False))
        )
        if uses_runtime_exact_mesh_cache:
            if can_control_modifier:
                skinning_changed = _set_target_armature_modifier_state(
                    obj,
                    armature,
                    False,
                    False,
                ) or skinning_changed
            obj["gr2_disabled_armature_modifier_for_runtime_exact"] = True
            continue

        if uses_exact_cache and show_deform:
            skinning_changed = _set_gr2_shape_key_action(obj, exact_cache_action) or skinning_changed
            if can_control_modifier:
                skinning_changed = _set_target_armature_modifier_state(
                    obj,
                    armature,
                    False,
                    False,
                ) or skinning_changed
            obj["gr2_disabled_armature_modifier_for_exact_cache"] = True
            obj["gr2_exact_mesh_cache"] = True
            obj["gr2_exact_mesh_cache_action"] = action.name
            continue

        if uses_exact_cache and not show_deform:
            skinning_changed = _set_gr2_shape_key_action(obj, "") or skinning_changed
            skinning_changed = _clear_gr2_cache_shape_values(obj) or skinning_changed

        if can_control_modifier:
            skinning_changed = _set_target_armature_modifier_state(
                obj,
                armature,
                True,
                True,
            ) or skinning_changed
        if obj.get("gr2_disabled_armature_modifier_for_runtime_exact", False):
            try:
                del obj["gr2_disabled_armature_modifier_for_runtime_exact"]
            except Exception:
                pass
    if skinning_changed:
        context.view_layer.update()
        context.scene.frame_set(context.scene.frame_current)

    show_normals = bool(getattr(armature, "gr2_show_normals", False))
    for space in _gr2_view3d_spaces(context):
        overlay = getattr(space, "overlay", None)
        if not overlay:
            continue
        overlay.show_overlays = True
        if show_normals and hasattr(overlay, "normals_length"):
            overlay.normals_length = max(float(overlay.normals_length), 0.15)
    _set_overlay_flag(
        context,
        ("show_face_normals", "show_vertex_normals", "show_split_normals"),
        show_normals,
    )
    _update_gr2_normals_helper(context, armature, meshes, show_normals)

    show_bbox = bool(getattr(armature, "gr2_show_bbox", False))
    _update_gr2_bbox_helper(context, armature, meshes, show_bbox)

    show_grid = bool(getattr(armature, "gr2_show_grid", True))
    _set_overlay_flag(context, ("show_floor",), show_grid)

    show_axes = bool(getattr(armature, "gr2_show_axes", True))
    _set_overlay_flag(context, ("show_axis_x", "show_axis_y", "show_axis_z"), show_axes)


def _update_gr2_display_flags(self, context):
    _apply_gr2_display_flags(self, context)


def _material_texture_images(material):
    images = []
    if not material or not material.use_nodes or not material.node_tree:
        return images
    seen = set()
    for node in material.node_tree.nodes:
        if node.type != 'TEX_IMAGE':
            continue
        image = getattr(node, "image", None)
        if image and image.name not in seen:
            images.append(image)
            seen.add(image.name)
    return images


def _safe_int_value(value, default=0):
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _record_mesh_indices(record):
    indices = []
    seen = set()
    raw_indices = record.get("mesh_indices", []) if record else []
    if not raw_indices and record:
        raw_indices = str(record.get("mesh_indices_text", "") or "").replace(";", ",").split(",")
    for value in raw_indices or []:
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if index >= 0 and index not in seen:
            indices.append(index)
            seen.add(index)
    return indices


def _record_texture_indices(record):
    indices = []
    seen = set()
    raw_indices = record.get("texture_indices", []) if record else []
    if not raw_indices and record:
        raw_indices = str(record.get("texture_indices_text", "") or "").replace(";", ",").split(",")
    if not raw_indices and record:
        raw_indices = record.get("texture_indices", [])
    for value in raw_indices or []:
        try:
            index = int(value)
        except (TypeError, ValueError):
            continue
        if index >= 0 and index not in seen:
            indices.append(index)
            seen.add(index)
    return indices


def _format_asset_indices(indices):
    values = [int(index) for index in indices if int(index) >= 0]
    if not values:
        return ""
    return ",".join(str(index) for index in values)


def _format_asset_names(names):
    values = [str(name) for name in names if str(name)]
    if not values:
        return ""
    return ", ".join(values)


def _root_submodel_record(context, armature, metadata, source_path):
    meshes = _gr2_mesh_objects(context, armature)
    mesh_indices = sorted({
        _safe_int_value(obj.get("gr2_mesh_index", -1), -1)
        for obj in meshes
        if _safe_int_value(obj.get("gr2_mesh_index", -1), -1) >= 0
    })
    mesh_names = [obj.name for obj in meshes]
    counters = metadata.get("counters", {}) if isinstance(metadata, dict) else {}
    material_bindings = sum(
        _safe_int_value(obj.get("gr2_material_binding_count", len(obj.material_slots)), len(obj.material_slots))
        for obj in meshes
    )
    tri_groups = sum(_safe_int_value(obj.get("gr2_triangle_group_count", 0), 0) for obj in meshes)
    mesh_binding_bones = sum(_safe_int_value(obj.get("gr2_mesh_binding_bone_count", 0), 0) for obj in meshes)
    return {
        "model_index": -1,
        "display_name": "Root model",
        "model_name": "Root model",
        "path": source_path,
        "skeleton_index": -1,
        "skeleton_name": armature.data.name if armature and armature.data else "",
        "skeleton_lod_range": "",
        "scene_lod": "",
        "mesh_count": len(meshes) or _safe_int_value(counters.get("meshes", 0), 0),
        "mesh_indices": mesh_indices,
        "mesh_indices_text": _format_asset_indices(mesh_indices),
        "mesh_names_text": _format_asset_names(mesh_names),
        "material_count": 0,
        "material_indices_text": "",
        "material_names_text": "",
        "texture_count": 0,
        "texture_indices_text": "",
        "texture_names_text": "",
        "bone_count": len(armature.data.bones) if armature and armature.data else _safe_int_value(counters.get("bones", 0), 0),
        "vertex_count": sum(len(obj.data.vertices) for obj in meshes if obj.data) or _safe_int_value(counters.get("vertices", 0), 0),
        "index_count": _safe_int_value(counters.get("indices", 0), 0),
        "polygon_count": sum(len(obj.data.polygons) for obj in meshes if obj.data) or _safe_int_value(counters.get("polygons", 0), 0),
        "material_binding_count": material_bindings or _safe_int_value(counters.get("material_bindings", 0), 0),
        "tri_group_count": tri_groups or _safe_int_value(counters.get("tri_groups", 0), 0),
        "mesh_binding_bone_count": mesh_binding_bones or _safe_int_value(counters.get("mesh_binding_bones", 0), 0),
    }


def _submodel_record_from_metadata(record, model_index, source_path, display_name=None):
    mesh_indices = _record_mesh_indices(record)
    return {
        "model_index": model_index,
        "display_name": display_name or record.get("display_name", "") or record.get("model_name", "") or f"Model_{model_index}",
        "model_name": record.get("model_name", "") or f"Model_{model_index}",
        "path": record.get("path", "") or source_path,
        "skeleton_index": _safe_int_value(record.get("skeleton_index", -1), -1),
        "skeleton_name": record.get("skeleton_name", ""),
        "skeleton_lod_range": record.get("skeleton_lod_range", ""),
        "scene_lod": record.get("scene_lod", ""),
        "mesh_count": _safe_int_value(record.get("mesh_count", 0)),
        "mesh_indices": mesh_indices,
        "mesh_indices_text": record.get("mesh_indices_text", "") or _format_asset_indices(mesh_indices),
        "mesh_names_text": record.get("mesh_names_text", ""),
        "material_count": _safe_int_value(record.get("material_count", 0)),
        "material_indices_text": record.get("material_indices_text", ""),
        "material_names_text": record.get("material_names_text", ""),
        "texture_count": _safe_int_value(record.get("texture_count", 0)),
        "texture_indices_text": record.get("texture_indices_text", ""),
        "texture_names_text": record.get("texture_names_text", ""),
        "bone_count": _safe_int_value(record.get("bone_count", 0)),
        "vertex_count": _safe_int_value(record.get("vertex_count", 0)),
        "index_count": _safe_int_value(record.get("index_count", 0)),
        "polygon_count": _safe_int_value(record.get("polygon_count", 0)),
        "material_binding_count": _safe_int_value(record.get("material_binding_count", 0)),
        "tri_group_count": _safe_int_value(record.get("tri_group_count", 0)),
        "mesh_binding_bone_count": _safe_int_value(record.get("mesh_binding_bone_count", 0)),
    }


def _gr2_submodel_records(context, armature):
    if not armature:
        return []
    metadata = gr2_metadata.metadata_from_armature(context, armature)
    source_path = metadata.get("path", "") or armature.get("gr2_source_path", "")
    metadata_records = []

    for record in metadata.get("submodels", []) or []:
        model_index = _safe_int_value(record.get("model_index", len(metadata_records)), len(metadata_records))
        metadata_records.append(_submodel_record_from_metadata(record, model_index, source_path))

    root_model_index = _safe_int_value(armature.get("gr2_model_index", -1), -1)
    root_model_name = str(armature.get("gr2_model_name", "") or armature.name)
    root_record = None
    if root_model_index >= 0:
        root_record = next(
            (record for record in metadata_records if _safe_int_value(record.get("model_index", -1), -1) == root_model_index),
            None,
        )
    if root_record is None and root_model_name:
        root_record = next(
            (record for record in metadata_records if str(record.get("model_name", "")) == root_model_name),
            None,
        )

    if root_record:
        root_alias = dict(root_record)
        root_alias["display_name"] = "Root model"
    else:
        root_alias = _root_submodel_record(context, armature, metadata, source_path)
        root_model_index = _safe_int_value(root_alias.get("model_index", -1), -1)

    records = [root_alias]
    for record in sorted(metadata_records, key=lambda item: item["model_index"]):
        if root_model_index >= 0 and _safe_int_value(record.get("model_index", -1), -1) == root_model_index:
            continue
        records.append(record)
    return records


def _submodel_filter_from_selection(armature, submodel_records):
    if not submodel_records:
        return {
            "model_index": -1,
            "mesh_indices": set(),
            "display_name": "Root model",
        }

    selected_model_index = _safe_int_value(armature.get("gr2_asset_selected_model_index", -1), -1)
    if hasattr(armature, "gr2_submodel_items") and armature.gr2_submodel_items:
        index = max(0, min(armature.gr2_submodel_index, len(armature.gr2_submodel_items) - 1))
        selected_model_index = _safe_int_value(armature.gr2_submodel_items[index].model_index, -1)

    record = next(
        (item for item in submodel_records if _safe_int_value(item.get("model_index", -1), -1) == selected_model_index),
        None,
    )
    if record is None:
        record = next((item for item in submodel_records if _safe_int_value(item.get("model_index", -1), -1) < 0), submodel_records[0])
        selected_model_index = _safe_int_value(record.get("model_index", -1), -1)

    return {
        "model_index": selected_model_index,
        "mesh_indices": set(_record_mesh_indices(record)),
        "display_name": record.get("display_name", "") or record.get("model_name", "") or "Root model",
    }


def _submodel_filter_from_record(record):
    if not record:
        return {
            "model_index": -1,
            "mesh_indices": set(),
            "display_name": "Root model",
        }
    return {
        "model_index": _safe_int_value(record.get("model_index", -1), -1),
        "mesh_indices": set(_record_mesh_indices(record)),
        "display_name": record.get("display_name", "") or record.get("model_name", "") or "Root model",
    }


def _mesh_matches_submodel_filter(obj, submodel_filter):
    model_index = _safe_int_value(submodel_filter.get("model_index", -1), -1)
    if model_index < 0:
        return True
    mesh_indices = submodel_filter.get("mesh_indices", set()) or set()
    object_mesh_index = _safe_int_value(obj.get("gr2_mesh_index", -1), -1)
    if mesh_indices:
        return object_mesh_index in mesh_indices
    object_model_index = _safe_int_value(obj.get("gr2_model_index", -9999), -9999)
    if object_model_index == model_index:
        return True
    return False


def _gr2_mesh_objects_for_submodel(context, armature, submodel_filter):
    candidates = (
        _gr2_source_mesh_objects(context, armature)
        if _safe_int_value(submodel_filter.get("model_index", -1), -1) >= 0
        else _gr2_mesh_objects(context, armature)
    )
    return [
        obj for obj in candidates
        if _mesh_matches_submodel_filter(obj, submodel_filter)
    ]


def _gr2_mesh_records(context, armature, mesh_objects=None):
    records = []
    for obj in mesh_objects if mesh_objects is not None else _gr2_mesh_objects(context, armature):
        path = obj.get("gr2_attachment_path", "") or obj.get("gr2_source_path", "")
        records.append({
            "mesh_index": _safe_int_value(obj.get("gr2_mesh_index", -1), -1),
            "object_name": obj.name,
            "display_name": obj.name,
            "path": path,
            "vertex_count": len(obj.data.vertices) if obj.data else 0,
            "polygon_count": len(obj.data.polygons) if obj.data else 0,
            "material_count": len(obj.material_slots),
        })
    return records


def _gr2_material_records(context, armature, mesh_objects=None):
    material_map = {}
    for obj in mesh_objects if mesh_objects is not None else _gr2_mesh_objects(context, armature):
        for slot in obj.material_slots:
            material = slot.material
            if not material:
                continue
            root_imported = bool(
                material.get("gr2_root_imported_material", False)
                or material.get("gr2_root_imported_asset", False)
            )
            material_name = material.name
            display_name = material.name
            logical_name = str(material.get("gr2_material_name", "") or "")
            if root_imported and logical_name and logical_name.lower() != material.name.lower():
                display_name = f"{logical_name} -> {material.name}"
            entry = material_map.setdefault(material.name, {
                "material_name": material_name,
                "display_name": display_name,
                "material_indices": set(),
                "object_names": set(),
                "texture_names": set(),
                "root_imported": root_imported,
            })
            material_index = _safe_int_value(material.get("gr2_material_index", -1), -1)
            if material_index < 0:
                material_index = _asset_index_from_lookup(armature, "materials", material.name)
            if material_index >= 0:
                entry["material_indices"].add(material_index)
            entry["object_names"].add(obj.name)
            for image in _material_texture_images(material):
                entry["texture_names"].add(image.name)

    records = []
    for entry in material_map.values():
        records.append({
            "material_index": min(entry["material_indices"]) if entry["material_indices"] else -1,
            "material_name": entry["material_name"],
            "display_name": entry["display_name"],
            "material_indices": sorted(entry["material_indices"]),
            "object_count": len(entry["object_names"]),
            "texture_count": len(entry["texture_names"]),
            "root_imported": bool(entry.get("root_imported", False)),
        })
    records.sort(key=lambda item: item["display_name"].lower())
    for index, record in enumerate(records):
        if int(record["material_index"]) < 0:
            record["material_index"] = index
            record["material_indices"] = [index]
    return records


def _gr2_source_material_records(armature):
    source_path = armature.get("gr2_source_path", "") if armature else ""
    material_lookup = _gr2_asset_index_lookups(source_path).get("materials", {})
    if not material_lookup:
        return []

    records = {}
    for material in bpy.data.materials:
        if not material:
            continue
        if material.name.startswith("__GR2Baseline_") or material.get("gr2_asset_kind", "") == "MATERIAL_BACKUP":
            continue
        material_source_path = material.get("gr2_source_path", "")
        if not material_source_path or (source_path and not _same_path(material_source_path, source_path)):
            continue
        material_index = _safe_int_value(material.get("gr2_material_index", -1), -1)
        if material_index < 0:
            material_index = _asset_index_from_lookup(armature, "materials", material.name)
        if material_index < 0:
            continue
        if material.name in records:
            continue
        texture_names = {image.name for image in _material_texture_images(material)}
        root_imported = bool(
            material.get("gr2_root_imported_material", False)
            or material.get("gr2_root_imported_asset", False)
        )
        display_name = material.name
        logical_name = str(material.get("gr2_material_name", "") or "")
        if root_imported and logical_name and logical_name.lower() != material.name.lower():
            display_name = f"{logical_name} -> {material.name}"
        records[material.name] = {
            "material_index": material_index,
            "material_name": material.name,
            "display_name": display_name,
            "material_indices": [material_index],
            "object_count": 0,
            "texture_count": len(texture_names),
            "root_imported": root_imported,
        }
    return sorted(records.values(), key=lambda item: (int(item["material_index"]), item["display_name"].lower()))


def _material_record_merge_key(record):
    if bool(record.get("root_imported", False)):
        return f"imported:{str(record.get('material_name', '')).lower()}"
    indices = [
        int(index)
        for index in record.get("material_indices", [])
        if int(index) >= 0
    ]
    if not indices and int(record.get("material_index", -1)) >= 0:
        indices = [int(record.get("material_index", -1))]
    if indices:
        return f"index:{min(indices)}"
    return f"name:{str(record.get('material_name', '')).lower()}"


def _merge_material_records(primary_records, extra_records):
    merged = {_material_record_merge_key(record): dict(record) for record in primary_records}
    for extra in extra_records:
        key = _material_record_merge_key(extra)
        existing = merged.get(key)
        if existing:
            existing_indices = set(existing.get("material_indices", []))
            existing_indices.update(extra.get("material_indices", []))
            existing["material_indices"] = sorted(index for index in existing_indices if int(index) >= 0)
            existing["material_index"] = (
                min(existing["material_indices"])
                if existing["material_indices"]
                else int(existing.get("material_index", -1))
            )
            existing["object_count"] = max(int(existing.get("object_count", 0)), int(extra.get("object_count", 0)))
            existing["texture_count"] = max(int(existing.get("texture_count", 0)), int(extra.get("texture_count", 0)))
            continue
        merged[key] = dict(extra)
    return sorted(merged.values(), key=lambda item: (int(item.get("material_index", -1)), item["display_name"].lower()))


def _gr2_texture_filepath(image):
    if not image:
        return ""
    return (
        image.get("gr2_imported_texture_path", "")
        or getattr(image, "filepath", "")
        or getattr(image, "filepath_raw", "")
        or ""
    )


def _gr2_texture_display_name(image):
    if not image:
        return ""
    logical_name = str(image.get("gr2_texture_name", "") or image.name or "")
    imported_path = str(image.get("gr2_imported_texture_path", "") or "")
    if imported_path:
        imported_name = imported_path.replace("\\", "/").rsplit("/", 1)[-1]
        logical_leaf = logical_name.replace("\\", "/").rsplit("/", 1)[-1]
        if imported_name and imported_name.lower() != logical_leaf.lower():
            return f"{logical_name} -> {imported_name}"
    return logical_name or image.name


def _gr2_texture_records(context, armature, mesh_objects=None):
    texture_map = {}
    for obj in mesh_objects if mesh_objects is not None else _gr2_mesh_objects(context, armature):
        for slot in obj.material_slots:
            material = slot.material
            if not material:
                continue
            for image in _material_texture_images(material):
                entry = texture_map.setdefault(image.name, {
                    "image_name": image.name,
                    "display_name": _gr2_texture_display_name(image),
                    "texture_indices": set(),
                    "filepath": _gr2_texture_filepath(image),
                    "material_names": set(),
                    "width": int(image.size[0]) if image.size else 0,
                    "height": int(image.size[1]) if image.size else 0,
                    "packed": bool(image.packed_file),
                })
                texture_index = _safe_int_value(image.get("gr2_texture_index", -1), -1)
                if texture_index < 0:
                    texture_index = _asset_index_from_lookup(armature, "textures", image.name)
                if texture_index >= 0:
                    entry["texture_indices"].add(texture_index)
                entry["material_names"].add(material.name)

    records = []
    for entry in texture_map.values():
        width = int(entry["width"])
        height = int(entry["height"])
        size_text = f"{width}x{height}" if width > 0 and height > 0 else ""
        records.append({
            "texture_index": min(entry["texture_indices"]) if entry["texture_indices"] else -1,
            "image_name": entry["image_name"],
            "display_name": entry["display_name"],
            "texture_indices": sorted(entry["texture_indices"]),
            "filepath": entry["filepath"],
            "material_count": len(entry["material_names"]),
            "size_text": size_text,
            "packed": bool(entry["packed"]),
        })
    records.sort(key=lambda item: item["display_name"].lower())
    for index, record in enumerate(records):
        if int(record["texture_index"]) < 0:
            record["texture_index"] = index
            record["texture_indices"] = [index]
    return records


def _gr2_source_texture_records(armature):
    source_path = armature.get("gr2_source_path", "") if armature else ""
    texture_lookup = _gr2_asset_index_lookups(source_path).get("textures", {})
    if not texture_lookup:
        return []

    records = {}
    for image in bpy.data.images:
        if not image:
            continue
        image_source_path = image.get("gr2_source_path", "")
        if image_source_path and source_path and not _same_path(image_source_path, source_path):
            continue
        texture_index = _safe_int_value(image.get("gr2_texture_index", -1), -1)
        if texture_index < 0:
            texture_index = _asset_index_from_lookup(armature, "textures", image.name)
        if texture_index < 0:
            continue
        if image.name in records:
            continue
        records[image.name] = {
            "texture_index": texture_index,
            "image_name": image.name,
            "display_name": _gr2_texture_display_name(image),
            "texture_indices": [texture_index],
            "filepath": _gr2_texture_filepath(image),
            "model_index": _safe_int_value(image.get("gr2_model_index", -1), -1),
            "root_imported": bool(image.get("gr2_root_imported_texture", False)),
            "material_count": 0,
            "size_text": (
                f"{int(image.size[0])}x{int(image.size[1])}"
                if image.size and int(image.size[0]) > 0 and int(image.size[1]) > 0
                else ""
            ),
            "packed": bool(image.packed_file),
        }
    return sorted(records.values(), key=lambda item: (int(item["texture_index"]), item["display_name"].lower()))


def _merge_texture_records(primary_records, extra_records):
    merged = {record["image_name"]: dict(record) for record in primary_records}
    for extra in extra_records:
        existing = merged.get(extra["image_name"])
        if existing:
            existing_indices = set(existing.get("texture_indices", []))
            existing_indices.update(extra.get("texture_indices", []))
            existing["texture_indices"] = sorted(index for index in existing_indices if int(index) >= 0)
            existing["texture_index"] = min(existing["texture_indices"]) if existing["texture_indices"] else int(existing.get("texture_index", -1))
            if extra.get("filepath") and not existing.get("filepath"):
                existing["filepath"] = extra["filepath"]
            if extra.get("display_name") and extra.get("display_name") != extra.get("image_name"):
                existing["display_name"] = extra["display_name"]
            continue
        merged[extra["image_name"]] = dict(extra)
    return sorted(merged.values(), key=lambda item: (int(item.get("texture_index", -1)), item["display_name"].lower()))


def _filter_source_texture_records(armature, texture_indices, model_index=-1):
    wanted = {int(index) for index in texture_indices if int(index) >= 0}
    model_index = _safe_int_value(model_index, -1)
    if not wanted and model_index < 0:
        return []
    records = []
    for record in _gr2_source_texture_records(armature):
        if bool(record.get("root_imported", False)):
            record_model_index = _safe_int_value(record.get("model_index", -1), -1)
            if model_index < 0 or record_model_index == model_index:
                records.append(record)
                continue
        indices = {
            int(index)
            for index in (record.get("texture_indices", []) or [record.get("texture_index", -1)])
            if int(index) >= 0
        }
        if wanted and indices & wanted:
            records.append(record)
    return records


def _enrich_submodel_records_with_asset_lists(context, armature, submodel_records):
    enriched = []
    for record in submodel_records:
        enriched_record = dict(record)
        mesh_objects = _gr2_mesh_objects_for_submodel(context, armature, _submodel_filter_from_record(record))
        material_records = _gr2_material_records(context, armature, mesh_objects=mesh_objects)
        texture_records = _gr2_texture_records(context, armature, mesh_objects=mesh_objects)
        if str(record.get("display_name", "")) == "Root model":
            material_records = _merge_material_records(material_records, _gr2_source_material_records(armature))
            texture_records = _merge_texture_records(texture_records, _gr2_source_texture_records(armature))
        else:
            texture_records = _merge_texture_records(
                texture_records,
                _filter_source_texture_records(
                    armature,
                    _record_texture_indices(record),
                    model_index=_safe_int_value(record.get("model_index", -1), -1),
                ),
            )
        material_indices = sorted({
            int(index)
            for material_record in material_records
            for index in material_record.get("material_indices", [])
            if int(index) >= 0
        })
        texture_indices = sorted({
            int(index)
            for texture_record in texture_records
            for index in texture_record.get("texture_indices", [])
            if int(index) >= 0
        })
        enriched_record.update({
            "material_count": len(material_records),
            "material_indices_text": _format_asset_indices(material_indices),
            "material_names_text": _format_asset_names(record["display_name"] for record in material_records),
            "texture_count": len(texture_records),
            "texture_indices_text": _format_asset_indices(texture_indices),
            "texture_names_text": _format_asset_names(record["display_name"] for record in texture_records),
        })
        enriched.append(enriched_record)
    return enriched


def _gr2_asset_record_bundle(context, armature):
    submodel_records = _gr2_submodel_records(context, armature)
    submodel_records = _enrich_submodel_records_with_asset_lists(context, armature, submodel_records)
    submodel_filter = _submodel_filter_from_selection(armature, submodel_records)
    mesh_objects = _gr2_mesh_objects_for_submodel(context, armature, submodel_filter)
    mesh_records = _gr2_mesh_records(context, armature, mesh_objects=mesh_objects)
    material_records = _gr2_material_records(context, armature, mesh_objects=mesh_objects)
    texture_records = _gr2_texture_records(context, armature, mesh_objects=mesh_objects)
    if str(submodel_filter["display_name"]) == "Root model":
        material_records = _merge_material_records(material_records, _gr2_source_material_records(armature))
        texture_records = _merge_texture_records(texture_records, _gr2_source_texture_records(armature))
    else:
        selected_record = next(
            (
                record for record in submodel_records
                if _safe_int_value(record.get("model_index", -1), -1) == int(submodel_filter["model_index"])
            ),
            None,
        )
        if selected_record:
            texture_records = _merge_texture_records(
                texture_records,
                _filter_source_texture_records(
                    armature,
                    _record_texture_indices(selected_record),
                    model_index=int(submodel_filter["model_index"]),
                ),
            )
    return {
        "version": _ASSET_UI_SCHEMA_VERSION,
        "selected_model_index": int(submodel_filter["model_index"]),
        "selected_model_name": submodel_filter["display_name"],
        "submodels": submodel_records,
        "meshes": mesh_records,
        "materials": material_records,
        "textures": texture_records,
    }


def _gr2_asset_ui_signature(context, armature):
    if not armature:
        return ""
    return json.dumps(_gr2_asset_record_bundle(context, armature), sort_keys=True)


def _sync_asset_ui(context, armature):
    if (
        not context
        or not armature
        or armature.type != 'ARMATURE'
        or not hasattr(armature, "gr2_submodel_items")
        or not hasattr(armature, "gr2_mesh_items")
        or not hasattr(armature, "gr2_material_items")
        or not hasattr(armature, "gr2_texture_items")
    ):
        return

    bundle = _gr2_asset_record_bundle(context, armature)
    submodel_records = bundle["submodels"]
    mesh_records = bundle["meshes"]
    material_records = bundle["materials"]
    texture_records = bundle["textures"]
    selected_model_index = int(bundle["selected_model_index"])
    previous_model_index = _safe_int_value(armature.get("gr2_asset_selected_model_index", -9999), -9999)
    signature = json.dumps(bundle, sort_keys=True)

    if armature.get("gr2_asset_ui_signature", "") != signature:
        _SYNCING_ASSET_UI.add(armature.name)
        try:
            armature.gr2_submodel_items.clear()
            for record in submodel_records:
                item = armature.gr2_submodel_items.add()
                item.model_index = int(record["model_index"])
                item.display_name = record["display_name"]
                item.model_name = record["model_name"]
                item.path = record["path"]
                item.skeleton_index = int(record["skeleton_index"])
                item.skeleton_name = record["skeleton_name"]
                item.skeleton_lod_range = record["skeleton_lod_range"]
                item.scene_lod = record["scene_lod"]
                item.mesh_count = int(record["mesh_count"])
                item.mesh_indices_text = record["mesh_indices_text"]
                item.mesh_names_text = record["mesh_names_text"]
                item.material_count = int(record["material_count"])
                item.material_indices_text = record["material_indices_text"]
                item.material_names_text = record["material_names_text"]
                item.texture_count = int(record["texture_count"])
                item.texture_indices_text = record["texture_indices_text"]
                item.texture_names_text = record["texture_names_text"]
                item.bone_count = int(record["bone_count"])
                item.vertex_count = int(record["vertex_count"])
                item.index_count = int(record["index_count"])
                item.polygon_count = int(record["polygon_count"])
                item.material_binding_count = int(record["material_binding_count"])
                item.tri_group_count = int(record["tri_group_count"])
                item.mesh_binding_bone_count = int(record["mesh_binding_bone_count"])

            armature.gr2_mesh_items.clear()
            for record in mesh_records:
                item = armature.gr2_mesh_items.add()
                item.mesh_index = int(record.get("mesh_index", -1))
                item.object_name = record["object_name"]
                item.display_name = record["display_name"]
                item.path = record["path"]
                item.vertex_count = int(record["vertex_count"])
                item.polygon_count = int(record["polygon_count"])
                item.material_count = int(record["material_count"])

            armature.gr2_material_items.clear()
            for record in material_records:
                item = armature.gr2_material_items.add()
                item.material_index = int(record["material_index"])
                item.material_name = record["material_name"]
                item.display_name = record["display_name"]
                item.object_count = int(record["object_count"])
                item.texture_count = int(record["texture_count"])

            armature.gr2_texture_items.clear()
            for record in texture_records:
                item = armature.gr2_texture_items.add()
                item.texture_index = int(record["texture_index"])
                item.image_name = record["image_name"]
                item.display_name = record["display_name"]
                item.filepath = record["filepath"]
                item.material_count = int(record["material_count"])
                item.size_text = record["size_text"]
                item.packed = bool(record["packed"])

            if selected_model_index != previous_model_index:
                armature.gr2_mesh_index = 0
                armature.gr2_material_index = 0
                armature.gr2_texture_index = 0
            armature["gr2_asset_selected_model_index"] = selected_model_index
            armature["gr2_asset_selected_model_name"] = str(bundle["selected_model_name"])
            armature["gr2_asset_ui_signature"] = signature
        finally:
            _SYNCING_ASSET_UI.discard(armature.name)

    _SYNCING_ASSET_UI.add(armature.name)
    try:
        if armature.gr2_submodel_items:
            armature.gr2_submodel_index = max(0, min(armature.gr2_submodel_index, len(armature.gr2_submodel_items) - 1))
        else:
            armature.gr2_submodel_index = 0
        if armature.gr2_mesh_items:
            armature.gr2_mesh_index = max(0, min(armature.gr2_mesh_index, len(armature.gr2_mesh_items) - 1))
        else:
            armature.gr2_mesh_index = 0
        if armature.gr2_material_items:
            armature.gr2_material_index = max(0, min(armature.gr2_material_index, len(armature.gr2_material_items) - 1))
        else:
            armature.gr2_material_index = 0
        if armature.gr2_texture_items:
            armature.gr2_texture_index = max(0, min(armature.gr2_texture_index, len(armature.gr2_texture_items) - 1))
        else:
            armature.gr2_texture_index = 0
    finally:
        _SYNCING_ASSET_UI.discard(armature.name)


def _update_gr2_submodel_filter(self, context):
    if not context or not self or self.type != 'ARMATURE':
        return
    if self.name in _SYNCING_ASSET_UI:
        return
    self["gr2_asset_ui_signature"] = ""
    _sync_asset_ui(context, self)


def _queue_asset_ui_sync(armature):
    if not armature or armature.type != 'ARMATURE':
        return
    armature_name = armature.name
    if armature_name in _PENDING_ASSET_UI_SYNC:
        return
    _PENDING_ASSET_UI_SYNC.add(armature_name)

    def run_sync():
        try:
            obj = bpy.data.objects.get(armature_name)
            if obj:
                _sync_asset_ui(bpy.context, obj)
        except Exception as exc:
            print(f"BlenderGR2rs: asset UI sync failed: {exc}")
            traceback.print_exc()
        finally:
            _PENDING_ASSET_UI_SYNC.discard(armature_name)
        return None

    bpy.app.timers.register(run_sync, first_interval=0.01)


def _sync_asset_ui_after_scene_change(context, armature):
    if not armature or armature.type != 'ARMATURE':
        return
    armature["gr2_asset_ui_signature"] = ""
    if (
        hasattr(armature, "gr2_submodel_items")
        and hasattr(armature, "gr2_mesh_items")
        and hasattr(armature, "gr2_material_items")
        and hasattr(armature, "gr2_texture_items")
    ):
        _sync_asset_ui(context, armature)
    _apply_gr2_display_flags(armature, context)


def _context_scene(context=None):
    try:
        scene = getattr(context, "scene", None)
    except Exception:
        scene = None
    if scene:
        return scene
    try:
        return bpy.context.scene
    except Exception:
        return None


def _gr2_armatures_for_display_sync(context=None):
    scene = _context_scene(context)
    objects = scene.objects if scene else bpy.data.objects
    return [
        obj for obj in objects
        if obj.type == 'ARMATURE' and (
            obj.get("gr2_source_path", "")
            or obj.get("gr2_active_animation", "")
            or obj.get("gr2_animation_playlist", "")
        )
    ]


def _sync_gr2_display_flags_for_scene(context=None):
    context = context or bpy.context
    for armature in _gr2_armatures_for_display_sync(context):
        _apply_gr2_display_flags(armature, context)


def _queue_gr2_display_sync(context=None):
    scene = _context_scene(context)
    sync_key = scene.name if scene else "__all__"
    if sync_key in _PENDING_DISPLAY_SYNC:
        return
    _PENDING_DISPLAY_SYNC.add(sync_key)

    def run_sync():
        try:
            scene_ref = bpy.data.scenes.get(sync_key) if sync_key != "__all__" else None
            if scene_ref:
                with bpy.context.temp_override(scene=scene_ref):
                    _sync_gr2_display_flags_for_scene(bpy.context)
            else:
                _sync_gr2_display_flags_for_scene(bpy.context)
        except Exception as exc:
            print(f"BlenderGR2rs: display sync failed: {exc}")
            traceback.print_exc()
        finally:
            _PENDING_DISPLAY_SYNC.discard(sync_key)
        return None

    bpy.app.timers.register(run_sync, first_interval=0.01)


def _action_float_value(action, key, default=0.0):
    try:
        return float(action.get(key, default) or default)
    except Exception:
        return float(default)


def _gr2_action_matches_armature(armature, action):
    if not armature or not action:
        return False
    if not action.get("gr2_animation_path", "") and not action.get("gr2_model_path", ""):
        return False

    armature_model_index = _safe_int_value(armature.get("gr2_model_index", -1), -1)
    action_model_index = _safe_int_value(action.get("gr2_model_index", -9999), -9999)
    if armature_model_index >= 0 and action_model_index == armature_model_index:
        armature_path = armature.get("gr2_source_path", "")
        action_path = action.get("gr2_model_path", "") or action.get("gr2_animation_path", "")
        return not armature_path or not action_path or _same_path(armature_path, action_path)

    return bool(action.name.startswith(f"{armature.name} - "))


def _playlist_entry_from_action(action):
    frame_start = _safe_int_value(action.get("gr2_frame_start", 0), 0)
    frame_end = _safe_int_value(action.get("gr2_frame_end", 0), 0)
    if frame_start <= 0 or frame_end < frame_start:
        start, end = action.frame_range
        frame_start = int(round(start))
        frame_end = int(round(end))
    return {
        "action": action.name,
        "path": action.get("gr2_animation_path", ""),
        "model_path": action.get("gr2_model_path", ""),
        "duration": _action_float_value(action, "gr2_duration", 0.0),
        "fps": _safe_int_value(action.get("gr2_fps", 0), 0),
        "source_fps": _action_float_value(action, "gr2_source_fps", 0.0),
        "update_fps": _safe_int_value(action.get("gr2_update_fps", 0), 0),
        "oversampling": _action_float_value(action, "gr2_oversampling", 1.0),
        "frame_start": frame_start,
        "frame_end": max(frame_start, frame_end),
        "exact_cache": bool(
            action.get("gr2_exact_mesh_cache", False)
            or action.get("gr2_runtime_exact_playback", False)
        ),
    }


def _restore_missing_playlist_from_actions(armature):
    if not armature or gr2_importer._armature_playlist(armature):
        return 0

    entries = [
        _playlist_entry_from_action(action)
        for action in bpy.data.actions
        if _gr2_action_matches_armature(armature, action)
    ]
    if not entries:
        return 0

    entries.sort(key=lambda entry: (entry.get("path", ""), entry.get("action", "")))
    armature["gr2_animation_playlist"] = json.dumps(entries, sort_keys=True)
    active_action = ""
    if armature.animation_data and armature.animation_data.action:
        active_action = armature.animation_data.action.name
    if active_action not in {entry.get("action", "") for entry in entries}:
        active_action = entries[0].get("action", "")
    armature["gr2_active_animation"] = active_action
    return len(entries)


def _sync_gr2_state_after_addon_reload(context=None):
    context = context or bpy.context
    scene = _context_scene(context)
    if not scene:
        return {"armatures": 0, "restored_playlist_items": 0}

    restored_playlist_items = 0
    synced_armatures = 0
    for armature in _gr2_armatures_for_display_sync(context):
        synced_armatures += 1
        restored_playlist_items += _restore_missing_playlist_from_actions(armature)

        action = _action_for_motion(armature)
        if not action:
            active_name = armature.get("gr2_active_animation", "")
            action = bpy.data.actions.get(active_name) if active_name else None
        if action:
            armature.animation_data_create()
            armature.animation_data.action = action
            armature["gr2_active_animation"] = action.name
            source_fps = _motion_base_fps(action, scene)
            if hasattr(armature, "gr2_motion_fps") and int(getattr(armature, "gr2_motion_fps", 0) or 0) <= 0:
                armature.gr2_motion_fps = source_fps
            armature["gr2_motion_source_fps"] = source_fps
            armature["gr2_motion_preview_fps"] = int(getattr(armature, "gr2_motion_fps", 0) or source_fps)

        if hasattr(armature, "gr2_playlist_items"):
            armature["gr2_playlist_ui_signature"] = ""
            _sync_playlist_ui(armature, select_action=action.name if action else armature.get("gr2_active_animation", ""))
        if (
            hasattr(armature, "gr2_submodel_items")
            and hasattr(armature, "gr2_mesh_items")
            and hasattr(armature, "gr2_material_items")
            and hasattr(armature, "gr2_texture_items")
        ):
            armature["gr2_asset_ui_signature"] = ""
            _sync_asset_ui(context, armature)
        if hasattr(armature, "gr2_attachment_items"):
            armature["gr2_attachment_ui_signature"] = ""
            _sync_attachment_ui(context, armature)

        _apply_gr2_display_flags(armature, context)
        if action and action.get("gr2_runtime_exact_playback", False):
            _apply_runtime_exact_action(scene, armature, action)

    try:
        context.view_layer.update()
    except Exception:
        pass
    return {
        "armatures": synced_armatures,
        "restored_playlist_items": restored_playlist_items,
    }


def _selected_gr2_submodel(context, armature, sync=True):
    if not armature or not hasattr(armature, "gr2_submodel_items"):
        return None
    if sync:
        _sync_asset_ui(context, armature)
    if not armature.gr2_submodel_items:
        return None
    index = max(0, min(armature.gr2_submodel_index, len(armature.gr2_submodel_items) - 1))
    return armature.gr2_submodel_items[index]


def _selected_gr2_mesh(context, armature, sync=True):
    if not armature or not hasattr(armature, "gr2_mesh_items"):
        return None
    if sync:
        _sync_asset_ui(context, armature)
    if not armature.gr2_mesh_items:
        return None
    index = max(0, min(armature.gr2_mesh_index, len(armature.gr2_mesh_items) - 1))
    return bpy.data.objects.get(armature.gr2_mesh_items[index].object_name)


def _selected_gr2_material(context, armature, sync=True):
    if not armature or not hasattr(armature, "gr2_material_items"):
        return None
    if sync:
        _sync_asset_ui(context, armature)
    if not armature.gr2_material_items:
        return None
    index = max(0, min(armature.gr2_material_index, len(armature.gr2_material_items) - 1))
    return bpy.data.materials.get(armature.gr2_material_items[index].material_name)


def _selected_gr2_texture(context, armature, sync=True):
    if not armature or not hasattr(armature, "gr2_texture_items"):
        return None
    if sync:
        _sync_asset_ui(context, armature)
    if not armature.gr2_texture_items:
        return None
    index = max(0, min(armature.gr2_texture_index, len(armature.gr2_texture_items) - 1))
    return bpy.data.images.get(armature.gr2_texture_items[index].image_name)


def _new_attachment_control_for_import(context, filepath, before_names):
    candidates = []
    seen = set()
    for obj in context.scene.objects:
        if obj.name in before_names:
            continue
        control = _attachment_control_object(obj)
        if not control or control.name in seen:
            continue
        path = (
            control.get("gr2_attachment_path", "")
            or control.get("gr2_source_path", "")
            or obj.get("gr2_attachment_path", "")
            or obj.get("gr2_source_path", "")
        )
        if _same_path(path, filepath):
            candidates.append(control)
            seen.add(control.name)
    return candidates[-1] if candidates else None


def _action_for_motion(armature):
    if armature and armature.animation_data and armature.animation_data.action:
        return armature.animation_data.action
    active_name = armature.get("gr2_active_animation", "") if armature else ""
    return bpy.data.actions.get(active_name) if active_name else None


def _action_metadata_fps(action, scene=None):
    if action:
        for key in ("gr2_source_fps", "gr2_fps"):
            try:
                fps = float(action.get(key, 0.0) or 0.0)
            except Exception:
                fps = 0.0
            if fps > 0.0:
                return fps
        try:
            time_step = float(action.get("gr2_time_step", 0.0) or 0.0)
        except Exception:
            time_step = 0.0
        if time_step > 0.0:
            return 1.0 / time_step
    if scene:
        try:
            fps = float(scene.render.fps or 0.0)
        except Exception:
            fps = 0.0
        if fps > 0.0:
            return fps
    return 30.0


def _motion_base_fps(action, scene):
    return max(1, int(round(_action_metadata_fps(action, scene))))


def _clamp_motion_fps(value):
    try:
        value = int(round(float(value or 0.0)))
    except Exception:
        value = 1
    return max(1, min(240, value))


def _motion_preview_fps(armature, action, scene):
    source_fps = _motion_base_fps(action, scene)
    try:
        preview_fps = int(getattr(armature, "gr2_motion_fps", 0) or 0)
    except Exception:
        preview_fps = 0
    if preview_fps <= 0:
        preview_fps = source_fps
    return _clamp_motion_fps(preview_fps), source_fps


def _motion_effective_fps(armature, action, scene):
    preview_fps, source_fps = _motion_preview_fps(armature, action, scene)
    try:
        speed = float(getattr(armature, "gr2_motion_speed", 1.0) or 1.0)
    except Exception:
        speed = 1.0
    speed = max(0.05, min(16.0, speed))
    return _clamp_motion_fps(preview_fps * speed), preview_fps, source_fps


def _store_scene_fps(scene):
    if "gr2_motion_original_fps" not in scene:
        scene["gr2_motion_original_fps"] = int(scene.render.fps)
        scene["gr2_motion_original_fps_base"] = float(scene.render.fps_base)


def _restore_scene_fps_if_idle(scene):
    if any(obj.type == 'ARMATURE' and obj.get("gr2_motion_is_playing", False) for obj in scene.objects):
        return
    if "gr2_motion_original_fps" in scene:
        scene.render.fps = int(scene["gr2_motion_original_fps"])
        scene.render.fps_base = float(scene.get("gr2_motion_original_fps_base", 1.0))
        try:
            del scene["gr2_motion_original_fps"]
            del scene["gr2_motion_original_fps_base"]
        except Exception:
            pass


def _apply_motion_speed(scene, armature, action):
    _store_scene_fps(scene)
    effective_fps, preview_fps, source_fps = _motion_effective_fps(armature, action, scene)
    scene.render.fps = effective_fps
    scene.render.fps_base = 1.0
    armature["gr2_motion_effective_fps"] = scene.render.fps
    armature["gr2_motion_preview_fps"] = preview_fps
    armature["gr2_motion_source_fps"] = source_fps


def _update_motion_speed(self, context):
    if not context or self.type != 'ARMATURE' or not self.get("gr2_motion_is_playing", False):
        return
    _apply_motion_speed(context.scene, self, _action_for_motion(self))


def _update_motion_fps(self, context):
    if not context or self.type != 'ARMATURE' or not self.get("gr2_motion_is_playing", False):
        return
    _apply_motion_speed(context.scene, self, _action_for_motion(self))


def _cancel_screen_playback():
    if bpy.app.background:
        return
    try:
        screen = getattr(bpy.context, "screen", None)
        if screen and getattr(screen, "is_animation_playing", False):
            bpy.ops.screen.animation_cancel(restore_frame=False)
    except Exception as exc:
        print(f"BlenderGR2rs: playback stop warning: {exc}")


def _start_screen_playback():
    if bpy.app.background:
        return False
    try:
        screen = getattr(bpy.context, "screen", None)
        if screen and getattr(screen, "is_animation_playing", False):
            return True
        bpy.ops.screen.animation_play()
        return True
    except Exception as exc:
        print(f"BlenderGR2rs: playback start warning: {exc}")
        return False


def _stop_motion_state(scene, armature, restore_fps=True, cancel_playback=True):
    if armature:
        armature["gr2_motion_is_playing"] = False
        armature["gr2_play_once_active"] = False
        armature["gr2_motion_mode"] = "STOPPED"
    if restore_fps:
        _restore_scene_fps_if_idle(scene)
    if cancel_playback:
        _cancel_screen_playback()


def _close_runtime_exact_entry(entry, restore_meshes=False):
    if not entry:
        return
    if restore_meshes:
        for info in entry.get("meshes", []):
            obj = bpy.data.objects.get(info.get("object_name", ""))
            if not obj or obj.type != 'MESH':
                continue
            rest_positions = info.get("rest_positions", [])
            if len(rest_positions) == len(obj.data.vertices):
                for vertex, co in zip(obj.data.vertices, rest_positions):
                    vertex.co = co
                obj.data.update()
            for mod_name in info.get("disabled_modifiers", []):
                mod = obj.modifiers.get(mod_name)
                if mod and mod.type == 'ARMATURE':
                    mod.show_viewport = True
                    mod.show_render = True
    sampler = entry.get("sampler")
    if sampler:
        try:
            sampler.close()
        except Exception:
            pass
    for key in ("animation_file", "model_file"):
        gr2_file = entry.get(key)
        if gr2_file:
            try:
                gr2_file.close()
            except Exception:
                pass


def _clear_runtime_exact_cache(armature=None, restore_meshes=False):
    for key, entry in list(_RUNTIME_EXACT_CACHE.items()):
        if armature is not None and entry.get("armature_name") != armature.name:
            continue
        _close_runtime_exact_entry(entry, restore_meshes=restore_meshes)
        _RUNTIME_EXACT_CACHE.pop(key, None)


def _runtime_action_time(scene, action):
    fps = max(_action_metadata_fps(action, scene), 1.0)
    frame_start = int(action.get("gr2_frame_start", 0) or 0)
    if frame_start <= 0:
        frame_start = int(round(action.frame_range[0])) if action else scene.frame_start
    frame = max(float(frame_start), float(scene.frame_current))
    duration = float(action.get("gr2_duration", 0.0) or 0.0)
    time_seconds = max(0.0, (frame - float(frame_start)) / fps)
    return min(time_seconds, duration) if duration > 0.0 else time_seconds


def _runtime_exact_armature_modifiers(obj, armature):
    return [
        modifier
        for modifier in obj.modifiers
        if modifier.type == 'ARMATURE' and modifier.object == armature
    ]


def _runtime_effective_rigid_bone_index(indices, weights, stride, mapping, skeleton_bone_count):
    """Return the only skeleton bone used by a mesh, or None for real skinning."""
    skeleton_bone_count = int(skeleton_bone_count or 0)
    if skeleton_bone_count <= 0:
        return None

    if mapping and len(mapping) == 1 and int(mapping[0]) >= 0:
        bone_index = int(mapping[0])
        return bone_index if bone_index < skeleton_bone_count else None

    if not indices or not weights or stride <= 0:
        return None
    stride = int(stride)
    if stride <= 0 or len(indices) != len(weights) or len(indices) % stride != 0:
        return None

    rigid_bone_index = None
    vertex_count = len(indices) // stride
    for vertex_index in range(vertex_count):
        base = vertex_index * stride
        vertex_has_weight = False
        for slot in range(stride):
            weight = float(weights[base + slot])
            if weight <= 0.0:
                continue
            vertex_has_weight = True
            mesh_bone_index = int(indices[base + slot])
            bone_index = mesh_bone_index
            if mapping:
                if mesh_bone_index < 0 or mesh_bone_index >= len(mapping):
                    return None
                bone_index = int(mapping[mesh_bone_index])
            if bone_index < 0 or bone_index >= skeleton_bone_count:
                return None
            if rigid_bone_index is None:
                rigid_bone_index = bone_index
            elif rigid_bone_index != bone_index:
                return None
        if not vertex_has_weight:
            return None
    return rigid_bone_index


def _runtime_build_vertex_influences(indices, weights, stride, mapping, skeleton_bone_count):
    if not indices or not weights or stride <= 0:
        return None
    stride = int(stride)
    if len(indices) != len(weights) or len(indices) % stride != 0:
        return None

    skeleton_bone_count = int(skeleton_bone_count or 0)
    influences = []
    vertex_count = len(indices) // stride
    for vertex_index in range(vertex_count):
        base = vertex_index * stride
        vertex_influences = []
        for slot in range(stride):
            weight = float(weights[base + slot])
            if weight <= 0.0:
                continue
            mesh_bone_index = int(indices[base + slot])
            bone_index = mesh_bone_index
            if mapping:
                if mesh_bone_index < 0 or mesh_bone_index >= len(mapping):
                    continue
                bone_index = int(mapping[mesh_bone_index])
            if bone_index < 0 or bone_index >= skeleton_bone_count:
                continue
            vertex_influences.append((bone_index, weight))
        influences.append(tuple(vertex_influences))
    return influences


def _runtime_deform_skinned_positions_flat(
    positions,
    influences,
    matrices,
    model_placement,
    rotate_cos,
    rotate_sin,
):
    flat = []
    has_model_placement = bool(model_placement)
    if has_model_placement:
        placement = model_placement

    for vertex_index, pos in enumerate(positions):
        x, y, z = pos
        acc_x = 0.0
        acc_y = 0.0
        acc_z = 0.0
        used_weight = 0.0
        vertex_influences = influences[vertex_index] if vertex_index < len(influences) else ()
        for bone_index, weight in vertex_influences:
            matrix = matrices[bone_index] if bone_index < len(matrices) else None
            if matrix is None:
                continue
            transformed_x = x * matrix[0] + y * matrix[4] + z * matrix[8] + matrix[12]
            transformed_y = x * matrix[1] + y * matrix[5] + z * matrix[9] + matrix[13]
            transformed_z = x * matrix[2] + y * matrix[6] + z * matrix[10] + matrix[14]
            acc_x += transformed_x * weight
            acc_y += transformed_y * weight
            acc_z += transformed_z * weight
            used_weight += weight

        if used_weight <= 0.0:
            final_x, final_y, final_z = x, y, z
        else:
            final_x, final_y, final_z = acc_x, acc_y, acc_z

        if has_model_placement:
            x = final_x
            y = final_y
            z = final_z
            final_x = x * placement[0] + y * placement[4] + z * placement[8] + placement[12]
            final_y = x * placement[1] + y * placement[5] + z * placement[9] + placement[13]
            final_z = x * placement[2] + y * placement[6] + z * placement[10] + placement[14]

        flat.extend((
            final_x,
            final_y * rotate_cos - final_z * rotate_sin,
            final_y * rotate_sin + final_z * rotate_cos,
        ))
    return flat


def _runtime_mesh_objects(scene, armature, action, model_index, model_path):
    armature_collections = {collection.name for collection in armature.users_collection}
    objects = []
    for obj in scene.objects:
        if obj.type != 'MESH':
            continue
        if obj.get("gr2_recovered_model_mesh", False):
            continue
        if int(obj.get("gr2_model_index", -9999)) != int(model_index):
            continue
        source_path = obj.get("gr2_source_path", "")
        if source_path and model_path and not _same_path(source_path, model_path):
            continue
        targets_armature = obj.parent == armature or any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        same_collection = any(collection.name in armature_collections for collection in obj.users_collection)
        if targets_armature or same_collection:
            objects.append(obj)
    return objects


def _runtime_pose_items_for_deforming_meshes(scene, armature, model_index, model_path, pose_items):
    """Keep pose updates to bones used by bound meshes plus their ancestors."""
    if not pose_items:
        return pose_items

    item_by_name = {
        str(item.get("name", "")): item
        for item in pose_items
        if str(item.get("name", ""))
    }
    if not item_by_name:
        return pose_items

    needed_names = set()
    for obj in scene.objects:
        if obj.type != 'MESH' or obj.get("gr2_orphan_mesh", False):
            continue
        if int(obj.get("gr2_model_index", -9999)) != int(model_index):
            continue
        source_path = obj.get("gr2_source_path", "")
        if source_path and model_path and not _same_path(source_path, model_path):
            continue
        targets_armature = obj.parent == armature or any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        if not targets_armature:
            continue
        for vertex_group in obj.vertex_groups:
            if vertex_group.name in item_by_name:
                needed_names.add(vertex_group.name)

    if not needed_names:
        return pose_items

    stack = list(needed_names)
    while stack:
        bone_name = stack.pop()
        parent_name = str(item_by_name.get(bone_name, {}).get("parent_name", ""))
        if parent_name and parent_name in item_by_name and parent_name not in needed_names:
            needed_names.add(parent_name)
            stack.append(parent_name)

    if len(needed_names) >= len(pose_items):
        return pose_items

    filtered = [
        item
        for item in pose_items
        if str(item.get("name", "")) in needed_names
    ]
    print(
        "BlenderGR2rs: Runtime exact pose update uses "
        f"{len(filtered)}/{len(pose_items)} deforming/ancestor bones for '{armature.name}'"
    )
    return filtered or pose_items


def _runtime_matrix_indices_for_entry(pose_items, meshes):
    indices = set()
    for item in pose_items:
        bone_index = int(item.get("index", -1))
        if bone_index >= 0:
            indices.add(bone_index)
    for info in meshes:
        if info.get("kind") == "RIGID":
            bone_index = int(info.get("bone_index", -1))
            if bone_index >= 0:
                indices.add(bone_index)
            continue
        for vertex_influences in info.get("influences") or ():
            for bone_index, _weight in vertex_influences:
                if int(bone_index) >= 0:
                    indices.add(int(bone_index))
    return sorted(indices)


def _build_runtime_exact_entry(scene, armature, action):
    model_path = action.get("gr2_model_path", "") or armature.get("gr2_source_path", "")
    animation_path = action.get("gr2_animation_path", "") or model_path
    if not model_path or not animation_path:
        return None

    if not gr2_native.is_available():
        gr2_native.initialize()
    if not gr2_native.is_available():
        return None

    model_file = None
    animation_file = None
    keep_files_open = False
    try:
        model_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(model_path))
        animation_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(animation_path))
        if not model_file or not animation_file:
            return None

        model_index = int(action.get("gr2_model_index", armature.get("gr2_model_index", 0)) or 0)
        skeleton_index = int(action.get("gr2_skeleton_index", armature.get("gr2_skeleton_index", 0)) or 0)
        animation_index = int(action.get("gr2_animation_index", 0) or 0)
        if model_index < 0 or model_index >= model_file.model_count:
            model_index = 0
        if skeleton_index < 0 or skeleton_index >= model_file.skeleton_count:
            skeleton_index = 0
        if animation_index < 0 or animation_index >= animation_file.animation_count:
            animation_index = 0

        model_ptr = model_file.get_model(model_index)
        skeleton_ptr = model_file.get_skeleton(skeleton_index)
        anim_ptr = animation_file.get_animation(animation_index)
        if not model_ptr or not skeleton_ptr or not anim_ptr:
            return None

        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
        if bone_count <= 0:
            return None

        converter = gr2_importer.Gr2Importer(
            context=bpy.context,
            filepath=model_path,
            import_scale=float(armature.get("gr2_import_scale", 0.1)),
            rotate_x=float(armature.get("gr2_rotate_x", 0.0)),
            import_meshes=False,
            import_skeletons=False,
            import_animations=False,
            import_materials=False,
        )

        model_initial_placement = gr2_native.get_model_initial_placement4x4(model_ptr)
        if _matrix4x4_is_identity(model_initial_placement):
            model_initial_placement = None
        model_initial_placement_matrix = (
            converter._granny_row_major_to_blender_matrix(model_initial_placement)
            if model_initial_placement else None
        )
        if model_initial_placement:
            model_name = gr2_native.get_model_name(model_ptr) or armature.name
            print(
                "BlenderGR2rs: Runtime exact playback applies model InitialPlacement "
                f"for '{model_name}' so animated meshes stay in scene space"
            )

        pose_items = []
        try:
            bone_names, source_bind_mats = converter._source_bind_matrices(skeleton_ptr, bone_count)
            for item in converter._build_animation_bone_mapping(armature, bone_names, source_bind_mats):
                pose_bone = item.get("pose_bone")
                if pose_bone is not None:
                    pose_bone.rotation_mode = 'QUATERNION'
                blender_rest = item.get("blender_rest", Matrix.Identity(4)).copy()
                try:
                    blender_rest_inverse = blender_rest.inverted()
                except ValueError:
                    blender_rest_inverse = blender_rest.inverted_safe()
                parent_bone = pose_bone.parent if pose_bone is not None else None
                pose_items.append({
                    "index": int(item.get("index", -1)),
                    "name": str(item.get("name", "")),
                    "source_bind_inverse": item.get("source_bind_inverse", Matrix.Identity(4)).copy(),
                    "blender_rest": blender_rest,
                    "blender_rest_inverse": blender_rest_inverse,
                    "parent_name": parent_bone.name if parent_bone else "",
                    "parent_rest": parent_bone.bone.matrix_local.copy() if parent_bone else Matrix.Identity(4),
                })
        except Exception as exc:
            print(f"BlenderGR2rs: runtime exact pose mapping failed: {exc}")

        meshes = []
        native_armature_mesh_count = 0
        for obj in _runtime_mesh_objects(scene, armature, action, model_index, model_path):
            mesh_index = int(obj.get("gr2_mesh_index", -1))
            if mesh_index < 0 or mesh_index >= model_file.mesh_count:
                continue
            mesh_ptr = model_file.get_mesh(mesh_index)
            positions = gr2_native.copy_mesh_positions(mesh_ptr)
            if not positions or len(positions) != len(obj.data.vertices):
                continue
            indices, weights, stride = gr2_native.copy_mesh_bone_weights(mesh_ptr)
            override_mapping = obj.get("gr2_mesh_binding_bone_indices", None)
            if override_mapping:
                mapping = [int(value) for value in override_mapping]
            else:
                mapping = gr2_native.copy_mesh_binding_bone_indices(mesh_ptr, skeleton_ptr, skeleton_ptr)
            armature_modifiers = _runtime_exact_armature_modifiers(obj, armature)
            rigid_bone_index = _runtime_effective_rigid_bone_index(
                indices,
                weights,
                stride,
                mapping,
                bone_count,
            )
            rest_positions = [converter._rotate_position(pos) for pos in positions]

            if rigid_bone_index is not None and armature_modifiers:
                for mod in armature_modifiers:
                    mod.show_viewport = True
                    mod.show_render = True
                native_armature_mesh_count += 1
                obj["gr2_runtime_exact_native_armature"] = True
                obj["gr2_runtime_exact_python_deform"] = False
                obj["gr2_runtime_exact_rigid_bone_index"] = int(rigid_bone_index)
                for key in (
                    "gr2_disabled_armature_modifier_for_runtime_exact",
                    "gr2_runtime_exact_direct_kind",
                ):
                    if obj.get(key, None) is not None:
                        try:
                            del obj[key]
                        except Exception:
                            pass
                continue

            can_python_deform = bool(indices and weights and stride > 0) or rigid_bone_index is not None
            if not can_python_deform:
                for mod in armature_modifiers:
                    mod.show_viewport = True
                    mod.show_render = True
                obj["gr2_runtime_exact_native_armature"] = bool(armature_modifiers)
                obj["gr2_runtime_exact_python_deform"] = False
                continue

            disabled_modifiers = []
            for mod in armature_modifiers:
                if mod.show_viewport:
                    disabled_modifiers.append(mod.name)
                mod.show_viewport = False
                mod.show_render = False
            obj["gr2_runtime_exact_native_armature"] = False
            obj["gr2_runtime_exact_python_deform"] = True

            if indices and weights and stride > 0:
                influences = _runtime_build_vertex_influences(
                    indices,
                    weights,
                    stride,
                    mapping,
                    bone_count,
                )
                native_skinning = None
                if gr2_native.native_runtime_skinning_available():
                    native_skinning = gr2_native.create_runtime_skinning_buffers(
                        positions,
                        influences,
                    )
                obj["gr2_runtime_exact_direct_kind"] = "SKINNED"
                meshes.append({
                    "object_name": obj.name,
                    "kind": "SKINNED",
                    "positions": positions,
                    "indices": indices,
                    "weights": weights,
                    "stride": stride,
                    "mapping": mapping,
                    "influences": influences,
                    "native_skinning": native_skinning,
                    "rest_positions": rest_positions,
                    "disabled_modifiers": disabled_modifiers,
                })
            elif rigid_bone_index is not None:
                obj["gr2_runtime_exact_direct_kind"] = "RIGID"
                meshes.append({
                    "object_name": obj.name,
                    "kind": "RIGID",
                    "positions": positions,
                    "bone_index": int(rigid_bone_index),
                    "rest_positions": rest_positions,
                    "disabled_modifiers": disabled_modifiers,
                })

        pose_item_count_before_cull = len(pose_items)
        pose_items = _runtime_pose_items_for_deforming_meshes(
            scene,
            armature,
            model_index,
            model_path,
            pose_items,
        )

        if not meshes and not pose_items:
            return None

        matrix_indices = _runtime_matrix_indices_for_entry(pose_items, meshes)
        sampler = gr2_native.ModelAnimationSampler(model_ptr, anim_ptr, bone_count)
        matrix_buffer, matrix_valid_buffer = gr2_native.create_runtime_matrix_buffers(bone_count)
        model_initial_placement_buffer = (
            gr2_native.create_real32_buffer(model_initial_placement)
            if model_initial_placement else None
        )
        rotate_x = float(getattr(converter, "rotate_x", 0.0) or 0.0)
        if abs(rotate_x) >= 0.001:
            radians = math.radians(rotate_x)
            rotate_cos = math.cos(radians)
            rotate_sin = math.sin(radians)
        else:
            rotate_cos = 1.0
            rotate_sin = 0.0
        keep_files_open = True
        return {
            "armature_name": armature.name,
            "model_file": model_file,
            "animation_file": animation_file,
            "sampler": sampler,
            "converter": converter,
            "bone_count": bone_count,
            "matrix_buffer": matrix_buffer,
            "matrix_valid_buffer": matrix_valid_buffer,
            "rotate_cos": rotate_cos,
            "rotate_sin": rotate_sin,
            "model_initial_placement": model_initial_placement,
            "model_initial_placement_buffer": model_initial_placement_buffer,
            "model_initial_placement_matrix": model_initial_placement_matrix,
            "pose_items": pose_items,
            "pose_item_count_before_cull": pose_item_count_before_cull,
            "matrix_indices": matrix_indices,
            "meshes": meshes,
            "native_armature_mesh_count": native_armature_mesh_count,
        }
    except Exception as exc:
        print(f"BlenderGR2rs: runtime exact playback setup failed: {exc}")
        traceback.print_exc()
        return None
    finally:
        if not keep_files_open:
            if animation_file:
                try:
                    animation_file.close()
                except Exception:
                    pass
            if model_file:
                try:
                    model_file.close()
                except Exception:
                    pass


def _runtime_exact_entry(scene, armature, action):
    key = (
        armature.name,
        action.name,
        action.get("gr2_model_path", ""),
        action.get("gr2_animation_path", ""),
        int(action.get("gr2_model_index", armature.get("gr2_model_index", 0)) or 0),
    )
    entry = _RUNTIME_EXACT_CACHE.get(key)
    if entry:
        return entry
    entry = _build_runtime_exact_entry(scene, armature, action)
    if entry:
        _RUNTIME_EXACT_CACHE[key] = entry
    return entry


def _apply_runtime_exact_pose(armature, entry, matrices):
    converter = entry.get("converter")
    if not converter or not armature or armature.type != 'ARMATURE':
        return

    rotate_x = float(getattr(converter, "rotate_x", 0.0))
    axis_fix = Matrix.Rotation(math.radians(rotate_x), 4, 'X') if abs(rotate_x) > 0.001 else None
    model_placement_matrix = entry.get("model_initial_placement_matrix")
    target_matrices = {}

    for item in entry.get("pose_items", []):
        bone_index = int(item.get("index", -1))
        if bone_index < 0 or bone_index >= len(matrices):
            continue
        raw_matrix = matrices[bone_index]
        if raw_matrix is None:
            continue
        bone_name = item.get("name", "")
        if not bone_name or armature.pose.bones.get(bone_name) is None:
            continue
        source_matrix = converter._granny_row_major_to_blender_matrix(raw_matrix)
        if model_placement_matrix is not None:
            source_matrix = model_placement_matrix @ source_matrix
        if axis_fix is not None:
            source_matrix = axis_fix @ source_matrix
        target_matrices[bone_name] = source_matrix @ item.get("blender_rest", Matrix.Identity(4))

    changed = False
    for item in entry.get("pose_items", []):
        bone_name = item.get("name", "")
        desired = target_matrices.get(bone_name)
        if desired is None:
            continue
        pose_bone = armature.pose.bones.get(bone_name)
        if pose_bone is None:
            continue

        parent_name = item.get("parent_name", "")
        parent_desired = target_matrices.get(parent_name) if parent_name else None
        rest_inverse = item.get("blender_rest_inverse", Matrix.Identity(4))
        if parent_desired is not None:
            try:
                parent_inverse = parent_desired.inverted()
            except ValueError:
                parent_inverse = parent_desired.inverted_safe()
            pose_bone.matrix_basis = (
                rest_inverse
                @ item.get("parent_rest", Matrix.Identity(4))
                @ parent_inverse
                @ desired
            )
        else:
            pose_bone.matrix_basis = rest_inverse @ desired
        changed = True

    if changed:
        armature.update_tag(refresh={'OBJECT', 'DATA'})


def _apply_runtime_exact_action(scene, armature, action):
    if not action or not action.get("gr2_runtime_exact_playback", False):
        return
    entry = _runtime_exact_entry(scene, armature, action)
    if not entry:
        return
    time_seconds = _runtime_action_time(scene, action)
    frame_key = (float(scene.frame_current), float(time_seconds))
    if entry.get("last_runtime_frame_key") == frame_key:
        return
    entry["last_runtime_frame_key"] = frame_key
    matrix_indices = entry.get("matrix_indices")
    if matrix_indices and hasattr(entry["sampler"], "sample_composite_matrices_subset"):
        matrices = entry["sampler"].sample_composite_matrices_subset(time_seconds, matrix_indices)
    else:
        matrices = entry["sampler"].sample_composite_matrices(time_seconds)
    matrix_buffer = entry.get("matrix_buffer")
    matrix_valid_buffer = entry.get("matrix_valid_buffer")
    if matrix_buffer is not None and matrix_valid_buffer is not None:
        gr2_native.fill_runtime_matrix_buffer(matrices, matrix_buffer, matrix_valid_buffer)
    _apply_runtime_exact_pose(armature, entry, matrices)
    converter = entry["converter"]
    model_initial_placement = entry.get("model_initial_placement")
    rotate_cos = float(entry.get("rotate_cos", 1.0))
    rotate_sin = float(entry.get("rotate_sin", 0.0))
    for info in entry.get("meshes", []):
        obj = bpy.data.objects.get(info.get("object_name", ""))
        if not obj or obj.type != 'MESH':
            continue
        if info.get("kind") == "SKINNED":
            influences = info.get("influences")
            flat_coords = None
            native_skinning = info.get("native_skinning")
            if native_skinning is not None and matrix_buffer is not None and matrix_valid_buffer is not None:
                flat_coords = gr2_native.deform_skinned_positions_native(
                    native_skinning,
                    matrix_buffer,
                    matrix_valid_buffer,
                    int(entry.get("bone_count", 0) or 0),
                    entry.get("model_initial_placement_buffer"),
                    rotate_cos,
                    rotate_sin,
                )
            if flat_coords is None and influences is not None:
                flat_coords = _runtime_deform_skinned_positions_flat(
                    info["positions"],
                    influences,
                    matrices,
                    model_initial_placement,
                    rotate_cos,
                    rotate_sin,
                )
            elif flat_coords is None:
                flat_coords = converter._deform_mesh_positions_flat(
                    info["positions"],
                    info["indices"],
                    info["weights"],
                    info["stride"],
                    matrices,
                    info.get("mapping"),
                    model_initial_placement,
                )
        else:
            bone_index = int(info.get("bone_index", -1))
            if bone_index < 0 or bone_index >= len(matrices) or matrices[bone_index] is None:
                continue
            matrix = matrices[bone_index]
            flat_coords = []
            for pos in info["positions"]:
                transformed = converter._transform_granny_position(pos, matrix)
                if model_initial_placement:
                    transformed = converter._transform_granny_position(
                        transformed,
                        model_initial_placement,
                    )
                rotated = converter._rotate_position(transformed)
                flat_coords.extend((rotated[0], rotated[1], rotated[2]))
        if len(flat_coords) != len(obj.data.vertices) * 3:
            continue
        try:
            obj.data.vertices.foreach_set("co", flat_coords)
        except Exception:
            coords = [
                flat_coords[index:index + 3]
                for index in range(0, len(flat_coords), 3)
            ]
            for vertex, co in zip(obj.data.vertices, coords):
                vertex.co = co
        obj.data.update()


def _clear_playlist_state(context, armature, clear_active_action=True):
    count = len(gr2_importer._armature_playlist(armature))
    armature["gr2_animation_playlist"] = "[]"
    armature["gr2_playlist_ui_signature"] = ""
    armature["gr2_active_animation"] = ""
    armature["gr2_motion_effective_fps"] = 0
    armature["gr2_motion_preview_fps"] = 0
    armature["gr2_motion_source_fps"] = 0
    if hasattr(armature, "gr2_playlist_items"):
        armature.gr2_playlist_items.clear()
    if hasattr(armature, "gr2_playlist_index"):
        armature.gr2_playlist_index = 0
    if hasattr(armature, "gr2_motion_fps"):
        armature.gr2_motion_fps = 0
    _stop_motion_state(context.scene, armature, restore_fps=True, cancel_playback=True)

    if clear_active_action and armature.animation_data:
        armature.animation_data.action = None
    return count


def _clear_attachment_state(context, armature):
    if hasattr(armature, "gr2_attachment_items"):
        _sync_attachment_ui(context, armature)

    objects = _attachment_objects_for_armature(context, armature)
    for victim in sorted(objects, key=lambda item: _attachment_removal_depth(item, objects), reverse=True):
        if bpy.data.objects.get(victim.name) is victim:
            bpy.data.objects.remove(victim, do_unlink=True)

    armature["gr2_attachment_ui_signature"] = ""
    if hasattr(armature, "gr2_attachment_items"):
        armature.gr2_attachment_items.clear()
    if hasattr(armature, "gr2_attachment_index"):
        armature.gr2_attachment_index = 0
    _sync_asset_ui_after_scene_change(context, armature)
    return len(objects)


def _reset_gr2_object_transforms(context, armature):
    _reset_object_gr2_import_transform(armature)
    for obj in context.scene.objects:
        if obj.type != 'MESH':
            continue
        targets_armature = obj.parent == armature or any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        has_gr2_marker = bool(
            obj.get("gr2_source_path", "")
            or obj.get("gr2_mesh_index", None) is not None
            or obj.get("gr2_exact_mesh_cache", False)
        )
        if targets_armature and has_gr2_marker:
            _reset_object_gr2_import_transform(obj)


def _reset_gr2_pose_state(context, armature):
    active = context.view_layer.objects.active
    if active and getattr(active, "mode", 'OBJECT') != 'OBJECT':
        try:
            bpy.ops.object.mode_set(mode='OBJECT')
        except Exception:
            pass

    _clear_gr2_animation_data(armature, force_action=True)
    _clear_runtime_exact_cache(armature, restore_meshes=True)
    _reset_gr2_object_transforms(context, armature)
    armature["gr2_active_animation"] = ""
    armature["gr2_motion_action"] = ""
    armature["gr2_motion_effective_fps"] = 0
    armature["gr2_motion_preview_fps"] = 0
    armature["gr2_motion_source_fps"] = 0
    armature["gr2_motion_is_playing"] = False
    armature["gr2_play_once_active"] = False
    armature["gr2_motion_mode"] = "STOPPED"
    if hasattr(armature, "gr2_motion_speed"):
        armature.gr2_motion_speed = 1.0
    if hasattr(armature, "gr2_motion_fps"):
        armature.gr2_motion_fps = 0

    for pose_bone in armature.pose.bones:
        pose_bone.location = (0.0, 0.0, 0.0)
        if pose_bone.rotation_mode == 'QUATERNION':
            pose_bone.rotation_quaternion = (1.0, 0.0, 0.0, 0.0)
        elif pose_bone.rotation_mode == 'AXIS_ANGLE':
            pose_bone.rotation_axis_angle = (0.0, 0.0, 0.0, 1.0)
        else:
            pose_bone.rotation_euler = (0.0, 0.0, 0.0)
        pose_bone.scale = (1.0, 1.0, 1.0)

    if armature.data:
        armature.data.pose_position = 'POSE'

    for obj in context.scene.objects:
        if obj.type != 'MESH':
            continue
        targets_armature = obj.parent == armature or any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        if not targets_armature:
            continue

        if obj.get("gr2_disabled_armature_modifier_for_exact_cache", False):
            for mod in obj.modifiers:
                if mod.type == 'ARMATURE' and mod.object == armature:
                    mod.show_viewport = True
                    mod.show_render = True
            try:
                del obj["gr2_disabled_armature_modifier_for_exact_cache"]
            except Exception:
                pass

        if obj.get("gr2_disabled_armature_modifier_for_runtime_exact", False):
            for mod in obj.modifiers:
                if mod.type == 'ARMATURE' and mod.object == armature:
                    mod.show_viewport = True
                    mod.show_render = True
            try:
                del obj["gr2_disabled_armature_modifier_for_runtime_exact"]
            except Exception:
                pass

        key_data = obj.data.shape_keys
        if not key_data:
            continue
        for key_block in key_data.key_blocks:
            if key_block.name.startswith("GR2Cache_"):
                key_block.value = 0.0
        _clear_gr2_animation_data(key_data)

    _restore_gr2_asset_settings(context, armature)
    context.scene.frame_set(context.scene.frame_start)
    context.view_layer.update()


def _reset_gr2_scene_timing(scene):
    _cancel_screen_playback()
    frame_start = int(scene.get("gr2_original_frame_start", 1))
    frame_end = int(scene.get("gr2_original_frame_end", 250))
    fps = int(scene.get("gr2_original_fps", 30))
    fps_base = float(scene.get("gr2_original_fps_base", 1.0))

    scene.frame_start = frame_start
    scene.frame_end = max(frame_start, frame_end)
    scene.render.fps = max(1, fps)
    scene.render.fps_base = fps_base if fps_base > 0.0 else 1.0
    scene.frame_set(scene.frame_start)

    for key in (
        "gr2_original_frame_start",
        "gr2_original_frame_end",
        "gr2_original_fps",
        "gr2_original_fps_base",
        "gr2_motion_original_fps",
        "gr2_motion_original_fps_base",
    ):
        if key in scene:
            try:
                del scene[key]
            except Exception:
                pass


def _gr2_cleanup_armatures(context):
    active = _active_armature(context)
    if active:
        return [active]

    armatures = []
    for obj in context.scene.objects:
        if obj.type != 'ARMATURE':
            continue
        if (
            obj.get("gr2_source_path", "")
            or obj.get("gr2_animation_playlist", "")
            or obj.get("gr2_active_animation", "")
            or obj.get("gr2_attachment_ui_signature", "")
        ):
            armatures.append(obj)
    return armatures


def _clear_gr2_scene_changes(context):
    playlist_count = 0
    attachment_count = 0
    armatures = _gr2_cleanup_armatures(context)
    for armature in armatures:
        _remove_gr2_display_helpers(armature)
        playlist_count += _clear_playlist_state(context, armature, clear_active_action=True)
        attachment_count += _clear_attachment_state(context, armature)
        _reset_gr2_pose_state(context, armature)
    if armatures:
        _reset_gr2_scene_timing(context.scene)
    return playlist_count, attachment_count, len(armatures)


@bpy.app.handlers.persistent
def _gr2_motion_frame_handler(scene, depsgraph=None):
    screen = getattr(bpy.context, "screen", None)
    screen_playing = bool(screen and getattr(screen, "is_animation_playing", False))
    for obj in scene.objects:
        if obj.type != 'ARMATURE':
            continue
        action = _action_for_motion(obj)
        if action and action.get("gr2_runtime_exact_playback", False):
            try:
                if screen_playing and not obj.get("gr2_motion_is_playing", False):
                    desired_fps, preview_fps, source_fps = _motion_effective_fps(obj, action, scene)
                    if scene.render.fps != desired_fps or abs(float(scene.render.fps_base) - 1.0) > 1e-6:
                        scene.render.fps = desired_fps
                        scene.render.fps_base = 1.0
                    obj["gr2_motion_effective_fps"] = desired_fps
                    obj["gr2_motion_preview_fps"] = preview_fps
                    obj["gr2_motion_source_fps"] = source_fps
                _apply_runtime_exact_action(scene, obj, action)
            except Exception as exc:
                print(f"BlenderGR2rs: runtime exact playback failed: {exc}")
                traceback.print_exc()

    if scene.frame_current < scene.frame_end:
        return

    stopped = False
    for obj in scene.objects:
        if obj.type == 'ARMATURE' and obj.get("gr2_play_once_active", False):
            obj["gr2_motion_is_playing"] = False
            obj["gr2_play_once_active"] = False
            obj["gr2_motion_mode"] = "STOPPED"
            stopped = True

    if stopped:
        _restore_scene_fps_if_idle(scene)
        _cancel_screen_playback()
        print("BlenderGR2rs: Play-once motion reached the end frame")
