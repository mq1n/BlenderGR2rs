"""Read-only GR2 metadata collection for importer storage and UI display."""

from __future__ import annotations

import json
import os
import struct
from typing import Any

import bpy

from . import gr2_native

_MAGIC_SIZE = 32
_HEADER_OFFSET = _MAGIC_SIZE
_KNOWN_MAGICS = {
    (0xC06CDE29, 0x2B53A4BA, 0xA5B7F525, 0xEEE266F6): ("32-bit", "Little"),
    (0xB595110E, 0x4BB5A56A, 0x502828EB, 0x04B37825): ("32-bit", "Big"),
    (0x5E499BE5, 0x141F636F, 0xA9EB131E, 0xC4EDBE90): ("64-bit", "Little"),
    (0xE3D49531, 0x624FDC20, 0x3AD036CC, 0x89FF82B1): ("64-bit", "Big"),
}
_FILE_METADATA_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_SOURCE_METADATA_CACHE: dict[tuple[str, int, int], dict[str, Any]] = {}
_SUBMODEL_METADATA_CACHE: dict[tuple[str, int, int], list[dict[str, Any]]] = {}


def _cache_key(filepath: str) -> tuple[str, int, int] | None:
    if not filepath:
        return None
    path = os.path.abspath(bpy.path.abspath(filepath))
    try:
        stat = os.stat(path)
    except OSError:
        return None
    return (os.path.normcase(path), int(stat.st_mtime_ns), int(stat.st_size))


def _safe_int(value: Any, default: int = 0) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return default


def _safe_float(value: Any, default: float = 0.0) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _hex(value: Any) -> str:
    if value is None:
        return "Unknown"
    try:
        return f"0x{int(value) & 0xFFFFFFFF:08X}"
    except (TypeError, ValueError):
        return "Unknown"


def _format_version(major: Any, minor: Any = None, build: Any = None) -> str:
    parts = [_safe_int(major)]
    if minor is not None:
        parts.append(_safe_int(minor))
    if build is not None:
        parts.append(_safe_int(build))
    if not any(parts):
        return ""
    return ".".join(str(part) for part in parts)


def _plausible_header(values: tuple[int, ...], file_size: int) -> bool:
    if len(values) < 10:
        return False
    version, total_size, _crc, section_offset, section_count = values[:5]
    if not 1 <= version <= 20:
        return False
    if file_size > 0 and total_size not in (0, file_size):
        if total_size < _MAGIC_SIZE or total_size > max(file_size * 4, file_size + 4096):
            return False
    return 0 < section_offset < 1024 and 0 < section_count < 4096


def _read_header_words(data: bytes, file_size: int) -> tuple[str, tuple[int, ...]]:
    little = struct.unpack_from("<18I", data, _HEADER_OFFSET)
    if _plausible_header(little, file_size):
        return ("<", little)
    big = struct.unpack_from(">18I", data, _HEADER_OFFSET)
    if _plausible_header(big, file_size):
        return (">", big)
    return ("<", little)


def collect_file_metadata(filepath: str) -> dict[str, Any]:
    """Return lightweight disk/header metadata without loading the GR2 natively."""
    key = _cache_key(filepath)
    if key and key in _FILE_METADATA_CACHE:
        return dict(_FILE_METADATA_CACHE[key])

    path = os.path.abspath(bpy.path.abspath(filepath)) if filepath else ""
    metadata: dict[str, Any] = {
        "path": path,
        "exists": bool(path and os.path.exists(path)),
    }
    if not metadata["exists"]:
        return metadata

    file_size = os.path.getsize(path)
    metadata["file_size"] = file_size
    try:
        with open(path, "rb") as handle:
            data = handle.read(128)
    except OSError as exc:
        metadata["error"] = str(exc)
        return metadata

    if len(data) < _HEADER_OFFSET + 72:
        metadata["format"] = "Unknown"
        return metadata

    magic_words_le = struct.unpack_from("<4I", data, 0)
    pointer_bits, endian_label = _KNOWN_MAGICS.get(magic_words_le, ("Unknown", "Unknown"))
    endian, header_words = _read_header_words(data, file_size)
    if endian_label == "Unknown":
        endian_label = "Little" if endian == "<" else "Big"

    magic_header_size, magic_header_format = struct.unpack_from(f"{endian}2I", data, 16)
    (
        version,
        total_size,
        crc,
        section_array_offset,
        section_count,
        root_type_section,
        root_type_offset,
        root_object_section,
        root_object_offset,
        type_tag,
        *rest,
    ) = header_words

    extra_tags = list(rest[:4])
    string_database_crc = rest[4] if version >= 7 and len(rest) > 4 else None
    metadata.update({
        "format": f"GR2 v{version}",
        "version": version,
        "total_size": total_size,
        "crc": crc,
        "crc_hex": _hex(crc),
        "section_array_offset": section_array_offset,
        "section_count": section_count,
        "type_tag": type_tag,
        "type_tag_hex": _hex(type_tag),
        "extra_tags": extra_tags,
        "string_database_crc": string_database_crc,
        "string_database_crc_hex": _hex(string_database_crc) if string_database_crc is not None else "",
        "root_type_section": root_type_section,
        "root_type_offset": root_type_offset,
        "root_object_section": root_object_section,
        "root_object_offset": root_object_offset,
        "magic_header_size": magic_header_size,
        "magic_header_format": magic_header_format,
        "pointer_bits": pointer_bits,
        "endian": endian_label,
    })

    if key:
        _FILE_METADATA_CACHE[key] = dict(metadata)
    return metadata


