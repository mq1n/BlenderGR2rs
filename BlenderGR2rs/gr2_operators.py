"""Blender operators for GR2 import, animation, attachments, assets, and export."""

import fnmatch
import importlib
import json
import os
import shutil
import subprocess
import sys
import time
import traceback

import bpy
from bpy.props import (
    BoolProperty,
    CollectionProperty,
    EnumProperty,
    FloatProperty,
    FloatVectorProperty,
    IntProperty,
    StringProperty,
)
from bpy_extras.io_utils import ExportHelper, ImportHelper

from . import gr2_camera
from . import gr2_exporter
from . import gr2_game_scripts
from . import gr2_importer
from . import gr2_texture_tools
from . import gr2_validation
from .gr2_texture_repair import repair_gr2_material_textures
from .gr2_addon_state import (
    _action_for_motion,
    _active_armature,
    _addon_module_name,
    _apply_gr2_display_flags,
    _apply_motion_speed,
    _attachment_import_bone_items,
    _attachment_removal_depth,
    _attachment_removal_objects,
    _clear_playlist_state,
    _gr2_action_items,
    _gr2_mesh_objects,
    _gr2_source_mesh_objects,
    _new_attachment_control_for_import,
    _notice,
    _operator_notice,
    _playlist_display_name,
    _looks_like_mount_path,
    _looks_like_hair_attachment_path,
    _preferred_attachment_bone,
    _queue_asset_ui_sync,
    _resolve_armature,
    _same_path,
    _selected_attachment_object,
    _selected_gr2_material,
    _selected_gr2_mesh,
    _selected_gr2_submodel,
    _selected_gr2_texture,
    _set_file_browser_directory,
    _snap_attachment_to_bone,
    _start_screen_playback,
    _stop_motion_state,
    _sync_asset_ui,
    _sync_asset_ui_after_scene_change,
    _sync_attachment_ui,
    _sync_playlist_ui,
)

__all__ = ['GR2_OT_copy_text', 'GR2_OT_open_path_location', 'GR2_OT_import', 'GR2_OT_import_animation', 'GR2_OT_import_animations', 'GR2_OT_import_animation_folder', 'GR2_OT_import_attachment', 'GR2_OT_load_msm_script', 'GR2_OT_load_motlist', 'GR2_OT_apply_animation', 'GR2_OT_next_animation', 'GR2_OT_apply_playlist_item', 'GR2_OT_refresh_playlist', 'GR2_OT_clear_playlist', 'GR2_OT_play_motion', 'GR2_OT_stop_motion', 'GR2_OT_reset_motion', 'GR2_OT_refresh_assets', 'GR2_OT_validate_asset', 'GR2_OT_import_submodel', 'GR2_OT_import_root_asset', 'GR2_OT_export_root_asset', 'GR2_OT_import_texture_asset', 'GR2_OT_export_texture_asset', 'GR2_OT_apply_texture_asset', 'GR2_OT_apply_material_asset', 'GR2_OT_select_mesh_asset', 'GR2_OT_select_material_user', 'GR2_OT_reload_texture_asset', 'GR2_OT_set_texture_flag', 'GR2_OT_generate_texture_alpha_mask', 'GR2_OT_refresh_attachments', 'GR2_OT_select_attachment', 'GR2_OT_snap_attachment_to_bone', 'GR2_OT_remove_attachment', 'GR2_OT_create_update_preview_camera', 'GR2_OT_snap_camera_target_to_bounds', 'GR2_OT_set_preview_camera_active', 'GR2_OT_reset_camera_config', 'GR2_OT_frame_preview_camera_model', 'GR2_OT_reload_addon', 'GR2_OT_export', 'GR2_OT_apply_mesh_customization', 'GR2_OT_edit_mesh_asset', 'GR2_OT_remove_mesh_asset', 'GR2_OT_remove_material_asset', 'GR2_OT_swap_material_asset', 'GR2_OT_remove_texture_asset', 'GR2_OT_swap_texture_asset', 'GR2_OT_paint_texture_asset', 'GR2_OT_open_texture_asset', 'GR2_OT_edit_model_source_path', 'GR2_OT_edit_texture_source_path']

_TEXTURE_EXTENSIONS = {".dds", ".png", ".tga", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
_TEXTURE_SAVE_FORMATS = {".dds", ".png", ".tga", ".jpg", ".jpeg", ".bmp", ".tif", ".tiff"}
_TEXTURE_FILTER_GLOB = "*.dds;*.png;*.tga;*.jpg;*.jpeg;*.bmp;*.tif;*.tiff"
_MOUNT_RIDER_MOTION_FOLDERS = ("horse", "mount")
_MOUNT_RIDER_FALLBACK_MOTIONS = ("wait", "wait_1", "wait_2", "walk", "run", "stop")
_DEFAULT_RIGID_ITEM_BONES = {
    "equip_right_hand",
    "equip_right_weapon",
    "equip_right",
    "Bip01 R Hand",
    "Bip01 R Finger0",
    "Bip01 R Forearm",
}


def _looks_like_mount_armature(armature):
    if not armature or armature.type != 'ARMATURE':
        return False
    source_path = armature.get("gr2_source_path", "") or armature.get("gr2_attachment_path", "")
    if source_path:
        return _looks_like_mount_path(source_path)
    return str(armature.get("gr2_attachment_mode", "")).upper() == "MOUNT"


def _mounted_rider_armature(context, mount_armature, attachment_path=""):
    """Find the rider armature parented to a mount armature, if one exists."""
    if not context or not _looks_like_mount_armature(mount_armature):
        return None

    candidates = []
    for obj in context.scene.objects:
        if obj.type != 'ARMATURE' or obj == mount_armature:
            continue
        if _looks_like_mount_armature(obj):
            continue
        if obj.parent != mount_armature:
            continue
        if obj.parent_type != 'BONE':
            continue
        score = 0
        if obj.parent_bone.lower() in {"saddle", "bip01 saddle", "mount", "rider"}:
            score += 1000
        if _preferred_attachment_bone(obj, attachment_path):
            score += 500
        try:
            score += min(250, len(obj.data.bones))
        except Exception:
            pass
        if obj.get("gr2_source_path", ""):
            score += 100
        candidates.append((score, obj.name, obj))

    if not candidates:
        return None
    candidates.sort(reverse=True)
    return candidates[0][2]


def _attachment_target_armature_for_path(context, armature, filepath):
    """Use the mounted rider, not the mount, for character/item attachments."""
    if _looks_like_mount_path(filepath):
        return armature
    rider = _mounted_rider_armature(context, armature, filepath)
    return rider or armature


def _resolve_attachment_armature(name, context):
    """Resolve import targets without swapping duplicate characters by source path."""
    if name:
        obj = bpy.data.objects.get(name)
        if obj and obj.type == 'ARMATURE':
            return obj
    return _resolve_armature(name, context)


def _declared_gr2_texture_count(armature):
    try:
        metadata = json.loads(armature.get("gr2_metadata_json", "") or "{}")
    except Exception:
        return 0
    try:
        return int(metadata.get("counters", {}).get("textures", 0) or 0)
    except (TypeError, ValueError):
        return 0


def _repair_gr2_textures_when_missing(context, armature):
    if not armature or _declared_gr2_texture_count(armature) <= 0:
        return None
    if hasattr(armature, "gr2_texture_items") and len(armature.gr2_texture_items) > 0:
        return None

    result = repair_gr2_material_textures(context, armature)
    if result.get("status") == "ok":
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
    return result


def _matched_bone_name(armature, bone_name):
    if not armature or armature.type != 'ARMATURE' or not bone_name:
        return ""
    folded = {bone.name.lower(): bone.name for bone in armature.data.bones}
    return folded.get(str(bone_name).lower(), "")


def _clear_msm_collision_objects(context, armature):
    if not context or not armature:
        return 0
    removed = 0
    for obj in list(context.scene.objects):
        if obj.get("gr2_msm_collision_target", "") != armature.name:
            continue
        bpy.data.objects.remove(obj, do_unlink=True)
        removed += 1
    return removed


def _create_msm_collision_objects(context, armature, script_data, clear_existing=True):
    if not context or not armature:
        return 0
    if clear_existing:
        _clear_msm_collision_objects(context, armature)
    import_scale = float(armature.get("gr2_import_scale", 0.1) or 0.1)
    created = 0
    for attach in script_data.get("attaching_data", []):
        if int(attach.get("type", 0) or 0) != 1:
            continue
        bone_name = str(attach.get("bone_name", "") or "")
        bind_bone = _matched_bone_name(armature, bone_name) if attach.get("is_attaching", False) else ""
        for sphere in attach.get("spheres", []):
            name = f"MSM Collision {int(attach.get('index', 0)):02d}.{int(sphere.get('index', 0)):02d}"
            obj = bpy.data.objects.new(name, None)
            obj.empty_display_type = 'SPHERE'
            obj.empty_display_size = max(0.01, float(sphere.get("radius", 0.0) or 0.0) * import_scale)
            context.scene.collection.objects.link(obj)
            obj.parent = armature
            if bind_bone:
                obj.parent_type = 'BONE'
                obj.parent_bone = bind_bone
            position = sphere.get("position", [0.0, 0.0, 0.0])
            obj.location = tuple(float(position[index]) * import_scale for index in range(3))
            obj["gr2_attachment_mode"] = "MSM_COLLISION"
            obj["gr2_attachment_target"] = armature.name
            obj["gr2_attachment_bone"] = bind_bone or bone_name
            obj["gr2_msm_collision_target"] = armature.name
            obj["gr2_msm_collision_type"] = int(attach.get("collision_type", 0) or 0)
            obj["gr2_msm_collision_radius"] = float(sphere.get("radius", 0.0) or 0.0)
            obj["gr2_msm_collision_position"] = json.dumps(position)
            created += 1
    return created


def _store_msm_script_data(context, armature, filepath, create_collision_spheres=True, clear_existing=True):
    script_data = gr2_game_scripts.parse_msm(filepath)
    gr2_game_scripts.store_script_json(armature, "gr2_msm_script_json", script_data)
    armature["gr2_msm_path"] = filepath
    armature["gr2_msm_base_model"] = script_data.get("base_model", "")
    armature["gr2_msm_shape_count"] = len(script_data.get("shape_data", []))
    armature["gr2_msm_attaching_count"] = len(script_data.get("attaching_data", []))

    created = 0
    if create_collision_spheres:
        created = _create_msm_collision_objects(context, armature, script_data, clear_existing=clear_existing)
        _sync_attachment_ui(context, armature)
    return script_data, created


def _store_motlist_metadata(action, entry):
    if not action:
        return
    action["gr2_motlist_mode"] = entry.get("mode", "")
    action["gr2_motlist_name"] = entry.get("script_name", "")
    action["gr2_motlist_msa_path"] = entry.get("msa_path", "")
    action["gr2_motlist_percent"] = int(entry.get("percent", 100) or 100)


def _find_action_for_motion_path(filepath, before_names=None):
    before_names = before_names or set()
    matches = [
        action for action in bpy.data.actions
        if _same_path(action.get("gr2_animation_path", ""), filepath)
    ]
    for action in matches:
        if action.name not in before_names:
            return action
    return matches[-1] if matches else None


def _source_folder_label(filepath):
    if not filepath:
        return ""
    try:
        resolved_path = os.path.abspath(bpy.path.abspath(filepath))
    except Exception:
        resolved_path = str(filepath)
    return os.path.basename(os.path.dirname(resolved_path))


def _motlist_entry_key(entry):
    msa_path = entry.get("motlist_msa_path", "") or entry.get("msa_path", "")
    try:
        msa_path = os.path.normcase(os.path.abspath(bpy.path.abspath(msa_path)))
    except Exception:
        msa_path = str(msa_path or "").lower()
    return (
        str(entry.get("motlist_mode", "") or entry.get("mode", "")).upper(),
        str(entry.get("motlist_name", "") or entry.get("script_name", "")).upper(),
        msa_path,
    )


def _motlist_playlist_payload(action, entry):
    animation_path = action.get("gr2_animation_path", "")
    return {
        "action": action.name,
        "path": animation_path,
        "folder": _source_folder_label(animation_path or entry.get("motion_path", "") or entry.get("msa_path", "")),
        "model_path": action.get("gr2_model_path", ""),
        "display_name": f"{entry.get('mode', '')} {entry.get('script_name', '')}".strip(),
        "motlist_mode": entry.get("mode", ""),
        "motlist_name": entry.get("script_name", ""),
        "motlist_msa_path": entry.get("msa_path", ""),
        "motlist_percent": int(entry.get("percent", 100) or 100),
        "duration": float(action.get("gr2_duration", 0.0)),
        "fps": int(action.get("gr2_fps", 0)),
        "source_fps": float(action.get("gr2_source_fps", 0.0)),
        "update_fps": int(action.get("gr2_update_fps", 0)),
        "oversampling": float(action.get("gr2_oversampling", 1.0)),
        "frame_start": int(action.get("gr2_frame_start", 0) or round(action.frame_range[0])),
        "frame_end": int(action.get("gr2_frame_end", 0) or round(action.frame_range[1])),
        "exact_cache": bool(action.get("gr2_exact_mesh_cache", False)),
    }


def _upsert_motlist_playlist_entry(armature, action, entry):
    if not armature or not action:
        return
    playlist = gr2_importer._armature_playlist(armature)
    entry_key = _motlist_entry_key(entry)
    existing = next(
        (playlist_entry for playlist_entry in playlist if _motlist_entry_key(playlist_entry) == entry_key),
        None,
    )
    if existing is None:
        existing = next(
            (
                playlist_entry for playlist_entry in playlist
                if playlist_entry.get("action", "") == action.name and not playlist_entry.get("motlist_name", "")
            ),
            None,
        )
    entry_payload = existing if existing is not None else {}
    entry_payload.update(_motlist_playlist_payload(action, entry))
    if existing is None:
        playlist.append(entry_payload)
    armature["gr2_animation_playlist"] = json.dumps(playlist, sort_keys=True)
    armature["gr2_playlist_ui_signature"] = ""
    if not armature.get("gr2_active_animation", ""):
        armature["gr2_active_animation"] = action.name


def _find_existing_motlist_action(armature, entry, model_path=""):
    msa_path = entry.get("msa_path", "")
    if not msa_path:
        return None
    playlist = gr2_importer._armature_playlist(armature)
    for playlist_entry in playlist:
        action_name = playlist_entry.get("action", "")
        action = bpy.data.actions.get(action_name) if action_name else None
        if action and _same_path(action.get("gr2_motlist_msa_path", ""), msa_path):
            return action
    for action in bpy.data.actions:
        if not _same_path(action.get("gr2_motlist_msa_path", ""), msa_path):
            continue
        if model_path and not _same_path(action.get("gr2_model_path", ""), model_path):
            continue
        return action
    return None


def _dedupe_motlist_playlist(armature, motlist_data):
    playlist = gr2_importer._armature_playlist(armature)
    if not playlist:
        return

    motlist_keys = [_motlist_entry_key(entry) for entry in motlist_data.get("entries", [])]
    selected_indices = set()
    deduped = []

    for motlist_key in motlist_keys:
        for index, playlist_entry in enumerate(playlist):
            if index in selected_indices:
                continue
            if _motlist_entry_key(playlist_entry) == motlist_key:
                deduped.append(playlist_entry)
                selected_indices.add(index)
                break

    for index, playlist_entry in enumerate(playlist):
        if index in selected_indices:
            continue
        playlist_key = _motlist_entry_key(playlist_entry)
        if playlist_entry.get("motlist_name", "") and playlist_key in motlist_keys:
            continue
        deduped.append(playlist_entry)

    if len(deduped) != len(playlist):
        armature["gr2_animation_playlist"] = json.dumps(deduped, sort_keys=True)
        armature["gr2_playlist_ui_signature"] = ""


def _load_motlist_data(
    context,
    armature,
    filepath,
    model_path="",
    import_animations=True,
    exact_mesh_cache=False,
    direct_pose_bake=False,
    max_fps=30,
):
    motlist_data = gr2_game_scripts.parse_motlist(filepath)
    gr2_game_scripts.store_script_json(armature, "gr2_motlist_json", motlist_data)
    armature["gr2_motlist_path"] = filepath
    armature["gr2_motlist_count"] = len(motlist_data.get("entries", []))

    imported = 0
    missing = 0
    reused = 0
    if import_animations:
        resolved_model_path = model_path or armature.get("gr2_source_path", "")
        import_scale = float(armature.get("gr2_import_scale", 0.1))
        rotate_x = float(armature.get("gr2_rotate_x", 0.0))
        pending_entries = []
        pending_paths = []
        seen_paths = set()
        for entry in motlist_data.get("entries", []):
            action = _find_existing_motlist_action(armature, entry, resolved_model_path)
            if action:
                _store_motlist_metadata(action, entry)
                _upsert_motlist_playlist_entry(armature, action, entry)
                reused += 1
                continue
            motion_path = entry.get("motion_path", "")
            if not motion_path or not os.path.exists(motion_path):
                missing += 1
                continue
            pending_entries.append(entry)
            try:
                motion_key = os.path.normcase(os.path.abspath(bpy.path.abspath(motion_path)))
            except Exception:
                motion_key = str(motion_path).lower()
            if motion_key not in seen_paths:
                seen_paths.add(motion_key)
                pending_paths.append(motion_path)

        if pending_paths:
            before_names = {action.name for action in bpy.data.actions}
            result = gr2_importer.import_gr2_animations(
                context,
                pending_paths,
                armature=armature,
                model_path=resolved_model_path,
                import_scale=import_scale,
                rotate_x=rotate_x,
                exact_mesh_cache=exact_mesh_cache,
                direct_pose_bake=direct_pose_bake,
                max_fps=max_fps if int(max_fps or 0) > 0 else None,
                error_callback=lambda message: _notice(
                    context,
                    message,
                    icon='ERROR',
                ),
            )
            if 'FINISHED' in result:
                for entry in pending_entries:
                    motion_path = entry.get("motion_path", "")
                    action = _find_action_for_motion_path(motion_path, before_names)
                    if not action:
                        continue
                    _store_motlist_metadata(action, entry)
                    _upsert_motlist_playlist_entry(armature, action, entry)
                    imported += 1
        if imported or reused:
            _dedupe_motlist_playlist(armature, motlist_data)
            _sync_playlist_ui(armature, select_action=armature.get("gr2_active_animation", ""))

    return {
        "data": motlist_data,
        "imported": imported,
        "missing": missing,
        "reused": reused,
    }


def _new_armatures_for_import(context, filepath, before_names):
    return [
        obj for obj in context.scene.objects
        if (
            obj.name not in before_names
            and obj.type == 'ARMATURE'
            and _same_path(obj.get("gr2_source_path", ""), filepath)
        )
    ]


def _clear_mount_attachment_marker(obj, expected_target=""):
    if not obj:
        return
    if expected_target and obj.get("gr2_attachment_target", "") != expected_target:
        return
    for key in (
        "gr2_attachment_target",
        "gr2_attachment_path",
        "gr2_attachment_bone",
        "gr2_attachment_mode",
        "gr2_mount_attachment",
        "gr2_attachment_compensates_armature_scale",
        "gr2_attachment_socket_corrected",
        "gr2_attachment_socket_bone",
        "gr2_attachment_socket_matrix4x4",
        "gr2_attachment_snap_to_bone",
    ):
        if key in obj:
            del obj[key]


def _detach_armature_from_mount(obj, expected_target=""):
    if not obj or obj.type != 'ARMATURE':
        return False
    world_matrix = obj.matrix_world.copy()
    obj.parent = None
    obj.parent_type = 'OBJECT'
    obj.parent_bone = ""
    obj.matrix_world = world_matrix
    _clear_mount_attachment_marker(obj, expected_target)
    return True


def _motion_key(value):
    if not value:
        return ""
    text = str(value).replace("\\", "/").strip()
    if not text:
        return ""
    basename = os.path.basename(text)
    stem = os.path.splitext(basename)[0] or basename
    return stem.strip().lower()


def _append_motion_key(keys, value, include_label_tokens=False):
    key = _motion_key(value)
    if key and key not in keys:
        keys.append(key)
    if include_label_tokens and " " in key:
        token = key.split()[-1].strip()
        if token and token not in keys:
            keys.append(token)


def _rider_mount_motion_directories(rider_armature):
    if not rider_armature or rider_armature.type != 'ARMATURE':
        return []
    source_path = rider_armature.get("gr2_source_path", "")
    if not source_path:
        return []
    try:
        base_dir = os.path.dirname(os.path.abspath(bpy.path.abspath(source_path)))
    except Exception:
        base_dir = os.path.dirname(str(source_path))
    directories = []
    for folder_name in _MOUNT_RIDER_MOTION_FOLDERS:
        directory = os.path.join(base_dir, folder_name)
        if os.path.isdir(directory):
            directories.append(directory)
    return directories


def _rider_mount_motion_files(rider_armature):
    priority = {name: index for index, name in enumerate(_MOUNT_RIDER_FALLBACK_MOTIONS)}
    for directory in _rider_mount_motion_directories(rider_armature):
        filepaths = [
            os.path.join(directory, name)
            for name in os.listdir(directory)
            if os.path.splitext(name)[1].lower() == ".gr2"
        ]
        if filepaths:
            return sorted(filepaths, key=lambda path: (priority.get(_motion_key(path), len(priority)), _motion_key(path)))
    return []


def _action_for_animation_path(armature, filepath):
    if not armature or not filepath:
        return None
    for entry in gr2_importer._armature_playlist(armature):
        action_name = entry.get("action", "")
        action = bpy.data.actions.get(action_name) if action_name else None
        entry_path = entry.get("path", "") or (action.get("gr2_animation_path", "") if action else "")
        if action and _same_path(entry_path, filepath):
            return action

    model_path = armature.get("gr2_source_path", "")
    for action in bpy.data.actions:
        if not _same_path(action.get("gr2_animation_path", ""), filepath):
            continue
        action_model_path = action.get("gr2_model_path", "")
        if model_path and action_model_path and not _same_path(action_model_path, model_path):
            continue
        return action
    return None


def _import_rider_mount_animations(context, rider_armature):
    filepaths = _rider_mount_motion_files(rider_armature)
    if not filepaths:
        return {"imported": 0, "reused": 0, "total": 0}

    imported = 0
    reused = 0
    active_action = rider_armature.get("gr2_active_animation", "")
    model_path = rider_armature.get("gr2_source_path", "")
    import_scale = float(rider_armature.get("gr2_import_scale", 0.1))
    rotate_x = float(rider_armature.get("gr2_rotate_x", 0.0))

    pending_filepaths = []
    for filepath in filepaths:
        if _action_for_animation_path(rider_armature, filepath):
            reused += 1
            continue
        pending_filepaths.append(filepath)

    if pending_filepaths:
        before_names = {action.name for action in bpy.data.actions}
        result = gr2_importer.import_gr2_animations(
            context,
            pending_filepaths,
            armature=rider_armature,
            model_path=model_path,
            import_scale=import_scale,
            rotate_x=rotate_x,
            exact_mesh_cache=False,
            direct_pose_bake=False,
            max_fps=30,
            error_callback=lambda message: _notice(
                context,
                message,
                icon='ERROR',
            ),
        )
        if 'FINISHED' in result:
            for filepath in pending_filepaths:
                if _find_action_for_motion_path(filepath, before_names):
                    imported += 1

    if imported or reused:
        _sync_playlist_ui(rider_armature, select_action=active_action or rider_armature.get("gr2_active_animation", ""))
    return {"imported": imported, "reused": reused, "total": len(filepaths)}


def _mount_motion_keys(action_name="", action_path="", display_name=""):
    keys = []
    action = bpy.data.actions.get(action_name) if action_name else None
    _append_motion_key(keys, display_name, include_label_tokens=True)
    _append_motion_key(keys, action.get("gr2_motlist_name", "") if action else "")
    _append_motion_key(keys, action_path)
    _append_motion_key(keys, action.get("gr2_animation_path", "") if action else "")
    _append_motion_key(keys, action_name)
    return keys


def _rider_motion_action_for_keys(rider_armature, motion_keys):
    if not rider_armature or not motion_keys:
        return None

    candidates = []
    seen = set()
    for entry in gr2_importer._armature_playlist(rider_armature):
        action_name = entry.get("action", "")
        action = bpy.data.actions.get(action_name) if action_name else None
        if action and action.name not in seen:
            candidates.append((action, entry))
            seen.add(action.name)

    model_path = rider_armature.get("gr2_source_path", "")
    for action in bpy.data.actions:
        if action.name in seen or not action.get("gr2_animation_path", ""):
            continue
        action_model_path = action.get("gr2_model_path", "")
        if model_path and action_model_path and not _same_path(action_model_path, model_path):
            continue
        candidates.append((action, {}))
        seen.add(action.name)

    for motion_key in motion_keys:
        fallback = None
        for action, entry in candidates:
            path = entry.get("path", "") or action.get("gr2_animation_path", "")
            key = _motion_key(path) or _motion_key(action.get("gr2_motlist_name", "")) or _motion_key(action.name)
            if key != motion_key:
                continue
            folder = (entry.get("folder", "") or _source_folder_label(path)).lower()
            if folder in _MOUNT_RIDER_MOTION_FOLDERS:
                return action
            if fallback is None:
                fallback = action
        if fallback is not None:
            return fallback
    return None


def _apply_mount_rider_motion(context, mount_armature, action_name="", action_path="", display_name=""):
    if not mount_armature or not mount_armature.get("gr2_mount_attachment", False):
        return None
    rider_name = mount_armature.get("gr2_attachment_target", "")
    rider_armature = bpy.data.objects.get(rider_name) if rider_name else None
    if not rider_armature or rider_armature.type != 'ARMATURE':
        return None
    if rider_armature.parent != mount_armature or rider_armature.parent_type != 'BONE':
        return None

    _import_rider_mount_animations(context, rider_armature)
    motion_keys = _mount_motion_keys(action_name, action_path, display_name)
    action = _rider_motion_action_for_keys(rider_armature, motion_keys)
    if not action:
        return None

    scene = context.scene
    scene_fps = int(scene.render.fps)
    scene_fps_base = float(scene.render.fps_base)
    result = gr2_importer.apply_gr2_animation(
        context,
        rider_armature,
        action.name,
        sync_frame_range=False,
    )
    if 'FINISHED' not in result:
        return None
    scene.render.fps = scene_fps
    scene.render.fps_base = scene_fps_base
    _sync_playlist_ui(rider_armature, select_action=action.name)
    return action


class GR2_OT_copy_text(bpy.types.Operator):
    """Copy a GR2 UI value to the clipboard"""
    bl_idname = "gr2.copy_text"
    bl_label = "Copy GR2 Text"
    bl_options = {'REGISTER'}

    label: StringProperty(
        name="Label",
        default="Text",
        options={'HIDDEN'},
    )
    value: StringProperty(
        name="Value",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def description(cls, context, properties):
        label = getattr(properties, "label", "") or "Text"
        value = getattr(properties, "value", "") or ""
        if value:
            return f"{label}\n{value}\n\nClick to copy."
        return f"{label}\nNo value"

    def execute(self, context):
        context.window_manager.clipboard = self.value or ""
        _operator_notice(self, context, f"Copied {self.label or 'text'}", icon='COPYDOWN')
        return {'FINISHED'}


class GR2_OT_open_path_location(bpy.types.Operator):
    """Open a GR2 file location in the OS file browser"""
    bl_idname = "gr2.open_path_location"
    bl_label = "Open GR2 Location"
    bl_options = {'REGISTER'}

    filepath: StringProperty(
        name="Path",
        default="",
        subtype='FILE_PATH',
        options={'HIDDEN'},
    )

    @classmethod
    def description(cls, context, properties):
        filepath = getattr(properties, "filepath", "") or ""
        if filepath:
            return f"Open file location\n{filepath}"
        return "Open file location"

    def execute(self, context):
        raw_path = (self.filepath or "").strip()
        if not raw_path:
            self.report({'ERROR'}, "No path available")
            return {'CANCELLED'}
        path = os.path.normpath(bpy.path.abspath(raw_path))

        open_path = path if os.path.isdir(path) else os.path.dirname(path)
        if not open_path or not os.path.isdir(open_path):
            self.report({'ERROR'}, f"Location does not exist: {open_path or path}")
            return {'CANCELLED'}

        try:
            if os.name == "nt":
                if os.path.isfile(path):
                    subprocess.Popen(["explorer", f"/select,{path}"])
                else:
                    os.startfile(open_path)  # noqa: S606
            else:
                bpy.ops.wm.path_open(filepath=open_path)
        except Exception as exc:
            self.report({'ERROR'}, f"Failed to open location: {exc}")
            return {'CANCELLED'}

        _operator_notice(self, context, "Opened GR2 location", icon='FILE_FOLDER')
        return {'FINISHED'}

class GR2_OT_import(bpy.types.Operator, ImportHelper):
    """Import a Granny GR2 file"""
    bl_idname = "import_scene.gr2"
    bl_label = "Import GR2"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2;*.grn",
        options={'HIDDEN'},
    )

    import_scale: FloatProperty(
        name="Scale",
        description="Scale factor for imported geometry",
        default=0.1,
        min=0.001,
        max=1000.0,
    )

    import_meshes: BoolProperty(
        name="Import Meshes",
        description="Import mesh geometry",
        default=True,
    )

    import_skeletons: BoolProperty(
        name="Import Skeletons",
        description="Import skeleton/armature data",
        default=True,
    )

    import_animations: BoolProperty(
        name="Import Animations",
        description="Import animation data",
        default=True,
    )

    embedded_exact_mesh_cache: BoolProperty(
        name="Legacy Embedded Mesh Cache",
        description="Compatibility flag; embedded animations now use fast runtime exact playback and ignore this setting",
        default=False,
    )

    import_materials: BoolProperty(
        name="Import Materials",
        description="Import material definitions",
        default=True,
    )

    flip_uv_v: BoolProperty(
        name="Flip UV V",
        description="Flip V coordinate of UV maps (common for DirectX textures)",
        default=True,
    )

    rotate_x: bpy.props.FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees (try 90 if model is sideways)",
        default=0.0,
    )

    placement_location: FloatVectorProperty(
        name="Position",
        description="Additional Granny placement offset applied to imported root objects",
        size=3,
        subtype='TRANSLATION',
        default=(0.0, 0.0, 0.0),
    )

    placement_rotation: FloatVectorProperty(
        name="Orientation",
        description="Additional Blender object orientation applied to imported root objects",
        size=3,
        subtype='EULER',
        unit='ROTATION',
        default=gr2_importer.DEFAULT_PLACEMENT_ROTATION,
    )

    placement_scale: FloatVectorProperty(
        name="Placement Scale",
        description="Additional Granny placement scale applied to imported root objects",
        size=3,
        subtype='XYZ',
        default=(1.0, 1.0, 1.0),
        min=0.0001,
    )

    apply_model_initial_placement: BoolProperty(
        name="Apply Granny Initial Placement",
        description="Apply the model instance InitialPlacement matrix stored in the GR2 file",
        default=False,
    )

    load_companion_msm: BoolProperty(
        name="Load Companion MSM",
        description="Parse the matching game .msm script after import and create attachment/collision previews",
        default=True,
    )

    load_companion_motlist: BoolProperty(
        name="Load Companion Motlist",
        description="Import motions from motlist.txt next to the imported model and populate the playlist",
        default=True,
    )

    companion_motlist_exact_mesh_cache: BoolProperty(
        name="Motlist Exact Mesh Cache",
        description="Bake exact mesh-cache shape keys for automatically imported motlist motions",
        default=False,
    )

    def execute(self, context):
        before_object_names = {obj.name for obj in context.scene.objects}
        result = gr2_importer.import_gr2(
            context,
            self.filepath,
            import_scale=self.import_scale,
            import_meshes=self.import_meshes,
            import_skeletons=self.import_skeletons,
            import_animations=self.import_animations,
            embedded_exact_mesh_cache=self.embedded_exact_mesh_cache,
            import_materials=self.import_materials,
            flip_uv_v=self.flip_uv_v,
            rotate_x=self.rotate_x,
            placement_location=self.placement_location,
            placement_rotation=self.placement_rotation,
            placement_scale=self.placement_scale,
            apply_model_initial_placement=self.apply_model_initial_placement,
            error_callback=lambda message: self.report(
                {'ERROR'},
                message,
            ),
        )
        if 'FINISHED' in result:
            imported_armatures = [
                obj for obj in context.scene.objects
                if (
                    obj.name not in before_object_names
                    and obj.type == 'ARMATURE'
                    and _same_path(obj.get("gr2_source_path", ""), self.filepath)
                )
            ]
            repaired = False
            loaded_msm = False
            imported_motlist = 0
            reused_motlist = 0
            for armature in imported_armatures:
                _sync_asset_ui_after_scene_change(context, armature)
                repair_result = _repair_gr2_textures_when_missing(context, armature)
                repaired = bool(
                    repair_result
                    and repair_result.get("status") == "ok"
                    and (
                        repair_result.get("textures_created", 0)
                        or repair_result.get("materials_assigned", 0)
                    )
                ) or repaired
                if self.load_companion_msm:
                    companion_msm = gr2_game_scripts.find_companion_msm(armature.get("gr2_source_path", ""))
                    if companion_msm:
                        try:
                            _store_msm_script_data(
                                context,
                                armature,
                                companion_msm,
                                create_collision_spheres=True,
                                clear_existing=True,
                            )
                        except Exception as exc:
                            self.report({'WARNING'}, f"MSM parse failed: {exc}")
                        else:
                            loaded_msm = True
                if self.load_companion_motlist:
                    companion_motlist = gr2_game_scripts.find_companion_motlist(armature.get("gr2_source_path", ""))
                    if companion_motlist:
                        try:
                            motlist_result = _load_motlist_data(
                                context,
                                armature,
                                companion_motlist,
                                model_path=armature.get("gr2_source_path", ""),
                                import_animations=True,
                                exact_mesh_cache=self.companion_motlist_exact_mesh_cache,
                            )
                        except Exception as exc:
                            self.report({'WARNING'}, f"Motlist load failed: {exc}")
                        else:
                            imported_motlist += int(motlist_result.get("imported", 0) or 0)
                            reused_motlist += int(motlist_result.get("reused", 0) or 0)
            message = f"Imported {os.path.basename(self.filepath)}"
            if repaired:
                message += " with embedded textures"
            if loaded_msm:
                message += " + MSM"
            motlist_total = imported_motlist + reused_motlist
            if motlist_total:
                message += f" + {motlist_total} motlist motions"
            _operator_notice(self, context, message, icon='IMPORT')
        return result

    def invoke(self, context, event):
        _set_file_browser_directory(self)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Transform", icon='ORIENTATION_GLOBAL')
        box.prop(self, "import_scale")
        box.prop(self, "rotate_x")

        box = layout.box()
        box.label(text="Placement", icon='EMPTY_ARROWS')
        box.prop(self, "placement_location")
        box.prop(self, "placement_rotation")
        box.prop(self, "placement_scale")
        box.prop(self, "apply_model_initial_placement")

        box = layout.box()
        box.label(text="Import Options", icon='IMPORT')
        box.prop(self, "import_meshes")
        box.prop(self, "import_skeletons")
        box.prop(self, "import_animations")
        box.prop(self, "import_materials")
        box.prop(self, "load_companion_msm")
        box.prop(self, "load_companion_motlist")
        if self.load_companion_motlist:
            box.prop(self, "companion_motlist_exact_mesh_cache")

        box = layout.box()
        box.label(text="UV Options", icon='UV')
        box.prop(self, "flip_uv_v")


