"""Shared GR2 mesh, material, and texture baseline snapshots.

The importer stamps these baselines when it creates Blender datablocks. The
addon reset path uses them to restore GR2-managed mesh/material/texture state
without reparsing source files or touching unrelated Blender assets.
"""

from __future__ import annotations

import json
import uuid
from typing import List

import bpy

__all__ = [
    "_material_texture_images",
    "snapshot_gr2_image_baseline",
    "snapshot_gr2_material_baseline",
    "snapshot_gr2_mesh_baseline",
    "snapshot_gr2_asset_baselines",
]

def _ensure_gr2_asset_uuid(id_data) -> str:
    """Give a Blender ID a stable GR2 asset key that survives renames."""
    if not id_data:
        return ""
    asset_uuid = str(id_data.get("gr2_asset_uuid", "") or "")
    if not asset_uuid:
        asset_uuid = uuid.uuid4().hex
        id_data["gr2_asset_uuid"] = asset_uuid
    return asset_uuid

def _json_vector(values, size: int, default):
    if values is None:
        return list(default)
    try:
        return [float(values[index]) for index in range(size)]
    except Exception:
        return list(default)

def _material_texture_images(material) -> List[bpy.types.Image]:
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

def snapshot_gr2_image_baseline(image) -> None:
    """Persist the original texture settings managed by the GR2 panel."""
    if not image or image.get("gr2_asset_kind", "") == "MATERIAL_BACKUP":
        return
    if image.get("gr2_image_baseline", ""):
        return

    asset_uuid = _ensure_gr2_asset_uuid(image)
    image["gr2_asset_kind"] = "IMAGE"
    baseline = {
        "uuid": asset_uuid,
        "name": image.name,
        "filepath": getattr(image, "filepath", ""),
        "filepath_raw": getattr(image, "filepath_raw", ""),
        "alpha_mode": getattr(image, "alpha_mode", ""),
        "colorspace": getattr(getattr(image, "colorspace_settings", None), "name", ""),
        "source": getattr(image, "source", ""),
        "use_fake_user": bool(getattr(image, "use_fake_user", False)),
    }
    image["gr2_image_baseline"] = json.dumps(baseline, sort_keys=True)

def snapshot_gr2_material_baseline(material) -> None:
    """Persist a restorable copy of the original GR2 material datablock."""
    if not material or material.get("gr2_asset_kind", "") == "MATERIAL_BACKUP":
        return

    existing = material.get("gr2_material_baseline", "")
    if existing:
        try:
            backup_name = json.loads(existing).get("backup_name", "")
        except Exception:
            backup_name = ""
        if backup_name and bpy.data.materials.get(backup_name):
            return

    asset_uuid = _ensure_gr2_asset_uuid(material)
    backup = material.copy()
    backup.name = f"__GR2Baseline_Material_{asset_uuid[:12]}"
    backup.use_fake_user = True
    backup["gr2_asset_kind"] = "MATERIAL_BACKUP"
    backup["gr2_asset_uuid"] = asset_uuid
    backup["gr2_material_backup_for_uuid"] = asset_uuid

    material["gr2_asset_kind"] = "MATERIAL"
    material["gr2_material_backup_name"] = backup.name
    baseline = {
        "uuid": asset_uuid,
        "name": material.name,
        "backup_name": backup.name,
        "diffuse_color": _json_vector(material.diffuse_color, 4, (0.8, 0.8, 0.8, 1.0)),
        "blend_method": getattr(material, "blend_method", ""),
        "surface_render_method": getattr(material, "surface_render_method", ""),
        "show_transparent_back": bool(getattr(material, "show_transparent_back", False)),
        "use_nodes": bool(material.use_nodes),
        "use_fake_user": bool(getattr(material, "use_fake_user", False)),
    }
    material["gr2_material_baseline"] = json.dumps(baseline, sort_keys=True)

    for image in _material_texture_images(material):
        snapshot_gr2_image_baseline(image)

def snapshot_gr2_mesh_baseline(obj) -> None:
    """Persist original mesh object settings managed by the GR2 panel."""
    if not obj or obj.type != 'MESH':
        return
    if obj.get("gr2_mesh_baseline", ""):
        return

    asset_uuid = _ensure_gr2_asset_uuid(obj)
    obj["gr2_asset_kind"] = "MESH"

    material_slots = []
    for slot in obj.material_slots:
        material = slot.material
        if material:
            snapshot_gr2_material_baseline(material)
        material_slots.append({
            "material_uuid": _ensure_gr2_asset_uuid(material) if material else "",
            "material_name": material.name if material else "",
        })

    polygon_material_indices = [
        int(poly.material_index)
        for poly in obj.data.polygons
    ] if obj.data else []
    smooth_shading = (
        all(bool(poly.use_smooth) for poly in obj.data.polygons)
        if obj.data and obj.data.polygons else True
    )
    baseline = {
        "version": 3,
        "uuid": asset_uuid,
        "name": obj.name,
        "data_name": obj.data.name if obj.data else "",
        "hide_viewport": False,
        "hide_render": False,
        "display_type": "TEXTURED",
        "smooth_shading": smooth_shading,
        "active_material_index": int(obj.active_material_index),
        "material_slots": material_slots,
        "polygon_material_indices": polygon_material_indices,
    }
    obj["gr2_mesh_baseline"] = json.dumps(baseline, sort_keys=True)

def snapshot_gr2_asset_baselines(objects) -> None:
    """Snapshot all mesh/material/texture settings for newly imported GR2 objects."""
    for obj in objects or []:
        if obj and obj.type == 'MESH':
            snapshot_gr2_mesh_baseline(obj)