def collect_source_metadata_from_file(filepath: str) -> dict[str, Any]:
    """Load only FileInfo source/exporter metadata from the native reader."""
    key = _cache_key(filepath)
    if key and key in _SOURCE_METADATA_CACHE:
        return dict(_SOURCE_METADATA_CACHE[key])

    source: dict[str, Any] = {}
    if not filepath or not os.path.exists(bpy.path.abspath(filepath)):
        return source
    gr2_file = None
    try:
        gr2_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(filepath))
        if gr2_file:
            source = collect_source_metadata(gr2_file)
    except Exception as exc:
        source = {"error": str(exc)}
    finally:
        if gr2_file:
            gr2_file.close()

    if key and "error" not in source:
        _SOURCE_METADATA_CACHE[key] = dict(source)
    return source


def collect_source_metadata(gr2_file: gr2_native.Gr2File | None) -> dict[str, Any]:
    if not gr2_file:
        return {}
    try:
        if hasattr(gr2_file, "get_source_metadata"):
            return gr2_file.get_source_metadata()
        return gr2_native.get_file_info_source_metadata(getattr(gr2_file, "_file_info", None))
    except Exception as exc:
        return {"error": str(exc)}


def _mesh_binding_count(mesh_ptr, skeleton_ptr) -> int:
    if not mesh_ptr or not skeleton_ptr:
        return 0
    try:
        mapping = gr2_native.copy_mesh_binding_bone_indices(mesh_ptr, skeleton_ptr, skeleton_ptr)
    except Exception:
        return 0
    return len(mapping) if mapping else 0


def _pointer_value(ptr) -> int:
    try:
        return int(gr2_native._raw_pointer_value(ptr))  # noqa: SLF001 - addon-internal pointer helper
    except Exception:
        return 0


def _mesh_index_for_pointer(gr2_file: gr2_native.Gr2File, mesh_ptr) -> int:
    target = _pointer_value(mesh_ptr)
    if not target:
        return -1

    target_name = gr2_native.get_mesh_name(mesh_ptr)
    target_vertices = gr2_native.get_mesh_vertex_count(mesh_ptr)
    target_indices = gr2_native.get_mesh_index_count(mesh_ptr)
    fallback = -1
    for index in range(_safe_int(gr2_file.mesh_count)):
        file_mesh = gr2_file.get_mesh(index)
        if _pointer_value(file_mesh) == target:
            return index
        if fallback < 0 and target_name and gr2_native.get_mesh_name(file_mesh) == target_name:
            if (
                gr2_native.get_mesh_vertex_count(file_mesh) == target_vertices
                and gr2_native.get_mesh_index_count(file_mesh) == target_indices
            ):
                fallback = index
    return fallback


