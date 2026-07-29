"""Playlist and active-action state helpers for GR2 animation imports."""

import json
import os
from typing import Any, Dict, List

import bpy


def _remember_gr2_scene_timing(scene: bpy.types.Scene):
    """Store scene timing before GR2 animation import/apply changes it."""
    if "gr2_original_frame_start" in scene:
        return
    scene["gr2_original_frame_start"] = int(scene.frame_start)
    scene["gr2_original_frame_end"] = int(scene.frame_end)
    scene["gr2_original_fps"] = int(scene.render.fps)
    scene["gr2_original_fps_base"] = float(scene.render.fps_base)


def _action_metadata_fps(action: bpy.types.Action) -> int:
    for key in ("gr2_source_fps", "gr2_fps"):
        try:
            fps = float(action.get(key, 0.0) or 0.0)
        except Exception:
            fps = 0.0
        if fps > 0.0:
            return max(1, int(round(fps)))
    try:
        time_step = float(action.get("gr2_time_step", 0.0) or 0.0)
    except Exception:
        time_step = 0.0
    if time_step > 0.0:
        return max(1, int(round(1.0 / time_step)))
    return 0


def apply_gr2_animation(
    context: bpy.types.Context,
    armature: bpy.types.Object,
    action_name: str,
    sync_frame_range: bool = True,
) -> set:
    """Apply a GR2 action and its exact-cache shape-key actions as one unit."""
    if not armature or armature.type != 'ARMATURE':
        print("BlenderGR2rs: ERROR - target object is not an armature")
        return {'CANCELLED'}

    action = bpy.data.actions.get(action_name)
    if action is None:
        print(f"BlenderGR2rs: ERROR - action not found: {action_name}")
        return {'CANCELLED'}

    _remember_gr2_scene_timing(context.scene)
    armature.animation_data_create()
    armature.animation_data.action = action
    armature["gr2_active_animation"] = action.name
    fps = _action_metadata_fps(action)
    if fps > 0:
        context.scene.render.fps = fps
        context.scene.render.fps_base = 1.0
        if hasattr(armature, "gr2_motion_fps"):
            try:
                active_fps_action = armature.get("gr2_motion_fps_action", "")
                current_preview_fps = int(getattr(armature, "gr2_motion_fps", 0) or 0)
                if active_fps_action != action.name or current_preview_fps <= 0:
                    armature.gr2_motion_fps = fps
                armature["gr2_motion_fps_action"] = action.name
            except Exception:
                pass
        armature["gr2_motion_source_fps"] = fps
        armature["gr2_motion_preview_fps"] = int(getattr(armature, "gr2_motion_fps", 0) or fps)

    _reset_gr2_shape_key_values(context, armature)

    shape_key_actions = _json_prop_load(action, "gr2_shape_key_actions", {})
    if shape_key_actions:
        for obj in context.scene.objects:
            if obj.type != 'MESH':
                continue
            targets_armature = obj.parent == armature or any(
                mod.type == 'ARMATURE' and mod.object == armature
                for mod in obj.modifiers
            )
            if not targets_armature or not obj.data.shape_keys:
                continue
            key_action_name = shape_key_actions.get(obj.name)
            key_action = bpy.data.actions.get(key_action_name) if key_action_name else None
            if key_action:
                obj.data.shape_keys.animation_data_create()
                obj.data.shape_keys.animation_data.action = key_action

    if hasattr(armature, "gr2_show_deform"):
        armature.gr2_show_deform = True
    try:
        from .gr2_addon_state import _apply_gr2_display_flags
        _apply_gr2_display_flags(armature, context)
    except Exception as exc:
        print(f"BlenderGR2rs: Warning - failed to sync display state for '{action.name}': {exc}")

    if sync_frame_range:
        start = int(action.get("gr2_frame_start", 0) or 0)
        end = int(action.get("gr2_frame_end", 0) or 0)
        if start <= 0 or end < start:
            frame_start, frame_end = action.frame_range
            start = int(round(frame_start))
            end = int(round(frame_end))
        context.scene.frame_start = start
        context.scene.frame_end = max(start, end)
        context.scene.frame_set(context.scene.frame_start)
    else:
        context.scene.frame_set(context.scene.frame_current)

    return {'FINISHED'}


