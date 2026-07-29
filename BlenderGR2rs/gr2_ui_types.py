"""Blender PropertyGroup and UIList types for BlenderGR2rs."""

import bpy
from bpy.props import BoolProperty, FloatProperty, IntProperty, StringProperty

__all__ = [
    'GR2_PG_playlist_item',
    'GR2_UL_playlist',
    'GR2_PG_attachment_item',
    'GR2_UL_attachments',
    'GR2_PG_submodel_item',
    'GR2_UL_submodels',
    'GR2_PG_mesh_item',
    'GR2_UL_meshes',
    'GR2_PG_material_item',
    'GR2_UL_materials',
    'GR2_PG_texture_item',
    'GR2_UL_textures',
]

class GR2_PG_playlist_item(bpy.types.PropertyGroup):
    action_name: StringProperty(name="Action")
    display_name: StringProperty(name="Name")
    path: StringProperty(name="Path", subtype='FILE_PATH')
    duration: FloatProperty(name="Duration", default=0.0, min=0.0)
    source_fps: FloatProperty(name="Source FPS", default=0.0, min=0.0)
    fps: IntProperty(name="FPS", default=0, min=0)
    update_fps: IntProperty(name="Update FPS", default=0, min=0)
    frame_start: IntProperty(name="Start")
    frame_end: IntProperty(name="End")
    exact_cache: BoolProperty(name="Exact Cache")
    index: IntProperty(name="Index")


