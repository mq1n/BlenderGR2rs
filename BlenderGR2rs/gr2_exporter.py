# gr2_exporter.py - GR2 file export functionality for Blender
# Converts Blender objects to GR2 data structures

from array import array
import base64
import bpy
import copy
import bmesh
import filecmp
import math
import json
import os
import shutil
import tempfile
from mathutils import Matrix, Vector
from typing import (
    Callable,
    Optional,
    Iterable,
    List,
    Dict,
    Mapping,
    Sequence,
    Tuple,
    Set,
)

from . import gr2_customization
from .gr2_image_export import (
    checked_rgba_component_count,
    rgba8_bytes,
)
from .gr2_material_usage import merge_material_usages

from .gr2_parser import (
    Gr2Data, MeshData, Skeleton, Bone, Transform,
    Material, Texture, Animation, AnimationTrack, AnimationKey, Model,
    Gr2Writer,
)

__all__ = ["export_gr2", "Gr2Exporter"]


_GR2_NORMAL_ATTRIBUTE = "gr2_normal"
_GR2_NORMAL_BASELINE_ATTRIBUTE = "gr2_blender_normal_baseline"
_GR2_TANGENT_ATTRIBUTE = "gr2_tangent"
_GR2_BINORMAL_ATTRIBUTE = "gr2_binormal"
_GR2_TANGENT_SOURCE_PROPERTY = "gr2_source_tangent_domain"
_GR2_BINORMAL_SOURCE_PROPERTY = "gr2_source_binormal_domain"


def export_gr2(
    context: bpy.types.Context,
    filepath: str,
    export_scale: float = 10.0,
    export_meshes: bool = True,
    export_skeletons: bool = True,
    export_animations: bool = True,
    export_materials: bool = True,
    selected_only: bool = False,
    flip_uv_v: bool = True,
    rotate_x: float = 90.0,
    root_armature_name: str = "",
    mesh_object_names: Optional[List[str]] = None,
    material_names: Optional[List[str]] = None,
    action_names: Optional[List[str]] = None,
    pointer_size: Optional[int] = None,
    little_endian: Optional[bool] = None,
    compression: Optional[str] = None,
    error_callback: Optional[Callable[[str], None]] = None,
) -> set:
    """Main export function for GR2 files"""
    
    print(f"BlenderGR2rs: Exporting to {filepath}")
    
    exporter = Gr2Exporter(
        context=context,
        filepath=filepath,
        export_scale=export_scale,
        export_meshes=export_meshes,
        export_skeletons=export_skeletons,
        export_animations=export_animations,
        export_materials=export_materials,
        selected_only=selected_only,
        flip_uv_v=flip_uv_v,
        rotate_x=rotate_x,
        root_armature_name=root_armature_name,
        mesh_object_names=mesh_object_names,
        material_names=material_names,
        action_names=action_names,
        pointer_size=pointer_size,
        little_endian=little_endian,
        compression=compression,
    )
    
    try:
        return exporter.execute()
    except Exception as e:
        print(f"BlenderGR2rs: Export error: {e}")
        if error_callback is not None:
            error_callback(str(e))
        import traceback
        traceback.print_exc()
        return {'CANCELLED'}
    finally:
        exporter._cleanup_temporary_meshes()