def _reset_gr2_shape_key_values(context: bpy.types.Context, armature: bpy.types.Object):
    """Clear stale exact-cache shape keys before activating another GR2 action."""
    for obj in context.scene.objects:
        if obj.type != 'MESH' or not obj.data.shape_keys:
            continue
        targets_armature = obj.parent == armature or any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        if not targets_armature:
            continue
        for key_block in obj.data.shape_keys.key_blocks:
            if key_block.name.startswith("GR2Cache_"):
                key_block.value = 0.0


def step_gr2_animation(
    context: bpy.types.Context,
    armature: bpy.types.Object,
    direction: int = 1,
    sync_frame_range: bool = True,
) -> set:
    playlist = _armature_playlist(armature)
    action_names = [entry.get("action") for entry in playlist if bpy.data.actions.get(entry.get("action", ""))]
    if not action_names:
        action_names = [
            action.name for action in bpy.data.actions
            if action.get("gr2_animation_path")
        ]
    if not action_names:
        print("BlenderGR2rs: ERROR - no GR2 actions are available")
        return {'CANCELLED'}

    active = armature.get("gr2_active_animation")
    if active not in action_names and armature.animation_data and armature.animation_data.action:
        active = armature.animation_data.action.name
    try:
        current_index = action_names.index(active)
    except ValueError:
        current_index = -1 if direction > 0 else 0

    next_action = action_names[(current_index + direction) % len(action_names)]
    return apply_gr2_animation(context, armature, next_action, sync_frame_range=sync_frame_range)


def _json_prop_load(owner, prop_name: str, default):
    raw = owner.get(prop_name, "")
    if not raw:
        return default
    try:
        return json.loads(raw)
    except Exception:
        return default


def _json_prop_store(owner, prop_name: str, value):
    owner[prop_name] = json.dumps(value, sort_keys=True)


def _armature_playlist(armature: bpy.types.Object) -> List[Dict[str, Any]]:
    if not armature:
        return []
    value = _json_prop_load(armature, "gr2_animation_playlist", [])
    return value if isinstance(value, list) else []


def _path_folder_label(filepath: str) -> str:
    if not filepath:
        return ""
    try:
        resolved_path = os.path.abspath(bpy.path.abspath(filepath))
    except Exception:
        resolved_path = str(filepath)
    return os.path.basename(os.path.dirname(resolved_path))


def _register_playlist_action(armature: bpy.types.Object, action: bpy.types.Action):
    if not armature or not action:
        return

    playlist = _armature_playlist(armature)
    existing = next((entry for entry in playlist if entry.get("action") == action.name), None)
    entry = existing if existing is not None else {}
    entry.update({
        "action": action.name,
        "path": action.get("gr2_animation_path", ""),
        "folder": _path_folder_label(action.get("gr2_animation_path", "")),
        "model_path": action.get("gr2_model_path", ""),
        "duration": float(action.get("gr2_duration", 0.0)),
        "fps": int(action.get("gr2_fps", 0)),
        "source_fps": float(action.get("gr2_source_fps", 0.0)),
        "update_fps": int(action.get("gr2_update_fps", 0)),
        "oversampling": float(action.get("gr2_oversampling", 1.0)),
        "frame_start": int(action.get("gr2_frame_start", 0) or round(action.frame_range[0])),
        "frame_end": int(action.get("gr2_frame_end", 0) or round(action.frame_range[1])),
        "exact_cache": bool(action.get("gr2_exact_mesh_cache", False)),
    })
    if existing is None:
        playlist.append(entry)
    _json_prop_store(armature, "gr2_animation_playlist", playlist)
    armature["gr2_active_animation"] = action.name

