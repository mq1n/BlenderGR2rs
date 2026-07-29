# gr2_importer.py - GR2 file import functionality for Blender
# Converts GR2 data structures to Blender objects

import bpy
import hashlib
import math
from mathutils import Vector
from typing import Callable, Optional, List, Dict, Set, Tuple
from pathlib import Path

from . import gr2_metadata
from . import gr2_native
from . import gr2_customization
from .gr2_animation_playlist import (
    _armature_playlist as _armature_playlist,
    apply_gr2_animation as apply_gr2_animation,
    step_gr2_animation as step_gr2_animation,
)
from .gr2_importer_animations import Gr2AnimationImportMixin
from .gr2_importer_materials import Gr2MaterialImportMixin
from .gr2_importer_meshes import Gr2MeshImportMixin
from .gr2_importer_skeletons import Gr2SkeletonImportMixin
from .gr2_importer_transforms import Gr2ImportTransformMixin

__all__ = [
    "DEFAULT_OBJECT_ROTATION_X_DEGREES",
    "DEFAULT_OBJECT_ROTATION_X_RADIANS",
    "DEFAULT_PLACEMENT_ROTATION",
    "import_gr2",
    "import_gr2_submodel",
    "import_gr2_mesh_to_root",
    "import_gr2_material_to_root",
    "import_gr2_animation",
    "import_gr2_animations",
    "import_gr2_attachment",
    "Gr2Importer",
]


DEFAULT_OBJECT_ROTATION_X_DEGREES = -90.0
DEFAULT_OBJECT_ROTATION_X_RADIANS = math.radians(DEFAULT_OBJECT_ROTATION_X_DEGREES)
DEFAULT_PLACEMENT_ROTATION = (DEFAULT_OBJECT_ROTATION_X_RADIANS, 0.0, 0.0)

def _source_content_identity(filepath: str) -> str:
    digest = hashlib.sha256()
    try:
        with open(filepath, "rb") as source:
            for chunk in iter(lambda: source.read(1024 * 1024), b""):
                digest.update(chunk)
    except OSError:
        digest.update(str(Path(filepath).resolve()).encode("utf-8"))
    return digest.hexdigest()


def _load_customization_projection(
    source: object,
    filepath: str,
    *,
    source_identity: str = "",
) -> gr2_customization.CustomizationPayload:
    projection, error = gr2_native.load_customization_metadata(
        source,
        max_json_bytes=gr2_customization.MAX_TOTAL_METADATA_BYTES,
    )
    if projection is None:
        raise gr2_customization.CustomizationError(
            "file.customization",
            error or f"native customization projection failed for '{filepath}'",
        )
    return gr2_customization.prepare_customization_projection(
        projection,
        source_identity=source_identity or _source_content_identity(filepath),
    )

















def _cancelled_import(
    message: str,
    error_callback: Optional[Callable[[str], None]],
) -> set:
    print(f"BlenderGR2rs: ERROR - {message}")
    if error_callback is not None:
        error_callback(message)
    return {'CANCELLED'}


