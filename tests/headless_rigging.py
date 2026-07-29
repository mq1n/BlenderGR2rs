"""Deterministic Blender 5.2 rig-transfer and humanoid auto-rig scenarios."""

from __future__ import annotations

import importlib.util
import json as _autorig_json
import math as _autorig_math
import sys
from pathlib import Path

import bpy
from mathutils import Matrix, Vector as _AutoRigVector



_ADDON_DIR = Path(__file__).resolve().parents[1] / "BlenderGR2rs"
_MODULE_PATH = _ADDON_DIR / "gr2_rigging.py"
_SPEC = importlib.util.spec_from_file_location("gr2_rigging_headless", _MODULE_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError(f"could not load {_MODULE_PATH}")
rigging = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = rigging
_SPEC.loader.exec_module(rigging)


# Transfer helpers and scenarios are inserted above the auto-rig boundary.


def _reset_scene() -> None:
    active = bpy.context.view_layer.objects.active
    if active is not None and active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in tuple(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for datablocks in (bpy.data.meshes, bpy.data.armatures, bpy.data.actions):
        for datablock in tuple(datablocks):
            if datablock.users == 0:
                datablocks.remove(datablock)
    bpy.context.view_layer.update()


def _create_mesh(name, vertices, faces):
    data = bpy.data.meshes.new(f"{name}_Data")
    data.from_pydata(vertices, (), faces)
    data.update()
    obj = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(obj)
    return obj


def _create_armature(name, bones):
    data = bpy.data.armatures.new(f"{name}_Data")
    armature = bpy.data.objects.new(name, data)
    bpy.context.collection.objects.link(armature)
    for obj in tuple(bpy.context.selected_objects):
        obj.select_set(False)
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.ops.object.mode_set(mode="EDIT")
    edit_bones = {}
    for bone_name, _parent_name, head, tail in bones:
        bone = data.edit_bones.new(bone_name)
        bone.head = head
        bone.tail = tail
        edit_bones[bone_name] = bone
    for bone_name, parent_name, _head, _tail in bones:
        if parent_name is not None:
            edit_bones[bone_name].parent = edit_bones[parent_name]
    bpy.ops.object.mode_set(mode="OBJECT")
    return armature


def _add_armature_modifier(mesh, armature, *, show_viewport=True, show_render=True):
    modifier = mesh.modifiers.new(name="Source Armature", type="ARMATURE")
    modifier.object = armature
    modifier.show_viewport = show_viewport
    modifier.show_render = show_render
    return modifier


def _assign_weights(mesh, assignments):
    group_names = sorted(
        {name for weights in assignments.values() for name in weights},
        key=lambda name: (rigging.normalize_bone_name(name), name),
    )
    groups = {name: mesh.vertex_groups.new(name=name) for name in group_names}
    for vertex_index, weights in assignments.items():
        for name, weight in weights.items():
            groups[name].add([vertex_index], weight, "REPLACE")
    return groups


def _vertex_weights(mesh, vertex_index):
    names = {group.index: group.name for group in mesh.vertex_groups}
    return {
        names[membership.group]: float(membership.weight)
        for membership in mesh.data.vertices[vertex_index].groups
    }


def _mesh_fingerprint(mesh):
    return (
        tuple(tuple(float(value) for value in vertex.co) for vertex in mesh.data.vertices),
        tuple(
            (
                group.name,
                bool(group.lock_weight),
                tuple(
                    (vertex.index, _vertex_weights(mesh, vertex.index).get(group.name))
                    for vertex in mesh.data.vertices
                    if group.name in _vertex_weights(mesh, vertex.index)
                ),
            )
            for group in mesh.vertex_groups
        ),
        tuple(
            (
                modifier.name,
                modifier.type,
                modifier.object.name if modifier.type == "ARMATURE" and modifier.object else None,
                bool(modifier.show_viewport),
                bool(modifier.show_render),
            )
            for modifier in mesh.modifiers
        ),
        tuple(tuple(float(value) for value in row) for row in mesh.matrix_world),
    )


def _create_root_action(armature):
    action = bpy.data.actions.new(f"{armature.name}_Action")
    armature.animation_data_create()
    armature.animation_data.action = action
    root = armature.pose.bones["Root"]
    root.location = (0.0, 0.0, 0.0)
    root.keyframe_insert(data_path="location", frame=1.0, group="Root")
    root.location = (0.1, 0.0, 0.0)
    root.keyframe_insert(data_path="location", frame=5.0, group="Root")
    root.location = (0.0, 0.0, 0.0)
    return action


def _set_pose_state(armature, other_selected, frame):
    active = bpy.context.view_layer.objects.active
    if active is not None and active.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in tuple(bpy.context.selected_objects):
        obj.select_set(False)
    for obj in other_selected:
        obj.select_set(True)
    armature.select_set(True)
    bpy.context.view_layer.objects.active = armature
    bpy.context.scene.frame_set(frame)
    bpy.ops.object.mode_set(mode="POSE")
    return tuple(sorted(obj.name for obj in bpy.context.selected_objects))


def _assert_close(actual, expected, message):
    if abs(float(actual) - float(expected)) > 1.0e-5:
        raise AssertionError(f"{message}: expected {expected!r}, got {actual!r}")


def scenario_barycentric_copy_preserves_source_and_state() -> None:
    _reset_scene()
    armature = _create_armature(
        "SourceRig",
        (
            ("Root", None, (0.0, 0.0, 0.0), (0.0, 0.5, 0.0)),
            ("Tip", "Root", (0.0, 0.5, 0.0), (0.0, 1.0, 0.0)),
            ("Locked", "Root", (0.0, 0.5, 0.0), (0.5, 0.5, 0.0)),
        ),
    )
    source = _create_mesh(
        "SourceMesh",
        ((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0)),
        ((0, 1, 2),),
    )
    source.matrix_world = Matrix.Translation((2.0, 3.0, 0.0))
    source_groups = _assign_weights(
        source,
        {
            0: {"Root": 1.0},
            1: {"Tip": 1.0},
            2: {"Root": 0.5, "Tip": 0.5},
        },
    )
    if set(source_groups) != {"Root", "Tip"}:
        raise AssertionError("source groups were not created deterministically")
    source_modifier = _add_armature_modifier(
        source,
        armature,
        show_viewport=False,
        show_render=False,
    )
    action = _create_root_action(armature)
    target = _create_mesh(
        "TargetMesh",
        (
            (2.5, 3.5, 0.0),
            (2.2, 3.2, 0.0),
            (3.2, 3.2, 0.0),
            (2.2, 4.2, 0.0),
        ),
        ((0, 1, 2), (0, 3, 1)),
    )
    locked = target.vertex_groups.new(name="Locked")
    locked.lock_weight = True
    locked.add([vertex.index for vertex in target.data.vertices], 0.2, "REPLACE")

    source_before = _mesh_fingerprint(source)
    selected_before = _set_pose_state(armature, (source,), 9)
    result = rigging.transfer_model_rig(
        bpy.context,
        source,
        target,
        armature_mode="COPY",
        max_influences=3,
        retarget_action=True,
    )

    if not result.copied_armature or result.armature is armature:
        raise AssertionError("copy mode did not create a distinct armature")
    if result.armature.data is armature.data:
        raise AssertionError("copy mode reused source armature data")
    if result.modifier.object is not result.armature:
        raise AssertionError("target modifier does not reference copied armature")
    if result.action is None or result.action is action:
        raise AssertionError("copy mode did not create a distinct retargeted action")
    if result.armature.animation_data.action is not result.action:
        raise AssertionError("retargeted action is not assigned to copied armature")
    if armature.animation_data.action is not action:
        raise AssertionError("source action was mutated")
    if _mesh_fingerprint(source) != source_before:
        raise AssertionError("source mesh, groups, transform, or modifiers were mutated")
    if source_modifier.show_viewport or source_modifier.show_render:
        raise AssertionError("source modifier visibility was not restored")

    first = _vertex_weights(target, 0)
    _assert_close(first["Locked"], 0.2, "locked weight")
    _assert_close(first["Root"], 0.5, "barycentric Root weight")
    _assert_close(first["Tip"], 0.3, "barycentric Tip weight")
    for vertex in target.data.vertices:
        weights = _vertex_weights(target, vertex.index)
        _assert_close(sum(weights.values()), 1.0, f"vertex {vertex.index} normalization")
        if len([weight for weight in weights.values() if weight > 0.0]) > 3:
            raise AssertionError(f"vertex {vertex.index} exceeded influence limit")
    if result.weights.unweighted_vertices:
        raise AssertionError(f"unweighted vertices: {result.weights.unweighted_vertices!r}")
    if bpy.context.view_layer.objects.active is not armature or armature.mode != "POSE":
        raise AssertionError("active object or pose mode was not restored")
    if tuple(sorted(obj.name for obj in bpy.context.selected_objects)) != selected_before:
        raise AssertionError("selection was not restored")
    if bpy.context.scene.frame_current != 9:
        raise AssertionError("frame was not restored")


def scenario_reuse_prunes_influences_and_preserves_locked_group() -> None:
    _reset_scene()
    armature = _create_armature(
        "ReuseRig",
        (
            ("Root", None, (0.0, 0.0, 0.0), (0.0, 0.5, 0.0)),
            ("A", "Root", (0.0, 0.5, 0.0), (0.1, 1.0, 0.0)),
            ("B", "Root", (0.0, 0.5, 0.0), (0.2, 1.0, 0.0)),
            ("C", "Root", (0.0, 0.5, 0.0), (0.3, 1.0, 0.0)),
            ("Locked", "Root", (0.0, 0.5, 0.0), (-0.1, 1.0, 0.0)),
        ),
    )
    source = _create_mesh(
        "WeightedSource",
        ((0.0, 0.0, 0.0), (2.0, 0.0, 0.0), (0.0, 2.0, 0.0)),
        ((0, 1, 2),),
    )
    repeated = {"Root": 0.4, "A": 0.3, "B": 0.2, "C": 0.1}
    _assign_weights(source, {index: repeated for index in range(3)})
    _add_armature_modifier(source, armature)
    target = _create_mesh("PrunedTarget", ((0.5, 0.5, 0.0),), ())
    locked = target.vertex_groups.new(name="Locked")
    locked.lock_weight = True
    locked.add([0], 0.25, "REPLACE")
    source_before = _mesh_fingerprint(source)
    bpy.context.view_layer.objects.active = target
    target.select_set(True)

    result = rigging.transfer_model_rig(
        bpy.context,
        source,
        target,
        armature_mode="REUSE",
        max_influences=2,
    )

    if result.armature is not armature or result.copied_armature:
        raise AssertionError("reuse mode did not reuse the source armature")
    if result.modifier.object is not armature:
        raise AssertionError("reuse modifier does not reference source armature")
    weights = _vertex_weights(target, 0)
    if set(weights) != {"Locked", "Root"}:
        raise AssertionError(f"deterministic pruning kept the wrong groups: {weights!r}")
    _assert_close(weights["Locked"], 0.25, "locked weight")
    _assert_close(weights["Root"], 0.75, "remaining normalized weight")
    _assert_close(sum(weights.values()), 1.0, "pruned vertex normalization")
    if result.weights.pruned_influence_count != 3:
        raise AssertionError(
            f"expected three pruned influences, got {result.weights.pruned_influence_count}"
        )
    if result.weights.unweighted_vertices:
        raise AssertionError("reuse transfer left an unweighted vertex")
    if _mesh_fingerprint(source) != source_before:
        raise AssertionError("reuse transfer mutated source data")


def scenario_failure_rolls_back_and_restores_state() -> None:
    _reset_scene()
    armature = _create_armature(
        "FailureRig",
        (("Root", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    source = _create_mesh(
        "FacelessSource",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        (),
    )
    _assign_weights(source, {0: {"Root": 1.0}, 1: {"Root": 1.0}, 2: {"Root": 1.0}})
    source_modifier = _add_armature_modifier(
        source,
        armature,
        show_viewport=False,
        show_render=True,
    )
    action = _create_root_action(armature)
    target = _create_mesh("FailureTarget", ((0.25, 0.25, 0.0),), ())
    sentinel = target.vertex_groups.new(name="Sentinel")
    sentinel.lock_weight = True
    sentinel.add([0], 0.375, "REPLACE")
    target_before = _mesh_fingerprint(target)
    armature_count = len(bpy.data.armatures)
    selected_before = _set_pose_state(armature, (source, target), 13)

    try:
        rigging.transfer_model_rig(
            bpy.context,
            source,
            target,
            armature_mode="COPY",
            max_influences=4,
        )
    except rigging.RigTransferError as exc:
        if "no triangles" not in str(exc):
            raise AssertionError(f"unexpected refusal diagnostic: {exc}") from exc
    else:
        raise AssertionError("faceless source transfer was not refused")

    if _mesh_fingerprint(target) != target_before:
        raise AssertionError("failed transfer did not restore target groups/modifiers")
    if len(bpy.data.armatures) != armature_count:
        raise AssertionError("failed copy left an armature datablock behind")
    if source_modifier.show_viewport or not source_modifier.show_render:
        raise AssertionError("failed transfer did not restore source modifier state")
    if armature.animation_data.action is not action:
        raise AssertionError("failed transfer did not restore source action")
    if bpy.context.view_layer.objects.active is not armature or armature.mode != "POSE":
        raise AssertionError("failed transfer did not restore active object/mode")
    if tuple(sorted(obj.name for obj in bpy.context.selected_objects)) != selected_before:
        raise AssertionError("failed transfer did not restore selection")
    if bpy.context.scene.frame_current != 13:
        raise AssertionError("failed transfer did not restore frame")


def scenario_world_space_bvh_with_nonuniform_target_scale() -> None:
    _reset_scene()
    armature = _create_armature(
        "WorldMetricRig",
        (
            ("FarX", None, (0.0, 0.0, 0.0), (0.0, 0.5, 0.0)),
            ("NearY", None, (0.2, 0.0, 0.0), (0.2, 0.5, 0.0)),
        ),
    )
    source = _create_mesh(
        "WorldMetricSource",
        (
            (10.0, -0.1, -0.1),
            (10.0, 0.1, -0.1),
            (10.0, 0.0, 0.1),
            (-0.1, 2.0, -0.1),
            (0.1, 2.0, -0.1),
            (0.0, 2.0, 0.1),
        ),
        ((0, 1, 2), (3, 4, 5)),
    )
    _assign_weights(
        source,
        {
            0: {"FarX": 1.0},
            1: {"FarX": 1.0},
            2: {"FarX": 1.0},
            3: {"NearY": 1.0},
            4: {"NearY": 1.0},
            5: {"NearY": 1.0},
        },
    )
    _add_armature_modifier(source, armature)
    target = _create_mesh("WorldMetricTarget", ((0.0, 0.0, 0.0),), ())
    target.matrix_world = Matrix.Diagonal((100.0, 1.0, 1.0, 1.0))

    result = rigging.transfer_model_rig(
        bpy.context,
        source,
        target,
        armature_mode="REUSE",
    )

    weights = _vertex_weights(target, 0)
    if weights != {"NearY": 1.0}:
        raise AssertionError(f"nearest surface was not selected in world space: {weights!r}")
    _assert_close(result.weights.maximum_surface_distance, 2.0, "world-space surface distance")


def scenario_locked_influence_cap_refuses() -> None:
    _reset_scene()
    bone_records = tuple(
        (f"Locked{index}", None, (index * 0.1, 0.0, 0.0), (index * 0.1, 0.5, 0.0))
        for index in range(5)
    )
    armature = _create_armature("LockedCapRig", bone_records)
    source = _create_mesh(
        "LockedCapSource",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0, 1, 2),),
    )
    _assign_weights(source, {index: {"Locked0": 1.0} for index in range(3)})
    _add_armature_modifier(source, armature)
    target = _create_mesh("LockedCapTarget", ((0.25, 0.25, 0.0),), ())
    for index in range(5):
        group = target.vertex_groups.new(name=f"Locked{index}")
        group.add([0], 0.2, "REPLACE")
        group.lock_weight = True
    target_before = _mesh_fingerprint(target)

    try:
        rigging.transfer_model_rig(
            bpy.context,
            source,
            target,
            armature_mode="REUSE",
            max_influences=4,
        )
    except rigging.RigTransferError as exc:
        if "locked influences" not in str(exc):
            raise AssertionError(f"unexpected locked-cap refusal: {exc}") from exc
    else:
        raise AssertionError("transfer accepted more locked influences than the configured cap")
    if _mesh_fingerprint(target) != target_before:
        raise AssertionError("locked-cap refusal mutated target groups or modifiers")


def scenario_direct_surface_transfer_refuses_edit_mode() -> None:
    _reset_scene()
    armature = _create_armature(
        "DirectModeRig",
        (("Root", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    source = _create_mesh(
        "DirectModeSource",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0, 1, 2),),
    )
    _assign_weights(source, {index: {"Root": 1.0} for index in range(3)})
    target = _create_mesh("DirectModeTarget", ((0.2, 0.2, 0.0),), ())
    sentinel = target.vertex_groups.new(name="Sentinel")
    sentinel.add([0], 0.5, "REPLACE")
    target_before = _mesh_fingerprint(target)
    bone = rigging.BoneSpec("Root", head=(0.0, 0.0, 0.0))
    bone_map = rigging.map_bones((bone,), (bone,))
    for obj in tuple(bpy.context.selected_objects):
        obj.select_set(False)
    target.select_set(True)
    bpy.context.view_layer.objects.active = target
    bpy.ops.object.mode_set(mode="EDIT")

    try:
        rigging.transfer_surface_weights(source, target, armature, bone_map)
    except rigging.RigTransferError as exc:
        if "Object mode" not in str(exc):
            raise AssertionError(f"unexpected direct-call mode refusal: {exc}") from exc
    else:
        raise AssertionError("direct surface transfer accepted an Edit-mode target")
    if target.mode != "EDIT":
        raise AssertionError("direct surface refusal changed the caller's mode")
    if _mesh_fingerprint(target) != target_before:
        raise AssertionError("direct surface refusal mutated target vertex groups")
    bpy.ops.object.mode_set(mode="OBJECT")


def _slot_fcurve_paths(action, slot):
    paths = []
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            getter = getattr(strip, "channelbag", None)
            bag = getter(slot) if callable(getter) else None
            if bag is not None:
                paths.extend(fcurve.data_path for fcurve in bag.fcurves)
    return tuple(paths)


def scenario_multislot_action_retargets_only_source_slot() -> None:
    _reset_scene()
    armature = _create_armature(
        "SlotSourceRig",
        (("Root", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    other_armature = _create_armature(
        "SlotOtherRig",
        (("OtherBone", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    source = _create_mesh(
        "SlotSourceMesh",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0, 1, 2),),
    )
    _assign_weights(source, {index: {"Root": 1.0} for index in range(3)})
    _add_armature_modifier(source, armature)
    target = _create_mesh("SlotTargetMesh", ((0.2, 0.2, 0.0),), ())

    action = bpy.data.actions.new("SharedMultiSlotAction")
    if not hasattr(action, "slots"):
        raise AssertionError("Blender action-slot API is unavailable")
    source_slot = action.slots.new(id_type="OBJECT", name=armature.name)
    other_slot = action.slots.new(id_type="OBJECT", name=other_armature.name)
    armature.animation_data_create()
    armature.animation_data.action = action
    armature.animation_data.action_slot = source_slot
    armature.pose.bones["Root"].location = (0.1, 0.0, 0.0)
    armature.pose.bones["Root"].keyframe_insert(data_path="location", frame=1.0, group="Root")
    other_armature.animation_data_create()
    other_armature.animation_data.action = action
    other_armature.animation_data.action_slot = other_slot
    other_armature.pose.bones["OtherBone"].location = (0.0, 0.1, 0.0)
    other_armature.pose.bones["OtherBone"].keyframe_insert(
        data_path="location",
        frame=1.0,
        group="OtherBone",
    )
    armature.animation_data.action = action
    armature.animation_data.action_slot = source_slot
    source_slot_index = tuple(action.slots).index(source_slot)
    other_slot_index = tuple(action.slots).index(other_slot)

    result = rigging.transfer_model_rig(
        bpy.context,
        source,
        target,
        armature_mode="COPY",
        retarget_action=True,
        action=action,
    )

    target_animation = result.armature.animation_data
    if target_animation is None or target_animation.action is not result.action:
        raise AssertionError("copied action was not assigned to the copied armature")
    copied_slots = tuple(result.action.slots)
    if target_animation.action_slot.as_pointer() != copied_slots[source_slot_index].as_pointer():
        raise AssertionError("copied armature was not bound to the source armature's copied slot")
    source_paths = _slot_fcurve_paths(result.action, copied_slots[source_slot_index])
    other_paths = _slot_fcurve_paths(result.action, copied_slots[other_slot_index])
    if not source_paths or any("OtherBone" in path for path in source_paths):
        raise AssertionError(f"source slot contains unrelated curves: {source_paths!r}")
    if not other_paths or not any("OtherBone" in path for path in other_paths):
        raise AssertionError(f"unrelated slot was rewritten or removed: {other_paths!r}")
    if (
        armature.animation_data.action is not action
        or armature.animation_data.action_slot.as_pointer() != source_slot.as_pointer()
    ):
        raise AssertionError("source armature action slot was not preserved")


def scenario_fallback_uses_first_deform_bone_below_control_root() -> None:
    _reset_scene()
    armature = _create_armature(
        "ControlRootRig",
        (
            ("ControlRoot", None, (0.0, 0.0, 0.0), (0.0, 0.5, 0.0)),
            ("Hips", "ControlRoot", (0.0, 0.5, 0.0), (0.0, 1.0, 0.0)),
            ("Arm.L", "Hips", (0.0, 1.0, 0.0), (0.5, 1.0, 0.0)),
        ),
    )
    armature.data.bones["ControlRoot"].use_deform = False
    source = _create_mesh(
        "FallbackSource",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0, 1, 2),),
    )
    _add_armature_modifier(source, armature)
    target = _create_mesh("FallbackTarget", ((0.2, 0.2, 0.0),), ())

    result = rigging.transfer_model_rig(
        bpy.context,
        source,
        target,
        armature_mode="REUSE",
    )

    weights = _vertex_weights(target, 0)
    if weights != {"Hips": 1.0}:
        raise AssertionError(f"fallback did not choose the first deform hierarchy root: {weights!r}")
    if result.weights.fallback_vertices != (0,):
        raise AssertionError("fallback vertex diagnostic was not emitted")


def scenario_conflicting_armature_modifiers_refuse() -> None:
    _reset_scene()
    armature = _create_armature(
        "ExpectedRig",
        (("Root", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    conflicting_armature = _create_armature(
        "ConflictingRig",
        (("Other", None, (0.0, 0.0, 0.0), (0.0, 1.0, 0.0)),),
    )
    source = _create_mesh(
        "ModifierSource",
        ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
        ((0, 1, 2),),
    )
    _assign_weights(source, {index: {"Root": 1.0} for index in range(3)})
    _add_armature_modifier(source, armature)
    target = _create_mesh("ModifierTarget", ((0.2, 0.2, 0.0),), ())
    matching = target.modifiers.new(name="Matching", type="ARMATURE")
    matching.object = armature
    conflicting = target.modifiers.new(name="Conflicting", type="ARMATURE")
    conflicting.object = conflicting_armature
    target_before = _mesh_fingerprint(target)

    try:
        rigging.transfer_model_rig(
            bpy.context,
            source,
            target,
            armature_mode="REUSE",
        )
    except rigging.RigTransferError as exc:
        if "different armature modifier" not in str(exc):
            raise AssertionError(f"unexpected modifier-conflict refusal: {exc}") from exc
    else:
        raise AssertionError("matching modifier hid a conflicting armature modifier")
    if _mesh_fingerprint(target) != target_before:
        raise AssertionError("modifier-conflict refusal did not roll back target state")


# --- Humanoid auto-rig scenarios ---
# AutoRig owns this section.  Keep transfer scenarios above and aggregation below.




def _autorig_append_box(vertices, faces, center, size):
    cx, cy, cz = center
    sx, sy, sz = size
    base = len(vertices)
    for x, y, z in (
        (-1.0, -1.0, -1.0),
        (1.0, -1.0, -1.0),
        (1.0, 1.0, -1.0),
        (-1.0, 1.0, -1.0),
        (-1.0, -1.0, 1.0),
        (1.0, -1.0, 1.0),
        (1.0, 1.0, 1.0),
        (-1.0, 1.0, 1.0),
    ):
        vertices.append((cx + x * sx * 0.5, cy + y * sy * 0.5, cz + z * sz * 0.5))
    faces.extend(
        tuple(base + index for index in face)
        for face in (
            (0, 1, 2, 3),
            (4, 7, 6, 5),
            (0, 4, 5, 1),
            (1, 5, 6, 2),
            (2, 6, 7, 3),
            (4, 0, 3, 7),
        )
    )


def _autorig_make_mesh(name, boxes, transform=None):
    vertices = []
    faces = []
    for _part_name, center, size in boxes:
        _autorig_append_box(vertices, faces, center, size)
    obj = _create_mesh(name, vertices, faces)
    if transform is not None:
        obj.matrix_world = transform.copy()
    return obj


def _autorig_make_dense_cape(name):
    columns = 48
    rows = 64
    vertices = []
    faces = []
    for row in range(rows + 1):
        z = 0.65 + row / rows
        for column in range(columns + 1):
            x = 0.76 + 0.48 * column / columns
            vertices.append((x, -0.33, z))
    stride = columns + 1
    for row in range(rows):
        for column in range(columns):
            first = row * stride + column
            faces.append(
                (
                    first,
                    first + 1,
                    first + stride + 1,
                    first + stride,
                )
            )
    return _create_mesh(name, vertices, faces)


def _autorig_humanoid_boxes():
    return (
        ("Torso", (0.0, 0.0, 1.255), (0.42, 0.26, 0.69)),
        ("Pelvis", (0.0, 0.0, 0.865), (0.38, 0.28, 0.25)),
        ("Neck", (0.0, 0.0, 1.66), (0.16, 0.18, 0.16)),
        ("Head", (0.0, 0.0, 1.9), (0.32, 0.30, 0.40)),
        ("UpperArm.L", (0.43, 0.0, 1.50), (0.46, 0.16, 0.16)),
        ("Forearm.L", (0.82, 0.0, 1.47), (0.34, 0.14, 0.14)),
        ("Hand.L", (1.055, 0.0, 1.45), (0.17, 0.16, 0.14)),
        ("UpperArm.R", (-0.43, 0.0, 1.50), (0.46, 0.16, 0.16)),
        ("Forearm.R", (-0.82, 0.0, 1.47), (0.34, 0.14, 0.14)),
        ("Hand.R", (-1.055, 0.0, 1.45), (0.17, 0.16, 0.14)),
        ("Thigh.L", (0.12, 0.0, 0.61), (0.18, 0.22, 0.56)),
        ("Shin.L", (0.12, 0.0, 0.21), (0.16, 0.19, 0.44)),
        ("Foot.L", (0.12, 0.11, 0.02), (0.18, 0.43, 0.12)),
        ("Thigh.R", (-0.12, 0.0, 0.61), (0.18, 0.22, 0.56)),
        ("Shin.R", (-0.12, 0.0, 0.21), (0.16, 0.19, 0.44)),
        ("Foot.R", (-0.12, 0.11, 0.02), (0.18, 0.43, 0.12)),
    )


def _autorig_make_humanoid(prefix="Humanoid", *, separate=False, transform=None):
    boxes = _autorig_humanoid_boxes()
    if not separate:
        return [_autorig_make_mesh(prefix, boxes, transform)]
    return [
        _autorig_make_mesh(
            f"{prefix}_{part_name}",
            ((part_name, center, size),),
            transform,
        )
        for part_name, center, size in boxes
    ]


def _autorig_select(objects, active=None):
    bpy.context.view_layer.update()
    for obj in bpy.context.view_layer.objects:
        if obj is not None:
            obj.select_set(False)
    for obj in objects:
        obj.select_set(True)
    bpy.context.view_layer.objects.active = active if active is not None else objects[0]


def _autorig_scene_snapshot():
    active = bpy.context.view_layer.objects.active
    return {
        "objects": tuple(
            sorted(
                (
                    obj.name,
                    obj.type,
                    tuple(group.name for group in obj.vertex_groups),
                    tuple((modifier.name, modifier.type) for modifier in obj.modifiers),
                    obj.parent.name if obj.parent is not None else None,
                )
                for obj in bpy.data.objects
            )
        ),
        "armatures": tuple(sorted(armature.name for armature in bpy.data.armatures)),
        "active": active.name if active is not None else None,
        "selected": tuple(sorted(obj.name for obj in bpy.context.selected_objects)),
        "mode": bpy.context.mode,
        "frame": (bpy.context.scene.frame_current, bpy.context.scene.frame_subframe),
    }


def _autorig_assert_finite_matrix(matrix):
    if not all(
        _autorig_math.isfinite(float(value))
        for row in matrix
        for value in row
    ):
        raise AssertionError("matrix contains a non-finite component")


def _autorig_assert_rig(armature, meshes, diagnostics):
    if armature.type != "ARMATURE" or not diagnostics.accepted:
        raise AssertionError("auto-rig did not return an accepted armature")
    if not _autorig_math.isfinite(diagnostics.confidence) or diagnostics.confidence < 0.58:
        raise AssertionError("auto-rig confidence is invalid")
    template_names = {record[0] for record in rigging.AUTORIG_BONE_TEMPLATE}
    deform_names = {
        record[0]
        for record in rigging.AUTORIG_BONE_TEMPLATE
        if record[4]
    }
    if set(armature.data.bones.keys()) != template_names:
        raise AssertionError("generated armature does not match the documented template")
    _autorig_assert_finite_matrix(armature.matrix_world)
    template = {
        record[0]: record
        for record in rigging.AUTORIG_BONE_TEMPLATE
    }
    for bone_name, parent_name, head_name, _tail_name, deform, _mirror in rigging.AUTORIG_BONE_TEMPLATE:
        bone = armature.data.bones[bone_name]
        if bone.length <= 1.0e-6:
            raise AssertionError(f"generated bone {bone.name!r} is degenerate")
        if bone.use_deform is not deform:
            raise AssertionError(f"generated bone {bone.name!r} has wrong deform flag")
        actual_parent = bone.parent.name if bone.parent is not None else None
        if actual_parent != parent_name:
            raise AssertionError(f"generated bone {bone.name!r} has wrong parent")
        expected_connect = (
            parent_name is not None
            and head_name == template[parent_name][3]
        )
        if bone.use_connect is not expected_connect:
            raise AssertionError(f"generated bone {bone.name!r} has wrong connectivity")
        _autorig_assert_finite_matrix(bone.matrix_local)
    covered_bones = set()
    for obj in meshes:
        modifiers = [modifier for modifier in obj.modifiers if modifier.type == "ARMATURE"]
        if len(modifiers) != 1 or modifiers[0].object is not armature:
            raise AssertionError(f"mesh {obj.name!r} has invalid armature modifiers")
        for vertex in obj.data.vertices:
            weights = []
            for assignment in vertex.groups:
                name = obj.vertex_groups[assignment.group].name
                if name in deform_names:
                    if not _autorig_math.isfinite(assignment.weight) or assignment.weight <= 0.0:
                        raise AssertionError("deform weight is non-finite or non-positive")
                    weights.append(assignment.weight)
                    covered_bones.add(name)
            if not weights or len(weights) > 4 or abs(sum(weights) - 1.0) > 1.0e-5:
                raise AssertionError(f"vertex {obj.name}:{vertex.index} lacks normalized coverage")
    if covered_bones != deform_names:
        raise AssertionError("not every deform bone has vertex coverage")
    payload = _autorig_json.loads(armature["gr2_autorig_diagnostics"])
    if payload["version"] != 1 or payload["accepted"] is not True:
        raise AssertionError("armature diagnostics payload is missing or unversioned")
    if payload["confidence"] != round(diagnostics.confidence, 6):
        raise AssertionError("persisted diagnostics differ from returned diagnostics")


def scenario_autorig_neutral_humanoid():
    _reset_scene()
    meshes = _autorig_make_humanoid()
    sentinel = bpy.data.objects.new("StateSentinel", None)
    bpy.context.scene.collection.objects.link(sentinel)
    _autorig_select((meshes[0], sentinel), active=sentinel)
    bpy.context.scene.frame_set(17, subframe=0.25)
    before = _autorig_scene_snapshot()
    armature, diagnostics = rigging.build_humanoid_autorig(
        bpy.context,
        meshes,
        name="NeutralHumanoidRig",
        smooth_iterations=2,
    )
    after = _autorig_scene_snapshot()
    for key in ("active", "selected", "mode", "frame"):
        if after[key] != before[key]:
            raise AssertionError(f"auto-rig did not restore context field {key!r}")
    _autorig_assert_rig(armature, meshes, diagnostics)


def scenario_autorig_asymmetric_clothing():
    _reset_scene()
    meshes = _autorig_make_humanoid("ClothedBody")
    baseline = rigging.infer_humanoid_landmarks(meshes)
    cape = _autorig_make_dense_cape("AsymmetricCape")
    if len(cape.data.vertices) <= 3000:
        raise AssertionError("dense asymmetric fixture lost its tessellation stress")
    meshes.append(cape)
    armature, diagnostics = rigging.build_humanoid_autorig(
        bpy.context,
        meshes,
        name="ClothedHumanoidRig",
    )
    pelvis = _AutoRigVector(diagnostics.landmark("pelvis").position)
    shoulder_left = _AutoRigVector(
        diagnostics.landmark("shoulder.L").position
    )
    shoulder_right = _AutoRigVector(
        diagnostics.landmark("shoulder.R").position
    )
    fitted_lateral = (shoulder_left - shoulder_right).normalized()
    for role in ("shoulder", "elbow", "wrist", "hand_tip", "hip", "knee", "ankle", "toe"):
        left = _AutoRigVector(diagnostics.landmark(f"{role}.L").position)
        right = _AutoRigVector(diagnostics.landmark(f"{role}.R").position)
        midpoint = (left + right) * 0.5
        lateral_drift = abs((midpoint - pelvis).dot(fitted_lateral))
        if lateral_drift > diagnostics.height * 1.0e-6:
            raise AssertionError(
                f"asymmetric clothing skewed mirrored landmark {role!r}; "
                f"lateral_drift={lateral_drift / diagnostics.height:.6f}h, "
                f"pelvis={tuple(round(value, 6) for value in pelvis)}, "
                f"left={tuple(round(value, 6) for value in left)}, "
                f"right={tuple(round(value, 6) for value in right)}, "
                f"midpoint={tuple(round(value, 6) for value in midpoint)}, "
                f"objects={diagnostics.object_names}, "
                f"messages={diagnostics.messages}"
            )
    for baseline_landmark in baseline.landmarks:
        clothed_landmark = diagnostics.landmark(baseline_landmark.name)
        baseline_position = _AutoRigVector(baseline_landmark.position)
        clothed_position = _AutoRigVector(clothed_landmark.position)
        delta = clothed_position - baseline_position
        shift = delta.length
        if shift > baseline.height * 0.03:
            raise AssertionError(
                f"dense asymmetric clothing shifted body landmark "
                f"{baseline_landmark.name!r} by {shift / baseline.height:.3f}h "
                f"(dx={delta.x / baseline.height:.4f}h, "
                f"dy={delta.y / baseline.height:.4f}h, "
                f"dz={delta.z / baseline.height:.4f}h; "
                f"baseline={tuple(round(value, 6) for value in baseline_position)}, "
                f"clothed={tuple(round(value, 6) for value in clothed_position)})"
            )
    _autorig_assert_rig(armature, meshes, diagnostics)


def scenario_autorig_multiple_meshes():
    _reset_scene()
    meshes = _autorig_make_humanoid("Multipart", separate=True)
    armature, diagnostics = rigging.build_humanoid_autorig(
        bpy.context,
        tuple(reversed(meshes)),
        name="MultipartHumanoidRig",
        smooth_iterations=1,
    )
    if diagnostics.object_names != tuple(sorted(obj.name for obj in meshes)):
        raise AssertionError("multi-mesh inference order is not deterministic")
    _autorig_assert_rig(armature, meshes, diagnostics)


def scenario_autorig_evaluated_mirror_modifier():
    _reset_scene()
    half_boxes = tuple(
        box
        for box in _autorig_humanoid_boxes()
        if not box[0].endswith(".R")
    )
    mirrored = _autorig_make_mesh("EvaluatedMirrorHumanoid", half_boxes)
    modifier = mirrored.modifiers.new(name="Visible Humanoid Mirror", type="MIRROR")
    modifier.use_axis[0] = True
    modifier.show_viewport = True
    if hasattr(modifier, "use_mirror_vertex_groups"):
        modifier.use_mirror_vertex_groups = True
    bpy.context.view_layer.update()
    mesh_inventory = tuple(
        sorted((mesh.name, int(mesh.as_pointer())) for mesh in bpy.data.meshes)
    )
    first = rigging.infer_humanoid_landmarks((mirrored,))
    second = rigging.infer_humanoid_landmarks((mirrored,))
    if first != second:
        raise AssertionError("evaluated Mirror inference is not deterministic")
    if tuple(
        sorted((mesh.name, int(mesh.as_pointer())) for mesh in bpy.data.meshes)
    ) != mesh_inventory:
        raise AssertionError("evaluated auto-rig inference leaked temporary meshes")
    shoulder_axis = (
        _AutoRigVector(first.landmark("shoulder.L").position)
        - _AutoRigVector(first.landmark("shoulder.R").position)
    ).normalized()
    if shoulder_axis.dot(_AutoRigVector((1.0, 0.0, 0.0))) < 0.999:
        raise AssertionError("evaluated Mirror geometry did not supply the missing body side")


def scenario_autorig_object_transform():
    _reset_scene()
    transform = (
        Matrix.Translation((3.25, -1.75, 0.8))
        @ Matrix.Rotation(_autorig_math.radians(31.0), 4, "Z")
        @ Matrix.Rotation(_autorig_math.radians(-13.0), 4, "X")
        @ Matrix.Diagonal((1.20, 0.82, 1.08, 1.0))
    )
    meshes = _autorig_make_humanoid("Transformed", transform=transform)
    transformed_fit = rigging.infer_humanoid_landmarks(meshes)
    baked = _autorig_make_humanoid("BakedTransform")[0]
    for vertex in baked.data.vertices:
        vertex.co = transform @ vertex.co
    baked.data.update()
    baked_fit = rigging.infer_humanoid_landmarks((baked,))
    for transformed_landmark in transformed_fit.landmarks:
        baked_landmark = baked_fit.landmark(transformed_landmark.name)
        difference = (
            _AutoRigVector(transformed_landmark.position)
            - _AutoRigVector(baked_landmark.position)
        ).length
        if difference > transformed_fit.height * 1.0e-5:
            raise AssertionError(
                f"applying object transforms changed landmark "
                f"{transformed_landmark.name!r}"
            )

    half_turn = Matrix.Rotation(_autorig_math.pi, 4, "Z")
    turned = _autorig_make_humanoid("HalfTurn", transform=half_turn)
    turned_fit = rigging.infer_humanoid_landmarks(turned)
    turned_left_axis = (
        _AutoRigVector(turned_fit.landmark("shoulder.L").position)
        - _AutoRigVector(turned_fit.landmark("shoulder.R").position)
    ).normalized()
    expected_left_axis = (
        half_turn.to_3x3() @ _AutoRigVector((1.0, 0.0, 0.0))
    ).normalized()
    if turned_left_axis.dot(expected_left_axis) < 0.999:
        raise AssertionError("180-degree rotation swapped anatomical .L/.R")
    canonical_meshes = _autorig_make_humanoid("CanonicalRoll")
    canonical_armature, canonical_diagnostics = rigging.build_humanoid_autorig(
        bpy.context,
        canonical_meshes,
        name="CanonicalRollRig",
    )
    _autorig_assert_rig(
        canonical_armature,
        canonical_meshes,
        canonical_diagnostics,
    )
    armature, diagnostics = rigging.build_humanoid_autorig(
        bpy.context,
        meshes,
        name="TransformedHumanoidRig",
    )
    pelvis = _AutoRigVector(diagnostics.landmark("pelvis").position)
    expected_pelvis = transform @ _AutoRigVector((0.0, 0.0, 1.0))
    if (pelvis - expected_pelvis).length > diagnostics.height * 0.08:
        raise AssertionError("fitted pelvis ignored the mesh object transform")
    shoulder_axis = (
        _AutoRigVector(diagnostics.landmark("shoulder.L").position)
        - _AutoRigVector(diagnostics.landmark("shoulder.R").position)
    ).normalized()
    expected_axis = (transform.to_3x3() @ _AutoRigVector((1.0, 0.0, 0.0))).normalized()
    if shoulder_axis.dot(expected_axis) < 0.999:
        raise AssertionError("fitted shoulder axis ignored object rotation/scale")
    transform_axes = transform.to_3x3()
    for bone_name in armature.data.bones.keys():
        canonical_z = (
            canonical_armature.data.bones[bone_name]
            .matrix_local.to_3x3()
            .col[2]
        )
        expected_z = (transform_axes @ canonical_z).normalized()
        actual_z = (
            armature.data.bones[bone_name]
            .matrix_local.to_3x3()
            .col[2]
            .normalized()
        )
        if actual_z.dot(expected_z) < 0.995:
            raise AssertionError(
                f"transformed rest roll diverged for bone {bone_name!r}"
            )
    _autorig_assert_rig(armature, meshes, diagnostics)


def _autorig_assert_operator_refusal(before, expected_term):
    registered_here = (
        getattr(bpy.types, rigging.GR2_OT_generate_humanoid_autorig.__name__, None)
        is None
    )
    if registered_here:
        bpy.utils.register_class(rigging.GR2_OT_generate_humanoid_autorig)
    try:
        try:
            result = bpy.ops.gr2.generate_humanoid_autorig("EXEC_DEFAULT")
        except RuntimeError as exc:
            message = str(exc).lower()
            if expected_term not in message or "refus" not in message:
                raise AssertionError(f"operator refusal was not actionable: {exc}") from exc
        else:
            if result != {"CANCELLED"}:
                raise AssertionError("standalone operator did not explicitly cancel")
        if _autorig_scene_snapshot() != before:
            raise AssertionError("standalone operator refusal damaged the scene")
    finally:
        if registered_here:
            bpy.utils.unregister_class(rigging.GR2_OT_generate_humanoid_autorig)


def scenario_autorig_refuses_non_humanoid():
    _reset_scene()
    cube = _autorig_make_mesh(
        "NotHumanoid",
        (("Cube", (0.0, 0.0, 0.0), (1.0, 1.0, 1.0)),),
    )
    _autorig_select((cube,))
    before = _autorig_scene_snapshot()
    try:
        rigging.build_humanoid_autorig(bpy.context, (cube,))
    except rigging.AutoRigRefusal as exc:
        if "non-humanoid" not in str(exc).lower():
            raise AssertionError(f"unexpected refusal: {exc}") from exc
        if exc.diagnostics is None or exc.diagnostics.accepted:
            raise AssertionError("refusal omitted rejected diagnostics") from exc
    else:
        raise AssertionError("auto-rig accepted non-humanoid cube geometry")
    if _autorig_scene_snapshot() != before:
        raise AssertionError("non-humanoid refusal damaged the scene")

    _autorig_assert_operator_refusal(before, "non-humanoid")


def scenario_autorig_refuses_ambiguous_geometry():
    _reset_scene()
    meshes = []
    meshes.extend(
        _autorig_make_humanoid(
            "SubjectA",
            transform=Matrix.Translation((0.0, -0.72, 0.0)),
        )
    )
    meshes.extend(
        _autorig_make_humanoid(
            "SubjectB",
            transform=Matrix.Translation((0.0, 0.72, 0.0)),
        )
    )
    _autorig_select(meshes)
    before = _autorig_scene_snapshot()
    try:
        rigging.build_humanoid_autorig(bpy.context, meshes)
    except rigging.AutoRigRefusal as exc:
        if "ambiguous" not in str(exc).lower():
            raise AssertionError(f"unexpected refusal: {exc}") from exc
        if exc.diagnostics is None or exc.diagnostics.accepted:
            raise AssertionError("ambiguous refusal omitted rejected diagnostics") from exc
    else:
        raise AssertionError("auto-rig accepted two ambiguous humanoid subjects")
    if _autorig_scene_snapshot() != before:
        raise AssertionError("ambiguous refusal damaged the scene")
    _autorig_assert_operator_refusal(before, "ambiguous")

def _autorig_assert_incomplete_anatomy(name, removed_parts, expected_term):
    _reset_scene()
    incomplete_boxes = tuple(
        box
        for box in _autorig_humanoid_boxes()
        if box[0] not in removed_parts
    )
    incomplete = _autorig_make_mesh(name, incomplete_boxes)
    _autorig_select((incomplete,))
    before = _autorig_scene_snapshot()
    try:
        rigging.build_humanoid_autorig(bpy.context, (incomplete,))
    except rigging.AutoRigRefusal as exc:
        if expected_term not in str(exc).lower():
            raise AssertionError(f"incomplete-anatomy refusal was not actionable: {exc}") from exc
        if exc.diagnostics is None or exc.diagnostics.accepted:
            raise AssertionError("incomplete-anatomy refusal omitted rejected diagnostics") from exc
    else:
        raise AssertionError(f"auto-rig accepted incomplete humanoid fixture {name!r}")
    if _autorig_scene_snapshot() != before:
        raise AssertionError("incomplete-anatomy refusal damaged the scene")


def scenario_autorig_refuses_missing_anatomy():
    _autorig_assert_incomplete_anatomy(
        "MissingLeftLowerLeg",
        {"Shin.L", "Foot.L"},
        "leg",
    )
    _autorig_assert_incomplete_anatomy(
        "MissingHead",
        {"Head"},
        "head",
    )


SCENARIOS = [
    scenario_barycentric_copy_preserves_source_and_state,
    scenario_reuse_prunes_influences_and_preserves_locked_group,
    scenario_failure_rolls_back_and_restores_state,
    scenario_world_space_bvh_with_nonuniform_target_scale,
    scenario_locked_influence_cap_refuses,
    scenario_direct_surface_transfer_refuses_edit_mode,
    scenario_multislot_action_retargets_only_source_slot,
    scenario_fallback_uses_first_deform_bone_below_control_root,
    scenario_conflicting_armature_modifiers_refuse,
    scenario_autorig_neutral_humanoid,
    scenario_autorig_asymmetric_clothing,
    scenario_autorig_multiple_meshes,
    scenario_autorig_object_transform,
    scenario_autorig_refuses_non_humanoid,
    scenario_autorig_refuses_ambiguous_geometry,
    scenario_autorig_refuses_missing_anatomy,
    scenario_autorig_evaluated_mirror_modifier,
]


def main() -> None:
    for scenario in SCENARIOS:
        scenario()
        print(f"PASS {scenario.__name__}")
    print(f"PASS headless_rigging ({len(SCENARIOS)} scenarios)")


__all__ = [
    "scenario_barycentric_copy_preserves_source_and_state",
    "scenario_reuse_prunes_influences_and_preserves_locked_group",
    "scenario_failure_rolls_back_and_restores_state",
    "scenario_world_space_bvh_with_nonuniform_target_scale",
    "scenario_locked_influence_cap_refuses",
    "scenario_direct_surface_transfer_refuses_edit_mode",
    "scenario_multislot_action_retargets_only_source_slot",
    "scenario_fallback_uses_first_deform_bone_below_control_root",
    "scenario_conflicting_armature_modifiers_refuse",
    "scenario_autorig_neutral_humanoid",
    "scenario_autorig_asymmetric_clothing",
    "scenario_autorig_multiple_meshes",
    "scenario_autorig_object_transform",
    "scenario_autorig_refuses_non_humanoid",
    "scenario_autorig_refuses_ambiguous_geometry",
    "scenario_autorig_refuses_missing_anatomy",
    "scenario_autorig_evaluated_mirror_modifier",
    "SCENARIOS",
    "main",
]


if __name__ == "__main__":
    main()
