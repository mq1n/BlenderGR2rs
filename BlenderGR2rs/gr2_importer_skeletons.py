"""Skeleton and armature construction helpers for GR2 imports."""

import math
from typing import Dict, List, Optional

import bpy
from mathutils import Matrix, Quaternion, Vector

from . import gr2_customization, gr2_native
__all__ = ["Gr2SkeletonImportMixin"]



class Gr2SkeletonImportMixin:
    def _import_skeletons(self):
        """Import skeletons/armatures from GR2 data"""
        if not self.gr2_file:
            return
        
        skel_count = self.gr2_file.skeleton_count
        for idx in range(skel_count):
            if self.only_skeleton_indices is not None and idx not in self.only_skeleton_indices:
                continue
            skel_ptr = self.gr2_file.get_skeleton(idx)
            armature = self._create_armature(skel_ptr, idx)
            if armature:
                self.armatures[idx] = armature

    def _create_armature(self, skeleton_ptr, idx: int) -> Optional[bpy.types.Object]:
        """Create a Blender armature from GR2 skeleton data.

        GR2 stores per-bone *local* transforms (position+orientation+scale_shear)
        relative to the parent. Blender edit bones live in armature-local space
        and require absolute head/tail positions, so we:

          1. Pull each bone's local transform + parent index from the FFI.
          2. Compose world matrices walking parent -> child.
          3. Place head at the world position; choose a tail that
               - points toward the average of children when there are children,
               - extends along the parent->self direction for leaf bones,
               - falls back to a small +Y stub only when no information exists.
          4. Set bone.matrix from the world matrix so the orientation (and
             therefore the roll) survives the round-trip through Blender's
             head/tail/roll representation.
        """
        if not skeleton_ptr:
            return None

        name = gr2_native.get_skeleton_name(skeleton_ptr) or f"Skeleton_{idx}"
        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)

        if bone_count <= 0:
            print(f"BlenderGR2rs: Skeleton '{name}' has no bones")
            return None

        # ---- Pass 1: gather local data from the FFI -------------------------
        bone_names: List[str] = []
        parent_indices: List[int] = []
        local_matrices: List[Matrix] = []

        for bi in range(bone_count):
            bname = gr2_native.get_bone_name(skeleton_ptr, bi) or f"Bone_{bi}"
            bone_names.append(bname)

            pidx = gr2_native.get_bone_parent_index(skeleton_ptr, bi)
            parent_indices.append(pidx)

            xform = gr2_native.get_bone_local_transform(skeleton_ptr, bi)
            local_matrices.append(self._granny_transform_to_matrix(xform))

        # ---- Pass 2: compute world matrices ---------------------------------
        # Two paths in priority order:
        #   (a) If the DLL exposes GrannyRsGetSkeletonBoneInverseWorld, read each
        #       bone's inverse-world bind-pose matrix and invert it. This places
        #       bones at the same world coordinates the mesh expects (so the
        #       skeleton lines up with the static mesh and the Armature modifier
        #       is a no-op at rest), which is the canonical Granny bind pose.
        #   (b) Otherwise fall back to forward-composing local transforms. This
        #       still produces a valid hierarchy but may sit at a different
        #       origin than the mesh (e.g. pelvis-at-origin instead of feet-at-
        #       origin), so the rest pose visually disagrees with the mesh until
        #       a bone is animated.
        world_matrices: List[Matrix] = [Matrix.Identity(4) for _ in range(bone_count)]

        used_inverse_world = False
        if hasattr(gr2_native, "get_bone_inverse_world"):
            sample = gr2_native.get_bone_inverse_world(skeleton_ptr, 0)
            if sample is not None and len(sample) == 16:
                used_inverse_world = True
                for bi in range(bone_count):
                    iw = gr2_native.get_bone_inverse_world(skeleton_ptr, bi)
                    if iw is None or len(iw) != 16:
                        # Mid-stream failure: bail out of this path entirely.
                        used_inverse_world = False
                        break
                    # Granny matrices are row-major. Blender's mathutils.Matrix
                    # is also row-major when constructed from a sequence of
                    # rows, but matrix multiplication semantics are column-vector
                    # ('M @ v') the same as standard math. Granny's matrices
                    # operate on row vectors ('v * M'). To use them with Blender
                    # we transpose, then invert.
                    inv_world_row_major = Matrix((
                        (iw[0],  iw[1],  iw[2],  iw[3]),
                        (iw[4],  iw[5],  iw[6],  iw[7]),
                        (iw[8],  iw[9],  iw[10], iw[11]),
                        (iw[12], iw[13], iw[14], iw[15]),
                    ))
                    # Convert row-vector convention to column-vector convention
                    inv_world = inv_world_row_major.transposed()
                    try:
                        world_matrices[bi] = inv_world.inverted()
                    except ValueError:
                        # Singular matrix: fall back to the forward path entirely
                        used_inverse_world = False
                        break

        if not used_inverse_world:
            # Bones in a Granny skeleton are stored such that any parent appears
            # before its children, so a single forward pass is sufficient.
            for bi in range(bone_count):
                local = local_matrices[bi]
                pidx = parent_indices[bi]
                if 0 <= pidx < bi:
                    world_matrices[bi] = world_matrices[pidx] @ local
                else:
                    world_matrices[bi] = local.copy()

        print(f"BlenderGR2rs: Skeleton bind-pose source: "
              f"{'inverse-world FFI' if used_inverse_world else 'forward composition'}")

        # Apply the optional X-axis correction in world space, once per bone,
        # by baking it into a single rotation matrix.
        axis_fix: Optional[Matrix] = None
        if abs(self.rotate_x) > 0.001:
            axis_fix = Matrix.Rotation(math.radians(self.rotate_x), 4, 'X')
            world_matrices = [axis_fix @ wm for wm in world_matrices]

        # ---- Pass 3: build edit bones --------------------------------------
        armature_data = bpy.data.armatures.new(name)
        armature_obj = bpy.data.objects.new(name, armature_data)
        armature_obj[
            gr2_customization.SOURCE_SKELETON_IMPORTED_NAME_PROPERTY
        ] = str(armature_obj.name)
        armature_obj.scale = self.scale_vector
        armature_obj["gr2_source_path"] = self.filepath
        armature_obj["gr2_import_scale"] = float(self.import_scale)
        armature_obj["gr2_rotate_x"] = float(self.rotate_x)
        armature_obj["gr2_skeleton_index"] = int(idx)
        model_record = self._model_record_for_skeleton(idx) if hasattr(self, "_model_record_for_skeleton") else None
        model_index = int(model_record.get("model_index", -1)) if model_record else -1
        if model_index < 0:
            model_index = max(0, int(getattr(self, "selected_model_index", -1)))
        armature_obj["gr2_model_index"] = model_index
        if model_record:
            armature_obj["gr2_model_name"] = str(model_record.get("model_name", ""))
            armature_obj["gr2_mesh_indices_text"] = str(model_record.get("mesh_indices_text", ""))
        if self.collection:
            metadata_json = self.collection.get("gr2_metadata_json", "")
            if metadata_json:
                armature_obj["gr2_metadata_json"] = metadata_json
            model_name = self.collection.get("gr2_model_name", "")
            if model_name and not model_record:
                armature_obj["gr2_model_name"] = model_name
        self.collection.objects.link(armature_obj)

        self.context.view_layer.objects.active = armature_obj
        bpy.ops.object.mode_set(mode='EDIT')
        edit_bones = armature_data.edit_bones
        bone_map: Dict[int, bpy.types.EditBone] = {}

        # Precompute children lists for tail placement
        children: Dict[int, List[int]] = {i: [] for i in range(bone_count)}
        for bi, p in enumerate(parent_indices):
            if 0 <= p < bone_count:
                children[p].append(bi)

        # Pick a sensible default bone length. Use the median parent->child
        # distance across the whole skeleton so units (cm vs m) self-adjust.
        edge_lengths: List[float] = []
        for bi in range(bone_count):
            p = parent_indices[bi]
            if 0 <= p < bone_count:
                d = (world_matrices[bi].to_translation()
                     - world_matrices[p].to_translation()).length
                if d > 1e-6:
                    edge_lengths.append(d)
        if edge_lengths:
            edge_lengths.sort()
            default_length = max(edge_lengths[len(edge_lengths) // 2] * 0.5, 1e-4)
        else:
            default_length = 0.1  # truly degenerate skeleton

        for bi in range(bone_count):
            bone = edit_bones.new(bone_names[bi])
            bone_map[bi] = bone
            bone[gr2_customization.SOURCE_BONE_INDEX_PROPERTY] = bi
            bone[
                gr2_customization.SOURCE_BONE_IMPORTED_NAME_PROPERTY
            ] = str(bone.name)

        for bi in range(bone_count):
            bone = bone_map[bi]
            wm = world_matrices[bi]
            head = wm.to_translation()

            # Tail logic
            kids = children[bi]
            if kids:
                kid_pos = [world_matrices[k].to_translation() for k in kids]
                avg = sum(kid_pos, Vector()) / len(kid_pos)
                direction = avg - head
                if direction.length > 1e-6:
                    tail = avg
                else:
                    # Children are coincident with this bone; extend along local Y
                    tail = head + (wm.to_3x3() @ Vector((0, default_length, 0)))
            else:
                # Leaf bone: extend in the same direction the parent points to us,
                # so chains terminate naturally.
                p = parent_indices[bi]
                direction = None
                if 0 <= p < bone_count:
                    parent_head = world_matrices[p].to_translation()
                    d = head - parent_head
                    if d.length > 1e-6:
                        direction = d.normalized() * d.length
                if direction is None or direction.length < 1e-6:
                    direction = wm.to_3x3() @ Vector((0, default_length, 0))
                tail = head + direction

            # Guarantee non-zero length (Blender will silently delete zero-length bones)
            if (tail - head).length < 1e-5:
                tail = head + Vector((0, default_length, 0))

            bone.head = head
            bone.tail = tail

            # Keep edit bones limb-readable. Exact Granny biped deformation is
            # handled by the optional mesh-cache animation path; Blender bones
            # cannot represent every source affine skinning matrix without shear.

            # Parent
            p = parent_indices[bi]
            if 0 <= p < bone_count and p in bone_map:
                bone.parent = bone_map[p]

        bpy.ops.object.mode_set(mode='OBJECT')

        print(f"BlenderGR2rs: Created armature '{name}' with {bone_count} bones "
              f"(default bone length {default_length:.4f})")
        return armature_obj

    def _granny_transform_to_matrix(self, xform) -> Matrix:
        """Convert a dict-style Granny transform to a Blender 4x4 matrix.

        Granny ``transform`` stores ``position`` (Vec3), ``orientation``
        (quaternion as x,y,z,w) and ``scale_shear`` (3x3, includes both scale
        and shear). Blender quaternions are (w,x,y,z), so reorder.
        """
        if not xform:
            return Matrix.Identity(4)

        pos = Vector(xform.get('position', (0.0, 0.0, 0.0)))
        ori = xform.get('orientation', (0.0, 0.0, 0.0, 1.0))
        ss = xform.get('scale_shear',
                       ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)))

        # Granny quaternion order: (x, y, z, w) -> Blender (w, x, y, z)
        quat = Quaternion((ori[3], ori[0], ori[1], ori[2]))
        rot_m = quat.to_matrix().to_4x4()

        # scale_shear is row-major 3x3
        ss_m = Matrix((
            (ss[0][0], ss[0][1], ss[0][2], 0.0),
            (ss[1][0], ss[1][1], ss[1][2], 0.0),
            (ss[2][0], ss[2][1], ss[2][2], 0.0),
            (0.0,      0.0,      0.0,      1.0),
        ))

        trans_m = Matrix.Translation(pos)
        # Granny's transform composition is T * R * SS (as in granny_transform.cpp).
        return trans_m @ rot_m @ ss_m