class Gr2Exporter:
    """Exports Blender data to GR2 format"""
    
    def __init__(
        self,
        context: bpy.types.Context,
        filepath: str,
        export_scale: float = 10.0,
        export_meshes: bool = True,
        export_skeletons: bool = True,
        export_animations: bool = True,
        export_materials: bool = True,
        selected_only: bool = False,
        flip_uv_v: bool = True,
        rotate_x: float = 90.0,
        root_armature_name: str = "",
        mesh_object_names: Optional[List[str]] = None,
        material_names: Optional[List[str]] = None,
        action_names: Optional[List[str]] = None,
        pointer_size: Optional[int] = None,
        little_endian: Optional[bool] = None,
        compression: Optional[str] = None,
    ):
        self.context = context
        self.filepath = filepath
        self.export_scale = export_scale
        self.export_meshes = export_meshes
        self.export_skeletons = export_skeletons
        self.export_animations = export_animations
        self.export_materials = export_materials
        self.selected_only = selected_only
        self.flip_uv_v = flip_uv_v
        self.rotate_x = rotate_x
        self.root_armature_name = root_armature_name or ""
        self.mesh_object_names: Set[str] = {
            str(name) for name in (mesh_object_names or []) if str(name)
        }
        self.material_names: Set[str] = {
            str(name) for name in (material_names or []) if str(name)
        }
        self.action_names: Set[str] = {
            str(name) for name in (action_names or []) if str(name)
        }
        self.pointer_size = pointer_size
        self.little_endian = little_endian
        self.compression = compression
        
        # Export state
        self.gr2_data = Gr2Data()
        self.material_map: Dict[bpy.types.Material, int] = {}
        self.armature_map: Dict[bpy.types.Object, int] = {}
        self.mesh_map: Dict[bpy.types.Object, int] = {}
        self._armature_bone_indices: Dict[
            bpy.types.Object,
            Dict[str, int],
        ] = {}
        self.animation_map: Dict[
            bpy.types.Action,
            List[Tuple[int, Animation]],
        ] = {}
        self.texture_images: Dict[str, bpy.types.Image] = {}
        self.external_texture_dependencies: Dict[str, bpy.types.Image] = {}
        self._customization_payload_cache: Dict[
            str,
            gr2_customization.CustomizationPayload,
        ] = {}
        self._temporary_meshes: List[bpy.types.Mesh] = []
        self._mesh_object_deltas: Dict[bpy.types.Object, Matrix] = {}
        self._source_similarity_contexts: Dict[
            str,
            List[Tuple[float, float]],
        ] = {}
    
    def execute(self) -> set:
        """Execute the export and release every evaluated mesh on all exits."""
        try:
            return self._execute()
        finally:
            self._cleanup_temporary_meshes()

    def _execute(self) -> set:
        """Build and write one GR2 export document."""
        # Gather objects to export
        objects = self._get_export_objects()
        customization_sources = self._customization_sources(objects)
        customization_payloads = gr2_customization.collect_payloads(
            customization_sources,
            decoded_by_raw=self._customization_payload_cache,
        )
        self._preflight_customization(
            objects,
            sources=customization_sources,
            payloads=customization_payloads,
        )
        
        # Collect armatures and meshes
        armatures = [obj for obj in objects if obj.type == 'ARMATURE']
        mesh_objects = [obj for obj in objects if obj.type == 'MESH']
        self._configure_art_tool_info(objects)
        self._mesh_object_deltas = {
            obj: self._object_export_delta(obj) for obj in mesh_objects
        }
        
        # Export in order
        if self.export_materials:
            self._export_materials(mesh_objects)
        
        if self.export_skeletons:
            self._export_skeletons(armatures)
        
        if self.export_meshes:
            self._export_meshes(mesh_objects)
        
        if self.export_animations:
            self._export_animations(armatures)

        self._collect_customization(objects)
        
        self._copy_external_texture_dependencies()
        # Write file
        writer = Gr2Writer()
        if not writer.write(self.filepath, self.gr2_data):
            raise RuntimeError(
                writer.last_error or "native GR2 writer cancelled export"
            )
        
        print(f"BlenderGR2rs: Export complete - {len(self.gr2_data.meshes)} meshes, "
              f"{len(self.gr2_data.skeletons)} skeletons, {len(self.gr2_data.materials)} materials")
        
        return {'FINISHED'}

    def _cleanup_temporary_meshes(self):
        while self._temporary_meshes:
            mesh = self._temporary_meshes.pop()
            try:
                bpy.data.meshes.remove(mesh)
            except (ReferenceError, RuntimeError):
                pass

    @staticmethod
    def _append_unique(values: List[object], value: object, seen: Set[int]):
        if value is None or id(value) in seen:
            return
        seen.add(id(value))
        values.append(value)

    @staticmethod
    def _normalized_source_path(owner: object) -> str:
        try:
            raw = str(owner.get("gr2_source_path", "") or "")
        except (AttributeError, ReferenceError, TypeError):
            return ""
        if not raw:
            return ""
        try:
            return os.path.normcase(os.path.abspath(raw))
        except (OSError, TypeError, ValueError):
            return ""

    def _related_source_paths(
        self,
        objects: List[bpy.types.Object],
    ) -> Set[str]:
        return {
            path
            for path in (
                self._normalized_source_path(owner)
                for owner in (
                    list(objects)
                    + [self._root_armature()]
                    + (list(bpy.data.collections) if not objects else [])
                    + [
                        collection
                        for obj in objects
                        for collection in (
                            getattr(obj, "users_collection", ()) or ()
                        )
                    ]
                )
                if owner is not None
            )
            if path
        }

    def _source_material_assets(
        self,
        objects: List[bpy.types.Object],
    ) -> Tuple[bpy.types.Material, ...]:
        if (
            self.selected_only
            or self.mesh_object_names
            or self.material_names
            or self.action_names
            or not self.export_materials
        ):
            return ()
        source_paths = self._related_source_paths(objects)
        if not source_paths:
            return ()
        return tuple(
            material
            for material in sorted(bpy.data.materials, key=lambda item: item.name)
            if self._normalized_source_path(material) in source_paths
            and material.get("gr2_asset_kind", "") != "MATERIAL_BACKUP"
            and self._source_material_context(material)[1] is not None
        )

    def _source_image_assets(
        self,
        objects: List[bpy.types.Object],
    ) -> Tuple[bpy.types.Image, ...]:
        if (
            self.selected_only
            or self.mesh_object_names
            or self.material_names
            or self.action_names
            or not self.export_materials
        ):
            return ()
        source_paths = self._related_source_paths(objects)
        if not source_paths:
            return ()
        return tuple(
            image
            for image in sorted(bpy.data.images, key=lambda item: item.name)
            if self._normalized_source_path(image) in source_paths
        )

    def _material_export_candidates(
        self,
        mesh_objects: List[bpy.types.Object],
    ) -> List[bpy.types.Material]:
        """Return the exact material set consumed by `_export_materials`."""
        candidates: List[bpy.types.Material] = []
        seen_materials: Set[bpy.types.Material] = set()

        def append_material(
            material: Optional[bpy.types.Material],
        ) -> None:
            if (
                material is None
                or self._is_null_material_binding(material)
                or material.get("gr2_asset_kind", "") == "MATERIAL_BACKUP"
                or material in seen_materials
            ):
                return
            seen_materials.add(material)
            candidates.append(material)

        for name in sorted(self.material_names):
            append_material(bpy.data.materials.get(name))
        for obj in mesh_objects:
            data = getattr(obj, "data", None)
            materials = getattr(data, "materials", None)
            if materials is None:
                continue
            for material in materials:
                if (
                    self.material_names
                    and material is not None
                    and material.name not in self.material_names
                ):
                    continue
                append_material(material)
        for material in self._source_material_assets(mesh_objects):
            append_material(material)
        return candidates

    def _customization_sources(self, objects: List[bpy.types.Object]) -> List[object]:
        sources: List[object] = []
        seen: Set[int] = set()
        self._append_unique(sources, self._root_armature(), seen)
        if not objects:
            for collection in bpy.data.collections:
                self._append_unique(sources, collection, seen)
        for obj in objects:
            self._append_unique(sources, obj, seen)
            self._append_unique(sources, getattr(obj, "data", None), seen)
            for collection in getattr(obj, "users_collection", []) or []:
                self._append_unique(sources, collection, seen)
            if obj.type == 'ARMATURE' and getattr(obj, "data", None):
                for bone in obj.data.bones:
                    self._append_unique(sources, bone, seen)
            if obj.type == 'MESH':
                for slot in getattr(obj, "material_slots", []) or []:
                    self._append_unique(sources, getattr(slot, "material", None), seen)
                    material = getattr(slot, "material", None)
                    if material and material.use_nodes and material.node_tree:
                        for node in material.node_tree.nodes:
                            self._append_unique(
                                sources,
                                getattr(node, "image", None),
                                seen,
                            )
        related_paths = self._related_source_paths(objects)
        if related_paths:
            for collection in bpy.data.collections:
                if (
                    self._normalized_source_path(collection)
                    in related_paths
                ):
                    self._append_unique(
                        sources,
                        collection,
                        seen,
                    )
            for related in bpy.data.objects:
                if self._normalized_source_path(related) not in related_paths:
                    continue
                self._append_unique(sources, related, seen)
                self._append_unique(
                    sources,
                    getattr(related, "data", None),
                    seen,
                )
                if (
                    related.type == "ARMATURE"
                    and getattr(related, "data", None)
                ):
                    for bone in related.data.bones:
                        self._append_unique(sources, bone, seen)
        for material in self.material_map:
            self._append_unique(sources, material, seen)
            if material.use_nodes and material.node_tree:
                for node in material.node_tree.nodes:
                    self._append_unique(sources, getattr(node, "image", None), seen)
        for material_name in self.material_names:
            material = bpy.data.materials.get(material_name)
            self._append_unique(sources, material, seen)
            if material and material.use_nodes and material.node_tree:
                for node in material.node_tree.nodes:
                    self._append_unique(
                        sources,
                        getattr(node, "image", None),
                        seen,
                    )
        for material in self._source_material_assets(objects):
            self._append_unique(sources, material, seen)
            if material.use_nodes and material.node_tree:
                for node in material.node_tree.nodes:
                    self._append_unique(
                        sources,
                        getattr(node, "image", None),
                        seen,
                    )
        for image in self._source_image_assets(objects):
            self._append_unique(sources, image, seen)
        if self.export_animations:
            armatures = [obj for obj in objects if obj.type == 'ARMATURE']
            for action in bpy.data.actions:
                if self.action_names and action.name not in self.action_names:
                    continue
                if any(
                    self._is_action_compatible(armature, action)
                    for armature in armatures
                ):
                    self._append_unique(sources, action, seen)
        for action in self.animation_map:
            self._append_unique(sources, action, seen)
        for image in self.texture_images.values():
            self._append_unique(sources, image, seen)
        return sources

    def _preflight_customization(
        self,
        objects: List[bpy.types.Object],
        *,
        sources: Optional[List[object]] = None,
        payloads: Optional[
            Tuple[gr2_customization.CustomizationPayload, ...]
        ] = None,
    ):
        if sources is None:
            sources = self._customization_sources(objects)
        if payloads is None:
            payloads = gr2_customization.collect_payloads(
                sources,
                decoded_by_raw=self._customization_payload_cache,
            )
        for material in (
            self._material_export_candidates(objects)
            if self.export_materials
            else ()
        ):
            payload, owner = self._source_material_context(material)
            if (
                payload is None
                or owner is None
                or self._source_material_graph_is_unchanged(material)
            ):
                continue
            root_path = f"{owner.path}.extended_data"
            nested_paths = sorted(
                path
                for path in payload.reflected_metadata
                if path.startswith(f"{owner.path}.")
                and path != root_path
            )
            if nested_paths:
                raise gr2_customization.CustomizationError(
                    nested_paths[0],
                    "material graph edit cannot preserve this nested "
                    "reflected metadata owner",
                )
        gr2_customization.collect_model_associations(payloads)
        gr2_customization.validate_model_association_references(payloads)
        gr2_customization.resolve_export_options(
            sources,
            pointer_size=self.pointer_size,
            little_endian=self.little_endian,
            compression=self.compression,
            decoded_by_raw=self._customization_payload_cache,
        )

    @staticmethod
    def _source_coordinate_context(
        owner: bpy.types.Object,
        coordinate_scale: float,
        coordinate_rotation: float,
        *,
        import_rotation: Optional[float] = None,
    ) -> Tuple[float, float]:
        """Return the source-to-output similarity scale and X rotation."""
        try:
            if import_rotation is None:
                import_rotation = float(owner.get("gr2_rotate_x", 0.0))
            else:
                import_rotation = float(import_rotation)
        except (OverflowError, TypeError, ValueError) as exc:
            raise gr2_customization.CustomizationError(
                f"objects[{owner.name}].gr2_rotate_x",
                "must be a finite numeric value",
            ) from exc
        rotation = float(coordinate_rotation) + import_rotation
        scale = float(coordinate_scale)
        if (
            not math.isfinite(scale)
            or scale <= 0.0
            or not math.isfinite(rotation)
        ):
            raise gr2_customization.CustomizationError(
                f"objects[{owner.name}].gr2_import_scale",
                "coordinate properties must be finite and scale must be positive",
            )
        return scale, rotation

    @staticmethod
    def _similarity_components(
        coordinate_scale: float,
        coordinate_rotation: float,
    ) -> Tuple[float, float, bool]:
        rotation = math.fmod(float(coordinate_rotation), 360.0)
        identity = (
            math.isclose(
                float(coordinate_scale),
                1.0,
                rel_tol=0.0,
                abs_tol=1.0e-12,
            )
            and math.isclose(rotation, 0.0, rel_tol=0.0, abs_tol=1.0e-12)
        )
        radians = math.radians(rotation)
        return math.cos(radians), math.sin(radians), identity

    @staticmethod
    def _similarity_vector(
        values: Sequence[float],
        coordinate_scale: float,
        cos_r: float,
        sin_r: float,
    ) -> List[float]:
        x, y, z = (float(value) for value in values)
        return [
            x * coordinate_scale,
            (y * cos_r - z * sin_r) * coordinate_scale,
            (y * sin_r + z * cos_r) * coordinate_scale,
        ]

    @staticmethod
    def _matrix3_multiply(
        left: Sequence[Sequence[float]],
        right: Sequence[Sequence[float]],
    ) -> List[List[float]]:
        return [
            [
                sum(
                    float(left[row][inner]) * float(right[inner][column])
                    for inner in range(3)
                )
                for column in range(3)
            ]
            for row in range(3)
        ]

    @staticmethod
    def _quaternion_multiply(
        left: Sequence[float],
        right: Sequence[float],
    ) -> List[float]:
        lx, ly, lz, lw = (float(value) for value in left)
        rx, ry, rz, rw = (float(value) for value in right)
        return [
            lw * rx + lx * rw + ly * rz - lz * ry,
            lw * ry - lx * rz + ly * rw + lz * rx,
            lw * rz + lx * ry - ly * rx + lz * rw,
            lw * rw - lx * rx - ly * ry - lz * rz,
        ]

    @classmethod
    def _similarity_transform(
        cls,
        source: Mapping[str, object],
        coordinate_scale: float,
        coordinate_rotation: float,
    ) -> Dict[str, object]:
        """Apply Granny's full similarity transform to a reflected Transform."""
        cos_r, sin_r, identity = cls._similarity_components(
            coordinate_scale,
            coordinate_rotation,
        )
        if identity:
            return copy.deepcopy(dict(source))
        half_radians = math.radians(
            math.fmod(float(coordinate_rotation), 360.0)
        ) * 0.5
        basis = [math.sin(half_radians), 0.0, 0.0, math.cos(half_radians)]
        inverse_basis = [-basis[0], -basis[1], -basis[2], basis[3]]
        orientation = cls._quaternion_multiply(
            cls._quaternion_multiply(basis, source["orientation"]),
            inverse_basis,
        )
        rotation = [
            [1.0, 0.0, 0.0],
            [0.0, cos_r, -sin_r],
            [0.0, sin_r, cos_r],
        ]
        inverse_rotation = [
            [1.0, 0.0, 0.0],
            [0.0, cos_r, sin_r],
            [0.0, -sin_r, cos_r],
        ]
        scale_shear = cls._matrix3_multiply(
            cls._matrix3_multiply(rotation, source["scale_shear"]),
            inverse_rotation,
        )
        return {
            "flags": int(source["flags"]),
            "position": cls._similarity_vector(
                source["position"],
                coordinate_scale,
                cos_r,
                sin_r,
            ),
            "orientation": orientation,
            "scale_shear": scale_shear,
        }

    @classmethod
    def _similarity_periodic_loop(
        cls,
        source: Optional[Mapping[str, object]],
        coordinate_scale: float,
        coordinate_rotation: float,
    ) -> Optional[Dict[str, object]]:
        if source is None:
            return None
        cos_r, sin_r, identity = cls._similarity_components(
            coordinate_scale,
            coordinate_rotation,
        )
        if identity:
            return copy.deepcopy(dict(source))

        def transformed_unit(
            field_name: str,
        ) -> Tuple[List[float], float]:
            vector = cls._similarity_vector(
                source[field_name],
                coordinate_scale,
                cos_r,
                sin_r,
            )
            length = math.sqrt(sum(component * component for component in vector))
            if length > 1.0e-10:
                vector = [component / length for component in vector]
            return vector, length

        basis_x, basis_x_length = transformed_unit("basis_x")
        basis_y, _basis_y_length = transformed_unit("basis_y")
        axis, axis_length = transformed_unit("axis")
        return {
            "radius": float(source["radius"]) * basis_x_length,
            "d_angle": float(source["d_angle"]),
            "d_z": float(source["d_z"]) * axis_length,
            "basis_x": basis_x,
            "basis_y": basis_y,
            "axis": axis,
        }

    @classmethod
    def _similarity_group_metadata(
        cls,
        document: Mapping[str, object],
        coordinate_scale: float,
        coordinate_rotation: float,
    ) -> Dict[str, object]:
        cos_r, sin_r, identity = cls._similarity_components(
            coordinate_scale,
            coordinate_rotation,
        )
        result = copy.deepcopy(dict(document))
        if identity:
            return result
        result["initial_placement"] = cls._similarity_transform(
            result["initial_placement"],
            coordinate_scale,
            coordinate_rotation,
        )
        result["loop_translation"] = cls._similarity_vector(
            result["loop_translation"],
            coordinate_scale,
            cos_r,
            sin_r,
        )
        result["periodic_loop"] = cls._similarity_periodic_loop(
            result.get("periodic_loop"),
            coordinate_scale,
            coordinate_rotation,
        )
        return result

    def _projected_group_document(
        self,
        owners: Iterable[gr2_customization.OwnerAssociation],
        group_owner: gr2_customization.OwnerAssociation,
        coordinate_scale: float = 1.0,
        coordinate_rotation: float = 0.0,
    ) -> Dict[str, object]:
        extra = group_owner.extra_fields
        document: Dict[str, object] = {
            "name": group_owner.name,
            "flags": int(extra["flags"]),
            "initial_placement": copy.deepcopy(extra["initial_placement"]),
            "transform_lod_errors": copy.deepcopy(extra["transform_lod_errors"]),
            "loop_translation": copy.deepcopy(extra["loop_translation"]),
            "periodic_loop": copy.deepcopy(extra["periodic_loop"]),
            "transform_tracks": [],
            "vector_tracks": [],
            "text_tracks": [],
        }
        prefix = f"{group_owner.path}."
        for track in owners:
            if track.kind != "track" or not track.path.startswith(prefix):
                continue
            track_extra = track.extra_fields
            if ".transform_tracks[" in track.path:
                track_document = {
                    "name": track.name,
                    "flags": int(track_extra["flags"]),
                    "position_keys": copy.deepcopy(track_extra["position_keys"]),
                    "rotation_keys": copy.deepcopy(track_extra["rotation_keys"]),
                    "scale_keys": copy.deepcopy(track_extra["scale_keys"]),
                }
                for field_name in (
                    "raw_position_curve",
                    "raw_orientation_curve",
                    "raw_scale_shear_curve",
                ):
                    if field_name in track_extra:
                        track_document[field_name] = copy.deepcopy(
                            track_extra[field_name]
                        )
                document["transform_tracks"].append(track_document)
            elif ".vector_tracks[" in track.path:
                track_document = {
                    "name": track.name,
                    "track_key": int(track_extra["track_key"]),
                    "dimension": int(track_extra["dimension"]),
                    "keys": copy.deepcopy(track_extra["keys"]),
                }
                if "raw_value_curve" in track_extra:
                    track_document["raw_value_curve"] = copy.deepcopy(
                        track_extra["raw_value_curve"]
                    )
                document["vector_tracks"].append(track_document)
            elif ".text_tracks[" in track.path:
                document["text_tracks"].append(
                    {
                        "name": track.name,
                        "entries": copy.deepcopy(track_extra["entries"]),
                    }
                )
        return self._similarity_group_metadata(
            document,
            coordinate_scale,
            coordinate_rotation,
        )

    @staticmethod
    def _legacy_animation_groups(animation: Animation) -> List[Dict[str, object]]:
        if animation.explicit_track_groups:
            return copy.deepcopy(animation.track_groups)
        return [{
            "name": animation.name,
            "transform_tracks": [
                {
                    "name": track.bone_name,
                    "flags": int(track.flags),
                    "position_keys": [
                        Gr2Exporter._animation_key_document(key)
                        for key in track.position_keys
                    ],
                    "rotation_keys": [
                        Gr2Exporter._animation_key_document(key)
                        for key in track.rotation_keys
                    ],
                    "scale_keys": [
                        Gr2Exporter._animation_key_document(key)
                        for key in track.scale_keys
                    ],
                }
                for track in animation.tracks
            ],
        }]

    def _source_contexts_for_export(
        self,
        source_id: str,
    ) -> List[Tuple[float, float]]:
        contexts = list(
            self._source_similarity_contexts.get(source_id, ())
        )
        for owner in (*self.armature_map, *self.mesh_map):
            payload = gr2_customization.payload_from_owner(owner)
            if payload is None or payload.source_id != source_id:
                continue
            context = self._source_coordinate_context(
                owner,
                self._coordinate_scale(owner),
                self._coordinate_rotation(owner),
            )
            if not any(
                math.isclose(
                    context[0],
                    previous[0],
                    rel_tol=0.0,
                    abs_tol=1.0e-9,
                )
                and math.isclose(
                    math.fmod(context[1] - previous[1], 360.0),
                    0.0,
                    rel_tol=0.0,
                    abs_tol=1.0e-9,
                )
                for previous in contexts
            ):
                contexts.append(context)
        return contexts

    def _promote_global_track_groups(
        self,
        payloads: Tuple[gr2_customization.CustomizationPayload, ...],
        remap: Dict[Tuple[str, str], List[str]],
    ) -> None:
        if not self.export_animations:
            self.gr2_data.animations = []
            self.gr2_data.track_groups = None
            return
        owners_by_source: Dict[
            str,
            Dict[str, gr2_customization.OwnerAssociation],
        ] = {}
        source_order: Dict[str, int] = {}
        groups_by_key: Dict[
            Tuple[str, str],
            gr2_customization.OwnerAssociation,
        ] = {}
        for payload in payloads:
            source_order.setdefault(payload.source_id, len(source_order))
            source_owners = owners_by_source.setdefault(payload.source_id, {})
            for owner in payload.owners:
                existing = source_owners.get(owner.path)
                if existing is not None and existing.to_dict() != owner.to_dict():
                    raise gr2_customization.CustomizationError(
                        owner.path,
                        "conflicting imported owner associations",
                    )
                source_owners.setdefault(owner.path, owner)
                if owner.kind == "group":
                    groups_by_key.setdefault(
                        (payload.source_id, owner.path),
                        owner,
                    )

        if self.action_names:
            routed_groups = {
                (animation.source_id, source_path)
                for animation in self.gr2_data.animations
                for source_path in animation.owner_routes
                if source_path.startswith("track_groups[")
            }
            groups_by_key = {
                source_key: owner
                for source_key, owner in groups_by_key.items()
                if source_key in routed_groups
            }

        ordered_groups = sorted(
            groups_by_key.items(),
            key=lambda item: (
                source_order[item[0][0]],
                gr2_customization.owner_index(item[0][1], "group"),
                item[0][1],
            ),
        )
        global_groups: List[Dict[str, object]] = []
        target_by_key: Dict[Tuple[str, str], int] = {}
        target_by_animation_group: Dict[
            Tuple[int, str, str],
            int,
        ] = {}
        routed_animation_paths = {
            (animation.source_id, source_path)
            for animation in self.gr2_data.animations
            for source_path in animation.owner_routes
            if source_path.startswith("animations[")
        }
        for source_key, owner in ordered_groups:
            source_owners = tuple(owners_by_source[source_key[0]].values())
            projected = self._projected_group_document(
                source_owners,
                owner,
            )
            group_index = gr2_customization.owner_index(
                owner.path,
                "group",
            )
            referencing_animations = [
                (candidate.path, offset)
                for candidate in source_owners
                if candidate.kind == "animation"
                for offset, (raw_index, raw_name) in enumerate(
                    zip(
                        candidate.extra_fields["track_group_indices"],
                        candidate.extra_fields[
                            "track_group_source_names"
                        ],
                    )
                )
                if (
                    raw_index == group_index
                    or (
                        raw_index is None
                        and raw_name == owner.name
                    )
                )
            ]
            unrouted_references = [
                (animation_path, offset)
                for animation_path, offset in referencing_animations
                if (
                    source_key[0],
                    animation_path,
                ) not in routed_animation_paths
            ]
            needs_source_base = (
                not referencing_animations
                or bool(unrouted_references)
            )
            if needs_source_base and any(
                not self._similarity_components(scale, rotation)[2]
                for scale, rotation in self._source_contexts_for_export(
                    source_key[0]
                )
            ):
                failure_path = (
                    (
                        f"{unrouted_references[0][0]}."
                        "track_group_indices"
                        f"[{unrouted_references[0][1]}]"
                    )
                    if unrouted_references
                    else owner.path
                )
                raise gr2_customization.CustomizationError(
                    failure_path,
                    "unrouted source track group cannot be "
                    "coordinate-converted without its Blender action",
                )
            variants: List[Tuple[Dict[str, object], int]] = []

            def add_variant(document: Dict[str, object]) -> int:
                for previous, previous_index in variants:
                    if previous == document:
                        return previous_index
                target_index = len(global_groups)
                copied = copy.deepcopy(document)
                global_groups.append(copied)
                variants.append((copied, target_index))
                return target_index

            default_target: Optional[int] = None
            for animation in self.gr2_data.animations:
                if animation.source_id != source_key[0]:
                    continue
                for relative in animation.owner_routes.get(owner.path, []):
                    local_index = gr2_customization.owner_index(
                        relative,
                        "group",
                    )
                    if (
                        local_index is None
                        or local_index >= len(animation.track_groups)
                    ):
                        continue
                    target = add_variant(animation.track_groups[local_index])
                    target_by_animation_group[
                        (id(animation), source_key[0], owner.path)
                    ] = target
                    if default_target is None:
                        default_target = target

            if needs_source_base:
                default_target = add_variant(projected)
            elif default_target is None:
                default_target = add_variant(projected)
            target_by_key[source_key] = default_target
            for _document, target_index in variants:
                self._register_owner_remap(
                    remap,
                    source_key[0],
                    owner.path,
                    f"track_groups[{target_index}]",
                )
                component_offsets = {
                    "transform_tracks": 0,
                    "vector_tracks": 0,
                    "text_tracks": 0,
                }
                for track in source_owners:
                    if track.kind != "track" or not track.path.startswith(
                        f"{owner.path}."
                    ):
                        continue
                    if ".transform_tracks[" in track.path:
                        component = "transform_tracks"
                    elif ".vector_tracks[" in track.path:
                        component = "vector_tracks"
                    else:
                        component = "text_tracks"
                    component_index = component_offsets[component]
                    component_offsets[component] += 1
                    self._register_owner_remap(
                        remap,
                        source_key[0],
                        track.path,
                        f"track_groups[{target_index}]."
                        f"{component}[{component_index}]",
                    )

        represented_animations = {
            (animation.source_id, source_path)
            for animation in self.gr2_data.animations
            for source_path in animation.owner_routes
            if animation.source_id and source_path.startswith("animations[")
        }
        for source_id in (
            ()
            if self.action_names
            else sorted(source_order, key=source_order.get)
        ):
            source_owners = owners_by_source[source_id]
            animation_owners = sorted(
                (
                    owner
                    for owner in source_owners.values()
                    if owner.kind == "animation"
                ),
                key=lambda owner: (
                    gr2_customization.owner_index(owner.path, "animation"),
                    owner.path,
                ),
            )
            for owner in animation_owners:
                if (source_id, owner.path) in represented_animations:
                    continue
                extra = owner.extra_fields
                target_index = len(self.gr2_data.animations)
                self.gr2_data.animations.append(
                    Animation(
                        name=owner.name,
                        duration=float(extra["duration"]),
                        time_step=float(extra["time_step"]),
                        oversampling=float(extra["oversampling"]),
                        default_loop_count=int(extra["default_loop_count"]),
                        flags=int(extra["flags"]),
                        tracks=[],
                        explicit_track_groups=True,
                        source_id=source_id,
                        owner_routes={
                            owner.path: [f"animations[{target_index}]"],
                        },
                    )
                )

        synthetic_groups: Dict[
            Tuple[str, str, int],
            List[Tuple[Dict[str, object], int]],
        ] = {}

        for animation in self.gr2_data.animations:
            if not animation.source_id:
                animation.track_group_indices = []
                for group in self._legacy_animation_groups(animation):
                    animation.track_group_indices.append(len(global_groups))
                    global_groups.append(group)
                continue
            source_owners = owners_by_source.get(animation.source_id)
            animation_paths = [
                path
                for path in animation.owner_routes
                if path.startswith("animations[")
            ]
            if source_owners is None or len(animation_paths) != 1:
                raise gr2_customization.CustomizationError(
                    "animations",
                    "cannot resolve source animation association",
                )
            animation_owner = source_owners.get(animation_paths[0])
            if animation_owner is None:
                raise gr2_customization.CustomizationError(
                    animation_paths[0],
                    "missing source animation owner association",
                )
            raw_indices = animation_owner.extra_fields["track_group_indices"]
            raw_names = animation_owner.extra_fields["track_group_source_names"]
            resolved_indices: List[int] = []
            source_groups = [
                owner
                for owner in source_owners.values()
                if owner.kind == "group"
            ]
            for offset, (raw_index, raw_name) in enumerate(
                zip(raw_indices, raw_names)
            ):
                source_path: Optional[str] = None
                if raw_index is not None:
                    source_path = f"track_groups[{raw_index}]"
                elif raw_name is not None:
                    matches = [
                        owner.path
                        for owner in source_groups
                        if owner.name == raw_name
                    ]
                    if len(matches) == 1:
                        source_path = matches[0]
                target = None
                if source_path is not None:
                    source_key = (animation.source_id, source_path)
                    target = target_by_animation_group.get(
                        (id(animation), animation.source_id, source_path),
                        target_by_key.get(source_key),
                    )
                if target is None:
                    if (
                        source_path is None
                        and raw_index is None
                        and raw_name is not None
                    ):
                        continue
                    raise gr2_customization.CustomizationError(
                        f"{animation_owner.path}.track_group_indices[{offset}]",
                        "track group association has no export target",
                    )
                resolved_indices.append(target)
            routed_local_indices = {
                local_index
                for source_path, relative_targets in animation.owner_routes.items()
                if source_path.startswith("track_groups[")
                for relative_target in relative_targets
                for local_index in (
                    gr2_customization.owner_index(relative_target, "group"),
                )
                if local_index is not None
            }
            for local_index, group in enumerate(animation.track_groups):
                if local_index in routed_local_indices:
                    continue
                synthetic_key = (
                    animation.source_id,
                    animation_owner.path,
                    local_index,
                )
                target: Optional[int] = None
                for previous_group, previous_target in synthetic_groups.get(
                    synthetic_key,
                    [],
                ):
                    if previous_group == group:
                        target = previous_target
                        break
                if target is None:
                    target = len(global_groups)
                    global_groups.append(copy.deepcopy(group))
                    synthetic_groups.setdefault(synthetic_key, []).append(
                        (copy.deepcopy(group), target)
                    )
                if target not in resolved_indices:
                    resolved_indices.append(target)
            animation.track_group_indices = resolved_indices

        for key in [
            key
            for key in remap
            if key[1].startswith("animations[")
        ]:
            del remap[key]

        deduplicated: List[Animation] = []
        seen: Dict[Tuple[str, str], Tuple[object, ...]] = {}
        for animation in self.gr2_data.animations:
            animation_path = next(
                (
                    path
                    for path in animation.owner_routes
                    if path.startswith("animations[")
                ),
                "",
            )
            key = (animation.source_id, animation_path)
            signature = (
                animation.name,
                animation.duration,
                animation.time_step,
                animation.oversampling,
                animation.default_loop_count,
                animation.flags,
                tuple(animation.track_group_indices or []),
            )
            if key[0] and key in seen and seen[key] == signature:
                continue
            seen[key] = signature
            deduplicated.append(animation)
        self.gr2_data.animations = deduplicated
        for animation_index, animation in enumerate(deduplicated):
            for source_path in animation.owner_routes:
                if not source_path.startswith("animations["):
                    continue
                self._register_owner_remap(
                    remap,
                    animation.source_id,
                    source_path,
                    f"animations[{animation_index}]",
                )
        self.gr2_data.track_groups = global_groups


    def _register_owner_remap(
        self,
        remap: Dict[Tuple[str, str], List[str]],
        source_id: str,
        source_path: str,
        target_path: str,
    ):
        targets = remap.setdefault((source_id, source_path), [])
        if target_path not in targets:
            targets.append(target_path)

    def _collect_customization(
        self,
        objects: List[bpy.types.Object],
        *,
        sources: Optional[List[object]] = None,
        payloads: Optional[
            Tuple[gr2_customization.CustomizationPayload, ...]
        ] = None,
    ):
        if sources is None:
            sources = self._customization_sources(objects)
        if payloads is None:
            payloads = gr2_customization.collect_payloads(
                sources,
                decoded_by_raw=self._customization_payload_cache,
            )
        root_payload = gr2_customization.payload_from_owner(
            self._root_armature(),
            decoded_by_raw=self._customization_payload_cache,
        )
        primary_source_id = (
            root_payload.source_id
            if root_payload is not None
            else payloads[0].source_id if payloads else ""
        )
        remap: Dict[Tuple[str, str], List[str]] = {}
        if primary_source_id:
            for source_path in ("file", "art_tool_info", "exporter_info"):
                self._register_owner_remap(
                    remap,
                    primary_source_id,
                    source_path,
                    source_path,
                )

        if self.export_materials:
            current_texture_names: Dict[Tuple[str, str], str] = {}
            source_texture_images: Dict[
                Tuple[str, str],
                bpy.types.Image,
            ] = {}
            for source in sources:
                if not isinstance(source, bpy.types.Image):
                    continue
                image_associations = tuple(
                    self._namespaced_owner_associations(source, "texture")
                )
                shared_owner = len(image_associations) > 1
                current_name = self._portable_texture_name(source)
                imported_name = source.get(
                    gr2_customization.SOURCE_TEXTURE_IMPORTED_NAME_PROPERTY,
                    None,
                )
                source_name_unchanged = (
                    isinstance(imported_name, str)
                    and current_name == imported_name
                )
                for source_id, association in image_associations:
                    source_texture_images[(source_id, association.path)] = source
                    current_texture_names[
                        (source_id, association.path)
                    ] = (
                        association.name
                        if shared_owner or source_name_unchanged
                        else current_name
                    )
                    if not association.extra_fields.get("images"):
                        previous_image = self.external_texture_dependencies.get(
                            current_texture_names[(source_id, association.path)]
                        )
                        if (
                            previous_image is not None
                            and int(previous_image.as_pointer())
                            != int(source.as_pointer())
                        ):
                            raise ValueError(
                                "external texture dependency "
                                f"{current_texture_names[(source_id, association.path)]!r} "
                                "is owned by distinct Blender images"
                            )
                        self.external_texture_dependencies[
                            current_texture_names[(source_id, association.path)]
                        ] = source
            source_order: Dict[str, int] = {}
            texture_associations: Dict[
                Tuple[str, str],
                gr2_customization.OwnerAssociation,
            ] = {}
            for payload in payloads:
                source_order.setdefault(payload.source_id, len(source_order))
                for association in payload.owners:
                    if association.kind == "texture":
                        texture_associations.setdefault(
                            (payload.source_id, association.path),
                            association,
                        )
            ordered_textures = sorted(
                texture_associations.items(),
                key=lambda item: (
                    source_order[item[0][0]],
                    gr2_customization.owner_index(item[0][1], "texture"),
                    item[0][1],
                ),
            )
            self._source_texture_target_indices = {}
            self._source_texture_images_omitted: Set[int] = set()
            self._source_texture_images: Dict[int, bpy.types.Image] = {}
            self._target_material_source_ids: Dict[int, Set[str]] = {}
            for source_key, association in ordered_textures:
                texture_name = current_texture_names.get(
                    source_key,
                    association.name,
                )
                target_index = len(self.gr2_data.textures)
                texture_fields = association.extra_fields
                self.gr2_data.textures.append(
                    Texture(
                        name=texture_name,
                        texture_type=int(texture_fields["texture_type"]),
                        width=int(texture_fields["width"]),
                        height=int(texture_fields["height"]),
                        encoding=int(texture_fields["encoding"]),
                        sub_format=int(texture_fields["sub_format"]),
                        layout=copy.deepcopy(texture_fields["layout"]),
                        images=copy.deepcopy(texture_fields.get("images", [])),
                    )
                )
                self._source_texture_target_indices[source_key] = target_index
                source_image = source_texture_images.get(source_key)
                if source_image is not None:
                    self._source_texture_images[target_index] = source_image
                if bool(texture_fields.get("images_omitted", False)):
                    self._source_texture_images_omitted.add(target_index)
                    if source_image is None:
                        raise ValueError(
                            f"texture {association.path!r} omitted image bytes "
                            "without an associated Blender image"
                        )
                self._register_owner_remap(
                    remap,
                    source_key[0],
                    association.path,
                    f"textures[{target_index}]",
                )

        for material, target_index in self.material_map.items():
            for source_id, association in (
                self._namespaced_owner_associations(material, "material")
            ):
                self._target_material_source_ids.setdefault(
                    target_index,
                    set(),
                ).add(source_id)
                self._register_owner_remap(
                    remap,
                    source_id,
                    association.path,
                    f"materials[{target_index}]",
                )
        if self.export_materials:
            self._append_new_image_textures()

        for armature, target_index in self.armature_map.items():
            for source_id, association in (
                self._namespaced_owner_associations(armature, "skeleton")
            ):
                self._register_owner_remap(
                    remap,
                    source_id,
                    association.path,
                    f"skeletons[{target_index}]",
                )
            bone_indices = self._armature_bone_indices.get(
                armature,
                {
                    str(bone.name): index
                    for index, bone in enumerate(armature.data.bones)
                },
            )
            for bone in armature.data.bones:
                bone_index = bone_indices.get(str(bone.name))
                if bone_index is None:
                    continue
                for source_id, association in (
                    self._namespaced_owner_associations(bone, "bone")
                ):
                    self._register_owner_remap(
                        remap,
                        source_id,
                        association.path,
                        f"skeletons[{target_index}].bones[{bone_index}]",
                    )

        for mesh, target_index in self.mesh_map.items():
            for source_id, association in (
                self._namespaced_owner_associations(mesh, "mesh")
            ):
                self._register_owner_remap(
                    remap,
                    source_id,
                    association.path,
                    f"meshes[{target_index}]",
                )

        for animation in self.gr2_data.animations:
            for source_path, relative_targets in animation.owner_routes.items():
                for relative_target in relative_targets:
                    if not relative_target.startswith("animations["):
                        continue
                    self._register_owner_remap(
                        remap,
                        animation.source_id,
                        source_path,
                        relative_target,
                    )


        source_mesh_indices: Dict[Tuple[str, int], List[int]] = {}
        source_skeleton_indices: Dict[Tuple[str, int], List[int]] = {}
        for (source_id, source_path), target_paths in remap.items():
            source_mesh_index = gr2_customization.owner_index(source_path, "mesh")
            if source_mesh_index is not None:
                source_mesh_indices[(source_id, source_mesh_index)] = [
                    index
                    for index in (
                        gr2_customization.owner_index(target, "mesh")
                        for target in target_paths
                    )
                    if index is not None
                ]
            source_skeleton_index = gr2_customization.owner_index(
                source_path,
                "skeleton",
            )
            if source_skeleton_index is not None:
                source_skeleton_indices[(source_id, source_skeleton_index)] = [
                    index
                    for index in (
                        gr2_customization.owner_index(target, "skeleton")
                        for target in target_paths
                    )
                    if index is not None
                ]

        claimed_meshes: Set[int] = set()
        claimed_skeletons: Set[int] = set()
        armature_by_index = {
            index: owner for owner, index in self.armature_map.items()
        }
        mesh_by_index = {
            index: owner for owner, index in self.mesh_map.items()
        }

        def target_model_owner(
            skeleton_index: int,
            bindings: Sequence[int],
        ) -> Optional[bpy.types.Object]:
            if skeleton_index >= 0:
                owner = armature_by_index.get(skeleton_index)
                if owner is not None:
                    return owner
            for mesh_index in bindings:
                owner = mesh_by_index.get(int(mesh_index))
                if owner is not None:
                    return owner
            return None


        def effective_mesh_skeleton(mesh_index: int) -> int:
            return int(self.gr2_data.meshes[mesh_index].skeleton_index)

        def model_initial_placement(
            source_model: gr2_customization.ModelAssociation,
            target_owner: Optional[bpy.types.Object],
        ) -> Optional[Transform]:
            raw = source_model.extra_fields.get("initial_placement")
            if raw is None:
                return None
            transformed = copy.deepcopy(raw)
            if target_owner is not None:
                scale, rotation = self._source_coordinate_context(
                    target_owner,
                    self._coordinate_scale(target_owner),
                    self._coordinate_rotation(target_owner),
                )
                transformed = self._similarity_transform(
                    raw,
                    scale,
                    rotation,
                )
            return Transform(
                flags=int(transformed["flags"]),
                position=[
                    float(value) for value in transformed["position"]
                ],
                orientation=[
                    float(value) for value in transformed["orientation"]
                ],
                scale_shear=[
                    [float(value) for value in row]
                    for row in transformed["scale_shear"]
                ],
            )

        source_names: Dict[
            Tuple[str, str, str],
            List[int],
        ] = {}
        source_indices: Set[Tuple[str, str, int]] = set()
        for payload in payloads:
            for association in payload.owners:
                if association.kind not in {"mesh", "skeleton"}:
                    continue
                source_index = gr2_customization.owner_index(
                    association.path,
                    association.kind,
                )
                if source_index is not None:
                    source_indices.add(
                        (payload.source_id, association.kind, source_index)
                    )
                if source_index is not None and association.name:
                    source_names.setdefault(
                        (payload.source_id, association.kind, association.name),
                        [],
                    ).append(source_index)

        def resolve_source_index(
            source_id: str,
            kind: str,
            raw_index: Optional[int],
            source_name: Optional[str],
            path: str,
        ) -> Optional[int]:
            if raw_index is not None:
                resolved = int(raw_index)
                if (source_id, kind, resolved) not in source_indices:
                    raise gr2_customization.CustomizationError(
                        path,
                        f"references missing {kind} source index {resolved}",
                    )
                return resolved
            matches = source_names.get(
                (source_id, kind, source_name or ""),
                [],
            )
            unique = tuple(dict.fromkeys(matches))
            if not unique:
                if source_name is not None:
                    return None
                raise gr2_customization.CustomizationError(
                    path,
                    f"missing {kind} source index and name",
                )
            if len(unique) != 1:
                raise gr2_customization.CustomizationError(
                    path,
                    f"cannot uniquely resolve {kind} source name {source_name!r}",
                )
            return unique[0]

        for source_id, source_models in (
            gr2_customization.collect_model_associations(payloads)
        ):
            for source_model_index, source_model in enumerate(source_models):
                resolved_mesh_indices: List[int] = []
                mesh_source_names = (
                    source_model.mesh_source_names
                    or (None,) * len(source_model.mesh_indices)
                )
                for offset, source_index in enumerate(
                    source_model.mesh_indices
                ):
                    resolved_mesh_index = resolve_source_index(
                        source_id,
                        "mesh",
                        source_index,
                        mesh_source_names[offset],
                        f"models[{source_model_index}].mesh_indices[{offset}]",
                    )
                    if resolved_mesh_index is not None:
                        resolved_mesh_indices.append(resolved_mesh_index)
                resolved_skeleton_index = (
                    resolve_source_index(
                        source_id,
                        "skeleton",
                        source_model.skeleton_index,
                        source_model.skeleton_source_name,
                        f"models[{source_model_index}].skeleton_index",
                    )
                    if (
                        source_model.skeleton_index is not None
                        or source_model.skeleton_source_name is not None
                    )
                    else None
                )
                mesh_indices = list(
                    dict.fromkeys(
                        target_index
                        for source_index in resolved_mesh_indices
                        for target_index in source_mesh_indices.get(
                            (source_id, source_index),
                            (),
                        )
                    )
                )
                skeleton_targets = list(
                    dict.fromkeys(
                        source_skeleton_indices.get(
                            (source_id, resolved_skeleton_index),
                            (),
                        )
                    )
                    if resolved_skeleton_index is not None
                    else ()
                )
                mesh_groups: Dict[int, List[int]] = {}
                for mesh_index in mesh_indices:
                    mesh_skeleton = effective_mesh_skeleton(mesh_index)
                    if mesh_skeleton < 0 and len(skeleton_targets) == 1:
                        mesh_skeleton = skeleton_targets[0]
                    mesh_groups.setdefault(
                        mesh_skeleton,
                        [],
                    ).append(mesh_index)

                target_models: List[Tuple[int, List[int]]] = [
                    (skeleton_index, bindings)
                    for skeleton_index, bindings in mesh_groups.items()
                ]
                target_models.extend(
                    (skeleton_index, [])
                    for skeleton_index in skeleton_targets
                    if skeleton_index not in mesh_groups
                )
                has_source_assets = (
                    bool(resolved_mesh_indices)
                    or resolved_skeleton_index is not None
                )
                if not target_models and not has_source_assets:
                    target_models.append((-1, []))

                for skeleton_index, bindings in target_models:
                    target_model_index = len(self.gr2_data.models)
                    model_owner = target_model_owner(skeleton_index, bindings)
                    source_model_path = self._normalized_source_path(model_owner)
                    self.gr2_data.models.append(
                        Model(
                            name=source_model.name,
                            skeleton_index=int(skeleton_index),
                            mesh_bindings=[int(index) for index in bindings],
                            initial_placement=model_initial_placement(
                                source_model,
                                model_owner,
                            ),
                            source_model_path=source_model_path or None,
                            source_model_index=(
                                int(source_model_index)
                                if source_model_path
                                else None
                            ),
                        )
                    )
                    claimed_meshes.update(bindings)
                    if skeleton_index >= 0:
                        claimed_skeletons.add(skeleton_index)
                    self._register_owner_remap(
                        remap,
                        source_id,
                        f"models[{source_model_index}]",
                        f"models[{target_model_index}]",
                    )

        source_owned_meshes = {
            target_index
            for target_indices in source_mesh_indices.values()
            for target_index in target_indices
        }

        unclaimed_mesh_groups: Dict[int, List[int]] = {}
        for mesh_index in range(len(self.gr2_data.meshes)):
            if mesh_index in claimed_meshes:
                continue
            if mesh_index in source_owned_meshes:
                # Canonical source models may intentionally leave allocation-
                # inventory meshes unbound. Preserve that absence instead of
                # inventing an extra Blender model.
                continue
            skeleton_index = effective_mesh_skeleton(mesh_index)
            if (
                skeleton_index < 0
                and len(self.gr2_data.skeletons) == 1
            ):
                skeleton_index = 0
            unclaimed_mesh_groups.setdefault(
                skeleton_index,
                [],
            ).append(mesh_index)
        for skeleton_index, bindings in unclaimed_mesh_groups.items():
            if 0 <= skeleton_index < len(self.gr2_data.skeletons):
                name = self.gr2_data.skeletons[skeleton_index].name
                claimed_skeletons.add(skeleton_index)
            elif not self.gr2_data.skeletons and len(bindings) == 1:
                name = next(
                    (
                        str(obj.name)
                        for obj, mesh_index in self.mesh_map.items()
                        if mesh_index == bindings[0]
                    ),
                    self.gr2_data.meshes[bindings[0]].name,
                )
            elif not self.gr2_data.skeletons:
                name = "BlenderModel"
            elif len(bindings) == 1:
                name = self.gr2_data.meshes[bindings[0]].name
            else:
                name = "BlenderModel"
            self.gr2_data.models.append(
                Model(
                    name=name,
                    skeleton_index=int(skeleton_index),
                    mesh_bindings=[int(index) for index in bindings],
                )
            )
            claimed_meshes.update(bindings)

        for skeleton_index, skeleton in enumerate(self.gr2_data.skeletons):
            if skeleton_index in claimed_skeletons:
                continue
            self.gr2_data.models.append(
                Model(
                    name=skeleton.name,
                    skeleton_index=skeleton_index,
                    mesh_bindings=[],
                )
            )

        self._promote_global_track_groups(payloads, remap)

        options = gr2_customization.resolve_export_options(
            sources,
            pointer_size=self.pointer_size,
            little_endian=self.little_endian,
            compression=self.compression,
            decoded_by_raw=self._customization_payload_cache,
        )
        self.gr2_data.pointer_size = options.pointer_size
        self.gr2_data.little_endian = options.little_endian
        self.gr2_data.compression = options.compression
        primary_payload = next(
            (
                payload
                for payload in payloads
                if payload.source_id == primary_source_id
            ),
            None,
        )
        self.gr2_data.source_name = (
            primary_payload.source_name
            if primary_payload is not None
            else (
                os.path.basename(
                    str(getattr(bpy.data, "filepath", "") or "")
                )
                or "Blender"
            )
        )
        self.gr2_data.source_metadata = (
            copy.deepcopy(primary_payload.extra_fields["source_metadata"])
            if (
                primary_payload is not None
                and "source_metadata" in primary_payload.extra_fields
            )
            else None
        )
        self.gr2_data.reflected_metadata = (
            gr2_customization.collect_reflected_metadata(
                payloads,
                remap,
                pointer_size=options.pointer_size,
            )
        )
    
    def _get_export_objects(self) -> List[bpy.types.Object]:
        """Get list of objects to export"""
        objects: List[bpy.types.Object] = []
        root_armature = self._root_armature()

        if self.mesh_object_names:
            for name in self.mesh_object_names:
                obj = bpy.data.objects.get(name)
                if obj and obj.type == 'MESH':
                    objects.append(obj)
        elif self.action_names and root_armature:
            objects.append(root_armature)
        elif self.material_names:
            for obj in self.context.scene.objects:
                if obj.type != 'MESH':
                    continue
                if root_armature and not self._mesh_belongs_to_armature(obj, root_armature):
                    continue
                if any(slot.material and slot.material.name in self.material_names for slot in obj.material_slots):
                    objects.append(obj)
        elif self.selected_only:
            objects.extend(
                obj for obj in self.context.selected_objects
                if obj.type in {'MESH', 'ARMATURE'}
            )
        else:
            objects.extend(
                obj for obj in self.context.scene.objects
                if obj.type in {'MESH', 'ARMATURE'}
            )

        if root_armature and (self.export_skeletons or self.export_animations):
            objects.insert(0, root_armature)

        seen: Set[str] = set()
        unique_objects: List[bpy.types.Object] = []
        for obj in objects:
            if not obj or obj.name in seen or obj.type not in {'MESH', 'ARMATURE'}:
                continue
            seen.add(obj.name)
            unique_objects.append(obj)
        return unique_objects

    def _root_armature(self) -> Optional[bpy.types.Object]:
        if not self.root_armature_name:
            return None
        obj = bpy.data.objects.get(self.root_armature_name)
        if obj and obj.type == 'ARMATURE':
            return obj
        return None

    @staticmethod
    def _mesh_belongs_to_armature(obj: bpy.types.Object, armature: bpy.types.Object) -> bool:
        if obj.parent == armature:
            return True
        return any(
            mod.type == 'ARMATURE' and mod.object == armature
            for mod in obj.modifiers
        )
    
    def _rotate_position(
        self,
        pos: Vector,
        rotate_x: Optional[float] = None,
    ) -> Vector:
        """Apply inverse rotation to position (Blender Z-up to GR2 Y-up)."""
        angle = self.rotate_x if rotate_x is None else rotate_x
        if abs(angle) < 0.001:
            return pos

        radians = math.radians(angle)
        cos_r = math.cos(radians)
        sin_r = math.sin(radians)

        return Vector((
            pos.x,
            pos.y * cos_r - pos.z * sin_r,
            pos.y * sin_r + pos.z * cos_r,
        ))
    
    def _flip_uv(self, uv: Tuple[float, float]) -> Tuple[float, float]:
        """Flip UV V coordinate if needed"""
        if self.flip_uv_v:
            return (uv[0], 1.0 - uv[1])
        return uv
    
    @staticmethod
    def _is_null_material_binding(
        material: Optional[bpy.types.Material],
    ) -> bool:
        return bool(
            material is not None
            and material.get(
                gr2_customization.NULL_MATERIAL_PROPERTY,
                False,
            )
        )

    def _namespaced_owner_associations(
        self,
        owner: object,
        kind: Optional[str] = None,
    ) -> tuple[tuple[str, gr2_customization.OwnerAssociation], ...]:
        return gr2_customization.namespaced_owner_associations(
            owner,
            kind,
            decoded_by_raw=self._customization_payload_cache,
        )

    def _source_material_context(
        self,
        material: bpy.types.Material,
    ) -> Tuple[
        Optional[gr2_customization.CustomizationPayload],
        Optional[gr2_customization.OwnerAssociation],
    ]:
        payload = gr2_customization.payload_from_owner(
            material,
            decoded_by_raw=self._customization_payload_cache,
        )
        owners = (
            [owner for owner in payload.owners if owner.kind == "material"]
            if payload is not None
            else []
        )
        if len(owners) > 1:
            raise gr2_customization.CustomizationError(
                f"materials[{material.name}]",
                "material owns multiple source associations",
            )
        return payload, owners[0] if owners else None

    @staticmethod
    def _source_material_is_unchanged(
        material: bpy.types.Material,
    ) -> bool:
        baseline = material.get(
            gr2_customization.MATERIAL_STATE_FINGERPRINT_PROPERTY,
            "",
        )
        return (
            isinstance(baseline, str)
            and bool(baseline)
            and baseline
            == gr2_customization.material_state_fingerprint(material)
        )
    @staticmethod
    def _source_material_graph_is_unchanged(
        material: bpy.types.Material,
    ) -> bool:
        baseline = material.get(
            gr2_customization.MATERIAL_GRAPH_FINGERPRINT_PROPERTY,
            "",
        )
        return (
            isinstance(baseline, str)
            and bool(baseline)
            and baseline
            == gr2_customization.material_state_fingerprint(
                material,
                graph_only=True,
            )
        )

    def _export_materials(self, mesh_objects: List[bpy.types.Object]):
        """Export referenced and source-required materials in stable order."""
        candidates = self._material_export_candidates(mesh_objects)

        source_ranks: Dict[str, int] = {}
        source_records: List[
            Tuple[int, int, int, bpy.types.Material]
        ] = []
        created_records: List[Tuple[int, bpy.types.Material]] = []
        for first_seen, material in enumerate(candidates):
            payload, owner = self._source_material_context(material)
            source_index = (
                gr2_customization.owner_index(owner.path, "material")
                if owner is not None
                else None
            )
            if payload is None or owner is None or source_index is None:
                created_records.append((first_seen, material))
                continue
            source_rank = source_ranks.setdefault(
                payload.source_id,
                len(source_ranks),
            )
            source_records.append(
                (source_rank, source_index, first_seen, material)
            )

        source_records.sort(key=lambda item: item[:3])
        ordered_materials = [
            material
            for _source_rank, _source_index, _first_seen, material
            in source_records
        ] + [
            material
            for _first_seen, material in created_records
        ]
        for material in ordered_materials:
            self.material_map[material] = len(self.gr2_data.materials)
            self.gr2_data.materials.append(
                self._convert_material(material)
            )

    @staticmethod
    def _portable_texture_name(image: bpy.types.Image) -> str:
        def is_absolute(value: str) -> bool:
            normalized_value = value.replace("\\", "/")
            return (
                normalized_value.startswith("/")
                or (
                    len(normalized_value) >= 2
                    and normalized_value[1] == ":"
                    and normalized_value[0].isalpha()
                )
            )

        preserved = str(image.get("gr2_texture_name", "") or "").strip()
        raw_path = str(
            getattr(image, "filepath_raw", "")
            or getattr(image, "filepath", "")
            or ""
        ).strip()
        candidate = preserved or raw_path or str(image.name)
        if candidate.startswith("//"):
            candidate = candidate[2:]
        elif is_absolute(candidate):
            source_path = str(image.get("gr2_source_path", "") or "").strip()
            relative = ""
            if source_path and is_absolute(source_path):
                try:
                    source_root = os.path.dirname(os.path.abspath(source_path))
                    relative = os.path.relpath(
                        os.path.abspath(candidate),
                        source_root,
                    )
                except (OSError, ValueError):
                    relative = ""
            relative_parts = relative.replace("\\", "/").split("/")
            if (
                relative
                and not is_absolute(relative)
                and ".." not in relative_parts
            ):
                candidate = relative
            else:
                candidate = candidate.replace("\\", "/").rstrip("/").split("/")[-1]

        normalized = candidate.replace("\\", "/")
        parts = [
            part
            for part in normalized.split("/")
            if part not in {"", "."}
        ]
        if (
            not parts
            or ".." in parts
            or is_absolute(normalized)
            or (
                len(parts[0]) >= 2
                and parts[0][1] == ":"
            )
        ):
            fallback = str(image.name).replace("\\", "/").rstrip("/").split("/")[-1]
            parts = [fallback or "Texture"]
        return "/".join(parts)

    def _copy_external_texture_dependencies(self) -> None:
        """Copy unchanged external image files beside the exported GR2."""
        export_root = os.path.dirname(os.path.abspath(self.filepath))
        for texture_name, image in sorted(
            self.external_texture_dependencies.items(),
            key=lambda item: (item[0].casefold(), item[0]),
        ):
            relative_name = str(texture_name).replace("\\", "/")
            parts = [part for part in relative_name.split("/") if part not in {"", "."}]
            if (
                not parts
                or ".." in parts
                or os.path.isabs(relative_name)
                or (len(parts[0]) >= 2 and parts[0][1] == ":")
            ):
                continue
            raw_path = str(
                getattr(image, "filepath_raw", "")
                or getattr(image, "filepath", "")
                or ""
            )
            if not raw_path:
                continue
            source_path = os.path.abspath(bpy.path.abspath(raw_path))
            if not os.path.isfile(source_path):
                continue
            destination = os.path.abspath(os.path.join(export_root, *parts))
            if os.path.normcase(source_path) == os.path.normcase(destination):
                continue
            os.makedirs(os.path.dirname(destination), exist_ok=True)
            if os.path.isfile(destination):
                if filecmp.cmp(source_path, destination, shallow=False):
                    continue
                raise ValueError(
                    f"external texture destination {destination!r} already "
                    "exists with different content"
                )
            handle, sidecar = tempfile.mkstemp(
                prefix=f".{os.path.basename(destination)}.",
                suffix=".tmp",
                dir=os.path.dirname(destination),
            )
            os.close(handle)
            try:
                shutil.copy2(source_path, sidecar)
                os.replace(sidecar, destination)
            except Exception:
                try:
                    os.remove(sidecar)
                except OSError:
                    pass
                raise

    @staticmethod
    def _new_image_texture(
        texture_name: str,
        image: bpy.types.Image,
    ) -> Texture:
        width = int(image.size[0])
        height = int(image.size[1])
        component_count = checked_rgba_component_count(
            width,
            height,
            texture_name,
        )
        pixel_collection = image.pixels
        available_count = len(pixel_collection)
        if available_count != component_count:
            raise ValueError(
                f"image {texture_name!r} exposes {available_count} pixel "
                f"components; expected exactly {component_count} for "
                f"{width}x{height} RGBA"
            )
        try:
            pixels = array("f", [0.0]) * component_count
        except (MemoryError, OverflowError) as exc:
            raise ValueError(
                f"image {texture_name!r} could not allocate "
                f"{component_count} RGBA float components"
            ) from exc
        try:
            pixel_collection.foreach_get(pixels)
        except Exception as exc:
            raise ValueError(
                f"image {texture_name!r} pixels could not be read: {exc}"
            ) from exc
        rgba = rgba8_bytes(
            pixels,
            width=width,
            height=height,
            image_name=texture_name,
        )
        try:
            encoded = base64.b64encode(rgba).decode("ascii")
        except MemoryError as exc:
            raise ValueError(
                f"image {texture_name!r} could not allocate its canonical "
                "base64 RGBA8 payload"
            ) from exc
        return Texture(
            name=texture_name,
            texture_type=0,
            width=width,
            height=height,
            encoding=1,
            sub_format=0,
            layout={
                "bytes_per_pixel": 4,
                "shift_for_component": [0, 8, 16, 24],
                "bits_for_component": [8, 8, 8, 8],
            },
            images=[{
                "mip_levels": [{
                    "stride": width * 4,
                    "pixel_bytes_base64": encoded,
                }],
            }],
        )
    def _restore_omitted_material_textures(self) -> None:
        source_targets = getattr(
            self,
            "_source_texture_target_indices",
            {},
        )

        def restore_texture(
            value,
            path: str,
            source_ids: Set[str],
        ) -> None:
            if not isinstance(value, dict) or not value.get(
                "images_omitted",
                False,
            ):
                return
            source_index = value.get("source_texture_index")
            if (
                not isinstance(source_index, int)
                or isinstance(source_index, bool)
                or source_index < 0
            ):
                raise ValueError(
                    f"{path} omitted image bytes without a valid "
                    "source_texture_index"
                )
            source_path = f"textures[{source_index}]"
            target_indices = {
                source_targets[(source_id, source_path)]
                for source_id in source_ids
                if (source_id, source_path) in source_targets
            }
            if len(target_indices) != 1:
                raise ValueError(
                    f"{path} source_texture_index {source_index} resolves "
                    f"to {len(target_indices)} exported textures"
                )
            target_index = next(iter(target_indices))
            source = self.gr2_data.textures[target_index]
            if not source.images:
                raise ValueError(
                    f"{path} references exported texture {target_index}, "
                    "which has no reconstructed image bytes"
                )
            value["texture_type"] = int(source.texture_type)
            value["width"] = int(source.width)
            value["height"] = int(source.height)
            value["encoding"] = int(source.encoding)
            value["sub_format"] = int(source.sub_format)
            value["layout"] = copy.deepcopy(source.layout)
            value["images"] = copy.deepcopy(source.images)
            value.pop("images_omitted", None)
            value.pop("source_texture_index", None)

        def restore_material(
            value,
            path: str,
            source_ids: Set[str],
        ) -> None:
            if isinstance(value, Material):
                restore_texture(
                    value.texture,
                    f"{path}.texture",
                    source_ids,
                )
                maps = value.maps or []
            elif isinstance(value, dict):
                restore_texture(
                    value.get("texture"),
                    f"{path}.texture",
                    source_ids,
                )
                maps = value.get("maps") or []
            else:
                return
            for index, material_map in enumerate(maps):
                if not isinstance(material_map, dict):
                    continue
                map_path = f"{path}.maps[{index}]"
                restore_texture(
                    material_map.get("texture"),
                    f"{map_path}.texture",
                    source_ids,
                )
                restore_material(
                    material_map.get("material"),
                    f"{map_path}.material",
                    source_ids,
                )

        material_sources = getattr(
            self,
            "_target_material_source_ids",
            {},
        )
        for index, material in enumerate(self.gr2_data.materials):
            restore_material(
                material,
                f"materials[{index}]",
                material_sources.get(index, set()),
            )

    def _append_new_image_textures(self) -> None:
        existing_names = {
            texture.name
            for texture in self.gr2_data.textures
        }
        source_targets = getattr(
            self,
            "_source_texture_target_indices",
            {},
        )
        omitted_source_images = getattr(
            self,
            "_source_texture_images_omitted",
            set(),
        )
        source_images = getattr(
            self,
            "_source_texture_images",
            {},
        )
        for target_index in sorted(omitted_source_images):
            image = source_images.get(target_index)
            if image is None:
                raise ValueError(
                    f"texture {target_index} omitted image bytes without an "
                    "associated Blender image"
                )
            source_texture = self.gr2_data.textures[target_index]
            self.gr2_data.textures[target_index] = self._new_image_texture(
                source_texture.name,
                image,
            )
        texture_images = dict(self.texture_images)
        for target_index, image in source_images.items():
            texture_images.setdefault(
                self.gr2_data.textures[target_index].name,
                image,
            )
        for texture_name, image in sorted(
            texture_images.items(),
            key=lambda item: (item[0].casefold(), item[0]),
        ):
            associations = tuple(
                self._namespaced_owner_associations(image, "texture")
            )
            if associations:
                image_is_dirty = bool(getattr(image, "is_dirty", False))
                target_indices = {
                    source_targets[(source_id, association.path)]
                    for source_id, association in associations
                    if (source_id, association.path) in source_targets
                }
                if not target_indices:
                    if image_is_dirty:
                        raise ValueError(
                            f"edited imported image {image.name!r} has no "
                            "exported source texture association"
                        )
                    continue
                needs_reconstruction = any(
                    index in omitted_source_images
                    and not self.gr2_data.textures[index].images
                    for index in target_indices
                )
                if not image_is_dirty and not needs_reconstruction:
                    continue
                for target_index in target_indices:
                    source_texture = self.gr2_data.textures[target_index]
                    source_images = source_texture.images
                    if not source_images:
                        self.gr2_data.textures[target_index] = (
                            self._new_image_texture(source_texture.name, image)
                        )
                        continue
                    if not image_is_dirty:
                        continue
                    source_mips = (
                        source_images[0].get("mip_levels", [])
                        if len(source_images) == 1
                        else []
                    )
                    if (
                        int(source_texture.texture_type) != 0
                        or len(source_images) != 1
                        or len(source_mips) != 1
                    ):
                        raise ValueError(
                            f"edited imported image {image.name!r} belongs to "
                            f"texture {source_texture.name!r} with type "
                            f"{source_texture.texture_type}, "
                            f"{len(source_images)} images, and "
                            f"{len(source_mips)} base-image mip levels; "
                            "editing cube/array/mip-chain textures is not "
                            "supported without data loss"
                        )
                    self.gr2_data.textures[target_index] = (
                        self._new_image_texture(source_texture.name, image)
                    )
                continue
            if texture_name in existing_names:
                raise ValueError(
                    f"new Blender image {image.name!r} uses portable texture "
                    f"name {texture_name!r}, which is already owned by an "
                    "imported texture"
                )
            self.gr2_data.textures.append(
                self._new_image_texture(texture_name, image)
            )
            existing_names.add(texture_name)
        self._restore_omitted_material_textures()

    @staticmethod
    def _image_node_usages(image_node, bsdf) -> Set[str]:
        """Return semantic material inputs reachable from one image node."""
        declared = str(image_node.get("gr2_texture_usage", "") or "").strip()
        usages = merge_material_usages(declared, set())
        pending = [
            link
            for output in image_node.outputs
            for link in output.links
        ]
        visited: Set[Tuple[int, str]] = set()
        while pending:
            link = pending.pop()
            target = link.to_node
            if target is None:
                continue
            key = (int(target.as_pointer()), str(link.to_socket.name))
            if key in visited:
                continue
            visited.add(key)
            socket_name = str(link.to_socket.name).lower()
            if target == bsdf:
                if "base color" in socket_name or socket_name == "color":
                    usages.add("diffuse")
                elif "metallic" in socket_name or "metalness" in socket_name:
                    usages.add("metallic")
                elif "roughness" in socket_name:
                    usages.add("roughness")
                elif "alpha" in socket_name or "opacity" in socket_name:
                    usages.add("opacity")
                elif "normal" in socket_name:
                    usages.add("normal")
                elif "emission" in socket_name:
                    usages.add("emissive")
                elif "specular" in socket_name:
                    usages.add("specular")
                continue
            if target.type in {"BUMP", "DISPLACEMENT"} and (
                "height" in socket_name or "distance" in socket_name
            ):
                usages.add("height")
                continue
            pending.extend(
                downstream
                for output in target.outputs
                for downstream in output.links
            )
        return usages

    def _convert_material(self, mat: bpy.types.Material) -> Material:
        """Convert Blender edits or retain an unchanged canonical source graph."""
        _payload, source_owner = self._source_material_context(mat)
        source_graph_unchanged = (
            source_owner is not None
            and self._source_material_graph_is_unchanged(mat)
        )
        name_was_edited = gr2_customization.material_name_was_edited(mat)
        gr2_mat = Material(
            name=(
                source_owner.name
                if (
                    source_owner is not None
                    and not name_was_edited
                )
                else mat.name
            )
        )
        gr2_mat.diffuse_color = tuple(float(value) for value in mat.diffuse_color)
        source_fields = (
            source_owner.extra_fields
            if source_owner is not None
            else {}
        )
        if (
            source_graph_unchanged
            and "maps" in source_fields
            and "texture" in source_fields
        ):
            gr2_mat.maps = copy.deepcopy(source_fields["maps"])
            gr2_mat.texture = copy.deepcopy(source_fields["texture"])
            if mat.use_nodes and mat.node_tree:
                bsdf = mat.node_tree.nodes.get("Principled BSDF")
                if bsdf is None:
                    bsdf = next(
                        (
                            node
                            for node in mat.node_tree.nodes
                            if node.type == "BSDF_PRINCIPLED"
                        ),
                        None,
                    )
                if bsdf is not None:
                    base_color = bsdf.inputs.get("Base Color")
                    if base_color and not base_color.is_linked:
                        gr2_mat.diffuse_color = tuple(base_color.default_value)
                    metallic = bsdf.inputs.get("Metallic")
                    if metallic and not metallic.is_linked:
                        gr2_mat.metallic = float(metallic.default_value)
                    roughness = bsdf.inputs.get("Roughness")
                    if roughness and not roughness.is_linked:
                        gr2_mat.roughness = float(roughness.default_value)
            gr2_mat.emit_scalar_overrides = (
                not self._source_material_is_unchanged(mat)
            )
            return gr2_mat

        if mat.use_nodes and mat.node_tree:
            nodes = mat.node_tree.nodes
            bsdf = nodes.get("Principled BSDF")
            if bsdf is None:
                bsdf = next(
                    (node for node in nodes if node.type == 'BSDF_PRINCIPLED'),
                    None,
                )

            if bsdf:
                base_color_input = bsdf.inputs.get('Base Color')
                if base_color_input and not base_color_input.is_linked:
                    color = base_color_input.default_value
                    gr2_mat.diffuse_color = (
                        color[0],
                        color[1],
                        color[2],
                        color[3],
                    )
                metallic_input = bsdf.inputs.get('Metallic')
                if metallic_input and not metallic_input.is_linked:
                    gr2_mat.metallic = metallic_input.default_value
                roughness_input = bsdf.inputs.get('Roughness')
                if roughness_input and not roughness_input.is_linked:
                    gr2_mat.roughness = roughness_input.default_value

                for node in nodes:
                    if node.type != 'TEX_IMAGE' or not node.image:
                        continue
                    texture_name = self._portable_texture_name(node.image)
                    previous_image = self.texture_images.get(texture_name)
                    if (
                        previous_image is not None
                        and int(previous_image.as_pointer())
                        != int(node.image.as_pointer())
                    ):
                        previous_sources = {
                            (source_id, association.path)
                            for source_id, association in (
                                self._namespaced_owner_associations(
                                    previous_image,
                                    "texture",
                                )
                            )
                        }
                        current_sources = {
                            (source_id, association.path)
                            for source_id, association in (
                                self._namespaced_owner_associations(
                                    node.image,
                                    "texture",
                                )
                            )
                        }
                        if not previous_sources.intersection(current_sources):
                            raise ValueError(
                                f"portable texture name {texture_name!r} is "
                                "used by unrelated Blender images "
                                f"{previous_image.name!r} and {node.image.name!r}"
                            )
                        previous_dirty = bool(
                            getattr(previous_image, "is_dirty", False)
                        )
                        current_dirty = bool(
                            getattr(node.image, "is_dirty", False)
                        )
                        if previous_dirty and current_dirty:
                            raise ValueError(
                                f"both color-space views of imported texture "
                                f"{texture_name!r} contain pixel edits"
                            )
                        if previous_dirty or not current_dirty:
                            continue
                    self.texture_images[texture_name] = node.image
                    for usage in self._image_node_usages(node, bsdf):
                        gr2_mat.texture_maps[usage] = texture_name

        elif not mat.use_nodes:
            gr2_mat.diffuse_color = tuple(mat.diffuse_color)

        if mat.get("gr2_two_sided", False):
            gr2_mat.texture_maps['two_sided'] = "true"
        if mat.get("gr2_applied_texture_name", ""):
            portable = str(mat.get("gr2_applied_texture_name", "")).replace("\\", "/")
            gr2_mat.texture_maps.setdefault('diffuse', portable)
        return gr2_mat
    
    @staticmethod
    def _object_export_delta(obj: bpy.types.Object) -> Matrix:
        """Return object-space edits relative to the completed import state."""
        has_parent = obj.parent is not None
        property_name = (
            gr2_customization.MESH_OBJECT_LOCAL_MATRIX_PROPERTY
            if has_parent
            else gr2_customization.MESH_OBJECT_MATRIX_PROPERTY
        )
        current_matrix = (
            obj.matrix_local.copy()
            if has_parent
            else obj.matrix_world.copy()
        )
        raw = obj.get(property_name)
        if raw is None:
            if str(obj.get("gr2_source_path", "") or ""):
                raise ValueError(
                    f"Imported mesh '{obj.name}' has no object-transform "
                    "baseline; re-import it before lossless export"
                )
            baseline = Matrix.Identity(4)
        else:
            try:
                values = [float(value) for value in raw]
                if len(values) != 16 or not all(
                    math.isfinite(value) for value in values
                ):
                    raise ValueError
                baseline = Matrix(
                    tuple(
                        tuple(values[row * 4 + column] for column in range(4))
                        for row in range(4)
                    )
                )
                baseline.inverted()
            except (TypeError, ValueError, ZeroDivisionError):
                raise ValueError(
                    f"Imported mesh '{obj.name}' has an invalid "
                    "object-transform baseline"
                ) from None
        try:
            delta = current_matrix @ baseline.inverted()
        except (ValueError, ZeroDivisionError):
            raise ValueError(
                f"Mesh '{obj.name}' has a non-invertible object transform"
            ) from None
        identity = Matrix.Identity(4)
        if all(
            math.isclose(
                float(delta[row][column]),
                float(identity[row][column]),
                rel_tol=0.0,
                abs_tol=1.0e-4,
            )
            for row in range(4)
            for column in range(4)
        ):
            return identity
        return delta

    def _coordinate_scale(self, obj: bpy.types.Object) -> float:
        """Return the GR2 unit conversion for this Blender object.

        Imported objects keep Granny-space coordinates in their data and carry
        the import unit conversion on the object. Cancel that conversion before
        applying the requested export scale so import/export is idempotent.
        """
        imported_scale = float(obj.get("gr2_import_scale", 1.0))
        return self.export_scale * imported_scale
    def _coordinate_rotation(self, obj: bpy.types.Object) -> float:
        """Return the axis conversion, reversing any recorded import rotation."""
        if "gr2_rotate_x" in obj:
            return -float(obj["gr2_rotate_x"])
        return self.rotate_x
    def _configure_art_tool_info(self, objects: List[bpy.types.Object]):
        """Describe the same units and basis used for exported coordinates."""
        if not math.isfinite(self.export_scale) or self.export_scale <= 0.0:
            raise ValueError("Export scale must be a finite positive value")
        rotations = {
            round(self._coordinate_rotation(obj), 6)
            for obj in objects
        }
        if len(rotations) > 1:
            raise ValueError(
                "Exported objects use incompatible GR2 axis conversions; "
                "export each basis separately"
            )
        rotation = next(iter(rotations), self.rotate_x)
        right = self._rotate_position(Vector((1.0, 0.0, 0.0)), rotation)
        up = self._rotate_position(Vector((0.0, 0.0, 1.0)), rotation)
        back = self._rotate_position(Vector((0.0, -1.0, 0.0)), rotation)
        self.gr2_data.units_per_meter = self.export_scale
        self.gr2_data.right_vector = tuple(right)
        self.gr2_data.up_vector = tuple(up)
        self.gr2_data.back_vector = tuple(back)

    @staticmethod
    def _matrix_to_gr2_transform(
        local_matrix: Matrix,
        coordinate_scale: float,
    ) -> Transform:
        """Decompose a Blender column-vector affine matrix into Granny components."""
        loc, rot, _scale = local_matrix.decompose()
        loc *= coordinate_scale

        # Preserve the complete factor, including off-diagonal shear.  Blender's
        # linear matrix is L = R * S; Granny stores R and S and emits transpose(L)
        # when constructing its row-vector 4x4 representation.
        rotation_matrix = rot.to_matrix()
        scale_shear = rotation_matrix.inverted() @ local_matrix.to_3x3()
        return Transform(
            flags=7,
            position=(loc.x, loc.y, loc.z),
            orientation=(rot.x, rot.y, rot.z, rot.w),
            scale_shear=[
                [float(scale_shear[row][column]) for column in range(3)]
                for row in range(3)
            ],
        )






    def _source_skeleton_context(
        self,
        obj: bpy.types.Object,
    ) -> Tuple[
        Optional[gr2_customization.CustomizationPayload],
        Optional[gr2_customization.OwnerAssociation],
    ]:
        payload = gr2_customization.payload_from_owner(
            obj,
            decoded_by_raw=self._customization_payload_cache,
        )
        skeleton_owners = (
            [
                owner
                for owner in payload.owners
                if owner.kind == "skeleton"
            ]
            if payload is not None
            else []
        )
        if len(skeleton_owners) > 1:
            raise gr2_customization.CustomizationError(
                "skeletons",
                "armature owns multiple source skeleton associations",
            )
        return payload, skeleton_owners[0] if skeleton_owners else None

    def _source_skeleton_lod_type(
        self,
        obj: bpy.types.Object,
    ) -> Optional[int]:
        _payload, owner = self._source_skeleton_context(obj)
        if owner is None:
            return None
        lod_type = owner.extra_fields.get("lod_type")
        return int(lod_type) if lod_type is not None else None

    def _ordered_bone_records(
        self,
        obj: bpy.types.Object,
        payload: Optional[gr2_customization.CustomizationPayload],
        skeleton_owner: Optional[gr2_customization.OwnerAssociation],
    ) -> List[
        Tuple[
            bpy.types.Bone,
            Optional[gr2_customization.OwnerAssociation],
        ]
    ]:
        bones = list(getattr(getattr(obj, "data", None), "bones", ()) or ())
        if payload is None or skeleton_owner is None:
            return [(bone, None) for bone in bones]

        prefix = f"{skeleton_owner.path}.bones["
        source_records: List[
            Tuple[
                int,
                int,
                bpy.types.Bone,
                gr2_customization.OwnerAssociation,
            ]
        ] = []
        created_records: List[
            Tuple[
                int,
                bpy.types.Bone,
                Optional[gr2_customization.OwnerAssociation],
            ]
        ] = []
        claimed_indices: Dict[int, str] = {}
        for current_index, bone in enumerate(bones):
            candidates = [
                owner
                for source_id, owner in (
                    self._namespaced_owner_associations(bone, "bone")
                )
                if source_id == payload.source_id
                and owner.path.startswith(prefix)
                and owner.path.endswith("]")
            ]
            if len(candidates) > 1:
                raise gr2_customization.CustomizationError(
                    f"armatures[{obj.name}].bones[{bone.name}]",
                    "bone owns multiple source associations for this skeleton",
                )
            if not candidates:
                created_records.append((current_index, bone, None))
                continue
            owner = candidates[0]
            token = owner.path[len(prefix):-1]
            try:
                source_index = int(token)
            except ValueError as exc:
                raise gr2_customization.CustomizationError(
                    owner.path,
                    "invalid source bone index",
                ) from exc
            previous = claimed_indices.get(source_index)
            if previous is not None:
                raise gr2_customization.CustomizationError(
                    owner.path,
                    f"source bone index is already owned by {previous!r}",
                )
            claimed_indices[source_index] = str(bone.name)
            source_records.append(
                (source_index, current_index, bone, owner)
            )

        source_records.sort(key=lambda item: (item[0], item[1]))
        created_records.sort(key=lambda item: item[0])
        return [
            (bone, owner)
            for _source_index, _current_index, bone, owner in source_records
        ] + [
            (bone, owner)
            for _current_index, bone, owner in created_records
        ]

    def _can_preserve_source_bones(self, obj: bpy.types.Object) -> bool:
        baseline = obj.get(
            gr2_customization.ARMATURE_STATE_FINGERPRINT_PROPERTY,
            "",
        )
        if (
            not isinstance(baseline, str)
            or not baseline
            or baseline != gr2_customization.armature_state_fingerprint(obj)
        ):
            return False
        coordinate_scale, coordinate_rotation = (
            self._source_coordinate_context(
                obj,
                self._coordinate_scale(obj),
                self._coordinate_rotation(obj),
            )
        )
        _cosine, _sine, identity = self._similarity_components(
            coordinate_scale,
            coordinate_rotation,
        )
        return identity

    @staticmethod
    def _source_transform(value: Mapping[str, object]) -> Transform:
        return Transform(
            flags=int(value["flags"]),
            position=tuple(float(item) for item in value["position"]),
            orientation=tuple(
                float(item) for item in value["orientation"]
            ),
            scale_shear=[
                [float(item) for item in row]
                for row in value["scale_shear"]
            ],
        )

    def _export_skeletons(self, armatures: List[bpy.types.Object]):
        """Export armatures as skeletons."""
        for obj in armatures:
            skeleton = self._convert_armature(obj)
            self.armature_map[obj] = len(self.gr2_data.skeletons)
            self.gr2_data.skeletons.append(skeleton)

    def _convert_armature(self, obj: bpy.types.Object) -> Skeleton:
        """Convert one Blender armature, retaining stable source bone identity."""
        raw_armature_matrix = obj.get(
            gr2_customization.ARMATURE_OBJECT_MATRIX_PROPERTY
        )
        if raw_armature_matrix is None:
            baseline_matrix = Matrix.Identity(4)
        else:
            try:
                values = [float(value) for value in raw_armature_matrix]
                if len(values) != 16 or not all(
                    math.isfinite(value) for value in values
                ):
                    raise ValueError
                baseline_matrix = Matrix(
                    tuple(
                        tuple(values[row * 4 + column] for column in range(4))
                        for row in range(4)
                    )
                )
            except (TypeError, ValueError):
                raise ValueError(
                    f"Armature '{obj.name}' has an invalid object-transform baseline"
                ) from None
        try:
            armature_delta = obj.matrix_world.copy() @ baseline_matrix.inverted()
        except (ValueError, ZeroDivisionError):
            raise ValueError(
                f"Armature '{obj.name}' has a non-invertible object transform"
            ) from None
        identity = Matrix.Identity(4)
        if any(
            not math.isclose(
                float(armature_delta[row][column]),
                float(identity[row][column]),
                rel_tol=0.0,
                abs_tol=1.0e-4,
            )
            for row in range(4)
            for column in range(4)
        ):
            raise ValueError(
                f"Armature '{obj.name}' has unsupported Object-mode transforms; "
                "apply the edit to its root bones before export"
            )
        payload, skeleton_owner = self._source_skeleton_context(obj)
        records = self._ordered_bone_records(
            obj,
            payload,
            skeleton_owner,
        )
        preserve_source = self._can_preserve_source_bones(obj)
        imported_name = obj.get(
            gr2_customization.SOURCE_SKELETON_IMPORTED_NAME_PROPERTY,
            None,
        )
        skeleton_name = (
            skeleton_owner.name
            if (
                skeleton_owner is not None
                and isinstance(imported_name, str)
                and str(obj.name) == imported_name
            )
            else obj.name
        )
        skeleton = Skeleton(
            name=skeleton_name,
            lod_type=self._source_skeleton_lod_type(obj),
        )
        bone_index_map = {
            str(bone.name): index
            for index, (bone, _owner) in enumerate(records)
        }
        self._armature_bone_indices[obj] = bone_index_map

        for bone, source_owner in records:
            skeleton.bones.append(
                self._convert_bone(
                    bone,
                    self._coordinate_scale(obj),
                    self._coordinate_rotation(obj),
                    source_owner=source_owner,
                    preserve_source=preserve_source,
                )
            )

        for index, (bone, _source_owner) in enumerate(records):
            if bone.parent:
                skeleton.bones[index].parent_index = bone_index_map.get(
                    bone.parent.name,
                    -1,
                )

        print(
            f"BlenderGR2rs: Exported skeleton '{obj.name}' "
            f"with {len(skeleton.bones)} bones"
        )
        return skeleton

    def _convert_bone(
        self,
        bone: bpy.types.Bone,
        coordinate_scale: float,
        coordinate_rotation: float,
        *,
        source_owner: Optional[gr2_customization.OwnerAssociation] = None,
        preserve_source: bool = False,
    ) -> Bone:
        """Convert a Blender bone or reuse an unchanged native bind record."""
        imported_name = bone.get(
            gr2_customization.SOURCE_BONE_IMPORTED_NAME_PROPERTY,
            None,
        )
        bone_name = (
            source_owner.name
            if (
                source_owner is not None
                and isinstance(imported_name, str)
                and str(bone.name) == imported_name
            )
            else bone.name
        )
        gr2_bone = Bone(name=bone_name)
        source_fields = (
            source_owner.extra_fields
            if source_owner is not None
            else {}
        )
        if (
            preserve_source
            and all(
                field_name in source_fields
                for field_name in (
                    "local_transform",
                    "inverse_world_4x4",
                    "lod_error",
                )
            )
        ):
            gr2_bone.local_transform = self._source_transform(
                source_fields["local_transform"]
            )
            gr2_bone.inverse_world_transform = [
                [float(item) for item in row]
                for row in source_fields["inverse_world_4x4"]
            ]
            gr2_bone.lod_error = float(source_fields["lod_error"])
            return gr2_bone

        # Blender uses column-vector matrices while Granny stores the equivalent
        # affine transform for row-vector math. The native writer performs the
        # final transpose into Granny's 4x4 representation.
        if bone.parent:
            local_matrix = (
                bone.parent.matrix_local.inverted()
                @ bone.matrix_local
            )
        else:
            local_matrix = bone.matrix_local.copy()
            if abs(coordinate_rotation) >= 0.001:
                local_matrix = (
                    Matrix.Rotation(
                        math.radians(coordinate_rotation),
                        4,
                        "X",
                    )
                    @ local_matrix
                )

        gr2_bone.local_transform = self._matrix_to_gr2_transform(
            local_matrix,
            coordinate_scale,
        )
        return gr2_bone


    
    def _export_meshes(self, mesh_objects: List[bpy.types.Object]):
        """Export mesh objects"""
        for obj in mesh_objects:
            mesh_data = self._convert_mesh(obj)
            if mesh_data:
                self.mesh_map[obj] = len(self.gr2_data.meshes)
                self.gr2_data.meshes.append(mesh_data)
    
    @staticmethod
    def _source_mesh_context(
        obj: bpy.types.Object,
    ) -> Tuple[
        Optional[gr2_customization.CustomizationPayload],
        Optional[gr2_customization.OwnerAssociation],
    ]:
        payload = gr2_customization.payload_from_owner(obj)
        mesh_owners = (
            [owner for owner in payload.owners if owner.kind == "mesh"]
            if payload is not None
            else []
        )
        if len(mesh_owners) > 1:
            raise gr2_customization.CustomizationError(
                "meshes",
                "mesh object owns multiple source mesh associations",
            )
        return payload, mesh_owners[0] if mesh_owners else None


    def _source_mesh_bone_bindings(
        self,
        obj: bpy.types.Object,
        armature: Optional[bpy.types.Object],
    ) -> List[Dict[str, object]]:
        """Resolve persisted native BoneBindings against the current skeleton."""
        payload, source_owner = self._source_mesh_context(obj)
        source_bindings = (
            source_owner.extra_fields.get("bone_bindings", [])
            if source_owner is not None
            else []
        )
        if not source_bindings:
            return []
        if armature is None:
            owner_path = source_owner.path if source_owner is not None else "meshes"
            return [
                {
                    "bone_name": str(binding["bone_name"]),
                    "obb_min": [float(value) for value in binding["obb_min"]],
                    "obb_max": [float(value) for value in binding["obb_max"]],
                    "triangle_indices": [
                        int(value) for value in binding["triangle_indices"]
                    ],
                    "owner_path": owner_path,
                }
                for binding in source_bindings
            ]


        bones = list(
            getattr(getattr(armature, "data", None), "bones", ()) or ()
        )
        exported_indices = self._armature_bone_indices.get(
            armature,
            {
                str(bone.name): index
                for index, bone in enumerate(bones)
            },
        )
        bone_indices_by_name: Dict[str, List[int]] = {}
        source_indices_to_target: Dict[int, List[int]] = {}
        for bone in bones:
            target_index = exported_indices.get(str(bone.name))
            if target_index is None:
                continue
            bone_indices_by_name.setdefault(str(bone.name), []).append(
                target_index
            )
            if payload is None:
                continue
            for source_id, bone_owner in (
                self._namespaced_owner_associations(bone, "bone")
            ):
                if source_id != payload.source_id:
                    continue
                marker = ".bones["
                source_index = None
                if marker in bone_owner.path and bone_owner.path.endswith("]"):
                    try:
                        source_index = int(
                            bone_owner.path.rsplit(marker, 1)[1][:-1]
                        )
                    except ValueError:
                        source_index = None
                if source_index is not None:
                    source_indices_to_target.setdefault(
                        source_index,
                        [],
                    ).append(target_index)
        try:
            stored_indices = [
                int(value)
                for value in obj.get(
                    "gr2_mesh_binding_bone_indices",
                    (),
                )
            ]
        except (TypeError, ValueError):
            stored_indices = []

        owner_path = (
            source_owner.path
            if source_owner is not None
            else "meshes"
        )
        result: List[Dict[str, object]] = []
        for binding_index, binding in enumerate(source_bindings):
            bone_name = str(binding["bone_name"])
            identity_matches = (
                source_indices_to_target.get(stored_indices[binding_index], [])
                if binding_index < len(stored_indices)
                else []
            )
            if len(identity_matches) > 1:
                raise gr2_customization.CustomizationError(
                    f"{owner_path}.bone_bindings[{binding_index}].bone_name",
                    "source bone identity is ambiguous in the exported skeleton",
                )
            if identity_matches:
                skeleton_index = identity_matches[0]
            else:
                name_matches = bone_indices_by_name.get(bone_name, [])
                if len(name_matches) != 1:
                    detail = (
                        "is ambiguous"
                        if name_matches
                        else "is not present"
                    )
                    raise gr2_customization.CustomizationError(
                        f"{owner_path}.bone_bindings[{binding_index}].bone_name",
                        f"bone {bone_name!r} {detail} in the exported skeleton",
                    )
                skeleton_index = name_matches[0]
            result.append(
                {
                    "bone_name": bone_name,
                    "skeleton_index": int(skeleton_index),
                    "obb_min": [
                        float(value)
                        for value in binding["obb_min"]
                    ],
                    "obb_max": [
                        float(value)
                        for value in binding["obb_max"]
                    ],
                    "triangle_indices": [
                        int(value)
                        for value in binding["triangle_indices"]
                    ],
                    "owner_path": owner_path,
                }
            )
        return result

    @staticmethod
    def _transform_source_binding_bounds(
        obj: bpy.types.Object,
        bindings: List[Dict[str, object]],
        coordinate_scale: float,
        coordinate_rotation: float,
    ) -> List[Dict[str, object]]:
        """Apply the same source-to-output linear transform as mesh positions."""
        if not bindings:
            return []
        import_rotation = float(obj.get("gr2_rotate_x", 0.0))
        net_rotation = math.fmod(
            import_rotation + coordinate_rotation,
            360.0,
        )
        if abs(net_rotation) < 1.0e-9:
            cos_r = 1.0
            sin_r = 0.0
        else:
            radians = math.radians(net_rotation)
            cos_r = math.cos(radians)
            sin_r = math.sin(radians)

        result: List[Dict[str, object]] = []
        for binding in bindings:
            minimum = binding["obb_min"]
            maximum = binding["obb_max"]
            out_min = [math.inf, math.inf, math.inf]
            out_max = [-math.inf, -math.inf, -math.inf]
            for x in (minimum[0], maximum[0]):
                for y in (minimum[1], maximum[1]):
                    for z in (minimum[2], maximum[2]):
                        transformed = (
                            float(x) * coordinate_scale,
                            (
                                float(y) * cos_r
                                - float(z) * sin_r
                            )
                            * coordinate_scale,
                            (
                                float(y) * sin_r
                                + float(z) * cos_r
                            )
                            * coordinate_scale,
                        )
                        for axis, value in enumerate(transformed):
                            out_min[axis] = min(out_min[axis], value)
                            out_max[axis] = max(out_max[axis], value)
            transformed_binding = dict(binding)
            transformed_binding["obb_min"] = out_min
            transformed_binding["obb_max"] = out_max
            result.append(transformed_binding)
        return result


    @staticmethod
    def _validate_source_binding_triangle_indices(
        bindings: List[Dict[str, object]],
        triangle_count: int,
    ) -> None:
        for binding_index, binding in enumerate(bindings):
            owner_path = str(binding.get("owner_path", "meshes"))
            for index_index, triangle_index in enumerate(
                binding["triangle_indices"]
            ):
                if triangle_index >= triangle_count:
                    raise gr2_customization.CustomizationError(
                        f"{owner_path}.bone_bindings[{binding_index}]."
                        f"triangle_indices[{index_index}]",
                        f"index {triangle_index} is out of range for "
                        f"{triangle_count} triangles",
                    )

    def _can_preserve_source_binding_bounds(
        self,
        obj: bpy.types.Object,
        coordinate_scale: float,
        coordinate_rotation: float,
        object_delta: Matrix,
    ) -> bool:
        identity = Matrix.Identity(4)
        if any(
            not math.isclose(
                float(object_delta[row][column]),
                float(identity[row][column]),
                rel_tol=0.0,
                abs_tol=1.0e-4,
            )
            for row in range(4)
            for column in range(4)
        ):
            return False
        baseline = obj.get(
            gr2_customization.MESH_STATE_FINGERPRINT_PROPERTY,
            "",
        )
        if (
            not isinstance(baseline, str)
            or not baseline
            or baseline != gr2_customization.mesh_state_fingerprint(obj)
        ):
            return False
        import_rotation = float(obj.get("gr2_rotate_x", 0.0))
        net_rotation = math.fmod(import_rotation + coordinate_rotation, 360.0)
        if (
            not math.isclose(
                coordinate_scale,
                1.0,
                rel_tol=0.0,
                abs_tol=1.0e-9,
            )
            or not math.isclose(
                net_rotation,
                0.0,
                rel_tol=0.0,
                abs_tol=1.0e-9,
            )
        ):
            return False
        for modifier in getattr(obj, "modifiers", ()) or ():
            if (
                str(getattr(modifier, "type", "")) != "ARMATURE"
                and bool(getattr(modifier, "show_viewport", True))
            ):
                return False
        return True
    def _can_reuse_source_vertex_data(
        self,
        obj: bpy.types.Object,
        coordinate_scale: float,
        coordinate_rotation: float,
        object_delta: Matrix,
    ) -> bool:
        baseline = obj.get(
            gr2_customization.MESH_GEOMETRY_FINGERPRINT_PROPERTY,
            "",
        )
        if (
            not isinstance(baseline, str)
            or not baseline
            or baseline != gr2_customization.mesh_geometry_fingerprint(obj)
        ):
            return False
        return not any(
            str(getattr(modifier, "type", "")) != "ARMATURE"
            and bool(getattr(modifier, "show_viewport", True))
            for modifier in getattr(obj, "modifiers", ()) or ()
        )


    @staticmethod
    def _recompute_binding_bounds(
        gr2_mesh: MeshData,
        *,
        rigid: bool,
    ) -> List[Dict[str, object]]:
        binding_count = len(gr2_mesh.bone_bindings)
        influenced_vertices: List[Set[int]] = [
            set() for _index in range(binding_count)
        ]
        if rigid and binding_count:
            influenced_vertices[0].update(range(len(gr2_mesh.positions)))
        elif not rigid:
            for vertex_index, (indices, weights) in enumerate(
                zip(gr2_mesh.bone_indices, gr2_mesh.bone_weights)
            ):
                for binding_index, weight in zip(indices, weights):
                    if (
                        float(weight) > 0.0
                        and 0 <= int(binding_index) < binding_count
                    ):
                        influenced_vertices[int(binding_index)].add(
                            vertex_index
                        )

        triangles = [
            tuple(int(index) for index in gr2_mesh.indices[offset:offset + 3])
            for offset in range(0, len(gr2_mesh.indices), 3)
        ]
        result: List[Dict[str, object]] = []
        for vertices in influenced_vertices:
            if vertices:
                minimum = [math.inf, math.inf, math.inf]
                maximum = [-math.inf, -math.inf, -math.inf]
                for vertex_index in vertices:
                    position = gr2_mesh.positions[vertex_index]
                    for axis in range(3):
                        value = float(position[axis])
                        if not math.isfinite(value):
                            raise ValueError(
                                f"Mesh '{gr2_mesh.name}' contains a "
                                "non-finite binding position"
                            )
                        minimum[axis] = min(minimum[axis], value)
                        maximum[axis] = max(maximum[axis], value)
                triangle_indices = [
                    triangle_index
                    for triangle_index, triangle in enumerate(triangles)
                    if any(index in vertices for index in triangle)
                ]
            else:
                minimum = [0.0, 0.0, 0.0]
                maximum = [0.0, 0.0, 0.0]
                triangle_indices = []
            result.append(
                {
                    "obb_min": minimum,
                    "obb_max": maximum,
                    "triangle_indices": triangle_indices,
                }
            )
        return result


    @staticmethod
    def _source_null_material_triangles(
        obj: bpy.types.Object,
        current_material_indices: List[int],
    ) -> Set[int]:
        """Return unchanged source triangles whose material binding was null."""
        raw = obj.get("gr2_source_material_layout", "")
        if not isinstance(raw, str) or not raw:
            return set()
        try:
            layout = json.loads(raw)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ValueError(
                f"Mesh '{obj.name}' has invalid gr2_source_material_layout JSON"
            ) from exc
        if not isinstance(layout, dict) or layout.get("version") != 2:
            raise ValueError(
                f"Mesh '{obj.name}' has unsupported source material layout"
            )
        triangle_count = len(current_material_indices)
        try:
            source_triangle_count = int(
                obj.get("gr2_triangle_count", -1)
            )
        except (TypeError, ValueError):
            source_triangle_count = -1
        if source_triangle_count != triangle_count:
            return set()

        baseline_slot_count = layout.get(
            "baseline_material_slot_count",
            None,
        )
        if (
            isinstance(baseline_slot_count, bool)
            or not isinstance(baseline_slot_count, int)
            or baseline_slot_count < 0
        ):
            raise ValueError(
                f"Mesh '{obj.name}' source material layout "
                "baseline_material_slot_count must be a nonnegative integer"
            )
        if (
            baseline_slot_count == 0
            and len(obj.data.materials) > 0
        ):
            return set()

        raw_null_indices = layout.get("null_binding_indices", [])
        raw_groups = layout.get("groups", [])
        baseline_material_indices = layout.get(
            "baseline_material_indices",
            [],
        )
        if (
            not isinstance(raw_null_indices, list)
            or not isinstance(raw_groups, list)
            or not isinstance(baseline_material_indices, list)
            or len(baseline_material_indices) != triangle_count
        ):
            raise ValueError(
                f"Mesh '{obj.name}' has malformed source material layout"
            )
        null_indices = set()
        for index, value in enumerate(raw_null_indices):
            if isinstance(value, bool) or not isinstance(value, int):
                raise ValueError(
                    f"Mesh '{obj.name}' source material layout "
                    f"null_binding_indices[{index}] must be an integer"
                )
            null_indices.add(value)

        result: Set[int] = set()
        for group_index, group in enumerate(raw_groups):
            if not isinstance(group, dict):
                raise ValueError(
                    f"Mesh '{obj.name}' source material layout "
                    f"groups[{group_index}] must be an object"
                )
            try:
                material_index = int(group["material_index"])
                tri_first = int(group["tri_first"])
                tri_count = int(group["tri_count"])
            except (KeyError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"Mesh '{obj.name}' source material layout "
                    f"groups[{group_index}] is malformed"
                ) from exc
            if material_index not in null_indices:
                continue
            if tri_first < 0 or tri_count < 0:
                raise ValueError(
                    f"Mesh '{obj.name}' source material layout "
                    f"groups[{group_index}] has a negative triangle range"
                )
            for triangle_index in range(
                tri_first,
                min(tri_first + tri_count, triangle_count),
            ):
                baseline_index = baseline_material_indices[triangle_index]
                if (
                    isinstance(baseline_index, bool)
                    or not isinstance(baseline_index, int)
                ):
                    raise ValueError(
                        f"Mesh '{obj.name}' source material layout "
                        f"baseline_material_indices[{triangle_index}] "
                        "must be an integer"
                    )
                current_index = current_material_indices[triangle_index]
                if current_index != baseline_index:
                    continue
                materials = obj.data.materials
                if current_index < 0 or current_index >= len(materials):
                    continue
                current_material = materials[current_index]
                if (
                    current_material is not None
                    and current_material.get(
                        gr2_customization.NULL_MATERIAL_PROPERTY,
                        False,
                    )
                ):
                    result.add(triangle_index)
        return result

    def _convert_mesh(self, obj: bpy.types.Object) -> Optional[MeshData]:
        """Convert Blender mesh to GR2 mesh data"""
        # Evaluate non-skinning modifiers, but never bake the current armature
        # pose into geometry that is also exported with bone weights.
        armature_modifier = next(
            (modifier for modifier in obj.modifiers if modifier.type == 'ARMATURE'),
            None,
        )
        armature_was_visible = (
            bool(armature_modifier.show_viewport)
            if armature_modifier is not None
            else False
        )
        depsgraph = self.context.evaluated_depsgraph_get()
        mesh = None
        has_visible_non_armature_modifier = any(
            modifier.type != 'ARMATURE' and bool(modifier.show_viewport)
            for modifier in obj.modifiers
        )
        if not has_visible_non_armature_modifier:
            mesh = obj.data.copy()
            self._temporary_meshes.append(mesh)
        else:
            eval_obj = None
            evaluated_mesh = None
            mesh_registered = False
            try:
                if armature_modifier is not None:
                    armature_modifier.show_viewport = False
                    depsgraph.update()
                eval_obj = obj.evaluated_get(depsgraph)
                evaluated_mesh = eval_obj.to_mesh()
                mesh = evaluated_mesh.copy() if evaluated_mesh is not None else None
                if mesh is not None:
                    self._temporary_meshes.append(mesh)
                    mesh_registered = True
            finally:
                try:
                    if eval_obj is not None and evaluated_mesh is not None:
                        eval_obj.to_mesh_clear()
                finally:
                    if armature_modifier is not None:
                        armature_modifier.show_viewport = armature_was_visible
                        depsgraph.update()
                    if mesh is not None and not mesh_registered:
                        try:
                            bpy.data.meshes.remove(mesh)
                        except (ReferenceError, RuntimeError):
                            pass
        
        if mesh is None:
            return None
        
        _mesh_payload, source_mesh_owner = self._source_mesh_context(obj)
        imported_name = obj.get(
            gr2_customization.SOURCE_MESH_IMPORTED_NAME_PROPERTY,
            None,
        )
        mesh_name = (
            source_mesh_owner.name
            if (
                source_mesh_owner is not None
                and isinstance(imported_name, str)
                and str(obj.name) == imported_name
            )
            else obj.data.name
        )
        gr2_mesh = MeshData(name=mesh_name)
        bound_armature = (
            armature_modifier.object
            if armature_modifier and armature_modifier.object
            else obj.parent if obj.parent and obj.parent.type == 'ARMATURE' else None
        )
        gr2_mesh.skeleton_index = self.armature_map.get(bound_armature, -1)
        source_bone_bindings = self._source_mesh_bone_bindings(
            obj,
            bound_armature if self.export_skeletons else None,
        )
        
        # Preserve already-triangular faces verbatim, including intentional
        # zero-area triangles that a BMesh roundtrip would discard.
        if any(polygon.loop_total != 3 for polygon in mesh.polygons):
            bm = bmesh.new()
            bm.from_mesh(mesh)
            bmesh.ops.triangulate(bm, faces=bm.faces[:])
            bm.to_mesh(mesh)
            bm.free()
        
        mesh.calc_loop_triangles()
        source_null_material_triangles = (
            self._source_null_material_triangles(
                obj,
                [
                    int(triangle.material_index)
                    for triangle in mesh.loop_triangles
                ],
            )
            if self.export_materials
            else set()
        )
        
        uv_layers = list(mesh.uv_layers)
        active_uv_index = 0
        if mesh.uv_layers and mesh.uv_layers.active:
            for index, layer in enumerate(uv_layers):
                if layer == mesh.uv_layers.active:
                    active_uv_index = index
                    break
        color_layers = list(mesh.color_attributes)
        try:
            imported_color_semantics = json.loads(
                str(mesh.get("gr2_color_layer_semantics_json", "{}"))
            )
            if not isinstance(imported_color_semantics, dict):
                imported_color_semantics = {}
        except (TypeError, ValueError):
            imported_color_semantics = {}
        color_layer_semantics = []
        for index, layer in enumerate(color_layers):
            semantic = imported_color_semantics.get(str(layer.name))
            if semantic not in {"diffuse", "specular"}:
                semantic = (
                    "specular"
                    if "specular" in str(layer.name).casefold()
                    else "diffuse"
                    if index == 0
                    else "specular"
                )
            color_layer_semantics.append(semantic)
        if len(color_layers) > 2:
            raise ValueError(
                f"Mesh '{obj.name}' has {len(color_layers)} color layers; "
                "GR2 export supports diffuse and specular color channels"
            )
        for layer in color_layers:
            expected_count = (
                len(mesh.vertices)
                if layer.domain == "POINT"
                else len(mesh.loops)
                if layer.domain == "CORNER"
                else -1
            )
            if (
                layer.data_type not in {"FLOAT_COLOR", "BYTE_COLOR"}
                or expected_count < 0
                or len(layer.data) != expected_count
            ):
                raise ValueError(
                    f"Mesh '{obj.name}' color layer {layer.name!r} must use "
                    "POINT or CORNER FLOAT_COLOR/BYTE_COLOR data"
                )

        def direction_attribute(name: str):
            attribute = mesh.attributes.get(name)
            if attribute is None:
                return None
            expected_count = (
                len(mesh.vertices)
                if attribute.domain == "POINT"
                else len(mesh.loops)
                if attribute.domain == "CORNER"
                else -1
            )
            if (
                attribute.data_type != "FLOAT_VECTOR"
                or expected_count < 0
                or len(attribute.data) != expected_count
            ):
                print(
                    "BlenderGR2rs: Ignoring invalid direction attribute "
                    f"{name!r} on '{obj.name}'"
                )
                return None
            return attribute

        normal_attribute = direction_attribute(_GR2_NORMAL_ATTRIBUTE)
        normal_baseline_attribute = direction_attribute(
            _GR2_NORMAL_BASELINE_ATTRIBUTE
        )
        raw_tangent_attribute = mesh.attributes.get(_GR2_TANGENT_ATTRIBUTE)
        raw_binormal_attribute = mesh.attributes.get(_GR2_BINORMAL_ATTRIBUTE)
        tangent_attribute = direction_attribute(_GR2_TANGENT_ATTRIBUTE)
        binormal_attribute = direction_attribute(_GR2_BINORMAL_ATTRIBUTE)
        tangent_source_state = str(
            obj.data.get(_GR2_TANGENT_SOURCE_PROPERTY, "")
        )
        binormal_source_state = str(
            obj.data.get(_GR2_BINORMAL_SOURCE_PROPERTY, "")
        )
        computed_tangent_frame = False
        calculated_tangents = False
        if (
            raw_tangent_attribute is None
            and raw_binormal_attribute is None
            and not tangent_source_state
            and not binormal_source_state
            and uv_layers
        ):
            active_uv_data = uv_layers[active_uv_index].data
            valid_uv_basis = bool(mesh.loop_triangles)
            for triangle in mesh.loop_triangles:
                first, second, third = triangle.loops
                uv0 = active_uv_data[first].uv
                uv1 = active_uv_data[second].uv
                uv2 = active_uv_data[third].uv
                determinant = (
                    (float(uv1.x) - float(uv0.x))
                    * (float(uv2.y) - float(uv0.y))
                    - (float(uv1.y) - float(uv0.y))
                    * (float(uv2.x) - float(uv0.x))
                )
                if not math.isfinite(determinant) or abs(determinant) <= 1.0e-12:
                    valid_uv_basis = False
                    break
            if valid_uv_basis:
                try:
                    mesh.calc_tangents(
                        uvmap=uv_layers[active_uv_index].name
                    )
                    calculated_tangents = True
                    computed_tangent_frame = all(
                        all(
                            math.isfinite(float(component))
                            for component in loop.tangent
                        )
                        and sum(
                            float(component) * float(component)
                            for component in loop.tangent
                        )
                        > 1.0e-12
                        for loop in mesh.loops
                    )
                except (RuntimeError, ValueError) as exc:
                    print(
                        "BlenderGR2rs: Tangent generation skipped for "
                        f"'{obj.name}': {exc}"
                    )
            if not computed_tangent_frame:
                print(
                    "BlenderGR2rs: Tangent generation omitted for "
                    f"'{obj.name}': UV basis is degenerate or non-finite"
                )


        def direction_value(
            attribute,
            loop,
            live_value=None,
            editable_baseline=None,
        ):
            if attribute is None:
                return live_value
            value_index = (
                loop.vertex_index
                if attribute.domain == "POINT"
                else loop.index
            )
            source_value = Vector(attribute.data[value_index].vector)
            if live_value is not None and editable_baseline is not None:
                baseline_index = (
                    loop.vertex_index
                    if editable_baseline.domain == "POINT"
                    else loop.index
                )
                baseline_value = Vector(
                    editable_baseline.data[baseline_index].vector
                )
                if (
                    baseline_value.length_squared > 1.0e-20
                    and live_value.length_squared > 1.0e-20
                    and (
                        baseline_value.normalized() - live_value.normalized()
                    ).length
                    > 3.0e-3
                ):
                    return live_value
                return source_value
            if (
                live_value is not None
                and source_value.length_squared > 1.0e-20
                and live_value.length_squared > 1.0e-20
                and (
                    source_value.normalized() - live_value.normalized()
                ).length
                > 3.0e-3
            ):
                return live_value
            return source_value

        object_delta = self._mesh_object_deltas.get(obj)
        if object_delta is None:
            object_delta = self._object_export_delta(obj)
        object_linear = object_delta.to_3x3()
        reverse_winding = object_linear.determinant() < 0.0
        try:
            normal_delta = object_linear.inverted().transposed()
        except (ValueError, ZeroDivisionError):
            raise ValueError(
                f"Mesh '{obj.name}' has a non-invertible object transform"
            ) from None
        coordinate_scale = self._coordinate_scale(obj)
        coordinate_rotation = self._coordinate_rotation(obj)
        rigid_bind_inverse = None
        if bool(obj.get("gr2_rigid_bind_pose_applied", False)):
            raw_bind_matrix = obj.get("gr2_rigid_bind_matrix4x4")
            try:
                bind_values = [float(value) for value in raw_bind_matrix]
                if len(bind_values) != 16 or not all(
                    math.isfinite(value) for value in bind_values
                ):
                    raise ValueError
                bind_matrix = Matrix(
                    tuple(
                        tuple(bind_values[row * 4 + column] for column in range(4))
                        for row in range(4)
                    )
                ).transposed()
                rigid_bind_inverse = bind_matrix.inverted()
            except (TypeError, ValueError, ZeroDivisionError):
                raise ValueError(
                    f"Rigid mesh '{obj.name}' has an invalid bind matrix"
                ) from None

        def export_position(coordinate) -> Vector:
            converted = self._rotate_position(
                object_delta @ Vector(coordinate),
                coordinate_rotation,
            )
            if rigid_bind_inverse is not None:
                converted = rigid_bind_inverse @ converted
            return converted * coordinate_scale

        preserve_source_vertex_data = self._can_reuse_source_vertex_data(
            obj,
            coordinate_scale,
            coordinate_rotation,
            object_delta,
        )
        shape_keys = getattr(mesh, "shape_keys", None)
        if len(getattr(shape_keys, "key_blocks", ()) or ()) > 1:
            raise ValueError(
                f"Mesh '{obj.name}' has Blender shape keys; GR2 shape-key "
                "authoring is not supported"
            )
        try:
            source_morph_target_count = int(
                obj.get("gr2_source_morph_target_count", 0)
            )
        except (TypeError, ValueError):
            source_morph_target_count = 0
        if source_morph_target_count > 0 and not preserve_source_vertex_data:
            raise ValueError(
                f"Mesh '{obj.name}' contains {source_morph_target_count} "
                "native morph targets; base geometry edits would discard them"
            )
        if str(obj.get("gr2_source_path", "") or "") and not preserve_source_vertex_data:
            raise ValueError(
                f"Imported mesh '{obj.name}' has topology-changing modifiers "
                "or topology edits; export is rejected because native vertex "
                "components and topology maps cannot be rebuilt without data loss"
            )
        preserve_source_geometry = self._can_preserve_source_binding_bounds(
            obj,
            coordinate_scale,
            coordinate_rotation,
            object_delta,
        )
        if (
            source_morph_target_count > 0
            and preserve_source_vertex_data
            and not preserve_source_geometry
        ):
            raise ValueError(
                f"Mesh '{obj.name}' contains native morph targets; "
                "object/coordinate transforms that change source geometry "
                "cannot preserve those morphs safely"
            )
        preserve_source_binding_bounds = bool(source_bone_bindings) and (
            preserve_source_geometry
        )
        if preserve_source_binding_bounds:
            self._validate_source_binding_triangle_indices(
                source_bone_bindings,
                len(mesh.loop_triangles),
            )

        if preserve_source_vertex_data and source_mesh_owner is not None:
            source_mesh_index = gr2_customization.owner_index(
                source_mesh_owner.path,
                "mesh",
            )
            source_path = str(obj.get("gr2_source_path", "") or "")
            if source_mesh_index is not None and source_path:
                gr2_mesh.source_vertex_data_path = source_path
                gr2_mesh.source_vertex_data_mesh_index = source_mesh_index
                source_sha256 = str(
                    obj.get("gr2_source_content_sha256", "") or ""
                )
                if not source_sha256:
                    raise ValueError(
                        f"Imported mesh '{obj.name}' has no source content "
                        "identity for native data reuse"
                    )
                gr2_mesh.source_vertex_data_sha256 = source_sha256
        vertex_map: Dict[Tuple, int] = {}
        source_vertex_indices: List[int] = []
        uv_layer_values: List[List[Optional[Tuple[float, float]]]] = [
            [] for _ in uv_layers
        ]
        color_layer_values: List[
            List[Optional[Tuple[float, float, float, float]]]
        ] = [[] for _ in color_layers]

        def rounded_tuple(values):
            return tuple(round(float(value), 8) for value in values)

        # Export loop vertices. GR2 vertices need one UV per exported vertex, so
        # Blender vertices must be split at UV/normal/color seams.
        for tri in mesh.loop_triangles:
            triangle_indices: List[int] = []
            for loop_index in tri.loops:
                loop = mesh.loops[loop_index]
                source_index = int(loop.vertex_index)
                vert = mesh.vertices[source_index]
                pos_vec = export_position(vert.co)
                try:
                    live_normal = Vector(loop.normal)
                except Exception:
                    live_normal = Vector(vert.normal)
                normal_source = direction_value(
                    normal_attribute,
                    loop,
                    live_normal,
                    normal_baseline_attribute,
                )
                normal_source = normal_delta @ normal_source
                if normal_source.length_squared > 1.0e-20:
                    normal_source.normalize()
                normal_vec = self._rotate_position(
                    normal_source,
                    coordinate_rotation,
                )
                tangent_source = direction_value(tangent_attribute, loop)
                binormal_source = direction_value(binormal_attribute, loop)
                if computed_tangent_frame:
                    tangent_source = Vector(loop.tangent)
                    binormal_source = (
                        Vector(loop.normal).cross(tangent_source)
                        * float(loop.bitangent_sign)
                        * (-1.0 if self.flip_uv_v else 1.0)
                    )
                if tangent_source is not None:
                    tangent_source = object_linear @ tangent_source
                    if tangent_source.length_squared > 1.0e-20:
                        tangent_source.normalize()
                if binormal_source is not None:
                    binormal_source = object_linear @ binormal_source
                    if binormal_source.length_squared > 1.0e-20:
                        binormal_source.normalize()
                tangent_vec = (
                    self._rotate_position(
                        tangent_source,
                        coordinate_rotation,
                    )
                    if tangent_source is not None
                    else None
                )
                binormal_vec = (
                    self._rotate_position(
                        binormal_source,
                        coordinate_rotation,
                    )
                    if binormal_source is not None
                    else None
                )

                loop_uvs: List[Tuple[float, float]] = []
                for layer in uv_layers:
                    uv = layer.data[loop.index].uv
                    loop_uvs.append(self._flip_uv((uv[0], uv[1])))
                loop_colors: List[Tuple[float, float, float, float]] = []
                for layer in color_layers:
                    value_index = (
                        loop.vertex_index
                        if layer.domain == "POINT"
                        else loop.index
                    )
                    color = layer.data[value_index].color
                    loop_colors.append(
                        tuple(float(color[index]) for index in range(4))
                    )

                key = (
                    source_index,
                    rounded_tuple(pos_vec),
                    rounded_tuple(normal_vec),
                    (
                        (
                            float(tangent_vec.x),
                            float(tangent_vec.y),
                            float(tangent_vec.z),
                        )
                        if tangent_vec is not None
                        else None
                    ),
                    (
                        (
                            float(binormal_vec.x),
                            float(binormal_vec.y),
                            float(binormal_vec.z),
                        )
                        if binormal_vec is not None
                        else None
                    ),
                    tuple(rounded_tuple(uv) for uv in loop_uvs),
                    tuple(rounded_tuple(color) for color in loop_colors),
                )
                export_index = vertex_map.get(key)
                if export_index is None:
                    export_index = len(gr2_mesh.positions)
                    vertex_map[key] = export_index
                    source_vertex_indices.append(source_index)
                    gr2_mesh.positions.append((pos_vec.x, pos_vec.y, pos_vec.z))
                    gr2_mesh.normals.append((normal_vec.x, normal_vec.y, normal_vec.z))
                    if tangent_vec is not None:
                        gr2_mesh.tangents.append(
                            (tangent_vec.x, tangent_vec.y, tangent_vec.z)
                        )
                    if binormal_vec is not None:
                        gr2_mesh.binormals.append(
                            (binormal_vec.x, binormal_vec.y, binormal_vec.z)
                        )
                    if loop_uvs:
                        for layer_index, uv in enumerate(loop_uvs):
                            uv_layer_values[layer_index].append(uv)
                    else:
                        gr2_mesh.uvs.append((0.0, 0.0))
                    for layer_index, color in enumerate(loop_colors):
                        color_layer_values[layer_index].append(color)
                triangle_indices.append(export_index)

            if reverse_winding:
                triangle_indices[1], triangle_indices[2] = (
                    triangle_indices[2],
                    triangle_indices[1],
                )
            gr2_mesh.indices.extend(triangle_indices)
            gr2_mesh.material_slot_indices.append(
                int(tri.material_index)
                if tri.material_index < len(obj.data.materials)
                else -1
            )

            if tri.index in source_null_material_triangles:
                gr2_mesh.material_indices.append(-1)
                continue

            if tri.material_index < len(obj.data.materials):
                mat = obj.data.materials[tri.material_index]
                if self._is_null_material_binding(mat):
                    gr2_mesh.material_indices.append(-1)
                    continue
                if mat in self.material_map:
                    gr2_mesh.material_indices.append(self.material_map[mat])
                else:
                    gr2_mesh.material_indices.append(-1)
            else:
                gr2_mesh.material_indices.append(-1)

        referenced_vertices = set(source_vertex_indices)
        for source_index, vert in enumerate(mesh.vertices):
            if source_index in referenced_vertices:
                continue
            pos_vec = export_position(vert.co)
            live_normal = Vector(vert.normal)
            if (
                normal_attribute is not None
                and normal_attribute.domain == "POINT"
            ):
                normal_source = Vector(
                    normal_attribute.data[source_index].vector
                )
                if normal_baseline_attribute is None and (
                    normal_source.length_squared > 1.0e-20
                    and live_normal.length_squared > 1.0e-20
                    and (
                        normal_source.normalized() - live_normal.normalized()
                    ).length
                    > 3.0e-3
                ):
                    normal_source = live_normal
            else:
                normal_source = live_normal
            normal_source = normal_delta @ normal_source
            if normal_source.length_squared > 1.0e-20:
                normal_source.normalize()
            normal_vec = self._rotate_position(
                normal_source,
                coordinate_rotation,
            )
            gr2_mesh.positions.append(tuple(pos_vec))
            gr2_mesh.normals.append(tuple(normal_vec))
            source_vertex_indices.append(source_index)

            needs_tangent = bool(gr2_mesh.tangents) or (
                tangent_attribute is not None
                and tangent_attribute.domain == "POINT"
            )
            needs_binormal = bool(gr2_mesh.binormals) or (
                binormal_attribute is not None
                and binormal_attribute.domain == "POINT"
            )
            fallback_axis = (
                Vector((1.0, 0.0, 0.0))
                if abs(normal_source.x) < 0.9
                else Vector((0.0, 1.0, 0.0))
            )
            fallback_tangent = normal_source.cross(fallback_axis)
            if fallback_tangent.length_squared <= 1.0e-20:
                fallback_tangent = Vector((0.0, 0.0, 1.0))
            fallback_tangent.normalize()
            if needs_tangent:
                tangent_source = (
                    Vector(tangent_attribute.data[source_index].vector)
                    if tangent_attribute is not None
                    and tangent_attribute.domain == "POINT"
                    else fallback_tangent
                )
                tangent_source = object_linear @ tangent_source
                if tangent_source.length_squared > 1.0e-20:
                    tangent_source.normalize()
                gr2_mesh.tangents.append(
                    tuple(
                        self._rotate_position(
                            tangent_source,
                            coordinate_rotation,
                        )
                    )
                )
            if needs_binormal:
                binormal_source = (
                    Vector(binormal_attribute.data[source_index].vector)
                    if binormal_attribute is not None
                    and binormal_attribute.domain == "POINT"
                    else normal_source.cross(fallback_tangent)
                )
                binormal_source = object_linear @ binormal_source
                if binormal_source.length_squared > 1.0e-20:
                    binormal_source.normalize()
                gr2_mesh.binormals.append(
                    tuple(
                        self._rotate_position(
                            binormal_source,
                            coordinate_rotation,
                        )
                    )
                )
            if uv_layer_values:
                for layer in uv_layer_values:
                    layer.append(None)
            else:
                gr2_mesh.uvs.append(None)
            for layer_index, layer in enumerate(color_layers):
                if layer.domain == "POINT":
                    color = layer.data[source_index].color
                    value = tuple(float(color[index]) for index in range(4))
                else:
                    value = None
                color_layer_values[layer_index].append(value)

        if (
            preserve_source_vertex_data
            and len(source_vertex_indices) == len(mesh.vertices)
            and set(source_vertex_indices) == set(range(len(mesh.vertices)))
        ):
            order = sorted(
                range(len(source_vertex_indices)),
                key=source_vertex_indices.__getitem__,
            )
            old_to_new = {
                old_index: new_index
                for new_index, old_index in enumerate(order)
            }
            gr2_mesh.positions = [gr2_mesh.positions[index] for index in order]
            gr2_mesh.normals = [gr2_mesh.normals[index] for index in order]
            if gr2_mesh.tangents:
                gr2_mesh.tangents = [
                    gr2_mesh.tangents[index] for index in order
                ]
            if gr2_mesh.binormals:
                gr2_mesh.binormals = [
                    gr2_mesh.binormals[index] for index in order
                ]
            if gr2_mesh.uvs:
                gr2_mesh.uvs = [gr2_mesh.uvs[index] for index in order]
            uv_layer_values = [
                [layer[index] for index in order]
                for layer in uv_layer_values
            ]
            color_layer_values = [
                [layer[index] for index in order]
                for layer in color_layer_values
            ]
            gr2_mesh.indices = [
                old_to_new[index] for index in gr2_mesh.indices
            ]
            source_vertex_indices = list(range(len(mesh.vertices)))
        if preserve_source_vertex_data:
            gr2_mesh.source_vertex_indices = source_vertex_indices

        gr2_mesh.color_layers = color_layer_values
        gr2_mesh.color_layer_semantics = color_layer_semantics
        source_diffuse_count = int(
            mesh.get("gr2_source_diffuse_color_count", 0)
        )
        source_specular_count = int(
            mesh.get("gr2_source_specular_color_count", 0)
        )
        current_diffuse_count = color_layer_semantics.count("diffuse")
        current_specular_count = color_layer_semantics.count("specular")
        exposed_diffuse_count = min(
            source_diffuse_count,
            1 if source_specular_count > 0 else 2,
        )
        exposed_specular_count = min(source_specular_count, 1)
        gr2_mesh.removed_color_components = [
            *(
                f"diffuse:{index}"
                for index in range(
                    current_diffuse_count,
                    exposed_diffuse_count,
                )
            ),
            *(
                f"specular:{index}"
                for index in range(
                    current_specular_count,
                    exposed_specular_count,
                )
            ),
        ]

        if calculated_tangents and hasattr(mesh, "free_tangents"):
            mesh.free_tangents()

        if uv_layer_values:
            # GR2 has no active-layer marker; channel zero is the conventional
            # primary UV set used by importers. Preserve Blender's active layer
            # by serializing it first while retaining every additional layer.
            gr2_mesh.uv_layers = [
                uv_layer_values[active_uv_index],
                *(
                    layer for index, layer in enumerate(uv_layer_values)
                    if index != active_uv_index
                ),
            ]
            gr2_mesh.uvs = gr2_mesh.uv_layers[0]
        gr2_mesh.material_bindings = [
            (
                self.material_map[material]
                if material is not None and material in self.material_map
                else -1
            )
            for material in obj.data.materials
        ]
        
        
        if bound_armature is not None and self.export_skeletons:
            if str(obj.get("gr2_mesh_type", "")).upper() == "RIGID":
                self._export_rigid_binding(
                    obj,
                    gr2_mesh,
                    bound_armature,
                    source_bone_bindings,
                    preserve_source_binding_bounds,
                )
            else:
                self._export_skinning(
                    obj,
                    mesh,
                    gr2_mesh,
                    bound_armature,
                    source_vertex_indices,
                    source_bone_bindings,
                    preserve_source_binding_bounds,
                )
        elif source_bone_bindings:
            if not preserve_source_binding_bounds:
                owner_path = str(
                    source_bone_bindings[0].get("owner_path", "meshes")
                )
                raise gr2_customization.CustomizationError(
                    f"{owner_path}.bone_bindings",
                    "cannot preserve unbound bone bounds after mesh geometry changed",
                )
            gr2_mesh.bone_binding_names = [
                str(binding["bone_name"]) for binding in source_bone_bindings
            ]
            gr2_mesh.bone_binding_bounds = [
                {
                    "obb_min": list(binding["obb_min"]),
                    "obb_max": list(binding["obb_max"]),
                    "triangle_indices": list(binding["triangle_indices"]),
                }
                for binding in source_bone_bindings
            ]
        
        # The evaluated mesh was copied before restoring modifier visibility.
        
        print(f"BlenderGR2rs: Exported mesh '{obj.name}' with {len(gr2_mesh.positions)} vertices, "
              f"{len(gr2_mesh.indices) // 3} triangles")
        
        return gr2_mesh
    
    def _export_rigid_binding(
        self,
        obj: bpy.types.Object,
        gr2_mesh: MeshData,
        armature: bpy.types.Object,
        source_bindings: List[Dict[str, object]],
        preserve_source_bounds: bool,
    ) -> None:
        """Emit a structural rigid binding without manufacturing skin streams."""
        if source_bindings:
            if len(source_bindings) != 1:
                raise ValueError(
                    f"Rigid mesh '{obj.name}' owns "
                    f"{len(source_bindings)} source bone bindings"
                )
            binding_index = int(source_bindings[0]["skeleton_index"])
            bounds = source_bindings[0]
        else:
            try:
                binding_index = int(
                    obj.get("gr2_rigid_binding_bone_index", -1)
                )
            except (TypeError, ValueError):
                binding_index = -1
            bounds = None

        bone_count = len(getattr(armature.data, "bones", ()) or ())
        if binding_index < 0 or binding_index >= bone_count:
            raise ValueError(
                f"Rigid mesh '{obj.name}' has no valid source bone binding"
            )
        gr2_mesh.bone_bindings = [binding_index]
        gr2_mesh.bone_binding_names = [
            str(source_bindings[0]["bone_name"])
            if source_bindings
            else str(armature.data.bones[binding_index].name)
        ]
        if preserve_source_bounds and bounds is not None:
            gr2_mesh.bone_binding_bounds = [
                {
                    "obb_min": list(bounds["obb_min"]),
                    "obb_max": list(bounds["obb_max"]),
                    "triangle_indices": list(
                        bounds["triangle_indices"]
                    ),
                }
            ]
        else:
            gr2_mesh.bone_binding_bounds = self._recompute_binding_bounds(
                gr2_mesh,
                rigid=True,
            )

    def _export_skinning(
        self, 
        obj: bpy.types.Object, 
        mesh: bpy.types.Mesh, 
        gr2_mesh: MeshData,
        armature: bpy.types.Object,
        source_vertex_indices: Optional[List[int]] = None,
        source_bindings: Optional[List[Dict[str, object]]] = None,
        preserve_source_bounds: bool = False,
    ):
        """Export vertex bone weights"""
        source_vertex_indices = source_vertex_indices or list(range(len(mesh.vertices)))

        # Mesh palettes must target the same source-stable order emitted above.
        bone_name_to_index = self._armature_bone_indices.get(
            armature,
            {
                str(bone.name): index
                for index, bone in enumerate(armature.data.bones)
            },
        )
        
        # Group index to bone index
        group_to_bone: Dict[int, int] = {}
        for vg in obj.vertex_groups:
            if vg.name in bone_name_to_index:
                group_to_bone[vg.index] = bone_name_to_index[vg.name]
        
        # GR2 stores u8 vertex indices into a mesh-local bone palette. Build that
        # palette from the retained top-four influences instead of narrowing the
        # armature-global bone ordinal.
        vertex_influences = []
        used_bones = set()
        for source_index in source_vertex_indices:
            weighted_bones = [
                (group_to_bone[group.group], group.weight)
                for group in mesh.vertices[source_index].groups
                if group.group in group_to_bone and group.weight > 0.001
            ]
            weighted_bones.sort(key=lambda item: item[1], reverse=True)
            weighted_bones = weighted_bones[:4]
            vertex_influences.append(weighted_bones)
            used_bones.update(bone_index for bone_index, _weight in weighted_bones)

        source_bindings = source_bindings or []
        palette = [
            int(binding["skeleton_index"])
            for binding in source_bindings
        ]
        palette_set = set(palette)
        palette.extend(
            bone_index
            for bone_index in sorted(used_bones)
            if bone_index not in palette_set
        )
        if len(palette) > 256:
            raise ValueError(
                f"Mesh '{obj.name}' uses {len(palette)} bones; GR2 supports "
                "at most 256 bone bindings per mesh"
            )
        palette_index: Dict[int, int] = {}
        for local_index, skeleton_index in enumerate(palette):
            palette_index.setdefault(skeleton_index, local_index)
        gr2_mesh.bone_bindings = palette
        gr2_mesh.bone_binding_names = [
            *[str(binding["bone_name"]) for binding in source_bindings],
            *[
                str(armature.data.bones[bone_index].name)
                for bone_index in palette[len(source_bindings):]
            ],
        ]

        for weighted_bones in vertex_influences:
            bone_indices = [
                palette_index[bone_index]
                for bone_index, _weight in weighted_bones
            ]
            bone_weights = [weight for _bone_index, weight in weighted_bones]
            total = sum(bone_weights)
            if total > 0:
                bone_weights = [weight / total for weight in bone_weights]
            while len(bone_indices) < 4:
                bone_indices.append(0)
                bone_weights.append(0.0)
            gr2_mesh.bone_indices.append(bone_indices)
            gr2_mesh.bone_weights.append(bone_weights)
        if (
            preserve_source_bounds
            and len(source_bindings) == len(palette)
        ):
            gr2_mesh.bone_binding_bounds = [
                {
                    "obb_min": list(binding["obb_min"]),
                    "obb_max": list(binding["obb_max"]),
                    "triangle_indices": list(
                        binding["triangle_indices"]
                    ),
                }
                for binding in source_bindings
            ]
        else:
            gr2_mesh.bone_binding_bounds = self._recompute_binding_bounds(
                gr2_mesh,
                rigid=False,
            )
    
    @staticmethod
    def _animation_key_document(key: AnimationKey) -> Dict[str, object]:
        value = key.value
        if isinstance(value, (tuple, list)):
            value = [float(component) for component in value]
        else:
            value = float(value)
        return {"time": float(key.time), "value": value}

    def _route_action_customization(
        self,
        action: bpy.types.Action,
        armature: bpy.types.Object,
        animation: Animation,
        target_animation_index: int,
    ):
        payload = gr2_customization.payload_from_owner(
            action,
            f"actions[{action.name}].customization",
        )
        if payload is None:
            return
        animation_owners = [
            owner
            for owner in payload.owners
            if owner.kind == "animation"
        ]
        if len(animation_owners) != 1:
            raise gr2_customization.CustomizationError(
                "animations",
                "an exported action must own exactly one source animation",
            )
        animation_owner = animation_owners[0]
        imported_name = action.get(
            gr2_customization.SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY,
            None,
        )
        animation.name = (
            animation_owner.name
            if (
                isinstance(imported_name, str)
                and str(action.name) == imported_name
            )
            else action.name
        )
        animation.skeleton_index = -1
        edit_state = gr2_customization.action_edit_state(action)
        source_animation_index = gr2_customization.owner_index(
            animation_owner.path,
            "animation",
        )
        raw_group_indices = (
            gr2_customization._animation_group_indices(payload).get(
                source_animation_index,
                [],
            )
            if source_animation_index is not None
            else []
        )
        unresolved_source_groups = len(raw_group_indices) < len(
            animation_owner.extra_fields.get("track_group_indices", ())
        )
        owner_by_path = {owner.path: owner for owner in payload.owners}
        source_track_name_remap: Dict[str, str] = {}
        for bone in getattr(getattr(armature, "data", None), "bones", ()):
            for bone_source_id, bone_owner in (
                self._namespaced_owner_associations(bone, "bone")
            ):
                if (
                    bone_source_id == payload.source_id
                    and bone_owner.name
                ):
                    source_track_name_remap[bone_owner.name] = bone.name
        raw_source_bone_names = armature.get(
            gr2_customization.SOURCE_BONE_NAMES_PROPERTY,
            "",
        )
        if raw_source_bone_names:
            try:
                decoded_source_bone_names = json.loads(
                    raw_source_bone_names
                )
            except (TypeError, ValueError, json.JSONDecodeError) as exc:
                raise gr2_customization.CustomizationError(
                    f"armatures[{armature.name}]."
                    f"{gr2_customization.SOURCE_BONE_NAMES_PROPERTY}",
                    "source bone name table is invalid JSON",
                ) from exc
            if (
                not isinstance(decoded_source_bone_names, list)
                or any(
                    not isinstance(name, str)
                    for name in decoded_source_bone_names
                )
            ):
                raise gr2_customization.CustomizationError(
                    f"armatures[{armature.name}]."
                    f"{gr2_customization.SOURCE_BONE_NAMES_PROPERTY}",
                    "source bone name table must be an array of strings",
                )
            source_bone_names = set(decoded_source_bone_names)
        else:
            source_bone_names = set(source_track_name_remap)
        current_bone_names = {
            str(bone.name)
            for bone in getattr(getattr(armature, "data", None), "bones", ())
        }
        current_source_skeleton_names = {
            owner.name
            for source_id, owner in (
                self._namespaced_owner_associations(armature, "skeleton")
            )
            if source_id == payload.source_id and owner.name
        }
        source_skeleton_names = {
            owner.name
            for candidate in self.armature_map
            for source_id, owner in (
                self._namespaced_owner_associations(candidate, "skeleton")
            )
            if source_id == payload.source_id and owner.name
        }
        has_source_skeleton_identity = bool(
            current_source_skeleton_names
        )
        source_track_names = {
            source_track_name_remap.get(owner.name, owner.name)
            for owner in payload.owners
            if owner.kind == "track"
            and ".transform_tracks[" in owner.path
        }
        def source_number(
            property_name: str,
            *,
            positive: bool = False,
        ) -> Optional[float]:
            raw = action.get(property_name, None)
            if raw is None:
                return None
            try:
                value = float(raw)
            except (OverflowError, TypeError, ValueError) as exc:
                raise gr2_customization.CustomizationError(
                    f"actions[{action.name}].{property_name}",
                    "must be a finite numeric value",
                ) from exc
            if not math.isfinite(value) or (positive and value <= 0.0):
                raise gr2_customization.CustomizationError(
                    f"actions[{action.name}].{property_name}",
                    (
                        "must be a finite positive value"
                        if positive
                        else "must be a finite numeric value"
                    ),
                )
            return value

        source_fps = source_number("gr2_fps", positive=True)
        source_import_scale = source_number(
            "gr2_import_scale",
            positive=True,
        )
        source_import_rotation = source_number("gr2_rotate_x")
        try:
            current_import_scale = float(
                armature.get("gr2_import_scale", 1.0)
            )
            coordinate_scale = self._coordinate_scale(armature)
            coordinate_rotation = self._coordinate_rotation(armature)
        except (OverflowError, TypeError, ValueError) as exc:
            raise gr2_customization.CustomizationError(
                f"armatures[{armature.name}].gr2_import_scale",
                "import coordinate properties must be finite numbers",
            ) from exc
        if (
            not math.isfinite(current_import_scale)
            or current_import_scale <= 0.0
            or not math.isfinite(coordinate_scale)
        ):
            raise gr2_customization.CustomizationError(
                f"armatures[{armature.name}].gr2_import_scale",
                "must be a finite positive value",
            )
        if not math.isfinite(coordinate_rotation):
            raise gr2_customization.CustomizationError(
                f"armatures[{armature.name}].gr2_rotate_x",
                "must be a finite numeric value",
            )
        scene_fps = float(self.context.scene.render.fps)
        metadata_scale, metadata_rotation = self._source_coordinate_context(
            armature,
            coordinate_scale,
            coordinate_rotation,
            import_rotation=source_import_rotation,
        )
        source_contexts = self._source_similarity_contexts.setdefault(
            payload.source_id,
            [],
        )
        if (metadata_scale, metadata_rotation) not in source_contexts:
            source_contexts.append((metadata_scale, metadata_rotation))
        transform_context_dirty = (
            source_fps is None
            or source_import_scale is None
            or source_import_rotation is None
            or not math.isclose(source_fps, scene_fps)
            or not math.isclose(
                source_import_scale,
                current_import_scale,
            )
            or not math.isclose(coordinate_scale, 1.0)
            or not math.isclose(
                coordinate_rotation + source_import_rotation,
                0.0,
                abs_tol=1.0e-6,
            )
        )
        action_edited_bones = set(edit_state.edited_bones)
        driven_bone_names: Set[str] = set()
        animation_data = getattr(armature, "animation_data", None)
        for driver in getattr(animation_data, "drivers", ()) or ():
            data_path = str(getattr(driver, "data_path", ""))
            marker = 'pose.bones["'
            if marker not in data_path:
                continue
            start = data_path.find(marker) + len(marker)
            end = data_path.find('"]', start)
            if end > start:
                driven_bone_names.add(data_path[start:end])
        constrained_bone_names = {
            pose_bone.name
            for pose_bone in getattr(getattr(armature, "pose", None), "bones", ())
            if len(getattr(pose_bone, "constraints", ())) > 0
        }
        if (
            edit_state.regenerate_all
            or transform_context_dirty
            or unresolved_source_groups
        ):
            action_edited_bones.update(source_track_names)
            action_edited_bones.update(
                track.bone_name
                for track in animation.tracks
            )
        edited_bone_names = (
            action_edited_bones
            | driven_bone_names
            | constrained_bone_names
        )
        sampled_tracks = {
            track.bone_name: track
            for track in animation.tracks
            if track.bone_name in edited_bone_names
        }
        consumed_sampled_tracks: Set[str] = set()
        animation.source_id = payload.source_id
        animation.owner_routes.setdefault(
            animation_owner.path,
            [],
        ).append(f"animations[{target_animation_index}]")
        animation.explicit_track_groups = True

        groups: List[Dict[str, object]] = []
        for source_group_index in raw_group_indices:
            source_group_path = f"track_groups[{int(source_group_index)}]"
            group_owner = owner_by_path.get(source_group_path)
            if group_owner is None or group_owner.kind != "group":
                raise gr2_customization.CustomizationError(
                    source_group_path,
                    "animation references a missing track group",
                )
            if (
                group_owner.name in source_skeleton_names
                and group_owner.name not in current_source_skeleton_names
            ):
                continue
            local_group_index = len(groups)
            group_extra = group_owner.extra_fields
            group_document: Dict[str, object] = {
                "name": group_owner.name,
                "flags": int(group_extra.get("flags", 0)),
                "initial_placement": copy.deepcopy(
                    group_extra.get(
                        "initial_placement",
                        {
                            "flags": 0,
                            "position": [0.0, 0.0, 0.0],
                            "orientation": [0.0, 0.0, 0.0, 1.0],
                            "scale_shear": [
                                [1.0, 0.0, 0.0],
                                [0.0, 1.0, 0.0],
                                [0.0, 0.0, 1.0],
                            ],
                        },
                    )
                ),
                "transform_lod_errors": copy.deepcopy(
                    group_extra.get("transform_lod_errors", [])
                ),
                "loop_translation": copy.deepcopy(
                    group_extra.get("loop_translation", [0.0, 0.0, 0.0])
                ),
                "periodic_loop": copy.deepcopy(
                    group_extra.get("periodic_loop")
                ),
                "transform_tracks": [],
                "vector_tracks": [],
                "text_tracks": [],
            }
            animation.owner_routes.setdefault(
                source_group_path,
                [],
            ).append(f"track_groups[{local_group_index}]")

            for track_owner in payload.owners:
                if not track_owner.path.startswith(f"{source_group_path}."):
                    continue
                if ".transform_tracks[" in track_owner.path:
                    tracks = group_document["transform_tracks"]
                    target_track_index = len(tracks)
                    mapped_track_name = source_track_name_remap.get(
                        track_owner.name
                    )
                    source_track_is_bone = (
                        track_owner.name in source_bone_names
                    )
                    if (
                        mapped_track_name is None
                        and source_track_is_bone
                        and has_source_skeleton_identity
                    ):
                        raise gr2_customization.CustomizationError(
                            f"{track_owner.path}.name",
                            f"source bone '{track_owner.name}' was deleted",
                        )
                    track_name = mapped_track_name or track_owner.name
                    if (
                        source_track_is_bone
                        and track_name not in current_bone_names
                    ):
                        raise gr2_customization.CustomizationError(
                            f"{track_owner.path}.name",
                            f"source bone '{track_owner.name}' was deleted",
                        )
                    track_document: Dict[str, object] = {
                        "name": track_name,
                        "flags": int(track_owner.extra_fields["flags"]),
                    }
                    sampled = sampled_tracks.get(track_name)
                    sampled_used = False
                    for (
                        channel,
                        key_field,
                        raw_field,
                        sampled_field,
                    ) in (
                        (
                            "position",
                            "position_keys",
                            "raw_position_curve",
                            "position_keys",
                        ),
                        (
                            "orientation",
                            "rotation_keys",
                            "raw_orientation_curve",
                            "rotation_keys",
                        ),
                        (
                            "scale_shear",
                            "scale_keys",
                            "raw_scale_shear_curve",
                            "scale_keys",
                        ),
                    ):
                        action_curve_dirty = (
                            edit_state.regenerate_all
                            or transform_context_dirty
                            or track_name in driven_bone_names
                            or track_name in constrained_bone_names
                            or (
                                track_name,
                                channel,
                            ) in edit_state.edited_curves
                            or (
                                track_name,
                                "other",
                            ) in edit_state.edited_curves
                        )
                        owner_curve_dirty = (
                            track_owner.path,
                            channel,
                        ) in edit_state.edited_owner_curves
                        if action_curve_dirty:
                            if sampled is None:
                                raise gr2_customization.CustomizationError(
                                    f"{track_owner.path}.name",
                                    f"armature has no pose bone '{track_name}'",
                                )
                            track_document[key_field] = [
                                self._animation_key_document(key)
                                for key in getattr(sampled, sampled_field)
                            ]
                            sampled_used = True
                        else:
                            track_document[key_field] = copy.deepcopy(
                                track_owner.extra_fields[key_field]
                            )
                        if (
                            raw_field in track_owner.extra_fields
                            and not action_curve_dirty
                            and not owner_curve_dirty
                        ):
                            track_document[raw_field] = copy.deepcopy(
                                track_owner.extra_fields[raw_field]
                            )
                    tracks.append(track_document)
                    if sampled_used:
                        consumed_sampled_tracks.add(track_name)
                    target_component = "transform_tracks"
                elif ".vector_tracks[" in track_owner.path:
                    tracks = group_document["vector_tracks"]
                    target_track_index = len(tracks)
                    vector_keys = track_owner.extra_fields.get("keys", [])
                    track_document = {
                        "name": track_owner.name,
                        "track_key": int(
                            track_owner.extra_fields.get("track_key", 0)
                        ),
                        "dimension": int(
                            track_owner.extra_fields.get("dimension", 1)
                        ),
                        "keys": copy.deepcopy(vector_keys),
                    }
                    if (
                        "raw_value_curve" in track_owner.extra_fields
                        and (
                            track_owner.path,
                            "value",
                        ) not in edit_state.edited_owner_curves
                    ):
                        track_document["raw_value_curve"] = copy.deepcopy(
                            track_owner.extra_fields["raw_value_curve"]
                        )
                    tracks.append(track_document)
                    target_component = "vector_tracks"
                elif ".text_tracks[" in track_owner.path:
                    tracks = group_document["text_tracks"]
                    target_track_index = len(tracks)
                    text_entries = track_owner.extra_fields.get("entries", [])
                    tracks.append(
                        {
                            "name": track_owner.name,
                            "entries": copy.deepcopy(text_entries),
                        }
                    )
                    target_component = "text_tracks"
                else:
                    continue
                animation.owner_routes.setdefault(
                    track_owner.path,
                    [],
                ).append(
                    f"track_groups[{local_group_index}]."
                    f"{target_component}[{target_track_index}]"
                )
            groups.append(
                self._similarity_group_metadata(
                    group_document,
                    metadata_scale,
                    metadata_rotation,
                )
            )
        unmatched_track_names = sorted(
            set(sampled_tracks) - consumed_sampled_tracks
        )
        if unmatched_track_names:
            if not groups:
                groups.append(
                    {
                        "name": animation.name,
                        "flags": 0,
                        "initial_placement": {
                            "flags": 0,
                            "position": [0.0, 0.0, 0.0],
                            "orientation": [0.0, 0.0, 0.0, 1.0],
                            "scale_shear": [
                                [1.0, 0.0, 0.0],
                                [0.0, 1.0, 0.0],
                                [0.0, 0.0, 1.0],
                            ],
                        },
                        "transform_lod_errors": [],
                        "loop_translation": [0.0, 0.0, 0.0],
                        "periodic_loop": None,
                        "transform_tracks": [],
                        "vector_tracks": [],
                        "text_tracks": [],
                    }
                )
            transform_groups = [
                group
                for group in groups
                if group["transform_tracks"]
            ]
            if len(groups) == 1:
                target_group = groups[0]
            elif len(transform_groups) == 1:
                target_group = transform_groups[0]
            else:
                raise gr2_customization.CustomizationError(
                    f"{animation_owner.path}.track_group_indices",
                    "new sampled bone tracks have an ambiguous source group",
                )
            target_tracks = target_group["transform_tracks"]
            for track_name in unmatched_track_names:
                sampled = sampled_tracks[track_name]
                target_tracks.append(
                    {
                        "name": track_name,
                        "flags": 0,
                        "position_keys": [
                            self._animation_key_document(key)
                            for key in sampled.position_keys
                        ],
                        "rotation_keys": [
                            self._animation_key_document(key)
                            for key in sampled.rotation_keys
                        ],
                        "scale_keys": [
                            self._animation_key_document(key)
                            for key in sampled.scale_keys
                        ],
                    }
                )
        animation.track_groups = groups

    def _export_animations(self, armatures: List[bpy.types.Object]):
        """Export animations from armatures."""
        source_targets: Dict[Tuple[str, str], int] = {}
        for obj in armatures:
            for action in bpy.data.actions:
                if self.action_names and action.name not in self.action_names:
                    continue
                if not self._is_action_compatible(obj, action):
                    continue
                animation = self._convert_action(obj, action)
                if animation is None:
                    continue

                provisional_index = len(self.gr2_data.animations)
                self._route_action_customization(
                    action,
                    obj,
                    animation,
                    provisional_index,
                )
                animation_paths = [
                    path
                    for path in animation.owner_routes
                    if path.startswith("animations[")
                ]
                source_key = (
                    (animation.source_id, animation_paths[0])
                    if animation.source_id and len(animation_paths) == 1
                    else None
                )
                existing_index = (
                    source_targets.get(source_key)
                    if source_key is not None
                    else None
                )
                if existing_index is None:
                    target_index = len(self.gr2_data.animations)
                    self.gr2_data.animations.append(animation)
                    if source_key is not None:
                        source_targets[source_key] = target_index
                    target_animation = animation
                else:
                    target_index = existing_index
                    target_animation = self.gr2_data.animations[target_index]
                    scalar_fields = (
                        "name",
                        "duration",
                        "time_step",
                        "oversampling",
                        "default_loop_count",
                        "flags",
                    )
                    if any(
                        getattr(target_animation, field_name)
                        != getattr(animation, field_name)
                        for field_name in scalar_fields
                    ):
                        raise gr2_customization.CustomizationError(
                            animation_paths[0],
                            "source animation fragments disagree",
                        )
                    group_offset = len(target_animation.track_groups)
                    target_animation.track_groups.extend(
                        animation.track_groups
                    )
                    target_animation.tracks.extend(animation.tracks)
                    for source_path, relative_targets in (
                        animation.owner_routes.items()
                    ):
                        merged_targets = target_animation.owner_routes.setdefault(
                            source_path,
                            [],
                        )
                        for relative_target in relative_targets:
                            if relative_target.startswith("animations["):
                                mapped_target = f"animations[{target_index}]"
                            elif relative_target.startswith("track_groups["):
                                closing = relative_target.find("]")
                                local_index = int(
                                    relative_target[
                                        len("track_groups["):closing
                                    ]
                                )
                                mapped_target = (
                                    f"track_groups[{group_offset + local_index}]"
                                    f"{relative_target[closing + 1:]}"
                                )
                            else:
                                mapped_target = relative_target
                            if mapped_target not in merged_targets:
                                merged_targets.append(mapped_target)

                self.animation_map.setdefault(action, []).append(
                    (target_index, target_animation)
                )
    
    def _is_action_compatible(self, armature: bpy.types.Object, action: bpy.types.Action) -> bool:
        """Check if action is compatible with armature"""
        if not gr2_customization.owner_sources_match(action, armature):
            return False
        source_model_index = action.get("gr2_model_index", None)
        if source_model_index is not None:
            try:
                return int(source_model_index) == int(
                    armature.get("gr2_model_index", -1)
                )
            except (OverflowError, TypeError, ValueError):
                return False
        armature_data = armature.data
        bone_names = {bone.name for bone in armature_data.bones}
        
        for fcurve in self._action_fcurves(action):
            # Check if fcurve targets a bone in this armature
            if 'pose.bones["' in fcurve.data_path:
                start = fcurve.data_path.find('["') + 2
                end = fcurve.data_path.find('"]')
                if start > 1 and end > start:
                    bone_name = fcurve.data_path[start:end]
                    if bone_name in bone_names:
                        return True

        
        return False

    def _action_fcurves(self, action: bpy.types.Action) -> List[bpy.types.FCurve]:
        """Return f-curves for both legacy and Blender 5 layered actions."""
        if hasattr(action, "fcurves"):
            try:
                return list(action.fcurves)
            except Exception:
                return []

        curves: List[bpy.types.FCurve] = []
        for layer in getattr(action, "layers", []) or []:
            for strip in getattr(layer, "strips", []) or []:
                channelbags = []
                if getattr(strip, "channelbag", None):
                    channelbags.append(strip.channelbag)
                channelbags.extend(list(getattr(strip, "channelbags", []) or []))
                seen_bags = set()
                for bag in channelbags:
                    bag_id = id(bag)
                    if bag_id in seen_bags:
                        continue
                    seen_bags.add(bag_id)
                    curves.extend(list(getattr(bag, "fcurves", []) or []))
        return curves
    
    @staticmethod
    def _action_slot_for_export(
        action: bpy.types.Action,
        original_action: Optional[bpy.types.Action],
        original_slot: object,
    ) -> object:
        """Resolve one Blender 5 object slot without guessing."""
        slots = tuple(getattr(action, "slots", ()) or ())
        if not slots:
            return None
        if original_action is action and original_slot is not None:
            for slot in slots:
                if slot == original_slot:
                    return slot
        suitable = tuple(
            slot
            for slot in slots
            if getattr(slot, "target_id_type", None) == "OBJECT"
        )
        if len(suitable) == 1:
            return suitable[0]
        raise gr2_customization.CustomizationError(
            "animation.action_slot",
            (
                f"action {action.name!r} has {len(suitable)} object slots; "
                "bind the armature to the intended slot before export"
            ),
        )
    
    def _convert_action(self, armature: bpy.types.Object, action: bpy.types.Action) -> Optional[Animation]:
        """Convert Blender action to GR2 animation"""
        fps = self.context.scene.render.fps
        action_payload = gr2_customization.payload_from_owner(action)
        source_fields: Dict[str, object] = {}
        if action_payload is not None:
            animation_owners = tuple(
                owner
                for owner in action_payload.owners
                if owner.kind == "animation"
            )
            if len(animation_owners) == 1:
                source_fields = animation_owners[0].extra_fields

        def property_or_source(
            property_name: str,
            field_name: str,
            default: object,
        ) -> object:
            try:
                if property_name in action:
                    return action.get(property_name)
            except (ReferenceError, TypeError):
                pass
            return source_fields.get(field_name, default)
        
        # Get action frame range
        frame_start, frame_end = action.frame_range
        raw_duration = property_or_source(
            "gr2_duration",
            "duration",
            None,
        )
        if raw_duration is None:
            duration = max(0.0, (frame_end - frame_start) / fps)
        else:
            try:
                duration = float(raw_duration)
            except (OverflowError, TypeError, ValueError) as exc:
                raise gr2_customization.CustomizationError(
                    "animation.duration",
                    "must be a finite nonnegative value",
                ) from exc
        if not math.isfinite(duration) or duration < 0.0:
            raise gr2_customization.CustomizationError(
                "animation.duration",
                "must be a finite nonnegative value",
            )
        raw_time_step = property_or_source(
            "gr2_time_step",
            "time_step",
            None,
        )
        time_step = 1.0 / fps if raw_time_step is None else float(raw_time_step)
        if not math.isfinite(time_step) or time_step < 0.0:
            raise gr2_customization.CustomizationError(
                "animation.time_step",
                "must be a finite nonnegative value",
            )
        raw_oversampling = property_or_source(
            "gr2_oversampling",
            "oversampling",
            None,
        )
        oversampling = (
            1.0
            if raw_oversampling is None
            else float(raw_oversampling)
        )
        if not math.isfinite(oversampling) or oversampling < 0.0:
            raise gr2_customization.CustomizationError(
                "animation.oversampling",
                "must be a finite nonnegative value",
            )
        try:
            default_loop_count = int(
                property_or_source(
                    "gr2_default_loop_count",
                    "default_loop_count",
                    0,
                )
                or 0
            )
            animation_flags = int(
                property_or_source(
                    "gr2_animation_flags",
                    "flags",
                    0,
                )
                or 0
            )
        except Exception as exc:
            raise gr2_customization.CustomizationError(
                "animation",
                f"invalid loop count or flags: {exc}",
            ) from exc
        if not -(2**31) <= default_loop_count <= 2**31 - 1:
            raise gr2_customization.CustomizationError(
                "animation.default_loop_count",
                "must be a signed 32-bit integer",
            )
        if not 0 <= animation_flags <= 2**32 - 1:
            raise gr2_customization.CustomizationError(
                "animation.flags",
                "must be an unsigned 32-bit integer",
            )
        
        
        anim = Animation(
            default_loop_count=default_loop_count,
            flags=animation_flags,
            name=action.name,
            duration=duration,
            time_step=time_step,
            oversampling=oversampling,
            skeleton_index=self.armature_map.get(armature, -1),
        )
        
        # Sample evaluated pose matrices rather than serializing raw F-curve
        # channels. Blender pose channels are deltas from the rest bone and can
        # also be constraint-driven; Granny tracks are absolute local transforms.
        # Matrix sampling preserves the actual animated result end to end.
        frame_first = int(math.floor(frame_start))
        frame_last = int(math.ceil(frame_end))
        frame_span = max(frame_end - frame_start, 1.0)
        coordinate_scale = self._coordinate_scale(armature)
        coordinate_rotation = self._coordinate_rotation(armature)
        scene = self.context.scene
        original_frame = scene.frame_current
        original_subframe = scene.frame_subframe
        had_animation_data = armature.animation_data is not None
        original_animation_data = armature.animation_data
        original_action = (
            original_animation_data.action
            if original_animation_data is not None
            else None
        )
        original_slot = (
            getattr(original_animation_data, "action_slot", None)
            if original_animation_data is not None
            else None
        )
        target_slot = self._action_slot_for_export(
            action,
            original_action,
            original_slot,
        )
        animation_data = armature.animation_data_create()
        original_use_nla = animation_data.use_nla
        tracks = {
            pose_bone.name: AnimationTrack(bone_name=pose_bone.name)
            for pose_bone in armature.pose.bones
        }

        try:
            animation_data.use_nla = False
            animation_data.action = action
            if target_slot is not None:
                if not hasattr(animation_data, "action_slot"):
                    raise gr2_customization.CustomizationError(
                        "animation.action_slot",
                        "Blender action-slot API is unavailable",
                    )
                animation_data.action_slot = target_slot
            for frame in range(frame_first, frame_last + 1):
                scene.frame_set(frame)
                self.context.view_layer.update()
                time = min(
                    duration,
                    max(0.0, (frame - frame_start) / frame_span * duration),
                )
                for pose_bone in armature.pose.bones:
                    if pose_bone.parent:
                        local_matrix = (
                            pose_bone.parent.matrix.inverted_safe()
                            @ pose_bone.matrix
                        )
                    else:
                        local_matrix = pose_bone.matrix.copy()
                        if abs(coordinate_rotation) >= 0.001:
                            local_matrix = (
                                Matrix.Rotation(
                                    math.radians(coordinate_rotation),
                                    4,
                                    'X',
                                )
                                @ local_matrix
                            )

                    transform = self._matrix_to_gr2_transform(
                        local_matrix,
                        coordinate_scale,
                    )
                    track = tracks[pose_bone.name]
                    track.position_keys.append(AnimationKey(
                        time=time,
                        value=transform.position,
                    ))
                    track.rotation_keys.append(AnimationKey(
                        time=time,
                        value=transform.orientation,
                    ))
                    track.scale_keys.append(AnimationKey(
                        time=time,
                        value=tuple(
                            transform.scale_shear[row][column]
                            for row in range(3)
                            for column in range(3)
                        ),
                    ))
        finally:
            if had_animation_data:
                animation_data.use_nla = original_use_nla
                animation_data.action = original_action
            else:
                armature.animation_data_clear()
            if original_action is not None and original_slot is not None:
                animation_data.action_slot = original_slot
            scene.frame_set(original_frame, subframe=original_subframe)
            self.context.view_layer.update()

        anim.tracks.extend(tracks.values())
        
        print(f"BlenderGR2rs: Exported animation '{action.name}' with {len(anim.tracks)} tracks, "
              f"duration {duration:.2f}s")
        
        return anim
