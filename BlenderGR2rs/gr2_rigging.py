"""Deterministic model-to-model rig transfer and standalone humanoid auto-rigging.

The mapping core remains importable without Blender for ordinary Python tests.
Blender-only transfer and auto-rig entry points are exposed only when ``bpy`` is
available.
"""

from __future__ import annotations

import json
import math
import re
import unicodedata
from dataclasses import dataclass
from typing import Any, Iterable, Mapping, Sequence

try:
    import bpy
    from bpy.props import BoolProperty, EnumProperty, FloatProperty, IntProperty, StringProperty
    from mathutils import Vector
    from mathutils.bvhtree import BVHTree
    from mathutils.interpolate import poly_3d_calc
except ModuleNotFoundError as exc:
    if exc.name and not (exc.name == "bpy" or exc.name.startswith("mathutils")):
        raise
    bpy = None
    BoolProperty = EnumProperty = FloatProperty = IntProperty = StringProperty = None
    Vector = BVHTree = poly_3d_calc = None


MATCH_OVERRIDE = "override"
MATCH_NORMALIZED_EXACT = "normalized_exact"
MATCH_HIERARCHY_ALIAS = "hierarchy_alias"
MATCH_SPATIAL = "spatial"

_EPSILON = 1.0e-12
_CAMEL_BOUNDARY = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")
_TOKEN_SEPARATOR = re.compile(r"[^\w]+", re.UNICODE)
_POSE_BONE_PATH = re.compile(r'pose\.bones\["((?:\\.|[^"\\])*)"\]')

# The values are semantic roles, not preferred output names.  Side is handled
# separately so aliases never cross left/right limbs.
_BONE_ROLE_ALIASES = {
    "hip": "pelvis",
    "hips": "pelvis",
    "pelvis": "pelvis",
    "cog": "pelvis",
    "upperleg": "upperleg",
    "upleg": "upperleg",
    "thigh": "upperleg",
    "lowerleg": "lowerleg",
    "leg": "lowerleg",
    "calf": "lowerleg",
    "shin": "lowerleg",
    "ankle": "foot",
    "foot": "foot",
    "ball": "toe",
    "toe": "toe",
    "toebase": "toe",
    "collar": "clavicle",
    "clavicle": "clavicle",
    "shoulder": "clavicle",
    "upperarm": "upperarm",
    "uparm": "upperarm",
    "arm": "upperarm",
    "lowerarm": "lowerarm",
    "forearm": "lowerarm",
    "elbow": "lowerarm",
    "wrist": "hand",
    "hand": "hand",
    "spine": "spine",
    "chest": "chest",
    "upperchest": "chest",
    "torso": "chest",
    "neck": "neck",
    "head": "head",
    "jaw": "jaw",
    "eye": "eye",
}
_LEFT_TOKENS = frozenset({"l", "lf", "left"})
_RIGHT_TOKENS = frozenset({"r", "rt", "right"})


@dataclass(frozen=True, slots=True)
class BoneSpec:
    """Pure description used by deterministic mapping."""

    name: str
    parent: str | None = None
    head: tuple[float, float, float] | None = None
    use_deform: bool = True

    def __post_init__(self) -> None:
        name = str(self.name)
        if not name:
            raise ValueError("bone names must not be empty")
        object.__setattr__(self, "name", name)
        if self.parent is not None:
            object.__setattr__(self, "parent", str(self.parent))
        if self.head is not None:
            if len(self.head) != 3:
                raise ValueError(f"bone {name!r} head must contain three coordinates")
            head = tuple(float(value) for value in self.head)
            if not all(math.isfinite(value) for value in head):
                raise ValueError(f"bone {name!r} head contains a non-finite coordinate")
            object.__setattr__(self, "head", head)
        object.__setattr__(self, "use_deform", bool(self.use_deform))


@dataclass(frozen=True, slots=True)
class BoneMatch:
    source: str
    target: str
    method: str
    distance: float | None = None


@dataclass(frozen=True, slots=True)
class BoneMapDiagnostic:
    """Stable, machine-readable explanation for an unresolved source bone."""

    category: str
    code: str
    source: str
    candidates: tuple[str, ...]
    message: str
    distance: float | None = None


@dataclass(frozen=True, slots=True)
class BoneMapResult:
    """Deterministic source-to-target mapping plus refusal diagnostics."""

    matches: tuple[BoneMatch, ...]
    ambiguities: tuple[BoneMapDiagnostic, ...]
    unmapped: tuple[BoneMapDiagnostic, ...]
    unused_targets: tuple[str, ...]

    @property
    def mapping(self) -> dict[str, str]:
        return {match.source: match.target for match in self.matches}

    @property
    def methods(self) -> dict[str, str]:
        return {match.source: match.method for match in self.matches}

    @property
    def ambiguous(self) -> tuple[BoneMapDiagnostic, ...]:
        return self.ambiguities

    @property
    def diagnostics(self) -> tuple[BoneMapDiagnostic, ...]:
        return self.ambiguities + self.unmapped

    @property
    def has_ambiguity(self) -> bool:
        return bool(self.ambiguities)

    @property
    def is_complete(self) -> bool:
        return not self.ambiguities and not self.unmapped

    def method_for(self, source_name: str) -> str | None:
        for match in self.matches:
            if match.source == source_name:
                return match.method
        return None

    def format_diagnostics(self) -> str:
        return "; ".join(item.message for item in self.diagnostics)


class RigTransferError(RuntimeError):
    """Raised when a transfer would be incomplete or destructive."""


class RigStateRestoreError(RigTransferError):
    """Raised when Blender interaction state cannot be restored exactly."""


@dataclass(frozen=True, slots=True)
class SurfaceWeightTransferResult:
    target_vertex_count: int
    transferred_vertex_count: int
    fallback_vertices: tuple[int, ...]
    unweighted_vertices: tuple[int, ...]
    pruned_influence_count: int
    maximum_surface_distance: float
    created_groups: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class RigTransferResult:
    armature: Any
    modifier: Any
    bone_map: BoneMapResult
    weights: SurfaceWeightTransferResult
    action: Any | None
    copied_armature: bool


def _leaf_bone_name(name: str) -> str:
    value = unicodedata.normalize("NFKC", str(name).strip())
    for separator in ("|", ":"):
        if separator in value:
            value = value.rsplit(separator, 1)[-1]
    return value


def normalize_bone_name(name: str) -> str:
    """Normalize namespaces, case, and separators without applying aliases."""

    value = _leaf_bone_name(name).casefold()
    return "".join(character for character in value if character.isalnum())


def _name_tokens(name: str) -> list[str]:
    leaf = _CAMEL_BOUNDARY.sub(" ", _leaf_bone_name(name))
    normalized = unicodedata.normalize("NFKC", leaf).casefold()
    return [token for token in _TOKEN_SEPARATOR.split(normalized) if token]


def _alias_lookup(aliases: Mapping[str, str] | None) -> dict[str, str]:
    lookup = dict(_BONE_ROLE_ALIASES)
    if aliases:
        for alias, role in aliases.items():
            alias_name = normalize_bone_name(alias)
            role_name = normalize_bone_name(role)
            if not alias_name or not role_name:
                raise ValueError("bone aliases and roles must not normalize to empty names")
            lookup[alias_name] = role_name
            lookup.setdefault(role_name, role_name)
    return lookup


def _hierarchy_alias_key(name: str, lookup: Mapping[str, str]) -> str | None:
    tokens = _name_tokens(name)
    if not tokens:
        return None

    side = ""
    filtered: list[str] = []
    for token in tokens:
        if token in _LEFT_TOKENS:
            if side and side != "left":
                return None
            side = "left"
        elif token in _RIGHT_TOKENS:
            if side and side != "right":
                return None
            side = "right"
        else:
            filtered.append(token)

    compact = "".join(filtered)
    if not compact:
        return None

    # Handle compact conventions such as LUpperArm and UpperArmR only when the
    # remaining token is a known semantic role.  This avoids treating arbitrary
    # names ending in "r" as right-sided bones.
    if not side:
        compact_sides = (
            ("left", "left", True),
            ("right", "right", True),
            ("left", "left", False),
            ("right", "right", False),
            ("l", "left", True),
            ("r", "right", True),
            ("l", "left", False),
            ("r", "right", False),
        )
        for marker, candidate_side, prefix in compact_sides:
            if prefix and compact.startswith(marker):
                candidate = compact[len(marker):]
            elif not prefix and compact.endswith(marker):
                candidate = compact[:-len(marker)]
            else:
                continue
            if candidate in lookup:
                compact = candidate
                side = candidate_side
                break

    role = lookup.get(compact)
    if role is None:
        return None
    return f"{side}:{role}" if side else role


def _coerce_bone(item: Any) -> BoneSpec:
    if isinstance(item, BoneSpec):
        return item
    if isinstance(item, Mapping):
        return BoneSpec(
            name=item["name"],
            parent=item.get("parent"),
            head=item.get("head"),
            use_deform=item.get("use_deform", True),
        )

    name = getattr(item, "name", None)
    if name is None:
        raise TypeError(f"expected BoneSpec, mapping, or bone-like object; got {type(item)!r}")
    parent_value = getattr(item, "parent", None)
    parent_name = getattr(parent_value, "name", parent_value)
    head_value = getattr(item, "head", None)
    if head_value is None:
        head_value = getattr(item, "head_local", None)
    head = tuple(float(value) for value in head_value) if head_value is not None else None
    return BoneSpec(
        name=name,
        parent=parent_name,
        head=head,
        use_deform=getattr(item, "use_deform", True),
    )


def _coerce_unique_bones(items: Iterable[Any], label: str) -> tuple[BoneSpec, ...]:
    bones = tuple(_coerce_bone(item) for item in items)
    names: set[str] = set()
    for bone in bones:
        if bone.name in names:
            raise ValueError(f"duplicate {label} bone name {bone.name!r}")
        names.add(bone.name)
    return bones


def _bone_depth(name: str, bones: Mapping[str, BoneSpec]) -> int:
    depth = 0
    seen = {name}
    parent = bones[name].parent
    while parent is not None and parent in bones:
        if parent in seen:
            raise ValueError(f"bone hierarchy cycle detected at {parent!r}")
        seen.add(parent)
        depth += 1
        parent = bones[parent].parent
    return depth


def _source_order(bones: Mapping[str, BoneSpec]) -> tuple[str, ...]:
    return tuple(sorted(bones, key=lambda name: (_bone_depth(name, bones), normalize_bone_name(name), name)))


def _distance(left: Sequence[float], right: Sequence[float]) -> float:
    return math.sqrt(sum((float(a) - float(b)) ** 2 for a, b in zip(left, right)))


def map_bones(
    source_bones: Iterable[Any],
    target_bones: Iterable[Any],
    *,
    overrides: Mapping[str, str] | None = None,
    aliases: Mapping[str, str] | None = None,
    spatial_tolerance: float = 0.05,
    ambiguity_epsilon: float = 1.0e-6,
) -> BoneMapResult:
    """Map source bones by strict precedence with deterministic diagnostics.

    Overrides are exact source and target names.  Normalized-name collisions are
    refusals rather than arbitrary first matches.  Alias and spatial matches are
    hierarchy constrained whenever the source parent has already been mapped.
    """

    source = _coerce_unique_bones(source_bones, "source")
    target = _coerce_unique_bones(target_bones, "target")
    if not math.isfinite(spatial_tolerance) or spatial_tolerance < 0.0:
        raise ValueError("spatial_tolerance must be finite and non-negative")
    if not math.isfinite(ambiguity_epsilon) or ambiguity_epsilon < 0.0:
        raise ValueError("ambiguity_epsilon must be finite and non-negative")

    source_by_name = {bone.name: bone for bone in source}
    target_by_name = {bone.name: bone for bone in target}
    ordered_sources = _source_order(source_by_name)
    alias_lookup = _alias_lookup(aliases)
    explicit = {str(key): str(value) for key, value in (overrides or {}).items()}
    unknown_override_sources = sorted(set(explicit) - set(source_by_name))
    if unknown_override_sources:
        raise ValueError(
            "override sources do not exist: " + ", ".join(repr(name) for name in unknown_override_sources)
        )

    matched: dict[str, BoneMatch] = {}
    used_targets: set[str] = set()
    ambiguous: dict[str, BoneMapDiagnostic] = {}
    unmapped: dict[str, BoneMapDiagnostic] = {}
    blocked: set[str] = set()

    reverse_overrides: dict[str, list[str]] = {}
    for source_name, target_name in explicit.items():
        reverse_overrides.setdefault(target_name, []).append(source_name)

    for target_name in sorted(reverse_overrides):
        source_names = sorted(reverse_overrides[target_name], key=lambda name: (normalize_bone_name(name), name))
        if target_name not in target_by_name:
            for source_name in source_names:
                blocked.add(source_name)
                unmapped[source_name] = BoneMapDiagnostic(
                    category="unmapped",
                    code="override_target_missing",
                    source=source_name,
                    candidates=(target_name,),
                    message=f"override for {source_name!r} names missing target {target_name!r}",
                )
            continue
        if len(source_names) > 1:
            for source_name in source_names:
                blocked.add(source_name)
                ambiguous[source_name] = BoneMapDiagnostic(
                    category="ambiguity",
                    code="override_target_conflict",
                    source=source_name,
                    candidates=(target_name,),
                    message=(
                        f"override for {source_name!r} conflicts because target {target_name!r} "
                        f"is assigned by {', '.join(repr(item) for item in source_names)}"
                    ),
                )
            continue
        source_name = source_names[0]
        matched[source_name] = BoneMatch(source_name, target_name, MATCH_OVERRIDE)
        used_targets.add(target_name)

    target_normalized: dict[str, list[str]] = {}
    target_aliases: dict[str, list[str]] = {}
    for bone in target:
        target_normalized.setdefault(normalize_bone_name(bone.name), []).append(bone.name)
        alias_key = _hierarchy_alias_key(bone.name, alias_lookup)
        if alias_key is not None:
            target_aliases.setdefault(alias_key, []).append(bone.name)
    for names in target_normalized.values():
        names.sort(key=lambda name: (normalize_bone_name(name), name))
    for names in target_aliases.values():
        names.sort(key=lambda name: (normalize_bone_name(name), name))

    def record_ambiguity(source_name: str, code: str, candidates: Iterable[str], detail: str) -> None:
        candidate_names = tuple(sorted(set(candidates), key=lambda name: (normalize_bone_name(name), name)))
        ambiguous[source_name] = BoneMapDiagnostic(
            category="ambiguity",
            code=code,
            source=source_name,
            candidates=candidate_names,
            message=f"{detail} for {source_name!r}: {', '.join(repr(name) for name in candidate_names)}",
        )
        blocked.add(source_name)

    # Normalized exact-name matching is a separate pass so aliases can rely on
    # every exact parent mapping, independent of caller input order.
    for source_name in ordered_sources:
        if source_name in matched or source_name in blocked:
            continue
        key = normalize_bone_name(source_name)
        all_candidates = target_normalized.get(key, ())
        candidates = [name for name in all_candidates if name not in used_targets]
        if len(candidates) == 1:
            target_name = candidates[0]
            matched[source_name] = BoneMatch(source_name, target_name, MATCH_NORMALIZED_EXACT)
            used_targets.add(target_name)
        elif len(candidates) > 1:
            record_ambiguity(source_name, "normalized_name_collision", candidates, "normalized-name ambiguity")
        elif all_candidates:
            record_ambiguity(source_name, "target_already_mapped", all_candidates, "normalized target already mapped")

    for source_name in ordered_sources:
        if source_name in matched or source_name in blocked:
            continue
        source_bone = source_by_name[source_name]
        alias_key = _hierarchy_alias_key(source_name, alias_lookup)
        if alias_key is None:
            continue
        candidates = [name for name in target_aliases.get(alias_key, ()) if name not in used_targets]
        if source_bone.parent is None:
            candidates = [name for name in candidates if target_by_name[name].parent is None]
        elif source_bone.parent in matched:
            mapped_parent = matched[source_bone.parent].target
            candidates = [name for name in candidates if target_by_name[name].parent == mapped_parent]
        else:
            candidates = []
        if len(candidates) == 1:
            target_name = candidates[0]
            matched[source_name] = BoneMatch(source_name, target_name, MATCH_HIERARCHY_ALIAS)
            used_targets.add(target_name)
        elif len(candidates) > 1:
            record_ambiguity(source_name, "hierarchy_alias_collision", candidates, "hierarchy-alias ambiguity")

    for source_name in ordered_sources:
        if source_name in matched or source_name in blocked:
            continue
        source_bone = source_by_name[source_name]
        if source_bone.head is None:
            continue
        candidates = [bone for bone in target if bone.name not in used_targets and bone.head is not None]
        if source_bone.parent is None:
            candidates = [bone for bone in candidates if bone.parent is None]
        elif source_bone.parent in matched:
            mapped_parent = matched[source_bone.parent].target
            candidates = [bone for bone in candidates if bone.parent == mapped_parent]
        else:
            candidates = []
        ranked = sorted(
            ((_distance(source_bone.head, bone.head), normalize_bone_name(bone.name), bone.name) for bone in candidates),
            key=lambda item: (item[0], item[1], item[2]),
        )
        if not ranked or ranked[0][0] > spatial_tolerance:
            continue
        nearest_distance = ranked[0][0]
        nearest = [item[2] for item in ranked if abs(item[0] - nearest_distance) <= ambiguity_epsilon]
        if len(nearest) > 1:
            candidate_names = tuple(sorted(nearest, key=lambda name: (normalize_bone_name(name), name)))
            ambiguous[source_name] = BoneMapDiagnostic(
                category="ambiguity",
                code="spatial_tie",
                source=source_name,
                candidates=candidate_names,
                distance=nearest_distance,
                message=(
                    f"spatial ambiguity for {source_name!r} at distance {nearest_distance:.9g}: "
                    + ", ".join(repr(name) for name in candidate_names)
                ),
            )
            blocked.add(source_name)
            continue
        target_name = nearest[0]
        matched[source_name] = BoneMatch(source_name, target_name, MATCH_SPATIAL, nearest_distance)
        used_targets.add(target_name)

    for source_name in ordered_sources:
        if source_name in matched or source_name in ambiguous or source_name in unmapped:
            continue
        source_bone = source_by_name[source_name]
        nearest_distance = None
        if source_bone.head is not None:
            distances = [
                _distance(source_bone.head, bone.head)
                for bone in target
                if bone.name not in used_targets and bone.head is not None
            ]
            if distances:
                nearest_distance = min(distances)
        reason = "no eligible target remained"
        if nearest_distance is not None and nearest_distance > spatial_tolerance:
            reason = (
                f"nearest eligible target is {nearest_distance:.9g} units away, beyond "
                f"tolerance {spatial_tolerance:.9g}"
            )
        unmapped[source_name] = BoneMapDiagnostic(
            category="unmapped",
            code="no_match",
            source=source_name,
            candidates=(),
            distance=nearest_distance,
            message=f"unmapped source bone {source_name!r}: {reason}",
        )

    matches = tuple(matched[name] for name in sorted(matched, key=lambda item: (normalize_bone_name(item), item)))
    ambiguity_items = tuple(ambiguous[name] for name in sorted(ambiguous, key=lambda item: (normalize_bone_name(item), item)))
    unmapped_items = tuple(unmapped[name] for name in sorted(unmapped, key=lambda item: (normalize_bone_name(item), item)))
    unused_targets = tuple(
        sorted((name for name in target_by_name if name not in used_targets), key=lambda item: (normalize_bone_name(item), item))
    )
    return BoneMapResult(matches, ambiguity_items, unmapped_items, unused_targets)


