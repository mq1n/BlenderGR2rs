# BlenderGR2rs - Blender addon for importing/exporting GR2 (Granny 3D) files
# Part of the granny_rs project
# ruff: noqa: E402

bl_info = {
    "name": "GrannyRs GR2 Importer/Exporter",
    "author": "granny_rs contributors",
    "version": (0, 2, 0),
    "blender": (3, 6, 0),
    "location": "File > Import/Export > Granny GR2",
    "description": "Import and export Granny 3D (.gr2) files using granny_rs",
    "warning": "",
    "doc_url": "https://github.com/granny_rs/granny_rs",
    "category": "Import-Export",
}

import bpy
import importlib
from bpy.props import BoolProperty, CollectionProperty, EnumProperty, FloatProperty, FloatVectorProperty, IntProperty, StringProperty

from . import gr2_addon_state as _gr2_addon_state
from . import gr2_animation_playlist as _gr2_animation_playlist
from . import gr2_asset_baselines as _gr2_asset_baselines
from . import gr2_customization as _gr2_customization
from . import gr2_exporter as _gr2_exporter
from . import gr2_game_scripts as _gr2_game_scripts
from . import gr2_importer as _gr2_importer
from . import gr2_importer_animations as _gr2_importer_animations
from . import gr2_texture_tools as _gr2_texture_tools
from . import gr2_material_usage as _gr2_material_usage
from . import gr2_importer_materials as _gr2_importer_materials
from . import gr2_importer_meshes as _gr2_importer_meshes
from . import gr2_importer_skeletons as _gr2_importer_skeletons
from . import gr2_mdatr as _gr2_mdatr
from . import gr2_mdatr_operators as _gr2_mdatr_operators
from . import gr2_native
from . import gr2_metadata as _gr2_metadata
from . import gr2_importer_transforms as _gr2_importer_transforms
from . import gr2_validation as _gr2_validation
from . import gr2_camera as _gr2_camera
from . import gr2_operators as _gr2_operators
from . import gr2_panels as _gr2_panels
from . import gr2_production_panels as _gr2_production_panels
from . import gr2_rigging as _gr2_rigging
from . import gr2_ui_types as _gr2_ui_types

if globals().get("_GR2_SUBMODULES_LOADED", False):
    for _module in (
        gr2_native,
        _gr2_metadata,
        _gr2_animation_playlist,
        _gr2_asset_baselines,
        _gr2_customization,
        _gr2_texture_tools,
        _gr2_material_usage,
        _gr2_importer_transforms,
        _gr2_importer_materials,
        _gr2_importer_meshes,
        _gr2_importer_skeletons,
        _gr2_importer_animations,
        _gr2_mdatr,
        _gr2_mdatr_operators,
        _gr2_game_scripts,
        _gr2_importer,
        _gr2_exporter,
        _gr2_validation,
        _gr2_addon_state,
        _gr2_camera,
        _gr2_ui_types,
        _gr2_operators,
        _gr2_panels,
        _gr2_rigging,
        _gr2_production_panels,
    ):
        importlib.reload(_module)
_GR2_SUBMODULES_LOADED = True