class GR2_OT_import_animation(bpy.types.Operator, ImportHelper):
    """Import a GR2 animation onto an existing armature"""
    bl_idname = "import_scene.gr2_animation"
    bl_label = "Import GR2 Animation"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2;*.grn",
        options={'HIDDEN'},
    )

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature to receive the baked GR2 animation",
        default="",
    )

    model_path: StringProperty(
        name="Model GR2",
        description="Source model GR2 used to bind the animation; defaults to the target armature's imported GR2 path",
        default="",
        subtype='FILE_PATH',
    )

    use_armature_settings: BoolProperty(
        name="Use Armature Import Settings",
        description="Use scale and axis settings stored on the imported GR2 armature",
        default=True,
    )

    import_scale: FloatProperty(
        name="Scale",
        description="Scale factor used when the target armature has no stored GR2 import scale",
        default=0.1,
        min=0.001,
        max=1000.0,
    )

    rotate_x: FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees when not using armature settings",
        default=0.0,
    )

    exact_mesh_cache: BoolProperty(
        name="Exact Mesh Cache",
        description="Slow: bake Granny runtime skinning to shape keys for exact visual playback",
        default=False,
    )

    fast_pose_bake: BoolProperty(
        name="Fast Pose Bake",
        description="Experimental: bake poses directly instead of using Blender constraint baking",
        default=False,
    )

    max_fps: IntProperty(
        name="Max FPS",
        description="Limit imported keyframes; 0 keeps the animation source rate",
        default=0,
        min=0,
        max=240,
    )

    def execute(self, context):
        armature = None
        if self.target_armature:
            obj = bpy.data.objects.get(self.target_armature)
            if obj and obj.type == 'ARMATURE':
                armature = obj

        kwargs = {
            "armature": armature,
            "model_path": self.model_path,
            "exact_mesh_cache": self.exact_mesh_cache,
            "direct_pose_bake": self.fast_pose_bake,
            "max_fps": self.max_fps if self.max_fps > 0 else None,
            "error_callback": lambda message: self.report(
                {'ERROR'},
                message,
            ),
        }
        if not self.use_armature_settings:
            kwargs["import_scale"] = self.import_scale
            kwargs["rotate_x"] = self.rotate_x

        result = gr2_importer.import_gr2_animation(context, self.filepath, **kwargs)
        if 'FINISHED' in result:
            if armature:
                _sync_playlist_ui(armature, select_action=armature.get("gr2_active_animation", ""))
            _operator_notice(self, context, f"Imported animation {os.path.basename(self.filepath)}", icon='ACTION')
        return result

    def invoke(self, context, event):
        active = context.view_layer.objects.active
        if active and active.type == 'ARMATURE':
            self.target_armature = active.name
            self.model_path = active.get("gr2_source_path", "")
        _set_file_browser_directory(self)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Binding", icon='ARMATURE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "model_path")
        box.prop(self, "use_armature_settings")
        box.prop(self, "fast_pose_bake")
        box.prop(self, "max_fps")
        box.prop(self, "exact_mesh_cache")

        if not self.use_armature_settings:
            box = layout.box()
            box.label(text="Transform", icon='ORIENTATION_GLOBAL')
            box.prop(self, "import_scale")
            box.prop(self, "rotate_x")


class GR2_OT_import_animations(bpy.types.Operator, ImportHelper):
    """Import multiple GR2 animations onto an existing armature"""
    bl_idname = "import_scene.gr2_animations"
    bl_label = "Import GR2 Animations"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2;*.grn",
        options={'HIDDEN'},
    )

    files: CollectionProperty(type=bpy.types.OperatorFileListElement)
    directory: StringProperty(subtype='DIR_PATH')

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature to receive the baked GR2 animations",
        default="",
    )

    model_path: StringProperty(
        name="Model GR2",
        description="Source model GR2 used to bind the animation; defaults to the target armature's imported GR2 path",
        default="",
        subtype='FILE_PATH',
    )

    use_armature_settings: BoolProperty(
        name="Use Armature Import Settings",
        description="Use scale and axis settings stored on the imported GR2 armature",
        default=True,
    )

    import_scale: FloatProperty(
        name="Scale",
        description="Scale factor used when the target armature has no stored GR2 import scale",
        default=0.1,
        min=0.001,
        max=1000.0,
    )

    rotate_x: FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees when not using armature settings",
        default=0.0,
    )

    exact_mesh_cache: BoolProperty(
        name="Exact Mesh Cache",
        description="Slow: bake Granny runtime skinning to shape keys for exact visual playback",
        default=False,
    )

    fast_pose_bake: BoolProperty(
        name="Fast Pose Bake",
        description="Experimental: bake poses directly instead of using Blender constraint baking",
        default=False,
    )

    max_fps: IntProperty(
        name="Max FPS",
        description="Limit imported keyframes; 0 keeps the animation source rate",
        default=30,
        min=0,
        max=240,
    )

    def execute(self, context):
        filepaths = [
            os.path.join(self.directory, file.name)
            for file in self.files
            if file.name
        ]
        if not filepaths and self.filepath:
            filepaths = [self.filepath]
        if not filepaths:
            self.report({'ERROR'}, "No GR2 animation files selected")
            return {'CANCELLED'}

        armature = _resolve_armature(self.target_armature, context)
        kwargs = {
            "armature": armature,
            "model_path": self.model_path,
            "exact_mesh_cache": self.exact_mesh_cache,
            "direct_pose_bake": self.fast_pose_bake,
            "max_fps": self.max_fps if self.max_fps > 0 else None,
            "error_callback": lambda message: self.report(
                {'ERROR'},
                message,
            ),
        }
        if not self.use_armature_settings:
            kwargs["import_scale"] = self.import_scale
            kwargs["rotate_x"] = self.rotate_x

        result = gr2_importer.import_gr2_animations(context, filepaths, **kwargs)
        if 'FINISHED' in result:
            if armature:
                _sync_playlist_ui(armature, select_action=armature.get("gr2_active_animation", ""))
            _operator_notice(self, context, f"Imported {len(filepaths)} GR2 animation file(s)", icon='SEQUENCE')
        return result

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
            self.model_path = armature.get("gr2_source_path", "")
        _set_file_browser_directory(self)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Binding", icon='ARMATURE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "model_path")
        box.prop(self, "use_armature_settings")
        box.prop(self, "fast_pose_bake")
        box.prop(self, "max_fps")
        box.prop(self, "exact_mesh_cache")

        if not self.use_armature_settings:
            box = layout.box()
            box.label(text="Transform", icon='ORIENTATION_GLOBAL')
            box.prop(self, "import_scale")
            box.prop(self, "rotate_x")