@dataclass(frozen=True, slots=True)
class _VertexGroupSnapshot:
    name: str
    lock_weight: bool
    weights: tuple[tuple[int, float], ...]


@dataclass(frozen=True, slots=True)
class _SurfaceWeightPlan:
    weights: tuple[dict[str, float], ...]
    fallback_vertices: tuple[int, ...]
    pruned_influence_count: int
    maximum_surface_distance: float


def _require_blender() -> None:
    if bpy is None or Vector is None or BVHTree is None or poly_3d_calc is None:
        raise RuntimeError("Blender Python modules are required for rig transfer")


def _capture_vertex_groups(mesh_object: Any) -> tuple[tuple[_VertexGroupSnapshot, ...], int]:
    by_index: dict[int, list[tuple[int, float]]] = {group.index: [] for group in mesh_object.vertex_groups}
    for vertex in mesh_object.data.vertices:
        for membership in vertex.groups:
            if membership.group in by_index:
                by_index[membership.group].append((vertex.index, float(membership.weight)))
    groups = tuple(
        _VertexGroupSnapshot(group.name, bool(group.lock_weight), tuple(by_index[group.index]))
        for group in mesh_object.vertex_groups
    )
    return groups, int(mesh_object.vertex_groups.active_index)


def _restore_vertex_groups(
    mesh_object: Any,
    snapshot: tuple[tuple[_VertexGroupSnapshot, ...], int],
) -> None:
    groups, active_index = snapshot
    for group in reversed(tuple(mesh_object.vertex_groups)):
        mesh_object.vertex_groups.remove(group)
    for state in groups:
        group = mesh_object.vertex_groups.new(name=state.name)
        for vertex_index, weight in state.weights:
            group.add([vertex_index], weight, "REPLACE")
        group.lock_weight = state.lock_weight
    if groups:
        mesh_object.vertex_groups.active_index = min(max(active_index, 0), len(groups) - 1)


def _target_deform_bones(armature: Any) -> dict[str, Any]:
    return {bone.name: bone for bone in armature.data.bones if bool(getattr(bone, "use_deform", True))}


def _source_vertex_weights(source_mesh: Any, mapping: Mapping[str, str], deform_names: set[str]) -> tuple[dict[str, float], ...]:
    group_names = {group.index: group.name for group in source_mesh.vertex_groups}
    result: list[dict[str, float]] = []
    for vertex in source_mesh.data.vertices:
        weights: dict[str, float] = {}
        for membership in vertex.groups:
            source_group = group_names.get(membership.group)
            target_group = mapping.get(source_group) if source_group is not None else None
            weight = float(membership.weight)
            if target_group in deform_names and math.isfinite(weight) and weight > 0.0:
                weights[target_group] = weights.get(target_group, 0.0) + weight
        result.append(weights)
    return tuple(result)


def _locked_target_weights(target_mesh: Any, deform_names: set[str]) -> tuple[set[str], tuple[dict[str, float], ...]]:
    group_names = {group.index: group.name for group in target_mesh.vertex_groups}
    locked_names = {
        group.name
        for group in target_mesh.vertex_groups
        if bool(group.lock_weight) and group.name in deform_names
    }
    locked_indices = {index for index, name in group_names.items() if name in locked_names}
    per_vertex: list[dict[str, float]] = []
    for vertex in target_mesh.data.vertices:
        values: dict[str, float] = {}
        for membership in vertex.groups:
            if membership.group not in locked_indices:
                continue
            name = group_names[membership.group]
            weight = float(membership.weight)
            if not math.isfinite(weight) or weight < 0.0:
                raise RigTransferError(
                    f"target vertex {vertex.index} has invalid locked weight {weight!r} in group {name!r}"
                )
            if weight > 0.0:
                values[name] = weight
        per_vertex.append(values)
    return locked_names, tuple(per_vertex)


def _choose_fallback_bone(
    armature: Any,
    bone_map: BoneMapResult,
    locked_names: set[str],
    explicit_name: str | None,
) -> str:
    deform = _target_deform_bones(armature)
    if explicit_name:
        if explicit_name not in deform:
            raise RigTransferError(f"fallback bone {explicit_name!r} is not a deform bone on {armature.name!r}")
        if explicit_name in locked_names:
            raise RigTransferError(f"fallback bone {explicit_name!r} is locked and cannot receive missing weights")
        return explicit_name

    unlocked = [name for name in deform if name not in locked_names]
    mapped = {
        match.target
        for match in bone_map.matches
        if match.target in deform and match.target not in locked_names
    }

    def hierarchy_depth(name: str) -> int:
        depth = 0
        parent = deform[name].parent
        while parent is not None:
            depth += 1
            parent = parent.parent
        return depth

    def has_deform_ancestor(name: str) -> bool:
        parent = deform[name].parent
        while parent is not None:
            if parent.name in deform:
                return True
            parent = parent.parent
        return False

    def candidate_key(name: str) -> tuple[int, int, str, str]:
        return (
            0 if name in mapped else 1,
            hierarchy_depth(name),
            normalize_bone_name(name),
            name,
        )

    # A non-deform global/control root is common.  Treat the first deform bone
    # below any chain of non-deform controls as a deform root.
    deform_roots = sorted(
        (name for name in unlocked if not has_deform_ancestor(name)),
        key=candidate_key,
    )
    if deform_roots:
        return deform_roots[0]
    mapped_candidates = sorted((name for name in unlocked if name in mapped), key=candidate_key)
    if mapped_candidates:
        return mapped_candidates[0]
    all_candidates = sorted(unlocked, key=candidate_key)
    if all_candidates:
        return all_candidates[0]
    raise RigTransferError("target armature has no unlocked deform bone available for fallback weights")


def _build_surface_weight_plan(
    source_mesh: Any,
    target_mesh: Any,
    target_armature: Any,
    bone_map: BoneMapResult,
    *,
    max_influences: int,
    minimum_weight: float,
    fallback_bone: str | None,
) -> _SurfaceWeightPlan:
    if source_mesh.type != "MESH" or target_mesh.type != "MESH":
        raise RigTransferError("surface transfer requires source and target mesh objects")
    if source_mesh is target_mesh or source_mesh.data is target_mesh.data:
        raise RigTransferError("source and target meshes must be distinct and must not share mesh data")
    if max_influences < 1:
        raise ValueError("max_influences must be at least one")
    if not math.isfinite(minimum_weight) or minimum_weight < 0.0:
        raise ValueError("minimum_weight must be finite and non-negative")

    source_data = source_mesh.data
    if not source_data.vertices:
        raise RigTransferError("source mesh has no vertices")
    source_data.calc_loop_triangles()
    triangles = tuple(tuple(int(index) for index in triangle.vertices) for triangle in source_data.loop_triangles)
    if not triangles:
        raise RigTransferError("source mesh has no triangles for surface transfer")

    vertices = tuple(source_mesh.matrix_world @ vertex.co for vertex in source_data.vertices)
    bvh = BVHTree.FromPolygons(vertices, triangles, all_triangles=True)
    if bvh is None:
        raise RigTransferError("could not build a source surface BVH")

    deform = _target_deform_bones(target_armature)
    if not deform:
        raise RigTransferError("target armature has no deform bones")
    mapping = bone_map.mapping
    source_weights = _source_vertex_weights(source_mesh, mapping, set(deform))
    locked_names, locked_weights = _locked_target_weights(target_mesh, set(deform))
    locked_totals = tuple(sum(weights.values()) for weights in locked_weights)
    positive_locked_counts = tuple(
        sum(1 for weight in weights.values() if weight > _EPSILON)
        for weights in locked_weights
    )
    for vertex_index, (locked_total, positive_locked) in enumerate(
        zip(locked_totals, positive_locked_counts)
    ):
        if positive_locked > max_influences:
            raise RigTransferError(
                f"target vertex {vertex_index} has {positive_locked} locked influences, "
                f"exceeding limit {max_influences}"
            )
        if locked_total > 1.0 + 1.0e-8:
            raise RigTransferError(
                f"target vertex {vertex_index} has locked deform weights totaling "
                f"{locked_total:.9g}, greater than one"
            )
    fallback_name = (
        _choose_fallback_bone(target_armature, bone_map, locked_names, fallback_bone)
        if fallback_bone is not None
        else None
    )

    planned: list[dict[str, float]] = []
    fallback_vertices: list[int] = []
    pruned_count = 0
    maximum_distance = 0.0

    for vertex in target_mesh.data.vertices:
        target_world = target_mesh.matrix_world @ vertex.co
        location, _normal, triangle_index, surface_distance = bvh.find_nearest(target_world)
        if location is None or triangle_index is None or surface_distance is None:
            raise RigTransferError(f"source surface has no nearest triangle for target vertex {vertex.index}")
        distance_value = float(surface_distance)
        if not math.isfinite(distance_value):
            raise RigTransferError(f"target vertex {vertex.index} produced a non-finite surface distance")
        maximum_distance = max(maximum_distance, distance_value)
        triangle = triangles[int(triangle_index)]
        barycentric = [max(0.0, float(value)) for value in poly_3d_calc([vertices[index] for index in triangle], location)]
        barycentric_sum = sum(barycentric)
        if not math.isfinite(barycentric_sum) or barycentric_sum <= _EPSILON:
            raise RigTransferError(f"target vertex {vertex.index} produced invalid barycentric coordinates")
        barycentric = [value / barycentric_sum for value in barycentric]

        interpolated: dict[str, float] = {}
        for coefficient, source_index in zip(barycentric, triangle):
            for group_name, source_weight in source_weights[source_index].items():
                interpolated[group_name] = interpolated.get(group_name, 0.0) + coefficient * source_weight

        preserved = dict(locked_weights[vertex.index])
        locked_total = locked_totals[vertex.index]
        for group_name in locked_names:
            interpolated.pop(group_name, None)
        candidates = [
            (group_name, weight)
            for group_name, weight in interpolated.items()
            if math.isfinite(weight) and weight >= minimum_weight and weight > _EPSILON
        ]
        candidates.sort(key=lambda item: (-item[1], normalize_bone_name(item[0]), item[0]))

        remaining = max(0.0, 1.0 - locked_total)
        positive_locked = positive_locked_counts[vertex.index]
        available_slots = max_influences - positive_locked
        writable: dict[str, float] = {}
        if remaining > _EPSILON:
            if available_slots <= 0:
                raise RigTransferError(
                    f"target vertex {vertex.index} has {positive_locked} locked influences but still needs "
                    f"{remaining:.9g} writable weight within limit {max_influences}"
                )
            if not candidates:
                if fallback_name is None:
                    fallback_name = _choose_fallback_bone(
                        target_armature,
                        bone_map,
                        locked_names,
                        None,
                    )
                candidates = [(fallback_name, 1.0)]
                fallback_vertices.append(vertex.index)
            kept = candidates[:available_slots]
            pruned_count += max(0, len(candidates) - len(kept))
            total = sum(weight for _name, weight in kept)
            if total <= _EPSILON:
                if fallback_name is None:
                    fallback_name = _choose_fallback_bone(
                        target_armature,
                        bone_map,
                        locked_names,
                        None,
                    )
                kept = [(fallback_name, 1.0)]
                total = 1.0
                if vertex.index not in fallback_vertices:
                    fallback_vertices.append(vertex.index)
            writable = {name: remaining * weight / total for name, weight in kept}

        final = preserved
        final.update(writable)
        total = sum(final.values())
        if not final or total <= _EPSILON:
            raise RigTransferError(f"target vertex {vertex.index} would remain unweighted")
        if writable:
            residual = 1.0 - total
            if abs(residual) > _EPSILON:
                adjustment_name = sorted(writable, key=lambda name: (-writable[name], normalize_bone_name(name), name))[0]
                final[adjustment_name] += residual
                total += residual
        if abs(total - 1.0) > 1.0e-8:
            raise RigTransferError(
                f"target vertex {vertex.index} weights total {total:.9g}; locked groups prevent normalization"
            )
        planned.append(final)

    return _SurfaceWeightPlan(
        tuple(planned),
        tuple(fallback_vertices),
        pruned_count,
        maximum_distance,
    )


def _apply_surface_weight_plan(
    target_mesh: Any,
    target_armature: Any,
    plan: _SurfaceWeightPlan,
) -> tuple[str, ...]:
    deform_names = set(_target_deform_bones(target_armature))
    required_names = sorted(
        {name for weights in plan.weights for name in weights},
        key=lambda name: (normalize_bone_name(name), name),
    )
    existing_names = {group.name for group in target_mesh.vertex_groups}
    created_names: list[str] = []
    for name in required_names:
        if name not in existing_names:
            target_mesh.vertex_groups.new(name=name)
            created_names.append(name)
            existing_names.add(name)

    vertex_indices = [vertex.index for vertex in target_mesh.data.vertices]
    for group in target_mesh.vertex_groups:
        if group.name in deform_names and not group.lock_weight and vertex_indices:
            group.remove(vertex_indices)

    groups = {group.name: group for group in target_mesh.vertex_groups}
    locked_names = {group.name for group in target_mesh.vertex_groups if group.lock_weight}
    for vertex_index, weights in enumerate(plan.weights):
        for name, weight in weights.items():
            if name in locked_names:
                continue
            groups[name].add([vertex_index], float(weight), "REPLACE")

    unweighted: list[int] = []
    group_names = {group.index: group.name for group in target_mesh.vertex_groups}
    for vertex in target_mesh.data.vertices:
        total = sum(
            float(membership.weight)
            for membership in vertex.groups
            if group_names.get(membership.group) in deform_names and float(membership.weight) > 0.0
        )
        if total <= _EPSILON:
            unweighted.append(vertex.index)
        elif abs(total - 1.0) > 1.0e-6:
            raise RigTransferError(f"applied deform weights on target vertex {vertex.index} total {total:.9g}")
    if unweighted:
        raise RigTransferError("unweighted target vertices after transfer: " + ", ".join(map(str, unweighted)))
    return tuple(created_names)


def transfer_surface_weights(
    source_mesh: Any,
    target_mesh: Any,
    target_armature: Any,
    bone_map: BoneMapResult,
    *,
    max_influences: int = 4,
    minimum_weight: float = 1.0e-5,
    fallback_bone: str | None = None,
) -> SurfaceWeightTransferResult:
    """Transfer skin weights from the nearest source surface transactionally."""

    _require_blender()
    wrong_modes = [
        f"{label} {mesh.name!r} is in {mesh.mode} mode"
        for label, mesh in (("source", source_mesh), ("target", target_mesh))
        if getattr(mesh, "mode", "OBJECT") != "OBJECT"
    ]
    if wrong_modes:
        raise RigTransferError(
            "direct surface transfer requires source and target meshes in Object mode: "
            + "; ".join(wrong_modes)
        )
    if bone_map.has_ambiguity:
        raise RigTransferError("ambiguous bone mapping refused: " + bone_map.format_diagnostics())
    if not bone_map.matches:
        raise RigTransferError("bone mapping produced no usable matches")
    plan = _build_surface_weight_plan(
        source_mesh,
        target_mesh,
        target_armature,
        bone_map,
        max_influences=max_influences,
        minimum_weight=minimum_weight,
        fallback_bone=fallback_bone,
    )
    snapshot = _capture_vertex_groups(target_mesh)
    try:
        created_groups = _apply_surface_weight_plan(target_mesh, target_armature, plan)
    except BaseException:
        _restore_vertex_groups(target_mesh, snapshot)
        raise
    return SurfaceWeightTransferResult(
        target_vertex_count=len(target_mesh.data.vertices),
        transferred_vertex_count=len(target_mesh.data.vertices),
        fallback_vertices=plan.fallback_vertices,
        unweighted_vertices=(),
        pruned_influence_count=plan.pruned_influence_count,
        maximum_surface_distance=plan.maximum_surface_distance,
        created_groups=created_groups,
    )


