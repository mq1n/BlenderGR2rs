"""Animation import and exact mesh-cache baking helpers for GR2 imports."""

import math
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

import bpy
from mathutils import Matrix, Vector

from . import gr2_native
from .gr2_animation_playlist import (
    _json_prop_store,
    _register_playlist_action,
    _remember_gr2_scene_timing,
)

class Gr2AnimationImportMixin:
    def _import_animations(self):
        """Import animations from GR2 data"""
        if not self.gr2_file:
            return

        anim_count = self.gr2_file.animation_count
        if anim_count <= 0:
            return

        if not self.armatures:
            print("BlenderGR2rs: No armatures to apply animations to")
            return

        if self.gr2_file.model_count <= 0:
            print("BlenderGR2rs: No model instance data; skipping animation import")
            return

        targets = self._builtin_animation_targets()
        if not targets:
            print("BlenderGR2rs: No model/armature targets for embedded animations")
            return

        created = 0
        for idx in range(anim_count):
            anim_ptr = self.gr2_file.get_animation(idx)
            for target in targets:
                armature = target["armature"]
                model_name = target["model_name"]

                action = self._create_runtime_action_from_animation(
                    armature=armature,
                    anim_ptr=anim_ptr,
                    idx=idx,
                    animation_path=self.filepath,
                    model_path=self.filepath,
                    model_index=target["model_index"],
                    skeleton_index=target["skeleton_index"],
                    animation_index=idx,
                    action_label=model_name if len(targets) > 1 else "",
                )
                if not action:
                    continue

                self._imported_actions.append(action)
                if getattr(self, "embedded_exact_mesh_cache", False):
                    print(
                        "BlenderGR2rs: Embedded exact mesh cache is ignored for "
                        f"'{action.name}'; builtin actions use runtime exact playback"
                    )
                created += 1

        if created <= 0:
            print("BlenderGR2rs: Embedded animations did not produce any moving model actions")

    def _builtin_animation_targets(self) -> List[Dict[str, Any]]:
        """Return model/skeleton/armature targets for embedded animation baking."""
        if not self.gr2_file or not self.armatures:
            return []

        targets: List[Dict[str, Any]] = []
        records = self._submodel_records() if hasattr(self, "_submodel_records") else []
        if records:
            for record in records:
                try:
                    model_index = int(record.get("model_index", -1))
                    skeleton_index = int(record.get("skeleton_index", -1))
                except (TypeError, ValueError):
                    continue
                armature = self.armatures.get(skeleton_index)
                if not armature:
                    continue
                model_ptr = self.gr2_file.get_model(model_index)
                skeleton_ptr = self.gr2_file.get_skeleton(skeleton_index)
                if not model_ptr or not skeleton_ptr:
                    continue
                bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
                if bone_count <= 0:
                    continue
                model_name = str(record.get("model_name", "")) or gr2_native.get_model_name(model_ptr) or armature.name
                targets.append({
                    "model_index": model_index,
                    "skeleton_index": skeleton_index,
                    "model_name": model_name,
                    "model_ptr": model_ptr,
                    "skeleton_ptr": skeleton_ptr,
                    "armature": armature,
                    "bone_count": bone_count,
                })

        if targets:
            return targets

        # Backward-compatible fallback for files where model metadata is unavailable.
        armature = list(self.armatures.values())[0]
        model_ptr = self.gr2_file.get_model(0)
        skeleton_ptr = self.gr2_file.get_skeleton(0)
        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr) if skeleton_ptr else 0
        if model_ptr and skeleton_ptr and bone_count > 0:
            return [{
                "model_index": 0,
                "skeleton_index": 0,
                "model_name": gr2_native.get_model_name(model_ptr) or armature.name,
                "model_ptr": model_ptr,
                "skeleton_ptr": skeleton_ptr,
                "armature": armature,
                "bone_count": bone_count,
            }]
        return []

    def _model_animation_has_motion(
        self,
        model_ptr,
        anim_ptr,
        bone_count: int,
        duration: float,
        tolerance: float = 1.0e-5,
    ) -> bool:
        """Return true when a model's sampled animation changes over time."""
        if duration <= tolerance:
            return True

        sample_times = [0.0, max(0.0, float(duration) * 0.5), float(duration)]
        unique_times: List[float] = []
        for value in sample_times:
            if not any(abs(value - existing) <= tolerance for existing in unique_times):
                unique_times.append(value)
        if len(unique_times) < 2:
            return True

        try:
            with gr2_native.ModelAnimationSampler(model_ptr, anim_ptr, bone_count) as sampler:
                baseline = sampler.sample_world_matrices(unique_times[0])
                for time_seconds in unique_times[1:]:
                    sampled = sampler.sample_world_matrices(time_seconds)
                    for base_matrix, matrix in zip(baseline, sampled):
                        if base_matrix is None or matrix is None:
                            continue
                        for left, right in zip(base_matrix, matrix):
                            if abs(float(left) - float(right)) > tolerance:
                                return True
        except Exception as exc:
            print(f"BlenderGR2rs: Motion probe failed: {exc}")
            return False
        return False

    def import_animation_file(
        self,
        animation_path: str,
        armature: bpy.types.Object,
        model_path: str,
        exact_mesh_cache: bool = False,
        direct_pose_bake: bool = False,
        max_fps: Optional[int] = None,
        customization_callback: Optional[Callable[[str, Any], None]] = None,
    ) -> set:
        """Bake an external GR2 animation file onto an existing armature."""
        return self.import_animation_files(
            [animation_path],
            armature,
            model_path,
            exact_mesh_cache=exact_mesh_cache,
            direct_pose_bake=direct_pose_bake,
            max_fps=max_fps,
            customization_callback=customization_callback,
        )

    def import_animation_files(
        self,
        animation_paths: List[str],
        armature: bpy.types.Object,
        model_path: str,
        exact_mesh_cache: bool = False,
        direct_pose_bake: bool = False,
        max_fps: Optional[int] = None,
        customization_callback: Optional[Callable[[str, Any], None]] = None,
    ) -> set:
        """Bake external GR2 animation files while reusing the model GR2."""
        animation_paths = [path for path in animation_paths if path]
        if not animation_paths:
            return {'CANCELLED'}

        loaded_animations: List[Tuple[str, Any]] = []
        try:
            for animation_path in animation_paths:
                anim_file = gr2_native.Gr2File.load_from_path(animation_path)
                if anim_file is None:
                    print(
                        "BlenderGR2rs: Failed to load animation GR2 file: "
                        f"{animation_path}"
                    )
                    continue
                loaded_animations.append((animation_path, anim_file))
                if customization_callback is not None:
                    customization_callback(animation_path, anim_file)
        except Exception:
            for _animation_path, anim_file in loaded_animations:
                anim_file.close()
            raise

        if not loaded_animations:
            return {'CANCELLED'}

        model_file = gr2_native.Gr2File.load_from_path(model_path)
        if model_file is None:
            for _animation_path, anim_file in loaded_animations:
                anim_file.close()
            print(f"BlenderGR2rs: Failed to load model GR2 file: {model_path}")
            return {'CANCELLED'}

        try:
            if model_file.model_count <= 0:
                print(f"BlenderGR2rs: Model GR2 has no model instances: {model_path}")
                return {'CANCELLED'}
            if model_file.skeleton_count <= 0:
                print(f"BlenderGR2rs: Model GR2 has no skeletons: {model_path}")
                return {'CANCELLED'}

            model_index = int(armature.get("gr2_model_index", 0))
            if model_index < 0 or model_index >= model_file.model_count:
                model_index = 0

            skeleton_index = int(armature.get("gr2_skeleton_index", 0))
            if skeleton_index < 0 or skeleton_index >= model_file.skeleton_count:
                skeleton_index = 0

            model_ptr = model_file.get_model(model_index)
            skeleton_ptr = model_file.get_skeleton(skeleton_index)
            if not model_ptr or not skeleton_ptr:
                print("BlenderGR2rs: Failed to resolve model or skeleton pointer")
                return {'CANCELLED'}

            created = 0
            wm = (
                getattr(self.context, "window_manager", None)
                if len(loaded_animations) > 1
                else None
            )
            if wm:
                try:
                    wm.progress_begin(0, len(loaded_animations))
                except Exception:
                    wm = None
            try:
                for path_index, (animation_path, anim_file) in enumerate(
                    loaded_animations,
                    start=1,
                ):
                    if wm:
                        try:
                            wm.progress_update(path_index - 1)
                        except Exception:
                            pass
                    print(f"BlenderGR2rs: Importing animation {animation_path}")
                    if anim_file.animation_count <= 0:
                        print(
                            "BlenderGR2rs: Animation GR2 has no animations: "
                            f"{animation_path}"
                        )
                        continue
                    for idx in range(anim_file.animation_count):
                        anim_ptr = anim_file.get_animation(idx)
                        action = self._create_action_from_animation(
                            armature=armature,
                            model_ptr=model_ptr,
                            skeleton_ptr=skeleton_ptr,
                            anim_ptr=anim_ptr,
                            idx=idx,
                            animation_path=animation_path,
                            model_path=model_path,
                            direct_pose_bake=direct_pose_bake,
                            max_fps=max_fps,
                        )
                        if action:
                            if exact_mesh_cache:
                                try:
                                    self._bake_exact_mesh_cache(
                                        model_file=model_file,
                                        model_ptr=model_ptr,
                                        anim_ptr=anim_ptr,
                                        armature=armature,
                                        action=action,
                                        duration=gr2_native.get_animation_duration(anim_ptr),
                                        animation_path=animation_path,
                                        max_fps=max_fps,
                                    )
                                except Exception as exc:
                                    print(
                                        "BlenderGR2rs: Exact mesh cache failed "
                                        f"for '{action.name}': {exc}"
                                    )
                                    import traceback
                                    traceback.print_exc()
                            created += 1
            finally:
                if wm:
                    try:
                        wm.progress_end()
                    except Exception:
                        pass

            return {'FINISHED'} if created else {'CANCELLED'}
        finally:
            model_file.close()
            for _animation_path, anim_file in loaded_animations:
                anim_file.close()

    def _create_action(self, armature: bpy.types.Object, anim_ptr, idx: int):
        """Create a Blender action from GR2 animation data"""
        if not self.gr2_file or self.gr2_file.model_count <= 0:
            return None
        return self._create_action_from_animation(
            armature=armature,
            model_ptr=self.gr2_file.get_model(0),
            skeleton_ptr=self.gr2_file.get_skeleton(0),
            anim_ptr=anim_ptr,
            idx=idx,
            animation_path=self.filepath,
            model_path=self.filepath,
        )

    def _create_runtime_action_from_animation(
        self,
        armature: bpy.types.Object,
        anim_ptr,
        idx: int,
        animation_path: str,
        model_path: str,
        model_index: int,
        skeleton_index: int,
        animation_index: int,
        action_label: str = "",
    ) -> Optional[bpy.types.Action]:
        """Create a lightweight action for on-demand Granny runtime playback."""
        if not anim_ptr:
            return None

        file_stem = Path(animation_path).stem
        native_name = gr2_native.get_animation_name(anim_ptr)
        name = native_name or file_stem or f"Animation_{idx}"
        if action_label:
            name = f"{action_label} - {name}"
        base_name = name
        suffix = 1
        while bpy.data.actions.get(name) is not None:
            name = f"{base_name}_{suffix}"
            suffix += 1

        duration = gr2_native.get_animation_duration(anim_ptr)
        time_step = gr2_native.get_animation_time_step(anim_ptr)
        oversampling = self._animation_oversampling(anim_ptr)
        fps, frames, _times = self._animation_sample_times(
            duration,
            time_step,
            oversampling=oversampling,
        )
        frame_start = frames[0] if frames else 1
        frame_end = frames[-1] if frames else frame_start

        _remember_gr2_scene_timing(self.context.scene)
        self.context.scene.render.fps = fps
        self.context.scene.render.fps_base = 1.0
        self.context.scene.frame_start = frame_start
        self.context.scene.frame_end = frame_end

        if not armature.animation_data:
            armature.animation_data_create()

        action = bpy.data.actions.new(name)
        action["gr2_animation_path"] = animation_path
        action["gr2_model_path"] = model_path
        action["gr2_import_scale"] = float(self.import_scale)
        action["gr2_rotate_x"] = float(self.rotate_x)
        action["gr2_duration"] = float(duration)
        action["gr2_time_step"] = float(time_step)
        action["gr2_oversampling"] = float(oversampling)
        action["gr2_effective_time_step"] = (
            float(time_step / max(1.0, oversampling)) if time_step > 1e-6 else 0.0
        )
        source_fps = float(1.0 / time_step) if time_step > 1e-6 else float(fps)
        action["gr2_source_fps"] = source_fps
        action["gr2_update_fps"] = int(max(1, min(240, round(source_fps * max(1.0, oversampling)))))
        action["gr2_fps"] = int(fps)
        action["gr2_frame_start"] = int(frame_start)
        action["gr2_frame_end"] = int(frame_end)
        action["gr2_runtime_exact_playback"] = True
        action["gr2_model_index"] = int(model_index)
        action["gr2_skeleton_index"] = int(skeleton_index)
        action["gr2_animation_index"] = int(animation_index)

        armature.animation_data.action = action
        armature["gr2_runtime_clock"] = 0.0
        armature.keyframe_insert(data_path='["gr2_runtime_clock"]', frame=frame_start)
        armature["gr2_runtime_clock"] = float(duration)
        armature.keyframe_insert(data_path='["gr2_runtime_clock"]', frame=frame_end)
        armature["gr2_runtime_clock"] = 0.0
        self._set_linear_interpolation(action)
        self._add_pose_markers(action, anim_ptr, frame_start, fps)
        _register_playlist_action(armature, action)
        print(
            "BlenderGR2rs: Created runtime action "
            f"'{action.name}' with duration {duration:.4f}s"
        )
        return action

    def _create_action_from_animation(
        self,
        armature: bpy.types.Object,
        model_ptr,
        skeleton_ptr,
        anim_ptr,
        idx: int,
        animation_path: str,
        model_path: str,
        action_label: str = "",
        direct_pose_bake: bool = False,
        max_fps: Optional[int] = None,
    ) -> Optional[bpy.types.Action]:
        """Create and bake a Blender action from a Granny runtime animation."""
        if not anim_ptr:
            return None

        file_stem = Path(animation_path).stem
        native_name = gr2_native.get_animation_name(anim_ptr)
        name = native_name or file_stem or f"Animation_{idx}"
        if action_label:
            name = f"{action_label} - {name}"
        base_name = name
        suffix = 1
        while bpy.data.actions.get(name) is not None:
            name = f"{base_name}_{suffix}"
            suffix += 1
        duration = gr2_native.get_animation_duration(anim_ptr)

        if not armature.animation_data:
            armature.animation_data_create()

        try:
            action = self._bake_runtime_animation_action(
                armature=armature,
                model_ptr=model_ptr,
                skeleton_ptr=skeleton_ptr,
                anim_ptr=anim_ptr,
                action_name=name,
                duration=duration,
                animation_path=animation_path,
                model_path=model_path,
                direct_pose_bake=direct_pose_bake,
                max_fps=max_fps,
            )
        except Exception as e:
            print(f"BlenderGR2rs: Failed to bake action '{name}': {e}")
            import traceback
            traceback.print_exc()
            return None

        print(f"BlenderGR2rs: Created action '{action.name}' with duration {duration:.4f}s")
        return action

    def _bake_runtime_animation_action(
        self,
        armature: bpy.types.Object,
        model_ptr,
        skeleton_ptr,
        anim_ptr,
        action_name: str,
        duration: float,
        animation_path: str,
        model_path: str,
        direct_pose_bake: bool = False,
        max_fps: Optional[int] = None,
    ) -> bpy.types.Action:
        bone_count = gr2_native.get_skeleton_bone_count(skeleton_ptr)
        if bone_count <= 0:
            raise RuntimeError("target skeleton has no bones")

        bone_names, source_bind_mats = self._source_bind_matrices(skeleton_ptr, bone_count)
        if not bone_names or len(source_bind_mats) != bone_count:
            raise RuntimeError("failed to build source bind matrices")

        mapping = self._build_animation_bone_mapping(armature, bone_names, source_bind_mats)
        if not mapping:
            raise RuntimeError("no animation bones match the target armature")

        time_step = gr2_native.get_animation_time_step(anim_ptr)
        oversampling = self._animation_oversampling(anim_ptr)
        fps, frames, times = self._animation_sample_times(
            duration,
            time_step,
            max_fps=max_fps,
            oversampling=oversampling,
        )
        _remember_gr2_scene_timing(self.context.scene)
        self.context.scene.render.fps = fps
        self.context.scene.render.fps_base = 1.0
        self.context.scene.frame_start = frames[0]
        self.context.scene.frame_end = frames[-1]

        action = bpy.data.actions.new(action_name)
        action["gr2_animation_path"] = animation_path
        action["gr2_model_path"] = model_path
        action["gr2_import_scale"] = float(self.import_scale)
        action["gr2_rotate_x"] = float(self.rotate_x)
        action["gr2_duration"] = float(duration)
        action["gr2_time_step"] = float(time_step)
        action["gr2_oversampling"] = float(oversampling)
        action["gr2_effective_time_step"] = (
            float(time_step / max(1.0, oversampling)) if time_step > 1e-6 else 0.0
        )
        source_fps = float(1.0 / time_step) if time_step > 1e-6 else float(fps)
        action["gr2_source_fps"] = source_fps
        action["gr2_update_fps"] = int(max(1, min(240, round(source_fps * max(1.0, oversampling)))))
        action["gr2_fps"] = int(fps)
        action["gr2_frame_start"] = int(frames[0])
        action["gr2_frame_end"] = int(frames[-1])
        action["gr2_direct_pose_bake"] = bool(direct_pose_bake)

        armature.animation_data.action = action

        if direct_pose_bake:
            self._direct_bake_pose_action(
                armature=armature,
                action=action,
                model_ptr=model_ptr,
                anim_ptr=anim_ptr,
                mapping=mapping,
                frames=frames,
                times=times,
            )
            self._normalize_root_pose_scale(armature, action, mapping)
            self._set_linear_interpolation(action)
            self._add_pose_markers(action, anim_ptr, frames[0], fps)
            _register_playlist_action(armature, action)
            return action

        temp_collection = bpy.data.collections.new(f"__GR2_Bake_{action.name}")
        self.context.scene.collection.children.link(temp_collection)
        empties: Dict[str, bpy.types.Object] = {}
        constraints: List[Tuple[bpy.types.PoseBone, bpy.types.Constraint]] = []
        constraint_name = "__GR2_WORLD_BAKE__"

        try:
            for item in mapping:
                empty = bpy.data.objects.new(f"GR2Bake_{item['name']}", None)
                empty.empty_display_type = 'ARROWS'
                empty.empty_display_size = 2.0
                empty.rotation_mode = 'QUATERNION'
                temp_collection.objects.link(empty)
                empties[item['name']] = empty

                pose_bone = item['pose_bone']
                pose_bone.rotation_mode = 'QUATERNION'
                for old in [c for c in pose_bone.constraints if c.name == constraint_name]:
                    pose_bone.constraints.remove(old)
                constraint = pose_bone.constraints.new(type='COPY_TRANSFORMS')
                constraint.name = constraint_name
                constraint.target = empty
                constraint.target_space = 'WORLD'
                constraint.owner_space = 'WORLD'
                if hasattr(constraint, "mix_mode"):
                    constraint.mix_mode = 'REPLACE'
                constraints.append((pose_bone, constraint))

            with gr2_native.ModelAnimationSampler(model_ptr, anim_ptr, bone_count) as sampler:
                for frame, time_seconds in zip(frames, times):
                    use_composite = getattr(sampler, "has_composite_matrices", False)
                    sampled = (
                        sampler.sample_composite_matrices(time_seconds)
                        if use_composite
                        else sampler.sample_world_matrices(time_seconds)
                    )
                    for item in mapping:
                        raw_matrix = sampled[item['index']]
                        if raw_matrix is None:
                            continue
                        source_matrix = self._granny_row_major_to_blender_matrix(raw_matrix)
                        if abs(self.rotate_x) > 0.001:
                            source_matrix = Matrix.Rotation(math.radians(self.rotate_x), 4, 'X') @ source_matrix
                        if use_composite:
                            target_pose = source_matrix @ item['blender_rest']
                        else:
                            target_pose = source_matrix @ item['source_bind_inverse'] @ item['blender_rest']
                        empty = empties[item['name']]
                        empty.matrix_world = armature.matrix_world @ target_pose
                        empty.keyframe_insert(data_path="location", frame=frame)
                        empty.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                        empty.keyframe_insert(data_path="scale", frame=frame)

            self._set_linear_interpolation_for_objects(empties.values())
            self._bake_constraints_to_action(armature, action, frames[0], frames[-1], [m['name'] for m in mapping])
        finally:
            for pose_bone, constraint in constraints:
                if any(existing == constraint for existing in pose_bone.constraints):
                    pose_bone.constraints.remove(constraint)
            temp_actions = []
            for empty in list(empties.values()):
                temp_action = empty.animation_data.action if empty.animation_data else None
                if temp_action:
                    temp_actions.append(temp_action)
                    empty.animation_data.action = None
                bpy.data.objects.remove(empty, do_unlink=True)
            for temp_action in temp_actions:
                if temp_action.users == 0:
                    bpy.data.actions.remove(temp_action)
            bpy.data.collections.remove(temp_collection)

        self._normalize_root_pose_scale(armature, action, mapping)
        self._set_linear_interpolation(action)
        self._add_pose_markers(action, anim_ptr, frames[0], fps)
        _register_playlist_action(armature, action)
        return action

    def _direct_bake_pose_action(
        self,
        armature: bpy.types.Object,
        action: bpy.types.Action,
        model_ptr,
        anim_ptr,
        mapping: List[Dict[str, Any]],
        frames: List[int],
        times: List[float],
    ):
        """Bake an embedded animation directly onto pose bones.

        This avoids the temporary-empty plus NLA-bake path used by external
        imports. That path is more exact, but it blocks Blender for minutes on
        long embedded character clips.
        """
        context = self.context
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        bpy.ops.object.select_all(action='DESELECT')
        armature.select_set(True)
        context.view_layer.objects.active = armature
        armature.animation_data.action = action

        for item in mapping:
            item['pose_bone'].rotation_mode = 'QUATERNION'

        bone_count = max((int(item['index']) for item in mapping), default=-1) + 1
        with gr2_native.ModelAnimationSampler(model_ptr, anim_ptr, bone_count) as sampler:
            use_composite = getattr(sampler, "has_composite_matrices", False)
            for frame, time_seconds in zip(frames, times):
                sampled = (
                    sampler.sample_composite_matrices(time_seconds)
                    if use_composite
                    else sampler.sample_world_matrices(time_seconds)
                )
                for item in mapping:
                    raw_matrix = sampled[item['index']]
                    if raw_matrix is None:
                        continue
                    source_matrix = self._granny_row_major_to_blender_matrix(raw_matrix)
                    if abs(self.rotate_x) > 0.001:
                        source_matrix = Matrix.Rotation(math.radians(self.rotate_x), 4, 'X') @ source_matrix
                    if use_composite:
                        target_pose = source_matrix @ item['blender_rest']
                    else:
                        target_pose = source_matrix @ item['source_bind_inverse'] @ item['blender_rest']
                    pose_bone = item['pose_bone']
                    pose_bone.matrix = target_pose
                    pose_bone.keyframe_insert(data_path="location", frame=frame)
                    pose_bone.keyframe_insert(data_path="rotation_quaternion", frame=frame)
                    pose_bone.keyframe_insert(data_path="scale", frame=frame)

        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

    def _source_bind_matrices(self, skeleton_ptr, bone_count: int):
        """Return source bone names and bind matrices in Blender matrix convention."""
        bone_names: List[str] = []
        parent_indices: List[int] = []
        local_matrices: List[Matrix] = []

        for bi in range(bone_count):
            bone_names.append(gr2_native.get_bone_name(skeleton_ptr, bi) or f"Bone_{bi}")
            parent_indices.append(gr2_native.get_bone_parent_index(skeleton_ptr, bi))
            local_matrices.append(self._granny_transform_to_matrix(
                gr2_native.get_bone_local_transform(skeleton_ptr, bi)
            ))

        bind_mats: List[Matrix] = [Matrix.Identity(4) for _ in range(bone_count)]
        used_inverse_world = False
        if hasattr(gr2_native, "get_bone_inverse_world"):
            sample = gr2_native.get_bone_inverse_world(skeleton_ptr, 0)
            if sample is not None and len(sample) == 16:
                used_inverse_world = True
                for bi in range(bone_count):
                    inv_world_values = gr2_native.get_bone_inverse_world(skeleton_ptr, bi)
                    if inv_world_values is None or len(inv_world_values) != 16:
                        used_inverse_world = False
                        break
                    inv_world = self._granny_row_major_to_blender_matrix(inv_world_values)
                    try:
                        bind_mats[bi] = inv_world.inverted()
                    except ValueError:
                        used_inverse_world = False
                        break

        if not used_inverse_world:
            for bi in range(bone_count):
                pidx = parent_indices[bi]
                if 0 <= pidx < bi:
                    bind_mats[bi] = bind_mats[pidx] @ local_matrices[bi]
                else:
                    bind_mats[bi] = local_matrices[bi].copy()

        if abs(self.rotate_x) > 0.001:
            axis_fix = Matrix.Rotation(math.radians(self.rotate_x), 4, 'X')
            bind_mats = [axis_fix @ mat for mat in bind_mats]

        return bone_names, bind_mats

    def _build_animation_bone_mapping(
        self,
        armature: bpy.types.Object,
        bone_names: List[str],
        source_bind_mats: List[Matrix],
    ) -> List[Dict[str, Any]]:
        mapping: List[Dict[str, Any]] = []
        missing: List[str] = []

        for index, bone_name in enumerate(bone_names):
            pose_bone = armature.pose.bones.get(bone_name)
            rest_bone = armature.data.bones.get(bone_name)
            if pose_bone is None or rest_bone is None:
                missing.append(bone_name)
                continue
            try:
                source_bind_inverse = source_bind_mats[index].inverted()
            except ValueError:
                source_bind_inverse = source_bind_mats[index].inverted_safe()
            mapping.append({
                "index": index,
                "name": bone_name,
                "pose_bone": pose_bone,
                "source_bind_inverse": source_bind_inverse,
                "blender_rest": rest_bone.matrix_local.copy(),
            })

        if missing:
            preview = ", ".join(missing[:8])
            suffix = "..." if len(missing) > 8 else ""
            print(f"BlenderGR2rs: Animation skipped {len(missing)} missing bones: {preview}{suffix}")

        return mapping

    def _animation_oversampling(self, anim_ptr) -> float:
        oversampling = gr2_native.get_animation_oversampling(anim_ptr)
        if not math.isfinite(oversampling) or oversampling <= 0.0:
            return 1.0
        return max(1.0, min(16.0, float(oversampling)))

    def _animation_sample_times(
        self,
        duration: float,
        time_step: float,
        max_fps: Optional[int] = None,
        oversampling: float = 1.0,
    ):
        duration = max(0.0, float(duration))
        time_step = float(time_step) if time_step else 0.0
        max_fps = int(max_fps) if max_fps else 0
        oversampling = float(oversampling) if oversampling else 1.0
        if not math.isfinite(oversampling) or oversampling <= 0.0:
            oversampling = 1.0

        if time_step > 1e-6:
            # Granny's TimeStep is the local-frame timeline. Oversampling is
            # kept as metadata/update-rate guidance, not a timeline multiplier.
            sample_step = time_step
            fps_float = 1.0 / sample_step
            fps = max(1, min(240, int(round(fps_float))))
            if max_fps > 0 and fps > max_fps:
                sample_fps = max_fps
                sample_count = max(1, int(round(duration * sample_fps)) + 1)
                times = [min(i / sample_fps, duration) for i in range(sample_count)]
            else:
                sample_count = max(1, int(round(duration / sample_step)) + 1)
                times = [min(i * sample_step, duration) for i in range(sample_count)]
            if times and times[-1] < duration - 1e-5:
                times.append(duration)
        else:
            fps = int(self.context.scene.render.fps) if self.context.scene.render.fps > 0 else 30
            sample_fps = max_fps if max_fps > 0 and fps > max_fps else fps
            sample_count = max(1, int(round(duration * sample_fps)) + 1)
            times = [min(i / sample_fps, duration) for i in range(sample_count)]

        if not times:
            times = [0.0]

        frames: List[int] = []
        last_frame = 0
        for time_seconds in times:
            frame = max(1, int(round(1 + time_seconds * fps)))
            if frame <= last_frame:
                frame = last_frame + 1
            frames.append(frame)
            last_frame = frame
        return fps, frames, times

    def _bake_constraints_to_action(
        self,
        armature: bpy.types.Object,
        action: bpy.types.Action,
        frame_start: int,
        frame_end: int,
        bone_names: List[str],
    ):
        context = self.context
        if context.object and context.object.mode != 'OBJECT':
            bpy.ops.object.mode_set(mode='OBJECT')

        bpy.ops.object.select_all(action='DESELECT')
        armature.select_set(True)
        context.view_layer.objects.active = armature
        bpy.ops.object.mode_set(mode='POSE')

        armature.animation_data.action = action
        kwargs = {
            "frame_start": int(frame_start),
            "frame_end": int(frame_end),
            "step": 1,
            "only_selected": False,
            "visual_keying": True,
            "clear_constraints": False,
            "clear_parents": False,
            "use_current_action": True,
            "clean_curves": False,
            "bake_types": {'POSE'},
        }
        try:
            bpy.ops.nla.bake(**kwargs)
        except TypeError:
            kwargs.pop("clean_curves", None)
            bpy.ops.nla.bake(**kwargs)
        finally:
            bpy.ops.object.mode_set(mode='OBJECT')

    def _set_linear_interpolation(self, action: bpy.types.Action):
        for fcurve in self._iter_action_fcurves(action):
            for keyframe in fcurve.keyframe_points:
                keyframe.interpolation = 'LINEAR'

    def _normalize_root_pose_scale(
        self,
        armature: bpy.types.Object,
        action: bpy.types.Action,
        mapping: List[Dict[str, Any]],
    ):
        """Keep object/import scale out of root-bone animation curves."""
        if not armature or not action:
            return

        root_scale_paths = set()
        for item in mapping:
            pose_bone = item.get("pose_bone")
            rest_bone = getattr(pose_bone, "bone", None)
            if not pose_bone or not rest_bone or rest_bone.parent is not None:
                continue
            root_scale_paths.add(pose_bone.path_from_id("scale"))

        if not root_scale_paths:
            return

        changed = False
        for fcurve in self._iter_action_fcurves(action):
            if fcurve.data_path not in root_scale_paths:
                continue
            for keyframe in fcurve.keyframe_points:
                keyframe.co.y = 1.0
                keyframe.handle_left.y = 1.0
                keyframe.handle_right.y = 1.0
                changed = True
            try:
                fcurve.update()
            except Exception:
                pass

        if changed:
            for path in root_scale_paths:
                bone_name = path.split('"')[1] if '"' in path else path
                pose_bone = armature.pose.bones.get(bone_name)
                if pose_bone:
                    pose_bone.scale = (1.0, 1.0, 1.0)
            action["gr2_root_scale_normalized"] = True

    def _iter_action_fcurves(self, action: bpy.types.Action):
        """Yield FCurves from both legacy and Blender 4.4+ layered actions."""
        if not action:
            return
        if hasattr(action, "fcurves"):
            for fcurve in action.fcurves:
                yield fcurve
        if not hasattr(action, "layers"):
            return
        for layer in action.layers:
            strips = getattr(layer, "strips", [])
            for strip in strips:
                channelbags = getattr(strip, "channelbags", [])
                single_channelbag = getattr(strip, "channelbag", None)
                if single_channelbag:
                    channelbags = list(channelbags) + [single_channelbag]
                for channelbag in channelbags:
                    for fcurve in getattr(channelbag, "fcurves", []):
                        yield fcurve

    def _set_linear_interpolation_for_objects(self, objects):
        for obj in objects:
            if not obj.animation_data or not obj.animation_data.action:
                continue
            self._set_linear_interpolation(obj.animation_data.action)

    def _add_pose_markers(
        self,
        action: bpy.types.Action,
        anim_ptr,
        frame_start: int,
        fps: int,
    ):
        entries = gr2_native.get_animation_text_entries(anim_ptr, 0)
        for time_seconds, text, track_name in entries:
            marker_name = text or track_name or "event"
            frame = int(round(frame_start + time_seconds * fps))
            try:
                marker = action.pose_markers.new(marker_name)
                marker.frame = frame
            except Exception:
                pass

    def _bake_exact_mesh_cache(
        self,
        model_file: gr2_native.Gr2File,
        model_ptr,
        anim_ptr,
        armature: bpy.types.Object,
        action: bpy.types.Action,
        duration: float,
        animation_path: str,
        max_fps: Optional[int] = None,
    ):
        """Bake exact Granny runtime deformation to mesh shape-key caches.

        Blender pose bones cannot represent every affine transform produced by
        3ds Max biped/Granny skinning, especially twist chains with implicit
        axis frames. The armature action is still useful for timing and rough
        rig inspection; this mesh cache is the authoritative visual playback.
        """
        if model_file.mesh_count <= 0:
            return

        mesh_infos = self._collect_exact_cache_meshes(model_file, armature)
        if not mesh_infos:
            print("BlenderGR2rs: No matching meshes found for exact animation cache")
            return

        time_step = gr2_native.get_animation_time_step(anim_ptr)
        oversampling = self._animation_oversampling(anim_ptr)
        fps, frames, times = self._animation_sample_times(
            duration,
            time_step,
            max_fps=max_fps,
            oversampling=oversampling,
        )
        prefix = self._shape_key_prefix(action.name)
        shape_key_actions: Dict[str, str] = {}

        for info in mesh_infos:
            obj = info["object"]
            if obj.data.shape_keys:
                for key_block in list(obj.data.shape_keys.key_blocks)[1:]:
                    if key_block.name.startswith(prefix):
                        obj.shape_key_remove(key_block)
            if obj.data.shape_keys is None:
                obj.shape_key_add(name="Basis", from_mix=False)

            key_data = obj.data.shape_keys
            key_data.animation_data_create()
            key_action = bpy.data.actions.new(f"{prefix}_{obj.name}")
            key_action["gr2_animation_path"] = animation_path
            key_action["gr2_armature_action"] = action.name
            key_data.animation_data.action = key_action
            shape_key_actions[obj.name] = key_action.name
            info["shape_keys"] = []

            for mod in obj.modifiers:
                if mod.type == 'ARMATURE' and mod.object == armature:
                    mod.show_viewport = False
                    mod.show_render = False
                    obj["gr2_disabled_armature_modifier_for_exact_cache"] = True

        skeleton_index = int(armature.get("gr2_skeleton_index", 0))
        if skeleton_index < 0 or skeleton_index >= model_file.skeleton_count:
            skeleton_index = 0
        bone_count = gr2_native.get_skeleton_bone_count(model_file.get_skeleton(skeleton_index))
        with gr2_native.ModelAnimationSampler(model_ptr, anim_ptr, bone_count) as sampler:
            for frame, time_seconds in zip(frames, times):
                matrices = sampler.sample_composite_matrices(time_seconds)
                for info in mesh_infos:
                    obj = info["object"]
                    key = obj.shape_key_add(name=f"{prefix}_{frame:04d}", from_mix=False)
                    deformed = self._deform_mesh_positions(
                        info["positions"],
                        info["indices"],
                        info["weights"],
                        info["stride"],
                        matrices,
                        info.get("mesh_to_skeleton_bones"),
                    )
                    for vertex_index, co in enumerate(deformed):
                        key.data[vertex_index].co = co

                    key.value = 0.0
                    if frame > frames[0]:
                        key.keyframe_insert("value", frame=frame - 1)
                    key.value = 1.0
                    key.keyframe_insert("value", frame=frame)
                    key.value = 0.0
                    if frame < frames[-1]:
                        key.keyframe_insert("value", frame=frame + 1)
                    key.value = 0.0
                    info["shape_keys"].append(key)

        for info in mesh_infos:
            obj = info["object"]
            key_action = obj.data.shape_keys.animation_data.action
            for fcurve in self._iter_action_fcurves(key_action):
                for keyframe in fcurve.keyframe_points:
                    keyframe.interpolation = 'CONSTANT'
            obj["gr2_exact_mesh_cache"] = True
            obj["gr2_exact_mesh_cache_action"] = action.name
            for key in info["shape_keys"]:
                key.value = 0.0

        action["gr2_exact_mesh_cache"] = True
        _json_prop_store(action, "gr2_shape_key_actions", shape_key_actions)
        _register_playlist_action(armature, action)
        print(
            "BlenderGR2rs: Exact mesh cache baked "
            f"({len(mesh_infos)} meshes, {len(frames)} frames, fps={fps})"
        )

    def _collect_exact_cache_meshes(
        self,
        model_file: gr2_native.Gr2File,
        armature: bpy.types.Object,
    ) -> List[Dict[str, Any]]:
        skeleton_index = int(armature.get("gr2_skeleton_index", 0))
        if skeleton_index < 0 or skeleton_index >= model_file.skeleton_count:
            skeleton_index = 0
        skeleton_ptr = model_file.get_skeleton(skeleton_index) if model_file.skeleton_count > 0 else None

        mesh_by_index: Dict[int, bpy.types.Object] = {}
        mesh_name_to_index: Dict[str, int] = {}
        for mesh_index in range(model_file.mesh_count):
            mesh_ptr = model_file.get_mesh(mesh_index)
            mesh_name = gr2_native.get_mesh_name(mesh_ptr) or f"Mesh_{mesh_index}"
            mesh_name_to_index[mesh_name] = mesh_index

        for obj in self.context.scene.objects:
            if obj.type != 'MESH':
                continue
            if obj.get("gr2_recovered_model_mesh", False):
                continue
            has_target_armature = obj.parent == armature or any(
                mod.type == 'ARMATURE' and mod.object == armature
                for mod in obj.modifiers
            )
            if not has_target_armature:
                continue
            mesh_index = obj.get("gr2_mesh_index", None)
            if mesh_index is None:
                mesh_index = mesh_name_to_index.get(obj.name)
            if mesh_index is None:
                continue
            mesh_index = int(mesh_index)
            if 0 <= mesh_index < model_file.mesh_count:
                mesh_by_index[mesh_index] = obj

        infos: List[Dict[str, Any]] = []
        for mesh_index, obj in sorted(mesh_by_index.items()):
            mesh_ptr = model_file.get_mesh(mesh_index)
            positions = gr2_native.copy_mesh_positions(mesh_ptr)
            indices, weights, stride = gr2_native.copy_mesh_bone_weights(mesh_ptr)
            if not positions or not indices or not weights or stride <= 0:
                continue
            mesh_to_skeleton_bones = None
            override_mapping = obj.get("gr2_mesh_binding_bone_indices", None)
            if override_mapping:
                mesh_to_skeleton_bones = [int(value) for value in override_mapping]
            elif skeleton_ptr:
                mesh_to_skeleton_bones = gr2_native.copy_mesh_binding_bone_indices(
                    mesh_ptr, skeleton_ptr, skeleton_ptr
                )
            if mesh_to_skeleton_bones:
                obj["gr2_mesh_binding_bone_count"] = len(mesh_to_skeleton_bones)
            else:
                print(
                    "BlenderGR2rs: Exact cache using raw bone indices for "
                    f"'{obj.name}' because MeshBinding remap is unavailable"
                )
            if len(positions) != len(obj.data.vertices):
                print(
                    "BlenderGR2rs: Exact cache skipped "
                    f"'{obj.name}' vertex-count mismatch "
                    f"({len(obj.data.vertices)} Blender vs {len(positions)} GR2)"
                )
                continue
            infos.append({
                "object": obj,
                "mesh_index": mesh_index,
                "positions": positions,
                "indices": indices,
                "weights": weights,
                "stride": stride,
                "mesh_to_skeleton_bones": mesh_to_skeleton_bones,
            })
        return infos

    def _deform_mesh_positions(
        self,
        positions: List[Tuple[float, float, float]],
        indices: List[int],
        weights: List[float],
        stride: int,
        matrices: List[Optional[List[float]]],
        mesh_to_skeleton_bones: Optional[List[int]] = None,
        model_placement: Optional[List[float]] = None,
    ) -> List[Vector]:
        deformed: List[Vector] = []
        for vertex_index, pos in enumerate(positions):
            base = vertex_index * stride
            acc = [0.0, 0.0, 0.0]
            used_weight = 0.0
            for slot in range(stride):
                weight = float(weights[base + slot])
                if weight <= 0.0:
                    continue
                mesh_bone_index = int(indices[base + slot])
                bone_index = self._map_mesh_bone_index(
                    mesh_bone_index, mesh_to_skeleton_bones, len(matrices)
                )
                if bone_index is None:
                    continue
                matrix = matrices[bone_index]
                if matrix is None:
                    continue
                x, y, z = pos
                transformed = (
                    x * matrix[0] + y * matrix[4] + z * matrix[8] + matrix[12],
                    x * matrix[1] + y * matrix[5] + z * matrix[9] + matrix[13],
                    x * matrix[2] + y * matrix[6] + z * matrix[10] + matrix[14],
                )
                acc[0] += transformed[0] * weight
                acc[1] += transformed[1] * weight
                acc[2] += transformed[2] * weight
                used_weight += weight

            if used_weight <= 0.0:
                final_pos = pos
            else:
                final_pos = (acc[0], acc[1], acc[2])
            if model_placement:
                final_pos = self._transform_granny_position(final_pos, model_placement)
            deformed.append(self._rotate_position(final_pos))
        return deformed

    def _deform_mesh_positions_flat(
        self,
        positions: List[Tuple[float, float, float]],
        indices: List[int],
        weights: List[float],
        stride: int,
        matrices: List[Optional[List[float]]],
        mesh_to_skeleton_bones: Optional[List[int]] = None,
        model_placement: Optional[List[float]] = None,
    ) -> List[float]:
        flat: List[float] = []
        rotate_x = float(getattr(self, "rotate_x", 0.0) or 0.0)
        if abs(rotate_x) >= 0.001:
            radians = math.radians(rotate_x)
            cos_r = math.cos(radians)
            sin_r = math.sin(radians)
        else:
            cos_r = 1.0
            sin_r = 0.0

        for vertex_index, pos in enumerate(positions):
            base = vertex_index * stride
            acc_x = 0.0
            acc_y = 0.0
            acc_z = 0.0
            used_weight = 0.0
            x, y, z = pos
            for slot in range(stride):
                weight = float(weights[base + slot])
                if weight <= 0.0:
                    continue
                mesh_bone_index = int(indices[base + slot])
                bone_index = self._map_mesh_bone_index(
                    mesh_bone_index, mesh_to_skeleton_bones, len(matrices)
                )
                if bone_index is None:
                    continue
                matrix = matrices[bone_index]
                if matrix is None:
                    continue
                transformed_x = x * matrix[0] + y * matrix[4] + z * matrix[8] + matrix[12]
                transformed_y = x * matrix[1] + y * matrix[5] + z * matrix[9] + matrix[13]
                transformed_z = x * matrix[2] + y * matrix[6] + z * matrix[10] + matrix[14]
                acc_x += transformed_x * weight
                acc_y += transformed_y * weight
                acc_z += transformed_z * weight
                used_weight += weight

            if used_weight <= 0.0:
                final_x, final_y, final_z = pos
            else:
                final_x, final_y, final_z = acc_x, acc_y, acc_z
            if model_placement:
                final_x, final_y, final_z = self._transform_granny_position(
                    (final_x, final_y, final_z),
                    model_placement,
                )
            flat.extend((
                final_x,
                final_y * cos_r - final_z * sin_r,
                final_y * sin_r + final_z * cos_r,
            ))
        return flat

    def _shape_key_prefix(self, action_name: str) -> str:
        safe = "".join(ch if ch.isalnum() else "_" for ch in action_name)
        safe = safe.strip("_") or "Animation"
        if len(safe) > 48:
            safe = safe[-48:]
        return f"GR2Cache_{safe}"