from .gr2_addon_state import (
    _attachment_bind_bone_items,
    _gr2_motion_frame_handler,
    _queue_gr2_display_sync,
    _update_attachment_bind_bone,
    _update_gr2_display_flags,
    _update_gr2_submodel_filter,
    _update_motion_fps,
    _update_motion_speed,
)
from .gr2_camera import _update_gr2_camera_config
from .gr2_panels import (
    GR2_PT_import_panel,
    GR2_PT_object_addon,
    GR2_PT_object_attachments,
    GR2_PT_object_camera,
    GR2_PT_object_display,
    GR2_PT_object_import,
    GR2_PT_object_metadata,
    GR2_PT_object_metadata_counters,
    GR2_PT_object_metadata_file,
    GR2_PT_object_metadata_path,
    GR2_PT_object_meshes,
    GR2_PT_object_materials,
    GR2_PT_object_playlist,
    GR2_PT_object_submodels,
    GR2_PT_object_target,
    GR2_PT_object_textures,
    GR2_PT_object_tools,
    menu_func_export,
    menu_func_import,
)
from .gr2_ui_types import (
    GR2_PG_attachment_item,
    GR2_PG_material_item,
    GR2_PG_mesh_item,
    GR2_PG_playlist_item,
    GR2_PG_submodel_item,
    GR2_PG_texture_item,
    GR2_UL_attachments,
    GR2_UL_materials,
    GR2_UL_meshes,
    GR2_UL_playlist,
    GR2_UL_submodels,
    GR2_UL_textures,
)
from .gr2_operators import (
    GR2_OT_apply_animation,
    GR2_OT_apply_material_asset,
    GR2_OT_apply_mesh_customization,
    GR2_OT_apply_playlist_item,
    GR2_OT_apply_texture_asset,
    GR2_OT_clear_playlist,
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
    GR2_OT_open_texture_asset,
    GR2_OT_paint_texture_asset,
    GR2_OT_play_motion,
    GR2_OT_refresh_assets,
    GR2_OT_refresh_attachments,
    GR2_OT_refresh_playlist,
    GR2_OT_reload_addon,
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

classes = (
    GR2_PG_playlist_item,
    GR2_UL_playlist,
    GR2_PG_attachment_item,
    GR2_UL_attachments,
    GR2_PG_submodel_item,
    GR2_UL_submodels,
    GR2_PG_mesh_item,
    GR2_UL_meshes,
    GR2_PG_material_item,
    GR2_UL_materials,
    GR2_PG_texture_item,
    GR2_UL_textures,
    GR2_OT_copy_text,
    GR2_OT_open_path_location,
    GR2_OT_import,
    GR2_OT_import_animation,
    GR2_OT_import_animations,
    GR2_OT_import_animation_folder,
    GR2_OT_import_attachment,
    GR2_OT_load_msm_script,
    GR2_OT_load_motlist,
    GR2_OT_apply_animation,
    GR2_OT_next_animation,
    GR2_OT_apply_playlist_item,
    GR2_OT_refresh_playlist,
    GR2_OT_clear_playlist,
    GR2_OT_play_motion,
    GR2_OT_stop_motion,
    GR2_OT_reset_motion,
    GR2_OT_refresh_assets,
    GR2_OT_validate_asset,
    GR2_OT_import_submodel,
    GR2_OT_import_root_asset,
    GR2_OT_export_root_asset,
    GR2_OT_import_texture_asset,
    GR2_OT_export_texture_asset,
    GR2_OT_set_texture_flag,
    GR2_OT_generate_texture_alpha_mask,
    GR2_OT_apply_texture_asset,
    GR2_OT_apply_material_asset,
    GR2_OT_apply_mesh_customization,
    GR2_OT_select_mesh_asset,
    GR2_OT_select_material_user,
    GR2_OT_reload_texture_asset,
    GR2_OT_refresh_attachments,
    GR2_OT_select_attachment,
    GR2_OT_snap_attachment_to_bone,
    GR2_OT_remove_attachment,
    GR2_OT_edit_mesh_asset,
    GR2_OT_remove_mesh_asset,
    GR2_OT_remove_material_asset,
    GR2_OT_swap_material_asset,
    GR2_OT_remove_texture_asset,
    GR2_OT_swap_texture_asset,
    GR2_OT_paint_texture_asset,
    GR2_OT_open_texture_asset,
    GR2_OT_edit_model_source_path,
    GR2_OT_edit_texture_source_path,
    GR2_OT_create_update_preview_camera,
    GR2_OT_snap_camera_target_to_bounds,
    GR2_OT_set_preview_camera_active,
    GR2_OT_reset_camera_config,
    GR2_OT_frame_preview_camera_model,
    GR2_OT_select_bone,
    GR2_OT_reload_addon,
    GR2_OT_export,
    GR2_PT_import_panel,
    GR2_PT_object_tools,
    GR2_PT_object_target,
    GR2_PT_object_metadata,
    GR2_PT_object_metadata_path,
    GR2_PT_object_metadata_counters,
    GR2_PT_object_metadata_file,
    GR2_PT_object_display,
    GR2_PT_object_import,
    GR2_PT_object_attachments,
    GR2_PT_object_submodels,
    GR2_PT_object_playlist,
    GR2_PT_object_meshes,
    GR2_PT_object_textures,
    GR2_PT_object_materials,
    GR2_PT_object_camera,
    GR2_PT_object_addon,
) + tuple(_gr2_rigging.CLASSES) + tuple(_gr2_mdatr_operators.CLASSES) + tuple(
    _gr2_production_panels.CLASSES
)


def _menu_func_import_mdatr(self, _context):
    self.layout.operator("import_scene.mdatr", text="Game Collision/Height (.mdatr)")


def _menu_func_export_mdatr(self, _context):
    self.layout.operator("export_scene.mdatr", text="Game Collision/Height (.mdatr)")


def register():
    # Initialize native library
    if not gr2_native.initialize():
        print("BlenderGR2rs: Warning - Native library not found, some features may be limited")

    for cls in classes:
        bpy.utils.register_class(cls)
    _gr2_production_panels.register_properties()

    bpy.types.Object.gr2_playlist_items = CollectionProperty(type=GR2_PG_playlist_item)
    bpy.types.Object.gr2_playlist_index = IntProperty(name="GR2 Playlist Index", default=0, min=0)
    bpy.types.Object.gr2_attachment_items = CollectionProperty(type=GR2_PG_attachment_item)
    bpy.types.Object.gr2_attachment_index = IntProperty(name="GR2 Attachment Index", default=0, min=0)
    bpy.types.Object.gr2_attachment_show_transform = BoolProperty(
        name="Show Attachment Transform",
        description="Expand transform controls for the selected GR2 attachment",
        default=False,
    )
    bpy.types.Object.gr2_submodel_items = CollectionProperty(type=GR2_PG_submodel_item)
    bpy.types.Object.gr2_submodel_index = IntProperty(
        name="GR2 Sub-model Index",
        default=0,
        min=0,
        update=_update_gr2_submodel_filter,
    )
    bpy.types.Object.gr2_mesh_items = CollectionProperty(type=GR2_PG_mesh_item)
    bpy.types.Object.gr2_mesh_index = IntProperty(name="GR2 Mesh Index", default=0, min=0)
    bpy.types.Object.gr2_material_items = CollectionProperty(type=GR2_PG_material_item)
    bpy.types.Object.gr2_material_index = IntProperty(name="GR2 Material Index", default=0, min=0)
    bpy.types.Object.gr2_texture_items = CollectionProperty(type=GR2_PG_texture_item)
    bpy.types.Object.gr2_texture_index = IntProperty(name="GR2 Texture Index", default=0, min=0)
    bpy.types.Object.gr2_attachment_bind_bone = EnumProperty(
        name="Bind Bone",
        description="Bone used by this rigid GR2 attachment",
        items=_attachment_bind_bone_items,
        update=_update_attachment_bind_bone,
    )
    bpy.types.Object.gr2_motion_speed = FloatProperty(
        name="Motion Speed",
        description="Preview playback speed multiplier for the active GR2 motion",
        default=1.0,
        min=0.05,
        max=16.0,
        soft_min=0.1,
        soft_max=4.0,
        update=_update_motion_speed,
    )
    bpy.types.Object.gr2_motion_fps = IntProperty(
        name="Motion FPS",
        description="Preview FPS for the active GR2 motion; 0 uses the animation metadata FPS",
        default=0,
        min=0,
        max=240,
        soft_min=0,
        soft_max=240,
        update=_update_motion_fps,
    )
    bpy.types.Object.gr2_show_meshes = BoolProperty(
        name="Show Meshes",
        description="Show or hide GR2 mesh objects for this armature",
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_skeleton = BoolProperty(
        name="Show Skeleton",
        description="Show or hide the target armature object",
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_bones = BoolProperty(
        name="Show Bones",
        description="Draw full bone shapes instead of a wire skeleton",
        default=False,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_bone_names = BoolProperty(
        name="Show Bone Names",
        description="Show armature bone names for inspection",
        default=False,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_wireframe = BoolProperty(
        name="Show Wireframe",
        description="Show wire overlays for GR2 mesh inspection",
        default=False,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_smooth_polygons = BoolProperty(
        name="Smooth Polygons",
        description="Use smooth polygon shading for GR2 mesh surfaces",
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_deform = BoolProperty(
        name="Show Deform",
        description=(
            "Show animated deformation; exact-cache animations use cached shape keys, "
            "while non-cached animations use armature modifiers"
        ),
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_normals = BoolProperty(
        name="Show Normals",
        description="Show mesh normal overlays in active 3D views",
        default=False,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_bbox = BoolProperty(
        name="Show BBox",
        description="Display GR2 meshes as bounding boxes",
        default=False,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_grid = BoolProperty(
        name="Show Grid",
        description="Show the 3D viewport floor grid",
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_show_axes = BoolProperty(
        name="Show Axes",
        description="Show 3D viewport axes",
        default=True,
        update=_update_gr2_display_flags,
    )
    bpy.types.Object.gr2_selected_bone_name = StringProperty(
        name="Selected Bone",
        description="Search/select a target bone for GR2 inspection",
        default="",
    )
    bpy.types.Object.gr2_asset_manifest = StringProperty(
        name="GR2 Asset Manifest",
        description="JSON record of safe editor operations applied to this GR2 root",
        default="",
    )
    bpy.types.Object.gr2_export_preflight_status = StringProperty(
        name="GR2 Export Preflight Status",
        description="Last GR2 export validation status",
        default="",
    )
    bpy.types.Object.gr2_export_preflight_summary = StringProperty(
        name="GR2 Export Preflight Summary",
        description="Last GR2 export validation summary",
        default="",
    )
    bpy.types.Object.gr2_export_preflight_report = StringProperty(
        name="GR2 Export Preflight Report",
        description="JSON details for the last GR2 export validation report",
        default="",
    )

    bpy.types.Object.gr2_camera_config = StringProperty(
        name="GR2 Camera Config",
        description="Versioned JSON editor preview camera configuration for this GR2 armature",
        default="",
    )
    bpy.types.Object.gr2_camera_projection = EnumProperty(
        name="Projection",
        description="Projection mode for the GR2 preview camera",
        items=(
            ('PERSP', "Perspective", "Perspective preview camera"),
            ('ORTHO', "Orthographic", "Orthographic preview camera"),
        ),
        default='PERSP',
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_distance = FloatProperty(
        name="Distance",
        description="Orbit distance from the preview target",
        default=8.0,
        min=0.001,
        soft_min=0.1,
        soft_max=100.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_min_distance = FloatProperty(
        name="Min Distance",
        description="Minimum orbit distance for this GR2 preview",
        default=0.25,
        min=0.001,
        soft_min=0.001,
        soft_max=100.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_max_distance = FloatProperty(
        name="Max Distance",
        description="Maximum orbit distance for this GR2 preview",
        default=100.0,
        min=0.001,
        soft_min=1.0,
        soft_max=1000.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_yaw = FloatProperty(
        name="Yaw",
        description="Orbit yaw in degrees",
        default=45.0,
        soft_min=-180.0,
        soft_max=180.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_pitch = FloatProperty(
        name="Pitch",
        description="Orbit pitch in degrees",
        default=20.0,
        min=-89.9,
        max=89.9,
        soft_min=-89.0,
        soft_max=89.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_min_pitch = FloatProperty(
        name="Min Pitch",
        description="Minimum orbit pitch in degrees",
        default=-89.0,
        min=-89.9,
        max=89.9,
        soft_min=-89.0,
        soft_max=0.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_max_pitch = FloatProperty(
        name="Max Pitch",
        description="Maximum orbit pitch in degrees",
        default=89.0,
        min=-89.9,
        max=89.9,
        soft_min=0.0,
        soft_max=89.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_target = FloatVectorProperty(
        name="Target",
        description="Preview orbit target in world coordinates",
        default=(0.0, 0.0, 0.0),
        size=3,
        subtype='TRANSLATION',
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_fov = FloatProperty(
        name="FOV",
        description="Perspective field of view in degrees",
        default=50.0,
        min=1.0,
        max=179.0,
        soft_min=15.0,
        soft_max=90.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_near_plane = FloatProperty(
        name="Near Plane",
        description="Preview camera near clipping plane",
        default=0.01,
        min=0.0001,
        soft_min=0.001,
        soft_max=10.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_far_plane = FloatProperty(
        name="Far Plane",
        description="Preview camera far clipping plane",
        default=1000.0,
        min=0.001,
        soft_min=10.0,
        soft_max=10000.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_orbit_sensitivity = FloatProperty(
        name="Orbit Sensitivity",
        description="Stored editor orbit sensitivity value for this GR2 preview",
        default=1.0,
        min=0.001,
        soft_min=0.1,
        soft_max=5.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_pan_sensitivity = FloatProperty(
        name="Pan Sensitivity",
        description="Stored editor pan sensitivity value for this GR2 preview",
        default=1.0,
        min=0.001,
        soft_min=0.1,
        soft_max=5.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_zoom_sensitivity = FloatProperty(
        name="Zoom Sensitivity",
        description="Stored editor zoom sensitivity value for this GR2 preview",
        default=1.0,
        min=0.001,
        soft_min=0.1,
        soft_max=5.0,
        update=_update_gr2_camera_config,
    )
    bpy.types.Object.gr2_camera_ortho_scale = FloatProperty(
        name="Ortho Scale",
        description="Orthographic preview scale",
        default=5.0,
        min=0.001,
        soft_min=0.1,
        soft_max=1000.0,
        update=_update_gr2_camera_config,
    )

    if _gr2_motion_frame_handler not in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.append(_gr2_motion_frame_handler)

    bpy.types.TOPBAR_MT_file_import.append(menu_func_import)
    bpy.types.TOPBAR_MT_file_import.append(_menu_func_import_mdatr)
    bpy.types.TOPBAR_MT_file_export.append(menu_func_export)
    bpy.types.TOPBAR_MT_file_export.append(_menu_func_export_mdatr)
    _queue_gr2_display_sync()


def unregister():
    try:
        _gr2_addon_state._clear_runtime_exact_cache(restore_meshes=True)
    except Exception as exc:
        print(f"BlenderGR2rs: unregister warning while clearing runtime cache: {exc}")

    try:
        bpy.types.TOPBAR_MT_file_import.remove(_menu_func_import_mdatr)
    except Exception:
        pass
    try:
        bpy.types.TOPBAR_MT_file_export.remove(_menu_func_export_mdatr)
    except Exception:
        pass

    try:
        bpy.types.TOPBAR_MT_file_import.remove(menu_func_import)
    except Exception:
        pass
    try:
        bpy.types.TOPBAR_MT_file_export.remove(menu_func_export)
    except Exception:
        pass

    if _gr2_motion_frame_handler in bpy.app.handlers.frame_change_post:
        bpy.app.handlers.frame_change_post.remove(_gr2_motion_frame_handler)

    for prop_name in (
        "gr2_playlist_items",
        "gr2_playlist_index",
        "gr2_attachment_items",
        "gr2_attachment_index",
        "gr2_attachment_show_transform",
        "gr2_submodel_items",
        "gr2_submodel_index",
        "gr2_mesh_items",
        "gr2_mesh_index",
        "gr2_material_items",
        "gr2_material_index",
        "gr2_texture_items",
        "gr2_texture_index",
        "gr2_attachment_bind_bone",
        "gr2_motion_speed",
        "gr2_motion_fps",
        "gr2_show_meshes",
        "gr2_show_skeleton",
        "gr2_show_bones",
        "gr2_show_bone_names",
        "gr2_show_wireframe",
        "gr2_smooth_polygons",
        "gr2_show_deform",
        "gr2_show_normals",
        "gr2_show_bbox",
        "gr2_show_grid",
        "gr2_show_axes",
        "gr2_selected_bone_name",
        "gr2_asset_manifest",
        "gr2_export_preflight_status",
        "gr2_export_preflight_summary",
        "gr2_export_preflight_report",
        "gr2_camera_config",
        "gr2_camera_projection",
        "gr2_camera_distance",
        "gr2_camera_min_distance",
        "gr2_camera_max_distance",
        "gr2_camera_yaw",
        "gr2_camera_pitch",
        "gr2_camera_min_pitch",
        "gr2_camera_max_pitch",
        "gr2_camera_target",
        "gr2_camera_fov",
        "gr2_camera_near_plane",
        "gr2_camera_far_plane",
        "gr2_camera_orbit_sensitivity",
        "gr2_camera_pan_sensitivity",
        "gr2_camera_zoom_sensitivity",
        "gr2_camera_ortho_scale",
    ):
        if hasattr(bpy.types.Object, prop_name):
            try:
                delattr(bpy.types.Object, prop_name)
            except Exception as exc:
                print(f"BlenderGR2rs: unregister warning for Object.{prop_name}: {exc}")

    _gr2_production_panels.unregister_properties()

    for cls in reversed(classes):
        try:
            bpy.utils.unregister_class(cls)
        except Exception as exc:
            print(f"BlenderGR2rs: unregister warning for {cls.__name__}: {exc}")

    # Cleanup native library
    gr2_native.shutdown()


if __name__ == "__main__":
    register()
