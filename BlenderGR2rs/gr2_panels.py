"""Blender side-panel and menu drawing code for BlenderGR2rs."""

import json
import os

import bpy

from . import gr2_camera
from . import gr2_importer
from . import gr2_metadata
from . import gr2_texture_tools
from .gr2_addon_state import (
    _active_armature,
    _action_for_motion,
    _attachment_records,
    _gr2_asset_record_bundle,
    _material_texture_images,
    _motion_base_fps,
    _playlist_ui_signature,
    _queue_asset_ui_sync,
    _queue_attachment_ui_sync,
    _queue_playlist_ui_sync,
    _selected_attachment_object,
    _selected_gr2_material,
    _selected_gr2_mesh,
    _selected_gr2_submodel,
    _selected_gr2_texture,
)
from .gr2_operators import (
    GR2_OT_apply_animation,
    GR2_OT_apply_material_asset,
    GR2_OT_apply_playlist_item,
    GR2_OT_apply_texture_asset,
    GR2_OT_clear_playlist,
    GR2_OT_apply_mesh_customization,
    GR2_OT_copy_text,
    GR2_OT_create_update_preview_camera,
    GR2_OT_edit_mesh_asset,
    GR2_OT_edit_model_source_path,
    GR2_OT_edit_texture_source_path,
    GR2_OT_export,
    GR2_OT_export_root_asset,
    GR2_OT_export_texture_asset,
    GR2_OT_generate_texture_alpha_mask,
    GR2_OT_import,
    GR2_OT_import_animation,
    GR2_OT_import_animation_folder,
    GR2_OT_import_animations,
    GR2_OT_import_attachment,
    GR2_OT_load_motlist,
    GR2_OT_load_msm_script,
    GR2_OT_import_root_asset,
    GR2_OT_import_texture_asset,
    GR2_OT_import_submodel,
    GR2_OT_next_animation,
    GR2_OT_open_path_location,
    GR2_OT_play_motion,
    GR2_OT_refresh_assets,
    GR2_OT_refresh_attachments,
    GR2_OT_refresh_playlist,
    GR2_OT_reload_addon,
    GR2_OT_open_texture_asset,
    GR2_OT_paint_texture_asset,
    GR2_OT_reload_texture_asset,
    GR2_OT_remove_attachment,
    GR2_OT_remove_material_asset,
    GR2_OT_remove_mesh_asset,
    GR2_OT_remove_texture_asset,
    GR2_OT_reset_camera_config,
    GR2_OT_reset_motion,
    GR2_OT_select_attachment,
    GR2_OT_select_bone,
    GR2_OT_select_material_user,
    GR2_OT_select_mesh_asset,
    GR2_OT_set_texture_flag,
    GR2_OT_set_preview_camera_active,
    GR2_OT_snap_attachment_to_bone,
    GR2_OT_snap_camera_target_to_bounds,
    GR2_OT_frame_preview_camera_model,
    GR2_OT_stop_motion,
    GR2_OT_swap_material_asset,
    GR2_OT_swap_texture_asset,
    GR2_OT_validate_asset,
)

__all__ = [
    'GR2_PT_import_panel',
    'GR2_PT_object_tools',
    'GR2_PT_object_target',
    'GR2_PT_object_metadata',
    'GR2_PT_object_metadata_path',
    'GR2_PT_object_metadata_counters',
    'GR2_PT_object_metadata_file',
    'GR2_PT_object_display',
    'GR2_PT_object_import',
    'GR2_PT_object_attachments',
    'GR2_PT_object_submodels',
    'GR2_PT_object_playlist',
    'GR2_PT_object_meshes',
    'GR2_PT_object_textures',
    'GR2_PT_object_materials',
    'GR2_PT_object_camera',
    'GR2_PT_object_addon',
    'menu_func_import',
    'menu_func_export',
]

class GR2_PT_import_panel(bpy.types.Panel):
    """GR2 Import Settings Panel"""
    bl_label = "GR2 Import Settings"
    bl_idname = "GR2_PT_import_panel"
    bl_space_type = 'FILE_BROWSER'
    bl_region_type = 'TOOL_PROPS'
    bl_parent_id = "FILE_PT_operator"

    @classmethod
    def poll(cls, context):
        operator = context.space_data.active_operator
        return operator and operator.bl_idname == "IMPORT_SCENE_OT_gr2"

    def draw(self, context):
        layout = self.layout
        operator = context.space_data.active_operator
        layout.prop(operator, "import_scale")


def _draw_select_armature(layout):
    layout.label(text="Select an armature", icon='ARMATURE_DATA')