class GR2_OT_import_animation_folder(bpy.types.Operator):
    """Import every GR2 animation found in a selected folder"""
    bl_idname = "import_scene.gr2_animation_folder"
    bl_label = "Import GR2 Animation Folder"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    directory: StringProperty(
        name="Animation Folder",
        description="Folder containing GR2 animation files",
        default="",
        subtype='DIR_PATH',
    )

    filter_folder: BoolProperty(
        default=True,
        options={'HIDDEN'},
    )

    file_pattern: StringProperty(
        name="File Pattern",
        description="Semicolon-separated file patterns to import",
        default="*.gr2;*.grn",
    )

    recursive: BoolProperty(
        name="Include Subfolders",
        description="Scan child folders recursively",
        default=False,
    )

    skip_model_file: BoolProperty(
        name="Skip Model GR2",
        description="Do not import the source model GR2 if it appears in the selected folder",
        default=True,
    )

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature to receive the baked GR2 animations",
        default="",
    )

    model_path: StringProperty(
        name="Model GR2",
        description="Source model GR2 used to bind the animation; defaults to the target armature's imported GR2 path",
        default="",
        subtype='FILE_PATH',
    )

    use_armature_settings: BoolProperty(
        name="Use Armature Import Settings",
        description="Use scale and axis settings stored on the imported GR2 armature",
        default=True,
    )

    import_scale: FloatProperty(
        name="Scale",
        description="Scale factor used when the target armature has no stored GR2 import scale",
        default=0.1,
        min=0.001,
        max=1000.0,
    )

    rotate_x: FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees when not using armature settings",
        default=0.0,
    )

    exact_mesh_cache: BoolProperty(
        name="Exact Mesh Cache",
        description="Slow: bake Granny runtime skinning to shape keys for exact visual playback",
        default=False,
    )

    fast_pose_bake: BoolProperty(
        name="Fast Pose Bake",
        description="Experimental: bake poses directly instead of using Blender constraint baking",
        default=False,
    )

    max_fps: IntProperty(
        name="Max FPS",
        description="Limit imported keyframes; 0 keeps the animation source rate",
        default=30,
        min=0,
        max=240,
    )

    def _scan_folder(self):
        directory = os.path.abspath(bpy.path.abspath(self.directory or ""))
        if not os.path.isdir(directory):
            return []

        patterns = [
            pattern.strip().lower()
            for pattern in self.file_pattern.split(";")
            if pattern.strip()
        ]
        if not patterns:
            patterns = ["*.gr2", "*.grn"]

        def matches(filename):
            filename = filename.lower()
            return any(fnmatch.fnmatch(filename, pattern) for pattern in patterns)

        filepaths = []
        if self.recursive:
            for root, _dirs, files in os.walk(directory):
                for filename in files:
                    if matches(filename):
                        filepaths.append(os.path.join(root, filename))
        else:
            for filename in os.listdir(directory):
                filepath = os.path.join(directory, filename)
                if os.path.isfile(filepath) and matches(filename):
                    filepaths.append(filepath)

        if self.skip_model_file and self.model_path:
            filepaths = [
                filepath for filepath in filepaths
                if not _same_path(filepath, self.model_path)
            ]

        return sorted(filepaths, key=lambda path: os.path.normcase(path))

    def execute(self, context):
        directory = os.path.abspath(bpy.path.abspath(self.directory or ""))
        if not os.path.isdir(directory):
            self.report({'ERROR'}, "Select a valid animation folder")
            return {'CANCELLED'}

        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        if not self.model_path:
            self.model_path = armature.get("gr2_source_path", "")

        filepaths = self._scan_folder()
        if not filepaths:
            self.report({'ERROR'}, "No matching GR2 animation files found")
            return {'CANCELLED'}

        kwargs = {
            "armature": armature,
            "model_path": self.model_path,
            "exact_mesh_cache": self.exact_mesh_cache,
            "direct_pose_bake": self.fast_pose_bake,
            "max_fps": self.max_fps if self.max_fps > 0 else None,
            "error_callback": lambda message: self.report(
                {'ERROR'},
                message,
            ),
        }
        if not self.use_armature_settings:
            kwargs["import_scale"] = self.import_scale
            kwargs["rotate_x"] = self.rotate_x

        result = gr2_importer.import_gr2_animations(context, filepaths, **kwargs)
        if 'FINISHED' in result:
            _sync_playlist_ui(armature, select_action=armature.get("gr2_active_animation", ""))
            self.report({'INFO'}, f"Imported GR2 animations from {len(filepaths)} file(s)")
            _notice(context, f"Imported {len(filepaths)} GR2 animation file(s) from folder", icon='SEQUENCE')
        return result

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
            self.model_path = armature.get("gr2_source_path", "")
        _set_file_browser_directory(self)
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Folder Scan", icon='FILE_FOLDER')
        box.prop(self, "directory")
        box.prop(self, "file_pattern")
        box.prop(self, "recursive")
        box.prop(self, "skip_model_file")

        box = layout.box()
        box.label(text="Binding", icon='ARMATURE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "model_path")
        box.prop(self, "use_armature_settings")
        box.prop(self, "fast_pose_bake")
        box.prop(self, "max_fps")
        box.prop(self, "exact_mesh_cache")

        if not self.use_armature_settings:
            box = layout.box()
            box.label(text="Transform", icon='ORIENTATION_GLOBAL')
            box.prop(self, "import_scale")
            box.prop(self, "rotate_x")


class GR2_OT_import_attachment(bpy.types.Operator, ImportHelper):
    """Import a GR2 armor, hair, or item attachment"""
    bl_idname = "import_scene.gr2_attachment"
    bl_label = "Import GR2 Attachment"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2;*.grn",
        options={'HIDDEN'},
    )

    attachment_mode: EnumProperty(
        name="Mode",
        description="How to attach the imported GR2",
        items=[
            ('AUTO', "Auto", "Use skinned binding when the GR2 has a skeleton, otherwise import as a rigid item attachment"),
            ('SKINNED', "Skinned Armor/Hair", "Bind mesh weights to the target armature by matching Granny bone names"),
            ('BONE', "Bone Item", "Parent the imported object to a target bone as a rigid item"),
            ('OBJECT', "Loose Object", "Import as an independent object with optional placement"),
        ],
        default='AUTO',
    )

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that receives the attachment",
        default="",
    )

    parent_bone: EnumProperty(
        name="Parent Bone",
        description="Bone used for rigid item attachments",
        items=_attachment_import_bone_items,
    )

    import_scale: FloatProperty(
        name="Scale",
        description="Scale factor for imported attachment geometry",
        default=0.1,
        min=0.001,
        max=1000.0,
    )

    rotate_x: FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees",
        default=0.0,
    )

    import_materials: BoolProperty(
        name="Import Materials",
        description="Import material definitions",
        default=True,
    )

    flip_uv_v: BoolProperty(
        name="Flip UV V",
        description="Flip V coordinate of UV maps",
        default=True,
    )

    placement_location: FloatVectorProperty(
        name="Position",
        description="Attachment placement offset",
        size=3,
        subtype='TRANSLATION',
        default=(0.0, 0.0, 0.0),
    )

    placement_rotation: FloatVectorProperty(
        name="Orientation",
        description="Attachment placement orientation",
        size=3,
        subtype='EULER',
        unit='ROTATION',
        default=(0.0, 0.0, 0.0),
    )

    placement_scale: FloatVectorProperty(
        name="Placement Scale",
        description="Attachment placement scale",
        size=3,
        subtype='XYZ',
        default=(1.0, 1.0, 1.0),
        min=0.0001,
    )

    apply_model_initial_placement: BoolProperty(
        name="Apply Granny Initial Placement",
        description="Apply the model instance InitialPlacement matrix stored in the GR2 file",
        default=False,
    )

    def _import_mount_attachment(self, context, rider_armature):
        before_names = {obj.name for obj in context.scene.objects}
        result = bpy.ops.import_scene.gr2(
            filepath=self.filepath,
            import_scale=self.import_scale,
            import_meshes=True,
            import_skeletons=True,
            import_animations=False,
            embedded_exact_mesh_cache=False,
            import_materials=self.import_materials,
            flip_uv_v=self.flip_uv_v,
            rotate_x=self.rotate_x,
            placement_location=self.placement_location,
            placement_rotation=self.placement_rotation,
            placement_scale=self.placement_scale,
            apply_model_initial_placement=self.apply_model_initial_placement,
            load_companion_msm=True,
            load_companion_motlist=True,
            companion_motlist_exact_mesh_cache=False,
        )
        if 'FINISHED' not in result:
            return result

        mount_armatures = _new_armatures_for_import(context, self.filepath, before_names)
        mount_armature = mount_armatures[-1] if mount_armatures else None
        if not mount_armature:
            self.report({'WARNING'}, "Mount imported, but no mount armature was found")
            return result

        mount_armature["gr2_attachment_mode"] = "MOUNT"
        mount_armature["gr2_attachment_path"] = self.filepath
        mount_armature["gr2_mount_attachment"] = True

        if rider_armature and rider_armature.type == 'ARMATURE':
            mount_armature["gr2_attachment_target"] = rider_armature.name
            saddle_bone = _preferred_attachment_bone(mount_armature, rider_armature.get("gr2_source_path", ""))
            if saddle_bone:
                if "gr2_mount_attachment" in rider_armature:
                    del rider_armature["gr2_mount_attachment"]
                rider_armature["gr2_attachment_target"] = mount_armature.name
                rider_armature["gr2_attachment_path"] = rider_armature.get("gr2_source_path", "")
                ok, message = _snap_attachment_to_bone(context, rider_armature, saddle_bone)
                if ok:
                    _notice(context, message, icon='ARMATURE_DATA')
            active_mount_action = mount_armature.get("gr2_active_animation", "")
            active_action = bpy.data.actions.get(active_mount_action) if active_mount_action else None
            linked_action = _apply_mount_rider_motion(
                context,
                mount_armature,
                action_name=active_mount_action,
                action_path=active_action.get("gr2_animation_path", "") if active_action else "",
                display_name=active_mount_action,
            )
            if not linked_action:
                _apply_mount_rider_motion(context, mount_armature, action_name="wait", display_name="wait")
            _sync_attachment_ui(context, rider_armature)
        _sync_attachment_ui(context, mount_armature)
        _sync_asset_ui_after_scene_change(context, mount_armature)
        _operator_notice(
            self,
            context,
            f"Imported mount {os.path.basename(self.filepath)}",
            icon='OUTLINER_OB_ARMATURE',
        )
        return result

    def execute(self, context):
        armature = _resolve_attachment_armature(self.target_armature, context)
        if _looks_like_mount_path(self.filepath) and self.attachment_mode in {'AUTO', 'BONE'}:
            return self._import_mount_attachment(context, armature)
        armature = _attachment_target_armature_for_path(context, armature, self.filepath)

        parent_bone = "" if self.parent_bone == '__NONE__' else self.parent_bone
        if parent_bone and armature and parent_bone not in armature.data.bones:
            parent_bone = ""
        if self.attachment_mode in {'AUTO', 'BONE'} and not parent_bone:
            parent_bone = _preferred_attachment_bone(armature, self.filepath)
        if (
            self.attachment_mode in {'AUTO', 'BONE'}
            and _looks_like_hair_attachment_path(self.filepath)
            and parent_bone in _DEFAULT_RIGID_ITEM_BONES
        ):
            parent_bone = _preferred_attachment_bone(armature, self.filepath)
        before_names = {obj.name for obj in context.scene.objects}
        result = gr2_importer.import_gr2_attachment(
            context,
            self.filepath,
            armature=armature,
            parent_bone=parent_bone,
            attachment_mode=self.attachment_mode,
            import_scale=self.import_scale,
            rotate_x=self.rotate_x,
            import_materials=self.import_materials,
            flip_uv_v=self.flip_uv_v,
            placement_location=self.placement_location,
            placement_rotation=self.placement_rotation,
            placement_scale=self.placement_scale,
            apply_model_initial_placement=self.apply_model_initial_placement,
            error_callback=lambda message: self.report(
                {'ERROR'},
                message,
            ),
        )
        if 'FINISHED' in result:
            if armature:
                attachment_obj = _new_attachment_control_for_import(context, self.filepath, before_names)
                imported_mode = str(attachment_obj.get("gr2_attachment_mode", "")).upper() if attachment_obj else ""
                if attachment_obj and parent_bone and imported_mode == 'BONE':
                    ok, message = _snap_attachment_to_bone(context, attachment_obj, parent_bone)
                    if ok:
                        _notice(context, message, icon='BONE_DATA')
                _sync_attachment_ui(context, armature)
                _sync_asset_ui_after_scene_change(context, armature)
            _operator_notice(self, context, f"Imported attachment {os.path.basename(self.filepath)}", icon='LINKED')
        return result

    def invoke(self, context, event):
        armature = _active_armature(context)
        armature = _attachment_target_armature_for_path(context, armature, getattr(self, "filepath", ""))
        if armature:
            self.target_armature = armature.name
            active_pose_bone = getattr(context, "active_pose_bone", None)
            if active_pose_bone:
                try:
                    self.parent_bone = active_pose_bone.name
                except TypeError:
                    self.parent_bone = '__NONE__'
            else:
                preferred = _preferred_attachment_bone(armature, getattr(self, "filepath", ""))
                if preferred:
                    try:
                        self.parent_bone = preferred
                    except TypeError:
                        pass
        _set_file_browser_directory(self)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Attachment", icon='LINKED')
        box.prop(self, "attachment_mode")
        box.prop_search(self, "target_armature", context.scene, "objects")
        if self.attachment_mode in {'AUTO', 'BONE'}:
            box.prop(self, "parent_bone")

        box = layout.box()
        box.label(text="Transform", icon='ORIENTATION_GLOBAL')
        box.prop(self, "import_scale")
        box.prop(self, "rotate_x")

        box = layout.box()
        box.label(text="Placement", icon='EMPTY_ARROWS')
        box.prop(self, "placement_location")
        box.prop(self, "placement_rotation")
        box.prop(self, "placement_scale")
        box.prop(self, "apply_model_initial_placement")

        box = layout.box()
        box.label(text="Options", icon='IMPORT')
        box.prop(self, "import_materials")
        box.prop(self, "flip_uv_v")


class GR2_OT_load_msm_script(bpy.types.Operator):
    """Load a game MSM race script for the active GR2 model"""
    bl_idname = "gr2.load_msm_script"
    bl_label = "Load MSM Script"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: StringProperty(
        name="MSM Script",
        description="RaceDataScript .msm file to load",
        default="",
        subtype='FILE_PATH',
    )

    filter_glob: StringProperty(
        default="*.msm",
        options={'HIDDEN'},
    )

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that receives parsed MSM metadata",
        default="",
    )

    create_collision_spheres: BoolProperty(
        name="Create Collision Spheres",
        description="Create Blender empty sphere previews from MSM AttachingData collision records",
        default=True,
    )

    clear_existing: BoolProperty(
        name="Replace Existing MSM Spheres",
        description="Remove collision sphere previews previously created from an MSM script for this armature",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        filepath = bpy.path.abspath(self.filepath or "")
        if not filepath:
            filepath = gr2_game_scripts.find_companion_msm(armature.get("gr2_source_path", ""))
        if not filepath or not os.path.exists(filepath):
            self.report({'ERROR'}, "MSM script not found")
            return {'CANCELLED'}

        try:
            script_data, created = _store_msm_script_data(
                context,
                armature,
                filepath,
                create_collision_spheres=self.create_collision_spheres,
                clear_existing=self.clear_existing,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"MSM parse failed: {exc}")
            traceback.print_exc()
            return {'CANCELLED'}

        _operator_notice(
            self,
            context,
            (
                f"Loaded MSM {os.path.basename(filepath)} "
                f"({len(script_data.get('shape_data', []))} shape, "
                f"{len(script_data.get('attaching_data', []))} attach, {created} sphere)"
            ),
            icon='SCRIPT',
        )
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
            if not self.filepath:
                companion = gr2_game_scripts.find_companion_msm(armature.get("gr2_source_path", ""))
                if companion:
                    self.filepath = companion
                    return self.execute(context)
        _set_file_browser_directory(self)
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop(self, "create_collision_spheres")
        layout.prop(self, "clear_existing")


class GR2_OT_load_motlist(bpy.types.Operator):
    """Load game motlist.txt and import the referenced GR2 motion files"""
    bl_idname = "gr2.load_motlist"
    bl_label = "Load Motlist"
    bl_options = {'REGISTER', 'UNDO'}

    filepath: StringProperty(
        name="Motlist",
        description="motlist.txt file to load",
        default="",
        subtype='FILE_PATH',
    )

    filter_glob: StringProperty(
        default="*.txt",
        options={'HIDDEN'},
    )

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that receives the motlist animations",
        default="",
    )

    model_path: StringProperty(
        name="Model GR2",
        description="Source model GR2 used to bind the motions",
        default="",
        subtype='FILE_PATH',
    )

    import_animations: BoolProperty(
        name="Import Animations",
        description="Import the GR2 files referenced by the motlist MSA scripts",
        default=True,
    )

    exact_mesh_cache: BoolProperty(
        name="Exact Mesh Cache",
        description="Slow: bake Granny runtime skinning to shape keys while importing motlist animations",
        default=False,
    )
    fast_pose_bake: BoolProperty(
        name="Fast Pose Bake",
        description="Experimental: bake poses directly instead of using Blender constraint baking",
        default=False,
    )
    max_fps: IntProperty(
        name="Max FPS",
        description="Limit imported keyframes; 0 keeps the animation source rate",
        default=30,
        min=0,
        max=240,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        filepath = bpy.path.abspath(self.filepath or "")
        if not filepath:
            filepath = gr2_game_scripts.find_companion_motlist(armature.get("gr2_source_path", ""))
        if not filepath or not os.path.exists(filepath):
            self.report({'ERROR'}, "motlist.txt not found")
            return {'CANCELLED'}

        try:
            load_result = _load_motlist_data(
                context,
                armature,
                filepath,
                model_path=self.model_path or armature.get("gr2_source_path", ""),
                import_animations=self.import_animations,
                exact_mesh_cache=self.exact_mesh_cache,
                direct_pose_bake=self.fast_pose_bake,
                max_fps=self.max_fps,
            )
        except Exception as exc:
            self.report({'ERROR'}, f"Motlist parse failed: {exc}")
            traceback.print_exc()
            return {'CANCELLED'}
        motlist_data = load_result["data"]
        imported = int(load_result.get("imported", 0) or 0)
        missing = int(load_result.get("missing", 0) or 0)
        reused = int(load_result.get("reused", 0) or 0)

        _operator_notice(
            self,
            context,
            (
                f"Loaded motlist {os.path.basename(filepath)} "
                f"({len(motlist_data.get('entries', []))} entry, {imported} imported"
                + (f", {reused} reused" if reused else "")
                + (f", {missing} missing" if missing else "")
                + ")"
            ),
            icon='SEQUENCE',
        )
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
            self.model_path = armature.get("gr2_source_path", "")
            if not self.filepath:
                companion = gr2_game_scripts.find_companion_motlist(armature.get("gr2_source_path", ""))
                if companion:
                    self.filepath = companion
                    return self.execute(context)
        _set_file_browser_directory(self)
        context.window_manager.fileselect_add(self)
        return {'RUNNING_MODAL'}

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop(self, "model_path")
        layout.prop(self, "import_animations")
        layout.prop(self, "fast_pose_bake")
        layout.prop(self, "max_fps")
        layout.prop(self, "exact_mesh_cache")


class GR2_OT_apply_animation(bpy.types.Operator):
    """Apply one imported GR2 action from the armature playlist"""
    bl_idname = "gr2.apply_animation"
    bl_label = "Apply GR2 Animation"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 animation playlist",
        default="",
    )

    action_name: EnumProperty(
        name="Animation",
        description="Imported GR2 animation action to activate",
        items=_gr2_action_items,
    )

    sync_frame_range: BoolProperty(
        name="Sync Timeline",
        description="Set the scene frame range to the selected animation",
        default=True,
    )

    def execute(self, context):
        if self.action_name == '__NONE__':
            self.report({'ERROR'}, "No GR2 actions are available")
            return {'CANCELLED'}
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        result = gr2_importer.apply_gr2_animation(
            context,
            armature,
            self.action_name,
            sync_frame_range=self.sync_frame_range,
        )
        if 'FINISHED' in result:
            action = bpy.data.actions.get(self.action_name)
            display_name = _playlist_display_name({
                'action': self.action_name,
                'path': action.get('gr2_animation_path', '') if action else '',
            })
            _apply_mount_rider_motion(
                context,
                armature,
                action_name=self.action_name,
                action_path=action.get("gr2_animation_path", "") if action else "",
                display_name=display_name,
            )
            _sync_playlist_ui(armature, select_action=self.action_name)
            _operator_notice(self, context, f"Applied animation {display_name}", icon='PLAY')
        return result

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop(self, "action_name")
        layout.prop(self, "sync_frame_range")