def _skeleton_index_for_pointer(gr2_file: gr2_native.Gr2File, skeleton_ptr) -> int:
    target = _pointer_value(skeleton_ptr)
    if not target:
        return -1

    target_name = gr2_native.get_skeleton_name(skeleton_ptr)
    target_bones = gr2_native.get_skeleton_bone_count(skeleton_ptr)
    fallback = -1
    for index in range(_safe_int(gr2_file.skeleton_count)):
        file_skeleton = gr2_file.get_skeleton(index)
        if _pointer_value(file_skeleton) == target:
            return index
        if fallback < 0 and target_name and gr2_native.get_skeleton_name(file_skeleton) == target_name:
            if gr2_native.get_skeleton_bone_count(file_skeleton) == target_bones:
                fallback = index
    return fallback


def _lod_range_label(skeleton_ptr) -> str:
    lod_type = gr2_native.get_skeleton_lod_type(skeleton_ptr)
    if lod_type == 0:
        return "No Skeleton LOD"

    lod_range = gr2_native.get_skeleton_lod_error_range(skeleton_ptr)
    if lod_range:
        min_error = 0.0 if abs(lod_range[0]) < 1.0e-6 else lod_range[0]
        max_error = 0.0 if abs(lod_range[1]) < 1.0e-6 else lod_range[1]
        return f"Skeleton LOD Range {min_error:.6f} to {max_error:.6f}"
    return gr2_native.skeleton_lod_label(lod_type)


def collect_submodel_metadata(gr2_file: gr2_native.Gr2File | None, filepath: str = "") -> list[dict[str, Any]]:
    """Collect Granny model records for a first-class Sub-models UI list."""
    if not gr2_file:
        return []

    records: list[dict[str, Any]] = []
    model_count = _safe_int(gr2_file.model_count)
    for model_index in range(model_count):
        model_ptr = gr2_file.get_model(model_index)
        if not model_ptr:
            continue

        model_name = gr2_native.get_model_name(model_ptr) or f"Model_{model_index}"
        skeleton_ptr = gr2_native.get_model_skeleton(model_ptr)
        skeleton_index = _skeleton_index_for_pointer(gr2_file, skeleton_ptr)
        skeleton_name = gr2_native.get_skeleton_name(skeleton_ptr) or (
            f"Skeleton_{skeleton_index}" if skeleton_index >= 0 else ""
        )
        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
        lod_type = gr2_native.get_skeleton_lod_type(skeleton_ptr)
        lod_range = gr2_native.get_skeleton_lod_error_range(skeleton_ptr)
        model_mesh_count = max(0, gr2_native.get_model_mesh_count(model_ptr))

        mesh_indices: list[int] = []
        mesh_names: list[str] = []
        vertices = indices = polygons = material_bindings = tri_groups = mesh_binding_bones = 0
        for mesh_binding_index in range(model_mesh_count):
            mesh_ptr = gr2_native.get_model_mesh(model_ptr, mesh_binding_index)
            if not mesh_ptr:
                continue
            mesh_index = _mesh_index_for_pointer(gr2_file, mesh_ptr)
            mesh_name = gr2_native.get_mesh_name(mesh_ptr) or (
                f"Mesh_{mesh_index}" if mesh_index >= 0 else f"Mesh_{mesh_binding_index}"
            )
            if mesh_index >= 0 and mesh_index not in mesh_indices:
                mesh_indices.append(mesh_index)
            mesh_names.append(mesh_name)

            vertex_count = max(0, gr2_native.get_mesh_vertex_count(mesh_ptr))
            index_count = max(0, gr2_native.get_mesh_index_count(mesh_ptr))
            triangle_count = max(0, gr2_native.get_mesh_triangle_count(mesh_ptr))
            if triangle_count <= 0 and index_count > 0:
                triangle_count = index_count // 3
            vertices += vertex_count
            indices += index_count
            polygons += triangle_count
            material_bindings += max(0, gr2_native.get_mesh_material_count(mesh_ptr))
            tri_groups += max(0, gr2_native.get_mesh_triangle_group_count(mesh_ptr))
            mesh_binding_bones += max(0, _mesh_binding_count(mesh_ptr, skeleton_ptr))

        records.append({
            "model_index": model_index,
            "display_name": model_name,
            "model_name": model_name,
            "mesh_count": model_mesh_count,
            "mesh_indices": mesh_indices,
            "mesh_indices_text": ",".join(str(index) for index in mesh_indices),
            "mesh_names": mesh_names,
            "mesh_names_text": ", ".join(mesh_names),
            "skeleton_index": skeleton_index,
            "skeleton_name": skeleton_name,
            "bone_count": max(0, bone_count),
            "skeleton_lod_type": lod_type,
            "skeleton_lod_label": gr2_native.skeleton_lod_label(lod_type),
            "skeleton_lod_range": _lod_range_label(skeleton_ptr),
            "skeleton_lod_min": float(lod_range[0]) if lod_range else 0.0,
            "skeleton_lod_max": float(lod_range[1]) if lod_range else 0.0,
            "scene_lod": "Scene LOD disabled",
            "vertex_count": vertices,
            "index_count": indices,
            "polygon_count": polygons,
            "material_binding_count": material_bindings,
            "tri_group_count": tri_groups,
            "mesh_binding_bone_count": mesh_binding_bones,
            "path": os.path.abspath(bpy.path.abspath(filepath)) if filepath else "",
        })
    return records