def import_gr2(
    context: bpy.types.Context,
    filepath: str,
    import_scale: float = 0.1,
    import_meshes: bool = True,
    import_skeletons: bool = True,
    import_animations: bool = True,
    embedded_exact_mesh_cache: bool = False,
    import_materials: bool = True,
    flip_uv_v: bool = True,
    rotate_x: float = 0.0,  # Changed default - most GR2 files are already Z-up compatible
    placement_location: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    placement_rotation: Tuple[float, float, float] = DEFAULT_PLACEMENT_ROTATION,
    placement_scale: Tuple[float, float, float] = (1.0, 1.0, 1.0),
    apply_model_initial_placement: bool = False,
    defer_placement: bool = False,
    only_mesh_indices: Optional[List[int]] = None,
    only_skeleton_indices: Optional[List[int]] = None,
    only_material_indices: Optional[List[int]] = None,
    selected_model_index: int = -1,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Main import function for GR2 files"""
    
    print(f"BlenderGR2rs: Importing {filepath}")
    
    # Ensure native library is initialized
    if not gr2_native.is_available():
        gr2_native.initialize()
    
    if not gr2_native.is_available():
        print("BlenderGR2rs: ERROR - Native library not available")
        if error_callback is not None:
            error_callback("Native GR2 library is not available")
        return {'CANCELLED'}
    
    # Create importer instance
    importer = Gr2Importer(
        context=context,
        filepath=filepath,
        import_scale=import_scale,
        import_meshes=import_meshes,
        import_skeletons=import_skeletons,
        import_animations=import_animations,
        embedded_exact_mesh_cache=embedded_exact_mesh_cache,
        import_materials=import_materials,
        flip_uv_v=flip_uv_v,
        rotate_x=rotate_x,
        placement_location=placement_location,
        placement_rotation=placement_rotation,
        placement_scale=placement_scale,
        apply_model_initial_placement=apply_model_initial_placement,
        defer_placement=defer_placement,
        only_mesh_indices=only_mesh_indices,
        only_skeleton_indices=only_skeleton_indices,
        only_material_indices=only_material_indices,
        selected_model_index=selected_model_index,
        error_callback=error_callback,
    )
    
    try:
        result = importer.execute()
        return result
    except Exception as e:
        print(f"BlenderGR2rs: Import error: {e}")
        if error_callback is not None:
            error_callback(str(e))
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


def import_gr2_submodel(
    context: bpy.types.Context,
    filepath: str,
    model_index: int,
    import_scale: float = 0.1,
    rotate_x: float = 0.0,
    import_materials: bool = True,
    flip_uv_v: bool = True,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import one Granny model record by limiting import to its mesh bindings."""
    if not gr2_native.is_available():
        gr2_native.initialize()

    if not gr2_native.is_available():
        return _cancelled_import(
            "Native GR2 library is not available",
            error_callback,
        )

    submodels = gr2_metadata.collect_submodel_metadata_from_file(filepath)
    selected = next(
        (record for record in submodels if int(record.get("model_index", -1)) == int(model_index)),
        None,
    )
    if not selected:
        return _cancelled_import(
            f"Sub-model index {model_index} was not found: {filepath}",
            error_callback,
        )

    mesh_indices = [int(index) for index in selected.get("mesh_indices", [])]
    skeleton_indices = []
    try:
        skeleton_index = int(selected.get("skeleton_index", -1))
    except (TypeError, ValueError):
        skeleton_index = -1
    if skeleton_index >= 0:
        skeleton_indices.append(skeleton_index)

    if not mesh_indices and skeleton_index < 0:
        return _cancelled_import(
            f"Sub-model {selected.get('model_name', model_index)!r} "
            "has no meshes or skeleton",
            error_callback,
        )

    return import_gr2(
        context=context,
        filepath=filepath,
        import_scale=import_scale,
        import_meshes=bool(mesh_indices),
        import_skeletons=bool(skeleton_indices),
        import_animations=False,
        import_materials=import_materials,
        flip_uv_v=flip_uv_v,
        rotate_x=rotate_x,
        only_mesh_indices=mesh_indices,
        only_skeleton_indices=skeleton_indices,
        selected_model_index=int(model_index),
        error_callback=error_callback,
    )


def _root_import_settings(
    armature: Optional[bpy.types.Object],
    import_scale: Optional[float],
    rotate_x: Optional[float],
) -> Tuple[float, float]:
    resolved_scale = import_scale
    if resolved_scale is None:
        resolved_scale = float(armature.get("gr2_import_scale", 0.1)) if armature else 0.1

    resolved_rotate_x = rotate_x
    if resolved_rotate_x is None:
        resolved_rotate_x = float(armature.get("gr2_rotate_x", 0.0)) if armature else 0.0

    return float(resolved_scale), float(resolved_rotate_x)


def import_gr2_mesh_to_root(
    context: bpy.types.Context,
    filepath: str,
    mesh_index: int,
    armature: Optional[bpy.types.Object],
    model_index: int = -1,
    import_scale: Optional[float] = None,
    rotate_x: Optional[float] = None,
    import_materials: bool = True,
    flip_uv_v: bool = True,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import one source mesh and bind it to the existing root armature when possible."""
    if armature is None or armature.type != 'ARMATURE':
        return _cancelled_import(
            "Select a root armature before importing a mesh asset",
            error_callback,
        )

    if not gr2_native.is_available():
        gr2_native.initialize()

    if not gr2_native.is_available():
        return _cancelled_import(
            "Native GR2 library is not available",
            error_callback,
        )

    resolved_scale, resolved_rotate_x = _root_import_settings(armature, import_scale, rotate_x)
    importer = Gr2Importer(
        context=context,
        filepath=filepath,
        import_scale=resolved_scale,
        import_meshes=True,
        import_skeletons=False,
        import_animations=False,
        import_materials=import_materials,
        flip_uv_v=flip_uv_v,
        rotate_x=resolved_rotate_x,
        only_mesh_indices=[int(mesh_index)],
        selected_model_index=int(model_index),
        defer_placement=True,
        error_callback=error_callback,
    )

    result = importer.execute()
    if 'FINISHED' not in result:
        return result

    mesh_obj = importer.meshes.get(int(mesh_index))
    if mesh_obj is None:
        return _cancelled_import(
            f"Mesh index {mesh_index} was not imported from {filepath}",
            error_callback,
        )

    model_record = None
    if int(model_index) >= 0:
        model_record = importer._model_record_for_index(int(model_index))
    if model_record is None:
        model_record = importer._model_record_for_mesh(int(mesh_index))

    skeleton_index = int(armature.get("gr2_skeleton_index", 0) or 0)
    if model_record:
        skeleton_index = int(model_record.get("skeleton_index", skeleton_index))
        mesh_obj["gr2_model_index"] = int(model_record.get("model_index", -1))
        mesh_obj["gr2_model_name"] = str(model_record.get("model_name", ""))
        mesh_obj["gr2_skeleton_index"] = int(skeleton_index)
    elif int(model_index) >= 0:
        mesh_obj["gr2_model_index"] = int(model_index)

    skeleton_ptr = None
    mesh_ptr = None
    try:
        if importer.gr2_file:
            if 0 <= skeleton_index < importer.gr2_file.skeleton_count:
                skeleton_ptr = importer.gr2_file.get_skeleton(skeleton_index)
            if 0 <= int(mesh_index) < importer.gr2_file.mesh_count:
                mesh_ptr = importer.gr2_file.get_mesh(int(mesh_index))
    except Exception:
        skeleton_ptr = None
        mesh_ptr = None

    bound = False
    if mesh_ptr and skeleton_ptr:
        try:
            bound = importer._bind_mesh_to_armature(mesh_obj, armature, mesh_ptr, skeleton_ptr)
        except Exception as exc:
            print(f"BlenderGR2rs: Mesh root bind failed for '{mesh_obj.name}': {exc}")

    if not bound:
        mesh_obj.parent = armature
        mesh_obj["gr2_mesh_type"] = str(mesh_obj.get("gr2_mesh_type", "UNBOUND"))

    mesh_obj["gr2_root_imported_asset"] = True
    mesh_obj["gr2_root_armature"] = armature.name
    importer._store_mesh_state_fingerprints()
    return {'FINISHED'}


def import_gr2_material_to_root(
    context: bpy.types.Context,
    filepath: str,
    material_index: int,
    armature: Optional[bpy.types.Object],
    import_scale: Optional[float] = None,
    rotate_x: Optional[float] = None,
    flip_uv_v: bool = True,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import one file-level material so it becomes available in the root asset list."""
    if armature is None or armature.type != 'ARMATURE':
        return _cancelled_import(
            "Select a root armature before importing a material asset",
            error_callback,
        )

    if not gr2_native.is_available():
        gr2_native.initialize()

    if not gr2_native.is_available():
        return _cancelled_import(
            "Native GR2 library is not available",
            error_callback,
        )

    resolved_scale, resolved_rotate_x = _root_import_settings(armature, import_scale, rotate_x)
    importer = Gr2Importer(
        context=context,
        filepath=filepath,
        import_scale=resolved_scale,
        import_meshes=False,
        import_skeletons=False,
        import_animations=False,
        import_materials=True,
        flip_uv_v=flip_uv_v,
        rotate_x=resolved_rotate_x,
        only_material_indices=[int(material_index)],
        error_callback=error_callback,
    )

    result = importer.execute()
    if 'FINISHED' not in result:
        return result

    material = importer.materials.get(int(material_index))
    if material is None:
        return _cancelled_import(
            f"Material index {material_index} was not imported from {filepath}",
            error_callback,
        )

    if importer.collection is not None:
        gr2_customization.transfer_file_payload(
            importer.collection,
            material,
        )
    material["gr2_root_imported_asset"] = True
    material["gr2_root_imported_material"] = True
    material["gr2_source_material_index"] = int(material_index)
    material["gr2_root_armature"] = armature.name
    if importer.collection and not importer.collection.objects and not importer.collection.children:
        try:
            bpy.data.collections.remove(importer.collection)
        except Exception:
            pass
    return {'FINISHED'}


def import_gr2_animation(
    context: bpy.types.Context,
    filepath: str,
    armature: Optional[bpy.types.Object] = None,
    model_path: str = "",
    import_scale: Optional[float] = None,
    rotate_x: Optional[float] = None,
    exact_mesh_cache: bool = False,
    direct_pose_bake: bool = False,
    max_fps: Optional[int] = None,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import an external GR2 animation and bind it to an existing armature."""

    print(f"BlenderGR2rs: Importing animation {filepath}")

    if not gr2_native.is_available():
        gr2_native.initialize()

    if not gr2_native.is_available():
        return _cancelled_import(
            "Native GR2 library is not available",
            error_callback,
        )

    if armature is None:
        active = context.view_layer.objects.active
        if active and active.type == 'ARMATURE':
            armature = active
        else:
            armature = next((obj for obj in context.selected_objects if obj.type == 'ARMATURE'), None)

    if armature is None or armature.type != 'ARMATURE':
        return _cancelled_import(
            "Select a target armature before importing animation",
            error_callback,
        )

    resolved_model_path = model_path or armature.get("gr2_source_path", "")
    if not resolved_model_path:
        return _cancelled_import(
            "Target armature has no gr2_source_path; provide a model GR2 path",
            error_callback,
        )

    resolved_scale = import_scale
    if resolved_scale is None:
        resolved_scale = float(armature.get("gr2_import_scale", 0.1))

    resolved_rotate_x = rotate_x
    if resolved_rotate_x is None:
        resolved_rotate_x = float(armature.get("gr2_rotate_x", 0.0))

    importer = Gr2Importer(
        context=context,
        filepath=resolved_model_path,
        import_scale=resolved_scale,
        import_meshes=False,
        import_skeletons=False,
        import_animations=False,
        import_materials=False,
        rotate_x=resolved_rotate_x,
        error_callback=error_callback,
    )

    existing_action_ids = {
        id(action)
        for action in (
            getattr(getattr(context, "blend_data", None), "actions", ())
            or ()
        )
    }

    try:
        prepared_customizations = {}

        def prepare_animation(
            animation_path: str,
            animation_file: object,
        ) -> None:
            prepared_customizations[animation_path] = (
                _load_customization_projection(
                    animation_file,
                    animation_path,
                )
            )

        result = importer.import_animation_file(
            filepath,
            armature,
            resolved_model_path,
            exact_mesh_cache=exact_mesh_cache,
            direct_pose_bake=direct_pose_bake,
            max_fps=max_fps,
            customization_callback=prepare_animation,
        )
        imported_actions = [
            action
            for action in (
                getattr(getattr(context, "blend_data", None), "actions", ())
                or ()
            )
            if id(action) not in existing_action_ids
        ]
        if (
            'FINISHED' in result
            and prepared_customizations.get(filepath) is not None
        ):
            gr2_customization.attach_animation_customization(
                context,
                filepath,
                prepared_customizations[filepath],
                actions=imported_actions,
            )
        return result
    except Exception as e:
        print(f"BlenderGR2rs: Animation import error: {e}")
        if error_callback is not None:
            error_callback(str(e))
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}


def import_gr2_animations(
    context: bpy.types.Context,
    filepaths: List[str],
    armature: Optional[bpy.types.Object] = None,
    model_path: str = "",
    import_scale: Optional[float] = None,
    rotate_x: Optional[float] = None,
    exact_mesh_cache: bool = False,
    direct_pose_bake: bool = False,
    max_fps: Optional[int] = None,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import multiple GR2 animation files into the target armature playlist."""
    if armature is None:
        active = context.view_layer.objects.active
        if active and active.type == 'ARMATURE':
            armature = active
        else:
            armature = next((obj for obj in context.selected_objects if obj.type == 'ARMATURE'), None)

    if armature is None or armature.type != 'ARMATURE':
        return _cancelled_import(
            "Select a target armature before importing animations",
            error_callback,
        )

    resolved_model_path = model_path or armature.get("gr2_source_path", "")
    if not resolved_model_path:
        return _cancelled_import(
            "Target armature has no gr2_source_path; provide a model GR2 path",
            error_callback,
        )

    resolved_scale = import_scale
    if resolved_scale is None:
        resolved_scale = float(armature.get("gr2_import_scale", 0.1))

    resolved_rotate_x = rotate_x
    if resolved_rotate_x is None:
        resolved_rotate_x = float(armature.get("gr2_rotate_x", 0.0))

    importer = Gr2Importer(
        context=context,
        filepath=resolved_model_path,
        import_scale=resolved_scale,
        import_meshes=False,
        import_skeletons=False,
        import_animations=False,
        import_materials=False,
        rotate_x=resolved_rotate_x,
        error_callback=error_callback,
    )

    last_action_name = ""
    prepared_customizations = {}

    def prepare_animation(
        animation_path: str,
        animation_file: object,
    ) -> None:
        prepared_customizations[animation_path] = (
            _load_customization_projection(
                animation_file,
                animation_path,
            )
        )

    existing_action_ids = {
        id(action)
        for action in (
            getattr(getattr(context, "blend_data", None), "actions", ())
            or ()
        )
    }

    try:
        result = importer.import_animation_files(
            filepaths,
            armature,
            resolved_model_path,
            exact_mesh_cache=exact_mesh_cache,
            direct_pose_bake=direct_pose_bake,
            max_fps=max_fps,
            customization_callback=prepare_animation,
        )
    except Exception as exc:
        print(f"BlenderGR2rs: Animation import error: {exc}")
        if error_callback is not None:
            error_callback(str(exc))
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}
    imported_actions = [
        action
        for action in (
            getattr(getattr(context, "blend_data", None), "actions", ())
            or ()
        )
        if id(action) not in existing_action_ids
    ]
    if 'FINISHED' in result:
        for animation_path, prepared in prepared_customizations.items():
            gr2_customization.attach_animation_customization(
                context,
                animation_path,
                prepared,
                actions=imported_actions,
            )
    created_any = 'FINISHED' in result
    if created_any:
        last_action_name = armature.get("gr2_active_animation", "") or last_action_name

    if created_any and armature and last_action_name:
        apply_gr2_animation(context, armature, last_action_name, sync_frame_range=True)

    if created_any:
        return {'FINISHED'}
    return _cancelled_import(
        "No GR2 animations were imported",
        error_callback,
    )


def _looks_like_rigid_item_attachment(filepath: str) -> bool:
    normalized = str(filepath or "").replace("\\", "/").lower()
    rigid_tokens = (
        "/item/weapon/",
        "/weapon/",
        "/item/shield/",
        "/shield/",
    )
    return any(token in normalized for token in rigid_tokens)


def _bone_attachment_mesh_scale(import_scale: float, armature: bpy.types.Object) -> Vector:
    """Return mesh-local scale for a bone attachment under a scaled armature."""
    target_scale = Vector((import_scale, import_scale, import_scale)) if import_scale else Vector((1.0, 1.0, 1.0))
    if not armature:
        return target_scale

    inherited_scale = armature.matrix_world.to_scale()
    compensated = []
    for axis in range(3):
        inherited = inherited_scale[axis]
        if abs(inherited) > 1e-8:
            compensated.append(target_scale[axis] / inherited)
        else:
            compensated.append(target_scale[axis])
    return Vector(compensated)


def _single_armature_vertex_group(mesh_obj: bpy.types.Object, armature: bpy.types.Object) -> str:
    """Return the only armature bone group used by a mesh, when unambiguous."""
    if not mesh_obj or not armature or armature.type != 'ARMATURE':
        return ""
    bone_names = {bone.name for bone in armature.data.bones}
    groups = [group.name for group in mesh_obj.vertex_groups if group.name in bone_names]
    if len(groups) == 1:
        return groups[0]
    return ""




def import_gr2_attachment(
    context: bpy.types.Context,
    filepath: str,
    armature: Optional[bpy.types.Object] = None,
    parent_bone: str = "",
    attachment_mode: str = 'AUTO',
    import_scale: float = 0.1,
    rotate_x: float = 0.0,
    import_materials: bool = True,
    flip_uv_v: bool = True,
    placement_location: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    placement_rotation: Tuple[float, float, float] = (0.0, 0.0, 0.0),
    placement_scale: Tuple[float, float, float] = (1.0, 1.0, 1.0),
    apply_model_initial_placement: bool = False,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Import a GR2 as armor/hair skin or as a rigid bone attachment."""

    if not gr2_native.is_available():
        gr2_native.initialize()

    if not gr2_native.is_available():
        return _cancelled_import(
            "Native GR2 library is not available",
            error_callback,
        )

    attachment_mode = attachment_mode.upper()
    if armature is None:
        active = context.view_layer.objects.active
        if active and active.type == 'ARMATURE':
            armature = active

    if attachment_mode in {'SKINNED', 'BONE'}:
        if armature is None or armature.type != 'ARMATURE':
            return _cancelled_import(
                "Select a target armature for this attachment mode",
                error_callback,
            )

    importer = Gr2Importer(
        context=context,
        filepath=filepath,
        import_scale=import_scale,
        import_meshes=True,
        import_skeletons=False,
        import_animations=False,
        import_materials=import_materials,
        flip_uv_v=flip_uv_v,
        rotate_x=rotate_x,
        placement_location=placement_location,
        placement_rotation=placement_rotation,
        placement_scale=placement_scale,
        apply_model_initial_placement=apply_model_initial_placement,
        defer_placement=True,
        error_callback=error_callback,
    )

    result = importer.execute()
    if 'FINISHED' not in result:
        return result

    if not importer.meshes:
        if importer.collection and not importer.collection.objects and not importer.collection.children:
            bpy.data.collections.remove(importer.collection)
        mesh_count = importer.gr2_file.mesh_count if importer.gr2_file else 0
        return _cancelled_import(
            "Attachment import produced no mesh objects "
            f"(native mesh count: {mesh_count}): {filepath}",
            error_callback,
        )

    has_skeleton = bool(importer.gr2_file and importer.gr2_file.skeleton_count > 0)
    if attachment_mode == 'AUTO':
        if _looks_like_rigid_item_attachment(filepath) and armature is not None and armature.type == 'ARMATURE':
            attachment_mode = 'BONE'
        elif has_skeleton and armature is not None and armature.type == 'ARMATURE':
            attachment_mode = 'SKINNED'
        elif armature is not None and armature.type == 'ARMATURE':
            attachment_mode = 'BONE'
        else:
            attachment_mode = 'OBJECT'

    if attachment_mode == 'SKINNED':
        if not has_skeleton:
            attachment_mode = 'BONE' if armature is not None and armature.type == 'ARMATURE' else 'OBJECT'
            print(
                "BlenderGR2rs: skinned attachment has no skeleton; "
                f"importing as {attachment_mode.lower()} attachment instead: {filepath}"
            )
        else:
            importer._apply_rigid_attachment_bind_pose()
            skeleton_ptr = importer.gr2_file.get_skeleton(0)
            for mesh_index, mesh_obj in importer.meshes.items():
                mesh_ptr = importer.gr2_file.get_mesh(mesh_index)
                importer._bind_mesh_to_armature(mesh_obj, armature, mesh_ptr, skeleton_ptr)
                importer._apply_object_placement(mesh_obj)
                mesh_obj["gr2_attachment_mode"] = attachment_mode
                mesh_obj["gr2_attachment_target"] = armature.name
                mesh_obj["gr2_attachment_path"] = filepath
                mesh_obj["gr2_import_scale"] = float(import_scale)
                mesh_obj["gr2_rotate_x"] = float(rotate_x)
                binding_bone = _single_armature_vertex_group(mesh_obj, armature)
                if binding_bone:
                    mesh_obj["gr2_attachment_bone"] = binding_bone
            importer._store_mesh_state_fingerprints()
            return {'FINISHED'}

    if attachment_mode == 'BONE' and (armature is None or armature.type != 'ARMATURE'):
        return _cancelled_import(
            "Select a target armature for bone attachment mode",
            error_callback,
        )

    if attachment_mode == 'BONE':
        importer._apply_rigid_attachment_bind_pose()

    root = importer._create_attachment_root(
        filepath=filepath,
        armature=armature if attachment_mode == 'BONE' else None,
        parent_bone=parent_bone if attachment_mode == 'BONE' else "",
    )
    root["gr2_attachment_mode"] = attachment_mode
    if attachment_mode == 'OBJECT' and armature is not None and armature.type == 'ARMATURE':
        root["gr2_attachment_target"] = armature.name
    bone_mesh_scale = (
        _bone_attachment_mesh_scale(import_scale, armature)
        if attachment_mode == 'BONE'
        else None
    )
    for obj in importer.meshes.values():
        obj.parent = root
        if bone_mesh_scale is not None:
            obj.scale = bone_mesh_scale
            obj["gr2_attachment_compensates_armature_scale"] = True
        obj["gr2_attachment_mode"] = attachment_mode
        obj["gr2_attachment_root"] = root.name
        obj["gr2_attachment_path"] = filepath
        if armature is not None and armature.type == 'ARMATURE':
            obj["gr2_attachment_target"] = armature.name
    importer._store_mesh_state_fingerprints()
    return {'FINISHED'}
















class Gr2Importer(
    Gr2AnimationImportMixin,
    Gr2MeshImportMixin,
    Gr2SkeletonImportMixin,
    Gr2MaterialImportMixin,
    Gr2ImportTransformMixin,
):
    """Imports GR2 file data into Blender"""
    
    def __init__(
        self,
        context: bpy.types.Context,
        filepath: str,
        import_scale: float = 0.1,
        import_meshes: bool = True,
        import_skeletons: bool = True,
        import_animations: bool = True,
        embedded_exact_mesh_cache: bool = False,
        import_materials: bool = True,
        flip_uv_v: bool = True,
        rotate_x: float = 0.0,
        placement_location: Tuple[float, float, float] = (0.0, 0.0, 0.0),
        placement_rotation: Tuple[float, float, float] = DEFAULT_PLACEMENT_ROTATION,
        placement_scale: Tuple[float, float, float] = (1.0, 1.0, 1.0),
        apply_model_initial_placement: bool = False,
        defer_placement: bool = False,
        only_mesh_indices: Optional[List[int]] = None,
        only_skeleton_indices: Optional[List[int]] = None,
        only_material_indices: Optional[List[int]] = None,
        selected_model_index: int = -1,
        error_callback: Optional[Callable[[str], None]] = None,
    ):
        self.context = context
        self.filepath = filepath
        self.error_callback = error_callback
        self.import_scale = import_scale
        self.scale_vector = Vector((import_scale, import_scale, import_scale)) if import_scale else Vector((1.0, 1.0, 1.0))
        self.import_meshes = import_meshes
        self.import_skeletons = import_skeletons
        self.import_animations = import_animations
        self.embedded_exact_mesh_cache = bool(embedded_exact_mesh_cache)
        self.import_materials = import_materials
        self.flip_uv_v = flip_uv_v
        self.rotate_x = rotate_x
        self.placement_location = tuple(float(v) for v in placement_location)
        self.placement_rotation = tuple(float(v) for v in placement_rotation)
        self.placement_scale = tuple(float(v) for v in placement_scale)
        self.apply_model_initial_placement = bool(apply_model_initial_placement)
        self.defer_placement = bool(defer_placement)
        self.only_mesh_indices = (
            {int(index) for index in only_mesh_indices}
            if only_mesh_indices is not None
            else None
        )
        self.only_skeleton_indices = (
            {int(index) for index in only_skeleton_indices}
            if only_skeleton_indices is not None
            else None
        )
        self.only_material_indices = (
            {int(index) for index in only_material_indices}
            if only_material_indices is not None
            else None
        )
        self.selected_model_index = int(selected_model_index)
        
        # Import state
        self.gr2_file: Optional[gr2_native.Gr2File] = None
        self.armatures: Dict[int, bpy.types.Object] = {}
        self.materials: Dict[int, bpy.types.Material] = {}
        self.meshes: Dict[int, bpy.types.Object] = {}
        self.collection: Optional[bpy.types.Collection] = None
        self._inferred_unlisted_mesh_records: Dict[int, Dict[str, object]] = {}
        # Cache materials by pointer value (like Unity plugin) to ensure each unique
        # GR2 material gets its own Blender material, even if they have similar names
        self.material_ptr_cache: Dict[int, bpy.types.Material] = {}
        self.texture_cache: Dict[str, bpy.types.Image] = {}
        self.texture_images_by_index: Dict[int, bpy.types.Image] = {}
        self.model_initial_placement: Optional[List[float]] = None
        self._submodel_record_cache: Optional[List[Dict[str, object]]] = None
        self._prepared_customization: Optional[gr2_customization.CustomizationPayload] = None
        self._required_embedded_texture_indices: Set[int] = set()
        self._imported_actions: List[bpy.types.Action] = []
    
    def execute(self) -> set:
        """Execute the import"""
        # Load the GR2 file using native library
        self.gr2_file = gr2_native.Gr2File.load_from_path(self.filepath)
        
        if self.gr2_file is None:
            print(f"BlenderGR2rs: Failed to load GR2 file: {self.filepath}")
            if self.error_callback is not None:
                self.error_callback(
                    f"Failed to load GR2 file: {self.filepath}"
                )
            return {'CANCELLED'}
        
        print(f"BlenderGR2rs: File loaded - {self.gr2_file.mesh_count} meshes, "
              f"{self.gr2_file.skeleton_count} skeletons, {self.gr2_file.model_count} models, "
              f"{self.gr2_file.animation_count} animations")
        self._source_content_sha256 = _source_content_identity(self.filepath)

        try:
            self._prepared_customization = _load_customization_projection(
                self.gr2_file,
                self.filepath,
                source_identity=self._source_content_sha256,
            )
            if self._prepared_customization is not None:
                self._required_embedded_texture_indices = {
                    gr2_customization.owner_index(owner.path, "texture")
                    for owner in self._prepared_customization.owners
                    if owner.kind == "texture"
                    and bool(owner.extra_fields.get("images_omitted", False))
                }
        except gr2_customization.CustomizationError as exc:
            print(f"BlenderGR2rs: ERROR - {exc}")
            if self.error_callback is not None:
                self.error_callback(str(exc))
            self.gr2_file.close()
            self.gr2_file = None
            return {'CANCELLED'}
        
        # Create a collection for imported objects
        file_name = Path(self.filepath).stem
        self.collection = bpy.data.collections.new(file_name)
        self.context.scene.collection.children.link(self.collection)
        self._store_model_metadata()
        self._configure_scene_for_gr2_preview()
        
        # Import in order: materials, skeletons, meshes, animations
        if self.import_materials:
            self._import_materials()
        
        if self.import_skeletons:
            self._import_skeletons()
        
        if self.import_meshes:
            self._import_meshes()
        
        if self.import_animations:
            self._import_animations()

        if self._prepared_customization is not None:
            gr2_customization.attach_imported_customization(
                self,
                self._prepared_customization,
            )
        

        if not self.defer_placement:
            self._apply_import_placement()
        self._store_mesh_state_fingerprints()
        
        print(f"BlenderGR2rs: Import complete - {len(self.meshes)} meshes, "
              f"{len(self.armatures)} armatures, {len(self.materials)} materials")
        
        return {'FINISHED'}

    def _store_mesh_state_fingerprints(self) -> None:
        """Snapshot editable assets after every import/bind mutation."""
        for owner in self.meshes.values():
            gr2_customization.store_mesh_state_fingerprint(owner)
            owner[gr2_customization.MESH_OBJECT_MATRIX_PROPERTY] = [
                float(owner.matrix_world[row][column])
                for row in range(4)
                for column in range(4)
            ]
            owner[gr2_customization.MESH_OBJECT_LOCAL_MATRIX_PROPERTY] = [
                float(owner.matrix_local[row][column])
                for row in range(4)
                for column in range(4)
            ]
        for owner in self.armatures.values():
            gr2_customization.store_armature_state_fingerprint(owner)
            owner[gr2_customization.ARMATURE_OBJECT_MATRIX_PROPERTY] = [
                float(owner.matrix_world[row][column])
                for row in range(4)
                for column in range(4)
            ]
        for owner in self.materials.values():
            gr2_customization.store_material_state_fingerprint(owner)

    def _configure_scene_for_gr2_preview(self):
        """Bring Blender's viewport color path closer to Granny Viewer.

        Blender 5.x defaults to AgX, which intentionally compresses contrast
        and saturation for rendered output. Granny Viewer is a legacy asset
        previewer, so imported GR2 scenes compare more closely in Standard
        display transform with material-color viewport shading.
        """
        scene = self.context.scene if self.context else None
        if scene:
            view_settings = getattr(scene, "view_settings", None)
            if view_settings:
                for attr, value in (
                    ("view_transform", "Standard"),
                    ("look", "None"),
                    ("exposure", 0.0),
                    ("gamma", 1.0),
                ):
                    try:
                        setattr(view_settings, attr, value)
                    except Exception:
                        pass

        window = getattr(self.context, "window", None) if self.context else None
        screen = getattr(window, "screen", None)
        if not screen:
            return
        for area in screen.areas:
            if area.type != 'VIEW_3D':
                continue
            space = area.spaces.active
            shading = getattr(space, "shading", None)
            if not shading:
                continue
            for attr, value in (
                ("type", "MATERIAL"),
                ("color_type", "MATERIAL"),
                ("show_xray", False),
                ("use_scene_lights", False),
                ("use_scene_world", False),
            ):
                try:
                    setattr(shading, attr, value)
                except Exception:
                    pass
    
    def report_error(self, message: str):
        """Report an error"""
        print(f"BlenderGR2rs: ERROR - {message}")

    def _submodel_records(self) -> List[Dict[str, object]]:
        """Return cached Granny model records for this import."""
        if self._submodel_record_cache is None:
            self._submodel_record_cache = (
                gr2_metadata.collect_submodel_metadata(self.gr2_file, self.filepath)
                if self.gr2_file else []
            )
        return self._submodel_record_cache

    def _model_record_for_index(self, model_index: int) -> Optional[Dict[str, object]]:
        for record in self._submodel_records():
            try:
                if int(record.get("model_index", -1)) == int(model_index):
                    return record
            except (TypeError, ValueError):
                continue
        return None

    def _model_record_for_skeleton(self, skeleton_index: int) -> Optional[Dict[str, object]]:
        selected_model_index = int(getattr(self, "selected_model_index", -1))
        if selected_model_index >= 0:
            selected = self._model_record_for_index(selected_model_index)
            if selected and int(selected.get("skeleton_index", -1)) == int(skeleton_index):
                return selected

        for record in self._submodel_records():
            try:
                if int(record.get("skeleton_index", -1)) == int(skeleton_index):
                    return record
            except (TypeError, ValueError):
                continue
        return None

    def _model_record_for_mesh(self, mesh_index: int) -> Optional[Dict[str, object]]:
        selected_model_index = int(getattr(self, "selected_model_index", -1))
        if selected_model_index >= 0:
            selected = self._model_record_for_index(selected_model_index)
            if selected and int(mesh_index) in {int(index) for index in selected.get("mesh_indices", [])}:
                return selected

        for record in self._submodel_records():
            try:
                mesh_indices = {int(index) for index in record.get("mesh_indices", [])}
            except (TypeError, ValueError):
                mesh_indices = set()
            if int(mesh_index) in mesh_indices:
                return record
        return None








    
    

    
    
    



    

    
    


    
    

    
    


    

















