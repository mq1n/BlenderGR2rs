"""Validation helpers for safe GR2 editor/export operations."""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import List, Sequence

from . import gr2_customization

__all__ = [
    "ValidationIssue",
    "validate_customization_owner",
    "validate_mesh_for_export",
    "validate_material_for_export",
    "validate_action_for_export",
    "summarize_issues",
    "store_report",
    "first_blocking_message",
]


@dataclass
class ValidationIssue:
    severity: str
    message: str
    object_name: str = ""
    path: str = ""

    def as_dict(self):
        return {
            "severity": self.severity,
            "message": self.message,
            "object": self.object_name,
            "path": self.path,
        }


def _action_fcurves(action):
    if not action:
        return []
    if hasattr(action, "fcurves"):
        try:
            return list(action.fcurves)
        except Exception:
            return []

    curves = []
    for layer in getattr(action, "layers", []) or []:
        for strip in getattr(layer, "strips", []) or []:
            channelbags = []
            if getattr(strip, "channelbag", None):
                channelbags.append(strip.channelbag)
            channelbags.extend(list(getattr(strip, "channelbags", []) or []))
            seen = set()
            for bag in channelbags:
                bag_id = id(bag)
                if bag_id in seen:
                    continue
                seen.add(bag_id)
                curves.extend(list(getattr(bag, "fcurves", []) or []))
    return curves


def _armature_modifier(obj, armature):
    for mod in getattr(obj, "modifiers", []) or []:
        if mod.type != 'ARMATURE':
            continue
        if armature is None or mod.object == armature:
            return mod
    return None


def _mesh_is_gr2_skinned(obj, armature):
    if not obj or obj.type != 'MESH':
        return False
    if int(obj.get("gr2_mesh_binding_bone_count", 0) or 0) > 0:
        return True
    if armature and armature.type == 'ARMATURE':
        bone_names = {bone.name for bone in armature.data.bones}
        return any(group.name in bone_names for group in obj.vertex_groups)
    return bool(obj.vertex_groups)


def _mesh_skin_weight_issues(obj, armature) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    if not _mesh_is_gr2_skinned(obj, armature):
        return issues

    modifier = _armature_modifier(obj, armature)
    if modifier is None or modifier.object is None:
        issues.append(ValidationIssue(
            "BLOCK",
            "Skinned GR2 mesh has no armature modifier bound to the root armature.",
            obj.name,
        ))
        return issues

    bone_names = {bone.name for bone in modifier.object.data.bones} if modifier.object and modifier.object.type == 'ARMATURE' else set()
    group_to_bone = {
        group.index: group.name
        for group in obj.vertex_groups
        if group.name in bone_names
    }
    if not group_to_bone:
        issues.append(ValidationIssue(
            "BLOCK",
            "Skinned GR2 mesh has no vertex groups matching root armature bones.",
            obj.name,
        ))
        return issues

    unweighted = 0
    over_influenced = 0
    unnormalized = 0
    for vertex in obj.data.vertices:
        weights = [
            group.weight
            for group in vertex.groups
            if group.group in group_to_bone and group.weight > 0.001
        ]
        if not weights:
            unweighted += 1
            continue
        if len(weights) > 4:
            over_influenced += 1
        total = sum(weights)
        if abs(total - 1.0) > 0.05:
            unnormalized += 1

    if unweighted:
        issues.append(ValidationIssue(
            "BLOCK",
            f"{unweighted} skinned vertices have no usable bone weight.",
            obj.name,
        ))
    if over_influenced:
        issues.append(ValidationIssue(
            "WARN",
            f"{over_influenced} vertices have more than 4 influences; export keeps the strongest 4.",
            obj.name,
        ))
    if unnormalized:
        issues.append(ValidationIssue(
            "WARN",
            f"{unnormalized} vertices have non-normalized weights; export normalizes them.",
            obj.name,
        ))
    return issues


def validate_customization_owner(owner, fallback_path: str = "customization") -> List[ValidationIssue]:
    if owner is None:
        return []
    try:
        gr2_customization.validate_owner_payload(owner, fallback_path)
    except gr2_customization.CustomizationError as exc:
        return [
            ValidationIssue(
                "BLOCK",
                exc.message,
                str(getattr(owner, "name", "") or ""),
                exc.path,
            )
        ]
    return []


def validate_mesh_for_export(obj, armature=None) -> List[ValidationIssue]:
    issues: List[ValidationIssue] = []
    if obj is None or obj.type != 'MESH':
        return [ValidationIssue("BLOCK", "Missing mesh object.")]
    if obj.data is None:
        return [ValidationIssue("BLOCK", "Mesh object has no mesh data.", obj.name)]
    if len(obj.data.vertices) <= 0 or len(obj.data.polygons) <= 0:
        issues.append(ValidationIssue("BLOCK", "Mesh has no exportable geometry.", obj.name))

    material_slot_count = len(obj.material_slots)
    for poly in obj.data.polygons:
        if poly.material_index >= material_slot_count:
            issues.append(ValidationIssue(
                "BLOCK",
                f"Polygon {poly.index} references missing material slot {poly.material_index}.",
                obj.name,
            ))
            break

    missing_material_slots = [
        index for index, slot in enumerate(obj.material_slots)
        if slot.material is None
    ]
    if missing_material_slots:
        issues.append(ValidationIssue(
            "WARN",
            f"Material slot(s) without material: {', '.join(str(i) for i in missing_material_slots[:8])}.",
            obj.name,
        ))

    if not obj.data.uv_layers:
        issues.append(ValidationIssue("WARN", "Mesh has no UV layer; exported texture coordinates will be empty.", obj.name))
    elif len(obj.data.uv_layers) > 1:
        issues.append(ValidationIssue(
            "WARN",
            "Mesh has multiple UV layers; the simplified GR2 writer stores the active layer only.",
            obj.name,
        ))

    issues.extend(_mesh_skin_weight_issues(obj, armature))
    issues.extend(validate_customization_owner(obj, f"meshes[{obj.get('gr2_mesh_index', '?')}]"))
    for collection in getattr(obj, "users_collection", []) or []:
        issues.extend(validate_customization_owner(collection, "file"))
    if armature is not None:
        issues.extend(validate_customization_owner(armature, "skeletons[?]"))
        for bone in getattr(getattr(armature, "data", None), "bones", []) or []:
            issues.extend(validate_customization_owner(bone, "skeletons[?].bones[?]"))
    return issues