def _format_seconds(seconds):
    try:
        seconds = float(seconds or 0.0)
    except Exception:
        seconds = 0.0
    if seconds <= 0.0:
        return ""
    if seconds >= 60.0:
        minutes = int(seconds // 60.0)
        remainder = seconds - (minutes * 60.0)
        return f"{minutes}:{remainder:05.2f}"
    return f"{seconds:.2f}s"


def _format_fps(fps):
    try:
        fps = float(fps or 0.0)
    except Exception:
        fps = 0.0
    if fps <= 0.0:
        return ""
    rounded = round(fps)
    if abs(fps - rounded) <= 0.01:
        return f"{int(rounded)} fps"
    return f"{fps:.2f} fps"


class GR2_UL_playlist(bpy.types.UIList):
    """GR2 animation playlist list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        armature = data
        active = armature.get("gr2_active_animation", "") if armature else ""
        row = layout.row(align=True)
        op = row.operator(
            "gr2.apply_playlist_item",
            text=item.display_name or item.action_name,
            icon='PLAY' if item.action_name == active else 'ACTION',
            emboss=False,
        )
        op.target_armature = armature.name if armature else ""
        op.action_name = item.action_name
        op.full_path = item.path
        op.playlist_index = index
        meta_parts = []
        duration = _format_seconds(item.duration)
        fps = _format_fps(item.source_fps or item.fps)
        if duration:
            meta_parts.append(duration)
        if fps:
            meta_parts.append(fps)
        meta_parts.append(f"{item.frame_start}-{item.frame_end}")
        if item.exact_cache:
            meta_parts.append("cache")
        row.label(text=" | ".join(meta_parts))


class GR2_PG_attachment_item(bpy.types.PropertyGroup):
    object_name: StringProperty(name="Object")
    display_name: StringProperty(name="Name")
    mode: StringProperty(name="Mode")
    target_armature: StringProperty(name="Target Armature")
    bind_bone: StringProperty(name="Bind Bone")
    path: StringProperty(name="Path", subtype='FILE_PATH')


class GR2_UL_attachments(bpy.types.UIList):
    """GR2 attachment list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        mode = item.mode or "OBJECT"
        if mode == 'MOUNT':
            icon_name = 'OUTLINER_OB_ARMATURE'
        elif mode == 'SKINNED':
            icon_name = 'ARMATURE_DATA'
        elif mode == 'BONE':
            icon_name = 'BONE_DATA'
        else:
            icon_name = 'OUTLINER_OB_EMPTY'
        row = layout.row(align=True)
        row.label(text=item.display_name or item.object_name, icon=icon_name)
        row.label(text=item.bind_bone or mode)


class GR2_PG_submodel_item(bpy.types.PropertyGroup):
    model_index: IntProperty(name="Model Index", default=0, min=-1)
    display_name: StringProperty(name="Name")
    model_name: StringProperty(name="Model")
    path: StringProperty(name="Path", subtype='FILE_PATH')
    skeleton_index: IntProperty(name="Skeleton Index", default=-1)
    skeleton_name: StringProperty(name="Skeleton")
    skeleton_lod_range: StringProperty(name="Skeleton LOD")
    scene_lod: StringProperty(name="Scene LOD")
    mesh_count: IntProperty(name="Meshes", default=0, min=0)
    mesh_indices_text: StringProperty(name="Mesh Indices")
    mesh_names_text: StringProperty(name="Mesh Names")
    material_count: IntProperty(name="Materials", default=0, min=0)
    material_indices_text: StringProperty(name="Material Indices")
    material_names_text: StringProperty(name="Material Names")
    texture_count: IntProperty(name="Textures", default=0, min=0)
    texture_indices_text: StringProperty(name="Texture Indices")
    texture_names_text: StringProperty(name="Texture Names")
    bone_count: IntProperty(name="Bones", default=0, min=0)
    vertex_count: IntProperty(name="Vertices", default=0, min=0)
    index_count: IntProperty(name="Indices", default=0, min=0)
    polygon_count: IntProperty(name="Polygons", default=0, min=0)
    material_binding_count: IntProperty(name="Material Bindings", default=0, min=0)
    tri_group_count: IntProperty(name="Tri-Groups", default=0, min=0)
    mesh_binding_bone_count: IntProperty(name="Mesh Binding Bones", default=0, min=0)


class GR2_UL_submodels(bpy.types.UIList):
    """GR2 source model list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        row = layout.row(align=True)
        is_root = int(item.model_index) < 0 or (index == 0 and (item.display_name or item.model_name) == "Root model")
        row.label(
            text=item.display_name or item.model_name,
            icon='ARMATURE_DATA' if is_root else 'OUTLINER_OB_ARMATURE',
        )
        meta = f"{item.mesh_count} mesh  {item.material_count} mat  {item.texture_count} tex  {item.bone_count} bone"
        if is_root:
            meta = f"root  {meta}"
        row.label(text=meta)


class GR2_PG_mesh_item(bpy.types.PropertyGroup):
    mesh_index: IntProperty(name="Mesh Index", default=-1, min=-1)
    object_name: StringProperty(name="Object")
    display_name: StringProperty(name="Name")
    path: StringProperty(name="Path", subtype='FILE_PATH')
    vertex_count: IntProperty(name="Vertices", default=0, min=0)
    polygon_count: IntProperty(name="Polygons", default=0, min=0)
    material_count: IntProperty(name="Materials", default=0, min=0)


class GR2_UL_meshes(bpy.types.UIList):
    """GR2 mesh object list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        row = layout.row(align=True)
        row.label(text=item.display_name or item.object_name, icon='MESH_DATA')
        row.label(text=f"{item.vertex_count}v {item.polygon_count}t")


class GR2_PG_material_item(bpy.types.PropertyGroup):
    material_index: IntProperty(name="Material Index", default=-1, min=-1)
    material_name: StringProperty(name="Material")
    display_name: StringProperty(name="Name")
    object_count: IntProperty(name="Objects", default=0, min=0)
    texture_count: IntProperty(name="Textures", default=0, min=0)


class GR2_UL_materials(bpy.types.UIList):
    """GR2 material list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        row = layout.row(align=True)
        row.label(text=item.display_name or item.material_name, icon='MATERIAL')
        row.label(text=f"{item.object_count} obj {item.texture_count} tex")


class GR2_PG_texture_item(bpy.types.PropertyGroup):
    texture_index: IntProperty(name="Texture Index", default=-1, min=-1)
    image_name: StringProperty(name="Image")
    display_name: StringProperty(name="Name")
    filepath: StringProperty(name="Path", subtype='FILE_PATH')
    material_count: IntProperty(name="Materials", default=0, min=0)
    size_text: StringProperty(name="Size")
    packed: BoolProperty(name="Packed", default=False)


class GR2_UL_textures(bpy.types.UIList):
    """GR2 texture image list UI"""

    def draw_item(self, context, layout, data, item, icon, active_data, active_propname, index, flt_flag=0):
        row = layout.row(align=True)
        row.label(text=item.display_name or item.image_name, icon='IMAGE_DATA')
        meta = item.size_text or ""
        if item.packed:
            meta = f"{meta} packed".strip()
        row.label(text=meta)