class GR2_OT_next_animation(bpy.types.Operator):
    """Step through the target armature's GR2 animation playlist"""
    bl_idname = "gr2.next_animation"
    bl_label = "Step GR2 Animation"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 animation playlist",
        default="",
    )

    direction: IntProperty(
        name="Direction",
        description="Playlist step direction",
        default=1,
    )

    sync_frame_range: BoolProperty(
        name="Sync Timeline",
        description="Set the scene frame range to the selected animation",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        result = gr2_importer.step_gr2_animation(
            context,
            armature,
            direction=self.direction,
            sync_frame_range=self.sync_frame_range,
        )
        if 'FINISHED' in result:
            active = armature.get("gr2_active_animation", "")
            active_action = bpy.data.actions.get(active) if active else None
            display_name = _playlist_display_name({
                'action': active,
                'path': active_action.get('gr2_animation_path', '') if active_action else '',
            })
            _apply_mount_rider_motion(
                context,
                armature,
                action_name=active,
                action_path=active_action.get("gr2_animation_path", "") if active_action else "",
                display_name=display_name,
            )
            _sync_playlist_ui(armature, select_action=active)
            _operator_notice(self, context, f"Active animation: {display_name}", icon='PLAY')
        return result


class GR2_OT_apply_playlist_item(bpy.types.Operator):
    """Apply the selected GR2 playlist item"""
    bl_idname = "gr2.apply_playlist_item"
    bl_label = "Apply Selected GR2 Animation"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 animation playlist",
        default="",
    )

    sync_frame_range: BoolProperty(
        name="Sync Timeline",
        description="Set the scene frame range to the selected animation",
        default=True,
    )

    action_name: StringProperty(
        name="Action",
        description="Explicit playlist action to apply; used by clickable playlist rows",
        default="",
        options={'HIDDEN'},
    )

    full_path: StringProperty(
        name="Full Path",
        description="Full source path for this playlist item tooltip",
        default="",
        subtype='FILE_PATH',
        options={'HIDDEN'},
    )

    playlist_index: IntProperty(
        name="Playlist Index",
        description="Explicit playlist row index to apply; used by clickable playlist rows",
        default=-1,
        options={'HIDDEN'},
    )

    @classmethod
    def description(cls, context, properties):
        path = getattr(properties, "full_path", "") or ""
        action_name = getattr(properties, "action_name", "") or ""
        if not path and action_name:
            action = bpy.data.actions.get(action_name)
            if action:
                path = action.get("gr2_animation_path", "")
        if path:
            return f"Apply GR2 animation\n{path}"
        if action_name:
            return f"Apply GR2 animation {action_name}"
        return "Apply the selected GR2 playlist item"

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        _sync_playlist_ui(armature)
        if not armature.gr2_playlist_items:
            self.report({'ERROR'}, "No GR2 playlist items are available")
            return {'CANCELLED'}

        item = None
        index = -1
        if self.action_name:
            for item_index, candidate in enumerate(armature.gr2_playlist_items):
                if candidate.action_name == self.action_name:
                    item = candidate
                    index = item_index
                    break
        if item is None and self.playlist_index >= 0:
            index = max(0, min(self.playlist_index, len(armature.gr2_playlist_items) - 1))
            item = armature.gr2_playlist_items[index]
        if item is None:
            index = max(0, min(armature.gr2_playlist_index, len(armature.gr2_playlist_items) - 1))
            item = armature.gr2_playlist_items[index]

        armature.gr2_playlist_index = index
        result = gr2_importer.apply_gr2_animation(
            context,
            armature,
            item.action_name,
            sync_frame_range=self.sync_frame_range,
        )
        if 'FINISHED' in result:
            _apply_mount_rider_motion(
                context,
                armature,
                action_name=item.action_name,
                action_path=item.path,
                display_name=item.display_name,
            )
            _sync_playlist_ui(armature, select_action=item.action_name)
            _operator_notice(self, context, f"Applied animation {item.display_name or item.action_name}", icon='PLAY')
        return result


class GR2_OT_refresh_playlist(bpy.types.Operator):
    """Refresh the visible GR2 playlist list"""
    bl_idname = "gr2.refresh_playlist"
    bl_label = "Refresh GR2 Playlist"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 animation playlist",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        armature["gr2_playlist_ui_signature"] = ""
        _sync_playlist_ui(armature)
        _operator_notice(self, context, f"Playlist refreshed ({len(armature.gr2_playlist_items)} item(s))", icon='FILE_REFRESH')
        return {'FINISHED'}


class GR2_OT_clear_playlist(bpy.types.Operator):
    """Clear the target armature's GR2 playlist without deleting Blender actions"""
    bl_idname = "gr2.clear_playlist"
    bl_label = "Clear GR2 Playlist"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 animation playlist",
        default="",
    )

    clear_active_action: BoolProperty(
        name="Clear Active Action",
        description="Also detach the active animation action from the armature",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        count = _clear_playlist_state(context, armature, clear_active_action=self.clear_active_action)
        _operator_notice(self, context, f"Cleared {count} playlist item(s)", icon='TRASH')
        return {'FINISHED'}


class GR2_OT_play_motion(bpy.types.Operator):
    """Play the active GR2 motion with optional end-frame stop"""
    bl_idname = "gr2.play_motion"
    bl_label = "Play GR2 Motion"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the active GR2 animation",
        default="",
    )

    once: BoolProperty(
        name="Once",
        description="Stop playback automatically at the active animation end frame",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        action = _action_for_motion(armature)
        if not action:
            _sync_playlist_ui(armature)
            if armature.gr2_playlist_items:
                index = max(0, min(armature.gr2_playlist_index, len(armature.gr2_playlist_items) - 1))
                action = bpy.data.actions.get(armature.gr2_playlist_items[index].action_name)
        if not action:
            self.report({'ERROR'}, "Apply or import a GR2 animation first")
            return {'CANCELLED'}

        result = gr2_importer.apply_gr2_animation(context, armature, action.name, sync_frame_range=True)
        if 'FINISHED' not in result:
            return result

        _apply_motion_speed(context.scene, armature, action)
        context.scene.frame_set(context.scene.frame_start)
        armature["gr2_motion_is_playing"] = True
        armature["gr2_play_once_active"] = bool(self.once)
        armature["gr2_motion_mode"] = "ONCE" if self.once else "LOOP"
        armature["gr2_motion_action"] = action.name
        _start_screen_playback()
        _operator_notice(
            self,
            context,
            f"Playing {action.name} ({'once' if self.once else 'loop'}, {armature.gr2_motion_speed:.2f}x, {int(armature.get('gr2_motion_preview_fps', context.scene.render.fps))} fps)",
            icon='PLAY',
        )
        return {'FINISHED'}


class GR2_OT_stop_motion(bpy.types.Operator):
    """Stop GR2 motion playback"""
    bl_idname = "gr2.stop_motion"
    bl_label = "Stop GR2 Motion"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the active GR2 animation",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        _stop_motion_state(context.scene, armature, restore_fps=True, cancel_playback=True)
        _operator_notice(self, context, "Motion stopped", icon='PAUSE')
        return {'FINISHED'}


class GR2_OT_reset_motion(bpy.types.Operator):
    """Stop playback and reset the active GR2 motion to its first frame"""
    bl_idname = "gr2.reset_motion"
    bl_label = "Reset GR2 Motion"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the active GR2 animation",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        _stop_motion_state(context.scene, armature, restore_fps=True, cancel_playback=True)
        action = _action_for_motion(armature)
        if action:
            result = gr2_importer.apply_gr2_animation(context, armature, action.name, sync_frame_range=True)
            if 'FINISHED' not in result:
                return result
        context.scene.frame_set(context.scene.frame_start)
        _operator_notice(self, context, "Motion reset", icon='LOOP_BACK')
        return {'FINISHED'}


class GR2_OT_refresh_assets(bpy.types.Operator):
    """Refresh GR2 mesh, material, and texture lists"""
    bl_idname = "gr2.refresh_assets"
    bl_label = "Refresh GR2 Assets"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 asset lists",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui(context, armature)
        repair_result = _repair_gr2_textures_when_missing(context, armature)
        repair_suffix = ""
        if repair_result and repair_result.get("status") == "ok":
            created = int(repair_result.get("textures_created", 0) or 0)
            assigned = int(repair_result.get("materials_assigned", 0) or 0)
            if created or assigned:
                repair_suffix = f"; repaired {created} texture, {assigned} material"
        _operator_notice(
            self,
            context,
            (
                f"Assets refreshed ({sum(1 for item in armature.gr2_submodel_items if int(item.model_index) >= 0)} sub-model, "
                f"{len(armature.gr2_mesh_items)} mesh, "
                f"{len(armature.gr2_material_items)} material, "
                f"{len(armature.gr2_texture_items)} texture{repair_suffix})"
            ),
            icon='FILE_REFRESH',
        )
        return {'FINISHED'}


class GR2_OT_validate_asset(bpy.types.Operator):
    """Run GR2 export/editor preflight for the active asset"""
    bl_idname = "gr2.validate_asset"
    bl_label = "Validate GR2 Asset"
    bl_options = {'REGISTER'}

    asset_type: EnumProperty(
        name="Asset Type",
        items=(
            ('ANIMATION', "Animation", "Validate the selected playlist action"),
            ('SUBMODEL', "Sub-model", "Validate selected sub-model meshes/materials"),
            ('MESH', "Mesh", "Validate selected mesh"),
            ('MATERIAL', "Material", "Validate selected material"),
            ('TEXTURE', "Texture", "Validate selected texture"),
        ),
        default='MESH',
    )
    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 asset lists",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        mesh_names = []
        material_names = []
        action_names = []
        issues = []

        if self.asset_type == 'ANIMATION':
            item = _selected_playlist_item(armature)
            if not item:
                self.report({'ERROR'}, "Select a playlist animation")
                return {'CANCELLED'}
            action_names = [item.action_name]
        elif self.asset_type == 'SUBMODEL':
            item = _selected_gr2_submodel(context, armature)
            mesh_names = _submodel_mesh_names(context, armature, item)
            if not mesh_names:
                self.report({'ERROR'}, "Selected sub-model has no imported Blender mesh objects")
                return {'CANCELLED'}
        elif self.asset_type == 'MESH':
            mesh_obj = _selected_gr2_mesh(context, armature)
            if not mesh_obj:
                self.report({'ERROR'}, "Select a GR2 mesh")
                return {'CANCELLED'}
            mesh_names = [mesh_obj.name]
        elif self.asset_type == 'MATERIAL':
            material = _selected_gr2_material(context, armature)
            if not material:
                self.report({'ERROR'}, "Select a GR2 material")
                return {'CANCELLED'}
            material_names = [material.name]
        elif self.asset_type == 'TEXTURE':
            image = _selected_gr2_texture(context, armature)
            item = _selected_texture_item(armature)
            issues = _validate_texture_asset(image, item)
            report = gr2_validation.summarize_issues(issues)
            report["asset_type"] = self.asset_type
            gr2_validation.store_report(armature, report)
            message = _preflight_notice_text(report)
            if report["status"] == "BLOCK":
                self.report({'ERROR'}, gr2_validation.first_blocking_message(report) or message)
                return {'CANCELLED'}
            _operator_notice(self, context, message, icon='CHECKMARK' if report["status"] == "PASS" else 'ERROR')
            return {'FINISHED'}
        else:
            self.report({'ERROR'}, f"Unsupported asset type: {self.asset_type}")
            return {'CANCELLED'}

        report = _root_export_preflight(
            context,
            armature,
            self.asset_type,
            mesh_names=mesh_names,
            material_names=material_names,
            action_names=action_names,
        )
        message = _preflight_notice_text(report)
        if report["status"] == "BLOCK":
            self.report({'ERROR'}, gr2_validation.first_blocking_message(report) or message)
            return {'CANCELLED'}
        _operator_notice(self, context, message, icon='CHECKMARK' if report["status"] == "PASS" else 'ERROR')
        return {'FINISHED'}


class GR2_OT_import_submodel(bpy.types.Operator):
    """Import the active Granny source model from the GR2 model list"""
    bl_idname = "gr2.import_submodel"
    bl_label = "Import Selected GR2 Sub-model"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 source model list",
        default="",
    )

    model_index: IntProperty(
        name="Model Index",
        description="Source GR2 model index to import; -1 uses the selected list item",
        default=-1,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        _sync_asset_ui(context, armature)
        item = _selected_gr2_submodel(context, armature, sync=False)
        model_index = int(self.model_index)
        if model_index < 0 and item:
            model_index = int(item.model_index)
        if model_index < 0:
            self.report({'ERROR'}, "Select a concrete GR2 sub-model; Root model only restores the full asset list")
            return {'CANCELLED'}

        filepath = ""
        if item and int(item.model_index) == model_index:
            filepath = item.path
        filepath = filepath or armature.get("gr2_source_path", "")
        if not filepath or not os.path.exists(bpy.path.abspath(filepath)):
            self.report({'ERROR'}, f"GR2 source file not found: {filepath or '<empty>'}")
            return {'CANCELLED'}

        result = gr2_importer.import_gr2_submodel(
            context=context,
            filepath=filepath,
            model_index=model_index,
            import_scale=float(armature.get("gr2_import_scale", 0.1)),
            rotate_x=float(armature.get("gr2_rotate_x", 0.0)),
            import_materials=True,
            flip_uv_v=True,
            error_callback=lambda message: self.report(
                {'ERROR'},
                message,
            ),
        )
        if 'FINISHED' not in result:
            self.report({'ERROR'}, "Failed to import selected GR2 sub-model")
            return result

        _sync_asset_ui_after_scene_change(context, armature)
        _repair_gr2_textures_when_missing(context, armature)
        name = item.display_name if item and int(item.model_index) == model_index else f"Model {model_index}"
        _operator_notice(self, context, f"Imported sub-model {name}", icon='OUTLINER_OB_ARMATURE')
        return {'FINISHED'}


def _safe_asset_filename(value, fallback="asset"):
    text = str(value or "").strip() or fallback
    cleaned = []
    for char in text:
        if char.isalnum() or char in {"_", "-", "."}:
            cleaned.append(char)
        else:
            cleaned.append("_")
    result = "".join(cleaned).strip("._")
    return result or fallback


def _selected_playlist_item(armature):
    if not armature or not hasattr(armature, "gr2_playlist_items") or not armature.gr2_playlist_items:
        return None
    index = max(0, min(armature.gr2_playlist_index, len(armature.gr2_playlist_items) - 1))
    return armature.gr2_playlist_items[index]


def _selected_material_item(armature):
    if not armature or not hasattr(armature, "gr2_material_items") or not armature.gr2_material_items:
        return None
    index = max(0, min(armature.gr2_material_index, len(armature.gr2_material_items) - 1))
    return armature.gr2_material_items[index]


def _selected_mesh_item(armature):
    if not armature or not hasattr(armature, "gr2_mesh_items") or not armature.gr2_mesh_items:
        return None
    index = max(0, min(armature.gr2_mesh_index, len(armature.gr2_mesh_items) - 1))
    return armature.gr2_mesh_items[index]


def _selected_texture_item(armature):
    if not armature or not hasattr(armature, "gr2_texture_items") or not armature.gr2_texture_items:
        return None
    index = max(0, min(armature.gr2_texture_index, len(armature.gr2_texture_items) - 1))
    return armature.gr2_texture_items[index]


def _parse_index_text(value):
    indices = []
    for token in str(value or "").replace(";", ",").split(","):
        token = token.strip()
        if not token:
            continue
        try:
            indices.append(int(token))
        except ValueError:
            continue
    return indices


def _submodel_mesh_names(context, armature, item):
    if not armature:
        return []
    if not item or int(item.model_index) < 0:
        return [obj.name for obj in _gr2_mesh_objects(context, armature)]

    mesh_indices = set(_parse_index_text(item.mesh_indices_text))
    model_index = int(item.model_index)
    names = []
    candidates = _gr2_source_mesh_objects(context, armature) or _gr2_mesh_objects(context, armature)
    for obj in candidates:
        object_mesh_index = int(obj.get("gr2_mesh_index", -1))
        object_model_index = int(obj.get("gr2_model_index", -9999))
        if (mesh_indices and object_mesh_index in mesh_indices) or object_model_index == model_index:
            names.append(obj.name)
    if not names and mesh_indices:
        for obj in context.scene.objects:
            if obj.type != 'MESH':
                continue
            if int(obj.get("gr2_mesh_index", -1)) in mesh_indices:
                names.append(obj.name)
    if not names:
        for mesh_name in str(item.mesh_names_text or "").split(","):
            obj = bpy.data.objects.get(mesh_name.strip())
            if obj and obj.type == 'MESH':
                names.append(obj.name)
    seen = set()
    names = [name for name in names if not (name in seen or seen.add(name))]
    return names


def _mesh_object_by_index(context, armature, mesh_index):
    if int(mesh_index) < 0:
        return None
    candidates = _gr2_source_mesh_objects(context, armature) or _gr2_mesh_objects(context, armature)
    for obj in candidates:
        if int(obj.get("gr2_mesh_index", -1)) == int(mesh_index):
            return obj
    for obj in context.scene.objects:
        if obj.type == 'MESH' and int(obj.get("gr2_mesh_index", -1)) == int(mesh_index):
            return obj
    return None


def _source_path_for_root_asset(armature, fallback=""):
    return fallback or (armature.get("gr2_source_path", "") if armature else "")


def _export_default_path(armature, asset_type, asset_name):
    source_path = armature.get("gr2_source_path", "") if armature else ""
    directory = os.path.dirname(bpy.path.abspath(source_path)) if source_path else ""
    if not directory or not os.path.isdir(directory):
        directory = os.path.expanduser("~")
    root_name = _safe_asset_filename(armature.name if armature else "root", "root")
    suffix = _safe_asset_filename(asset_name, asset_type.lower())
    return os.path.join(directory, f"{root_name}_{asset_type.lower()}_{suffix}.gr2")


def _root_export_scale(armature):
    try:
        import_scale = float(armature.get("gr2_import_scale", 0.1)) if armature else 0.1
        if abs(import_scale) > 1e-8:
            return 1.0 / import_scale
    except Exception:
        pass
    return 10.0


def _backup_existing_export_file(filepath):
    filepath = bpy.path.abspath(filepath or "")
    if not filepath or not os.path.isfile(filepath):
        return ""
    timestamp = time.strftime("%Y%m%d_%H%M%S")
    backup_path = f"{filepath}.bak_{timestamp}"
    shutil.copy2(filepath, backup_path)
    return backup_path


def _validate_texture_asset(image, item=None):
    issues = []
    if image is None and item is None:
        issues.append(gr2_validation.ValidationIssue("BLOCK", "No texture is selected."))
        return issues
    source_path = _texture_source_file(image, item)
    if image is not None and not source_path and not getattr(image, "packed_file", None):
        issues.append(gr2_validation.ValidationIssue(
            "WARN",
            "Texture has no readable source file; export will resave Blender image pixels.",
            image.name,
        ))
    if source_path:
        extension = os.path.splitext(source_path)[1].lower()
        if extension not in _TEXTURE_EXTENSIONS:
            issues.append(gr2_validation.ValidationIssue(
                "WARN",
                f"Texture source extension {extension or '<none>'} is not a known GR2 texture extension.",
                image.name if image else getattr(item, "image_name", ""),
            ))
    return issues


def _root_export_preflight(context, armature, asset_type, mesh_names=None, material_names=None, action_names=None):
    issues = [
        gr2_validation.ValidationIssue(
            "INFO",
            "Export uses the native canonical writer and preserves validated reflected metadata.",
            armature.name if armature else "",
        )
    ]
    mesh_names = list(mesh_names or [])
    material_names = list(material_names or [])
    action_names = list(action_names or [])

    for mesh_name in mesh_names:
        obj = bpy.data.objects.get(mesh_name)
        issues.extend(gr2_validation.validate_mesh_for_export(obj, armature))

    if material_names:
        for material_name in material_names:
            issues.extend(gr2_validation.validate_material_for_export(bpy.data.materials.get(material_name)))
    elif mesh_names:
        seen_materials = set()
        for mesh_name in mesh_names:
            obj = bpy.data.objects.get(mesh_name)
            if not obj or obj.type != 'MESH':
                continue
            for slot in obj.material_slots:
                material = slot.material
                if material and material.name not in seen_materials:
                    seen_materials.add(material.name)
                    issues.extend(gr2_validation.validate_material_for_export(material))

    for action_name in action_names:
        issues.extend(gr2_validation.validate_action_for_export(bpy.data.actions.get(action_name), armature))

    report = gr2_validation.summarize_issues(issues)
    report["asset_type"] = asset_type
    gr2_validation.store_report(armature, report)
    return report


def _preflight_notice_text(report):
    status = report.get("status", "PASS")
    blocks = int(report.get("blocks", 0) or 0)
    warnings = int(report.get("warnings", 0) or 0)
    return f"Preflight {status}: {blocks} block, {warnings} warning"


def _append_asset_manifest_operation(armature, operation, **payload):
    if not armature:
        return
    try:
        manifest = json.loads(armature.get("gr2_asset_manifest", "") or "[]")
        if not isinstance(manifest, list):
            manifest = []
    except Exception:
        manifest = []
    entry = {
        "operation": operation,
        "time": time.time(),
    }
    entry.update(payload)
    manifest.append(entry)
    armature["gr2_asset_manifest"] = json.dumps(manifest[-200:], sort_keys=True)


class GR2_OT_import_root_asset(bpy.types.Operator, ImportHelper):
    """Import a GR2 asset into the current root model context"""
    bl_idname = "gr2.import_root_asset"
    bl_label = "Import GR2 Asset To Root"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2;*.grn",
        options={'HIDDEN'},
    )

    asset_type: EnumProperty(
        name="Asset Type",
        items=(
            ('ANIMATION', "Animation", "Import an animation onto the root armature"),
            ('SUBMODEL', "Sub-model", "Import one GR2 model record into the scene"),
            ('MESH', "Mesh", "Import one source mesh and bind it to the root armature"),
            ('MATERIAL', "Material", "Import one source material into the root asset set"),
        ),
        default='MESH',
    )
    target_armature: StringProperty(name="Target Armature", default="")
    model_path: StringProperty(name="Model GR2", default="", subtype='FILE_PATH')
    model_index: IntProperty(name="Model Index", default=-1, min=-1)
    mesh_index: IntProperty(name="Mesh Index", default=-1, min=-1)
    material_index: IntProperty(name="Material Index", default=-1, min=-1)
    exact_mesh_cache: BoolProperty(
        name="Exact Mesh Cache",
        description="Slow: bake Granny runtime skinning to shape keys for exact visual playback",
        default=False,
    )
    fast_pose_bake: BoolProperty(
        name="Fast Pose Bake",
        description="Experimental: bake poses directly instead of using Blender constraint baking",
        default=False,
    )
    max_fps: IntProperty(
        name="Max FPS",
        description="Limit imported keyframes; 0 keeps the animation source rate",
        default=30,
        min=0,
        max=240,
    )
    flip_uv_v: BoolProperty(name="Flip UV V", default=True)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        filepath = _source_path_for_root_asset(armature, self.filepath)
        filepath = bpy.path.abspath(filepath)
        if not filepath or not os.path.exists(filepath):
            self.report({'ERROR'}, f"GR2 source file not found: {filepath or '<empty>'}")
            return {'CANCELLED'}

        if self.asset_type == 'ANIMATION':
            result = gr2_importer.import_gr2_animation(
                context,
                filepath,
                armature=armature,
                model_path=self.model_path or armature.get("gr2_source_path", ""),
                exact_mesh_cache=self.exact_mesh_cache,
                direct_pose_bake=self.fast_pose_bake,
                max_fps=self.max_fps if self.max_fps > 0 else None,
                error_callback=lambda message: self.report(
                    {'ERROR'},
                    message,
                ),
            )
            if 'FINISHED' in result:
                _sync_playlist_ui(armature, select_action=armature.get("gr2_active_animation", ""))
                _operator_notice(self, context, f"Imported root animation {os.path.basename(filepath)}", icon='ACTION')
            return result

        if self.asset_type == 'SUBMODEL':
            item = _selected_gr2_submodel(context, armature)
            model_index = int(self.model_index)
            if model_index < 0 and item:
                model_index = int(item.model_index)
            if model_index < 0:
                self.report({'ERROR'}, "Select a concrete sub-model or provide a model index")
                return {'CANCELLED'}
            result = gr2_importer.import_gr2_submodel(
                context=context,
                filepath=filepath,
                model_index=model_index,
                import_scale=float(armature.get("gr2_import_scale", 0.1)),
                rotate_x=float(armature.get("gr2_rotate_x", 0.0)),
                import_materials=True,
                flip_uv_v=self.flip_uv_v,
                error_callback=lambda message: self.report(
                    {'ERROR'},
                    message,
                ),
            )
            if 'FINISHED' in result:
                _sync_asset_ui_after_scene_change(context, armature)
                _repair_gr2_textures_when_missing(context, armature)
                _operator_notice(self, context, f"Imported root sub-model {model_index}", icon='OUTLINER_OB_ARMATURE')
            return result

        if self.asset_type == 'MESH':
            mesh_index = int(self.mesh_index)
            mesh_obj = _selected_gr2_mesh(context, armature)
            if mesh_index < 0 and mesh_obj:
                mesh_index = int(mesh_obj.get("gr2_mesh_index", -1))
            if mesh_index < 0:
                self.report({'ERROR'}, "Select a source mesh or provide a mesh index")
                return {'CANCELLED'}
            model_index = int(self.model_index)
            if model_index < 0 and mesh_obj:
                model_index = int(mesh_obj.get("gr2_model_index", -1))
            result = gr2_importer.import_gr2_mesh_to_root(
                context=context,
                filepath=filepath,
                mesh_index=mesh_index,
                armature=armature,
                model_index=model_index,
                import_materials=True,
                flip_uv_v=self.flip_uv_v,
                error_callback=lambda message: self.report(
                    {'ERROR'},
                    message,
                ),
            )
            if 'FINISHED' in result:
                _sync_asset_ui_after_scene_change(context, armature)
                _operator_notice(self, context, f"Imported root mesh {mesh_index}", icon='MESH_DATA')
            return result

        if self.asset_type == 'MATERIAL':
            material_index = int(self.material_index)
            material = _selected_gr2_material(context, armature)
            material_item = _selected_material_item(armature)
            if material_index < 0 and material_item:
                material_index = int(material_item.material_index)
            if material_index < 0 and material:
                material_index = int(material.get("gr2_material_index", -1))
            if material_index < 0:
                self.report({'ERROR'}, "Select a source material or provide a material index")
                return {'CANCELLED'}
            result = gr2_importer.import_gr2_material_to_root(
                context=context,
                filepath=filepath,
                material_index=material_index,
                armature=armature,
                flip_uv_v=self.flip_uv_v,
                error_callback=lambda message: self.report(
                    {'ERROR'},
                    message,
                ),
            )
            if 'FINISHED' in result:
                _sync_asset_ui_after_scene_change(context, armature)
                _operator_notice(self, context, f"Imported root material {material_index}", icon='MATERIAL')
            return result

        self.report({'ERROR'}, f"Unsupported asset type: {self.asset_type}")
        return {'CANCELLED'}

    def invoke(self, context, event):
        armature = _active_armature(context)
        if armature:
            self.target_armature = armature.name
            source_path = armature.get("gr2_source_path", "")
            if source_path:
                self.filepath = source_path
            self.model_path = source_path
        if not self.filepath:
            _set_file_browser_directory(self)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Root Target", icon='ARMATURE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "asset_type")
        box.prop(self, "filepath")
        if self.asset_type == 'ANIMATION':
            box.prop(self, "model_path")
            box.prop(self, "fast_pose_bake")
            box.prop(self, "max_fps")
            box.prop(self, "exact_mesh_cache")
        elif self.asset_type == 'SUBMODEL':
            box.prop(self, "model_index")
        elif self.asset_type == 'MESH':
            box.prop(self, "mesh_index")
            box.prop(self, "model_index")
        elif self.asset_type == 'MATERIAL':
            box.prop(self, "material_index")
        box.prop(self, "flip_uv_v")