def _middle_ellipsize(value, max_chars=48):
    text = str(value) if value is not None else ""
    if len(text) <= max_chars:
        return text
    if max_chars <= 3:
        return "." * max_chars
    head = max(1, (max_chars - 3) // 2)
    tail = max(1, max_chars - 3 - head)
    return f"{text[:head]}...{text[-tail:]}"


def _draw_tooltip_value(layout, label, value, *, icon='NONE', max_chars=48, emboss=False):
    text = "Unknown" if value is None or value == "" else str(value)
    display = _middle_ellipsize(text, max_chars=max_chars)
    kwargs = {"text": display, "emboss": emboss}
    if icon and icon != 'NONE':
        kwargs["icon"] = icon
    op = layout.operator(GR2_OT_copy_text.bl_idname, **kwargs)
    op.label = label
    op.value = text
    return op


def _draw_text_row(layout, label, value, *, icon='NONE', max_chars=48, open_location=False):
    row = layout.row(align=True)
    row.label(text=f"{label}:")
    _draw_tooltip_value(row, label, value, icon=icon, max_chars=max_chars)
    if open_location and value:
        open_op = row.operator(GR2_OT_open_path_location.bl_idname, text="", icon='FILE_FOLDER')
        open_op.filepath = str(value)


def _submodel_skeleton_text(item):
    parts = []
    if item.skeleton_name:
        parts.append(item.skeleton_name)
    if int(item.skeleton_index) >= 0:
        parts.append(f"index {int(item.skeleton_index)}")
    if int(item.bone_count) > 0:
        parts.append(f"{int(item.bone_count)} bones")
    if item.skeleton_lod_range:
        parts.append(item.skeleton_lod_range)
    return " | ".join(parts)


def _submodel_scene_text(item):
    parts = []
    if item.scene_lod:
        parts.append(item.scene_lod)
    if item.path:
        parts.append(item.path)
    return " | ".join(parts)


def _draw_target(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    layout.label(text=armature.name, icon='ARMATURE_DATA')
    source_path = armature.get("gr2_source_path", "")
    _draw_text_row(
        layout,
        "Disk Path",
        source_path or "No GR2 source path",
        icon='FILE',
        max_chars=52,
        open_location=bool(source_path),
    )

    active_animation = armature.get("gr2_active_animation", "")
    edit_path = layout.operator(GR2_OT_edit_model_source_path.bl_idname, text="Edit Model Source", icon='FILE')
    edit_path.target_armature = armature.name

    if active_animation:
        _draw_text_row(layout, "Active", active_animation, icon='ACTION', max_chars=52)
    playlist = gr2_importer._armature_playlist(armature)
    layout.label(text=f"{len(playlist)} playlist actions", icon='SEQUENCE')
    preflight_summary = armature.get("gr2_export_preflight_summary", "")
    if preflight_summary:
        icon = 'CHECKMARK' if armature.get("gr2_export_preflight_status", "") == "PASS" else 'ERROR'
        _draw_text_row(layout, "Preflight", preflight_summary, icon=icon, max_chars=52)


def _draw_meta_grid(box, rows):
    grid = box.column(align=True)
    for label, value in rows:
        _draw_text_row(grid, label, value, max_chars=44)


def _draw_metadata_summary(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    metadata = gr2_metadata.metadata_from_armature(context, armature)
    counters = metadata.get("counters", {})
    file_meta = metadata.get("file", {})
    layout.label(text=armature.name, icon='ARMATURE_DATA')
    _draw_text_row(
        layout,
        "Type",
        counters.get("type", "Unknown"),
        icon='INFO',
        max_chars=52,
    )
    _draw_text_row(
        layout,
        "Format",
        file_meta.get("format", "Unknown"),
        icon='FILE_BLEND',
        max_chars=52,
    )


def _draw_metadata_path(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    metadata = gr2_metadata.metadata_from_armature(context, armature)
    source = metadata.get("source", {})
    source_path = metadata.get("path") or armature.get("gr2_source_path", "")
    _draw_text_row(
        layout,
        "Disk Path",
        source_path or "No GR2 source path",
        icon='FILE',
        max_chars=64,
        open_location=bool(source_path),
    )
    original = source.get("from_file_name", "")
    if original:
        _draw_text_row(layout, "Original", original, icon='FILE', max_chars=64)


def _draw_target_counters(layout, metadata):
    counters = metadata.get("counters", {})
    _draw_meta_grid(layout, (
        ("Type", counters.get("type", "Unknown")),
        ("2-Sided", counters.get("two_sided", "Unknown")),
        ("Models", gr2_metadata.counter_value(counters, "models")),
        ("Sub-models", gr2_metadata.counter_value(counters, "sub_models")),
        ("Meshes", gr2_metadata.counter_value(counters, "meshes")),
        ("Materials", gr2_metadata.counter_value(counters, "materials")),
        ("Textures", gr2_metadata.counter_value(counters, "textures")),
        ("Skeletons", gr2_metadata.counter_value(counters, "skeletons")),
        ("Verts", gr2_metadata.counter_value(counters, "vertices")),
        ("Indices", gr2_metadata.counter_value(counters, "indices")),
        ("Polys", gr2_metadata.counter_value(counters, "polygons")),
        ("Bones", gr2_metadata.counter_value(counters, "bones")),
        ("TriGroups", gr2_metadata.counter_value(counters, "tri_groups")),
        ("Mat binds", gr2_metadata.counter_value(counters, "material_bindings")),
    ))


def _draw_target_file_metadata(layout, metadata):
    file_meta = metadata.get("file", {})
    source = metadata.get("source", {})
    format_label = file_meta.get("format", "Unknown")
    pointer_bits = file_meta.get("pointer_bits", "Unknown")
    endian = file_meta.get("endian", "Unknown")
    _draw_text_row(layout, "Format", f"{format_label} | {pointer_bits} | {endian}", icon='FILE_BLEND', max_chars=60)
    _draw_meta_grid(layout, (
        ("Sections", file_meta.get("section_count", "Unknown")),
        ("Tag", file_meta.get("type_tag_hex", "Unknown")),
        ("CRC", file_meta.get("crc_hex", "Unknown")),
        ("Header", file_meta.get("magic_header_size", "Unknown")),
        ("Total", file_meta.get("total_size", file_meta.get("file_size", "Unknown"))),
        ("File bytes", file_meta.get("file_size", "Unknown")),
    ))
    source_tool = gr2_metadata.source_tool_label(source)
    exporter = gr2_metadata.exporter_label(source)
    units = gr2_metadata.units_label(source, metadata.get("import_scale"))
    layout.separator()
    _draw_text_row(layout, "Source Tool", source_tool, icon='TOOL_SETTINGS', max_chars=60)
    _draw_text_row(layout, "Units / Scale", units, icon='EMPTY_ARROWS', max_chars=60)
    _draw_text_row(layout, "Exporter", exporter, icon='EXPORT', max_chars=60)
    original = source.get("from_file_name", "")
    if original:
        _draw_text_row(layout, "Original", original, icon='FILE', max_chars=60)


def _draw_display(layout, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    grid = layout.grid_flow(columns=2, even_columns=True, even_rows=True, align=True)
    grid.prop(armature, "gr2_show_meshes", text="Mesh")
    grid.prop(armature, "gr2_show_skeleton", text="Skeleton")
    grid.prop(armature, "gr2_show_bones", text="Bones")
    grid.prop(armature, "gr2_show_bone_names", text="Names")
    grid.prop(armature, "gr2_show_wireframe", text="Wireframe")
    grid.prop(armature, "gr2_smooth_polygons", text="Smooth")
    grid.prop(armature, "gr2_show_deform", text="Skinning")
    grid.prop(armature, "gr2_show_normals", text="Normals")
    grid.prop(armature, "gr2_show_bbox", text="BBox")
    grid.prop(armature, "gr2_show_grid", text="Grid")
    grid.prop(armature, "gr2_show_axes", text="Axes")

    layout.separator()
    bone_row = layout.row(align=True)
    bone_row.prop_search(armature, "gr2_selected_bone_name", armature.data, "bones", text="Bone")
    op = bone_row.operator(GR2_OT_select_bone.bl_idname, text="", icon='RESTRICT_SELECT_OFF')
    op.target_armature = armature.name
    op.bone_name = armature.gr2_selected_bone_name
    op.leave_in_pose_mode = True



def _draw_camera(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    camera = gr2_camera.find_preview_camera(armature)
    target = gr2_camera.find_preview_target(armature)

    row = layout.row(align=True)
    update_op = row.operator(GR2_OT_create_update_preview_camera.bl_idname, text="", icon='CAMERA_DATA')
    update_op.target_armature = armature.name
    active_op = row.operator(GR2_OT_set_preview_camera_active.bl_idname, text="", icon='SCENE_DATA')
    active_op.target_armature = armature.name
    frame_op = row.operator(GR2_OT_frame_preview_camera_model.bl_idname, text="", icon='VIEW_CAMERA')
    frame_op.target_armature = armature.name
    snap_op = row.operator(GR2_OT_snap_camera_target_to_bounds.bl_idname, text="", icon='EMPTY_ARROWS')
    snap_op.target_armature = armature.name
    reset_op = row.operator(GR2_OT_reset_camera_config.bl_idname, text="", icon='FILE_REFRESH')
    reset_op.target_armature = armature.name

    if camera:
        layout.label(text=camera.name, icon='CAMERA_DATA')
    if target:
        layout.label(text=target.name, icon='OUTLINER_OB_EMPTY')

    layout.prop(armature, "gr2_camera_projection", text="Projection")
    orbit = layout.column(align=True)
    orbit.label(text="Orbit", icon='ORIENTATION_VIEW')
    orbit.prop(armature, "gr2_camera_distance", text="Distance")
    distance_row = orbit.row(align=True)
    distance_row.prop(armature, "gr2_camera_min_distance", text="Min")
    distance_row.prop(armature, "gr2_camera_max_distance", text="Max")
    angle_row = orbit.row(align=True)
    angle_row.prop(armature, "gr2_camera_yaw", text="Yaw")
    angle_row.prop(armature, "gr2_camera_pitch", text="Pitch")
    pitch_row = orbit.row(align=True)
    pitch_row.prop(armature, "gr2_camera_min_pitch", text="Min Pitch")
    pitch_row.prop(armature, "gr2_camera_max_pitch", text="Max Pitch")
    orbit.prop(armature, "gr2_camera_target", text="Target")

    lens = layout.column(align=True)
    lens.label(text="Lens", icon='CAMERA_DATA')
    fov_row = lens.row(align=True)
    fov_row.enabled = armature.gr2_camera_projection == 'PERSP'
    fov_row.prop(armature, "gr2_camera_fov", text="FOV")
    ortho_row = lens.row(align=True)
    ortho_row.enabled = armature.gr2_camera_projection == 'ORTHO'
    ortho_row.prop(armature, "gr2_camera_ortho_scale", text="Ortho Scale")
    clip_row = lens.row(align=True)
    clip_row.prop(armature, "gr2_camera_near_plane", text="Near")
    clip_row.prop(armature, "gr2_camera_far_plane", text="Far")

    sensitivity = layout.column(align=True)
    sensitivity.label(text="Sensitivity", icon='PREFERENCES')
    sensitivity.prop(armature, "gr2_camera_orbit_sensitivity", text="Orbit")
    sensitivity.prop(armature, "gr2_camera_pan_sensitivity", text="Pan")
    sensitivity.prop(armature, "gr2_camera_zoom_sensitivity", text="Zoom")


def _draw_import(layout, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    op = layout.operator(GR2_OT_import_animations.bl_idname, icon='ACTION')
    op.target_armature = armature.name
    op.model_path = armature.get("gr2_source_path", "")
    op = layout.operator(GR2_OT_import_animation_folder.bl_idname, icon='FILE_FOLDER')
    op.target_armature = armature.name
    op.model_path = armature.get("gr2_source_path", "")
    op = layout.operator(GR2_OT_import_attachment.bl_idname, icon='LINKED')
    op.target_armature = armature.name
    op = layout.operator(GR2_OT_import_submodel.bl_idname, icon='OUTLINER_OB_ARMATURE')
    op.target_armature = armature.name
    row = layout.row(align=True)
    op = row.operator(GR2_OT_load_msm_script.bl_idname, text="Load MSM", icon='SCRIPT')
    op.target_armature = armature.name
    op = row.operator(GR2_OT_load_motlist.bl_idname, text="Load Motlist", icon='SEQUENCE')
    op.target_armature = armature.name
    op.model_path = armature.get("gr2_source_path", "")
    if armature.get("gr2_msm_path", ""):
        layout.label(
            text=(
                f"MSM: {int(armature.get('gr2_msm_shape_count', 0) or 0)} shape  "
                f"{int(armature.get('gr2_msm_attaching_count', 0) or 0)} attach"
            ),
            icon='SCRIPT',
        )
    if armature.get("gr2_motlist_path", ""):
        layout.label(text=f"Motlist: {int(armature.get('gr2_motlist_count', 0) or 0)} motions", icon='SEQUENCE')


def _draw_playlist(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    playlist = gr2_importer._armature_playlist(armature)
    valid_playlist_count = sum(
        1 for entry in playlist
        if entry.get("action", "") and bpy.data.actions.get(entry.get("action", ""))
    )
    playlist_signature = _playlist_ui_signature(playlist)
    if (
        armature.get("gr2_playlist_ui_signature", "") != playlist_signature
        or len(armature.gr2_playlist_items) != valid_playlist_count
    ):
        _queue_playlist_ui_sync(armature)
        layout.label(text="Refresh pending", icon='FILE_REFRESH')

    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_playlist",
        "",
        armature,
        "gr2_playlist_items",
        armature,
        "gr2_playlist_index",
        rows=6,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_playlist.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    import_anim = list_buttons.operator(GR2_OT_import_root_asset.bl_idname, text="", icon='IMPORT')
    import_anim.asset_type = 'ANIMATION'
    import_anim.target_armature = armature.name
    import_anim.model_path = armature.get("gr2_source_path", "")
    apply_selected = list_buttons.operator(GR2_OT_apply_playlist_item.bl_idname, text="", icon='PLAY')
    apply_selected.target_armature = armature.name
    export_anim = list_buttons.operator(GR2_OT_export_root_asset.bl_idname, text="", icon='EXPORT')
    export_anim.asset_type = 'ANIMATION'
    export_anim.target_armature = armature.name
    validate_anim = list_buttons.operator(GR2_OT_validate_asset.bl_idname, text="", icon='CHECKMARK')
    validate_anim.asset_type = 'ANIMATION'
    validate_anim.target_armature = armature.name
    clear_op = list_buttons.operator(GR2_OT_clear_playlist.bl_idname, text="", icon='TRASH')
    clear_op.target_armature = armature.name

    row = layout.row(align=True)
    prev_op = row.operator(GR2_OT_next_animation.bl_idname, text="", icon='TRIA_LEFT')
    prev_op.direction = -1
    next_op = row.operator(GR2_OT_next_animation.bl_idname, text="", icon='TRIA_RIGHT')
    next_op.direction = 1
    apply_op = layout.operator(GR2_OT_apply_animation.bl_idname, icon='PLAY')
    prev_op.target_armature = armature.name
    next_op.target_armature = armature.name
    apply_op.target_armature = armature.name

    layout.separator()
    motion_box = layout.box()
    motion_box.label(text="Motion", icon='TIME')
    _draw_motion(motion_box, context, armature)


def _draw_motion(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    layout.prop(armature, "gr2_motion_speed", text="Speed", slider=True)
    layout.prop(armature, "gr2_motion_fps", text="FPS")
    row = layout.row(align=True)
    once_op = row.operator(GR2_OT_play_motion.bl_idname, text="Once", icon='PLAY')
    once_op.target_armature = armature.name
    once_op.once = True
    loop_op = row.operator(GR2_OT_play_motion.bl_idname, text="Loop", icon='FILE_REFRESH')
    loop_op.target_armature = armature.name
    loop_op.once = False
    row = layout.row(align=True)
    stop_op = row.operator(GR2_OT_stop_motion.bl_idname, text="Stop", icon='PAUSE')
    stop_op.target_armature = armature.name
    reset_op = row.operator(GR2_OT_reset_motion.bl_idname, text="Reset", icon='FILE_REFRESH')
    reset_op.target_armature = armature.name
    mode = armature.get("gr2_motion_mode", "STOPPED")
    action = _action_for_motion(armature)
    source_fps = int(armature.get("gr2_motion_source_fps", 0) or (_motion_base_fps(action, context.scene) if action else 0))
    preview_fps = int(getattr(armature, "gr2_motion_fps", 0) or armature.get("gr2_motion_preview_fps", 0) or source_fps or context.scene.render.fps)
    effective_fps = int(armature.get("gr2_motion_effective_fps", 0) or context.scene.render.fps)
    if source_fps and preview_fps != source_fps:
        layout.label(text=f"{mode.title()} at {effective_fps} fps (source {source_fps})", icon='TIME')
    else:
        layout.label(text=f"{mode.title()} at {effective_fps} fps", icon='TIME')


def _draw_attachments(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    attachment_records = _attachment_records(context, armature, sync_bone_props=False)
    attachment_signature = json.dumps(attachment_records, sort_keys=True)
    if (
        armature.get("gr2_attachment_ui_signature", "") != attachment_signature
        or len(armature.gr2_attachment_items) != len(attachment_records)
    ):
        _queue_attachment_ui_sync(armature)
        layout.label(text="Refresh pending", icon='FILE_REFRESH')

    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_attachments",
        "",
        armature,
        "gr2_attachment_items",
        armature,
        "gr2_attachment_index",
        rows=5,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_attachments.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    select_op = list_buttons.operator(GR2_OT_select_attachment.bl_idname, text="", icon='RESTRICT_SELECT_OFF')
    select_op.target_armature = armature.name
    remove_op = list_buttons.operator(GR2_OT_remove_attachment.bl_idname, text="", icon='TRASH')
    remove_op.target_armature = armature.name

    attachment_obj = _selected_attachment_object(context, armature, sync=False)
    if not attachment_obj:
        layout.label(text="No GR2 attachments")
        return

    mode = attachment_obj.get("gr2_attachment_mode", "")
    if not mode:
        mode = 'BONE' if attachment_obj.parent_type == 'BONE' else 'OBJECT'
    detail = layout.column(align=True)
    if attachment_obj.type == 'ARMATURE':
        attachment_icon = 'OUTLINER_OB_ARMATURE'
    elif attachment_obj.type == 'EMPTY':
        attachment_icon = 'OUTLINER_OB_EMPTY'
    else:
        attachment_icon = 'MESH_DATA'
    detail.label(text=attachment_obj.name, icon=attachment_icon)
    row = detail.row(align=True)
    row.prop(attachment_obj, "hide_viewport", text="Hide Viewport")
    row.prop(attachment_obj, "hide_render", text="Hide Render")
    detail.prop(attachment_obj, "gr2_attachment_bind_bone", text="Bind Bone")
    snap_op = detail.operator(GR2_OT_snap_attachment_to_bone.bl_idname, text="Snap To Bone", icon='BONE_DATA')
    snap_op.target_armature = armature.name
    snap_op.attachment_object = attachment_obj.name
    if mode == 'SKINNED':
        detail.label(text="Pick a bone to convert this to a rigid attachment", icon='BONE_DATA')
    show_transform = bool(getattr(attachment_obj, "gr2_attachment_show_transform", False))
    transform_box = detail.column(align=True)
    transform_header = transform_box.row(align=True)
    transform_header.prop(
        attachment_obj,
        "gr2_attachment_show_transform",
        text="Transform",
        icon='TRIA_DOWN' if show_transform else 'TRIA_RIGHT',
        emboss=False,
    )
    if show_transform:
        transform_box.prop(attachment_obj, "location", text="Position")
        transform_box.prop(attachment_obj, "rotation_euler", text="Orientation")
        transform_box.prop(attachment_obj, "scale", text="Scale")
        transform_box.label(text="Delta Transform", icon='EMPTY_ARROWS')
        transform_box.prop(attachment_obj, "delta_location", text="Delta Position")
        transform_box.prop(attachment_obj, "delta_rotation_euler", text="Delta Orientation")
        transform_box.prop(attachment_obj, "delta_scale", text="Delta Scale")
    if attachment_obj.get("gr2_attachment_path", ""):
        detail.label(text=os.path.basename(attachment_obj["gr2_attachment_path"]), icon='FILE')


def _asset_signature(context, armature):
    if not armature:
        return ""
    if not all(hasattr(armature, prop) for prop in (
        "gr2_submodel_items",
        "gr2_mesh_items",
        "gr2_material_items",
        "gr2_texture_items",
    )):
        return ""

    bundle = _gr2_asset_record_bundle(context, armature)
    submodel_records = bundle["submodels"]
    mesh_records = bundle["meshes"]
    material_records = bundle["materials"]
    texture_records = bundle["textures"]
    asset_signature = json.dumps(bundle, sort_keys=True)
    if (
        armature.get("gr2_asset_ui_signature", "") != asset_signature
        or len(armature.gr2_submodel_items) != len(submodel_records)
        or len(armature.gr2_mesh_items) != len(mesh_records)
        or len(armature.gr2_material_items) != len(material_records)
        or len(armature.gr2_texture_items) != len(texture_records)
    ):
        _queue_asset_ui_sync(armature)
    return asset_signature


def _draw_asset_refresh_pending(layout, context, armature):
    asset_signature = _asset_signature(context, armature)
    if armature and armature.get("gr2_asset_ui_signature", "") != asset_signature:
        layout.label(text="Refresh pending", icon='FILE_REFRESH')


def _draw_submodels(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    _draw_asset_refresh_pending(layout, context, armature)
    item = _selected_gr2_submodel(context, armature, sync=False)
    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_submodels",
        "",
        armature,
        "gr2_submodel_items",
        armature,
        "gr2_submodel_index",
        rows=5,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_assets.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    import_row = list_buttons.row(align=True)
    import_row.operator_context = 'EXEC_DEFAULT'
    import_row.enabled = bool(item and int(item.model_index) >= 0 and (item.display_name or item.model_name) != "Root model")
    import_op = import_row.operator(GR2_OT_import_root_asset.bl_idname, text="", icon='IMPORT')
    import_op.asset_type = 'SUBMODEL'
    import_op.target_armature = armature.name
    import_op.filepath = item.path if item else armature.get("gr2_source_path", "")
    import_op.model_index = int(item.model_index) if item else -1
    export_row = list_buttons.row(align=True)
    export_row.operator_context = 'INVOKE_DEFAULT'
    export_op = export_row.operator(GR2_OT_export_root_asset.bl_idname, text="", icon='EXPORT')
    export_op.asset_type = 'SUBMODEL'
    export_op.target_armature = armature.name
    validate_op = list_buttons.operator(GR2_OT_validate_asset.bl_idname, text="", icon='CHECKMARK')
    validate_op.asset_type = 'SUBMODEL'
    validate_op.target_armature = armature.name
    if item:
        export_op.model_index = int(item.model_index)
        export_op.model_name = item.display_name or item.model_name

    if not item:
        layout.label(text="No GR2 sub-models")
        return

    detail = layout.column(align=True)
    _draw_text_row(detail, "Model", item.model_name, icon='OUTLINER_OB_ARMATURE')
    _draw_text_row(detail, "Path", item.path, icon='FILE', open_location=True)
    skeleton_text = _submodel_skeleton_text(item)
    if skeleton_text:
        _draw_text_row(detail, "Skeleton", skeleton_text, icon='ARMATURE_DATA', max_chars=72)
    scene_text = _submodel_scene_text(item)
    if scene_text:
        _draw_text_row(detail, "Scene", scene_text, icon='SCENE_DATA', max_chars=72)
    if item.mesh_indices_text:
        _draw_text_row(detail, f"Mesh Indices ({int(item.mesh_count)})", item.mesh_indices_text, icon='MESH_DATA')
    if item.mesh_names_text:
        _draw_text_row(detail, f"Meshes ({int(item.mesh_count)})", item.mesh_names_text, icon='MESH_DATA', max_chars=72)
    if item.material_indices_text:
        _draw_text_row(detail, f"Material Indices ({int(item.material_count)})", item.material_indices_text, icon='MATERIAL')
    if item.material_names_text:
        _draw_text_row(detail, f"Materials ({int(item.material_count)})", item.material_names_text, icon='MATERIAL', max_chars=72)
    if item.texture_indices_text:
        _draw_text_row(detail, f"Texture Indices ({int(item.texture_count)})", item.texture_indices_text, icon='IMAGE_DATA')
    if item.texture_names_text:
        _draw_text_row(detail, f"Textures ({int(item.texture_count)})", item.texture_names_text, icon='IMAGE_DATA', max_chars=72)


def _draw_meshes(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    _draw_asset_refresh_pending(layout, context, armature)
    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_meshes",
        "",
        armature,
        "gr2_mesh_items",
        armature,
        "gr2_mesh_index",
        rows=4,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_assets.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    select_op = list_buttons.operator(GR2_OT_select_mesh_asset.bl_idname, text="", icon='RESTRICT_SELECT_OFF')
    select_op.target_armature = armature.name
    edit_op = list_buttons.operator(GR2_OT_edit_mesh_asset.bl_idname, text="", icon='EDITMODE_HLT')
    edit_op.target_armature = armature.name
    customize_op = list_buttons.operator(GR2_OT_apply_mesh_customization.bl_idname, text="", icon='MODIFIER')
    customize_op.target_armature = armature.name
    remove_mesh_op = list_buttons.operator(GR2_OT_remove_mesh_asset.bl_idname, text="", icon='TRASH')
    remove_mesh_op.target_armature = armature.name
    import_mesh_row = list_buttons.row(align=True)
    import_mesh_row.operator_context = 'EXEC_DEFAULT'
    import_mesh_op = import_mesh_row.operator(GR2_OT_import_root_asset.bl_idname, text="", icon='IMPORT')
    import_mesh_op.asset_type = 'MESH'
    import_mesh_op.target_armature = armature.name
    import_mesh_op.filepath = armature.get("gr2_source_path", "")
    export_mesh_row = list_buttons.row(align=True)
    export_mesh_row.operator_context = 'INVOKE_DEFAULT'
    export_mesh_op = export_mesh_row.operator(GR2_OT_export_root_asset.bl_idname, text="", icon='EXPORT')
    export_mesh_op.asset_type = 'MESH'
    export_mesh_op.target_armature = armature.name
    validate_mesh_op = list_buttons.operator(GR2_OT_validate_asset.bl_idname, text="", icon='CHECKMARK')
    validate_mesh_op.asset_type = 'MESH'
    validate_mesh_op.target_armature = armature.name

    mesh_obj = _selected_gr2_mesh(context, armature, sync=False)
    if not mesh_obj:
        layout.label(text="No GR2 meshes")
        return
    import_mesh_op.mesh_index = int(mesh_obj.get("gr2_mesh_index", -1))
    import_mesh_op.model_index = int(mesh_obj.get("gr2_model_index", -1))
    edit_op.mesh_object = mesh_obj.name
    customize_op.mesh_object = mesh_obj.name
    remove_mesh_op.mesh_object = mesh_obj.name
    export_mesh_op.mesh_object = mesh_obj.name
    export_mesh_op.mesh_index = int(mesh_obj.get("gr2_mesh_index", -1))

    detail = layout.column(align=True)
    detail.label(text=mesh_obj.name, icon='MESH_DATA')
    row = detail.row(align=True)
    row.prop(mesh_obj, "hide_viewport", text="Hide Viewport")
    row.prop(mesh_obj, "hide_render", text="Hide Render")
    detail.prop(mesh_obj, "display_type", text="Display")
    detail.prop(mesh_obj, "location", text="Location")
    detail.prop(mesh_obj, "rotation_euler", text="Rotation")
    detail.prop(mesh_obj, "scale", text="Scale")
    if mesh_obj.data:
        detail.label(
            text=(
                f"{len(mesh_obj.data.vertices)} vertices, "
                f"{len(mesh_obj.data.polygons)} triangles, "
                f"{len(mesh_obj.material_slots)} material slots"
            ),
            icon='INFO',
        )
    path = mesh_obj.get("gr2_attachment_path", "") or mesh_obj.get("gr2_source_path", "")
    if path:
        detail.label(text=os.path.basename(path), icon='FILE')


def _draw_materials(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    _draw_asset_refresh_pending(layout, context, armature)
    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_materials",
        "",
        armature,
        "gr2_material_items",
        armature,
        "gr2_material_index",
        rows=4,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_assets.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    select_op = list_buttons.operator(GR2_OT_select_material_user.bl_idname, text="", icon='RESTRICT_SELECT_OFF')
    select_op.target_armature = armature.name
    apply_mat_op = list_buttons.operator(GR2_OT_apply_material_asset.bl_idname, text="", icon='CHECKMARK')
    apply_mat_op.target_armature = armature.name
    swap_mat_op = list_buttons.operator(GR2_OT_swap_material_asset.bl_idname, text="", icon='ARROW_LEFTRIGHT')
    swap_mat_op.target_armature = armature.name
    remove_mat_op = list_buttons.operator(GR2_OT_remove_material_asset.bl_idname, text="", icon='TRASH')
    remove_mat_op.target_armature = armature.name
    import_mat_row = list_buttons.row(align=True)
    import_mat_row.operator_context = 'EXEC_DEFAULT'
    import_mat_op = import_mat_row.operator(GR2_OT_import_root_asset.bl_idname, text="", icon='IMPORT')
    import_mat_op.asset_type = 'MATERIAL'
    import_mat_op.target_armature = armature.name
    import_mat_op.filepath = armature.get("gr2_source_path", "")
    export_mat_row = list_buttons.row(align=True)
    export_mat_row.operator_context = 'INVOKE_DEFAULT'
    export_mat_op = export_mat_row.operator(GR2_OT_export_root_asset.bl_idname, text="", icon='EXPORT')
    export_mat_op.asset_type = 'MATERIAL'
    export_mat_op.target_armature = armature.name
    validate_mat_op = list_buttons.operator(GR2_OT_validate_asset.bl_idname, text="", icon='CHECKMARK')
    validate_mat_op.asset_type = 'MATERIAL'
    validate_mat_op.target_armature = armature.name

    material = _selected_gr2_material(context, armature, sync=False)
    if not material:
        layout.label(text="No GR2 materials")
        return
    material_index = -1
    if armature.gr2_material_items:
        list_index = max(0, min(armature.gr2_material_index, len(armature.gr2_material_items) - 1))
        material_index = int(armature.gr2_material_items[list_index].material_index)
    try:
        import_mat_op.material_index = int(material.get("gr2_material_index", material_index))
    except Exception:
        import_mat_op.material_index = material_index
    apply_mat_op.material_name = material.name
    swap_mat_op.material_name = material.name
    remove_mat_op.material_name = material.name
    mesh_obj = _selected_gr2_mesh(context, armature, sync=False)
    if mesh_obj:
        apply_mat_op.mesh_object = mesh_obj.name
    export_mat_op.material_name = material.name

    detail = layout.column(align=True)
    detail.prop(material, "name", text="Name")
    detail.prop(material, "diffuse_color", text="Diffuse")
    detail.prop(material, "use_nodes", text="Use Nodes")
    detail.prop(material, "blend_method", text="Blend")
    detail.prop(material, "use_backface_culling", text="Backface Cull")
    texture_names = [image.name for image in _material_texture_images(material)]
    detail.label(
        text=f"{material.users} users, {len(texture_names)} texture image(s)",
        icon='INFO',
    )
    for image_name in texture_names[:4]:
        detail.label(text=image_name, icon='IMAGE_DATA')
    if len(texture_names) > 4:
        detail.label(text=f"+{len(texture_names) - 4} more texture(s)")


def _draw_textures(layout, context, armature):
    if not armature:
        _draw_select_armature(layout)
        return

    _draw_asset_refresh_pending(layout, context, armature)
    list_row = layout.row()
    list_row.template_list(
        "GR2_UL_textures",
        "",
        armature,
        "gr2_texture_items",
        armature,
        "gr2_texture_index",
        rows=4,
    )
    list_buttons = list_row.column(align=True)
    refresh_op = list_buttons.operator(GR2_OT_refresh_assets.bl_idname, text="", icon='FILE_REFRESH')
    refresh_op.target_armature = armature.name
    reload_op = list_buttons.operator(GR2_OT_reload_texture_asset.bl_idname, text="", icon='FILE_REFRESH')
    reload_op.target_armature = armature.name
    open_tex_op = list_buttons.operator(GR2_OT_open_texture_asset.bl_idname, text="", icon='FILE_FOLDER')
    open_tex_op.target_armature = armature.name
    paint_tex_op = list_buttons.operator(GR2_OT_paint_texture_asset.bl_idname, text="", icon='BRUSH_DATA')
    paint_tex_op.target_armature = armature.name
    alpha_paint_tex_op = list_buttons.operator(GR2_OT_paint_texture_asset.bl_idname, text="", icon='BRUSH_DATA')
    alpha_paint_tex_op.target_armature = armature.name
    alpha_paint_tex_op.paint_alpha = True
    apply_tex_op = list_buttons.operator(GR2_OT_apply_texture_asset.bl_idname, text="", icon='CHECKMARK')
    apply_tex_op.target_armature = armature.name
    swap_tex_op = list_buttons.operator(GR2_OT_swap_texture_asset.bl_idname, text="", icon='ARROW_LEFTRIGHT')
    swap_tex_op.target_armature = armature.name
    remove_tex_op = list_buttons.operator(GR2_OT_remove_texture_asset.bl_idname, text="", icon='TRASH')
    remove_tex_op.target_armature = armature.name
    import_tex_row = list_buttons.row(align=True)
    import_tex_row.operator_context = 'INVOKE_DEFAULT'
    import_tex_op = import_tex_row.operator(GR2_OT_import_texture_asset.bl_idname, text="", icon='IMPORT')
    import_tex_op.target_armature = armature.name
    import_tex_op.replace_selected = False
    export_tex_row = list_buttons.row(align=True)
    export_tex_row.operator_context = 'INVOKE_DEFAULT'
    export_tex_op = export_tex_row.operator(GR2_OT_export_texture_asset.bl_idname, text="", icon='EXPORT')
    export_tex_op.target_armature = armature.name
    validate_tex_op = list_buttons.operator(GR2_OT_validate_asset.bl_idname, text="", icon='CHECKMARK')
    validate_tex_op.asset_type = 'TEXTURE'
    validate_tex_op.target_armature = armature.name

    image = _selected_gr2_texture(context, armature, sync=False)
    if not image:
        layout.label(text="No GR2 textures")
        return
    reload_op.image_name = image.name
    open_tex_op.image_name = image.name
    paint_tex_op.image_name = image.name
    alpha_paint_tex_op.image_name = image.name
    apply_tex_op.image_name = image.name
    swap_tex_op.image_name = image.name
    remove_tex_op.image_name = image.name
    material = _selected_gr2_material(context, armature, sync=False)
    if material:
        apply_tex_op.material_name = material.name
    export_tex_op.image_name = image.name

    detail = layout.column(align=True)
    detail.prop(image, "name", text="Name")
    detail.prop(image, "filepath", text="Path")
    path_row = detail.row(align=True)
    edit_path_op = path_row.operator(GR2_OT_edit_texture_source_path.bl_idname, text="Edit Path", icon='FILE')
    edit_path_op.target_armature = armature.name
    edit_path_op.image_name = image.name
    open_path_op = path_row.operator(GR2_OT_open_path_location.bl_idname, text="", icon='FILE_FOLDER')
    open_path_op.filepath = image.get("gr2_imported_texture_path", "") or image.filepath_raw or image.filepath
    detail.prop(image, "alpha_mode", text="Alpha")
    if image.colorspace_settings:
        detail.prop(image.colorspace_settings, "name", text="Color Space")
    width = int(image.size[0]) if image.size else 0
    height = int(image.size[1]) if image.size else 0
    packed = "packed" if image.packed_file else "external"
    detail.label(text=f"{width}x{height} {packed}", icon='INFO')
    detail.label(text=f"Index {int(image.get('gr2_texture_index', -1))}", icon='INFO')
    flags = gr2_texture_tools.texture_flags(image)
    mip_count = gr2_texture_tools.image_mip_count(image)
    dds_mip_count = int(image.get("gr2_dds_mip_count", 0) or 0)
    saved_mip_count = int(image.get("gr2_dds_last_saved_mip_count", 0) or 0)
    mip_text = f"Mips {mip_count}"
    if dds_mip_count:
        mip_text += f" | DDS {dds_mip_count}"
    if saved_mip_count:
        mip_text += f" | saved {saved_mip_count}"
    detail.label(text=mip_text, icon='IMAGE_DATA')
    flags_row = detail.row(align=True)
    flags_row.label(text=f"Flags 0x{flags:02X}", icon='TEXTURE_DATA')
    alpha_spec = gr2_texture_tools.texture_has_flag(
        image,
        gr2_texture_tools.GR2_TEXTURE_FLAG_ALPHA_SPECULAR,
    )
    auto_alpha = gr2_texture_tools.texture_has_flag(
        image,
        gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK,
    )
    alpha_spec_op = flags_row.operator(
        GR2_OT_set_texture_flag.bl_idname,
        text="Alpha Specular",
        icon='CHECKBOX_HLT' if alpha_spec else 'CHECKBOX_DEHLT',
        depress=alpha_spec,
    )
    alpha_spec_op.target_armature = armature.name
    alpha_spec_op.image_name = image.name
    alpha_spec_op.flag = gr2_texture_tools.GR2_TEXTURE_FLAG_ALPHA_SPECULAR
    alpha_spec_op.value = not alpha_spec
    auto_alpha_op = flags_row.operator(
        GR2_OT_set_texture_flag.bl_idname,
        text="Auto Alpha",
        icon='CHECKBOX_HLT' if auto_alpha else 'CHECKBOX_DEHLT',
        depress=auto_alpha,
    )
    auto_alpha_op.target_armature = armature.name
    auto_alpha_op.image_name = image.name
    auto_alpha_op.flag = gr2_texture_tools.GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK
    auto_alpha_op.value = not auto_alpha
    alpha_tools = detail.row(align=True)
    alpha_tools.operator_context = 'INVOKE_DEFAULT'
    alpha_mask_op = alpha_tools.operator(
        GR2_OT_generate_texture_alpha_mask.bl_idname,
        text="Generate Alpha Mask",
        icon='TEXTURE_DATA',
    )
    alpha_mask_op.target_armature = armature.name
    alpha_mask_op.image_name = image.name
    logical_name = image.get("gr2_texture_name", "")
    if logical_name and logical_name != image.name:
        _draw_text_row(detail, "GR2 Name", logical_name, icon='TEXTURE_DATA', max_chars=64)
    imported_path = image.get("gr2_imported_texture_path", "")
    if imported_path:
        _draw_text_row(detail, "Source", imported_path, icon='FILE', max_chars=64, open_location=True)
    material_users = [mat.name for mat in bpy.data.materials if image.name in [img.name for img in _material_texture_images(mat)]]
    if material_users:
        _draw_text_row(detail, f"Material Users ({len(material_users)})", ", ".join(material_users), icon='MATERIAL', max_chars=72)


def _draw_addon(layout):
    layout.operator(GR2_OT_reload_addon.bl_idname, icon='FILE_REFRESH')


class _GR2ObjectPanel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"

    @classmethod
    def poll(cls, context):
        return context.object is not None or _active_armature(context) is not None


class GR2_PT_object_tools(_GR2ObjectPanel, bpy.types.Panel):
    """Object Properties GR2 workflow tools"""
    bl_label = "GR2 Tools"
    bl_idname = "GR2_PT_object_tools"

    def draw(self, context):
        pass


class GR2_PT_object_target(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Target"
    bl_idname = "GR2_PT_object_target"
    bl_parent_id = "GR2_PT_object_tools"
    bl_order = 0

    def draw(self, context):
        _draw_target(self.layout, context, _active_armature(context))


class GR2_PT_object_metadata(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Metadata"
    bl_idname = "GR2_PT_object_metadata"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 10

    def draw(self, context):
        _draw_metadata_summary(self.layout, context, _active_armature(context))


class GR2_PT_object_metadata_path(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Disk Path"
    bl_idname = "GR2_PT_object_metadata_path"
    bl_parent_id = "GR2_PT_object_metadata"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        _draw_metadata_path(self.layout, context, _active_armature(context))


class GR2_PT_object_metadata_counters(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Model Counters"
    bl_idname = "GR2_PT_object_metadata_counters"
    bl_parent_id = "GR2_PT_object_metadata"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        armature = _active_armature(context)
        if not armature:
            _draw_select_armature(self.layout)
            return
        _draw_target_counters(self.layout, gr2_metadata.metadata_from_armature(context, armature))


class GR2_PT_object_metadata_file(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "File Metadata"
    bl_idname = "GR2_PT_object_metadata_file"
    bl_parent_id = "GR2_PT_object_metadata"
    bl_options = {'DEFAULT_CLOSED'}

    def draw(self, context):
        armature = _active_armature(context)
        if not armature:
            _draw_select_armature(self.layout)
            return
        _draw_target_file_metadata(self.layout, gr2_metadata.metadata_from_armature(context, armature))


class GR2_PT_object_display(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Display"
    bl_idname = "GR2_PT_object_display"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 20

    def draw(self, context):
        _draw_display(self.layout, _active_armature(context))


class GR2_PT_object_import(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Import"
    bl_idname = "GR2_PT_object_import"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 30

    def draw(self, context):
        _draw_import(self.layout, _active_armature(context))


class GR2_PT_object_attachments(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Attachments"
    bl_idname = "GR2_PT_object_attachments"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 40

    def draw(self, context):
        _draw_attachments(self.layout, context, _active_armature(context))


class GR2_PT_object_submodels(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Sub-models"
    bl_idname = "GR2_PT_object_submodels"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 50

    def draw(self, context):
        _draw_submodels(self.layout, context, _active_armature(context))


class GR2_PT_object_playlist(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Playlist / Motion"
    bl_idname = "GR2_PT_object_playlist"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 60

    def draw(self, context):
        _draw_playlist(self.layout, context, _active_armature(context))


class GR2_PT_object_meshes(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Meshes"
    bl_idname = "GR2_PT_object_meshes"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 70

    def draw(self, context):
        _draw_meshes(self.layout, context, _active_armature(context))


class GR2_PT_object_textures(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Textures"
    bl_idname = "GR2_PT_object_textures"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 80

    def draw(self, context):
        _draw_textures(self.layout, context, _active_armature(context))


class GR2_PT_object_materials(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Materials"
    bl_idname = "GR2_PT_object_materials"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 90

    def draw(self, context):
        _draw_materials(self.layout, context, _active_armature(context))


class GR2_PT_object_camera(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Camera"
    bl_idname = "GR2_PT_object_camera"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 100

    def draw(self, context):
        _draw_camera(self.layout, context, _active_armature(context))


class GR2_PT_object_addon(_GR2ObjectPanel, bpy.types.Panel):
    bl_label = "Addon"
    bl_idname = "GR2_PT_object_addon"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}
    bl_order = 110

    def draw(self, context):
        _draw_addon(self.layout)


def menu_func_import(self, context):
    self.layout.operator(GR2_OT_import.bl_idname, text="Granny GR2 (.gr2)")
    self.layout.operator(GR2_OT_import_animation.bl_idname, text="Granny GR2 Animation (.gr2)")
    self.layout.operator(GR2_OT_import_animations.bl_idname, text="Granny GR2 Animations (.gr2)")
    self.layout.operator(GR2_OT_import_animation_folder.bl_idname, text="Granny GR2 Animation Folder")
    self.layout.operator(GR2_OT_import_attachment.bl_idname, text="Granny GR2 Attachment (.gr2)")


def menu_func_export(self, context):
    self.layout.operator(GR2_OT_export.bl_idname, text="Granny GR2 (.gr2)")