def _armature_bone_specs(source_armature: Any, target_armature: Any, *, source: bool) -> tuple[BoneSpec, ...]:
    if source:
        transform = target_armature.matrix_world.inverted_safe() @ source_armature.matrix_world
        armature = source_armature
    else:
        transform = None
        armature = target_armature
    specs: list[BoneSpec] = []
    for bone in armature.data.bones:
        head = transform @ bone.head_local if transform is not None else bone.head_local
        specs.append(
            BoneSpec(
                name=bone.name,
                parent=bone.parent.name if bone.parent else None,
                head=tuple(float(value) for value in head),
                use_deform=bool(bone.use_deform),
            )
        )
    return tuple(specs)


def _resolve_source_armature(source_mesh: Any, explicit: Any | None) -> Any:
    if explicit is not None:
        if explicit.type != "ARMATURE":
            raise RigTransferError(f"source armature {explicit.name!r} is not an armature object")
        return explicit
    candidates_by_id = {
        id(modifier.object): modifier.object
        for modifier in source_mesh.modifiers
        if modifier.type == "ARMATURE" and modifier.object is not None
    }
    candidates = sorted(candidates_by_id.values(), key=lambda item: item.name)
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        found = source_mesh.find_armature()
        if found is not None:
            return found
        raise RigTransferError(f"source mesh {source_mesh.name!r} has no armature")
    raise RigTransferError(
        f"source mesh {source_mesh.name!r} has multiple armatures: "
        + ", ".join(repr(item.name) for item in candidates)
    )


@dataclass(frozen=True, slots=True)
class _ActionState:
    object: Any
    action: Any | None
    action_slot: Any | None


@dataclass(frozen=True, slots=True)
class _ModifierState:
    object: Any
    name: str
    show_viewport: bool
    show_render: bool
    show_in_editmode: bool
    show_on_cage: bool
    armature_object: Any | None


class _BlenderContextState:
    def __init__(self, context: Any, action_objects: Iterable[Any], modifier_objects: Iterable[Any]) -> None:
        self.context = context
        self.active = context.view_layer.objects.active
        self.selected = tuple(context.selected_objects)
        self.mode = self.active.mode if self.active is not None else "OBJECT"
        self.frame = int(context.scene.frame_current)
        self.subframe = float(context.scene.frame_subframe)
        unique_actions = {id(obj): obj for obj in action_objects if obj is not None}
        self.actions = tuple(
            _ActionState(
                obj,
                obj.animation_data.action if obj.animation_data else None,
                getattr(obj.animation_data, "action_slot", None) if obj.animation_data else None,
            )
            for obj in unique_actions.values()
        )
        unique_modifiers = {id(obj): obj for obj in modifier_objects if obj is not None}
        states: list[_ModifierState] = []
        for obj in unique_modifiers.values():
            for modifier in obj.modifiers:
                states.append(
                    _ModifierState(
                        obj,
                        modifier.name,
                        bool(modifier.show_viewport),
                        bool(modifier.show_render),
                        bool(modifier.show_in_editmode),
                        bool(modifier.show_on_cage),
                        modifier.object if modifier.type == "ARMATURE" else None,
                    )
                )
        self.modifiers = tuple(states)

    def restore(self) -> None:
        errors: list[str] = []
        try:
            _ensure_object_mode(self.context)
        except Exception as exc:
            errors.append(f"leave current mode: {exc}")

        for state in self.modifiers:
            try:
                modifier = state.object.modifiers.get(state.name)
                if modifier is None:
                    raise RuntimeError("modifier no longer exists")
                modifier.show_viewport = state.show_viewport
                modifier.show_render = state.show_render
                modifier.show_in_editmode = state.show_in_editmode
                modifier.show_on_cage = state.show_on_cage
                if modifier.type == "ARMATURE":
                    modifier.object = state.armature_object
            except Exception as exc:
                errors.append(f"modifier {state.object.name!r}/{state.name!r}: {exc}")

        for state in self.actions:
            try:
                if state.object.animation_data is None and state.action is not None:
                    state.object.animation_data_create()
                if state.object.animation_data is not None:
                    state.object.animation_data.action = state.action
                    if state.action is not None and state.action_slot is not None:
                        if not hasattr(state.object.animation_data, "action_slot"):
                            raise RuntimeError("Blender action-slot API is unavailable")
                        state.object.animation_data.action_slot = state.action_slot
            except Exception as exc:
                errors.append(f"action on {state.object.name!r}: {exc}")

        try:
            self.context.scene.frame_set(self.frame, subframe=self.subframe)
        except Exception as exc:
            errors.append(f"frame: {exc}")

        try:
            for obj in tuple(self.context.selected_objects):
                obj.select_set(False)
            layer_objects = self.context.view_layer.objects
            for obj in self.selected:
                if layer_objects.get(obj.name) is obj:
                    obj.select_set(True)
            self.context.view_layer.objects.active = (
                self.active if self.active is not None and layer_objects.get(self.active.name) is self.active else None
            )
        except Exception as exc:
            errors.append(f"selection: {exc}")

        if self.mode != "OBJECT" and self.active is not None:
            try:
                if self.context.view_layer.objects.active is not self.active:
                    self.context.view_layer.objects.active = self.active
                if not self.active.select_get():
                    self.active.select_set(True)
                bpy.ops.object.mode_set(mode=self.mode)
            except Exception as exc:
                errors.append(f"mode {self.mode!r}: {exc}")

        if errors:
            raise RigStateRestoreError("could not restore Blender state: " + "; ".join(errors))


def _ensure_object_mode(context: Any) -> None:
    active = context.view_layer.objects.active
    if active is not None and active.mode != "OBJECT":
        result = bpy.ops.object.mode_set(mode="OBJECT")
        if "FINISHED" not in result:
            raise RigTransferError(f"could not leave {active.mode!r} mode")


def _copy_armature(context: Any, source_armature: Any, target_mesh: Any, requested_name: str | None) -> tuple[Any, Any]:
    armature = None
    armature_data = None
    try:
        armature = source_armature.copy()
        armature_data = source_armature.data.copy()
        armature.data = armature_data
        armature.name = requested_name or f"{target_mesh.name}_Rig"
        armature_data.name = f"{armature.name}_Data"
        if armature.animation_data is not None:
            armature.animation_data_clear()
        collections = tuple(sorted(target_mesh.users_collection, key=lambda item: item.name))
        collection = collections[0] if collections else context.collection
        collection.objects.link(armature)
        return armature, armature_data
    except BaseException:
        if armature is not None:
            bpy.data.objects.remove(armature, do_unlink=bool(armature.users_collection))
        if armature_data is not None and armature_data.users == 0:
            bpy.data.armatures.remove(armature_data)
        raise


def _iter_action_fcurves(action: Any) -> Iterable[Any]:
    seen: set[int] = set()
    for fcurve in getattr(action, "fcurves", ()):
        pointer = int(fcurve.as_pointer())
        if pointer not in seen:
            seen.add(pointer)
            yield fcurve
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            channelbags = list(getattr(strip, "channelbags", ()))
            channelbag = getattr(strip, "channelbag", None)
            if channelbag is not None:
                channelbags.append(channelbag)
            for bag in channelbags:
                for fcurve in getattr(bag, "fcurves", ()):
                    pointer = int(fcurve.as_pointer())
                    if pointer not in seen:
                        seen.add(pointer)
                        yield fcurve

def _same_rna_value(left: Any, right: Any) -> bool:
    if left is right:
        return True
    if left is None or right is None:
        return False
    try:
        return int(left.as_pointer()) == int(right.as_pointer())
    except (AttributeError, ReferenceError, TypeError):
        return left == right


def _source_action_slot(action: Any, armature: Any) -> Any | None:
    slots = tuple(getattr(action, "slots", ()))
    if not slots:
        return None
    animation_data = armature.animation_data
    active_slot = (
        getattr(animation_data, "action_slot", None)
        if animation_data is not None and _same_rna_value(animation_data.action, action)
        else None
    )
    if active_slot is not None:
        for slot in slots:
            if _same_rna_value(slot, active_slot):
                return slot
        raise RigTransferError(
            f"source armature {armature.name!r} is bound to a slot outside action {action.name!r}"
        )
    suitable = [slot for slot in slots if getattr(slot, "target_id_type", None) == "OBJECT"]
    if len(suitable) == 1:
        return suitable[0]
    raise RigTransferError(
        f"action {action.name!r} has {len(suitable)} object slots; bind the source armature "
        "to the intended action slot before retargeting"
    )


def _iter_action_slot_fcurves(action: Any, slot: Any | None) -> Iterable[Any]:
    if slot is None:
        yield from _iter_action_fcurves(action)
        return
    seen: set[int] = set()
    slot_handle = getattr(slot, "handle", None)
    for layer in getattr(action, "layers", ()):
        for strip in getattr(layer, "strips", ()):
            bags: list[Any] = []
            getter = getattr(strip, "channelbag", None)
            if callable(getter):
                bag = getter(slot)
                if bag is not None:
                    bags.append(bag)
            elif slot_handle is not None:
                bags.extend(
                    bag
                    for bag in getattr(strip, "channelbags", ())
                    if getattr(bag, "slot_handle", None) == slot_handle
                )
            for bag in bags:
                for fcurve in getattr(bag, "fcurves", ()):
                    pointer = int(fcurve.as_pointer())
                    if pointer not in seen:
                        seen.add(pointer)
                        yield fcurve


def _copied_action_slot(source_action: Any, copied_action: Any, source_slot: Any | None) -> Any | None:
    if source_slot is None:
        return None
    source_slots = tuple(source_action.slots)
    copied_slots = tuple(copied_action.slots)
    source_index = next(
        (index for index, slot in enumerate(source_slots) if _same_rna_value(slot, source_slot)),
        None,
    )
    if source_index is None or source_index >= len(copied_slots):
        raise RigTransferError(f"copied action {copied_action.name!r} did not preserve the source action slot")
    copied_slot = copied_slots[source_index]
    source_identifier = getattr(source_slot, "identifier", None)
    if source_identifier is not None and getattr(copied_slot, "identifier", None) != source_identifier:
        identifier_matches = [
            slot
            for slot in copied_slots
            if getattr(slot, "identifier", None) == source_identifier
        ]
        if len(identifier_matches) != 1:
            raise RigTransferError(
                f"copied action {copied_action.name!r} did not preserve slot {source_identifier!r}"
            )
        copied_slot = identifier_matches[0]
    return copied_slot


def _unescape_identifier(value: str) -> str:
    utility = getattr(bpy.utils, "unescape_identifier", None)
    if utility is not None:
        return utility(value)
    return re.sub(r'\\(["\\])', r"\1", value)


def _escape_identifier(value: str) -> str:
    utility = getattr(bpy.utils, "escape_identifier", None)
    if utility is not None:
        return utility(value)
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _matrix_close(left: Any, right: Any, tolerance: float = 1.0e-6) -> bool:
    return all(abs(float(left[row][column]) - float(right[row][column])) <= tolerance for row in range(4) for column in range(4))


def _retarget_action_exact(
    source_action: Any,
    source_armature: Any,
    target_armature: Any,
    bone_map: BoneMapResult,
) -> tuple[Any, Any | None]:
    source_slot = _source_action_slot(source_action, source_armature)
    mapping = bone_map.mapping
    source_bones = source_armature.data.bones
    target_bones = target_armature.data.bones
    path_mappings: dict[str, str] = {}
    for fcurve in _iter_action_slot_fcurves(source_action, source_slot):
        for match in _POSE_BONE_PATH.finditer(fcurve.data_path):
            source_name = _unescape_identifier(match.group(1))
            target_name = mapping.get(source_name)
            if target_name is None:
                raise RigTransferError(
                    f"action {source_action.name!r} contains track for unmapped bone {source_name!r}"
                )
            source_bone = source_bones.get(source_name)
            target_bone = target_bones.get(target_name)
            if source_bone is None or target_bone is None:
                raise RigTransferError(
                    f"action retarget mapping {source_name!r} -> {target_name!r} does not resolve on both armatures"
                )
            source_world_bind = source_armature.matrix_world @ source_bone.matrix_local
            target_world_bind = target_armature.matrix_world @ target_bone.matrix_local
            if not _matrix_close(source_world_bind, target_world_bind):
                raise RigTransferError(
                    f"action retarget for {source_name!r} -> {target_name!r} requires bind-pose rebasing; "
                    "this Blender-only path refuses lossy F-curve rewriting"
                )
            path_mappings[source_name] = target_name

    action = None
    try:
        action = source_action.copy()
        action.name = f"{source_action.name}_{target_armature.name}"
        target_slot = _copied_action_slot(source_action, action, source_slot)
        for fcurve in _iter_action_slot_fcurves(action, target_slot):
            def replace(match: re.Match[str]) -> str:
                source_name = _unescape_identifier(match.group(1))
                target_name = path_mappings.get(source_name, source_name)
                return f'pose.bones["{_escape_identifier(target_name)}"]'

            fcurve.data_path = _POSE_BONE_PATH.sub(replace, fcurve.data_path)
        return action, target_slot
    except BaseException:
        if action is not None:
            bpy.data.actions.remove(action)
        raise


def _ensure_armature_modifier(target_mesh: Any, armature: Any) -> tuple[Any, bool]:
    matching = [
        modifier
        for modifier in target_mesh.modifiers
        if modifier.type == "ARMATURE" and modifier.object is armature
    ]
    conflicting = [
        modifier
        for modifier in target_mesh.modifiers
        if modifier.type == "ARMATURE" and modifier.object is not None and modifier.object is not armature
    ]
    if conflicting:
        raise RigTransferError(
            f"target mesh {target_mesh.name!r} already has a different armature modifier: "
            + ", ".join(repr(modifier.name) for modifier in sorted(conflicting, key=lambda item: item.name))
        )
    if matching:
        return sorted(matching, key=lambda modifier: modifier.name)[0], False
    modifier = target_mesh.modifiers.new(name="GR2 Rig Transfer", type="ARMATURE")
    modifier.object = armature
    return modifier, True


def _remove_created_armature(armature: Any | None, armature_data: Any | None) -> None:
    if armature is not None and bpy.data.objects.get(armature.name) is armature:
        bpy.data.objects.remove(armature, do_unlink=True)
    if armature_data is not None and armature_data.users == 0:
        bpy.data.armatures.remove(armature_data)


def _rollback_transfer(
    target_mesh: Any,
    group_snapshot: tuple[tuple[_VertexGroupSnapshot, ...], int],
    created_modifier: Any | None,
    created_armature: Any | None,
    created_armature_data: Any | None,
    created_action: Any | None,
) -> None:
    errors: list[str] = []
    try:
        _restore_vertex_groups(target_mesh, group_snapshot)
    except Exception as exc:
        errors.append(f"vertex groups: {exc}")
    if created_modifier is not None:
        try:
            modifier = target_mesh.modifiers.get(created_modifier.name)
            if modifier is created_modifier:
                target_mesh.modifiers.remove(modifier)
        except Exception as exc:
            errors.append(f"modifier: {exc}")
    try:
        _remove_created_armature(created_armature, created_armature_data)
    except Exception as exc:
        errors.append(f"armature: {exc}")
    if created_action is not None:
        try:
            if created_action.users == 0:
                bpy.data.actions.remove(created_action)
        except Exception as exc:
            errors.append(f"action: {exc}")
    if errors:
        raise RigTransferError("could not roll back failed rig transfer: " + "; ".join(errors))