class GR2_OT_export_root_asset(bpy.types.Operator, ExportHelper):
    """Export a selected root animation, sub-model, mesh, or material as a GR2 file"""
    bl_idname = "gr2.export_root_asset"
    bl_label = "Export GR2 Root Asset"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2",
        options={'HIDDEN'},
    )

    asset_type: EnumProperty(
        name="Asset Type",
        items=(
            ('ANIMATION', "Animation", "Export the selected playlist action"),
            ('SUBMODEL', "Sub-model", "Export the selected source model's meshes"),
            ('MESH', "Mesh", "Export the selected mesh"),
            ('MATERIAL', "Material", "Export the selected material"),
        ),
        default='MESH',
    )
    target_armature: StringProperty(name="Root Armature", default="")
    action_name: StringProperty(name="Action", default="")
    mesh_object: StringProperty(name="Mesh", default="")
    mesh_index: IntProperty(name="Mesh Index", default=-1, min=-1)
    material_name: StringProperty(name="Material", default="")
    model_index: IntProperty(name="Model Index", default=-1, min=-1)
    model_name: StringProperty(name="Model", default="")
    export_scale: FloatProperty(name="Scale", default=10.0, min=0.001, max=1000.0)
    flip_uv_v: BoolProperty(name="Flip UV V", default=True)
    rotate_x: FloatProperty(name="Rotation X", default=90.0, min=-180.0, max=180.0)
    pointer_size: EnumProperty(
        name="Pointer Size",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('4', "32-bit", "Write a 4-byte pointer file"),
            ('8', "64-bit", "Write an 8-byte pointer file"),
        ),
        default='AUTO',
    )
    endian: EnumProperty(
        name="Byte Order",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('LITTLE', "Little Endian", "Write little-endian data"),
            ('BIG', "Big Endian", "Write big-endian data"),
        ),
        default='AUTO',
    )
    compression: EnumProperty(
        name="Compression",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('none', "None", "Write without Oodle compression"),
            ('oodle1', "Oodle 1", "Write Oodle 1 compression"),
        ),
        default='AUTO',
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        mesh_names = []
        material_names = []
        action_names = []
        export_meshes = False
        export_skeletons = False
        export_animations = False
        export_materials = False
        asset_label = ""

        if self.asset_type == 'ANIMATION':
            action_name = self.action_name
            playlist_item = _selected_playlist_item(armature)
            if not action_name and playlist_item:
                action_name = playlist_item.action_name
            if not action_name or bpy.data.actions.get(action_name) is None:
                self.report({'ERROR'}, "Select a playlist animation to export")
                return {'CANCELLED'}
            action_names = [action_name]
            export_skeletons = True
            export_animations = True
            asset_label = action_name
        elif self.asset_type == 'SUBMODEL':
            item = _selected_gr2_submodel(context, armature)
            mesh_names = _submodel_mesh_names(context, armature, item)
            if not mesh_names:
                self.report({'ERROR'}, "Selected sub-model has no imported Blender mesh objects to export")
                return {'CANCELLED'}
            export_meshes = True
            export_skeletons = True
            export_materials = True
            asset_label = (item.display_name or item.model_name) if item else "submodel"
        elif self.asset_type == 'MESH':
            mesh_obj = bpy.data.objects.get(self.mesh_object) if self.mesh_object else None
            if mesh_obj is None:
                mesh_obj = _selected_gr2_mesh(context, armature)
            if mesh_obj is None:
                item = _selected_mesh_item(armature)
                mesh_index = int(self.mesh_index)
                if mesh_index < 0 and item:
                    mesh_index = int(getattr(item, "mesh_index", -1))
                mesh_obj = _mesh_object_by_index(context, armature, mesh_index)
            if mesh_obj is None or mesh_obj.type != 'MESH':
                self.report({'ERROR'}, "Select an imported GR2 mesh to export")
                return {'CANCELLED'}
            mesh_names = [mesh_obj.name]
            export_meshes = True
            export_skeletons = True
            export_materials = True
            asset_label = mesh_obj.name
        elif self.asset_type == 'MATERIAL':
            material = bpy.data.materials.get(self.material_name) if self.material_name else None
            if material is None:
                material = _selected_gr2_material(context, armature)
            if material is None:
                self.report({'ERROR'}, "Select a root material to export")
                return {'CANCELLED'}
            material_names = [material.name]
            export_materials = True
            asset_label = material.name
        else:
            self.report({'ERROR'}, f"Unsupported asset type: {self.asset_type}")
            return {'CANCELLED'}

        report = _root_export_preflight(
            context,
            armature,
            self.asset_type,
            mesh_names=mesh_names,
            material_names=material_names,
            action_names=action_names,
        )
        if report["status"] == "BLOCK":
            self.report({'ERROR'}, gr2_validation.first_blocking_message(report) or _preflight_notice_text(report))
            return {'CANCELLED'}

        backup_path = ""
        try:
            backup_path = _backup_existing_export_file(self.filepath)
        except Exception as exc:
            self.report({'ERROR'}, f"Could not create export backup: {exc}")
            return {'CANCELLED'}

        result = gr2_exporter.export_gr2(
            context,
            self.filepath,
            export_scale=self.export_scale,
            export_meshes=export_meshes,
            export_skeletons=export_skeletons,
            export_animations=export_animations,
            export_materials=export_materials,
            selected_only=False,
            flip_uv_v=self.flip_uv_v,
            rotate_x=self.rotate_x,
            root_armature_name=armature.name,
            mesh_object_names=mesh_names,
            material_names=material_names,
            action_names=action_names,
            pointer_size=(
                None if self.pointer_size == 'AUTO' else int(self.pointer_size)
            ),
            little_endian=(
                None if self.endian == 'AUTO' else self.endian == 'LITTLE'
            ),
            compression=(
                None if self.compression == 'AUTO' else self.compression
            ),
            error_callback=lambda message: self.report(
                {'ERROR'},
                message,
            ),
        )
        if 'FINISHED' in result:
            backup_suffix = f" (backup: {os.path.basename(backup_path)})" if backup_path else ""
            warning_suffix = ""
            if report["status"] == "WARN":
                warning_suffix = f"; {_preflight_notice_text(report)}"
            _operator_notice(
                self,
                context,
                f"Exported {self.asset_type.lower()} {asset_label} to {os.path.basename(self.filepath)}{backup_suffix}{warning_suffix}",
                icon='EXPORT',
            )
        return result

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            self.export_scale = _root_export_scale(armature)
            try:
                self.rotate_x = float(armature.get("gr2_rotate_x", 0.0))
            except Exception:
                self.rotate_x = 0.0

        asset_name = self.asset_type.lower()
        if armature:
            if self.asset_type == 'ANIMATION':
                item = _selected_playlist_item(armature)
                if item and not self.action_name:
                    self.action_name = item.action_name
                asset_name = self.action_name or (item.display_name if item else "") or asset_name
            elif self.asset_type == 'SUBMODEL':
                item = _selected_gr2_submodel(context, armature)
                if item:
                    self.model_index = int(item.model_index)
                    self.model_name = item.display_name or item.model_name
                    asset_name = self.model_name or asset_name
            elif self.asset_type == 'MESH':
                mesh_obj = _selected_gr2_mesh(context, armature)
                if mesh_obj is None:
                    item = _selected_mesh_item(armature)
                    if item:
                        self.mesh_index = int(getattr(item, "mesh_index", -1))
                        mesh_obj = _mesh_object_by_index(context, armature, self.mesh_index)
                if mesh_obj:
                    self.mesh_object = mesh_obj.name
                    self.mesh_index = int(mesh_obj.get("gr2_mesh_index", self.mesh_index))
                    asset_name = mesh_obj.name
            elif self.asset_type == 'MATERIAL':
                material = _selected_gr2_material(context, armature)
                if material:
                    self.material_name = material.name
                    asset_name = material.name
            if not self.filepath:
                self.filepath = _export_default_path(armature, self.asset_type, asset_name)
        elif not self.filepath:
            _set_file_browser_directory(self, "export.gr2")
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Root Asset", icon='EXPORT')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "asset_type")
        if self.asset_type == 'ANIMATION':
            box.prop(self, "action_name")
        elif self.asset_type == 'SUBMODEL':
            box.prop(self, "model_index")
            box.prop(self, "model_name")
        elif self.asset_type == 'MESH':
            box.prop_search(self, "mesh_object", context.scene, "objects")
            box.prop(self, "mesh_index")
        elif self.asset_type == 'MATERIAL':
            box.prop_search(self, "material_name", bpy.data, "materials")

        box = layout.box()
        box.label(text="Transform", icon='ORIENTATION_GLOBAL')
        box.prop(self, "export_scale")
        box.prop(self, "rotate_x")
        box.prop(self, "flip_uv_v")
        box = layout.box()
        box.label(text="File Format", icon='FILE_BINARY')
        box.prop(self, "pointer_size")
        box.prop(self, "endian")
        box.prop(self, "compression")


def _image_format_from_path(filepath):
    extension = os.path.splitext(str(filepath or ""))[1].lower()
    if extension in {".jpg", ".jpeg"}:
        return 'JPEG'
    if extension == ".bmp":
        return 'BMP'
    if extension == ".tga":
        return 'TARGA'
    if extension in {".tif", ".tiff"}:
        return 'TIFF'
    return 'PNG'


def _texture_reference_values(image=None, item=None):
    values = []
    if image is not None:
        values.extend([
            image.get("gr2_imported_texture_path", "") if hasattr(image, "get") else "",
            image.get("gr2_original_texture_path", "") if hasattr(image, "get") else "",
            getattr(image, "filepath_raw", ""),
            getattr(image, "filepath", ""),
            image.get("gr2_texture_name", "") if hasattr(image, "get") else "",
            getattr(image, "name", ""),
        ])
    if item is not None:
        values.extend([
            getattr(item, "filepath", ""),
            getattr(item, "image_name", ""),
            getattr(item, "display_name", ""),
        ])
    return [str(value) for value in values if str(value or "")]


def _texture_original_extension(image=None, item=None):
    for value in _texture_reference_values(image, item):
        extension = os.path.splitext(value.replace("\\", "/"))[1].lower()
        if extension in _TEXTURE_EXTENSIONS:
            return extension
    return ".png"


def _texture_source_file(image=None, item=None):
    for value in _texture_reference_values(image, item):
        path = bpy.path.abspath(value)
        if path and os.path.isfile(path):
            return path
    return ""


def _texture_export_extension(image=None, item=None):
    source_path = _texture_source_file(image, item)
    source_extension = os.path.splitext(source_path)[1].lower()
    if source_extension in _TEXTURE_EXTENSIONS:
        return source_extension
    original_extension = _texture_original_extension(image, item)
    if original_extension in _TEXTURE_SAVE_FORMATS:
        return original_extension
    return ".png"


def _texture_export_filename(image=None, item=None):
    extension = _texture_export_extension(image, item)
    for value in _texture_reference_values(image, item):
        basename = os.path.basename(value.replace("\\", "/"))
        stem = os.path.splitext(basename)[0]
        if stem:
            return f"{_safe_asset_filename(stem, 'texture')}{extension}"
    return f"texture{extension}"


def _texture_export_filepath(filepath, image=None, item=None):
    filepath = bpy.path.abspath(filepath)
    root, extension = os.path.splitext(filepath)
    if not extension:
        return f"{filepath}{_texture_export_extension(image, item)}"
    extension = extension.lower()
    if extension in _TEXTURE_SAVE_FORMATS:
        return filepath
    source_path = _texture_source_file(image, item)
    source_extension = os.path.splitext(source_path)[1].lower()
    if source_path and source_extension == extension:
        return filepath
    return f"{root}.png"


def _save_image_copy(image, filepath, *, save_mipmaps=True, bake_auto_alpha_mask=True):
    filepath = _texture_export_filepath(filepath, image, None)
    source_path = bpy.path.abspath(image.filepath or image.filepath_raw or "")
    source_ext = os.path.splitext(source_path)[1].lower()
    target_ext = os.path.splitext(filepath)[1].lower()
    if target_ext == ".dds":
        gr2_texture_tools.write_dds_rgba(
            image,
            filepath,
            save_mipmaps=save_mipmaps,
            bake_auto_alpha_mask=bake_auto_alpha_mask,
        )
        return
    if (
        source_path
        and os.path.isfile(source_path)
        and source_ext == target_ext
        and not getattr(image, "packed_file", None)
        and not _same_path(source_path, filepath)
    ):
        shutil.copy2(source_path, filepath)
        return

    old_path = image.filepath_raw
    old_format = getattr(image, "file_format", 'PNG')
    try:
        image.filepath_raw = filepath
        if hasattr(image, "file_format"):
            image.file_format = _image_format_from_path(filepath)
        image.save()
    finally:
        image.filepath_raw = old_path
        if hasattr(image, "file_format"):
            image.file_format = old_format


def _replace_image_references(old_image, new_image):
    if old_image is None or new_image is None or old_image == new_image:
        return
    for material in bpy.data.materials:
        node_tree = getattr(material, "node_tree", None)
        if not node_tree:
            continue
        for node in node_tree.nodes:
            if node.type == 'TEX_IMAGE' and getattr(node, "image", None) == old_image:
                node.image = new_image


def _write_imported_texture_baseline(image):
    if image is None:
        return
    image["gr2_asset_kind"] = "IMAGE"
    baseline = {
        "uuid": image.get("gr2_asset_uuid", ""),
        "name": image.name,
        "filepath": getattr(image, "filepath", ""),
        "filepath_raw": getattr(image, "filepath_raw", ""),
        "alpha_mode": getattr(image, "alpha_mode", ""),
        "colorspace": getattr(getattr(image, "colorspace_settings", None), "name", ""),
        "source": getattr(image, "source", ""),
        "use_fake_user": bool(getattr(image, "use_fake_user", False)),
    }
    image["gr2_image_baseline"] = json.dumps(baseline, sort_keys=True)


def _import_texture_image(filepath, image=None, check_existing=True):
    filepath = bpy.path.abspath(filepath)
    if image is None:
        return bpy.data.images.load(filepath, check_existing=check_existing)

    try:
        if getattr(image, "packed_file", None):
            try:
                image.unpack(method='REMOVE')
            except Exception:
                pass
        image.filepath = filepath
        image.filepath_raw = filepath
        image.reload()
        return image
    except Exception:
        new_image = bpy.data.images.load(filepath, check_existing=False)
        _replace_image_references(image, new_image)
        return new_image


def _next_root_texture_index(armature):
    indices = []
    for image in bpy.data.images:
        try:
            if armature and image.get("gr2_source_path", "") and not _same_path(image.get("gr2_source_path", ""), armature.get("gr2_source_path", "")):
                continue
            indices.append(int(image.get("gr2_texture_index", -1)))
        except Exception:
            continue
    if armature and hasattr(armature, "gr2_texture_items"):
        for item in armature.gr2_texture_items:
            try:
                indices.append(int(item.texture_index))
            except Exception:
                pass
    indices = [index for index in indices if index >= 0]
    return (max(indices) + 1) if indices else 0


def _active_submodel_index(armature):
    if not armature or not hasattr(armature, "gr2_submodel_items") or not armature.gr2_submodel_items:
        return -1
    try:
        index = max(0, min(armature.gr2_submodel_index, len(armature.gr2_submodel_items) - 1))
        return int(armature.gr2_submodel_items[index].model_index)
    except Exception:
        return -1


def _tag_root_texture(image, armature, filepath, texture_index=-1, texture_name="", model_index=-1, imported_root_texture=True):
    if image is None:
        return
    gr2_texture_tools.update_texture_metadata(image, filepath)
    if int(texture_index) >= 0:
        image["gr2_texture_index"] = int(texture_index)
    if texture_name:
        image["gr2_texture_name"] = str(texture_name)
    elif not image.get("gr2_texture_name", ""):
        image["gr2_texture_name"] = os.path.basename(filepath)
    if armature:
        source_path = armature.get("gr2_source_path", "")
        if source_path:
            image["gr2_source_path"] = source_path
    if int(model_index) >= 0:
        image["gr2_model_index"] = int(model_index)
    if imported_root_texture:
        image["gr2_root_imported_texture"] = True
    image["gr2_imported_texture_path"] = filepath
    _write_imported_texture_baseline(image)


def _active_mesh_object(context, armature=None):
    active = context.view_layer.objects.active if context and context.view_layer else None
    if active and active.type == 'MESH':
        return active
    if armature:
        return _selected_gr2_mesh(context, armature)
    return None


def _resolve_material_target(context, armature, material_name=""):
    material = bpy.data.materials.get(material_name) if material_name else None
    if material is None and armature:
        material = _selected_gr2_material(context, armature)
    if material is None:
        obj = _active_mesh_object(context, armature)
        material = obj.active_material if obj else None
    return material


