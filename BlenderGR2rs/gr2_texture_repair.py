"""Embedded texture repair helpers for already-imported GR2 scenes."""

from __future__ import annotations

import os
from typing import Any

import bpy

from . import gr2_customization, gr2_native
from .gr2_asset_baselines import snapshot_gr2_material_baseline
from .gr2_importer_materials import Gr2MaterialImportMixin
__all__ = ["repair_gr2_material_textures"]



class _TextureRepairLoader(Gr2MaterialImportMixin):
    """Small adapter that reuses importer material/texture resolution logic."""

    def __init__(self) -> None:
        self.texture_cache: dict[str, bpy.types.Image] = {}


def _strip_blender_suffix(name: str) -> str:
    """Return ``Foo`` for Blender duplicate names like ``Foo.001``."""
    if len(name) > 4 and name[-4] == "." and name[-3:].isdigit():
        return name[:-4]
    return name


def _image_lookup_names(name: str) -> list[str]:
    if not name:
        return []
    base_name = name.replace("\\", "/").split("/")[-1]
    stem = base_name.rsplit(".", 1)[0] if "." in base_name else base_name
    return [name, base_name, base_name.lower(), stem, stem.lower()]


def _existing_image(name: str) -> bpy.types.Image | None:
    for candidate in _image_lookup_names(name):
        image = bpy.data.images.get(candidate)
        if image:
            return image
    return None


def _material_has_image(material: bpy.types.Material) -> bool:
    if not material or not material.node_tree:
        return False
    return any(getattr(node, "image", None) for node in material.node_tree.nodes)


def _material_lookup_names(name: str) -> list[str]:
    base = _strip_blender_suffix(name or "")
    names = [name, base, base.lower()]
    if ":" in base:
        names.append(base.split(":")[-1])
    return [candidate for candidate in names if candidate]


def _load_texture_cache(
    loader: _TextureRepairLoader,
    gr2_file: gr2_native.Gr2File,
    filepath: str,
) -> tuple[dict[str, bpy.types.Image], int, list[str]]:
    cache: dict[str, bpy.types.Image] = {}
    created_count = 0
    errors: list[str] = []
    gr2_dir = os.path.dirname(filepath)

    for tex_idx in range(gr2_file.texture_count):
        try:
            tex_ptr = gr2_file.get_texture(tex_idx)
            if not tex_ptr:
                continue
            tex_name = gr2_native.get_texture_name(tex_ptr) or f"Texture_{tex_idx}"
            width, height = gr2_native.get_texture_dimensions(tex_ptr)
            image = _existing_image(tex_name)
            if image:
                loader._refresh_embedded_texture_image(image, tex_ptr, tex_name, width, height)
                loader._make_image_all_zero_alpha_opaque(image)
                loader._cache_texture(cache, tex_name, image)
                continue

            image = loader._load_external_texture(gr2_dir, tex_name)
            if image is None:
                image = loader._load_embedded_texture(tex_ptr, tex_name, width, height)
            if image:
                created_count += 1
                loader._cache_texture(cache, tex_name, image)
        except Exception as exc:  # pylint: disable=broad-exception-caught
            errors.append(f"texture {tex_idx}: {exc}")

    return cache, created_count, errors


def _material_pointer_lookup(gr2_file: gr2_native.Gr2File) -> dict[str, Any]:
    lookup: dict[str, Any] = {}
    for mat_idx in range(gr2_file.material_count):
        mat_ptr = gr2_file.get_material(mat_idx)
        if not mat_ptr:
            continue
        mat_name = gr2_native.get_material_name(mat_ptr) or f"Material_{mat_idx}"
        for candidate in _material_lookup_names(mat_name):
            lookup.setdefault(candidate, mat_ptr)
    return lookup


def repair_gr2_material_textures(context, armature) -> dict[str, object]:
    """Decode and attach missing embedded textures for an imported GR2 armature.

    This is intentionally separate from normal import. It gives old scenes and
    imports made before native embedded decoding a deterministic recovery path.
    """
    if not armature or armature.type != "ARMATURE":
        return {"status": "skipped", "reason": "No target armature"}

    filepath = armature.get("gr2_source_path", "")
    if not filepath:
        return {"status": "skipped", "reason": "Armature has no gr2_source_path"}
    filepath = bpy.path.abspath(filepath)
    if not os.path.exists(filepath):
        return {"status": "skipped", "reason": f"GR2 source file not found: {filepath}"}

    if not gr2_native.is_available():
        gr2_native.initialize()

    gr2_file = gr2_native.Gr2File.load_from_path(filepath)
    if gr2_file is None:
        return {"status": "error", "reason": f"Failed to load GR2 file: {filepath}"}

    try:
        loader = _TextureRepairLoader()
        texture_cache, created_count, errors = _load_texture_cache(loader, gr2_file, filepath)
        loader.texture_cache = texture_cache
        material_lookup = _material_pointer_lookup(gr2_file)

        assigned_count = 0
        skipped_count = 0
        scanned_count = 0
        for obj in context.scene.objects:
            if obj.type != "MESH":
                continue
            targets_armature = (
                obj.parent == armature
                or any(mod.type == "ARMATURE" and mod.object == armature for mod in obj.modifiers)
            )
            obj_source = obj.get("gr2_source_path", "")
            if obj_source:
                try:
                    obj_source = bpy.path.abspath(obj_source)
                except Exception:
                    pass
            if not targets_armature and obj_source != filepath:
                continue

            for slot in obj.material_slots:
                material = slot.material
                if not material:
                    continue
                scanned_count += 1
                source_fingerprint = material.get(
                    gr2_customization.MATERIAL_STATE_FINGERPRINT_PROPERTY,
                    "",
                )
                source_state_unchanged = (
                    isinstance(source_fingerprint, str)
                    and bool(source_fingerprint)
                    and source_fingerprint
                    == gr2_customization.material_state_fingerprint(material)
                )
                principled = None
                if material.node_tree:
                    principled = next(
                        (node for node in material.node_tree.nodes if node.type == 'BSDF_PRINCIPLED'),
                        None,
                    )
                loader._configure_gr2_material_preview(material, principled)
                if _material_has_image(material):
                    skipped_count += 1
                    if source_state_unchanged:
                        gr2_customization.refresh_material_state_fingerprint(
                            material
                        )
                    continue

                mat_ptr = None
                for candidate in _material_lookup_names(material.name):
                    mat_ptr = material_lookup.get(candidate)
                    if mat_ptr:
                        break

                before = _material_has_image(material)
                loader._setup_material_textures(
                    material,
                    mat_ptr,
                    _strip_blender_suffix(material.name),
                    texture_cache,
                    force_diffuse_color=False,
                )
                if not before and _material_has_image(material):
                    assigned_count += 1
                    snapshot_gr2_material_baseline(material)
                if source_state_unchanged:
                    gr2_customization.refresh_material_state_fingerprint(
                        material
                    )

        return {
            "status": "ok",
            "path": filepath,
            "textures_in_file": int(gr2_file.texture_count),
            "textures_available": len({image.name for image in texture_cache.values()}),
            "textures_created": created_count,
            "materials_scanned": scanned_count,
            "materials_assigned": assigned_count,
            "materials_skipped": skipped_count,
            "errors": errors[:10],
        }
    finally:
        gr2_file.close()