def transfer_model_rig(
    context: Any,
    source_mesh: Any,
    target_mesh: Any,
    *,
    source_armature: Any | None = None,
    armature_mode: str = "COPY",
    overrides: Mapping[str, str] | None = None,
    aliases: Mapping[str, str] | None = None,
    spatial_tolerance: float = 0.05,
    ambiguity_epsilon: float = 1.0e-6,
    max_influences: int = 4,
    minimum_weight: float = 1.0e-5,
    fallback_bone: str | None = None,
    retarget_action: bool = False,
    action: Any | None = None,
    armature_name: str | None = None,
) -> RigTransferResult:
    """Copy/reuse a source armature and transfer weights without source mutation."""

    _require_blender()
    if source_mesh is None or target_mesh is None:
        raise RigTransferError("source and target mesh objects are required")
    if source_mesh.type != "MESH" or target_mesh.type != "MESH":
        raise RigTransferError("source and target must both be mesh objects")
    if source_mesh is target_mesh or source_mesh.data is target_mesh.data:
        raise RigTransferError("source and target meshes must be distinct and must not share mesh data")
    mode = str(armature_mode).upper()
    if mode not in {"COPY", "REUSE"}:
        raise ValueError("armature_mode must be 'COPY' or 'REUSE'")

    source_armature = _resolve_source_armature(source_mesh, source_armature)
    state = _BlenderContextState(
        context,
        action_objects=(source_armature,),
        modifier_objects=(source_mesh, target_mesh),
    )
    group_snapshot = _capture_vertex_groups(target_mesh)
    created_armature = None
    created_armature_data = None
    created_modifier = None
    created_action = None
    result: RigTransferResult | None = None

    try:
        _ensure_object_mode(context)
        if mode == "COPY":
            target_armature, created_armature_data = _copy_armature(
                context,
                source_armature,
                target_mesh,
                armature_name,
            )
            created_armature = target_armature
        else:
            target_armature = source_armature

        source_specs = _armature_bone_specs(source_armature, target_armature, source=True)
        target_specs = _armature_bone_specs(source_armature, target_armature, source=False)
        bone_map = map_bones(
            source_specs,
            target_specs,
            overrides=overrides,
            aliases=aliases,
            spatial_tolerance=spatial_tolerance,
            ambiguity_epsilon=ambiguity_epsilon,
        )
        if bone_map.has_ambiguity:
            raise RigTransferError("ambiguous bone mapping refused: " + bone_map.format_diagnostics())
        if not bone_map.matches:
            raise RigTransferError("bone mapping produced no usable matches")

        weight_result = transfer_surface_weights(
            source_mesh,
            target_mesh,
            target_armature,
            bone_map,
            max_influences=max_influences,
            minimum_weight=minimum_weight,
            fallback_bone=fallback_bone,
        )
        modifier, modifier_was_created = _ensure_armature_modifier(target_mesh, target_armature)
        if modifier_was_created:
            created_modifier = modifier

        result_action = None
        if retarget_action:
            source_action = action or (
                source_armature.animation_data.action
                if source_armature.animation_data is not None
                else None
            )
            if source_action is None:
                raise RigTransferError(f"source armature {source_armature.name!r} has no action to retarget")
            if target_armature is source_armature and all(
                match.source == match.target for match in bone_map.matches
            ):
                result_action = source_action
            else:
                created_action, target_action_slot = _retarget_action_exact(
                    source_action,
                    source_armature,
                    target_armature,
                    bone_map,
                )
                target_animation = target_armature.animation_data_create()
                target_animation.action = created_action
                if target_action_slot is not None:
                    if not hasattr(target_animation, "action_slot"):
                        raise RigTransferError("Blender action-slot API is unavailable")
                    target_animation.action_slot = target_action_slot
                result_action = created_action

        result = RigTransferResult(
            armature=target_armature,
            modifier=modifier,
            bone_map=bone_map,
            weights=weight_result,
            action=result_action,
            copied_armature=mode == "COPY",
        )
    except BaseException as operation_error:
        rollback_error = None
        restore_error = None
        try:
            _rollback_transfer(
                target_mesh,
                group_snapshot,
                created_modifier,
                created_armature,
                created_armature_data,
                created_action,
            )
        except BaseException as exc:
            rollback_error = exc
        try:
            state.restore()
        except BaseException as exc:
            restore_error = exc
        if rollback_error is not None or restore_error is not None:
            details = []
            if rollback_error is not None:
                details.append(str(rollback_error))
            if restore_error is not None:
                details.append(str(restore_error))
            raise RigTransferError(
                f"rig transfer failed ({operation_error}); cleanup also failed: " + "; ".join(details)
            ) from operation_error
        raise

    try:
        state.restore()
    except BaseException as restore_error:
        rollback_error = None
        try:
            _ensure_object_mode(context)
            _rollback_transfer(
                target_mesh,
                group_snapshot,
                created_modifier,
                created_armature,
                created_armature_data,
                created_action,
            )
            state.restore()
        except BaseException as exc:
            rollback_error = exc
        if rollback_error is not None:
            raise RigStateRestoreError(
                f"state restoration failed ({restore_error}); rollback/restoration also failed ({rollback_error})"
            ) from restore_error
        raise RigStateRestoreError(f"state restoration failed; transfer was rolled back: {restore_error}") from restore_error

    if result is None:
        raise AssertionError("rig transfer completed without a result")
    return result


# --- Humanoid auto-rig ---
# AutoRig owns this section.  Keep transfer code above and public aggregation below.


# Records are (bone name, parent, head landmark, tail landmark, deform, mirror).
# Axial bones have no mirror. Every .L bone is paired with the corresponding .R
# bone and is fitted from the same bilateral measurement, so one-sided clothing
# cannot pull only one side of the generated rest pose.
AUTORIG_BONE_TEMPLATE = (
    ("root", None, "ground", "pelvis", False, None),
    ("pelvis", "root", "pelvis", "waist", True, None),
    ("spine", "pelvis", "waist", "chest", True, None),
    ("chest", "spine", "chest", "neck", True, None),
    ("neck", "chest", "neck", "head_base", True, None),
    ("head", "neck", "head_base", "head_top", True, None),
    ("upper_arm.L", "chest", "shoulder.L", "elbow.L", True, "upper_arm.R"),
    ("forearm.L", "upper_arm.L", "elbow.L", "wrist.L", True, "forearm.R"),
    ("hand.L", "forearm.L", "wrist.L", "hand_tip.L", True, "hand.R"),
    ("upper_arm.R", "chest", "shoulder.R", "elbow.R", True, "upper_arm.L"),
    ("forearm.R", "upper_arm.R", "elbow.R", "wrist.R", True, "forearm.L"),
    ("hand.R", "forearm.R", "wrist.R", "hand_tip.R", True, "hand.L"),
    ("thigh.L", "pelvis", "hip.L", "knee.L", True, "thigh.R"),
    ("shin.L", "thigh.L", "knee.L", "ankle.L", True, "shin.R"),
    ("foot.L", "shin.L", "ankle.L", "toe.L", True, "foot.R"),
    ("thigh.R", "pelvis", "hip.R", "knee.R", True, "thigh.L"),
    ("shin.R", "thigh.R", "knee.R", "ankle.R", True, "shin.L"),
    ("foot.R", "shin.R", "ankle.R", "toe.R", True, "foot.L"),
)

_AUTORIG_DIAGNOSTICS_PROP = "gr2_autorig_diagnostics"
_AUTORIG_TEMPLATE_VERSION = 1
_AUTORIG_MIN_POINTS = 24
_AUTORIG_DEFAULT_CONFIDENCE = 0.58
_AUTORIG_MAX_INFLUENCES = 4


@dataclass(frozen=True, slots=True)
class LandmarkDiagnostic:
    """One fitted world-space landmark and the evidence supporting it."""

    name: str
    position: tuple[float, float, float]
    confidence: float
    sample_count: int
    detail: str


@dataclass(frozen=True, slots=True)
class AutoRigDiagnostics:
    """Deterministic humanoid-fit decision and its measurable evidence."""

    accepted: bool
    confidence: float
    height: float
    symmetry_score: float
    proportion_score: float
    object_names: tuple[str, ...]
    landmarks: tuple[LandmarkDiagnostic, ...]
    messages: tuple[str, ...]

    def landmark(self, name):
        for diagnostic in self.landmarks:
            if diagnostic.name == name:
                return diagnostic
        raise KeyError(name)


class AutoRigRefusal(RuntimeError):
    """Raised when auto-rigging cannot produce a trustworthy intact result."""

    def __init__(self, message, diagnostics=None):
        super().__init__(message)
        self.diagnostics = diagnostics


@dataclass(frozen=True, slots=True)
class _AutoRigContextState:
    active: object
    selected: tuple[object, ...]
    mode: str
    frame: int
    subframe: float


def _autorig_clamp(value, minimum=0.0, maximum=1.0):
    return max(minimum, min(maximum, float(value)))


def _autorig_finite_vector(vector):
    return all(math.isfinite(float(component)) for component in vector)


def _autorig_finite_matrix(matrix):
    return all(
        math.isfinite(float(value))
        for row in matrix
        for value in row
    )


def _autorig_quantile(values, fraction):
    ordered = sorted(float(value) for value in values)
    if not ordered:
        raise ValueError("quantile requires at least one value")
    position = _autorig_clamp(fraction) * (len(ordered) - 1)
    lower = int(math.floor(position))
    upper = min(lower + 1, len(ordered) - 1)
    blend = position - lower
    return ordered[lower] * (1.0 - blend) + ordered[upper] * blend


def _autorig_empty_diagnostics(object_names, reason, *, height=0.0, confidence=0.0):
    return AutoRigDiagnostics(
        accepted=False,
        confidence=_autorig_clamp(confidence),
        height=max(0.0, float(height)),
        symmetry_score=0.0,
        proportion_score=0.0,
        object_names=tuple(sorted(object_names)),
        landmarks=(),
        messages=(str(reason),),
    )


def _autorig_rejected_copy(diagnostics, reason):
    return AutoRigDiagnostics(
        accepted=False,
        confidence=diagnostics.confidence,
        height=diagnostics.height,
        symmetry_score=diagnostics.symmetry_score,
        proportion_score=diagnostics.proportion_score,
        object_names=diagnostics.object_names,
        landmarks=diagnostics.landmarks,
        messages=diagnostics.messages + (str(reason),),
    )


def _autorig_raise(object_names, reason, **values):
    diagnostics = _autorig_empty_diagnostics(object_names, reason, **values)
    raise AutoRigRefusal(reason, diagnostics)


def _autorig_sorted_meshes(meshes):
    unique = {}
    for obj in meshes or ():
        if obj is None or getattr(obj, "type", None) != 'MESH':
            name = getattr(obj, "name", "<invalid>")
            _autorig_raise((name,), "non-humanoid geometry: auto-rig inputs must all be mesh objects")
        if getattr(obj, "mode", 'OBJECT') != 'OBJECT':
            _autorig_raise(
                (obj.name,),
                "auto-rig requires Object Mode so mesh topology is synchronized",
            )
        unique[int(obj.as_pointer())] = obj
    ordered = tuple(sorted(unique.values(), key=lambda obj: obj.name))
    if not ordered:
        _autorig_raise((), "non-humanoid geometry: select one or more mesh objects")
    return ordered


def _autorig_collect_world_points(meshes):
    """Return deterministic area-stratified surface samples in world space.

    Sampling by cumulative triangle area makes inference depend on the visible
    surface rather than vertex density, so subdividing one garment cannot grant
    it more statistical weight.
    """

    object_names = tuple(obj.name for obj in meshes)
    triangles = []
    depsgraph = bpy.context.evaluated_depsgraph_get()
    for obj in meshes:
        evaluated_obj = obj.evaluated_get(depsgraph)
        evaluated_mesh = None
        try:
            matrix = evaluated_obj.matrix_world
            if not _autorig_finite_matrix(matrix):
                _autorig_raise(
                    object_names,
                    f"non-humanoid geometry: object '{obj.name}' has a non-finite transform",
                )
            linear = matrix.to_3x3()
            axis_lengths = (
                Vector((linear[0][0], linear[1][0], linear[2][0])).length,
                Vector((linear[0][1], linear[1][1], linear[2][1])).length,
                Vector((linear[0][2], linear[1][2], linear[2][2])).length,
            )
            volume_scale = axis_lengths[0] * axis_lengths[1] * axis_lengths[2]
            relative_determinant = (
                abs(linear.determinant()) / volume_scale
                if volume_scale > _EPSILON
                else 0.0
            )
            if (
                min(axis_lengths) <= _EPSILON
                or not math.isfinite(relative_determinant)
                or relative_determinant <= 1.0e-6
            ):
                _autorig_raise(
                    object_names,
                    f"non-humanoid geometry: object '{obj.name}' has a singular transform",
                )
            evaluated_mesh = evaluated_obj.to_mesh(
                preserve_all_data_layers=False,
                depsgraph=depsgraph,
            )
            if evaluated_mesh is None or len(evaluated_mesh.vertices) == 0:
                _autorig_raise(
                    object_names,
                    f"non-humanoid geometry: evaluated mesh '{obj.name}' has no vertices",
                )
            world_vertices = []
            for vertex in evaluated_mesh.vertices:
                point = matrix @ vertex.co
                if not _autorig_finite_vector(point):
                    _autorig_raise(
                        object_names,
                        f"non-humanoid geometry: evaluated mesh '{obj.name}' has non-finite coordinates",
                    )
                world_vertices.append(point)

            evaluated_mesh.calc_loop_triangles()
            object_triangle_count = 0
            for triangle in evaluated_mesh.loop_triangles:
                first, second, third = (
                    world_vertices[index]
                    for index in triangle.vertices
                )
                area = 0.5 * (second - first).cross(third - first).length
                if not math.isfinite(area) or area <= _EPSILON:
                    continue
                triangles.append((area, first, second, third))
                object_triangle_count += 1
            if object_triangle_count == 0:
                _autorig_raise(
                    object_names,
                    f"non-humanoid geometry: evaluated mesh '{obj.name}' has no finite surface area",
                )
        finally:
            if evaluated_mesh is not None:
                evaluated_obj.to_mesh_clear()

    total_area = sum(triangle[0] for triangle in triangles)
    if not math.isfinite(total_area) or total_area <= _EPSILON:
        _autorig_raise(object_names, "non-humanoid geometry: selected meshes have no finite surface area")

    sample_count = 2048
    sample_step = total_area / sample_count
    triangle_index = 0
    cumulative_area = triangles[0][0]
    points = []
    for sample_index in range(sample_count):
        target_area = (sample_index + 0.5) * sample_step
        while target_area > cumulative_area and triangle_index + 1 < len(triangles):
            triangle_index += 1
            cumulative_area += triangles[triangle_index][0]
        _area, first, second, third = triangles[triangle_index]
        first_fraction = (
            sample_index * 0.7548776662466927 + 0.5
        ) % 1.0
        second_fraction = (
            sample_index * 0.5698402909980532 + 0.5
        ) % 1.0
        root = math.sqrt(first_fraction)
        first_weight = 1.0 - root
        second_weight = root * (1.0 - second_fraction)
        third_weight = root * second_fraction
        points.append(
            first * first_weight
            + second * second_weight
            + third * third_weight
        )
    return points


def _autorig_distribution_basis(points):
    center = sum(points, Vector()) / len(points)
    covariance = [[0.0, 0.0, 0.0] for _index in range(3)]
    for point in points:
        delta = point - center
        for row in range(3):
            for column in range(row, 3):
                value = delta[row] * delta[column]
                covariance[row][column] += value
                if row != column:
                    covariance[column][row] += value
    inverse_count = 1.0 / len(points)
    for row in range(3):
        for column in range(3):
            covariance[row][column] *= inverse_count

    eigenvectors = [
        [1.0, 0.0, 0.0],
        [0.0, 1.0, 0.0],
        [0.0, 0.0, 1.0],
    ]
    for _iteration in range(24):
        first, second = max(
            ((0, 1), (0, 2), (1, 2)),
            key=lambda pair: abs(covariance[pair[0]][pair[1]]),
        )
        off_diagonal = covariance[first][second]
        scale = max(
            abs(covariance[0][0]),
            abs(covariance[1][1]),
            abs(covariance[2][2]),
            1.0,
        )
        if abs(off_diagonal) <= scale * 1.0e-12:
            break
        angle = 0.5 * math.atan2(
            2.0 * off_diagonal,
            covariance[second][second] - covariance[first][first],
        )
        cosine = math.cos(angle)
        sine = math.sin(angle)
        first_diagonal = covariance[first][first]
        second_diagonal = covariance[second][second]
        for index in range(3):
            if index in {first, second}:
                continue
            first_value = covariance[index][first]
            second_value = covariance[index][second]
            covariance[index][first] = covariance[first][index] = (
                cosine * first_value - sine * second_value
            )
            covariance[index][second] = covariance[second][index] = (
                sine * first_value + cosine * second_value
            )
        covariance[first][first] = (
            cosine * cosine * first_diagonal
            - 2.0 * sine * cosine * off_diagonal
            + sine * sine * second_diagonal
        )
        covariance[second][second] = (
            sine * sine * first_diagonal
            + 2.0 * sine * cosine * off_diagonal
            + cosine * cosine * second_diagonal
        )
        covariance[first][second] = covariance[second][first] = 0.0
        for index in range(3):
            first_value = eigenvectors[index][first]
            second_value = eigenvectors[index][second]
            eigenvectors[index][first] = (
                cosine * first_value - sine * second_value
            )
            eigenvectors[index][second] = (
                sine * first_value + cosine * second_value
            )

    axes = []
    for index in range(3):
        axis = Vector(tuple(eigenvectors[row][index] for row in range(3)))
        if axis.length <= 1.0e-12:
            return None, 0.0
        axis.normalize()
        axes.append((max(0.0, covariance[index][index]), axis))
    axes.sort(key=lambda item: item[0], reverse=True)
    first_value, first_axis = axes[0]
    second_value, second_axis = axes[1]
    depth_value, _depth_axis = axes[2]
    if first_value <= 1.0e-16 or second_value <= 1.0e-16:
        return None, 0.0

    if abs(first_axis.z) >= abs(second_axis.z):
        up = first_axis.copy()
        up_value = first_value
        lateral = second_axis.copy()
        lateral_value = second_value
    else:
        up = second_axis.copy()
        up_value = second_value
        lateral = first_axis.copy()
        lateral_value = first_value
    vertical_alignment = abs(up.z)
    if vertical_alignment < 0.50:
        return None, 0.0
    if up.z < 0.0:
        up.negate()
    dominant_index = max(range(3), key=lambda index: abs(lateral[index]))
    if lateral[dominant_index] < 0.0:
        lateral.negate()
    depth = up.cross(lateral)
    if depth.length <= 1.0e-12:
        return None, 0.0
    depth.normalize()
    lateral = depth.cross(up)
    lateral.normalize()

    separation = min(lateral_value, up_value) / max(
        depth_value,
        max(lateral_value, up_value) * 1.0e-9,
    )
    shape_confidence = _autorig_clamp((separation - 1.20) / 3.0)
    alignment_confidence = _autorig_clamp(
        (vertical_alignment - 0.50) / 0.35
    )
    return (
        (lateral, depth, up),
        min(shape_confidence, alignment_confidence),
    )