def collect_submodel_metadata_from_file(filepath: str) -> list[dict[str, Any]]:
    key = _cache_key(filepath)
    if key and key in _SUBMODEL_METADATA_CACHE:
        return [dict(record) for record in _SUBMODEL_METADATA_CACHE[key]]

    if not filepath or not os.path.exists(bpy.path.abspath(filepath)):
        return []
    gr2_file = None
    records: list[dict[str, Any]] = []
    try:
        gr2_file = gr2_native.Gr2File.load_from_path(bpy.path.abspath(filepath))
        records = collect_submodel_metadata(gr2_file, filepath)
    except Exception as exc:
        records = [{
            "model_index": 0,
            "display_name": "Sub-model metadata unavailable",
            "model_name": "Sub-model metadata unavailable",
            "mesh_count": 0,
            "mesh_indices": [],
            "mesh_indices_text": "",
            "mesh_names": [],
            "mesh_names_text": "",
            "skeleton_index": -1,
            "skeleton_name": "",
            "bone_count": 0,
            "skeleton_lod_type": -1,
            "skeleton_lod_label": "Unknown Skeleton LOD",
            "skeleton_lod_range": str(exc),
            "scene_lod": "Unknown",
            "vertex_count": 0,
            "index_count": 0,
            "polygon_count": 0,
            "material_binding_count": 0,
            "tri_group_count": 0,
            "mesh_binding_bone_count": 0,
            "path": bpy.path.abspath(filepath),
        }]
    finally:
        if gr2_file:
            gr2_file.close()

    if key and records and "unavailable" not in records[0].get("display_name", "").lower():
        _SUBMODEL_METADATA_CACHE[key] = [dict(record) for record in records]
    return records


def resolve_submodel_mesh_indices(filepath: str, model_index: int) -> list[int]:
    for record in collect_submodel_metadata_from_file(filepath):
        if int(record.get("model_index", -1)) == int(model_index):
            return [int(index) for index in record.get("mesh_indices", [])]
    return []


def collect_native_counters(gr2_file: gr2_native.Gr2File | None) -> dict[str, Any]:
    if not gr2_file:
        return {}

    mesh_count = _safe_int(gr2_file.mesh_count)
    skeleton_count = _safe_int(gr2_file.skeleton_count)
    model_count = _safe_int(gr2_file.model_count)
    counters: dict[str, Any] = {
        "textures": _safe_int(gr2_file.texture_count),
        "materials": _safe_int(gr2_file.material_count),
        "skeletons": skeleton_count,
        "meshes": mesh_count,
        "models": model_count,
        "animations": _safe_int(gr2_file.animation_count),
        "sub_models": model_count,
        "model_mesh_bindings": 0,
        "vertices": 0,
        "indices": 0,
        "polygons": 0,
        "bones": 0,
        "tri_groups": 0,
        "material_bindings": 0,
        "mesh_binding_bones": 0,
        "two_sided": "Unknown",
    }

    skeleton_ptr = gr2_file.get_skeleton(0) if skeleton_count > 0 else None
    for index in range(skeleton_count):
        skel_ptr = gr2_file.get_skeleton(index)
        counters["bones"] += gr2_native.get_skeleton_bone_count(skel_ptr)

    mesh_types = set()
    for index in range(mesh_count):
        mesh_ptr = gr2_file.get_mesh(index)
        vertex_count = gr2_native.get_mesh_vertex_count(mesh_ptr)
        index_count = gr2_native.get_mesh_index_count(mesh_ptr)
        triangle_count = gr2_native.get_mesh_triangle_count(mesh_ptr)
        if triangle_count <= 0 and index_count > 0:
            triangle_count = index_count // 3
        material_bindings = gr2_native.get_mesh_material_count(mesh_ptr)
        tri_groups = gr2_native.get_mesh_triangle_group_count(mesh_ptr)
        binding_count = _mesh_binding_count(mesh_ptr, skeleton_ptr)

        counters["vertices"] += max(0, vertex_count)
        counters["indices"] += max(0, index_count)
        counters["polygons"] += max(0, triangle_count)
        counters["material_bindings"] += max(0, material_bindings)
        counters["tri_groups"] += max(0, tri_groups)
        counters["mesh_binding_bones"] += max(0, binding_count)
        if binding_count > 1:
            mesh_types.add("Skinned")
        elif binding_count == 1:
            mesh_types.add("Rigid")
        elif skeleton_ptr:
            mesh_types.add("Unknown")
        else:
            mesh_types.add("Static")

    for index in range(model_count):
        model_ptr = gr2_file.get_model(index)
        counters["model_mesh_bindings"] += gr2_native.get_model_mesh_count(model_ptr)

    counters["type"] = _infer_type(counters, mesh_types)
    return counters