def _resolve_texture_target(context, armature, image_name=""):
    image = bpy.data.images.get(image_name) if image_name else None
    if image is None and armature:
        image = _selected_gr2_texture(context, armature)
    return image


def _find_principled_node(material):
    if not material or not material.use_nodes or not material.node_tree:
        return None
    for node in material.node_tree.nodes:
        if node.type == 'BSDF_PRINCIPLED':
            return node
    return None


def _first_existing_input(node, names):
    if not node:
        return None
    for name in names:
        socket = node.inputs.get(name)
        if socket:
            return socket
    return None


def _remove_links_to_socket(links, socket, from_node=None):
    if not socket:
        return
    for link in list(links):
        if link.to_socket != socket:
            continue
        if from_node is not None and link.from_node != from_node:
            continue
        links.remove(link)


def _link_socket_once(links, from_socket, to_socket):
    if not from_socket or not to_socket:
        return
    if not any(link.from_socket == from_socket and link.to_socket == to_socket for link in links):
        links.new(from_socket, to_socket)


def _ensure_texture_node(material, image):
    material.use_nodes = True
    nodes = material.node_tree.nodes
    links = material.node_tree.links
    principled = _find_principled_node(material)
    if principled is None:
        principled = nodes.new('ShaderNodeBsdfPrincipled')
        output = next((node for node in nodes if node.type == 'OUTPUT_MATERIAL'), None)
        if output and "Surface" in output.inputs and "BSDF" in principled.outputs:
            links.new(principled.outputs["BSDF"], output.inputs["Surface"])

    tex_node = next(
        (
            node for node in nodes
            if node.type == 'TEX_IMAGE' and node.image == image
        ),
        None,
    )
    if tex_node is None:
        tex_node = nodes.new('ShaderNodeTexImage')
        tex_node.location = (-300, 300)
        tex_node.image = image

    try:
        tex_node.name = f"GR2 Texture - {image.name}"
        tex_node.label = image.name
        tex_node.extension = 'REPEAT'
        tex_node.interpolation = 'Linear'
    except Exception:
        pass

    if principled:
        base_color = principled.inputs.get("Base Color")
        if base_color:
            for link in list(links):
                if link.to_node == principled and link.to_socket == base_color and link.from_node != tex_node:
                    links.remove(link)
        if base_color:
            _link_socket_once(links, tex_node.outputs.get("Color"), base_color)
        alpha_input = principled.inputs.get("Alpha")
        alpha_output = tex_node.outputs.get("Alpha")
        specular_input = _first_existing_input(principled, ("Specular IOR Level", "Specular"))
        alpha_specular = gr2_texture_tools.texture_has_flag(
            image,
            gr2_texture_tools.GR2_TEXTURE_FLAG_ALPHA_SPECULAR,
        )
        auto_alpha_mask = gr2_texture_tools.texture_has_flag(
            image,
            gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK,
        )
        if alpha_specular:
            _remove_links_to_socket(links, alpha_input, tex_node)
            _remove_links_to_socket(links, specular_input)
            _link_socket_once(links, alpha_output, specular_input)
            try:
                if alpha_input and not alpha_input.is_linked:
                    alpha_input.default_value = 1.0
            except Exception:
                pass
            try:
                material.blend_method = 'OPAQUE'
            except Exception:
                pass
        else:
            _remove_links_to_socket(links, specular_input, tex_node)
            if alpha_input:
                for link in list(links):
                    if link.to_node == principled and link.to_socket == alpha_input and link.from_node != tex_node:
                        links.remove(link)
            if (
                alpha_input
                and alpha_output
                and (auto_alpha_mask or getattr(image, "alpha_mode", "NONE") != 'NONE')
            ):
                _link_socket_once(links, alpha_output, alpha_input)
            try:
                if auto_alpha_mask:
                    material.blend_method = 'CLIP'
                elif getattr(image, "alpha_mode", "NONE") != 'NONE':
                    material.blend_method = 'BLEND'
            except Exception:
                pass
    return tex_node