def _autorig_bilateral_core_points(points, basis):
    lateral, depth, up = basis
    coordinates = [
        (point.dot(lateral), point.dot(depth), point.dot(up))
        for point in points
    ]
    up_values = [coordinate[2] for coordinate in coordinates]
    bottom = _autorig_quantile(up_values, 0.01)
    top = _autorig_quantile(up_values, 0.99)
    height = top - bottom
    if height <= 1.0e-8:
        return ()
    provisional_center = _autorig_quantile(
        (coordinate[0] for coordinate in coordinates),
        0.5,
    )
    lower = [
        coordinate[0]
        for coordinate in coordinates
        if 0.05 <= (coordinate[2] - bottom) / height <= 0.45
    ]
    lower_positive = [
        value
        for value in lower
        if value > provisional_center
    ]
    lower_negative = [
        value
        for value in lower
        if value < provisional_center
    ]
    if len(lower_positive) >= 4 and len(lower_negative) >= 4:
        center_lateral = 0.5 * (
            _autorig_quantile(lower_positive, 0.5)
            + _autorig_quantile(lower_negative, 0.5)
        )
    else:
        center_lateral = provisional_center
    center_depth = _autorig_quantile(
        (coordinate[1] for coordinate in coordinates),
        0.5,
    )
    tolerance = height * 0.06
    tolerance_squared = tolerance * tolerance
    positive = [
        index
        for index, coordinate in enumerate(coordinates)
        if coordinate[0] > center_lateral
    ]
    negative = [
        index
        for index, coordinate in enumerate(coordinates)
        if coordinate[0] < center_lateral
    ]
    core = []
    for index, coordinate in enumerate(coordinates):
        lateral_offset = coordinate[0] - center_lateral
        if abs(lateral_offset) <= tolerance * 0.5:
            core.append(points[index])
            continue
        candidates = negative if lateral_offset > 0.0 else positive
        target_lateral = abs(lateral_offset)
        target_depth = coordinate[1] - center_depth
        target_up = coordinate[2]
        for candidate_index in candidates:
            candidate = coordinates[candidate_index]
            delta_lateral = (
                abs(candidate[0] - center_lateral) - target_lateral
            )
            delta_depth = (
                candidate[1] - center_depth - target_depth
            )
            delta_up = candidate[2] - target_up
            if (
                delta_lateral * delta_lateral
                + delta_depth * delta_depth
                + delta_up * delta_up
                <= tolerance_squared
            ):
                core.append(points[index])
                break
    return tuple(core)


def _autorig_orient_basis_from_feet(points, basis):
    lateral, _depth, up = basis
    coordinates = [
        (point.dot(lateral), point.dot(up))
        for point in points
    ]
    up_values = [coordinate[1] for coordinate in coordinates]
    bottom = _autorig_quantile(up_values, 0.01)
    top = _autorig_quantile(up_values, 0.99)
    height = top - bottom
    center_lateral = _autorig_quantile(
        (coordinate[0] for coordinate in coordinates),
        0.5,
    )

    def group_center(indices):
        return Vector(
            tuple(
                _autorig_quantile(
                    (points[index][component] for index in indices),
                    0.5,
                )
                for component in range(3)
            )
        )

    groups = {}
    for side_name, side_sign in (("left", 1.0), ("right", -1.0)):
        foot_indices = [
            index
            for index, coordinate in enumerate(coordinates)
            if (coordinate[1] - bottom) / height <= 0.10
            and side_sign * (coordinate[0] - center_lateral) > 0.0
        ]
        shin_indices = [
            index
            for index, coordinate in enumerate(coordinates)
            if 0.14 <= (coordinate[1] - bottom) / height <= 0.28
            and side_sign * (coordinate[0] - center_lateral) > 0.0
        ]
        if len(foot_indices) < 4 or len(shin_indices) < 4:
            return None, 0.0
        groups[side_name] = (
            group_center(foot_indices),
            group_center(shin_indices),
        )
    front = 0.5 * (
        groups["left"][0]
        - groups["left"][1]
        + groups["right"][0]
        - groups["right"][1]
    )
    front -= up * front.dot(up)
    offset_ratio = front.length / height
    if offset_ratio < 0.012:
        return None, 0.0
    front.normalize()
    anatomical_lateral = front.cross(up)
    if anatomical_lateral.length <= 1.0e-12:
        return None, 0.0
    anatomical_lateral.normalize()
    front = up.cross(anatomical_lateral)
    front.normalize()
    confidence = _autorig_clamp((offset_ratio - 0.012) / 0.030)
    return (anatomical_lateral, front, up), confidence


def _autorig_semantic_body_basis(points, basis):
    provisional_lateral, provisional_front, provisional_up = basis
    coordinates = [
        (point.dot(provisional_lateral), point.dot(provisional_up))
        for point in points
    ]
    bottom = _autorig_quantile(
        (coordinate[1] for coordinate in coordinates),
        0.01,
    )
    top = _autorig_quantile(
        (coordinate[1] for coordinate in coordinates),
        0.99,
    )
    height = top - bottom
    if height <= _EPSILON:
        return basis, 0.12, False
    center_lateral = _autorig_quantile(
        (coordinate[0] for coordinate in coordinates),
        0.5,
    )

    def normalized_up(index):
        return (coordinates[index][1] - bottom) / height

    def robust_center(indices):
        return Vector(
            tuple(
                _autorig_quantile(
                    (points[index][component] for index in indices),
                    0.5,
                )
                for component in range(3)
            )
        )

    semantic_lateral = None
    arm_span = 0.0
    positive_upper = [
        index
        for index, coordinate in enumerate(coordinates)
        if 0.50 <= normalized_up(index) <= 0.82
        and coordinate[0] > center_lateral
    ]
    negative_upper = [
        index
        for index, coordinate in enumerate(coordinates)
        if 0.50 <= normalized_up(index) <= 0.82
        and coordinate[0] < center_lateral
    ]
    if len(positive_upper) >= 4 and len(negative_upper) >= 4:
        positive_cutoff = _autorig_quantile(
            (
                coordinates[index][0] - center_lateral
                for index in positive_upper
            ),
            0.65,
        )
        negative_cutoff = _autorig_quantile(
            (
                center_lateral - coordinates[index][0]
                for index in negative_upper
            ),
            0.65,
        )
        positive_extreme = [
            index
            for index in positive_upper
            if coordinates[index][0] - center_lateral >= positive_cutoff
        ]
        negative_extreme = [
            index
            for index in negative_upper
            if center_lateral - coordinates[index][0] >= negative_cutoff
        ]
        if len(positive_extreme) >= 4 and len(negative_extreme) >= 4:
            semantic_lateral = (
                robust_center(positive_extreme)
                - robust_center(negative_extreme)
            )
            arm_span = semantic_lateral.length

    feet = [
        index
        for index in range(len(points))
        if normalized_up(index) <= 0.10
    ]
    crown = [
        index
        for index, coordinate in enumerate(coordinates)
        if normalized_up(index) >= 0.94
        and abs(coordinate[0] - center_lateral) <= height * 0.24
    ]
    semantic_up = None
    if len(feet) >= 8 and len(crown) >= 4:
        semantic_up = robust_center(crown) - robust_center(feet)
        if semantic_up.length <= _EPSILON:
            semantic_up = None
    complete_up = semantic_up is not None
    if semantic_up is None:
        semantic_up = provisional_up.copy()
    semantic_up.normalize()

    complete_lateral = semantic_lateral is not None
    if semantic_lateral is None:
        semantic_lateral = provisional_lateral.copy()
    semantic_lateral -= semantic_up * semantic_lateral.dot(semantic_up)
    if semantic_lateral.length <= _EPSILON:
        semantic_lateral = provisional_lateral.copy()
        semantic_lateral -= (
            semantic_up * semantic_lateral.dot(semantic_up)
        )
    if semantic_lateral.length <= _EPSILON:
        return basis, 0.12, False
    semantic_lateral.normalize()
    semantic_front = semantic_up.cross(semantic_lateral)
    if semantic_front.length <= _EPSILON:
        return basis, 0.12, False
    semantic_front.normalize()
    semantic_up = semantic_lateral.cross(semantic_front)
    semantic_up.normalize()

    semantic_coordinates = [
        (point.dot(semantic_lateral), point.dot(semantic_up))
        for point in points
    ]
    semantic_bottom = _autorig_quantile(
        (coordinate[1] for coordinate in semantic_coordinates),
        0.01,
    )
    semantic_top = _autorig_quantile(
        (coordinate[1] for coordinate in semantic_coordinates),
        0.99,
    )
    semantic_height = semantic_top - semantic_bottom
    semantic_center = _autorig_quantile(
        (coordinate[0] for coordinate in semantic_coordinates),
        0.5,
    )
    foot_centers = []
    shin_centers = []
    if semantic_height > _EPSILON:
        for side_sign in (1.0, -1.0):
            foot_indices = [
                index
                for index, coordinate in enumerate(semantic_coordinates)
                if (coordinate[1] - semantic_bottom) / semantic_height
                <= 0.10
                and side_sign * (coordinate[0] - semantic_center) > 0.0
            ]
            shin_indices = [
                index
                for index, coordinate in enumerate(semantic_coordinates)
                if 0.14
                <= (coordinate[1] - semantic_bottom) / semantic_height
                <= 0.28
                and side_sign * (coordinate[0] - semantic_center) > 0.0
            ]
            if len(foot_indices) < 4 or len(shin_indices) < 4:
                foot_centers = []
                shin_centers = []
                break
            foot_centers.append(robust_center(foot_indices))
            shin_centers.append(robust_center(shin_indices))

    front_ratio = 0.0
    complete_front = len(foot_centers) == 2
    if complete_front:
        front_evidence = 0.5 * (
            foot_centers[0]
            - shin_centers[0]
            + foot_centers[1]
            - shin_centers[1]
        )
        front_evidence -= (
            semantic_up * front_evidence.dot(semantic_up)
        )
        front_evidence -= (
            semantic_lateral * front_evidence.dot(semantic_lateral)
        )
        front_ratio = front_evidence.length / semantic_height
        complete_front = front_ratio >= 0.012
        if complete_front and semantic_front.dot(front_evidence) < 0.0:
            semantic_lateral.negate()
            semantic_front = semantic_up.cross(semantic_lateral)
            semantic_front.normalize()
    if not complete_front and semantic_front.dot(provisional_front) < 0.0:
        semantic_lateral.negate()
        semantic_front = semantic_up.cross(semantic_lateral)
        semantic_front.normalize()

    arm_confidence = (
        _autorig_clamp((arm_span / height - 0.45) / 0.30)
        if complete_lateral
        else 0.12
    )
    front_confidence = (
        _autorig_clamp((front_ratio - 0.012) / 0.030)
        if complete_front
        else 0.12
    )
    return (
        (semantic_lateral, semantic_front, semantic_up),
        min(arm_confidence, front_confidence),
        complete_lateral and complete_up and complete_front,
    )


def _autorig_snap_to_authored_horizontal(
    meshes,
    points,
    basis,
    *,
    threshold_degrees,
):
    lateral, front, up = basis
    threshold = math.cos(math.radians(threshold_degrees))

    def horizontal_axes(obj):
        matrix = obj.matrix_world
        axes = [
            Vector((matrix[0][column], matrix[1][column], matrix[2][column]))
            for column in (0, 1)
        ]
        for axis in axes:
            if axis.length <= _EPSILON:
                return ()
            axis.normalize()
        return tuple(axes)

    def bilateral_reach(candidate):
        coordinates = [
            (point.dot(candidate), point.dot(up))
            for point in points
        ]
        bottom = _autorig_quantile(
            (coordinate[1] for coordinate in coordinates),
            0.01,
        )
        top = _autorig_quantile(
            (coordinate[1] for coordinate in coordinates),
            0.99,
        )
        height = top - bottom
        upper = [
            coordinate[0]
            for coordinate in coordinates
            if 0.50 <= (coordinate[1] - bottom) / height <= 0.82
        ]
        center = _autorig_quantile(upper, 0.5)
        positive = [value - center for value in upper if value > center]
        negative = [value - center for value in upper if value < center]
        if len(positive) < 4 or len(negative) < 4:
            return 0.0
        return min(
            _autorig_quantile(positive, 0.98),
            abs(_autorig_quantile(negative, 0.02)),
        ) / height

    axes_by_mesh = [horizontal_axes(obj) for obj in meshes]
    if any(not axes for axes in axes_by_mesh):
        return basis, False, None, 0.0
    authored_noncardinal = any(
        max(abs(axis.x), abs(axis.y)) < threshold
        or abs(axis.z) > math.sin(math.radians(threshold_degrees))
        for axis in axes_by_mesh[0]
    )
    candidates = []
    nearest_score = -1.0
    best_reach = 0.0
    for authored_axis in axes_by_mesh[0]:
        for direction in (1.0, -1.0):
            candidate = authored_axis * direction
            geometric_score = lateral.dot(candidate)
            nearest_score = max(nearest_score, geometric_score)
            if not all(
                max(abs(candidate.dot(axis)) for axis in mesh_axes)
                >= threshold
                for mesh_axes in axes_by_mesh[1:]
            ):
                continue
            reach = bilateral_reach(candidate)
            best_reach = max(best_reach, reach)
            if geometric_score < threshold and not (
                authored_noncardinal and reach >= 0.28
            ):
                continue
            candidates.append((reach, geometric_score, candidate))
    nearest_angle = math.degrees(
        math.acos(_autorig_clamp(nearest_score, -1.0, 1.0))
    )
    if not candidates:
        return basis, False, nearest_angle, best_reach
    semantic_reach, _score, snapped_lateral = max(
        candidates,
        key=lambda item: (item[0], item[1]),
    )
    snapped_front = front - snapped_lateral * front.dot(snapped_lateral)
    if snapped_front.length <= _EPSILON:
        return basis, False, nearest_angle, semantic_reach
    snapped_front.normalize()
    snapped_up = snapped_lateral.cross(snapped_front)
    if snapped_up.length <= _EPSILON or snapped_up.dot(up) <= 0.0:
        return basis, False, nearest_angle, semantic_reach
    snapped_up.normalize()
    snapped_front = snapped_up.cross(snapped_lateral)
    snapped_front.normalize()
    return (
        (snapped_lateral, snapped_front, snapped_up),
        True,
        nearest_angle,
        semantic_reach,
    )


