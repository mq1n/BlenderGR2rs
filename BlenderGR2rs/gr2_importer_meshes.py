"""Mesh construction and skin binding helpers for GR2 imports."""

from array import array
import math
import json

from typing import Dict, List, Optional, Tuple

import bpy
from mathutils import Matrix

from . import gr2_customization, gr2_native
from .gr2_asset_baselines import snapshot_gr2_mesh_baseline


__all__ = ["Gr2MeshImportMixin"]


_GR2_DIRECTION_SOURCE_PROPERTIES = {
    "gr2_normal": "gr2_source_normal_domain",
    "gr2_tangent": "gr2_source_tangent_domain",
    "gr2_binormal": "gr2_source_binormal_domain",
}


class Gr2MeshImportMixin:
    def _import_meshes(self):
        """Import meshes from GR2 data"""
        if not self.gr2_file:
            return
        
        mesh_count = self.gr2_file.mesh_count
        hidden_orphan_records = []
        recovered_records = []
        model_records = self._submodel_records() if hasattr(self, "_submodel_records") else []
        has_model_mesh_records = any(record.get("mesh_indices") for record in model_records)
        selected_model_index = int(getattr(self, "selected_model_index", -1))
        for idx in range(mesh_count):
            mesh_ptr = None
            if self.only_mesh_indices is not None and idx not in self.only_mesh_indices:
                if selected_model_index < 0 or not has_model_mesh_records:
                    continue
                if self._model_record_for_mesh(idx) is not None:
                    continue
                mesh_ptr = self.gr2_file.get_mesh(idx)
                recovered_record = self._infer_unlisted_mesh_model_record(mesh_ptr, model_records)
                if (
                    not recovered_record
                    or int(recovered_record.get("model_index", -1)) != selected_model_index
                ):
                    continue
                self._inferred_unlisted_mesh_records[int(idx)] = recovered_record
            if mesh_ptr is None:
                mesh_ptr = self.gr2_file.get_mesh(idx)
            mesh_obj = self._create_mesh(mesh_ptr, idx)
            if mesh_obj:
                self.meshes[idx] = mesh_obj
                if mesh_obj.get("gr2_recovered_model_mesh", False):
                    recovered_records.append((
                        idx,
                        mesh_obj.name,
                        str(mesh_obj.get("gr2_model_name", "")),
                        int(mesh_obj.get("gr2_mesh_binding_bone_count", 0)),
                    ))
                if mesh_obj.get("gr2_orphan_mesh", False):
                    hidden_orphan_records.append((
                        idx,
                        mesh_obj.name,
                        str(mesh_obj.get("gr2_orphan_mesh_reason", "not referenced by any Granny model")),
                    ))

        if recovered_records:
            print(
                "BlenderGR2rs: Recovered unlisted mesh summary: "
                f"{len(recovered_records)} mesh(es) were not listed in a model MeshBindings array "
                "but their mesh BoneBindings resolve to a model skeleton, so they were attached to that model."
            )
            for mesh_index, mesh_name, model_name, binding_count in recovered_records:
                print(
                    f"BlenderGR2rs:   recovered [{mesh_index}] '{mesh_name}' -> "
                    f"model '{model_name}' ({binding_count} mesh bone binding(s))"
                )

        if hidden_orphan_records:
            print(
                "BlenderGR2rs: Hidden orphan mesh summary: "
                f"{len(hidden_orphan_records)} mesh(es) are not referenced by any Granny model, "
                "so they are hidden and left unbound instead of being attached to an animated skeleton."
            )
            for mesh_index, mesh_name, reason in hidden_orphan_records:
                print(f"BlenderGR2rs:   hidden [{mesh_index}] '{mesh_name}' - {reason}")

    @staticmethod
    def _bone_name_aliases(name: str) -> List[str]:
        raw = str(name or "").strip().lower()
        if not raw:
            return []
        seeds: List[str] = []
        for part in [raw, *raw.split("|")]:
            part = part.strip()
            if not part:
                continue
            seeds.append(part)
            if ":" in part:
                seeds.append(part.rsplit(":", 1)[1])

        aliases: List[str] = []
        for seed in seeds:
            pending = [seed]
            while pending:
                alias = pending.pop(0)
                if not alias or alias in aliases:
                    continue
                aliases.append(alias)
                stripped_digits = alias.rstrip("0123456789")
                if stripped_digits and stripped_digits != alias:
                    pending.append(stripped_digits)
                for suffix in ("shape", "_shape"):
                    if alias.endswith(suffix):
                        pending.append(alias[: -len(suffix)])
                for prefix in ("select_", "proxy_"):
                    if alias.startswith(prefix):
                        pending.append(alias[len(prefix):])
                for side in ("l", "r"):
                    marker = f"_{side}_"
                    if marker in alias:
                        pending.append(alias.replace(marker, "_", 1))
                    for prefix in ("select_", "proxy_"):
                        side_prefix = f"{prefix}{side}_"
                        if alias.startswith(side_prefix):
                            pending.append(f"{prefix}{alias[len(side_prefix):]}")
                    if alias.startswith(f"{side}_"):
                        pending.append(alias[2:])
        result: List[str] = []
        for alias in aliases:
            if alias and alias not in result:
                result.append(alias)
        return result

    @staticmethod
    def _bone_name_local_parts(name: str) -> List[str]:
        raw = str(name or "").strip().lower()
        result: List[str] = []
        for part in [raw, *raw.split("|")]:
            part = part.strip()
            if not part:
                continue
            local = part.rsplit(":", 1)[-1]
            if local and local not in result:
                result.append(local)
        return result

    def _skeleton_bone_alias_map(self, skeleton_ptr) -> Dict[str, List[int]]:
        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr) if skeleton_ptr else 0
        aliases: Dict[str, List[int]] = {}
        for bone_index in range(bone_count):
            bone_name = gr2_native.get_bone_name(skeleton_ptr, bone_index)
            for alias in self._bone_name_aliases(bone_name):
                aliases.setdefault(alias, [])
                if bone_index not in aliases[alias]:
                    aliases[alias].append(bone_index)
        return aliases

    @staticmethod
    def _bone_name_side(name: str) -> Optional[str]:
        for alias in Gr2MeshImportMixin._bone_name_aliases(name):
            if alias.startswith("l_") or "_l_" in alias:
                return "l"
            if alias.startswith("r_") or "_r_" in alias:
                return "r"
        return None

    @staticmethod
    def _mesh_center_side(mesh_center: Optional[Tuple[float, float, float]]) -> Optional[str]:
        if not mesh_center:
            return None
        if mesh_center[0] > 0.0001:
            return "l"
        if mesh_center[0] < -0.0001:
            return "r"
        return None

    def _infer_unlisted_mesh_model_record(self, mesh_ptr, model_records: List[dict]) -> Optional[dict]:
        """Infer owner model for meshes omitted from model MeshBindings.

        Granny Viewer's model load path binds any mesh whose mesh-level
        BoneBindings all resolve to the selected model skeleton. Some exporter
        pipelines leave helper/proxy character meshes out of the model's mesh
        list but still author valid BoneBindings for them. Recover those via
        binding metadata instead of name-whitelisting individual meshes.
        """
        if not self.gr2_file or not mesh_ptr or not model_records:
            return None

        binding_names = gr2_native.copy_mesh_bone_binding_names(mesh_ptr)
        if not binding_names:
            return None

        positions = gr2_native.copy_mesh_positions(mesh_ptr)
        mesh_center = None
        if positions:
            mins = tuple(min(pos[axis] for pos in positions) for axis in range(3))
            maxs = tuple(max(pos[axis] for pos in positions) for axis in range(3))
            mesh_center = tuple((mins[axis] + maxs[axis]) * 0.5 for axis in range(3))

        candidates = []
        for record in model_records:
            skeleton_index = int(record.get("skeleton_index", -1))
            if skeleton_index < 0 or skeleton_index >= self.gr2_file.skeleton_count:
                continue
            skeleton_ptr = self.gr2_file.get_skeleton(skeleton_index)
            bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
            if bone_count <= 0:
                continue

            bone_names = [
                gr2_native.get_bone_name(skeleton_ptr, bone_index)
                for bone_index in range(bone_count)
            ]
            exact_names = {
                bone_name.strip().lower(): bone_index
                for bone_index, bone_name in enumerate(bone_names)
            }
            local_names: Dict[str, List[int]] = {}
            for bone_index, bone_name in enumerate(bone_names):
                for local_name in self._bone_name_local_parts(bone_name):
                    local_names.setdefault(local_name, [])
                    if bone_index not in local_names[local_name]:
                        local_names[local_name].append(bone_index)
            alias_map = self._skeleton_bone_alias_map(skeleton_ptr)
            mapping: List[int] = []
            exact_matches = 0
            alias_matches = 0
            complete = True

            for binding_name in binding_names:
                binding_key = str(binding_name or "").strip().lower()
                if not binding_key:
                    complete = False
                    break
                bone_index = exact_names.get(binding_key)
                if bone_index is not None:
                    exact_matches += 1
                    mapping.append(int(bone_index))
                    continue

                possible: List[int] = []
                for local_name in self._bone_name_local_parts(binding_key):
                    if local_name in local_names:
                        possible = list(local_names[local_name])
                        break
                for alias in self._bone_name_aliases(binding_key):
                    if possible:
                        break
                    if alias == binding_key:
                        continue
                    if alias in alias_map:
                        for candidate_index in alias_map[alias]:
                            if candidate_index not in possible:
                                possible.append(candidate_index)
                    if possible:
                        break
                if not possible:
                    complete = False
                    break
                side = self._bone_name_side(binding_key) or self._mesh_center_side(mesh_center)
                if side and len(possible) > 1:
                    side_matches = [
                        candidate_index for candidate_index in possible
                        if self._bone_name_side(bone_names[candidate_index]) == side
                    ]
                    if side_matches:
                        possible = side_matches
                alias_matches += 1
                mapping.append(int(possible[0]))

            if not complete or not mapping:
                continue

            candidates.append((
                exact_matches,
                alias_matches,
                len(set(mapping)),
                bone_count,
                len(record.get("mesh_indices") or []),
                record,
                mapping,
            ))

        if not candidates:
            return None

        candidates.sort(reverse=True, key=lambda item: item[:5])
        best = candidates[0]
        if len(candidates) > 1 and candidates[1][:5] == best[:5]:
            return None

        recovered = dict(best[5])
        recovered["mesh_to_skeleton_bones"] = [int(value) for value in best[6]]
        recovered["mesh_bone_binding_names"] = list(binding_names)
        recovered["recovered_binding_score"] = {
            "exact_matches": int(best[0]),
            "alias_matches": int(best[1]),
            "unique_bones": int(best[2]),
        }
        return recovered

    def _store_gr2_direction_attribute(
        self,
        mesh: bpy.types.Mesh,
        attribute_name: str,
        vectors,
        mesh_name: str,
    ) -> bool:
        """Store a source GR2 direction channel on its POINT domain."""
        source_property = _GR2_DIRECTION_SOURCE_PROPERTIES.get(attribute_name)
        if source_property is None:
            raise ValueError(f"unsupported GR2 direction attribute {attribute_name!r}")
        if not vectors:
            mesh[source_property] = "ABSENT"
            return False
        if len(vectors) != len(mesh.vertices):
            mesh[source_property] = "INVALID"
            print(
                "BlenderGR2rs: Skipped invalid "
                f"{attribute_name!r} for '{mesh_name}' "
                f"({len(vectors)} values for {len(mesh.vertices)} vertices)"
            )
            return False

        values = array("f")
        for vector in vectors:
            rotated = self._rotate_normal(vector)
            components = (
                float(rotated.x),
                float(rotated.y),
                float(rotated.z),
            )
            if not all(math.isfinite(component) for component in components):
                mesh[source_property] = "INVALID"
                print(
                    "BlenderGR2rs: Skipped non-finite "
                    f"{attribute_name!r} for '{mesh_name}'"
                )
                return False
            values.extend(components)

        existing = mesh.attributes.get(attribute_name)
        if existing is not None:
            mesh.attributes.remove(existing)
        attribute = mesh.attributes.new(
            name=attribute_name,
            type="FLOAT_VECTOR",
            domain="POINT",
        )
        attribute.data.foreach_set("vector", values)
        mesh[source_property] = "POINT"
        return True


    def _create_mesh(self, mesh_ptr, idx: int) -> Optional[bpy.types.Object]:
        """Create a Blender mesh from GR2 mesh data"""
        if not mesh_ptr:
            return None
        
        name = gr2_native.get_mesh_name(mesh_ptr) or f"Mesh_{idx}"
        
        # Get mesh data from native library
        positions = gr2_native.copy_mesh_positions(mesh_ptr)
        indices = gr2_native.copy_mesh_indices(mesh_ptr)
        normals = gr2_native.copy_mesh_normals(mesh_ptr)
        tangents = gr2_native.copy_mesh_tangents(mesh_ptr)
        binormals = gr2_native.copy_mesh_binormals(mesh_ptr)
        uv_channels = [
            gr2_native.copy_mesh_uvs(mesh_ptr, channel)
            for channel in range(gr2_native.get_mesh_uv_channel_count(mesh_ptr))
        ]
        if not positions:
            retry_ptr = self._reload_mesh_pointer_for_geometry(idx, name)
            if retry_ptr:
                mesh_ptr = retry_ptr
                name = gr2_native.get_mesh_name(mesh_ptr) or name
                positions = gr2_native.copy_mesh_positions(mesh_ptr)
                indices = gr2_native.copy_mesh_indices(mesh_ptr)
                normals = gr2_native.copy_mesh_normals(mesh_ptr)
                tangents = gr2_native.copy_mesh_tangents(mesh_ptr)
                binormals = gr2_native.copy_mesh_binormals(mesh_ptr)
                uv_channels = [
                    gr2_native.copy_mesh_uvs(mesh_ptr, channel)
                    for channel in range(
                        gr2_native.get_mesh_uv_channel_count(mesh_ptr)
                    )
                ]
        
        if not positions:
            print(f"BlenderGR2rs: Mesh '{name}' has no vertices")
            return None
        
        # Create mesh data
        mesh = bpy.data.meshes.new(name)
        
        # Prepare vertex data
        vertices = []
        for pos in positions:
            v = self._rotate_position(pos)
            vertices.append(v)
        
        # Prepare face data (triangles)
        faces = []
        for i in range(0, len(indices), 3):
            if i + 2 < len(indices):
                faces.append((indices[i], indices[i + 1], indices[i + 2]))
        
        # Create mesh from data
        mesh.from_pydata(vertices, [], faces)
        
        # Add UV coordinates if available
        for channel_index, uvs in enumerate(uv_channels):
            if not uvs:
                continue
            uv_layer = mesh.uv_layers.new(
                name="UVMap" if channel_index == 0 else f"UVMap.{channel_index:03d}"
            )
            uv_min = [float("inf"), float("inf")]
            uv_max = [float("-inf"), float("-inf")]
            for face in mesh.polygons:
                for loop_idx in face.loop_indices:
                    vertex_idx = mesh.loops[loop_idx].vertex_index
                    if vertex_idx < len(uvs):
                        uv = self._flip_uv(uvs[vertex_idx])
                        uv_layer.data[loop_idx].uv = uv
                        uv_min[0] = min(uv_min[0], uv[0])
                        uv_min[1] = min(uv_min[1], uv[1])
                        uv_max[0] = max(uv_max[0], uv[0])
                        uv_max[1] = max(uv_max[1], uv[1])
            print(
                f"BlenderGR2rs: Mesh '{name}' UV[{channel_index}] range: "
                f"({uv_min[0]:.3f}, {uv_min[1]:.3f}) to "
                f"({uv_max[0]:.3f}, {uv_max[1]:.3f})"
            )
        
        # Add vertex colors if available
        diffuse_color_count = gr2_native.get_mesh_vertex_color_count(mesh_ptr)
        specular_color_count = gr2_native.get_mesh_specular_color_count(mesh_ptr)
        color_sources = []
        if diffuse_color_count > 0:
            color_sources.append(
                ("Color", gr2_native.copy_mesh_vertex_colors(mesh_ptr, 0), "diffuse")
            )
        if specular_color_count > 0:
            color_sources.append(
                (
                    "SpecularColor",
                    gr2_native.copy_mesh_specular_colors(mesh_ptr, 0),
                    "specular",
                )
            )
        elif diffuse_color_count > 1:
            color_sources.append(
                (
                    "SpecularColor",
                    gr2_native.copy_mesh_vertex_colors(mesh_ptr, 1),
                    "diffuse",
                )
            )
        print(
            f"BlenderGR2rs: Mesh '{name}' has "
            f"{len(color_sources)} color channels"
        )

        imported_color_channels = 0
        imported_color_semantics = {}
        for layer_name, vertex_colors, semantic in color_sources:
            if not vertex_colors:
                continue
            print(
                f"BlenderGR2rs: Got {len(vertex_colors)} vertex colors "
                f"for mesh '{name}' channel '{layer_name}'"
            )
            color_layer = mesh.color_attributes.new(
                name=layer_name,
                type='FLOAT_COLOR',
                domain='POINT',
            )
            for color_index, color in enumerate(vertex_colors):
                if color_index < len(color_layer.data):
                    color_layer.data[color_index].color = color
            imported_color_semantics[layer_name] = semantic
            imported_color_channels += 1
        mesh["gr2_source_diffuse_color_count"] = int(diffuse_color_count)
        mesh["gr2_source_specular_color_count"] = int(specular_color_count)
        mesh["gr2_color_layer_semantics_json"] = json.dumps(
            imported_color_semantics,
            sort_keys=True,
        )
        if imported_color_channels:
            print(
                f"BlenderGR2rs: Added {imported_color_channels} vertex "
                f"color channels to mesh '{name}'"
            )
        else:
            print(f"BlenderGR2rs: No vertex colors returned for mesh '{name}'")
        
        # Finalize mesh
        mesh.update()
        self._store_gr2_direction_attribute(
            mesh,
            "gr2_normal",
            normals,
            name,
        )
        self._store_gr2_direction_attribute(
            mesh,
            "gr2_tangent",
            tangents,
            name,
        )
        self._store_gr2_direction_attribute(
            mesh,
            "gr2_binormal",
            binormals,
            name,
        )
        self._apply_mesh_normals(mesh, normals, name)
        normal_baseline = mesh.attributes.get("gr2_blender_normal_baseline")
        if normal_baseline is None:
            normal_baseline = mesh.attributes.new(
                name="gr2_blender_normal_baseline",
                type="FLOAT_VECTOR",
                domain="CORNER",
            )
        for loop in mesh.loops:
            normal_baseline.data[loop.index].vector = loop.normal
        mesh[
            gr2_customization.MESH_LOOP_NORMALS_FINGERPRINT_PROPERTY
        ] = gr2_customization.mesh_loop_normals_fingerprint(mesh)
        
        model_record = self._model_record_for_mesh(idx) if hasattr(self, "_model_record_for_mesh") else None
        model_records = self._submodel_records() if hasattr(self, "_submodel_records") else []
        has_model_mesh_records = any(record.get("mesh_indices") for record in model_records)
        recovered_record = None
        inferred_records = getattr(self, "_inferred_unlisted_mesh_records", {})
        if model_record is None and int(idx) in inferred_records:
            recovered_record = inferred_records[int(idx)]
            model_record = recovered_record
        elif model_record is None and has_model_mesh_records:
            recovered_record = self._infer_unlisted_mesh_model_record(mesh_ptr, model_records)
            if recovered_record:
                model_record = recovered_record

        object_name = name
        if (
            model_record
            and int(model_record.get("skeleton_index", -1)) < 0
            and len(model_record.get("mesh_indices", ())) == 1
        ):
            source_metadata = self.gr2_file.get_source_metadata()
            exporter = source_metadata.get("exporter", {})
            if str(exporter.get("name", "")).casefold() == "blendergr2rs":
                object_name = str(model_record.get("model_name", "")) or name

        # Blender-authored files preserve distinct object and mesh datablock names
        # through the generated single-mesh model name.
        obj = bpy.data.objects.new(object_name, mesh)
        obj.scale = self.scale_vector
        obj["gr2_source_path"] = self.filepath
        obj["gr2_source_content_sha256"] = str(
            getattr(self, "_source_content_sha256", "")
        )
        obj["gr2_mesh_index"] = int(idx)
        obj["gr2_source_morph_target_count"] = int(
            gr2_native.get_mesh_morph_target_count(mesh_ptr)
        )
        obj[
            gr2_customization.SOURCE_MESH_IMPORTED_NAME_PROPERTY
        ] = str(obj.name)
        if model_record:
            obj["gr2_model_index"] = int(model_record.get("model_index", -1))
            obj["gr2_skeleton_index"] = int(model_record.get("skeleton_index", -1))
            obj["gr2_model_name"] = str(model_record.get("model_name", ""))
            if recovered_record:
                binding = [int(value) for value in recovered_record.get("mesh_to_skeleton_bones", [])]
                obj["gr2_recovered_model_mesh"] = True
                obj["gr2_recovered_mesh_reason"] = (
                    "not listed in any model MeshBindings array; recovered from mesh BoneBindings"
                )
                obj["gr2_mesh_binding_bone_indices"] = binding
                obj["gr2_mesh_binding_bone_count"] = int(len(binding))
                print(
                    f"BlenderGR2rs: Recovered unlisted mesh [{idx}] '{name}' -> "
                    f"model '{obj['gr2_model_name']}' via mesh BoneBindings"
                )
        elif getattr(self, "selected_model_index", -1) >= 0:
            obj["gr2_model_index"] = int(self.selected_model_index)
        if model_record is None and has_model_mesh_records:
            obj["gr2_orphan_mesh"] = True
            obj["gr2_orphan_mesh_reason"] = (
                "not referenced by any Granny model; cannot follow model animation"
            )
        obj["gr2_import_scale"] = float(self.import_scale)
        obj["gr2_rotate_x"] = float(self.rotate_x)
        obj["gr2_vertex_count"] = int(len(vertices))
        obj["gr2_index_count"] = int(len(indices))
        obj["gr2_triangle_count"] = int(len(faces))
        obj["gr2_mesh_type"] = "UNBOUND"
        self.collection.objects.link(obj)
        if obj.get("gr2_orphan_mesh", False):
            reason = str(obj.get("gr2_orphan_mesh_reason", "not referenced by any Granny model"))
            print(f"BlenderGR2rs: Hiding orphan mesh [{idx}] '{name}': {reason}")
            obj.hide_viewport = True
            obj.hide_render = True
            try:
                obj.hide_set(True)
            except RuntimeError:
                pass
        
        # Assign materials from the mesh-local binding table.  A null Granny
        # material pointer has no Blender slot, so retain its triangle-group
        # coverage separately for an exact export.
        mesh_mat_count = gr2_native.get_mesh_material_count(mesh_ptr)
        obj["gr2_material_binding_count"] = int(mesh_mat_count)
        source_material_indices = self._source_material_indices(
            idx,
            int(mesh_mat_count),
        )
        print(f"BlenderGR2rs: Mesh '{name}' has {mesh_mat_count} material bindings")

        group_count = gr2_native.get_mesh_triangle_group_count(mesh_ptr)
        obj["gr2_triangle_group_count"] = int(group_count)
        groups = (
            gr2_native.get_mesh_triangle_groups(mesh_ptr)
            if group_count > 0
            else []
        ) or []
        print(f"BlenderGR2rs: Mesh '{name}' has {group_count} triangle groups")

        null_material_indices: List[int] = []
        binding_to_slot: Dict[int, int] = {}
        if mesh_mat_count > 0:
            for mat_idx in range(mesh_mat_count):
                binding_path = (
                    f"meshes[{idx}].material_indices[{mat_idx}]"
                )
                source_index = source_material_indices[mat_idx]
                mat_ptr = gr2_native.get_mesh_material(mesh_ptr, mat_idx)
                if not mat_ptr:
                    if source_index != -1:
                        raise gr2_customization.CustomizationError(
                            binding_path,
                            "null binding references a source material",
                        )
                    null_material_indices.append(int(mat_idx))
                    null_material = bpy.data.materials.new(
                        name=f"{name} [GR2 Null {mat_idx}]"
                    )
                    null_material[
                        gr2_customization.NULL_MATERIAL_PROPERTY
                    ] = True
                    null_material["gr2_null_material_binding_index"] = int(
                        mat_idx
                    )
                    binding_to_slot[int(mat_idx)] = len(
                        obj.data.materials
                    )
                    obj.data.materials.append(null_material)
                    continue
                if not self.import_materials:
                    continue
                mat_name = (
                    gr2_native.get_material_name(mat_ptr)
                    or f"Material_{mat_idx}"
                )
                print(
                    f"BlenderGR2rs: Mesh '{name}' binding {mat_idx} -> "
                    f"material '{mat_name}' (ptr={mat_ptr.value})"
                )
                blender_mat = self._get_material_for_binding(
                    mat_ptr,
                    source_index=source_index,
                    binding_path=binding_path,
                )
                if blender_mat:
                    binding_to_slot[int(mat_idx)] = len(
                        obj.data.materials
                    )
                    obj.data.materials.append(blender_mat)
                    print(
                        f"BlenderGR2rs: Assigned material "
                        f"'{blender_mat.name}' (binding match)"
                    )
        elif self.materials and self.import_materials:
            first_mat = list(self.materials.values())[0]
            if first_mat:
                obj.data.materials.append(first_mat)

        mapped_groups = [
            {
                **group,
                "material_index": binding_to_slot[
                    int(group.get("material_index", 0))
                ],
            }
            for group in groups
            if int(group.get("material_index", 0)) in binding_to_slot
        ]
        if groups:
            print(f"BlenderGR2rs: Triangle groups for mesh '{name}': {groups}")
            self._apply_triangle_groups(
                mesh,
                mapped_groups,
                len(obj.data.materials),
            )
            mesh.update()

        material_layout = {
            "version": 2,
            "binding_count": int(mesh_mat_count),
            "null_binding_indices": null_material_indices,
            "binding_slots": [
                binding_to_slot.get(binding_index)
                for binding_index in range(mesh_mat_count)
            ],
            "baseline_material_slot_count": len(obj.data.materials),
            "baseline_material_indices": [
                int(polygon.material_index)
                for polygon in mesh.polygons
            ],
            "groups": [
                {
                    "material_index": int(group.get("material_index", 0)),
                    "tri_first": int(group.get("tri_first", 0)),
                    "tri_count": int(group.get("tri_count", 0)),
                }
                for group in groups
            ],
        }
        obj["gr2_source_material_layout"] = json.dumps(
            material_layout,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
        snapshot_gr2_mesh_baseline(obj)
        
        # Bind model-owned meshes to their declared skeleton.  Files can also
        # carry character meshes omitted from model MeshBindings; those are
        # recovered above only when their mesh BoneBindings resolve completely
        # to a model skeleton.
        should_bind_mesh = self.import_skeletons and self.armatures and (
            model_record is not None or not has_model_mesh_records
        )
        if should_bind_mesh:
            try:
                skeleton_index = int(model_record.get("skeleton_index", -1)) if model_record else -1
                if skeleton_index not in self.armatures:
                    skeleton_index, armature_obj = next(iter(self.armatures.items()))
                else:
                    armature_obj = self.armatures[skeleton_index]
                skeleton_ptr = self.gr2_file.get_skeleton(skeleton_index) if self.gr2_file else None
                mesh_binding_override = (
                    list(model_record.get("mesh_to_skeleton_bones") or [])
                    if model_record else None
                )
                self._bind_mesh_to_armature(
                    obj, armature_obj, mesh_ptr, skeleton_ptr, mesh_binding_override
                )
            except Exception as e:
                print(f"BlenderGR2rs: Skin bind failed for '{name}': {e}")
                import traceback
                traceback.print_exc()
        print(f"BlenderGR2rs: Created mesh '{name}' with {len(vertices)} vertices, {len(faces)} triangles")
        return obj

    def _reload_mesh_pointer_for_geometry(self, idx: int, name: str):
        """Refresh the native file once when material probing leaves a stale mesh pointer."""
        if not self.gr2_file or not self.filepath:
            return None

        mesh_count = getattr(self.gr2_file, "mesh_count", 0)
        if idx < 0 or idx >= mesh_count:
            return None

        try:
            self.gr2_file.close()
        except Exception:
            pass

        self.gr2_file = gr2_native.Gr2File.load_from_path(self.filepath)
        if not self.gr2_file:
            print(f"BlenderGR2rs: Mesh '{name}' geometry retry failed: could not reload source")
            return None
        if idx >= self.gr2_file.mesh_count:
            print(f"BlenderGR2rs: Mesh '{name}' geometry retry failed: mesh index {idx} missing after reload")
            return None

        retry_ptr = self.gr2_file.get_mesh(idx)
        retry_vertices = len(gr2_native.copy_mesh_positions(retry_ptr)) if retry_ptr else 0
        if retry_vertices:
            print(
                "BlenderGR2rs: Recovered mesh geometry after native pointer refresh: "
                f"'{name}' ({retry_vertices} vertices)"
            )
            return retry_ptr
        return None

    def _bind_mesh_to_armature(
        self,
        mesh_obj: bpy.types.Object,
        armature_obj: bpy.types.Object,
        mesh_ptr,
        skeleton_ptr=None,
        mesh_to_skeleton_bones_override: Optional[List[int]] = None,
    ) -> bool:
        """Bind a mesh object to an armature using GR2 skin data.

        Steps:
          1. Pull per-vertex (bone_index, weight) pairs from the native lib.
          2. Remap mesh-local bone indices through Granny's MeshBinding.
          3. Create one vertex group per skeleton bone, named after the bone.
          4. Assign weights, skipping zero-weight slots and normalising any
             vertex whose remaining weights sum to less than 1.0 only if the
             total is > 0 (preserves intentional partial weighting in source).
          5. Parent the mesh to the armature (object-level parent, no
             auto-weights), then add an Armature modifier referencing the
             armature object.

        Returns True on success, False if no skin data was available.
        """
        vertex_count = len(mesh_obj.data.vertices)
        target_bones = armature_obj.data.bones
        fallback_bones = list(target_bones)
        source_bone_count = (
            gr2_native.get_skeleton_bone_count(skeleton_ptr)
            if skeleton_ptr else len(fallback_bones)
        )
        source_bone_names = [
            gr2_native.get_bone_name(skeleton_ptr, bi) if skeleton_ptr else fallback_bones[bi].name
            for bi in range(source_bone_count)
        ]
        mesh_to_skeleton_bones = (
            [int(value) for value in mesh_to_skeleton_bones_override]
            if mesh_to_skeleton_bones_override else None
        )
        if skeleton_ptr:
            if mesh_to_skeleton_bones is None:
                mesh_to_skeleton_bones = gr2_native.copy_mesh_binding_bone_indices(
                    mesh_ptr, skeleton_ptr, skeleton_ptr
                )
        if mesh_to_skeleton_bones:
            mesh_obj["gr2_mesh_binding_bone_count"] = len(mesh_to_skeleton_bones)
            mesh_obj["gr2_mesh_binding_bone_indices"] = (
                mesh_to_skeleton_bones
            )
        else:
            print(
                "BlenderGR2rs: MeshBinding remap unavailable for "
                f"'{mesh_obj.name}'; falling back to raw bone indices"
            )

        # 1. Fetch skin data. Some Granny meshes are rigid model pieces with a
        # single MeshBinding bone and no per-vertex skin stream; bind every
        # vertex to that bone so armature actions and runtime playback can
        # drive them like the game client does.
        indices, weights, stride = gr2_native.copy_mesh_bone_weights(mesh_ptr)
        if not indices or not weights or stride <= 0:
            if mesh_to_skeleton_bones and len(mesh_to_skeleton_bones) == 1:
                skeleton_bone_index = int(mesh_to_skeleton_bones[0])
                bone_name = (
                    source_bone_names[skeleton_bone_index]
                    if 0 <= skeleton_bone_index < len(source_bone_names)
                    else ""
                )
                if bone_name and target_bones.get(bone_name) is not None:
                    group = mesh_obj.vertex_groups.new(name=bone_name)
                    if vertex_count > 0:
                        group.add(list(range(vertex_count)), 1.0, 'REPLACE')
                    mesh_obj["gr2_mesh_type"] = "RIGID"
                    mesh_obj["gr2_rigid_binding_bone_index"] = skeleton_bone_index
                    self._attach_mesh_to_armature(mesh_obj, armature_obj)
                    print(
                        f"BlenderGR2rs: Bound rigid '{mesh_obj.name}' to "
                        f"'{armature_obj.name}' bone '{bone_name}' "
                        f"({vertex_count}/{vertex_count} verts weighted)"
                    )
                    return True

            print(f"BlenderGR2rs: '{mesh_obj.name}' has no skin data; "
                  "leaving unbound")
            return False

        expected = vertex_count * stride
        if len(indices) != expected or len(weights) != expected:
            print(f"BlenderGR2rs: skin buffer size mismatch for "
                  f"'{mesh_obj.name}': expected {expected}, got "
                  f"{len(indices)}/{len(weights)}")
            return False

        mesh_obj["gr2_mesh_type"] = "SKINNED"
        vgroups: Dict[str, bpy.types.VertexGroup] = {}

        # 3. Walk vertices and assign weights.
        # Track skipped vertices for diagnostics
        verts_with_no_weights = 0
        unique_bones_used = set()

        for vi in range(vertex_count):
            base = vi * stride
            # Collect non-zero (bone_idx, weight) pairs
            pairs: List[Tuple[str, float]] = []
            for k in range(stride):
                w = weights[base + k]
                if w <= 0.0:
                    continue
                raw_bi = int(indices[base + k])
                bi = self._map_mesh_bone_index(
                    raw_bi, mesh_to_skeleton_bones, source_bone_count
                )
                if bi is None:
                    # Out-of-range bone index - skip silently; most often this
                    # is the "unused slot" sentinel (0,0.0) but can also happen
                    # if the file references a bone that didn't survive the
                    # skeleton import.
                    continue
                bone_name = source_bone_names[bi] if 0 <= bi < len(source_bone_names) else ""
                if not bone_name or target_bones.get(bone_name) is None:
                    continue
                pairs.append((bone_name, float(w)))

            if not pairs:
                verts_with_no_weights += 1
                continue

            for bone_name, w in pairs:
                unique_bones_used.add(bone_name)
                grp = vgroups.get(bone_name)
                if grp is None:
                    grp = mesh_obj.vertex_groups.new(name=bone_name)
                    vgroups[bone_name] = grp
                # Replace mode - we own these weights end-to-end here.
                grp.add([vi], w, 'REPLACE')

        if verts_with_no_weights:
            print(f"BlenderGR2rs: '{mesh_obj.name}' had "
                  f"{verts_with_no_weights} vertices with no valid weights "
                  "(left unweighted)")

        self._attach_mesh_to_armature(mesh_obj, armature_obj)

        print(f"BlenderGR2rs: Bound '{mesh_obj.name}' to "
              f"'{armature_obj.name}' "
              f"({len(unique_bones_used)} bones used, "
              f"{vertex_count - verts_with_no_weights}/{vertex_count} verts weighted)")
        return True

    def _attach_mesh_to_armature(self, mesh_obj: bpy.types.Object, armature_obj: bpy.types.Object):
        """Parent a mesh to an armature and ensure it has an Armature modifier."""
        mesh_obj.parent = armature_obj
        mesh_obj.parent_type = 'OBJECT'
        try:
            # Skinned meshes are authored in armature-local bind space.  When
            # binding to an existing posed/mounted armature, preserving the
            # mesh's previous world transform would cancel the character's
            # object transform and place attachments near the scene origin.
            # Match normal GR2 character imports by cancelling inherited scale
            # only, while keeping the armature's translation/rotation live.
            world_scale = armature_obj.matrix_world.to_scale()
            mesh_obj.matrix_parent_inverse = Matrix.Diagonal((
                1.0 / world_scale.x if abs(world_scale.x) > 1e-8 else 1.0,
                1.0 / world_scale.y if abs(world_scale.y) > 1e-8 else 1.0,
                1.0 / world_scale.z if abs(world_scale.z) > 1e-8 else 1.0,
                1.0,
            ))
        except Exception:
            mesh_obj.matrix_parent_inverse = Matrix.Identity(4)

        mod = None
        for m in mesh_obj.modifiers:
            if m.type == 'ARMATURE':
                mod = m
                break
        if mod is None:
            mod = mesh_obj.modifiers.new(name="Armature", type='ARMATURE')
        mod.object = armature_obj
        mod.use_vertex_groups = True
        mod.use_bone_envelopes = False

    def _map_mesh_bone_index(
        self,
        mesh_bone_index: int,
        mesh_to_skeleton_bones: Optional[List[int]],
        skeleton_bone_count: int,
    ) -> Optional[int]:
        """Resolve a vertex bone index to a skeleton bone index.

        Granny vertex weights reference mesh-local BoneBindings. The fallback
        keeps older DLLs usable for files whose mesh indices already match the
        skeleton.
        """
        if mesh_to_skeleton_bones:
            if 0 <= mesh_bone_index < len(mesh_to_skeleton_bones):
                skeleton_bone_index = int(mesh_to_skeleton_bones[mesh_bone_index])
                if 0 <= skeleton_bone_index < skeleton_bone_count:
                    return skeleton_bone_index
            return None

        if 0 <= mesh_bone_index < skeleton_bone_count:
            return mesh_bone_index
        return None