def _infer_type(counters: dict[str, Any], mesh_types: set[str] | None = None) -> str:
    mesh_types = mesh_types or set()
    if counters.get("animations", 0) and not counters.get("meshes", 0):
        return "Animation"
    if "Skinned" in mesh_types or counters.get("mesh_binding_bones", 0) > counters.get("meshes", 0):
        return "Skinned model"
    if "Rigid" in mesh_types:
        return "Rigid model"
    if counters.get("meshes", 0):
        return "Static model"
    return "GR2 file"


def collect_import_metadata(
    gr2_file: gr2_native.Gr2File | None,
    filepath: str,
    import_scale: float,
    rotate_x: float,
) -> dict[str, Any]:
    source = collect_source_metadata(gr2_file)
    counters = collect_native_counters(gr2_file)
    file_metadata = collect_file_metadata(filepath)
    submodels = collect_submodel_metadata(gr2_file, filepath)
    return {
        "path": file_metadata.get("path", bpy.path.abspath(filepath)),
        "import_scale": float(import_scale),
        "rotate_x": float(rotate_x),
        "file": file_metadata,
        "source": source,
        "counters": counters,
        "submodels": submodels,
    }


def metadata_json(metadata: dict[str, Any]) -> str:
    return json.dumps(metadata, ensure_ascii=False, sort_keys=True)


def read_metadata_json(value: Any) -> dict[str, Any]:
    if not value:
        return {}
    if isinstance(value, dict):
        return dict(value)
    try:
        parsed = json.loads(str(value))
    except (TypeError, ValueError):
        return {}
    return parsed if isinstance(parsed, dict) else {}


def _same_path(left: str, right: str) -> bool:
    if not left or not right:
        return False
    try:
        left_abs = os.path.abspath(bpy.path.abspath(left))
        right_abs = os.path.abspath(bpy.path.abspath(right))
        return os.path.normcase(left_abs) == os.path.normcase(right_abs)
    except Exception:
        return False


def _mesh_objects_for_armature(context: bpy.types.Context, armature: bpy.types.Object) -> list[bpy.types.Object]:
    source_path = armature.get("gr2_source_path", "")
    objects = list(getattr(context.scene, "objects", [])) if context and context.scene else list(bpy.data.objects)
    result = []
    for obj in objects:
        if obj.type != 'MESH':
            continue
        if obj.get("gr2_attachment_root", "") or obj.get("gr2_attachment_target", ""):
            continue
        obj_path = obj.get("gr2_source_path", "")
        if source_path and obj_path and not _same_path(source_path, obj_path):
            continue
        has_armature_modifier = any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
        if obj.parent == armature or has_armature_modifier or _same_path(source_path, obj_path):
            result.append(obj)
    return result


def _image_users_for_material(material: bpy.types.Material) -> set[bpy.types.Image]:
    images = set()
    if not material or not material.use_nodes or not material.node_tree:
        return images
    for node in material.node_tree.nodes:
        image = getattr(node, "image", None)
        if image:
            images.add(image)
    return images