def _autorig_inference_basis(meshes, points):
    names = tuple(obj.name for obj in meshes)
    rough_basis, rough_confidence = _autorig_distribution_basis(points)
    if rough_basis is None or rough_confidence < 0.12:
        if len(meshes) == 1:
            reason = (
                "non-humanoid geometry: world-space surface has no stable "
                "upright humanoid axes"
            )
        else:
            reason = (
                "ambiguous humanoid geometry: selected surfaces have no "
                "single stable upright orientation"
            )
        _autorig_raise(names, reason)
    core_points = _autorig_bilateral_core_points(points, rough_basis)
    if len(core_points) < max(96, len(points) // 3):
        _autorig_raise(
            names,
            "ambiguous humanoid geometry: insufficient bilaterally matched "
            "body surface after excluding asymmetric geometry",
        )
    basis, confidence = _autorig_distribution_basis(core_points)
    if basis is None or confidence < 0.12:
        _autorig_raise(
            names,
            "ambiguous humanoid geometry: bilateral body core has no stable "
            "upright orientation",
        )
    if len(meshes) == 1:
        (
            oriented_basis,
            front_confidence,
            semantic_complete,
        ) = _autorig_semantic_body_basis(core_points, basis)
        detail = (
            "world-space bilateral area core "
            f"({len(core_points)}/{len(points)} samples); "
            + (
                "geometry-derived arm/crown/foot axes"
                if semantic_complete
                else "component-wise semantic axes retained for role diagnostics"
            )
        )
    else:
        oriented_basis, front_confidence = (
            _autorig_orient_basis_from_feet(core_points, basis)
        )
        if oriented_basis is None or front_confidence < 0.12:
            _autorig_raise(
                names,
                "ambiguous humanoid geometry: front/back direction lacks "
                "bilateral foot/leg offset evidence",
            )
        oriented_basis, snapped, nearest_angle, authored_reach = (
            _autorig_snap_to_authored_horizontal(
                meshes,
                core_points,
                oriented_basis,
                threshold_degrees=3.0,
            )
        )
        angle_detail = (
            f"; nearest authored horizontal {nearest_angle:.2f}deg"
            if nearest_angle is not None
            else ""
        )
        detail = (
            "world-space bilateral area core "
            f"({len(core_points)}/{len(points)} samples)"
            + angle_detail
            + f"; authored bilateral reach {authored_reach:.3f}h"
            + ("; authored horizontal snap" if snapped else "")
        )
    return (
        oriented_basis,
        min(confidence, front_confidence),
        detail,
        core_points,
    )


def _autorig_world_position(lateral, depth, up, lateral_value, depth_value, up_value):
    point = lateral * lateral_value + depth * depth_value + up * up_value
    return tuple(float(component) for component in point)


def _autorig_primary_body_candidate(
    meshes,
    lateral,
    depth,
    up,
    bottom,
    height,
    center_lateral,
):
    candidates = []
    for obj in meshes:
        samples = _autorig_collect_world_points((obj,))
        coordinates = [
            (point.dot(lateral), point.dot(depth), point.dot(up))
            for point in samples
        ]
        object_bottom = _autorig_quantile(
            (coordinate[2] for coordinate in coordinates),
            0.01,
        )
        object_top = _autorig_quantile(
            (coordinate[2] for coordinate in coordinates),
            0.99,
        )
        vertical_span = (object_top - object_bottom) / height
        positive = [
            coordinate[0] - center_lateral
            for coordinate in coordinates
            if coordinate[0] > center_lateral
        ]
        negative = [
            coordinate[0] - center_lateral
            for coordinate in coordinates
            if coordinate[0] < center_lateral
        ]
        if len(positive) < 4 or len(negative) < 4:
            continue
        bilateral_reach = min(
            _autorig_quantile(positive, 0.98),
            abs(_autorig_quantile(negative, 0.02)),
        ) / height
        if vertical_span < 0.82 or bilateral_reach < 0.25:
            continue
        torso_depths = [
            coordinate[1]
            for coordinate in coordinates
            if 0.40 <= (coordinate[2] - bottom) / height <= 0.78
            and abs(coordinate[0] - center_lateral) <= height * 0.20
        ]
        if len(torso_depths) < 8:
            continue
        candidates.append(
            (
                -vertical_span,
                -bilateral_reach,
                obj.name,
                obj,
                _autorig_quantile(torso_depths, 0.80),
            )
        )
    if len(candidates) != 1:
        return None, None
    _span, _reach, _name, obj, arm_depth = candidates[0]
    return obj, arm_depth


def _autorig_primary_body_arm_depth(
    meshes,
    lateral,
    depth,
    up,
    bottom,
    height,
    center_lateral,
    fallback_depth,
):
    obj, arm_depth = _autorig_primary_body_candidate(
        meshes,
        lateral,
        depth,
        up,
        bottom,
        height,
        center_lateral,
    )
    if obj is None:
        return fallback_depth, "bilateral multipart aggregate"
    return arm_depth, f"primary full-body mesh '{obj.name}'"


def infer_humanoid_landmarks(
    meshes,
    *,
    min_confidence=_AUTORIG_DEFAULT_CONFIDENCE,
    _isolate_primary=True,
):
    """Infer a single upright humanoid in world space without mutating Blender data.

    World-space area samples define a representation-independent principal basis,
    so applying an object transform does not change the fitted landmarks.
    Bilateral measurements use the shorter supported side and are mirrored into
    the template; asymmetric garments lower confidence instead of skewing it.
    """

    ordered_meshes = _autorig_sorted_meshes(meshes)
    object_names = tuple(obj.name for obj in ordered_meshes)
    points = _autorig_collect_world_points(ordered_meshes)
    (
        (lateral, depth, up),
        orientation_score,
        orientation_detail,
        fit_points,
    ) = _autorig_inference_basis(ordered_meshes, points)
    projected = tuple(
        (point.dot(lateral), point.dot(depth), point.dot(up))
        for point in fit_points
    )
    up_values = [coordinate[2] for coordinate in projected]
    bottom = _autorig_quantile(up_values, 0.01)
    top = _autorig_quantile(up_values, 0.99)
    height = top - bottom
    if not math.isfinite(height) or height <= 1.0e-6:
        _autorig_raise(object_names, "non-humanoid geometry: vertical extent is degenerate")

    provisional_center = _autorig_quantile(
        (coordinate[0] for coordinate in projected),
        0.5,
    )
    lower_center_samples = [
        coordinate[0]
        for coordinate in projected
        if 0.05 <= (coordinate[2] - bottom) / height <= 0.45
    ]
    lower_positive = [
        value
        for value in lower_center_samples
        if value > provisional_center
    ]
    lower_negative = [
        value
        for value in lower_center_samples
        if value < provisional_center
    ]
    if len(lower_positive) >= 4 and len(lower_negative) >= 4:
        center_lateral = 0.5 * (
            _autorig_quantile(lower_positive, 0.5)
            + _autorig_quantile(lower_negative, 0.5)
        )
    else:
        center_lateral = provisional_center
    if _isolate_primary and len(ordered_meshes) > 1:
        primary_body, _arm_depth = _autorig_primary_body_candidate(
            ordered_meshes,
            lateral,
            depth,
            up,
            bottom,
            height,
            center_lateral,
        )
        if primary_body is not None:
            isolated = infer_humanoid_landmarks(
                (primary_body,),
                min_confidence=min_confidence,
                _isolate_primary=False,
            )
            accessory_names = tuple(
                obj.name
                for obj in ordered_meshes
                if obj is not primary_body
            )
            return AutoRigDiagnostics(
                accepted=isolated.accepted,
                confidence=isolated.confidence,
                height=isolated.height,
                symmetry_score=isolated.symmetry_score,
                proportion_score=isolated.proportion_score,
                object_names=object_names,
                landmarks=isolated.landmarks,
                messages=isolated.messages + (
                    f"landmark source: primary full-body mesh "
                    f"'{primary_body.name}'; accessories excluded: "
                    f"{', '.join(accessory_names)}",
                ),
            )

    def normalized_up(coordinate):
        return (coordinate[2] - bottom) / height

    role_upper = [
        coordinate
        for coordinate in projected
        if 0.50 <= normalized_up(coordinate) <= 0.94
        and abs(coordinate[0] - center_lateral) >= height * 0.28
    ]
    role_positive = [
        coordinate
        for coordinate in role_upper
        if coordinate[0] > center_lateral
    ]
    role_negative = [
        coordinate
        for coordinate in role_upper
        if coordinate[0] < center_lateral
    ]
    if len(role_positive) < 4 or len(role_negative) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: bilateral distal hand/arm evidence is missing",
            height=height,
        )
    role_positive_reach = _autorig_quantile(
        (
            coordinate[0] - center_lateral
            for coordinate in role_positive
        ),
        0.98,
    )
    role_negative_reach = abs(
        _autorig_quantile(
            (
                coordinate[0] - center_lateral
                for coordinate in role_negative
            ),
            0.02,
        )
    )
    if min(role_positive_reach, role_negative_reach) < height * 0.28:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: bilateral distal hand/arm reach is missing",
            height=height,
        )
    role_arm_level = _autorig_quantile(
        (coordinate[2] for coordinate in role_upper),
        0.5,
    )
    role_head_clearance = (top - role_arm_level) / height
    if role_head_clearance < 0.23:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: distinct head/crown evidence is missing "
            f"above the arms ({role_head_clearance:.3f}, "
            "required at least 0.230)",
            height=height,
        )
    role_foot_band = [
        coordinate
        for coordinate in projected
        if normalized_up(coordinate) <= 0.10
    ]
    role_positive_foot = [
        coordinate
        for coordinate in role_foot_band
        if coordinate[0] > center_lateral
    ]
    role_negative_foot = [
        coordinate
        for coordinate in role_foot_band
        if coordinate[0] < center_lateral
    ]
    if len(role_positive_foot) < 4 or len(role_negative_foot) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: bilateral foot/leg evidence is missing",
            height=height,
        )
    center_depth = _autorig_quantile((coordinate[1] for coordinate in projected), 0.5)
    depth_low = _autorig_quantile((coordinate[1] for coordinate in projected), 0.02)
    depth_high = _autorig_quantile((coordinate[1] for coordinate in projected), 0.98)
    depth_ratio = (depth_high - depth_low) / height
    if depth_ratio < 0.025:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: selected geometry is too planar for a deformable humanoid",
            height=height,
        )
    if depth_ratio > 0.48:
        if len(ordered_meshes) == 1:
            reason = (
                "non-humanoid geometry: depth is excessive relative to height"
            )
        else:
            reason = (
                "ambiguous humanoid geometry: depth spread suggests "
                "multiple subjects or unrelated geometry"
            )
        _autorig_raise(object_names, reason, height=height)


    upper = [coordinate for coordinate in projected if 0.50 <= normalized_up(coordinate) <= 0.82]
    positive_upper = [coordinate[0] - center_lateral for coordinate in upper if coordinate[0] > center_lateral]
    negative_upper = [coordinate[0] - center_lateral for coordinate in upper if coordinate[0] < center_lateral]
    if len(positive_upper) < 4 or len(negative_upper) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: bilateral upper-limb support is missing",
            height=height,
        )
    positive_reach = _autorig_quantile(positive_upper, 0.98)
    negative_reach = abs(_autorig_quantile(negative_upper, 0.02))
    mirrored_reach = min(positive_reach, negative_reach)
    reach_ratio = mirrored_reach / height
    if reach_ratio < 0.28:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: bilateral arm span is insufficient for humanoid fitting",
            height=height,
        )
    if reach_ratio > 0.78:
        _autorig_raise(
            object_names,
            "ambiguous humanoid geometry: upper-limb span is outside supported humanoid proportions",
            height=height,
        )

    torso = [
        coordinate
        for coordinate in projected
        if 0.40 <= normalized_up(coordinate) <= 0.78
        and abs(coordinate[0] - center_lateral) <= height * 0.20
    ]
    if len(torso) < 6:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: a central torso could not be identified",
            height=height,
        )
    torso_depth = _autorig_quantile((coordinate[1] for coordinate in torso), 0.98) - _autorig_quantile(
        (coordinate[1] for coordinate in torso),
        0.02,
    )
    if torso_depth / height > 0.38:
        _autorig_raise(
            object_names,
            "ambiguous humanoid geometry: multiple separated torso centers were detected",
            height=height,
        )

    upper_limb_reference = [
        coordinate
        for coordinate in upper
        if abs(coordinate[0] - center_lateral) >= height * 0.28
    ]
    if len(upper_limb_reference) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: distinct head-to-shoulder reference is missing",
            height=height,
        )
    upper_limb_level = _autorig_quantile(
        (coordinate[2] for coordinate in upper_limb_reference),
        0.5,
    )
    head_clearance = (top - upper_limb_level) / height
    if head_clearance < 0.23:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: distinct head vertical clearance "
            f"is missing ({head_clearance:.3f}, required at least 0.230)",
            height=height,
        )

    head = [
        coordinate
        for coordinate in projected
        if normalized_up(coordinate) >= 0.79
        and abs(coordinate[0] - center_lateral) <= height * 0.24
    ]
    if len(head) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: compact head support is missing",
            height=height,
        )
    head_half_width = _autorig_quantile(
        (abs(coordinate[0] - center_lateral) for coordinate in head),
        0.95,
    )
    if head_half_width / height > 0.24:
        _autorig_raise(
            object_names,
            "ambiguous humanoid geometry: the upper mass is not a single compact head",
            height=height,
        )
    crown = [
        coordinate
        for coordinate in head
        if normalized_up(coordinate) >= 0.94
    ]
    if len(crown) < 4:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: distinct head crown support is missing",
            height=height,
        )
    crown_half_width = _autorig_quantile(
        (abs(coordinate[0] - center_lateral) for coordinate in crown),
        0.90,
    )
    if crown_half_width / height > 0.20:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: distinct head mass is missing at the upper extent",
            height=height,
        )

    lower = [coordinate for coordinate in projected if normalized_up(coordinate) <= 0.45]
    leg_band = [
        coordinate
        for coordinate in projected
        if 0.08 <= normalized_up(coordinate) <= 0.43
        and height * 0.025
        <= abs(coordinate[0] - center_lateral)
        <= height * 0.22
    ]
    positive_leg = [
        coordinate
        for coordinate in leg_band
        if coordinate[0] > center_lateral
    ]
    negative_leg = [
        coordinate
        for coordinate in leg_band
        if coordinate[0] < center_lateral
    ]
    minimum_leg_samples = max(4, len(points) // 512)
    for side_name, side_points in (
        ("left", positive_leg),
        ("right", negative_leg),
    ):
        low_support = sum(
            normalized_up(coordinate) <= 0.14
            for coordinate in side_points
        )
        middle_support = sum(
            0.14 < normalized_up(coordinate) < 0.30
            for coordinate in side_points
        )
        high_support = sum(
            normalized_up(coordinate) >= 0.30
            for coordinate in side_points
        )
        if (
            low_support < minimum_leg_samples
            or middle_support < minimum_leg_samples
            or high_support < minimum_leg_samples
        ):
            _autorig_raise(
                object_names,
                "non-humanoid geometry: "
                f"{side_name} leg lacks continuous lower, middle, and upper support",
                height=height,
            )
    leg_offset = 0.5 * (
        _autorig_quantile(
            (coordinate[0] - center_lateral for coordinate in positive_leg),
            0.5,
        )
        + abs(
            _autorig_quantile(
                (coordinate[0] - center_lateral for coordinate in negative_leg),
                0.5,
            )
        )
    )
    leg_ratio = leg_offset / height
    if not 0.035 <= leg_ratio <= 0.22:
        _autorig_raise(
            object_names,
            "non-humanoid geometry: leg separation is outside supported humanoid proportions",
            height=height,
        )

    symmetry_score = _autorig_clamp(
        min(positive_reach, negative_reach) / max(positive_reach, negative_reach, 1.0e-12)
    )
    reach_score = _autorig_clamp((reach_ratio - 0.28) / 0.20)
    depth_score = _autorig_clamp((0.48 - depth_ratio) / 0.26)
    leg_score = _autorig_clamp(1.0 - abs(leg_ratio - 0.075) / 0.145)
    head_score = _autorig_clamp(1.0 - head_half_width / (height * 0.24))
    proportion_score = (
        reach_score + depth_score + leg_score + head_score
    ) * 0.25
    confidence = _autorig_clamp(
        orientation_score * 0.15
        + symmetry_score * 0.20
        + proportion_score * 0.45
        + min(1.0, len(points) / 96.0) * 0.20
    )

    shoulder_offset = min(
        mirrored_reach * 0.48,
        max(height * 0.14, leg_offset * 1.65),
    )
    arm_tolerance = height * 0.035
    positive_arm = [
        coordinate
        for coordinate in upper
        if coordinate[0] - center_lateral >= shoulder_offset * 0.85
        and coordinate[0] - center_lateral <= mirrored_reach + arm_tolerance
    ]
    negative_arm = [
        coordinate
        for coordinate in upper
        if center_lateral - coordinate[0] >= shoulder_offset * 0.85
        and center_lateral - coordinate[0] <= mirrored_reach + arm_tolerance
    ]
    arm_split = shoulder_offset + 0.5 * (
        mirrored_reach - shoulder_offset
    )
    if len(ordered_meshes) == 1:
        positive_near = [
            coordinate
            for coordinate in positive_arm
            if coordinate[0] - center_lateral <= arm_split
        ]
        negative_near = [
            coordinate
            for coordinate in negative_arm
            if center_lateral - coordinate[0] <= arm_split
        ]
        positive_far = [
            coordinate
            for coordinate in positive_arm
            if coordinate[0] - center_lateral >= arm_split
        ]
        negative_far = [
            coordinate
            for coordinate in negative_arm
            if center_lateral - coordinate[0] >= arm_split
        ]
        if any(
            len(band) < 4
            for band in (
                positive_near,
                negative_near,
                positive_far,
                negative_far,
            )
        ):
            _autorig_raise(
                object_names,
                "non-humanoid geometry: isolated body arm surfaces lack "
                "bilateral shoulder and wrist support",
                height=height,
            )

        def paired_side_quantiles(positive_band, negative_band):
            sample_count = min(len(positive_band), len(negative_band))
            reach = 0.5 * (
                _autorig_quantile(
                    (
                        coordinate[0] - center_lateral
                        for coordinate in positive_band
                    ),
                    0.5,
                )
                + _autorig_quantile(
                    (
                        center_lateral - coordinate[0]
                        for coordinate in negative_band
                    ),
                    0.5,
                )
            )
            depth_value = 0.5 * (
                _autorig_quantile(
                    (coordinate[1] for coordinate in positive_band),
                    0.5,
                )
                + _autorig_quantile(
                    (coordinate[1] for coordinate in negative_band),
                    0.5,
                )
            )
            up_value = 0.5 * (
                _autorig_quantile(
                    (coordinate[2] for coordinate in positive_band),
                    0.5,
                )
                + _autorig_quantile(
                    (coordinate[2] for coordinate in negative_band),
                    0.5,
                )
            )
            return tuple(
                (reach, depth_value, up_value)
                for _index in range(sample_count)
            )

        near_arm = paired_side_quantiles(positive_near, negative_near)
        far_arm = paired_side_quantiles(positive_far, negative_far)
        paired_arm = near_arm + far_arm
    else:
        available_negative = set(range(len(negative_arm)))
        paired_arm = []
        for positive in positive_arm:
            positive_reach_value = positive[0] - center_lateral
            candidates = []
            for index in available_negative:
                negative = negative_arm[index]
                negative_reach_value = center_lateral - negative[0]
                distance_squared = (
                    (positive_reach_value - negative_reach_value) ** 2
                    + (positive[1] - negative[1]) ** 2
                    + (positive[2] - negative[2]) ** 2
                )
                candidates.append((distance_squared, index))
            if not candidates:
                break
            distance_squared, matched_index = min(candidates)
            if distance_squared > arm_tolerance * arm_tolerance:
                continue
            negative = negative_arm[matched_index]
            available_negative.remove(matched_index)
            paired_arm.append(
                (
                    0.5 * (
                        positive_reach_value
                        + center_lateral
                        - negative[0]
                    ),
                    0.5 * (positive[1] + negative[1]),
                    0.5 * (positive[2] + negative[2]),
                )
            )
        near_arm = [pair for pair in paired_arm if pair[0] <= arm_split]
        far_arm = [pair for pair in paired_arm if pair[0] >= arm_split]
        if len(near_arm) < 4 or len(far_arm) < 4:
            _autorig_raise(
                object_names,
                "ambiguous humanoid geometry: bilateral arm surfaces lack "
                "paired shoulder and wrist evidence",
                height=height,
            )
    fallback_arm_depth = _autorig_quantile(
        (coordinate[1] for coordinate in torso),
        0.80,
    )
    arm_depth, arm_depth_source = _autorig_primary_body_arm_depth(
        ordered_meshes,
        lateral,
        depth,
        up,
        bottom,
        height,
        center_lateral,
        fallback_arm_depth,
    )
    shoulder_up = _autorig_quantile(
        (pair[2] for pair in near_arm),
        0.5,
    )
    shoulder_up = max(
        bottom + height * 0.66,
        min(bottom + height * 0.76, shoulder_up),
    )
    wrist_up = _autorig_quantile(
        (pair[2] for pair in far_arm),
        0.5,
    )
    wrist_up = max(
        bottom + height * 0.54,
        min(bottom + height * 0.74, wrist_up),
    )
    elbow_up = shoulder_up * 0.48 + wrist_up * 0.52
    wrist_offset = max(
        shoulder_offset + height * 0.08,
        mirrored_reach - height * 0.045,
    )
    elbow_offset = shoulder_offset + (
        wrist_offset - shoulder_offset
    ) * 0.52

    foot = [coordinate for coordinate in projected if normalized_up(coordinate) <= 0.14]
    front_extent = _autorig_quantile((coordinate[1] - center_depth for coordinate in foot), 0.98)
    if front_extent < height * 0.04:
        _autorig_raise(
            object_names,
            "ambiguous humanoid geometry: oriented feet lack forward extent",
            height=height,
        )
    foot_reach = max(
        height * 0.08,
        min(height * 0.18, front_extent),
    )

    axial_confidence = min(confidence, proportion_score * 0.85 + 0.15)
    arm_confidence = min(confidence, symmetry_score * 0.55 + reach_score * 0.45)
    leg_confidence = min(confidence, leg_score * 0.85 + 0.15)
    head_confidence = min(confidence, head_score * 0.75 + 0.25)
    landmark_values = [
        ("ground", center_lateral, center_depth, bottom, axial_confidence, len(lower), "robust lower extent"),
        ("pelvis", center_lateral, center_depth, bottom + height * 0.49, axial_confidence, len(torso), "central torso axis"),
        ("waist", center_lateral, center_depth, bottom + height * 0.58, axial_confidence, len(torso), "central torso axis"),
        ("chest", center_lateral, center_depth, bottom + height * 0.70, axial_confidence, len(torso), "central torso axis"),
        ("neck", center_lateral, center_depth, bottom + height * 0.81, head_confidence, len(head), "compact upper mass"),
        ("head_base", center_lateral, center_depth, bottom + height * 0.84, head_confidence, len(head), "compact upper mass"),
        ("head_top", center_lateral, center_depth, top, head_confidence, len(head), "robust upper extent"),
    ]
    for suffix, sign in (("L", 1.0), ("R", -1.0)):
        landmark_values.extend(
            (
                (f"shoulder.{suffix}", center_lateral + sign * shoulder_offset, arm_depth, shoulder_up, arm_confidence, len(paired_arm), "mirrored paired shoulder support"),
                (f"elbow.{suffix}", center_lateral + sign * elbow_offset, arm_depth, elbow_up, arm_confidence, len(paired_arm), "mirrored paired upper-limb reach"),
                (f"wrist.{suffix}", center_lateral + sign * wrist_offset, arm_depth, wrist_up, arm_confidence, len(far_arm), "mirrored paired wrist reach"),
                (f"hand_tip.{suffix}", center_lateral + sign * mirrored_reach, arm_depth, wrist_up, arm_confidence, len(far_arm), "mirrored conservative hand extent"),
                (f"hip.{suffix}", center_lateral + sign * leg_offset, center_depth, bottom + height * 0.49, leg_confidence, len(lower), "mirrored lower-body support"),
                (f"knee.{suffix}", center_lateral + sign * leg_offset, center_depth, bottom + height * 0.27, leg_confidence, len(lower), "mirrored lower-body support"),
                (f"ankle.{suffix}", center_lateral + sign * leg_offset, center_depth, bottom + height * 0.055, leg_confidence, len(foot), "mirrored foot support"),
                (f"toe.{suffix}", center_lateral + sign * leg_offset, center_depth + foot_reach, bottom + height * 0.035, leg_confidence, len(foot), "mirrored anatomical front-foot extent"),
            )
        )

    landmarks = tuple(
        LandmarkDiagnostic(
            name=name,
            position=_autorig_world_position(lateral, depth, up, lateral_value, depth_value, up_value),
            confidence=_autorig_clamp(landmark_confidence),
            sample_count=int(sample_count),
            detail=detail,
        )
        for name, lateral_value, depth_value, up_value, landmark_confidence, sample_count, detail in landmark_values
    )
    messages = [
        f"inferred {len(landmarks)} landmarks from {len(ordered_meshes)} mesh object(s)",
        f"orientation source: {orientation_detail}",
    ]
    messages.append(f"arm depth source: {arm_depth_source}")
    if symmetry_score < 0.80:
        messages.append("bilateral support is asymmetric; the shorter supported side was mirrored")
    diagnostics = AutoRigDiagnostics(
        accepted=True,
        confidence=confidence,
        height=height,
        symmetry_score=symmetry_score,
        proportion_score=proportion_score,
        object_names=object_names,
        landmarks=landmarks,
        messages=tuple(messages),
    )
    threshold = _autorig_clamp(min_confidence)
    if confidence < threshold:
        reason = f"ambiguous humanoid geometry: confidence {confidence:.3f} is below required {threshold:.3f}"
        raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
    return diagnostics


def _autorig_point_segment_distance(point, head, tail):
    segment = tail - head
    length_squared = segment.length_squared
    if length_squared <= 1.0e-20:
        return (point - head).length
    factor = _autorig_clamp((point - head).dot(segment) / length_squared)
    return (point - (head + segment * factor)).length


def _autorig_normalize_weights(weights, max_influences):
    finite = [
        (name, float(weight))
        for name, weight in weights.items()
        if math.isfinite(float(weight)) and float(weight) > 1.0e-12
    ]
    finite.sort(key=lambda item: (-item[1], item[0]))
    finite = finite[:max_influences]
    total = sum(weight for _name, weight in finite)
    if total <= 1.0e-12:
        return {}
    return {name: weight / total for name, weight in finite}


def _autorig_bone_segments(diagnostics):
    landmarks = {
        landmark.name: Vector(landmark.position)
        for landmark in diagnostics.landmarks
    }
    segments = []
    for name, _parent, head_name, tail_name, deform, _mirror in AUTORIG_BONE_TEMPLATE:
        if not deform:
            continue
        head = landmarks[head_name]
        tail = landmarks[tail_name]
        length = (tail - head).length
        if not math.isfinite(length) or length <= diagnostics.height * 1.0e-6:
            reason = f"auto-rig template produced degenerate bone '{name}'"
            raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
        if name.startswith(("hand.", "foot.")):
            radius = max(diagnostics.height * 0.035, length * 0.90)
        elif "." in name or name in {"neck", "head"}:
            radius = max(diagnostics.height * 0.04, length * 0.62)
        else:
            radius = max(diagnostics.height * 0.06, length * 0.72)
        segments.append((name, head, tail, radius))
    return tuple(segments)


def _autorig_seed_mesh_weights(obj, segments, max_influences):
    matrix = obj.matrix_world
    assignments = []
    for vertex in obj.data.vertices:
        point = matrix @ vertex.co
        weighted = {}
        nearest = None
        for name, head, tail, radius in segments:
            distance = _autorig_point_segment_distance(point, head, tail)
            if nearest is None or (distance, name) < (nearest[0], nearest[1]):
                nearest = (distance, name)
            if distance <= radius:
                falloff = 1.0 - distance / radius
                weighted[name] = falloff * falloff + 1.0e-8
        if not weighted:
            weighted[nearest[1]] = 1.0
        assignments.append(_autorig_normalize_weights(weighted, max_influences))
    return assignments


def _autorig_smooth_mesh_weights(obj, assignments, iterations, max_influences):
    neighbors = [set() for _vertex in obj.data.vertices]
    for edge in obj.data.edges:
        first, second = edge.vertices
        neighbors[first].add(second)
        neighbors[second].add(first)
    current = assignments
    for _iteration in range(iterations):
        smoothed = []
        for vertex_index, weights in enumerate(current):
            combined = {name: weight * 0.65 for name, weight in weights.items()}
            adjacent = sorted(neighbors[vertex_index])
            if adjacent:
                scale = 0.35 / len(adjacent)
                for neighbor_index in adjacent:
                    for name, weight in current[neighbor_index].items():
                        combined[name] = combined.get(name, 0.0) + weight * scale
            normalized = _autorig_normalize_weights(combined, max_influences)
            smoothed.append(normalized if normalized else dict(weights))
        current = smoothed
    return current


def _autorig_ensure_bone_coverage(meshes, assignments_by_mesh, segments, max_influences, diagnostics):
    counts = {name: 0 for name, _head, _tail, _radius in segments}
    for assignments in assignments_by_mesh:
        for weights in assignments:
            for name in weights:
                counts[name] += 1
    reserved = set()
    for name, head, tail, _radius in segments:
        if counts[name] > 0:
            continue
        candidates = []
        for mesh_index, obj in enumerate(meshes):
            matrix = obj.matrix_world
            for vertex in obj.data.vertices:
                distance = _autorig_point_segment_distance(matrix @ vertex.co, head, tail)
                candidates.append((distance, obj.name, vertex.index, mesh_index))
        candidates.sort()
        inserted = False
        for _distance, _object_name, vertex_index, mesh_index in candidates:
            key = (mesh_index, vertex_index)
            if key in reserved:
                continue
            weights = assignments_by_mesh[mesh_index][vertex_index]
            removable = [
                existing
                for existing in weights
                if counts[existing] > 1
            ]
            if len(weights) >= max_influences and not removable:
                continue
            if len(weights) >= max_influences:
                victim = min(removable, key=lambda existing: (weights[existing], existing))
                del weights[victim]
                counts[victim] -= 1
            weights[name] = max(0.20, min(weights.values(), default=0.20))
            assignments_by_mesh[mesh_index][vertex_index] = _autorig_normalize_weights(
                weights,
                max_influences,
            )
            counts[name] += 1
            reserved.add(key)
            inserted = True
            break
        if not inserted:
            reason = f"auto-rig could not establish deform coverage for bone '{name}'"
            raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
    missing = tuple(sorted(name for name, count in counts.items() if count <= 0))
    if missing:
        reason = f"auto-rig deform coverage is incomplete: {', '.join(missing)}"
        raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))