def validate_material_for_export(material) -> List[ValidationIssue]:
    if material is None:
        return [ValidationIssue("BLOCK", "Missing material.")]
    issues: List[ValidationIssue] = []
    if material.use_nodes and material.node_tree:
        image_nodes = [
            node for node in material.node_tree.nodes
            if node.type == 'TEX_IMAGE' and getattr(node, "image", None)
        ]
        if len(image_nodes) > 1:
            issues.append(ValidationIssue(
                "WARN",
                "Material has multiple image nodes; export records the node connected to supported Principled slots.",
                material.name,
            ))
    issues.extend(validate_customization_owner(material, "materials[?]"))
    if material.use_nodes and material.node_tree:
        seen_images = set()
        for node in material.node_tree.nodes:
            image = getattr(node, "image", None)
            if image is None or id(image) in seen_images:
                continue
            seen_images.add(id(image))
            issues.extend(validate_customization_owner(image, "textures[?]"))
    return issues


def validate_action_for_export(action, armature=None) -> List[ValidationIssue]:
    if action is None:
        return [ValidationIssue("BLOCK", "Missing action.")]
    issues: List[ValidationIssue] = []
    curves = _action_fcurves(action)
    bone_curves = [curve for curve in curves if 'pose.bones["' in getattr(curve, "data_path", "")]
    if not bone_curves and not action.get("gr2_runtime_exact_playback", False):
        issues.append(ValidationIssue("BLOCK", "Animation has no bone f-curves.", action.name))

    try:
        duration = float(action.get("gr2_duration", 0.0) or 0.0)
    except Exception:
        duration = 0.0
    try:
        time_step = float(action.get("gr2_time_step", 0.0) or 0.0)
    except Exception:
        time_step = 0.0
    if duration <= 0.0:
        issues.append(ValidationIssue("WARN", "Animation has no GR2 duration metadata; frame range will be used.", action.name))
    if time_step <= 0.0:
        issues.append(ValidationIssue("WARN", "Animation has no GR2 timestep metadata; scene FPS will be used.", action.name))

    if armature and armature.type == 'ARMATURE':
        bone_names = {bone.name for bone in armature.data.bones}
        targeted = set()
        for curve in bone_curves:
            data_path = getattr(curve, "data_path", "")
            start = data_path.find('["') + 2
            end = data_path.find('"]')
            if start > 1 and end > start:
                targeted.add(data_path[start:end])
        missing = sorted(name for name in targeted if name not in bone_names)
        if missing:
            issues.append(ValidationIssue(
                "BLOCK",
                f"Animation targets missing bone(s): {', '.join(missing[:8])}.",
                action.name,
            ))
    issues.extend(validate_customization_owner(action, "animations[?]"))
    if armature is not None:
        issues.extend(validate_customization_owner(armature, "skeletons[?]"))
        for collection in getattr(armature, "users_collection", []) or []:
            issues.extend(validate_customization_owner(collection, "file"))
        for bone in getattr(getattr(armature, "data", None), "bones", []) or []:
            issues.extend(validate_customization_owner(bone, "skeletons[?].bones[?]"))
    return issues


def summarize_issues(issues: Sequence[ValidationIssue]):
    blocks = sum(1 for issue in issues if issue.severity == "BLOCK")
    warnings = sum(1 for issue in issues if issue.severity == "WARN")
    if blocks:
        status = "BLOCK"
    elif warnings:
        status = "WARN"
    else:
        status = "PASS"
    return {
        "status": status,
        "blocks": blocks,
        "warnings": warnings,
        "issues": [issue.as_dict() for issue in issues],
    }


def store_report(armature, report):
    if not armature:
        return
    armature["gr2_export_preflight_status"] = str(report.get("status", "PASS"))
    armature["gr2_export_preflight_summary"] = (
        f"{report.get('status', 'PASS')}: "
        f"{int(report.get('blocks', 0))} block, {int(report.get('warnings', 0))} warning"
    )
    armature["gr2_export_preflight_report"] = json.dumps(report, sort_keys=True)


def first_blocking_message(report):
    for issue in report.get("issues", []) or []:
        if issue.get("severity") == "BLOCK":
            obj = issue.get("object", "")
            suffix = f" ({obj})" if obj else ""
            path = issue.get("path", "")
            prefix = f"{path}: " if path else ""
            return f"{prefix}{issue.get('message', 'Export blocked')}{suffix}"
    return ""

