"""Transform, placement, and rigid attachment helpers for GR2 imports."""

import json
import math
from pathlib import Path
from typing import List, Optional, Tuple

import bpy
from mathutils import Euler, Matrix, Vector

from . import gr2_metadata
from . import gr2_native


def _matrix_is_identity(values: Optional[List[float]], epsilon: float = 1e-6) -> bool:
    if not values or len(values) != 16:
        return True
    identity = (
        1.0, 0.0, 0.0, 0.0,
        0.0, 1.0, 0.0, 0.0,
        0.0, 0.0, 1.0, 0.0,
        0.0, 0.0, 0.0, 1.0,
    )
    return all(abs(float(values[i]) - identity[i]) <= epsilon for i in range(16))


class Gr2ImportTransformMixin:
    def _store_model_metadata(self):
        """Cache Granny model metadata on the imported collection."""
        if not self.gr2_file or not self.collection:
            return

        metadata = gr2_metadata.collect_import_metadata(
            self.gr2_file,
            self.filepath,
            self.import_scale,
            self.rotate_x,
        )
        self.collection["gr2_metadata_json"] = gr2_metadata.metadata_json(metadata)
        self.collection["gr2_source_path"] = self.filepath
        source = metadata.get("source", {})
        if source.get("from_file_name"):
            self.collection["gr2_original_filename"] = source["from_file_name"]

        if self.gr2_file.model_count <= 0:
            return
        model_index = getattr(self, "selected_model_index", -1)
        if model_index < 0 or model_index >= self.gr2_file.model_count:
            model_index = 0
        model_ptr = self.gr2_file.get_model(model_index)
        if not model_ptr:
            return

        model_name = gr2_native.get_model_name(model_ptr)
        if model_name:
            self.collection["gr2_model_index"] = int(model_index)
            self.collection["gr2_model_name"] = model_name
            metadata["model_index"] = int(model_index)
            metadata["model_name"] = model_name
            self.collection["gr2_metadata_json"] = json.dumps(metadata, ensure_ascii=False, sort_keys=True)

        self.model_initial_placement = gr2_native.get_model_initial_placement4x4(model_ptr)
        if self.model_initial_placement:
            self.collection["gr2_model_initial_placement4x4"] = self.model_initial_placement

    def _placement_matrix(self) -> Matrix:
        location = Matrix.Translation(Vector(self.placement_location))
        rotation = Euler(self.placement_rotation, 'XYZ').to_matrix().to_4x4()
        scale = Matrix.Diagonal((
            self.placement_scale[0],
            self.placement_scale[1],
            self.placement_scale[2],
            1.0,
        ))
        matrix = location @ rotation @ scale

        if self.apply_model_initial_placement and self.model_initial_placement:
            matrix = matrix @ self._granny_row_major_to_blender_matrix(self.model_initial_placement)
        return matrix

    def _has_custom_placement(self) -> bool:
        return (
            any(abs(v) > 1e-8 for v in self.placement_location)
            or any(abs(v) > 1e-8 for v in self.placement_rotation)
            or any(abs(v - 1.0) > 1e-8 for v in self.placement_scale)
            or self.apply_model_initial_placement
        )

    @staticmethod
    def _authored_world_matrix(obj: bpy.types.Object) -> Matrix:
        """Compose current RNA transforms without reading a stale depsgraph."""
        basis = obj.matrix_basis.copy()
        if obj.parent is None:
            return basis
        return (
            obj.parent.matrix_world.copy()
            @ obj.matrix_parent_inverse.copy()
            @ basis
        )

    def _apply_import_placement(self):
        """Apply optional placement transform to imported root objects."""
        if not self.collection or not self._has_custom_placement():
            return

        collection_objects = list(self.collection.objects)
        collection_names = {obj.name for obj in collection_objects}
        roots = [
            obj for obj in collection_objects
            if obj.parent is None or obj.parent.name not in collection_names
        ]
        placement = self._placement_matrix()
        for obj in roots:
            obj.matrix_world = placement @ self._authored_world_matrix(obj)
            obj["gr2_placement_location"] = self.placement_location
            obj["gr2_placement_rotation"] = self.placement_rotation
            obj["gr2_placement_scale"] = self.placement_scale
            obj["gr2_used_model_initial_placement"] = self.apply_model_initial_placement

    def _apply_object_placement(self, obj: bpy.types.Object):
        if not obj or not self._has_custom_placement():
            return
        obj.matrix_world = (
            self._placement_matrix()
            @ self._authored_world_matrix(obj)
        )
        obj["gr2_placement_location"] = self.placement_location
        obj["gr2_placement_rotation"] = self.placement_rotation
        obj["gr2_placement_scale"] = self.placement_scale
        obj["gr2_used_model_initial_placement"] = self.apply_model_initial_placement

    def _transform_granny_position(
        self,
        pos: Tuple[float, float, float],
        matrix_values: List[float],
    ) -> Tuple[float, float, float]:
        """Apply a Granny row-vector row-major 4x4 to a source position."""
        x, y, z = pos
        return (
            x * matrix_values[0] + y * matrix_values[4] + z * matrix_values[8] + matrix_values[12],
            x * matrix_values[1] + y * matrix_values[5] + z * matrix_values[9] + matrix_values[13],
            x * matrix_values[2] + y * matrix_values[6] + z * matrix_values[10] + matrix_values[14],
        )

    def _apply_rigid_attachment_bind_pose(self) -> bool:
        """Bake Granny's rigid model bind transform into item attachment meshes.

        The game attaches a weapon model instance to the character socket, then
        Granny samples the child model and renders rigid meshes through the
        child's composite bone matrix. A one-bone weapon therefore still needs
        its own inverse-bind offset applied before Blender bone parenting.
        """
        if (
            not self.gr2_file
            or self.gr2_file.skeleton_count <= 0
            or self.gr2_file.model_count <= 0
            or not self.meshes
        ):
            return False

        skeleton_ptr = self.gr2_file.get_skeleton(0)
        model_ptr = self.gr2_file.get_model(0)
        if not skeleton_ptr or not model_ptr:
            return False

        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
        if bone_count <= 0:
            return False

        try:
            matrices = gr2_native.sample_model_bind_composite_matrices(model_ptr, bone_count)
        except Exception as exc:
            print(f"BlenderGR2rs: rigid attachment bind-pose sampling failed: {exc}")
            return False

        applied_any = False
        for mesh_index, obj in sorted(self.meshes.items()):
            if obj.get("gr2_rigid_bind_pose_applied", False):
                continue

            mesh_ptr = self.gr2_file.get_mesh(mesh_index)
            if not mesh_ptr:
                continue

            mesh_to_skeleton_bones = gr2_native.copy_mesh_binding_bone_indices(
                mesh_ptr, skeleton_ptr, skeleton_ptr
            )
            if mesh_to_skeleton_bones:
                if len(mesh_to_skeleton_bones) != 1:
                    continue
                bone_index = int(mesh_to_skeleton_bones[0])
            elif bone_count == 1:
                bone_index = 0
            else:
                continue

            if bone_index < 0 or bone_index >= len(matrices):
                continue
            matrix_values = matrices[bone_index]
            if _matrix_is_identity(matrix_values):
                continue

            positions = gr2_native.copy_mesh_positions(mesh_ptr)
            if not positions or len(positions) != len(obj.data.vertices):
                continue

            for vertex_index, pos in enumerate(positions):
                transformed = self._transform_granny_position(pos, matrix_values)
                obj.data.vertices[vertex_index].co = self._rotate_position(transformed)
            obj.data.update()

            obj["gr2_rigid_bind_pose_applied"] = True
            obj["gr2_rigid_binding_bone_index"] = bone_index
            obj["gr2_rigid_bind_matrix4x4"] = matrix_values
            applied_any = True
            print(
                "BlenderGR2rs: Applied rigid bind-pose composite "
                f"for '{obj.name}' bone index {bone_index}"
            )

        return applied_any

    def _create_attachment_root(
        self,
        filepath: str,
        armature: Optional[bpy.types.Object],
        parent_bone: str,
    ) -> bpy.types.Object:
        root_name = f"GR2_Attachment_{Path(filepath).stem}"
        root = bpy.data.objects.new(root_name, None)
        root.empty_display_type = 'ARROWS'
        root.empty_display_size = 0.35
        root["gr2_attachment_path"] = filepath
        root["gr2_import_scale"] = float(self.import_scale)
        root["gr2_rotate_x"] = float(self.rotate_x)
        root["gr2_placement_location"] = self.placement_location
        root["gr2_placement_rotation"] = self.placement_rotation
        root["gr2_placement_scale"] = self.placement_scale
        if self.collection:
            self.collection.objects.link(root)
        else:
            self.context.scene.collection.objects.link(root)

        if armature:
            root.parent = armature
            if parent_bone:
                root.parent_type = 'BONE'
                root.parent_bone = parent_bone
                root["gr2_attachment_bone"] = parent_bone
            else:
                root.parent_type = 'OBJECT'
            root["gr2_attachment_target"] = armature.name

        root.location = self.placement_location
        root.rotation_euler = Euler(self.placement_rotation, 'XYZ')
        root.scale = self.placement_scale

        if self.apply_model_initial_placement and self.model_initial_placement:
            root["gr2_model_initial_placement4x4"] = self.model_initial_placement
        return root

    def _rotate_position(self, pos: Tuple[float, float, float]) -> Vector:
        """Apply rotation to a position vector"""
        if abs(self.rotate_x) < 0.001:
            return Vector(pos)
        
        radians = math.radians(self.rotate_x)
        cos_r = math.cos(radians)
        sin_r = math.sin(radians)
        
        return Vector((
            pos[0],
            pos[1] * cos_r - pos[2] * sin_r,
            pos[1] * sin_r + pos[2] * cos_r,
        ))

    def _rotate_normal(self, normal: Tuple[float, float, float]) -> Vector:
        """Apply rotation to a normal vector"""
        return self._rotate_position(normal)

    def _apply_smooth_shading(self, mesh: bpy.types.Mesh) -> bool:
        """Use smooth polygon normals as the minimum shading baseline."""
        if not mesh:
            return False
        changed = False
        for polygon in mesh.polygons:
            if not polygon.use_smooth:
                polygon.use_smooth = True
                changed = True
        mesh["gr2_smooth_shading_applied"] = True
        if changed:
            mesh.update()
            if hasattr(mesh, "update_gpu_tag"):
                mesh.update_gpu_tag()
        return changed

    def _apply_mesh_normals(
        self,
        mesh: bpy.types.Mesh,
        normals: List[Tuple[float, float, float]],
        mesh_name: str,
    ) -> bool:
        """Apply Granny vertex normals as Blender custom split normals."""
        self._apply_smooth_shading(mesh)
        if not mesh or not normals:
            print(f"BlenderGR2rs: Applied smooth shading fallback for mesh '{mesh_name}'")
            return False
        if len(normals) != len(mesh.vertices):
            print(
                "BlenderGR2rs: Applied smooth shading fallback; skipped custom normals for "
                f"'{mesh_name}' ({len(normals)} normals for {len(mesh.vertices)} vertices)"
            )
            return False

        rotated_normals = []
        for normal in normals:
            rotated = self._rotate_normal(normal)
            if rotated.length_squared <= 1e-12:
                rotated = Vector((0.0, 0.0, 1.0))
            else:
                rotated.normalize()
            rotated_normals.append((float(rotated.x), float(rotated.y), float(rotated.z)))

        try:
            mesh.normals_split_custom_set_from_vertices(rotated_normals)
        except Exception:
            try:
                loop_normals = [
                    rotated_normals[loop.vertex_index]
                    for loop in mesh.loops
                ]
                mesh.normals_split_custom_set(loop_normals)
            except Exception as exc:
                print(f"BlenderGR2rs: Failed to apply custom normals for '{mesh_name}': {exc}")
                return False

        if hasattr(mesh, "update_gpu_tag"):
            mesh.update_gpu_tag()
        mesh["gr2_custom_normals_applied"] = True
        print(f"BlenderGR2rs: Applied custom normals for mesh '{mesh_name}'")
        return True

    def _flip_uv(self, uv: Tuple[float, float]) -> Tuple[float, float]:
        """Flip UV V coordinate if needed"""
        if self.flip_uv_v:
            return (uv[0], 1.0 - uv[1])
        return uv

    def _granny_row_major_to_blender_matrix(self, values: List[float]) -> Matrix:
        """Convert a Granny row-vector row-major matrix to Blender convention."""
        mat = Matrix((
            (values[0], values[1], values[2], values[3]),
            (values[4], values[5], values[6], values[7]),
            (values[8], values[9], values[10], values[11]),
            (values[12], values[13], values[14], values[15]),
        ))
        return mat.transposed()