def _autorig_compute_weights(meshes, diagnostics, smooth_iterations, max_influences):
    segments = _autorig_bone_segments(diagnostics)
    assignments = [
        _autorig_smooth_mesh_weights(
            obj,
            _autorig_seed_mesh_weights(obj, segments, max_influences),
            smooth_iterations,
            max_influences,
        )
        for obj in meshes
    ]
    _autorig_ensure_bone_coverage(
        meshes,
        assignments,
        segments,
        max_influences,
        diagnostics,
    )
    for obj, mesh_assignments in zip(meshes, assignments):
        if len(mesh_assignments) != len(obj.data.vertices):
            reason = f"auto-rig weight count mismatch for '{obj.name}'"
            raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
        for weights in mesh_assignments:
            total = sum(weights.values())
            if (
                not weights
                or len(weights) > max_influences
                or not math.isfinite(total)
                or abs(total - 1.0) > 1.0e-6
                or any(not math.isfinite(value) or value <= 0.0 for value in weights.values())
            ):
                reason = f"auto-rig produced invalid normalized weights for '{obj.name}'"
                raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
    return tuple(assignments)


def _autorig_preflight_targets(meshes, diagnostics):
    deform_names = {record[0] for record in AUTORIG_BONE_TEMPLATE if record[4]}
    data_owners = {}
    for obj in meshes:
        data_pointer = int(obj.data.as_pointer())
        previous_owner = data_owners.get(data_pointer)
        if previous_owner is not None:
            reason = (
                f"meshes '{previous_owner}' and '{obj.name}' share one mesh "
                "datablock; make data single-user before auto-rigging"
            )
            raise AutoRigRefusal(
                reason,
                _autorig_rejected_copy(diagnostics, reason),
            )
        data_owners[data_pointer] = obj.name
        if any(modifier.type == 'ARMATURE' for modifier in obj.modifiers):
            reason = f"mesh '{obj.name}' already has an armature; use rig transfer instead of auto-rig"
            raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))
        collisions = tuple(sorted(group.name for group in obj.vertex_groups if group.name in deform_names))
        if collisions:
            reason = f"mesh '{obj.name}' already has auto-rig deform groups: {', '.join(collisions)}"
            raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason))


def _autorig_capture_state(context):
    active = context.view_layer.objects.active
    return _AutoRigContextState(
        active=active,
        selected=tuple(context.selected_objects),
        mode=active.mode if active is not None else 'OBJECT',
        frame=int(context.scene.frame_current),
        subframe=float(context.scene.frame_subframe),
    )


def _autorig_force_object_mode():
    active = bpy.context.view_layer.objects.active
    if active is not None and active.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode='OBJECT')


def _autorig_restore_state(context, state):
    _autorig_force_object_mode()
    for obj in context.view_layer.objects:
        obj.select_set(False)
    for obj in state.selected:
        current = context.view_layer.objects.get(obj.name)
        if current == obj:
            obj.select_set(True)
    active = None
    if state.active is not None:
        current = context.view_layer.objects.get(state.active.name)
        if current == state.active:
            active = state.active
    context.view_layer.objects.active = active
    context.scene.frame_set(state.frame, subframe=state.subframe)
    if active is not None and state.mode != 'OBJECT':
        bpy.ops.object.mode_set(mode=state.mode)