class GR2_OT_import_texture_asset(bpy.types.Operator, ImportHelper):
    """Import an image file into the selected root texture slot"""
    bl_idname = "gr2.import_texture_asset"
    bl_label = "Import GR2 Texture"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ""
    filter_glob: StringProperty(
        default=_TEXTURE_FILTER_GLOB,
        options={'HIDDEN'},
    )

    target_armature: StringProperty(name="Root Armature", default="")
    image_name: StringProperty(name="Texture", default="")
    texture_index: IntProperty(name="Texture Index", default=-1, min=-1)
    texture_name: StringProperty(name="Texture Name", default="")
    replace_selected: BoolProperty(name="Replace Selected Texture", default=False)
    pack_image: BoolProperty(name="Pack Imported Texture", default=False)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        filepath = bpy.path.abspath(self.filepath)
        if not filepath or not os.path.isfile(filepath):
            self.report({'ERROR'}, f"Texture file not found: {filepath or '<empty>'}")
            return {'CANCELLED'}

        item = _selected_texture_item(armature)
        selected_image = bpy.data.images.get(self.image_name) if self.image_name else None
        if selected_image is None:
            selected_image = _selected_gr2_texture(context, armature)
        image = selected_image if self.replace_selected else None

        texture_index = int(self.texture_index)
        if texture_index < 0 and self.replace_selected and item:
            texture_index = int(item.texture_index)
        if texture_index < 0 and self.replace_selected and selected_image is not None:
            texture_index = int(selected_image.get("gr2_texture_index", -1))
        if texture_index < 0:
            texture_index = _next_root_texture_index(armature)

        texture_name = (
            self.texture_name
            or (
                selected_image.get("gr2_texture_name", "")
                if self.replace_selected and selected_image is not None
                else ""
            )
            or (((item.display_name or item.image_name) if item else "") if self.replace_selected else "")
            or os.path.basename(filepath)
        )

        imported_image = _import_texture_image(filepath, image, check_existing=False)
        if not self.replace_selected and texture_name:
            try:
                imported_image.name = texture_name
            except Exception:
                pass
        _tag_root_texture(
            imported_image,
            armature,
            filepath,
            texture_index,
            texture_name,
            model_index=_active_submodel_index(armature),
            imported_root_texture=True,
        )
        if self.pack_image:
            try:
                imported_image.pack()
            except Exception:
                pass

        _append_asset_manifest_operation(
            armature,
            "texture_replace" if self.replace_selected else "texture_import",
            texture_index=int(texture_index),
            texture_name=str(texture_name),
            filepath=filepath,
            image_name=imported_image.name,
            model_index=_active_submodel_index(armature),
        )
        _sync_asset_ui(context, armature)
        _operator_notice(
            self,
            context,
            (
                f"Replaced texture {texture_name}"
                if self.replace_selected
                else f"Imported new texture {texture_name}"
            ),
            icon='IMPORT',
        )
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            item = _selected_texture_item(armature)
            if self.replace_selected:
                image = bpy.data.images.get(self.image_name) if self.image_name else None
                if image is None:
                    image = _selected_gr2_texture(context, armature)
                if image and not self.image_name:
                    self.image_name = image.name
            if self.replace_selected and item:
                self.texture_index = int(item.texture_index)
                self.texture_name = item.display_name or item.image_name
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        box = layout.box()
        box.label(text="Texture", icon='IMAGE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop(self, "replace_selected")
        box.prop_search(self, "image_name", bpy.data, "images")
        box.prop(self, "texture_index")
        box.prop(self, "texture_name")
        box.prop(self, "pack_image")


class GR2_OT_apply_texture_asset(bpy.types.Operator):
    """Assign the active GR2 texture image to a material node tree"""
    bl_idname = "gr2.apply_texture_asset"
    bl_label = "Apply GR2 Texture"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 texture list",
        default="",
    )
    image_name: StringProperty(
        name="Texture",
        description="Texture image to apply",
        default="",
        options={'HIDDEN'},
    )
    material_name: StringProperty(
        name="Material",
        description="Material to receive the texture; defaults to the active GR2 material",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        image = _resolve_texture_target(context, armature, self.image_name)
        if image is None:
            self.report({'ERROR'}, "Select a GR2 texture to apply")
            return {'CANCELLED'}

        material = _resolve_material_target(context, armature, self.material_name)
        if material is None:
            self.report({'ERROR'}, "Select a GR2 material or a mesh with an active material")
            return {'CANCELLED'}

        _ensure_texture_node(material, image)
        material["gr2_applied_texture_name"] = image.name
        material["gr2_applied_texture_path"] = bpy.path.abspath(image.filepath_raw or image.filepath or "")
        material["gr2_applied_texture_index"] = int(image.get("gr2_texture_index", -1))
        _append_asset_manifest_operation(
            armature,
            "texture_apply",
            texture_index=int(image.get("gr2_texture_index", -1)),
            texture_name=image.name,
            material_name=material.name,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Applied texture {image.name} to {material.name}", icon='TEXTURE_DATA')
        return {'FINISHED'}


class GR2_OT_apply_material_asset(bpy.types.Operator):
    """Assign the active GR2 material to a mesh material slot"""
    bl_idname = "gr2.apply_material_asset"
    bl_label = "Apply GR2 Material"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 material list",
        default="",
    )
    material_name: StringProperty(
        name="Material",
        description="Material to assign",
        default="",
        options={'HIDDEN'},
    )
    mesh_object: StringProperty(
        name="Mesh",
        description="Mesh object receiving the material; defaults to the active GR2 mesh",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}

        material = _resolve_material_target(context, armature, self.material_name)
        if material is None:
            self.report({'ERROR'}, "Select a GR2 material to apply")
            return {'CANCELLED'}

        obj = bpy.data.objects.get(self.mesh_object) if self.mesh_object else None
        if obj is None:
            obj = _active_mesh_object(context, armature)
        if obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a GR2 mesh to receive the material")
            return {'CANCELLED'}

        if not obj.material_slots:
            obj.data.materials.append(material)
            slot_index = 0
        else:
            slot_index = max(0, min(obj.active_material_index, len(obj.material_slots) - 1))
            obj.data.materials[slot_index] = material
        obj.active_material_index = slot_index
        obj["gr2_material_binding_overridden"] = True
        obj["gr2_material_binding_material"] = material.name
        _append_asset_manifest_operation(
            armature,
            "material_apply",
            material_name=material.name,
            mesh_object=obj.name,
            slot_index=int(slot_index),
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Applied material {material.name} to {obj.name}", icon='MATERIAL')
        return {'FINISHED'}


class GR2_OT_export_texture_asset(bpy.types.Operator, ExportHelper):
    """Export the selected GR2 texture image"""
    bl_idname = "gr2.export_texture_asset"
    bl_label = "Export GR2 Texture"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ""
    check_extension = False
    filter_glob: StringProperty(
        default=_TEXTURE_FILTER_GLOB,
        options={'HIDDEN'},
    )

    target_armature: StringProperty(name="Root Armature", default="")
    image_name: StringProperty(name="Texture", default="")
    save_mipmaps: BoolProperty(
        name="Save DDS Mipmaps",
        description="Generate and write a full mip chain when exporting DDS textures",
        default=True,
    )
    bake_auto_alpha_mask: BoolProperty(
        name="Bake Auto Alpha Mask",
        description="Bake generated alpha-mask pixels into DDS alpha when Bit 6 is enabled",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = bpy.data.images.get(self.image_name) if self.image_name else None
        if image is None and armature:
            image = _selected_gr2_texture(context, armature)
        item = _selected_texture_item(armature) if armature else None
        filepath = _texture_export_filepath(self.filepath, image, item)
        if not filepath:
            self.report({'ERROR'}, "Choose a texture export path")
            return {'CANCELLED'}

        directory = os.path.dirname(filepath)
        if directory:
            os.makedirs(directory, exist_ok=True)
        try:
            backup_path = _backup_existing_export_file(filepath)
        except Exception as exc:
            self.report({'ERROR'}, f"Could not create texture backup: {exc}")
            return {'CANCELLED'}
        if image is not None:
            _save_image_copy(
                image,
                filepath,
                save_mipmaps=bool(self.save_mipmaps),
                bake_auto_alpha_mask=bool(self.bake_auto_alpha_mask),
            )
            label = image.name
        elif item and item.filepath:
            source_path = bpy.path.abspath(item.filepath)
            if not os.path.isfile(source_path):
                self.report({'ERROR'}, f"Texture source file not found: {source_path}")
                return {'CANCELLED'}
            shutil.copy2(source_path, filepath)
            label = item.display_name or item.image_name
        else:
            self.report({'ERROR'}, "Select a GR2 texture to export")
            return {'CANCELLED'}

        details = ""
        if image is not None and os.path.splitext(filepath)[1].lower() == ".dds":
            try:
                details = f" ({int(image.get('gr2_dds_last_saved_mip_count', 1) or 1)} mip(s))"
            except Exception:
                details = ""
        _operator_notice(
            self,
            context,
            (
                f"Exported texture {label} to {os.path.basename(filepath)}{details}"
                + (f" (backup: {os.path.basename(backup_path)})" if backup_path else "")
            ),
            icon='EXPORT',
        )
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
        image = bpy.data.images.get(self.image_name) if self.image_name else None
        if image is None and armature:
            image = _selected_gr2_texture(context, armature)
        item = _selected_texture_item(armature) if armature else None
        if image and not self.image_name:
            self.image_name = image.name

        if not self.filepath:
            directory = ""
            if image:
                image_path = bpy.path.abspath(image.filepath_raw or image.filepath or "")
                directory = os.path.dirname(image_path) if image_path else ""
            if not directory and armature:
                source_path = bpy.path.abspath(armature.get("gr2_source_path", "") or "")
                directory = os.path.dirname(source_path) if source_path else ""
            if not directory or not os.path.isdir(directory):
                directory = os.path.expanduser("~")
            self.filepath = os.path.join(directory, _texture_export_filename(image, item))
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        box = layout.box()
        box.label(text="Texture", icon='IMAGE_DATA')
        box.prop_search(self, "target_armature", context.scene, "objects")
        box.prop_search(self, "image_name", bpy.data, "images")
        box.prop(self, "save_mipmaps")
        box.prop(self, "bake_auto_alpha_mask")


class GR2_OT_select_mesh_asset(bpy.types.Operator):
    """Select the active GR2 mesh object"""
    bl_idname = "gr2.select_mesh_asset"
    bl_label = "Select GR2 Mesh"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 mesh list",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        obj = _selected_gr2_mesh(context, armature)
        if not obj:
            self.report({'ERROR'}, "No GR2 mesh is selected")
            return {'CANCELLED'}
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')
        for selected in context.selected_objects:
            selected.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        _operator_notice(self, context, f"Selected mesh {obj.name}", icon='MESH_DATA')
        return {'FINISHED'}


class GR2_OT_select_material_user(bpy.types.Operator):
    """Select a mesh using the active GR2 material"""
    bl_idname = "gr2.select_material_user"
    bl_label = "Select GR2 Material User"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 material list",
        default="",
    )

    material_name: StringProperty(
        name="Material",
        description="Material to find on a GR2 mesh",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        material = bpy.data.materials.get(self.material_name) if self.material_name else None
        if material is None:
            material = _selected_gr2_material(context, armature)
        if material is None:
            self.report({'ERROR'}, "No GR2 material is selected")
            return {'CANCELLED'}

        for obj in _gr2_mesh_objects(context, armature):
            for slot_index, slot in enumerate(obj.material_slots):
                if slot.material == material:
                    if context.object and context.object.mode != 'OBJECT':
                        bpy.ops.object.mode_set(mode='OBJECT')
                    for selected in context.selected_objects:
                        selected.select_set(False)
                    obj.select_set(True)
                    context.view_layer.objects.active = obj
                    obj.active_material_index = slot_index
                    _operator_notice(self, context, f"Selected {obj.name} using {material.name}", icon='MATERIAL')
                    return {'FINISHED'}

        self.report({'ERROR'}, f"No visible GR2 mesh uses {material.name}")
        return {'CANCELLED'}


class GR2_OT_reload_texture_asset(bpy.types.Operator):
    """Reload the active GR2 texture image from disk"""
    bl_idname = "gr2.reload_texture_asset"
    bl_label = "Reload GR2 Texture"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 texture list",
        default="",
    )

    image_name: StringProperty(
        name="Image",
        description="Texture image to reload",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        image = bpy.data.images.get(self.image_name) if self.image_name else None
        if image is None:
            image = _selected_gr2_texture(context, armature)
        if image is None:
            repair_result = _repair_gr2_textures_when_missing(context, armature)
            if repair_result and repair_result.get("status") == "ok":
                created = int(repair_result.get("textures_created", 0) or 0)
                assigned = int(repair_result.get("materials_assigned", 0) or 0)
                if created or assigned:
                    _operator_notice(
                        self,
                        context,
                        f"Loaded {created} embedded texture(s), assigned {assigned} material(s)",
                        icon='TEXTURE_DATA',
                    )
                    return {'FINISHED'}
            self.report({'ERROR'}, "No GR2 texture is selected")
            return {'CANCELLED'}

        try:
            image.reload()
        except Exception as exc:
            self.report({'ERROR'}, f"Texture reload failed: {exc}")
            return {'CANCELLED'}
        gr2_texture_tools.update_texture_metadata(image, _texture_path(image))
        armature["gr2_asset_ui_signature"] = ""
        _queue_asset_ui_sync(armature)
        _operator_notice(self, context, f"Reloaded texture {image.name}", icon='FILE_REFRESH')
        return {'FINISHED'}



def _gr2_material_node_images(material):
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


def _gr2_materials_using_texture(image):
    if image is None:
        return []
    materials = []
    for material in bpy.data.materials:
        if image in _gr2_material_node_images(material):
            materials.append(material)
    return materials


def _refresh_materials_for_texture(image):
    refreshed = 0
    for material in _gr2_materials_using_texture(image):
        _ensure_texture_node(material, image)
        refreshed += 1
    return refreshed


def _gr2_meshes_using_material(context, armature, material):
    if material is None:
        return []
    return [
        obj for obj in _gr2_mesh_objects(context, armature)
        if any(slot.material == material for slot in obj.material_slots)
    ]


def _active_or_selected_gr2_mesh(context, armature):
    active = _active_mesh_object(context, armature)
    if active and active.type == 'MESH':
        return active
    return _selected_gr2_mesh(context, armature)


def _resolve_material_scope_meshes(context, armature, material, scope):
    scope = str(scope or 'ACTIVE_MESH')
    if scope == 'ROOT':
        return _gr2_meshes_using_material(context, armature, material)
    obj = _active_or_selected_gr2_mesh(context, armature)
    if obj and obj.type == 'MESH':
        return [obj]
    return _gr2_meshes_using_material(context, armature, material)


def _resolve_texture_scope_materials(context, armature, image, scope):
    scope = str(scope or 'ACTIVE_MATERIAL')
    if scope == 'ROOT':
        return _gr2_materials_using_texture(image)
    material = _resolve_material_target(context, armature, "")
    if material:
        return [material]
    return _gr2_materials_using_texture(image)


def _remove_material_from_mesh(obj, material):
    if obj is None or obj.type != 'MESH' or material is None:
        return 0
    removed = 0
    for slot_index in reversed(range(len(obj.material_slots))):
        if obj.material_slots[slot_index].material != material:
            continue
        obj.data.materials.pop(index=slot_index)
        removed += 1
    if removed:
        material_count = max(1, len(obj.material_slots))
        for poly in obj.data.polygons:
            poly.material_index = min(poly.material_index, material_count - 1)
        obj["gr2_material_binding_overridden"] = True
    return removed


def _remove_texture_from_material(material, image):
    if not material or image is None or not material.use_nodes or not material.node_tree:
        return 0
    nodes = material.node_tree.nodes
    removed = 0
    for node in list(nodes):
        if node.type == 'TEX_IMAGE' and getattr(node, "image", None) == image:
            nodes.remove(node)
            removed += 1
    return removed


def _swap_texture_in_material(material, old_image, new_image):
    if not material or old_image is None or new_image is None or not material.use_nodes or not material.node_tree:
        return 0
    count = 0
    for node in material.node_tree.nodes:
        if node.type == 'TEX_IMAGE' and getattr(node, "image", None) == old_image:
            node.image = new_image
            try:
                node.label = new_image.name
            except Exception:
                pass
            count += 1
    return count


def _select_only_object(context, obj):
    if context.object and context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for selected in context.selected_objects:
        selected.select_set(False)
    obj.select_set(True)
    context.view_layer.objects.active = obj


def _texture_path(image):
    if not image:
        return ""
    return bpy.path.abspath(
        image.get("gr2_imported_texture_path", "")
        or getattr(image, "filepath_raw", "")
        or getattr(image, "filepath", "")
        or ""
    )


class GR2_OT_set_texture_flag(bpy.types.Operator):
    """Set one of the GR2 texture behavior bits stored on the selected image"""
    bl_idname = "gr2.set_texture_flag"
    bl_label = "Set GR2 Texture Flag"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="", options={'HIDDEN'})
    flag: IntProperty(name="Flag", default=0, options={'HIDDEN'})
    value: BoolProperty(name="Enabled", default=False, options={'HIDDEN'})

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        if image is None:
            self.report({'ERROR'}, "Select a GR2 texture")
            return {'CANCELLED'}

        flag = int(self.flag)
        known_flags = {
            gr2_texture_tools.GR2_TEXTURE_FLAG_ALPHA_SPECULAR: "Alpha Specular",
            gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK: "Auto Alpha Mask",
        }
        if flag not in known_flags:
            self.report({'ERROR'}, f"Unsupported texture flag: {flag}")
            return {'CANCELLED'}

        enabled = bool(self.value)
        flags = gr2_texture_tools.set_texture_flag(image, flag, enabled)
        if enabled and flag in {
            gr2_texture_tools.GR2_TEXTURE_FLAG_ALPHA_SPECULAR,
            gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK,
        }:
            try:
                image.alpha_mode = "CHANNEL_PACKED"
            except Exception:
                pass
        material_count = _refresh_materials_for_texture(image)

        if armature:
            _append_asset_manifest_operation(
                armature,
                "texture_flag",
                texture_name=image.name,
                flag=int(flag),
                value=enabled,
                flags=int(flags),
            )
            armature["gr2_asset_ui_signature"] = ""
            _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(
            self,
            context,
            f"{known_flags[flag]} {'enabled' if enabled else 'disabled'} for {image.name}"
            + (f" ({material_count} material(s))" if material_count else ""),
            icon='TEXTURE_DATA',
        )
        return {'FINISHED'}


class GR2_OT_generate_texture_alpha_mask(bpy.types.Operator):
    """Generate an alpha mask from the selected texture RGB values"""
    bl_idname = "gr2.generate_texture_alpha_mask"
    bl_label = "Generate Alpha Mask"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="", options={'HIDDEN'})
    threshold: FloatProperty(
        name="Threshold",
        description="RGB luminance cutoff used for hard alpha-mask generation",
        default=0.5,
        min=0.0,
        max=1.0,
        soft_min=0.0,
        soft_max=1.0,
    )
    softness: FloatProperty(
        name="Softness",
        description="Blend range around the threshold; zero produces a hard mask",
        default=0.0,
        min=0.0,
        max=1.0,
        soft_min=0.0,
        soft_max=1.0,
    )
    invert: BoolProperty(
        name="Invert",
        description="Invert generated alpha values",
        default=False,
    )
    set_bit: BoolProperty(
        name="Enable Bit 6",
        description="Mark the texture as an auto alpha-mask texture",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        if image is None:
            self.report({'ERROR'}, "Select a GR2 texture")
            return {'CANCELLED'}

        ok = gr2_texture_tools.generate_alpha_mask(
            image,
            threshold=float(self.threshold),
            softness=float(self.softness),
            invert=bool(self.invert),
        )
        if not ok:
            self.report({'ERROR'}, "Texture pixels are not readable")
            return {'CANCELLED'}
        if not self.set_bit:
            gr2_texture_tools.set_texture_flag(
                image,
                gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK,
                False,
            )
        material_count = _refresh_materials_for_texture(image)

        if armature:
            _append_asset_manifest_operation(
                armature,
                "texture_alpha_mask_generate",
                texture_name=image.name,
                threshold=float(self.threshold),
                softness=float(self.softness),
                invert=bool(self.invert),
                bit6=bool(self.set_bit),
            )
            armature["gr2_asset_ui_signature"] = ""
            _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(
            self,
            context,
            f"Generated alpha mask for {image.name}"
            + (f" ({material_count} material(s))" if material_count else ""),
            icon='TEXTURE_DATA',
        )
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
        image = _resolve_texture_target(context, armature, self.image_name)
        if image:
            self.image_name = image.name
            self.threshold = float(image.get("gr2_alpha_mask_threshold", self.threshold) or self.threshold)
            self.softness = float(image.get("gr2_alpha_mask_softness", self.softness) or self.softness)
            self.invert = bool(image.get("gr2_alpha_mask_invert", self.invert))
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop_search(self, "image_name", bpy.data, "images")
        layout.prop(self, "threshold")
        layout.prop(self, "softness")
        layout.prop(self, "invert")
        layout.prop(self, "set_bit")


class GR2_OT_edit_mesh_asset(bpy.types.Operator):
    """Select the active GR2 mesh and enter Edit Mode for geometry edits"""
    bl_idname = "gr2.edit_mesh_asset"
    bl_label = "Edit GR2 Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    mesh_object: StringProperty(name="Mesh", default="", options={'HIDDEN'})

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        obj = bpy.data.objects.get(self.mesh_object) if self.mesh_object else None
        if obj is None:
            obj = _selected_gr2_mesh(context, armature)
        if not armature or obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a GR2 mesh")
            return {'CANCELLED'}
        _select_only_object(context, obj)
        bpy.ops.object.mode_set(mode='EDIT')
        obj["gr2_mesh_modified"] = True
        _append_asset_manifest_operation(armature, "mesh_edit", mesh_object=obj.name)
        _operator_notice(self, context, f"Editing mesh {obj.name}", icon='EDITMODE_HLT')
        return {'FINISHED'}


class GR2_OT_apply_mesh_customization(bpy.types.Operator):
    """Bake active mesh customizations that the GR2 exporter reads from Blender mesh data"""
    bl_idname = "gr2.apply_mesh_customization"
    bl_label = "Apply Mesh Customization"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    mesh_object: StringProperty(name="Mesh", default="", options={'HIDDEN'})
    apply_modifiers: BoolProperty(
        name="Apply Modifiers",
        description="Bake the evaluated modifier stack into the mesh data before export",
        default=True,
    )
    shading: EnumProperty(
        name="Shading",
        items=(
            ('KEEP', "Keep", "Leave polygon smoothing unchanged"),
            ('SMOOTH', "Smooth", "Set all polygons smooth"),
            ('FLAT', "Flat", "Set all polygons flat"),
        ),
        default='KEEP',
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        obj = bpy.data.objects.get(self.mesh_object) if self.mesh_object else None
        if obj is None:
            obj = _selected_gr2_mesh(context, armature)
        if not armature or obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a GR2 mesh")
            return {'CANCELLED'}
        _select_only_object(context, obj)
        old_mesh = obj.data
        if self.apply_modifiers:
            depsgraph = context.evaluated_depsgraph_get()
            evaluated = obj.evaluated_get(depsgraph)
            new_mesh = bpy.data.meshes.new_from_object(evaluated, depsgraph=depsgraph, preserve_all_data_layers=True)
            new_mesh.name = f"{old_mesh.name}_custom"
            for material in old_mesh.materials:
                if material and material.name not in {slot_mat.name for slot_mat in new_mesh.materials if slot_mat}:
                    new_mesh.materials.append(material)
            obj.data = new_mesh
            if old_mesh.users == 0:
                bpy.data.meshes.remove(old_mesh)
        if self.shading in {'SMOOTH', 'FLAT'}:
            smooth = self.shading == 'SMOOTH'
            for polygon in obj.data.polygons:
                polygon.use_smooth = smooth
        obj["gr2_mesh_modified"] = True
        obj["gr2_mesh_customization_applied"] = True
        _append_asset_manifest_operation(
            armature,
            "mesh_customize",
            mesh_object=obj.name,
            apply_modifiers=bool(self.apply_modifiers),
            shading=self.shading,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Applied mesh customization to {obj.name}", icon='MODIFIER')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            obj = _selected_gr2_mesh(context, armature)
            if obj:
                self.mesh_object = obj.name
        return context.window_manager.invoke_props_dialog(self)


class GR2_OT_remove_mesh_asset(bpy.types.Operator):
    """Remove the selected GR2 mesh object from the Blender scene"""
    bl_idname = "gr2.remove_mesh_asset"
    bl_label = "Remove GR2 Mesh"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    mesh_object: StringProperty(name="Mesh", default="", options={'HIDDEN'})
    remove_data: BoolProperty(name="Remove Mesh Data", default=True)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        obj = bpy.data.objects.get(self.mesh_object) if self.mesh_object else None
        if obj is None:
            obj = _selected_gr2_mesh(context, armature)
        if not armature or obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "Select a GR2 mesh")
            return {'CANCELLED'}
        mesh_name = obj.name
        mesh_data = obj.data
        mesh_index = int(obj.get("gr2_mesh_index", -1))
        bpy.data.objects.remove(obj, do_unlink=True)
        if self.remove_data and mesh_data and mesh_data.users == 0:
            bpy.data.meshes.remove(mesh_data)
        _append_asset_manifest_operation(armature, "mesh_remove", mesh_object=mesh_name, mesh_index=mesh_index)
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Removed mesh {mesh_name}", icon='TRASH')
        return {'FINISHED'}


class GR2_OT_remove_material_asset(bpy.types.Operator):
    """Unlink the selected GR2 material from mesh slots"""
    bl_idname = "gr2.remove_material_asset"
    bl_label = "Remove GR2 Material"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    material_name: StringProperty(name="Material", default="", options={'HIDDEN'})
    scope: EnumProperty(
        name="Scope",
        items=(
            ('ACTIVE_MESH', "Active Mesh", "Remove from the active/selected GR2 mesh"),
            ('ROOT', "Whole Root", "Remove from every GR2 mesh in the active root"),
        ),
        default='ACTIVE_MESH',
    )
    remove_datablock: BoolProperty(name="Remove Unused Datablock", default=False)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        material = _resolve_material_target(context, armature, self.material_name)
        if not armature or material is None:
            self.report({'ERROR'}, "Select a GR2 material")
            return {'CANCELLED'}
        removed_slots = 0
        touched = []
        for obj in _resolve_material_scope_meshes(context, armature, material, self.scope):
            count = _remove_material_from_mesh(obj, material)
            if count:
                removed_slots += count
                touched.append(obj.name)
        if not removed_slots:
            self.report({'ERROR'}, f"No material slots using {material.name} were found")
            return {'CANCELLED'}
        material_name = material.name
        if self.remove_datablock and material.users == 0:
            bpy.data.materials.remove(material)
        _append_asset_manifest_operation(
            armature,
            "material_remove",
            material_name=material_name,
            scope=self.scope,
            mesh_objects=touched,
            slots_removed=removed_slots,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Removed {material_name} from {removed_slots} slot(s)", icon='TRASH')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            material = _selected_gr2_material(context, armature)
            if material:
                self.material_name = material.name
        return context.window_manager.invoke_props_dialog(self)


class GR2_OT_swap_material_asset(bpy.types.Operator):
    """Swap one GR2 material for another on active/root mesh slots"""
    bl_idname = "gr2.swap_material_asset"
    bl_label = "Swap GR2 Material"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    material_name: StringProperty(name="From Material", default="", options={'HIDDEN'})
    replacement_material_name: StringProperty(name="To Material", default="")
    scope: EnumProperty(
        name="Scope",
        items=(
            ('ACTIVE_MESH', "Active Mesh", "Swap on the active/selected GR2 mesh"),
            ('ROOT', "Whole Root", "Swap on every GR2 mesh in the active root"),
        ),
        default='ACTIVE_MESH',
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        material = _resolve_material_target(context, armature, self.material_name)
        replacement = bpy.data.materials.get(self.replacement_material_name)
        if not armature or material is None:
            self.report({'ERROR'}, "Select a GR2 material to replace")
            return {'CANCELLED'}
        if replacement is None:
            self.report({'ERROR'}, "Choose a replacement material")
            return {'CANCELLED'}
        swapped = 0
        touched = []
        for obj in _resolve_material_scope_meshes(context, armature, material, self.scope):
            object_swaps = 0
            for slot_index, slot in enumerate(obj.material_slots):
                if slot.material == material:
                    obj.data.materials[slot_index] = replacement
                    swapped += 1
                    object_swaps += 1
            if object_swaps:
                obj["gr2_material_binding_overridden"] = True
                obj["gr2_material_binding_material"] = replacement.name
                touched.append(obj.name)
        if not swapped:
            self.report({'ERROR'}, f"No slots using {material.name} were found")
            return {'CANCELLED'}
        _append_asset_manifest_operation(
            armature,
            "material_swap",
            from_material=material.name,
            to_material=replacement.name,
            scope=self.scope,
            mesh_objects=touched,
            slots_swapped=swapped,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Swapped {swapped} material slot(s)", icon='MATERIAL')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            material = _selected_gr2_material(context, armature)
            if material:
                self.material_name = material.name
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "replacement_material_name", bpy.data, "materials")
        layout.prop(self, "scope")


class GR2_OT_remove_texture_asset(bpy.types.Operator):
    """Unlink the selected GR2 texture from material node trees"""
    bl_idname = "gr2.remove_texture_asset"
    bl_label = "Remove GR2 Texture"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="", options={'HIDDEN'})
    scope: EnumProperty(
        name="Scope",
        items=(
            ('ACTIVE_MATERIAL', "Active Material", "Remove from the active/selected GR2 material"),
            ('ROOT', "Whole Root", "Remove from every material node tree using this texture"),
        ),
        default='ACTIVE_MATERIAL',
    )
    remove_datablock: BoolProperty(name="Remove Unused Image", default=False)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        if not armature or image is None:
            self.report({'ERROR'}, "Select a GR2 texture")
            return {'CANCELLED'}
        removed_nodes = 0
        touched = []
        for material in _resolve_texture_scope_materials(context, armature, image, self.scope):
            count = _remove_texture_from_material(material, image)
            if count:
                removed_nodes += count
                touched.append(material.name)
        if not removed_nodes:
            self.report({'ERROR'}, f"No material nodes using {image.name} were found")
            return {'CANCELLED'}
        image_name = image.name
        if self.remove_datablock and image.users == 0:
            bpy.data.images.remove(image, do_unlink=True)
        _append_asset_manifest_operation(
            armature,
            "texture_remove",
            texture_name=image_name,
            scope=self.scope,
            materials=touched,
            nodes_removed=removed_nodes,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Removed {image_name} from {removed_nodes} node(s)", icon='TRASH')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            image = _selected_gr2_texture(context, armature)
            if image:
                self.image_name = image.name
        return context.window_manager.invoke_props_dialog(self)


class GR2_OT_swap_texture_asset(bpy.types.Operator):
    """Swap one GR2 texture image for another in material node trees"""
    bl_idname = "gr2.swap_texture_asset"
    bl_label = "Swap GR2 Texture"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="From Texture", default="", options={'HIDDEN'})
    replacement_image_name: StringProperty(name="To Texture", default="")
    scope: EnumProperty(
        name="Scope",
        items=(
            ('ACTIVE_MATERIAL', "Active Material", "Swap in the active/selected GR2 material"),
            ('ROOT', "Whole Root", "Swap in every material node tree using this texture"),
        ),
        default='ACTIVE_MATERIAL',
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        replacement = bpy.data.images.get(self.replacement_image_name)
        if not armature or image is None:
            self.report({'ERROR'}, "Select a GR2 texture to replace")
            return {'CANCELLED'}
        if replacement is None:
            self.report({'ERROR'}, "Choose a replacement texture")
            return {'CANCELLED'}
        swapped = 0
        touched = []
        for material in _resolve_texture_scope_materials(context, armature, image, self.scope):
            count = _swap_texture_in_material(material, image, replacement)
            if count:
                material["gr2_applied_texture_name"] = replacement.name
                material["gr2_applied_texture_path"] = _texture_path(replacement)
                material["gr2_applied_texture_index"] = int(replacement.get("gr2_texture_index", -1))
                swapped += count
                touched.append(material.name)
        if not swapped:
            self.report({'ERROR'}, f"No material nodes using {image.name} were found")
            return {'CANCELLED'}
        _append_asset_manifest_operation(
            armature,
            "texture_swap",
            from_texture=image.name,
            to_texture=replacement.name,
            scope=self.scope,
            materials=touched,
            nodes_swapped=swapped,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Swapped {swapped} texture node(s)", icon='TEXTURE_DATA')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            image = _selected_gr2_texture(context, armature)
            if image:
                self.image_name = image.name
        return context.window_manager.invoke_props_dialog(self)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "replacement_image_name", bpy.data, "images")
        layout.prop(self, "scope")


class GR2_OT_paint_texture_asset(bpy.types.Operator):
    """Select the texture's material user and enter Texture Paint mode"""
    bl_idname = "gr2.paint_texture_asset"
    bl_label = "Paint GR2 Texture"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="", options={'HIDDEN'})
    material_name: StringProperty(name="Material", default="", options={'HIDDEN'})
    paint_alpha: BoolProperty(name="Paint Alpha", default=False, options={'HIDDEN'})

    @classmethod
    def description(cls, context, properties):
        if getattr(properties, "paint_alpha", False):
            return "Select the texture's material user and paint the DDS alpha mask"
        return "Select the texture's material user and paint RGB texture color"

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        material = _resolve_material_target(context, armature, self.material_name)
        if not armature or image is None:
            self.report({'ERROR'}, "Select a GR2 texture")
            return {'CANCELLED'}
        if material is None or image not in _gr2_material_node_images(material):
            materials = _gr2_materials_using_texture(image)
            material = materials[0] if materials else material
        obj = None
        if material:
            meshes = _gr2_meshes_using_material(context, armature, material)
            obj = meshes[0] if meshes else None
        if obj is None:
            obj = _active_or_selected_gr2_mesh(context, armature)
        if obj is None or obj.type != 'MESH':
            self.report({'ERROR'}, "No GR2 mesh uses the selected texture")
            return {'CANCELLED'}
        if self.paint_alpha:
            gr2_texture_tools.set_texture_flag(
                image,
                gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK,
                True,
            )
            image["gr2_alpha_mask_manual"] = True
            image["gr2_alpha_mask_auto_generate"] = False
            try:
                image.alpha_mode = "CHANNEL_PACKED"
            except Exception:
                pass
        _select_only_object(context, obj)
        if material and material.name in [slot.material.name for slot in obj.material_slots if slot.material]:
            for index, slot in enumerate(obj.material_slots):
                if slot.material == material:
                    obj.active_material_index = index
                    break
        if material:
            _ensure_texture_node(material, image)
        try:
            context.scene.tool_settings.image_paint.canvas = image
        except Exception:
            pass
        try:
            bpy.ops.object.mode_set(mode='TEXTURE_PAINT')
        except Exception as exc:
            self.report({'ERROR'}, f"Could not enter Texture Paint mode: {exc}")
            return {'CANCELLED'}
        try:
            bpy.ops.wm.tool_set_by_id(name="builtin_brush.Draw")
        except Exception:
            pass
        if self.paint_alpha:
            try:
                brush = context.scene.tool_settings.image_paint.brush
                if brush:
                    try:
                        brush.blend = 'ADD_ALPHA'
                    except Exception:
                        pass
                    try:
                        brush.color = (1.0, 1.0, 1.0)
                        brush.strength = 1.0
                    except Exception:
                        pass
            except Exception:
                pass
        _append_asset_manifest_operation(
            armature,
            "texture_alpha_paint" if self.paint_alpha else "texture_paint",
            texture_name=image.name,
            material_name=material.name if material else "",
            mesh_object=obj.name,
        )
        _operator_notice(
            self,
            context,
            f"Painting {'alpha for ' if self.paint_alpha else ''}texture {image.name}",
            icon='BRUSH_DATA',
        )
        return {'FINISHED'}


class GR2_OT_open_texture_asset(bpy.types.Operator):
    """Open the selected GR2 texture file with the operating system"""
    bl_idname = "gr2.open_texture_asset"
    bl_label = "Open GR2 Texture"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="", options={'HIDDEN'})

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        path = _texture_path(image)
        if not path:
            self.report({'ERROR'}, "Selected texture has no source path")
            return {'CANCELLED'}
        if not os.path.exists(path):
            self.report({'ERROR'}, f"Texture path does not exist: {path}")
            return {'CANCELLED'}
        try:
            bpy.ops.wm.path_open(filepath=path)
        except Exception as exc:
            self.report({'ERROR'}, f"Failed to open texture: {exc}")
            return {'CANCELLED'}
        _operator_notice(self, context, f"Opened texture {image.name}", icon='IMAGE_DATA')
        return {'FINISHED'}


class GR2_OT_edit_model_source_path(bpy.types.Operator, ImportHelper):
    """Edit the active root model source path used by GR2 asset tools"""
    bl_idname = "gr2.edit_model_source_path"
    bl_label = "Edit GR2 Model Source Path"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(default="*.gr2;*.grn", options={'HIDDEN'})
    target_armature: StringProperty(name="Target Armature", default="")
    update_related_assets: BoolProperty(
        name="Update Related Assets",
        description="Update mesh/material/image/action GR2 source markers that pointed at the old model path",
        default=True,
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if not armature:
            self.report({'ERROR'}, "Select a root armature")
            return {'CANCELLED'}
        filepath = bpy.path.abspath(self.filepath)
        if not filepath:
            self.report({'ERROR'}, "Choose a GR2 model source path")
            return {'CANCELLED'}
        old_path = armature.get("gr2_source_path", "")
        armature["gr2_source_path"] = filepath
        updated = 0
        if self.update_related_assets:
            for obj in bpy.data.objects:
                if obj.get("gr2_source_path", "") and (not old_path or _same_path(obj.get("gr2_source_path", ""), old_path)):
                    obj["gr2_source_path"] = filepath
                    updated += 1
            for material in bpy.data.materials:
                if material.get("gr2_source_path", "") and (not old_path or _same_path(material.get("gr2_source_path", ""), old_path)):
                    material["gr2_source_path"] = filepath
                    updated += 1
            for image in bpy.data.images:
                if image.get("gr2_source_path", "") and (not old_path or _same_path(image.get("gr2_source_path", ""), old_path)):
                    image["gr2_source_path"] = filepath
                    updated += 1
            for action in bpy.data.actions:
                if action.get("gr2_model_path", "") and (not old_path or _same_path(action.get("gr2_model_path", ""), old_path)):
                    action["gr2_model_path"] = filepath
                    updated += 1
        _append_asset_manifest_operation(
            armature,
            "model_source_path_edit",
            old_path=old_path,
            new_path=filepath,
            related_updated=updated,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Updated GR2 model source path ({updated} related marker(s))", icon='FILE')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            if not self.filepath:
                self.filepath = armature.get("gr2_source_path", "")
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop(self, "update_related_assets")


class GR2_OT_edit_texture_source_path(bpy.types.Operator, ImportHelper):
    """Edit the selected texture image source path"""
    bl_idname = "gr2.edit_texture_source_path"
    bl_label = "Edit GR2 Texture Source Path"
    bl_options = {'REGISTER', 'UNDO', 'PRESET'}

    filename_ext = ""
    filter_glob: StringProperty(default=_TEXTURE_FILTER_GLOB, options={'HIDDEN'})
    target_armature: StringProperty(name="Target Armature", default="")
    image_name: StringProperty(name="Texture", default="")
    reload_image: BoolProperty(name="Reload Image", default=True)

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        image = _resolve_texture_target(context, armature, self.image_name)
        if not armature or image is None:
            self.report({'ERROR'}, "Select a GR2 texture")
            return {'CANCELLED'}
        filepath = bpy.path.abspath(self.filepath)
        if not filepath:
            self.report({'ERROR'}, "Choose a texture source path")
            return {'CANCELLED'}
        old_path = _texture_path(image)
        image.filepath = filepath
        image.filepath_raw = filepath
        image["gr2_imported_texture_path"] = filepath
        if not image.get("gr2_original_texture_path", "") and old_path:
            image["gr2_original_texture_path"] = old_path
        if armature.get("gr2_source_path", ""):
            image["gr2_source_path"] = armature.get("gr2_source_path", "")
        if self.reload_image and os.path.isfile(filepath):
            try:
                image.reload()
            except Exception as exc:
                self.report({'WARNING'}, f"Texture path updated but reload failed: {exc}")
        elif self.reload_image:
            self.report({'WARNING'}, f"Texture path updated but file does not exist: {filepath}")
        _write_imported_texture_baseline(image)
        _append_asset_manifest_operation(
            armature,
            "texture_source_path_edit",
            texture_name=image.name,
            old_path=old_path,
            new_path=filepath,
        )
        armature["gr2_asset_ui_signature"] = ""
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Updated texture path for {image.name}", icon='FILE')
        return {'FINISHED'}

    def invoke(self, context, event):
        armature = _resolve_armature(self.target_armature, context) or _active_armature(context)
        if armature:
            self.target_armature = armature.name
            image = _selected_gr2_texture(context, armature)
            if image:
                self.image_name = image.name
                if not self.filepath:
                    self.filepath = _texture_path(image)
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False
        layout.prop_search(self, "target_armature", context.scene, "objects")
        layout.prop_search(self, "image_name", bpy.data, "images")
        layout.prop(self, "reload_image")

class GR2_OT_refresh_attachments(bpy.types.Operator):
    """Refresh the visible GR2 attachment list"""
    bl_idname = "gr2.refresh_attachments"
    bl_label = "Refresh GR2 Attachments"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 attachment list",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}
        armature["gr2_attachment_ui_signature"] = ""
        _sync_attachment_ui(context, armature)
        _operator_notice(self, context, f"Attachments refreshed ({len(armature.gr2_attachment_items)} item(s))", icon='FILE_REFRESH')
        return {'FINISHED'}


class GR2_OT_select_attachment(bpy.types.Operator):
    """Select the active GR2 attachment control object"""
    bl_idname = "gr2.select_attachment"
    bl_label = "Select GR2 Attachment"
    bl_options = {'REGISTER'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 attachment list",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        obj = _selected_attachment_object(context, armature)
        if not obj:
            self.report({'ERROR'}, "No GR2 attachment is selected")
            return {'CANCELLED'}
        for selected in context.selected_objects:
            selected.select_set(False)
        obj.select_set(True)
        context.view_layer.objects.active = obj
        _operator_notice(self, context, f"Selected attachment {obj.name}", icon='RESTRICT_SELECT_OFF')
        return {'FINISHED'}


class GR2_OT_snap_attachment_to_bone(bpy.types.Operator):
    """Move the active GR2 attachment to its selected bind bone"""
    bl_idname = "gr2.snap_attachment_to_bone"
    bl_label = "Snap GR2 Attachment To Bone"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 attachment list",
        default="",
    )

    attachment_object: StringProperty(
        name="Attachment Object",
        description="Attachment control object to snap",
        default="",
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature:
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        obj = bpy.data.objects.get(self.attachment_object) if self.attachment_object else None
        if obj is None:
            obj = _selected_attachment_object(context, armature)
        if obj is None:
            self.report({'ERROR'}, "No GR2 attachment is selected")
            return {'CANCELLED'}

        bone_name = obj.get("gr2_attachment_bone", "")
        prop_bone = getattr(obj, "gr2_attachment_bind_bone", "")
        if prop_bone and prop_bone != '__NONE__':
            bone_name = prop_bone
        if not bone_name and obj.parent == armature and obj.parent_type == 'BONE':
            bone_name = obj.parent_bone
        if not bone_name:
            bone_name = _preferred_attachment_bone(armature, obj.get("gr2_attachment_path", ""))
        if not bone_name:
            self.report({'ERROR'}, "No bind bone is available")
            return {'CANCELLED'}

        ok, message = _snap_attachment_to_bone(context, obj, bone_name)
        if not ok:
            self.report({'ERROR'}, message)
            return {'CANCELLED'}

        armature["gr2_attachment_ui_signature"] = ""
        _sync_attachment_ui(context, armature)
        _operator_notice(self, context, message, icon='BONE_DATA')
        return {'FINISHED'}


class GR2_OT_remove_attachment(bpy.types.Operator):
    """Remove the active GR2 attachment and its child objects"""
    bl_idname = "gr2.remove_attachment"
    bl_label = "Remove GR2 Attachment"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the GR2 attachment list",
        default="",
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        obj = _selected_attachment_object(context, armature)
        if not armature or not obj:
            self.report({'ERROR'}, "No GR2 attachment is selected")
            return {'CANCELLED'}

        obj_path = obj.get("gr2_attachment_path", "") or obj.get("gr2_source_path", "")
        if (
            obj.type == 'ARMATURE'
            and obj.get("gr2_attachment_mode", "") == 'MOUNT'
            and obj.get("gr2_attachment_target", "") == armature.name
            and not _looks_like_mount_path(obj_path)
        ):
            if _detach_armature_from_mount(obj, armature.name):
                armature["gr2_attachment_ui_signature"] = ""
                obj["gr2_attachment_ui_signature"] = ""
                _sync_attachment_ui(context, armature)
                _sync_attachment_ui(context, obj)
                _sync_asset_ui_after_scene_change(context, armature)
                _operator_notice(self, context, f"Detached mount rider {obj.name}", icon='UNLINKED')
                return {'FINISHED'}

        to_remove = _attachment_removal_objects(obj, armature)
        detached = []
        target_name = obj.get("gr2_attachment_target", "")
        target = bpy.data.objects.get(target_name) if target_name else None
        for candidate in (armature, target):
            if (
                candidate
                and candidate.type == 'ARMATURE'
                and candidate.parent in to_remove
                and _detach_armature_from_mount(candidate, obj.name)
            ):
                detached.append(candidate)

        removed_name = obj.name
        for victim in sorted(to_remove, key=lambda item: _attachment_removal_depth(item, to_remove), reverse=True):
            bpy.data.objects.remove(victim, do_unlink=True)

        armature["gr2_attachment_ui_signature"] = ""
        _sync_attachment_ui(context, armature)
        for detached_obj in detached:
            detached_obj["gr2_attachment_ui_signature"] = ""
            _sync_attachment_ui(context, detached_obj)
        _sync_asset_ui_after_scene_change(context, armature)
        _operator_notice(self, context, f"Removed attachment {removed_name}", icon='TRASH')
        return {'FINISHED'}


def _show_active_in_outliners(context):
    screen = getattr(context, "screen", None)
    if not screen and getattr(context, "window", None):
        screen = context.window.screen
    if not screen:
        return

    for area in screen.areas:
        if area.type != 'OUTLINER':
            continue
        region = next((item for item in area.regions if item.type == 'WINDOW'), None)
        if not region:
            continue
        try:
            with context.temp_override(area=area, region=region):
                bpy.ops.outliner.show_active()
            area.tag_redraw()
        except Exception:
            pass


def _select_pose_bone_for_reveal(context, armature, bone_name):
    if not armature or armature.name not in bpy.data.objects or bone_name not in armature.data.bones:
        return False

    if context.object and context.object.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')
    for obj in context.selected_objects:
        obj.select_set(False)
    armature.select_set(True)
    context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode='POSE')

    for pose_bone in armature.pose.bones:
        pose_bone.select = False
    bone = armature.data.bones[bone_name]
    pose_bone = armature.pose.bones[bone_name]
    try:
        for data_bone in armature.data.bones:
            data_bone.select = False
        bone.select = True
    except Exception:
        pass
    pose_bone.select = True
    armature.data.bones.active = bone
    context.view_layer.update()
    return True


def _restore_object_mode_after_bone_reveal(armature_name, bone_name):
    def restore():
        context = bpy.context
        armature = bpy.data.objects.get(armature_name)
        if not armature:
            return None
        try:
            if context.object and context.object.mode != 'OBJECT':
                bpy.ops.object.mode_set(mode='OBJECT')
            for obj in context.selected_objects:
                obj.select_set(False)
            armature.select_set(True)
            context.view_layer.objects.active = armature
            if bone_name in armature.data.bones:
                armature.data.bones.active = armature.data.bones[bone_name]
            context.view_layer.update()
        except Exception:
            pass
        return None

    bpy.app.timers.register(restore, first_interval=0.12)


def _defer_bone_outliner_reveal(armature_name, bone_name, restore_object_mode):
    def reveal():
        context = bpy.context
        armature = bpy.data.objects.get(armature_name)
        try:
            if _select_pose_bone_for_reveal(context, armature, bone_name):
                _show_active_in_outliners(context)
        finally:
            if restore_object_mode:
                _restore_object_mode_after_bone_reveal(armature_name, bone_name)
        return None

    bpy.app.timers.register(reveal, first_interval=0.05)


class GR2_OT_select_bone(bpy.types.Operator):
    """Select a GR2 armature bone by name"""
    bl_idname = "gr2.select_bone"
    bl_label = "Select GR2 Bone"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        description="Armature that owns the selected bone",
        default="",
    )
    bone_name: StringProperty(
        name="Bone",
        description="Bone name to select",
        default="",
    )
    leave_in_pose_mode: BoolProperty(
        name="Leave In Pose Mode",
        description="Keep Blender in Pose Mode after selecting the bone",
        default=False,
        options={'HIDDEN'},
    )

    def execute(self, context):
        armature = _resolve_armature(self.target_armature, context)
        if not armature or armature.type != 'ARMATURE':
            self.report({'ERROR'}, "Select a target armature")
            return {'CANCELLED'}

        bone_name = self.bone_name or getattr(armature, "gr2_selected_bone_name", "")
        if not bone_name or bone_name not in armature.data.bones:
            self.report({'ERROR'}, "Select a valid bone")
            return {'CANCELLED'}

        if hasattr(armature, "gr2_selected_bone_name"):
            armature.gr2_selected_bone_name = bone_name
        if hasattr(armature, "gr2_show_skeleton"):
            armature.gr2_show_skeleton = True
        if hasattr(armature, "gr2_show_deform"):
            armature.gr2_show_deform = True
        _apply_gr2_display_flags(armature, context)
        context.view_layer.update()
        context.scene.frame_set(context.scene.frame_current)

        original_mode = context.mode
        if not _select_pose_bone_for_reveal(context, armature, bone_name):
            self.report({'ERROR'}, "Failed to select bone")
            return {'CANCELLED'}
        _show_active_in_outliners(context)

        if not self.leave_in_pose_mode:
            _defer_bone_outliner_reveal(armature.name, bone_name, restore_object_mode=True)
        elif original_mode != 'POSE':
            context.view_layer.objects.active = armature

        _operator_notice(self, context, f"Selected bone {bone_name}", icon='BONE_DATA')
        return {'FINISHED'}



def _camera_target_armature(operator, context):
    armature = _resolve_armature(getattr(operator, "target_armature", ""), context)
    if not armature or armature.type != 'ARMATURE':
        operator.report({'ERROR'}, "Select an imported GR2 armature")
        return None
    if not armature.get("gr2_source_path", ""):
        operator.report({'ERROR'}, "Active armature is not linked to an imported GR2 source")
        return None
    return armature


class GR2_OT_create_update_preview_camera(bpy.types.Operator):
    """Create or update the Blender preview camera for the active GR2 model"""
    bl_idname = "gr2.create_update_preview_camera"
    bl_label = "Create/Update Preview Camera"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_armature("", context) is not None

    def execute(self, context):
        armature = _camera_target_armature(self, context)
        if not armature:
            return {'CANCELLED'}
        camera, _target = gr2_camera.create_or_update_preview_camera(context, armature)
        if not camera:
            self.report({'ERROR'}, "Failed to create GR2 preview camera")
            return {'CANCELLED'}
        _operator_notice(self, context, f"Updated preview camera {camera.name}", icon='CAMERA_DATA')
        return {'FINISHED'}


class GR2_OT_snap_camera_target_to_bounds(bpy.types.Operator):
    """Snap the GR2 preview target to the current model bounds center"""
    bl_idname = "gr2.snap_camera_target_to_bounds"
    bl_label = "Snap Camera Target"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_armature("", context) is not None

    def execute(self, context):
        armature = _camera_target_armature(self, context)
        if not armature:
            return {'CANCELLED'}
        center = gr2_camera.snap_target_to_model_bounds(context, armature)
        _operator_notice(
            self,
            context,
            f"Camera target snapped to {center.x:.3f}, {center.y:.3f}, {center.z:.3f}",
            icon='EMPTY_ARROWS',
        )
        return {'FINISHED'}


class GR2_OT_set_preview_camera_active(bpy.types.Operator):
    """Set the GR2 preview camera as the active scene camera"""
    bl_idname = "gr2.set_preview_camera_active"
    bl_label = "Set Active Camera"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_armature("", context) is not None

    def execute(self, context):
        armature = _camera_target_armature(self, context)
        if not armature:
            return {'CANCELLED'}
        camera, _target = gr2_camera.create_or_update_preview_camera(context, armature)
        if not camera:
            self.report({'ERROR'}, "Failed to create GR2 preview camera")
            return {'CANCELLED'}
        context.scene.camera = camera
        _operator_notice(self, context, f"Scene camera set to {camera.name}", icon='SCENE_DATA')
        return {'FINISHED'}


class GR2_OT_reset_camera_config(bpy.types.Operator):
    """Reset the active GR2 preview camera settings to defaults"""
    bl_idname = "gr2.reset_camera_config"
    bl_label = "Reset Camera Config"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_armature("", context) is not None

    def execute(self, context):
        armature = _camera_target_armature(self, context)
        if not armature:
            return {'CANCELLED'}
        gr2_camera.reset_camera_config(armature)
        gr2_camera.update_existing_preview_camera(context, armature)
        _operator_notice(self, context, "Reset GR2 preview camera settings", icon='FILE_REFRESH')
        return {'FINISHED'}


class GR2_OT_frame_preview_camera_model(bpy.types.Operator):
    """Frame the active GR2 model with the preview camera"""
    bl_idname = "gr2.frame_preview_camera_model"
    bl_label = "Frame Model"
    bl_options = {'REGISTER', 'UNDO'}

    target_armature: StringProperty(
        name="Target Armature",
        default="",
        options={'HIDDEN'},
    )

    @classmethod
    def poll(cls, context):
        return _resolve_armature("", context) is not None

    def execute(self, context):
        armature = _camera_target_armature(self, context)
        if not armature:
            return {'CANCELLED'}
        camera, _target = gr2_camera.frame_model_with_preview_camera(context, armature)
        if not camera:
            self.report({'ERROR'}, "Failed to frame GR2 model")
            return {'CANCELLED'}
        _operator_notice(self, context, f"Framed model with {camera.name}", icon='VIEW_CAMERA')
        return {'FINISHED'}


class GR2_OT_reload_addon(bpy.types.Operator):
    """Reload the BlenderGR2rs addon from disk"""
    bl_idname = "gr2.reload_addon"
    bl_label = "Reload GR2 Addon"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        module_name = _addon_module_name()
        state_module = importlib.import_module(f"{module_name}.gr2_addon_state")
        state_module._clear_runtime_exact_cache(restore_meshes=True)

        def reload_addon():
            try:
                print(f"BlenderGR2rs: Reloading addon '{module_name}'")
                bpy.ops.preferences.addon_disable(module=module_name)

                for loaded_name in list(sys.modules):
                    if loaded_name == module_name or loaded_name.startswith(f"{module_name}."):
                        sys.modules.pop(loaded_name, None)

                bpy.ops.preferences.addon_enable(module=module_name)
                reloaded_state_module = importlib.import_module(f"{module_name}.gr2_addon_state")
                sync_result = reloaded_state_module._sync_gr2_state_after_addon_reload(bpy.context)
                print(f"BlenderGR2rs: Reloaded addon '{module_name}'")
                print(
                    "BlenderGR2rs: Restored GR2 UI state after reload "
                    f"({sync_result.get('armatures', 0)} armature(s), "
                    f"{sync_result.get('restored_playlist_items', 0)} recovered playlist item(s))"
                )
            except Exception as exc:
                print(f"BlenderGR2rs: Addon reload failed: {exc}")
                traceback.print_exc()
            return None

        bpy.app.timers.register(reload_addon, first_interval=0.1)
        self.report({'INFO'}, "Reloading BlenderGR2rs addon without clearing GR2 scene state")
        return {'FINISHED'}


class GR2_OT_export(bpy.types.Operator, ExportHelper):
    """Export to Granny GR2 file"""
    bl_idname = "export_scene.gr2"
    bl_label = "Export GR2"
    bl_options = {'REGISTER', 'PRESET'}

    filename_ext = ".gr2"
    filter_glob: StringProperty(
        default="*.gr2",
        options={'HIDDEN'},
    )

    export_scale: FloatProperty(
        name="Scale",
        description="Scale factor for exported geometry",
        default=10.0,
        min=0.001,
        max=1000.0,
    )

    export_meshes: BoolProperty(
        name="Export Meshes",
        description="Export mesh geometry",
        default=True,
    )

    export_skeletons: BoolProperty(
        name="Export Skeletons",
        description="Export skeleton/armature data",
        default=True,
    )

    export_animations: BoolProperty(
        name="Export Animations",
        description="Export animation data",
        default=True,
    )

    export_materials: BoolProperty(
        name="Export Materials",
        description="Export material definitions",
        default=True,
    )

    selected_only: BoolProperty(
        name="Selected Only",
        description="Only export selected objects",
        default=False,
    )

    flip_uv_v: BoolProperty(
        name="Flip UV V",
        description="Flip V coordinate of UV maps",
        default=True,
    )

    rotate_x: FloatProperty(
        name="Rotation X",
        description="Rotation around X axis in degrees (use 90 to convert Z-up to Y-up)",
        default=90.0,
        min=-180.0,
        max=180.0,
    )
    pointer_size: EnumProperty(
        name="Pointer Size",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('4', "32-bit", "Write a 4-byte pointer file"),
            ('8', "64-bit", "Write an 8-byte pointer file"),
        ),
        default='AUTO',
    )
    endian: EnumProperty(
        name="Byte Order",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('LITTLE', "Little Endian", "Write little-endian data"),
            ('BIG', "Big Endian", "Write big-endian data"),
        ),
        default='AUTO',
    )
    compression: EnumProperty(
        name="Compression",
        items=(
            ('AUTO', "Source / Default", "Use the imported source value"),
            ('none', "None", "Write without Oodle compression"),
            ('oodle1', "Oodle 1", "Write Oodle 1 compression"),
        ),
        default='AUTO',
    )

    def execute(self, context):
        result = gr2_exporter.export_gr2(
            context,
            self.filepath,
            export_scale=self.export_scale,
            export_meshes=self.export_meshes,
            export_skeletons=self.export_skeletons,
            export_animations=self.export_animations,
            export_materials=self.export_materials,
            selected_only=self.selected_only,
            flip_uv_v=self.flip_uv_v,
            rotate_x=self.rotate_x,
            pointer_size=(
                None if self.pointer_size == 'AUTO' else int(self.pointer_size)
            ),
            little_endian=(
                None if self.endian == 'AUTO' else self.endian == 'LITTLE'
            ),
            compression=(
                None if self.compression == 'AUTO' else self.compression
            ),
            error_callback=lambda message: self.report(
                {'ERROR'},
                message,
            ),
        )
        if 'FINISHED' in result:
            _operator_notice(self, context, f"Exported {os.path.basename(self.filepath)}", icon='EXPORT')
        return result

    def invoke(self, context, event):
        _set_file_browser_directory(self, "export.gr2")
        return super().invoke(context, event)

    def draw(self, context):
        layout = self.layout
        layout.use_property_split = True
        layout.use_property_decorate = False

        box = layout.box()
        box.label(text="Transform", icon='ORIENTATION_GLOBAL')
        box.prop(self, "export_scale")
        box.prop(self, "rotate_x")

        box = layout.box()
        box.label(text="Export Options", icon='EXPORT')
        box.prop(self, "export_meshes")
        box.prop(self, "export_skeletons")
        box.prop(self, "export_animations")
        box.prop(self, "export_materials")
        box.prop(self, "selected_only")
        box.prop(self, "pointer_size")
        box.prop(self, "endian")
        box.prop(self, "compression")

        box = layout.box()
        box.label(text="UV Options", icon='UV')
        box.prop(self, "flip_uv_v")