def collect_live_counters(context: bpy.types.Context, armature: bpy.types.Object) -> dict[str, Any]:
    meshes = _mesh_objects_for_armature(context, armature)
    materials = {slot.material for obj in meshes for slot in obj.material_slots if slot.material}
    images = set()
    for material in materials:
        images.update(_image_users_for_material(material))

    vertices = sum(len(obj.data.vertices) for obj in meshes if obj.data)
    polygons = sum(len(obj.data.polygons) for obj in meshes if obj.data)
    indices = sum(len(obj.data.polygons) * 3 for obj in meshes if obj.data)
    tri_groups = sum(_safe_int(obj.get("gr2_triangle_group_count", 0)) for obj in meshes)
    material_bindings = sum(_safe_int(obj.get("gr2_material_binding_count", len(obj.material_slots))) for obj in meshes)
    mesh_binding_bones = sum(_safe_int(obj.get("gr2_mesh_binding_bone_count", 0)) for obj in meshes)
    counters = {
        "textures": len(images),
        "materials": len(materials),
        "skeletons": 1 if armature and armature.type == 'ARMATURE' else 0,
        "meshes": len(meshes),
        "models": 1 if armature else 0,
        "sub_models": len(meshes),
        "animations": 0,
        "vertices": vertices,
        "indices": indices,
        "polygons": polygons,
        "bones": len(armature.data.bones) if armature and armature.type == 'ARMATURE' else 0,
        "tri_groups": tri_groups,
        "material_bindings": material_bindings,
        "mesh_binding_bones": mesh_binding_bones,
        "two_sided": "Unknown",
    }
    counters["type"] = _infer_type(counters)
    return counters


def merge_counter_fallback(primary: dict[str, Any], fallback: dict[str, Any]) -> dict[str, Any]:
    merged = dict(primary or {})
    for key, value in (fallback or {}).items():
        if key not in merged or merged[key] in ("", None, 0, "Unknown"):
            merged[key] = value
    return merged


def metadata_from_armature(context: bpy.types.Context, armature: bpy.types.Object) -> dict[str, Any]:
    if not armature:
        return {}
    metadata = read_metadata_json(armature.get("gr2_metadata_json", ""))
    source_path = armature.get("gr2_source_path", "") or metadata.get("path", "")
    metadata.setdefault("path", source_path)
    metadata["file"] = {**collect_file_metadata(source_path), **metadata.get("file", {})}

    source = dict(metadata.get("source", {}))
    if not source:
        source = collect_source_metadata_from_file(source_path)
    metadata["source"] = source

    live_counters = collect_live_counters(context, armature)
    metadata["counters"] = merge_counter_fallback(metadata.get("counters", {}), live_counters)
    if not metadata["counters"].get("type"):
        metadata["counters"]["type"] = _infer_type(metadata["counters"])
    if not metadata.get("submodels"):
        metadata["submodels"] = collect_submodel_metadata_from_file(source_path)
    return metadata


def counter_value(counters: dict[str, Any], key: str) -> str:
    value = counters.get(key, 0)
    if isinstance(value, float):
        return f"{value:.3g}"
    if value in ("", None):
        return "0"
    return str(value)


def source_tool_label(source: dict[str, Any]) -> str:
    art = source.get("art_tool", {}) if source else {}
    name = art.get("name", "")
    version = _format_version(art.get("major"), art.get("minor"))
    if name and version:
        return f"{name} {version}"
    return name or "Unknown"


def exporter_label(source: dict[str, Any]) -> str:
    exporter = source.get("exporter", {}) if source else {}
    name = exporter.get("name", "")
    version = _format_version(exporter.get("major"), exporter.get("minor"), exporter.get("build"))
    if name and version and version not in name:
        return f"{name} ({version})"
    return name or "Unknown"


def units_label(source: dict[str, Any], import_scale: Any = None) -> str:
    art = source.get("art_tool", {}) if source else {}
    units_per_meter = _safe_float(art.get("units_per_meter"), 0.0)
    meter_per_unit = (1.0 / units_per_meter) if units_per_meter else 0.0
    parts = []
    if units_per_meter:
        parts.append(f"{units_per_meter:g} units/m")
        parts.append(f"{meter_per_unit:g} m/unit")
    if import_scale is not None:
        parts.append(f"import x{_safe_float(import_scale, 1.0):g}")
    return " | ".join(parts) if parts else "Unknown"