def _autorig_diagnostics_json(diagnostics):
    payload = {
        "version": _AUTORIG_TEMPLATE_VERSION,
        "accepted": diagnostics.accepted,
        "confidence": round(diagnostics.confidence, 6),
        "height": round(diagnostics.height, 6),
        "symmetry_score": round(diagnostics.symmetry_score, 6),
        "proportion_score": round(diagnostics.proportion_score, 6),
        "objects": list(diagnostics.object_names),
        "messages": list(diagnostics.messages),
        "landmarks": [
            {
                "name": landmark.name,
                "position": [round(value, 6) for value in landmark.position],
                "confidence": round(landmark.confidence, 6),
                "sample_count": landmark.sample_count,
                "detail": landmark.detail,
            }
            for landmark in diagnostics.landmarks
        ],
    }
    return json.dumps(payload, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _autorig_create_armature(context, name, diagnostics):
    armature_data = None
    armature = None
    try:
        armature_data = bpy.data.armatures.new(f"{name}_Data")
        armature = bpy.data.objects.new(name, armature_data)
        context.scene.collection.objects.link(armature)
        armature.show_in_front = True
        armature[_AUTORIG_DIAGNOSTICS_PROP] = _autorig_diagnostics_json(diagnostics)
        armature["gr2_autorig_template_version"] = _AUTORIG_TEMPLATE_VERSION
        for obj in context.view_layer.objects:
            obj.select_set(False)
        armature.select_set(True)
        context.view_layer.objects.active = armature
        bpy.ops.object.mode_set(mode='EDIT')
        landmarks = {
            landmark.name: Vector(landmark.position)
            for landmark in diagnostics.landmarks
        }
        up_axis = (landmarks["head_top"] - landmarks["ground"]).normalized()
        lateral_axis = (
            landmarks["shoulder.L"] - landmarks["shoulder.R"]
        )
        lateral_axis -= up_axis * lateral_axis.dot(up_axis)
        lateral_axis.normalize()
        front_axis = up_axis.cross(lateral_axis).normalized()
        edit_bones = {}
        for bone_name, _parent_name, head_name, tail_name, deform, _mirror in AUTORIG_BONE_TEMPLATE:
            bone = armature_data.edit_bones.new(bone_name)
            bone.head = landmarks[head_name]
            bone.tail = landmarks[tail_name]
            bone.use_deform = deform
            edit_bones[bone_name] = bone
        for bone_name, parent_name, head_name, _tail_name, _deform, _mirror in AUTORIG_BONE_TEMPLATE:
            if parent_name is None:
                continue
            bone = edit_bones[bone_name]
            parent = edit_bones[parent_name]
            bone.parent = parent
            parent_tail_name = next(
                record[3]
                for record in AUTORIG_BONE_TEMPLATE
                if record[0] == parent_name
            )
            if head_name == parent_tail_name:
                bone.use_connect = True
        # Anatomical roll convention: axial and leg bones expose local Z toward
        # the character front; arms, hands, and feet expose local Z toward up.
        # The same transformed landmark frame drives mirrored counterparts.
        front_roll_bones = {
            "root",
            "pelvis",
            "spine",
            "chest",
            "neck",
            "head",
            "thigh.L",
            "shin.L",
            "thigh.R",
            "shin.R",
        }
        for bone_name, bone in edit_bones.items():
            reference = (
                front_axis
                if bone_name in front_roll_bones
                else up_axis
            )
            bone.align_roll(reference)
        bpy.ops.object.mode_set(mode='OBJECT')
        return armature
    except Exception:
        try:
            _autorig_force_object_mode()
        except Exception:
            pass
        if armature is not None:
            try:
                bpy.data.objects.remove(armature, do_unlink=True)
            except (ReferenceError, RuntimeError):
                pass
        if armature_data is not None and armature_data.users == 0:
            try:
                bpy.data.armatures.remove(armature_data)
            except (ReferenceError, RuntimeError):
                pass
        raise


def _autorig_verify_armature(armature, diagnostics):
    expected = {record[0] for record in AUTORIG_BONE_TEMPLATE}
    actual = set(armature.data.bones.keys())
    if actual != expected or not _autorig_finite_matrix(armature.matrix_world):
        raise ValueError("generated armature has missing bones or a non-finite object matrix")
    for bone in armature.data.bones:
        if bone.length <= diagnostics.height * 1.0e-6 or not _autorig_finite_matrix(bone.matrix_local):
            raise ValueError(f"generated bone '{bone.name}' has a degenerate or non-finite rest matrix")


def _autorig_apply_weights(meshes, assignments_by_mesh, armature, created_groups, created_modifiers):
    deform_names = [record[0] for record in AUTORIG_BONE_TEMPLATE if record[4]]
    for obj, assignments in zip(meshes, assignments_by_mesh):
        groups = {}
        for bone_name in deform_names:
            group = obj.vertex_groups.new(name=bone_name)
            created_groups.append((obj, bone_name))
            groups[bone_name] = group
        for vertex_index, weights in enumerate(assignments):
            for bone_name, weight in weights.items():
                groups[bone_name].add((vertex_index,), weight, 'REPLACE')
        modifier = obj.modifiers.new(name="GR2 Humanoid Auto-Rig", type='ARMATURE')
        created_modifiers.append((obj, modifier))
        modifier.object = armature
        modifier.use_vertex_groups = True
        modifier.use_deform_preserve_volume = True


def _autorig_verify_deform_coverage(meshes, armature):
    deform_names = {record[0] for record in AUTORIG_BONE_TEMPLATE if record[4]}
    covered = set()
    for obj in meshes:
        modifiers = [modifier for modifier in obj.modifiers if modifier.type == 'ARMATURE' and modifier.object == armature]
        if len(modifiers) != 1:
            raise ValueError(f"mesh '{obj.name}' does not have exactly one generated armature modifier")
        for vertex in obj.data.vertices:
            total = 0.0
            influences = 0
            for assignment in vertex.groups:
                group_name = obj.vertex_groups[assignment.group].name
                if group_name not in deform_names:
                    continue
                weight = float(assignment.weight)
                if not math.isfinite(weight) or weight <= 0.0:
                    raise ValueError(f"mesh '{obj.name}' has a non-finite deform weight")
                total += weight
                influences += 1
                covered.add(group_name)
            if influences == 0 or influences > _AUTORIG_MAX_INFLUENCES or abs(total - 1.0) > 1.0e-5:
                raise ValueError(f"mesh '{obj.name}' has an uncovered or unnormalized vertex")
    missing = tuple(sorted(deform_names - covered))
    if missing:
        raise ValueError(f"generated deform groups have no vertex coverage: {', '.join(missing)}")


def _autorig_rollback(armature, created_groups, created_modifiers):
    try:
        _autorig_force_object_mode()
    except Exception:
        pass
    for obj, modifier in reversed(created_modifiers):
        try:
            obj.modifiers.remove(modifier)
        except Exception:
            pass
    for obj, group_name in reversed(created_groups):
        try:
            group = obj.vertex_groups.get(group_name)
            if group is not None:
                obj.vertex_groups.remove(group)
        except Exception:
            pass
    if armature is not None:
        try:
            armature_data = armature.data
            bpy.data.objects.remove(armature, do_unlink=True)
            if armature_data.users == 0:
                bpy.data.armatures.remove(armature_data)
        except Exception:
            pass


def build_humanoid_autorig(
    context,
    meshes,
    *,
    name="GR2 Humanoid Rig",
    smooth_iterations=2,
    min_confidence=_AUTORIG_DEFAULT_CONFIDENCE,
    max_influences=_AUTORIG_MAX_INFLUENCES,
):
    """Create a standalone humanoid armature or refuse without scene damage."""

    ordered_meshes = _autorig_sorted_meshes(meshes)
    diagnostics = None
    try:
        diagnostics = infer_humanoid_landmarks(
            ordered_meshes,
            min_confidence=min_confidence,
        )
        _autorig_preflight_targets(ordered_meshes, diagnostics)
        iterations = max(0, min(10, int(smooth_iterations)))
        influence_limit = max(1, min(_AUTORIG_MAX_INFLUENCES, int(max_influences)))
        assignments = _autorig_compute_weights(
            ordered_meshes,
            diagnostics,
            iterations,
            influence_limit,
        )
    except AutoRigRefusal:
        raise
    except Exception as exc:
        reason = f"auto-rig refused before changing the scene: {exc}"
        rejected = (
            _autorig_rejected_copy(diagnostics, reason)
            if diagnostics is not None
            else _autorig_empty_diagnostics(
                (obj.name for obj in ordered_meshes),
                reason,
            )
        )
        raise AutoRigRefusal(reason, rejected) from exc

    state = _autorig_capture_state(context)
    armature = None
    created_groups = []
    created_modifiers = []
    failure = None
    try:
        _autorig_force_object_mode()
        armature = _autorig_create_armature(context, str(name).strip() or "GR2 Humanoid Rig", diagnostics)
        _autorig_verify_armature(armature, diagnostics)
        _autorig_apply_weights(
            ordered_meshes,
            assignments,
            armature,
            created_groups,
            created_modifiers,
        )
        _autorig_verify_deform_coverage(ordered_meshes, armature)
    except Exception as exc:
        failure = exc
        _autorig_rollback(armature, created_groups, created_modifiers)
        armature = None

    try:
        _autorig_restore_state(context, state)
    except Exception as exc:
        _autorig_rollback(armature, created_groups, created_modifiers)
        try:
            _autorig_restore_state(context, state)
        except Exception as retry_exc:
            reason = (
                "auto-rig refused after state restoration failed twice: "
                f"{exc}; retry after rollback: {retry_exc}"
            )
            raise AutoRigRefusal(
                reason,
                _autorig_rejected_copy(diagnostics, reason),
            ) from retry_exc
        reason = f"auto-rig refused and rolled back after state restoration failed: {exc}"
        raise AutoRigRefusal(
            reason,
            _autorig_rejected_copy(diagnostics, reason),
        ) from exc

    if failure is not None:
        reason = f"auto-rig refused and rolled back all scene changes: {failure}"
        raise AutoRigRefusal(reason, _autorig_rejected_copy(diagnostics, reason)) from failure
    return armature, diagnostics


GR2_OT_generate_humanoid_autorig = None
if bpy is not None:
    class GR2_OT_generate_humanoid_autorig(bpy.types.Operator):
        """Fit and weight a standalone humanoid rig from selected meshes."""

        bl_idname = "gr2.generate_humanoid_autorig"
        bl_label = "Generate Humanoid Auto-Rig"
        bl_description = "Create a standalone mirrored humanoid rig; ambiguous geometry is refused"
        bl_options = {'REGISTER', 'UNDO'}

        armature_name: bpy.props.StringProperty(
            name="Armature Name",
            default="GR2 Humanoid Rig",
        )
        smooth_iterations: bpy.props.IntProperty(
            name="Weight Smoothing",
            default=2,
            min=0,
            max=10,
        )
        min_confidence: bpy.props.FloatProperty(
            name="Minimum Confidence",
            default=_AUTORIG_DEFAULT_CONFIDENCE,
            min=0.0,
            max=1.0,
            precision=3,
        )

        @classmethod
        def poll(cls, context):
            return any(obj.type == 'MESH' for obj in context.selected_objects)

        def execute(self, context):
            meshes = tuple(sorted(
                (obj for obj in context.selected_objects if obj.type == 'MESH'),
                key=lambda obj: obj.name,
            ))
            try:
                armature, diagnostics = build_humanoid_autorig(
                    context,
                    meshes,
                    name=self.armature_name,
                    smooth_iterations=self.smooth_iterations,
                    min_confidence=self.min_confidence,
                )
            except AutoRigRefusal as exc:
                self.report({'ERROR'}, f"Humanoid auto-rig refused: {exc}")
                return {'CANCELLED'}
            self.report(
                {'INFO'},
                f"Created '{armature.name}' with confidence {diagnostics.confidence:.3f}",
            )
            return {'FINISHED'}

    # ``from __future__ import annotations`` keeps normal type hints importable
    # without Blender, so install Blender's deferred RNA properties explicitly.
    GR2_OT_generate_humanoid_autorig.__annotations__ = {
        "armature_name": StringProperty(
            name="Armature Name",
            default="GR2 Humanoid Rig",
        ),
        "smooth_iterations": IntProperty(
            name="Weight Smoothing",
            default=2,
            min=0,
            max=10,
        ),
        "min_confidence": FloatProperty(
            name="Minimum Confidence",
            default=_AUTORIG_DEFAULT_CONFIDENCE,
            min=0.0,
            max=1.0,
            precision=3,
        ),
    }


GR2_OT_transfer_model_rig = None
if bpy is not None:
    class GR2_OT_transfer_model_rig(bpy.types.Operator):
        bl_idname = "gr2.transfer_model_rig"
        bl_label = "Transfer Granny Rig"
        bl_description = "Transfer an armature and barycentric skin weights from a rigged source mesh"
        bl_options = {"REGISTER", "UNDO"}

        source_object: StringProperty(name="Source Mesh")
        target_object: StringProperty(name="Target Mesh")
        source_armature: StringProperty(name="Source Armature")
        armature_mode: EnumProperty(
            name="Armature",
            items=(
                ("COPY", "Copy", "Copy the source armature object and armature data"),
                ("REUSE", "Reuse", "Reuse the source armature object"),
            ),
            default="COPY",
        )
        armature_name: StringProperty(name="Copied Armature Name")
        overrides_json: StringProperty(
            name="Bone Overrides",
            description="JSON object mapping exact source bone names to exact target bone names",
            default="{}",
        )
        spatial_tolerance: FloatProperty(name="Spatial Tolerance", default=0.05, min=0.0)
        ambiguity_epsilon: FloatProperty(name="Ambiguity Epsilon", default=1.0e-6, min=0.0)
        max_influences: IntProperty(name="Maximum Influences", default=4, min=1, max=32)
        minimum_weight: FloatProperty(name="Minimum Weight", default=1.0e-5, min=0.0, max=1.0)
        fallback_bone: StringProperty(name="Fallback Bone")
        retarget_action: BoolProperty(name="Retarget Active Action", default=False)
        action_name: StringProperty(name="Action")

        @classmethod
        def poll(cls, context):
            active = context.view_layer.objects.active
            return active is not None and active.type == "MESH"

        def execute(self, context):
            target = bpy.data.objects.get(self.target_object) if self.target_object else context.view_layer.objects.active
            if target is None or target.type != "MESH":
                self.report({"ERROR"}, "Choose a target mesh")
                return {"CANCELLED"}
            source = bpy.data.objects.get(self.source_object) if self.source_object else None
            if self.source_object and source is None:
                self.report({"ERROR"}, f"Source mesh {self.source_object!r} does not exist")
                return {"CANCELLED"}
            if source is None:
                candidates = sorted(
                    (obj for obj in context.selected_objects if obj.type == "MESH" and obj is not target),
                    key=lambda obj: obj.name,
                )
                if len(candidates) != 1:
                    self.report({"ERROR"}, "Select exactly one source mesh in addition to the active target")
                    return {"CANCELLED"}
                source = candidates[0]
            if source.type != "MESH" or source is target:
                self.report({"ERROR"}, "Source and target must be distinct mesh objects")
                return {"CANCELLED"}

            explicit_armature = bpy.data.objects.get(self.source_armature) if self.source_armature else None
            action = bpy.data.actions.get(self.action_name) if self.action_name else None
            if self.source_armature and explicit_armature is None:
                self.report({"ERROR"}, f"Source armature {self.source_armature!r} does not exist")
                return {"CANCELLED"}
            if self.action_name and action is None:
                self.report({"ERROR"}, f"Action {self.action_name!r} does not exist")
                return {"CANCELLED"}
            try:
                overrides_value = json.loads(self.overrides_json or "{}")
                if not isinstance(overrides_value, dict) or not all(
                    isinstance(key, str) and isinstance(value, str)
                    for key, value in overrides_value.items()
                ):
                    raise ValueError("Bone Overrides must be a JSON object containing string-to-string entries")
                transfer = transfer_model_rig(
                    context,
                    source,
                    target,
                    source_armature=explicit_armature,
                    armature_mode=self.armature_mode,
                    overrides=overrides_value,
                    spatial_tolerance=self.spatial_tolerance,
                    ambiguity_epsilon=self.ambiguity_epsilon,
                    max_influences=self.max_influences,
                    minimum_weight=self.minimum_weight,
                    fallback_bone=self.fallback_bone or None,
                    retarget_action=self.retarget_action,
                    action=action,
                    armature_name=self.armature_name or None,
                )
            except (ValueError, RigTransferError) as exc:
                self.report({"ERROR"}, str(exc))
                return {"CANCELLED"}

            if transfer.bone_map.unmapped:
                self.report({"WARNING"}, transfer.bone_map.format_diagnostics())
            if transfer.weights.fallback_vertices:
                self.report(
                    {"WARNING"},
                    f"Fallback weights were required for {len(transfer.weights.fallback_vertices)} target vertices",
                )
            self.report(
                {"INFO"},
                f"Transferred {transfer.weights.transferred_vertex_count} vertices to {transfer.armature.name!r}; "
                f"pruned {transfer.weights.pruned_influence_count} influences",
            )
            return {"FINISHED"}

    GR2_OT_transfer_model_rig.__annotations__ = {
        "source_object": StringProperty(name="Source Mesh"),
        "target_object": StringProperty(name="Target Mesh"),
        "source_armature": StringProperty(name="Source Armature"),
        "armature_mode": EnumProperty(
            name="Armature",
            items=(
                ("COPY", "Copy", "Copy the source armature object and armature data"),
                ("REUSE", "Reuse", "Reuse the source armature object"),
            ),
            default="COPY",
        ),
        "armature_name": StringProperty(name="Copied Armature Name"),
        "overrides_json": StringProperty(
            name="Bone Overrides",
            description="JSON object mapping exact source bone names to exact target bone names",
            default="{}",
        ),
        "spatial_tolerance": FloatProperty(name="Spatial Tolerance", default=0.05, min=0.0),
        "ambiguity_epsilon": FloatProperty(name="Ambiguity Epsilon", default=1.0e-6, min=0.0),
        "max_influences": IntProperty(name="Maximum Influences", default=4, min=1, max=32),
        "minimum_weight": FloatProperty(name="Minimum Weight", default=1.0e-5, min=0.0, max=1.0),
        "fallback_bone": StringProperty(name="Fallback Bone"),
        "retarget_action": BoolProperty(name="Retarget Active Action", default=False),
        "action_name": StringProperty(name="Action"),
    }


CLASSES = tuple(
    cls
    for cls in (GR2_OT_transfer_model_rig, GR2_OT_generate_humanoid_autorig)
    if cls is not None
)

__all__ = [
    "MATCH_OVERRIDE",
    "MATCH_NORMALIZED_EXACT",
    "MATCH_HIERARCHY_ALIAS",
    "MATCH_SPATIAL",
    "BoneSpec",
    "BoneMatch",
    "BoneMapDiagnostic",
    "BoneMapResult",
    "RigTransferError",
    "RigStateRestoreError",
    "SurfaceWeightTransferResult",
    "RigTransferResult",
    "normalize_bone_name",
    "map_bones",
    "transfer_surface_weights",
    "transfer_model_rig",
    "AUTORIG_BONE_TEMPLATE",
    "LandmarkDiagnostic",
    "AutoRigDiagnostics",
    "AutoRigRefusal",
    "infer_humanoid_landmarks",
    "build_humanoid_autorig",
    "GR2_OT_generate_humanoid_autorig",
    "GR2_OT_transfer_model_rig",
    "CLASSES",
]
