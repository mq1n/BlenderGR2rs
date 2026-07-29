"""Compact production controls for GR2 customization, rigging, and MDATR.

The customization UI keeps only selection and edit-buffer state in RNA.  The
canonical values remain in :mod:`gr2_customization`'s versioned ID-property
payload and its explicit export-platform override properties.
"""

import copy
import hashlib
import json
import math
from pathlib import Path

import bpy
from bpy.props import BoolProperty, EnumProperty, FloatProperty, PointerProperty, StringProperty

from . import gr2_customization
from . import gr2_mdatr_operators


__all__ = [
    "GR2_PG_production_customization",
    "GR2_OT_customization_filter_members",
    "GR2_OT_customization_edit_member",
    "GR2_OT_customization_apply_member",
    "GR2_OT_customization_reset_member",
    "GR2_OT_customization_edit_platform",
    "GR2_OT_customization_apply_platform",
    "GR2_OT_customization_reset_platform",
    "GR2_PT_object_customization",
    "GR2_PT_object_rigging",
    "GR2_PT_object_mdatr",
    "GR2_PT_data_customization",
    "GR2_PT_data_rigging",
    "GR2_PT_data_mdatr",
    "customization_ui_state",
    "resolve_customization_ui_owner",
    "register_properties",
    "unregister_properties",
    "CLASSES",
]


_UI_PROPERTY = "gr2_production_customization"
_UI_NONE = "__NONE__"
_UI_TRUNCATED = "__TRUNCATED__"
_UI_MEMBER_LIMIT = 1024
_EDITABLE_KINDS = frozenset(("bool", "signed", "unsigned", "real", "string"))
_ENUM_TEXT_CACHE = {}
_OWNER_INDEX = {}
_MEMBER_ENTRY_CACHE = {}
_MEMBER_CACHE_LIMIT = 8

_MDAT_R_STATE = gr2_mdatr_operators._COLLECTION_STATE_KEY
_MDAT_R_COLLISION = gr2_mdatr_operators._COLLISION_META_KEY
_MDAT_R_HEIGHT = gr2_mdatr_operators._HEIGHT_META_KEY
_MDAT_R_VALIDATION = gr2_mdatr_operators._VALIDATION_REPORT_KEY
_MDAT_R_ISOLATION = gr2_mdatr_operators._ISOLATION_STATE_KEY


def _enum_text(value):
    text = str(value)
    return _ENUM_TEXT_CACHE.setdefault(text, text)


def _clip(value, limit=96):
    text = str(value or "")
    if len(text) <= limit:
        return text
    head = max(1, (limit - 3) // 2)
    return f"{text[:head]}...{text[-(limit - head - 3):]}"


def _stable_key(prefix, *parts):
    encoded = "\0".join(str(part) for part in parts).encode("utf-8", errors="surrogatepass")
    digest = hashlib.blake2s(encoded, digest_size=10).hexdigest()
    return f"{prefix}_{digest}"


def _id_get(owner, key, default=None):
    if owner is None:
        return default
    try:
        return owner.get(key, default)
    except (AttributeError, TypeError, RuntimeError):
        return default


def _id_has(owner, key):
    marker = object()
    return _id_get(owner, key, marker) is not marker


def _owner_has_customization(owner):
    return _id_has(owner, gr2_customization.CUSTOMIZATION_PROPERTY) or any(
        _id_has(owner, key)
        for key in (
            gr2_customization.EXPORT_POINTER_SIZE_PROPERTY,
            gr2_customization.EXPORT_LITTLE_ENDIAN_PROPERTY,
            gr2_customization.EXPORT_COMPRESSION_PROPERTY,
        )
    )


def _rna_identifier(value):
    return str(getattr(getattr(value, "bl_rna", None), "identifier", type(value).__name__))


def _owner_name(value):
    return str(getattr(value, "name_full", None) or getattr(value, "name", None) or "Unnamed")


def _owner_identity(value):
    kind = _rna_identifier(value)
    name = _owner_name(value)
    if kind == "Bone":
        owner_data = getattr(value, "id_data", None)
        data_name = _owner_name(owner_data)
        library = getattr(owner_data, "library", None)
    else:
        data_name = ""
        library = getattr(value, "library", None)
    library_path = str(getattr(library, "filepath", "") or "")
    return kind, data_name, name, library_path


def _owner_key(value):
    return _stable_key("O", *_owner_identity(value))


def _iter_material_images(material):
    if material is None or not bool(getattr(material, "use_nodes", False)):
        return
    node_tree = getattr(material, "node_tree", None)
    for node in getattr(node_tree, "nodes", ()) or ():
        image = getattr(node, "image", None)
        if image is not None and _owner_has_customization(image):
            yield image


def _iter_context_owners(context):
    obj = getattr(context, "object", None) or getattr(context, "active_object", None)
    if obj is not None:
        yield obj
        data = getattr(obj, "data", None)
        if data is not None:
            yield data
        for collection in getattr(obj, "users_collection", ()) or ():
            yield collection
        for slot in getattr(obj, "material_slots", ()) or ():
            material = getattr(slot, "material", None)
            if material is not None:
                yield material
                yield from _iter_material_images(material)
        animation_data = getattr(obj, "animation_data", None)
        action = getattr(animation_data, "action", None)
        if action is not None:
            yield action

    active_material = getattr(obj, "active_material", None) if obj is not None else None
    if active_material is not None:
        yield active_material
        yield from _iter_material_images(active_material)

    collection = getattr(context, "collection", None)
    if collection is not None:
        yield collection

    active_bone = getattr(context, "active_bone", None)
    if active_bone is None:
        pose_bone = getattr(context, "active_pose_bone", None)
        active_bone = getattr(pose_bone, "bone", None)
    if active_bone is not None:
        yield active_bone


def _iter_persisted_owners():
    data = getattr(bpy, "data", None)
    if data is None:
        return
    for collection_name in (
        "collections",
        "objects",
        "meshes",
        "armatures",
        "materials",
        "images",
        "actions",
    ):
        for owner in getattr(data, collection_name, ()) or ():
            if _owner_has_customization(owner):
                yield owner
    for armature in getattr(data, "armatures", ()) or ():
        for bone in getattr(armature, "bones", ()) or ():
            if _owner_has_customization(bone):
                yield bone


def _owner_paths(owner):
    try:
        return tuple(association.path for association in gr2_customization.owner_associations(owner))
    except (gr2_customization.CustomizationError, TypeError, ValueError):
        return ()


def _owner_entries(context):
    entries = {}

    def add(owner, priority):
        if owner is None:
            return
        key = _owner_key(owner)
        if key in entries and entries[key][4] <= priority:
            return
        paths = _owner_paths(owner)
        kind = _rna_identifier(owner).replace("ID", "").replace("Data", " Data")
        semantic = ", ".join(paths[:2])
        if len(paths) > 2:
            semantic = f"{semantic}, +{len(paths) - 2}"
        label = f"{semantic} — {_owner_name(owner)}" if semantic else f"{kind} — {_owner_name(owner)}"
        description = semantic or f"{kind} owner; export platform overrides can be stored here"
        entries[key] = (key, owner, label, description, priority)

    for owner in _iter_context_owners(context):
        add(owner, 0)
    for owner in _iter_persisted_owners():
        add(owner, 1)

    return tuple(
        sorted(
            entries.values(),
            key=lambda entry: (entry[4], entry[2].casefold(), entry[0]),
        )
    )


def _owner_enum_items(_state, context):
    entries = _owner_entries(context)
    _OWNER_INDEX.clear()
    _OWNER_INDEX.update((key, owner) for key, owner, _label, _description, _priority in entries)
    items = [
        (
            _enum_text(_UI_NONE),
            _enum_text("Select owner"),
            _enum_text("Choose a Blender owner carrying GR2 customization data"),
        )
    ]
    for key, _owner, label, description, _priority in entries:
        items.append((_enum_text(key), _enum_text(_clip(label)), _enum_text(_clip(description, 240))))
    return tuple(items)


def _indexed_owner(owner_key):
    owner = _OWNER_INDEX.get(owner_key)
    if owner is None:
        return None
    try:
        if _owner_key(owner) == owner_key:
            return owner
    except (AttributeError, ReferenceError, RuntimeError, TypeError):
        pass
    _OWNER_INDEX.pop(owner_key, None)
    return None


def resolve_customization_ui_owner(context, owner_key=None):
    """Resolve the saved owner directly; global indexing only feeds its enum."""
    if owner_key is None:
        state = customization_ui_state(context)
        owner_key = getattr(state, "owner_key", _UI_NONE) if state is not None else _UI_NONE
    if not owner_key or owner_key == _UI_NONE:
        return None
    owner = _indexed_owner(owner_key)
    if owner is not None:
        return owner
    for candidate in _iter_context_owners(context):
        try:
            if _owner_key(candidate) == owner_key:
                return candidate
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
    return None


def _metadata_entries(owner):
    if owner is None:
        return (), None
    payload = gr2_customization.payload_from_owner(owner)
    if payload is None:
        return (), None
    entries = tuple(
        (
            _stable_key("M", path),
            path,
            _clip(path.removesuffix(".extended_data"), 88),
        )
        for path in sorted(payload.reflected_metadata)
    )
    return entries, payload


def _metadata_enum_items(state, context):
    owner = resolve_customization_ui_owner(context, getattr(state, "owner_key", _UI_NONE))
    try:
        entries, _payload = _metadata_entries(owner)
    except (gr2_customization.CustomizationError, TypeError, ValueError):
        entries = ()
    items = [
        (
            _enum_text(_UI_NONE),
            _enum_text("Select metadata slot"),
            _enum_text("Choose one versioned reflected metadata slot"),
        )
    ]
    items.extend(
        (_enum_text(key), _enum_text(label), _enum_text(path))
        for key, path, label in entries
    )
    return tuple(items)


def _resolve_metadata(payload, metadata_key):
    if payload is None or not metadata_key or metadata_key == _UI_NONE:
        return None
    for path in sorted(payload.reflected_metadata):
        if _stable_key("M", path) == metadata_key:
            return path
    return None


def _value_summary(node):
    kind = str(node.get("kind", "invalid")) if isinstance(node, dict) else "invalid"
    if not isinstance(node, dict):
        return "Invalid reflected value"
    if kind == "null":
        return "Null"
    value = node.get("value")
    if kind == "string":
        return _clip(repr(value), 120)
    if kind == "array":
        return f"{len(value) if isinstance(value, list) else 0} item(s)"
    if kind == "object":
        return f"{len(value) if isinstance(value, dict) else 0} member(s)"
    if kind == "typed_variant":
        return "Typed variant"
    return _clip(value, 120)


def _member_key(metadata_path, logical_tokens):
    encoded = json.dumps(list(logical_tokens), ensure_ascii=False, separators=(",", ":"))
    return _stable_key("V", metadata_path, encoded)


def _iter_member_entries(metadata_path, root):
    def visit(node, logical_tokens, set_tokens, label):
        kind = str(node.get("kind", "invalid")) if isinstance(node, dict) else "invalid"
        value = node.get("value") if isinstance(node, dict) else None
        if kind == "object" and isinstance(value, dict) and value:
            for name, child in value.items():
                child_label = f"{label}.{name}" if label else str(name)
                child_set_tokens = None if set_tokens is None else (*set_tokens, str(name))
                yield from visit(
                    child,
                    (*logical_tokens, str(name)),
                    child_set_tokens,
                    child_label,
                )
            return
        if kind == "array" and isinstance(value, list) and value:
            for index, child in enumerate(value):
                child_label = f"{label}[{index}]" if label else f"[{index}]"
                child_set_tokens = None if set_tokens is None else (*set_tokens, index)
                yield from visit(
                    child,
                    (*logical_tokens, index),
                    child_set_tokens,
                    child_label,
                )
            return
        if kind == "typed_variant" and isinstance(value, dict):
            inner = value.get("value")
            if isinstance(inner, dict):
                variant_label = f"{label}.<typed variant>" if label else "<typed variant>"
                yield from visit(
                    inner,
                    (*logical_tokens, "<typed_variant>"),
                    None,
                    variant_label,
                )
                return

        display = label or "(value)"
        summary = _value_summary(node)
        description = f"{kind}: {summary}"
        key = _member_key(metadata_path, logical_tokens)
        yield (key, tuple(logical_tokens), set_tokens, node, display, kind, description)

    yield from visit(root, (), (), "")
def _payload_digest(owner):
    raw = _id_get(owner, gr2_customization.CUSTOMIZATION_PROPERTY, "")
    if isinstance(raw, bytes):
        encoded = raw
    else:
        encoded = str(raw or "").encode("utf-8", errors="surrogatepass")
    return hashlib.blake2s(encoded, digest_size=16).hexdigest()


def _cached_member_entries(owner, payload, metadata_path):
    cache_key = (_owner_key(owner), metadata_path, _payload_digest(owner))
    cached = _MEMBER_ENTRY_CACHE.pop(cache_key, None)
    if cached is not None:
        _MEMBER_ENTRY_CACHE[cache_key] = cached
        return cached

    variant = payload.reflected_metadata.get(metadata_path, {})
    root = variant.get("values") if isinstance(variant, dict) else None
    entries = tuple(
        (entry[0], entry[1], entry[2], None, entry[4], entry[5], entry[6])
        for entry in _iter_member_entries(metadata_path, root)
    )
    owner_key, slot, _digest = cache_key
    for stale_key in tuple(_MEMBER_ENTRY_CACHE):
        if stale_key[0] == owner_key and stale_key[1] == slot:
            _MEMBER_ENTRY_CACHE.pop(stale_key, None)
    while len(_MEMBER_ENTRY_CACHE) >= _MEMBER_CACHE_LIMIT:
        _MEMBER_ENTRY_CACHE.pop(next(iter(_MEMBER_ENTRY_CACHE)))
    _MEMBER_ENTRY_CACHE[cache_key] = entries
    return entries


def _node_at_logical_tokens(root, logical_tokens):
    node = root
    for token in logical_tokens:
        if not isinstance(node, dict):
            return None
        if token == "<typed_variant>":
            value = node.get("value")
            node = value.get("value") if isinstance(value, dict) else None
            continue
        value = node.get("value")
        if isinstance(token, int):
            if not isinstance(value, list) or token < 0 or token >= len(value):
                return None
            node = value[token]
        else:
            if not isinstance(value, dict) or token not in value:
                return None
            node = value[token]
    return node


def _member_filter_terms(value):
    normalized = str(value or "").replace(",", "|")
    return tuple(part.strip().casefold() for part in normalized.split("|") if part.strip())


def _member_matches(entry, terms):
    if not terms:
        return True
    searchable = f"{entry[4]} {entry[5]} {entry[6]}".casefold()
    return any(term in searchable for term in terms)


def _member_enum_items(state, context):
    owner = resolve_customization_ui_owner(context, getattr(state, "owner_key", _UI_NONE))
    try:
        metadata_entries, payload = _metadata_entries(owner)
        metadata_path = _resolve_metadata(payload, getattr(state, "metadata_key", _UI_NONE))
    except (gr2_customization.CustomizationError, TypeError, ValueError):
        metadata_entries, payload, metadata_path = (), None, None

    items = [
        (
            _enum_text(_UI_NONE),
            _enum_text("Select member"),
            _enum_text("Choose a scalar reflected member to inspect or edit"),
        )
    ]
    if not metadata_entries or payload is None or metadata_path is None:
        return tuple(items)

    terms = _member_filter_terms(getattr(state, "member_filter", ""))
    visible_count = 0
    for entry in _cached_member_entries(owner, payload, metadata_path):
        if not _member_matches(entry, terms):
            continue
        if visible_count >= _UI_MEMBER_LIMIT:
            items.append(
                (
                    _enum_text(_UI_TRUNCATED),
                    _enum_text("More members — refine Find"),
                    _enum_text("The browser is capped; enter a more specific member filter"),
                )
            )
            break
        label = f"{_clip(entry[4], 78)} · {entry[5]}"
        items.append((_enum_text(entry[0]), _enum_text(label), _enum_text(_clip(entry[6], 240))))
        visible_count += 1
    return tuple(items)


def _resolve_member(owner, payload, metadata_path, member_key):
    if payload is None or metadata_path is None or member_key in (None, "", _UI_NONE, _UI_TRUNCATED):
        return None
    projection = next(
        (
            entry
            for entry in _cached_member_entries(owner, payload, metadata_path)
            if entry[0] == member_key
        ),
        None,
    )
    if projection is None:
        return None
    variant = payload.reflected_metadata.get(metadata_path, {})
    root = variant.get("values") if isinstance(variant, dict) else None
    node = _node_at_logical_tokens(root, projection[1])
    if node is None:
        return None
    return (
        projection[0],
        projection[1],
        projection[2],
        node,
        projection[4],
        projection[5],
        projection[6],
    )


def _selection_token(state):
    return "|".join(
        (
            str(getattr(state, "owner_key", _UI_NONE)),
            str(getattr(state, "metadata_key", _UI_NONE)),
            str(getattr(state, "member_key", _UI_NONE)),
        )
    )


def _selected_member(context, state):
    owner = resolve_customization_ui_owner(context, state.owner_key)
    if owner is None:
        raise gr2_customization.CustomizationError("customization.owner", "select a customization owner")
    entries, payload = _metadata_entries(owner)
    if payload is None:
        raise gr2_customization.CustomizationError("customization", "selected owner has no reflected metadata")
    metadata_path = _resolve_metadata(payload, state.metadata_key)
    if metadata_path is None:
        raise gr2_customization.CustomizationError("customization.metadata", "select a metadata slot")
    member = _resolve_member(owner, payload, metadata_path, state.member_key)
    if member is None:
        raise gr2_customization.CustomizationError(metadata_path, "select a reflected member")
    return owner, payload, metadata_path, member


def customization_ui_state(context):
    scene = getattr(context, "scene", None)
    return getattr(scene, _UI_PROPERTY, None) if scene is not None else None


def _require_ui_state(context):
    state = customization_ui_state(context)
    if state is None:
        raise gr2_customization.CustomizationError(
            "customization.ui",
            "production customization properties are not registered",
        )
    return state


def _load_member_edit(context, state):
    _owner, _payload, _metadata_path, member = _selected_member(context, state)
    _key, _logical_tokens, set_tokens, node, label, kind, _description = member
    state.edit_kind = kind
    state.edit_member_label = label
    state.edit_read_only = set_tokens is None or kind not in _EDITABLE_KINDS
    state.edit_loaded_key = _selection_token(state)
    if kind == "bool":
        state.bool_value = bool(node.get("value"))
    elif kind in {"signed", "unsigned"}:
        state.integer_value = str(node.get("value"))
    elif kind == "real":
        state.real_value = float(node.get("value"))
    elif kind == "string":
        state.string_value = str(node.get("value", ""))
    return label, kind


def _set_id_property(owner, key, value):
    try:
        owner[key] = value
    except (AttributeError, TypeError, RuntimeError) as exc:
        raise gr2_customization.CustomizationError(
            "file.platform",
            f"selected owner cannot store Blender custom properties: {exc}",
        ) from exc


def _delete_id_property(owner, key):
    try:
        if key in owner:
            del owner[key]
    except (AttributeError, TypeError, RuntimeError) as exc:
        raise gr2_customization.CustomizationError(
            "file.platform",
            f"selected owner cannot remove Blender custom properties: {exc}",
        ) from exc


def _load_platform_edit(context, state):
    owner = resolve_customization_ui_owner(context, state.owner_key)
    if owner is None:
        raise gr2_customization.CustomizationError("customization.owner", "select a customization owner")
    options = gr2_customization.resolve_export_options((owner,))
    state.pointer_size = str(options.pointer_size)
    state.endianness = "LITTLE" if options.little_endian else "BIG"
    state.compression = options.compression
    state.platform_loaded_owner_key = state.owner_key
    return options


class GR2_PG_production_customization(bpy.types.PropertyGroup):
    """Saved UI selection plus non-semantic edit buffers."""

    owner_key: EnumProperty(
        name="Owner",
        description="Blender data owner whose canonical GR2 customization payload is being edited",
        items=_owner_enum_items,
    )
    metadata_key: EnumProperty(
        name="Slot",
        description="Versioned reflected metadata slot on the selected owner",
        items=_metadata_enum_items,
    )
    member_filter: StringProperty(
        name="Find",
        description="Filter member paths; separate alternatives with |",
        default="",
    )
    member_key: EnumProperty(
        name="Member",
        description="Typed reflected member within the selected metadata slot",
        items=_member_enum_items,
    )
    edit_kind: StringProperty(options={'HIDDEN'})
    edit_member_label: StringProperty(options={'HIDDEN'})
    edit_loaded_key: StringProperty(options={'HIDDEN'})
    edit_read_only: BoolProperty(default=True, options={'HIDDEN'})
    bool_value: BoolProperty(name="Value")
    integer_value: StringProperty(
        name="Value",
        description="Exact decimal integer; validated against the reflected signed/unsigned width",
    )
    real_value: FloatProperty(name="Value", precision=6)
    string_value: StringProperty(name="Value")
    pointer_size: EnumProperty(
        name="Pointer Size",
        items=(
            ("4", "32-bit", "Write 4-byte pointers"),
            ("8", "64-bit", "Write 8-byte pointers"),
        ),
        default="4",
    )
    endianness: EnumProperty(
        name="Endian",
        items=(
            ("LITTLE", "Little", "Write little-endian values"),
            ("BIG", "Big", "Write big-endian values"),
        ),
        default="LITTLE",
    )
    compression: EnumProperty(
        name="Compression",
        items=(
            ("none", "None", "Write uncompressed sections"),
            ("oodle1", "Oodle 1", "Write the supported Oodle 1 compression"),
        ),
        default="none",
    )
    platform_loaded_owner_key: StringProperty(options={'HIDDEN'})


class _GR2CustomizationOperator:
    @classmethod
    def poll(cls, context):
        return customization_ui_state(context) is not None


class GR2_OT_customization_filter_members(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_filter_members"
    bl_label = "Filter GR2 Members"
    bl_description = "Filter the member browser without creating another metadata representation"
    bl_options = {'INTERNAL'}

    filter_text: StringProperty(options={'HIDDEN'})

    def execute(self, context):
        state = _require_ui_state(context)
        state.member_filter = self.filter_text
        state.member_key = _UI_NONE
        state.edit_loaded_key = ""
        return {'FINISHED'}


class GR2_OT_customization_edit_member(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_edit_member"
    bl_label = "Edit GR2 Member"
    bl_description = "Load the selected canonical reflected value into its typed edit field"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            label, kind = _load_member_edit(context, state)
        except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        if state.edit_read_only:
            self.report({'INFO'}, f"Loaded read-only {kind} member {label!r}")
        else:
            self.report({'INFO'}, f"Loaded {kind} member {label!r}")
        return {'FINISHED'}


class GR2_OT_customization_apply_member(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_apply_member"
    bl_label = "Apply GR2 Member"
    bl_description = "Validate and persist the typed edit through the versioned customization API"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            if state.edit_loaded_key != _selection_token(state):
                raise gr2_customization.CustomizationError(
                    "customization.ui",
                    "load the currently selected member before applying an edit",
                )
            owner, _payload, metadata_path, member = _selected_member(context, state)
            _key, _logical_tokens, set_tokens, node, label, kind, _description = member
            if set_tokens is None or kind not in _EDITABLE_KINDS:
                raise gr2_customization.CustomizationError(
                    metadata_path,
                    f"{kind} members are preserved but are not scalar-editable",
                )
            if kind != state.edit_kind:
                raise gr2_customization.CustomizationError(
                    metadata_path,
                    "the reflected member changed after the edit buffer was loaded",
                )

            replacement = copy.deepcopy(node)
            if kind == "bool":
                replacement["value"] = bool(state.bool_value)
            elif kind == "signed":
                replacement["value"] = int(state.integer_value.strip(), 10)
            elif kind == "unsigned":
                replacement["value"] = int(state.integer_value.strip(), 10)
            elif kind == "real":
                value = float(state.real_value)
                if not math.isfinite(value):
                    raise ValueError("real value must be finite")
                replacement["value"] = value
            elif kind == "string":
                replacement["value"] = state.string_value

            gr2_customization.set_reflected_value(owner, metadata_path, set_tokens, replacement)
            _load_member_edit(context, state)
        except (gr2_customization.CustomizationError, TypeError, ValueError, OverflowError) as exc:
            self.report({'ERROR'}, f"GR2 member edit failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, f"Updated {label!r}")
        return {'FINISHED'}


class GR2_OT_customization_reset_member(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_reset_member"
    bl_label = "Reset GR2 Member Edit"
    bl_description = "Discard the edit buffer and reload the persisted reflected value"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            label, _kind = _load_member_edit(context, state)
        except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        self.report({'INFO'}, f"Reloaded {label!r}")
        return {'FINISHED'}


class GR2_OT_customization_edit_platform(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_edit_platform"
    bl_label = "Edit GR2 Platform"
    bl_description = "Load the selected owner's resolved pointer, endian, and compression settings"
    bl_options = {'INTERNAL'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            options = _load_platform_edit(context, state)
        except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
            self.report({'ERROR'}, str(exc))
            return {'CANCELLED'}
        endian = "little" if options.little_endian else "big"
        self.report({'INFO'}, f"Loaded {options.pointer_size * 8}-bit {endian}-endian {options.compression}")
        return {'FINISHED'}


class GR2_OT_customization_apply_platform(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_apply_platform"
    bl_label = "Apply GR2 Platform"
    bl_description = "Persist export platform overrides using the canonical GR2 ID properties"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            owner = resolve_customization_ui_owner(context, state.owner_key)
            if owner is None:
                raise gr2_customization.CustomizationError("customization.owner", "select a customization owner")
            if state.platform_loaded_owner_key != state.owner_key:
                raise gr2_customization.CustomizationError(
                    "file.platform",
                    "load the selected owner's platform settings before applying overrides",
                )
            options = gr2_customization.ExportOptions(
                pointer_size=int(state.pointer_size),
                little_endian=state.endianness == "LITTLE",
                compression=state.compression,
            )
            _set_id_property(
                owner,
                gr2_customization.EXPORT_POINTER_SIZE_PROPERTY,
                options.pointer_size,
            )
            _set_id_property(
                owner,
                gr2_customization.EXPORT_LITTLE_ENDIAN_PROPERTY,
                options.little_endian,
            )
            _set_id_property(
                owner,
                gr2_customization.EXPORT_COMPRESSION_PROPERTY,
                options.compression,
            )
        except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
            self.report({'ERROR'}, f"GR2 platform edit failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, "Stored GR2 export platform overrides")
        return {'FINISHED'}


class GR2_OT_customization_reset_platform(_GR2CustomizationOperator, bpy.types.Operator):
    bl_idname = "gr2.customization_reset_platform"
    bl_label = "Reset GR2 Platform"
    bl_description = "Remove all three platform overrides and reload imported or standard defaults"
    bl_options = {'REGISTER', 'UNDO'}

    def execute(self, context):
        try:
            state = _require_ui_state(context)
            owner = resolve_customization_ui_owner(context, state.owner_key)
            if owner is None:
                raise gr2_customization.CustomizationError("customization.owner", "select a customization owner")
            for key in (
                gr2_customization.EXPORT_POINTER_SIZE_PROPERTY,
                gr2_customization.EXPORT_LITTLE_ENDIAN_PROPERTY,
                gr2_customization.EXPORT_COMPRESSION_PROPERTY,
            ):
                _delete_id_property(owner, key)
            state.platform_loaded_owner_key = ""
            _load_platform_edit(context, state)
        except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
            self.report({'ERROR'}, f"GR2 platform reset failed: {exc}")
            return {'CANCELLED'}
        self.report({'INFO'}, "Restored imported or standard GR2 platform defaults")
        return {'FINISHED'}


def _draw_error(layout, message):
    box = layout.box()
    box.alert = True
    box.label(text=_clip(message, 110), icon='ERROR')


def _draw_source_basis(layout, owner):
    has_scale = _id_has(owner, "gr2_import_scale")
    has_rotation = _id_has(owner, "gr2_rotate_x")
    if not has_scale and not has_rotation:
        return
    layout.separator()
    layout.label(text="Source Basis / Units", icon='ORIENTATION_GLOBAL')
    if has_scale:
        layout.prop(owner, '["gr2_import_scale"]', text="Import Scale")
    if has_rotation:
        layout.prop(owner, '["gr2_rotate_x"]', text="X Rotation")


def _draw_member_editor(layout, state, payload):
    layout.separator()
    layout.label(text="Reflected Metadata", icon='PROPERTIES')
    if payload is None or not payload.reflected_metadata:
        layout.label(text="No reflected metadata on this owner", icon='INFO')
        return

    layout.prop(state, "metadata_key", text="Slot")
    filter_row = layout.row(align=True)
    filter_row.prop(state, "member_filter", text="Find")
    clear_filter = filter_row.operator(
        GR2_OT_customization_filter_members.bl_idname,
        text="",
        icon='X',
    )
    clear_filter.filter_text = ""

    quick = layout.row(align=True)
    for label, value in (
        ("LOD", "lod"),
        ("Basis / Units", "basis|unit|origin|vector"),
        ("Annotations", "annotation"),
        ("Loops", "loop|periodic"),
    ):
        operator = quick.operator(GR2_OT_customization_filter_members.bl_idname, text=label)
        operator.filter_text = value

    layout.prop(state, "member_key", text="Member")
    loaded = state.edit_loaded_key == _selection_token(state)
    controls = layout.row(align=True)
    controls.operator(GR2_OT_customization_edit_member.bl_idname, text="Edit", icon='EDITMODE_HLT')
    apply_row = controls.row(align=True)
    apply_row.enabled = loaded and not state.edit_read_only
    apply_row.operator(GR2_OT_customization_apply_member.bl_idname, text="Apply", icon='CHECKMARK')
    reset_row = controls.row(align=True)
    reset_row.enabled = loaded
    reset_row.operator(GR2_OT_customization_reset_member.bl_idname, text="Reset", icon='LOOP_BACK')

    if not loaded:
        layout.label(text="Load the selected member to edit its typed value", icon='INFO')
        return
    layout.label(text=f"{_clip(state.edit_member_label, 76)} · {state.edit_kind}")
    if state.edit_kind == "bool":
        layout.prop(state, "bool_value")
    elif state.edit_kind in {"signed", "unsigned"}:
        layout.prop(state, "integer_value")
    elif state.edit_kind == "real":
        layout.prop(state, "real_value")
    elif state.edit_kind == "string":
        layout.prop(state, "string_value")
    else:
        layout.label(text="This member is preserved as read-only", icon='LOCKED')


def _draw_platform_editor(layout, state, owner):
    layout.separator()
    layout.label(text="Export Platform", icon='EXPORT')
    try:
        current = gr2_customization.resolve_export_options((owner,))
    except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
        _draw_error(layout, str(exc))
        return
    endian = "Little endian" if current.little_endian else "Big endian"
    layout.label(
        text=f"Current: {current.pointer_size * 8}-bit · {endian} · {current.compression}",
        icon='INFO',
    )

    loaded = state.platform_loaded_owner_key == state.owner_key
    if loaded:
        grid = layout.grid_flow(columns=3, even_columns=True, align=True)
        grid.prop(state, "pointer_size", text="")
        grid.prop(state, "endianness", text="")
        grid.prop(state, "compression", text="")

    row = layout.row(align=True)
    row.operator(GR2_OT_customization_edit_platform.bl_idname, text="Edit", icon='EDITMODE_HLT')
    apply_row = row.row(align=True)
    apply_row.enabled = loaded
    apply_row.operator(GR2_OT_customization_apply_platform.bl_idname, text="Apply", icon='CHECKMARK')
    row.operator(GR2_OT_customization_reset_platform.bl_idname, text="Reset", icon='LOOP_BACK')


def _draw_customization(layout, context):
    state = customization_ui_state(context)
    if state is None:
        _draw_error(layout, "Customization UI properties are not registered")
        return
    layout.use_property_split = True
    layout.use_property_decorate = False
    layout.prop(state, "owner_key", text="Owner")
    owner = resolve_customization_ui_owner(context, state.owner_key)
    if owner is None:
        layout.label(text="Choose an owner to browse canonical GR2 data", icon='INFO')
        return

    try:
        payload = gr2_customization.payload_from_owner(owner)
    except (gr2_customization.CustomizationError, TypeError, ValueError) as exc:
        _draw_error(layout, str(exc))
        payload = None
    if payload is not None:
        owner_count = len(payload.owners)
        slot_count = len(payload.reflected_metadata)
        layout.label(text=f"{owner_count} semantic owner(s) · {slot_count} metadata slot(s)", icon='LINKED')
    else:
        layout.label(text="No versioned payload; platform overrides remain available", icon='INFO')

    _draw_source_basis(layout, owner)
    _draw_member_editor(layout, state, payload)
    _draw_platform_editor(layout, state, owner)


def _selected_objects(context):
    return tuple(getattr(context, "selected_objects", ()) or ())


def _mesh_source_armature(source, selected_armatures):
    try:
        armature = source.find_armature()
    except (AttributeError, RuntimeError):
        armature = None
    if armature is not None:
        return armature
    if len(selected_armatures) == 1:
        return selected_armatures[0]
    return None


def _draw_rigging(layout, context):
    selected = _selected_objects(context)
    selected_meshes = tuple(obj for obj in selected if getattr(obj, "type", None) == 'MESH')
    selected_armatures = tuple(obj for obj in selected if getattr(obj, "type", None) == 'ARMATURE')
    view_layer = getattr(context, "view_layer", None)
    active = getattr(getattr(view_layer, "objects", None), "active", None)

    layout.label(text="Transfer Existing Rig", icon='ARMATURE_DATA')
    target = active if getattr(active, "type", None) == 'MESH' else None
    sources = tuple(obj for obj in selected_meshes if obj is not target)
    source = sources[0] if len(sources) == 1 else None
    source_armature = _mesh_source_armature(source, selected_armatures) if source is not None else None
    transfer_ready = target is not None and source is not None and source_armature is not None

    if target is None:
        layout.label(text="Make the target mesh active", icon='ERROR')
    elif len(sources) != 1:
        layout.label(text="Select exactly one source mesh plus the active target", icon='ERROR')
    elif source_armature is None:
        layout.label(text="Source needs an armature modifier/parent or one selected armature", icon='ERROR')
    else:
        layout.label(text=f"Source: {_clip(source.name, 44)}")
        layout.label(text=f"Target: {_clip(target.name, 44)}")

    transfer_row = layout.row()
    transfer_row.enabled = transfer_ready
    transfer = transfer_row.operator("gr2.transfer_model_rig", text="Transfer Rig and Weights", icon='MOD_ARMATURE')
    transfer.source_object = source.name if source is not None else ""
    transfer.target_object = target.name if target is not None else ""
    transfer.source_armature = source_armature.name if source_armature is not None else ""

    layout.separator()
    layout.label(text="Standalone Humanoid Auto-Rig", icon='OUTLINER_OB_ARMATURE')
    if selected_meshes:
        layout.label(text=f"Uses {len(selected_meshes)} selected mesh object(s)")
        layout.label(text="Ambiguous or non-humanoid geometry is refused", icon='INFO')
    else:
        layout.label(text="Select one or more neutral T/A-pose meshes", icon='ERROR')
    autorig_row = layout.row()
    autorig_row.enabled = bool(selected_meshes)
    autorig_row.operator("gr2.generate_humanoid_autorig", text="Generate Humanoid Rig", icon='ARMATURE_DATA')


def _safe_json_property(owner, key):
    raw = _id_get(owner, key)
    if not isinstance(raw, str) or not raw:
        return None
    try:
        value = json.loads(raw)
    except (TypeError, ValueError, json.JSONDecodeError):
        return None
    return value if isinstance(value, dict) else None


def _find_mdatr_collection(context):
    try:
        return gr2_mdatr_operators.find_mdatr_collection(context)
    except (gr2_mdatr_operators.MdatrSceneError, AttributeError, TypeError, ValueError):
        return None


def _draw_mdatr_status(layout, context, collection):
    state = _safe_json_property(collection, _MDAT_R_STATE) or {}
    collision_count = sum(
        isinstance(_id_get(obj, _MDAT_R_COLLISION), str)
        for obj in getattr(collection, "objects", ()) or ()
    )
    height_count = sum(
        isinstance(_id_get(obj, _MDAT_R_HEIGHT), str)
        for obj in getattr(collection, "objects", ()) or ()
    )
    layout.label(text=_clip(collection.name, 72), icon='OUTLINER_COLLECTION')
    grid = layout.grid_flow(columns=2, even_columns=True, align=True)
    grid.label(text=f"Collisions: {collision_count}")
    grid.label(text=f"Heights: {height_count}")

    source_path = str(state.get("source_path", "") or "")
    if source_path:
        layout.label(text=f"Source: {_clip(Path(source_path).name, 72)}", icon='FILE')

    report = _safe_json_property(collection, _MDAT_R_VALIDATION)
    if report is None:
        layout.label(text="Validation not run", icon='INFO')
    else:
        issues = report.get("issues", [])
        issue_count = len(issues) if isinstance(issues, list) else 0
        if report.get("status") == "PASS" and issue_count == 0:
            layout.label(text="Validation passed", icon='CHECKMARK')
        else:
            layout.label(text=f"Validation: {issue_count} issue(s)", icon='ERROR')

    view_layer = getattr(context, "view_layer", None)
    if isinstance(_id_get(view_layer, _MDAT_R_ISOLATION), str):
        layout.label(text="Collection isolation is active", icon='HIDE_OFF')


def _configure_collection_operator(operator, collection):
    operator.target_collection = collection.name
    return operator


def _draw_mdatr(layout, context):
    top = layout.row(align=True)
    top.operator("import_scene.mdatr", text="Import", icon='IMPORT')
    collection = _find_mdatr_collection(context)
    if collection is None:
        layout.label(text="No active MDATR collection", icon='INFO')
        layout.label(text="Select a tagged record or import an .mdatr file")
        return

    _draw_mdatr_status(layout, context, collection)

    file_row = layout.row(align=True)
    export = file_row.operator("export_scene.mdatr", text="Export", icon='EXPORT')
    _configure_collection_operator(export, collection)
    validate = file_row.operator("gr2.mdatr_validate", text="Validate", icon='CHECKMARK')
    _configure_collection_operator(validate, collection)

    select_row = layout.row(align=True)
    for label, kind in (("All", "ALL"), ("Collisions", "COLLISION"), ("Heights", "HEIGHT")):
        select = select_row.operator("gr2.mdatr_select", text=label)
        _configure_collection_operator(select, collection)
        select.record_kind = kind
        select.record_index = -1
        select.extend = False

    visibility_row = layout.row(align=True)
    for label, scope, action in (
        ("Show", "ALL", "SHOW"),
        ("Hide", "ALL", "HIDE"),
        ("Collisions", "COLLISIONS", "TOGGLE"),
        ("Heights", "HEIGHTS", "TOGGLE"),
    ):
        visibility = visibility_row.operator("gr2.mdatr_visibility", text=label)
        _configure_collection_operator(visibility, collection)
        visibility.scope = scope
        visibility.action = action

    active = getattr(context, "active_object", None) or getattr(context, "object", None)
    can_edit = active is not None and isinstance(_id_get(active, _MDAT_R_COLLISION), str)
    tools = layout.row(align=True)
    view_layer = getattr(context, "view_layer", None)
    isolated = isinstance(_id_get(view_layer, _MDAT_R_ISOLATION), str)
    isolate = tools.operator(
        "gr2.mdatr_isolate",
        text="Restore Visibility" if isolated else "Isolate",
        icon='HIDE_OFF' if isolated else 'HIDE_ON',
    )
    _configure_collection_operator(isolate, collection)
    isolate.action = "TOGGLE"
    edit_row = tools.row(align=True)
    edit_row.enabled = can_edit
    edit_row.operator_context = 'INVOKE_DEFAULT'
    edit = edit_row.operator("gr2.mdatr_edit_collision", text="Edit Collision", icon='EDITMODE_HLT')
    edit.target_object = active.name if can_edit else ""

    cleanup_row = layout.row()
    cleanup_row.alert = True
    cleanup = cleanup_row.operator("gr2.mdatr_cleanup", text="Remove MDATR Collection", icon='TRASH')
    _configure_collection_operator(cleanup, collection)


class _GR2ObjectProductionPanel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "object"
    bl_parent_id = "GR2_PT_object_tools"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        return getattr(context, "scene", None) is not None and getattr(context, "object", None) is not None


class _GR2DataProductionPanel:
    bl_space_type = 'PROPERTIES'
    bl_region_type = 'WINDOW'
    bl_context = "data"
    bl_options = {'DEFAULT_CLOSED'}

    @classmethod
    def poll(cls, context):
        obj = getattr(context, "object", None)
        return (
            getattr(context, "scene", None) is not None
            and obj is not None
            and getattr(obj, "data", None) is not None
            and getattr(obj, "type", None) in {'MESH', 'ARMATURE'}
        )


class GR2_PT_object_customization(_GR2ObjectProductionPanel, bpy.types.Panel):
    bl_label = "Production Customization"
    bl_idname = "GR2_PT_object_customization"
    bl_order = 110

    def draw(self, context):
        _draw_customization(self.layout, context)


class GR2_PT_object_rigging(_GR2ObjectProductionPanel, bpy.types.Panel):
    bl_label = "Production Rigging"
    bl_idname = "GR2_PT_object_rigging"
    bl_order = 120

    def draw(self, context):
        _draw_rigging(self.layout, context)


class GR2_PT_object_mdatr(_GR2ObjectProductionPanel, bpy.types.Panel):
    bl_label = "Production MDATR"
    bl_idname = "GR2_PT_object_mdatr"
    bl_order = 130

    def draw(self, context):
        _draw_mdatr(self.layout, context)


class GR2_PT_data_customization(_GR2DataProductionPanel, bpy.types.Panel):
    bl_label = "GR2 Production Customization"
    bl_idname = "GR2_PT_data_customization"
    bl_order = 110

    def draw(self, context):
        _draw_customization(self.layout, context)


class GR2_PT_data_rigging(_GR2DataProductionPanel, bpy.types.Panel):
    bl_label = "GR2 Production Rigging"
    bl_idname = "GR2_PT_data_rigging"
    bl_order = 120

    def draw(self, context):
        _draw_rigging(self.layout, context)


class GR2_PT_data_mdatr(_GR2DataProductionPanel, bpy.types.Panel):
    bl_label = "GR2 Production MDATR"
    bl_idname = "GR2_PT_data_mdatr"
    bl_order = 130

    def draw(self, context):
        _draw_mdatr(self.layout, context)


CLASSES = (
    GR2_PG_production_customization,
    GR2_OT_customization_filter_members,
    GR2_OT_customization_edit_member,
    GR2_OT_customization_apply_member,
    GR2_OT_customization_reset_member,
    GR2_OT_customization_edit_platform,
    GR2_OT_customization_apply_platform,
    GR2_OT_customization_reset_platform,
    GR2_PT_object_customization,
    GR2_PT_object_rigging,
    GR2_PT_object_mdatr,
    GR2_PT_data_customization,
    GR2_PT_data_rigging,
    GR2_PT_data_mdatr,
)


def register_properties():
    """Register the single saved UI-state pointer after ``CLASSES``."""
    if not hasattr(bpy.types.Scene, _UI_PROPERTY):
        setattr(
            bpy.types.Scene,
            _UI_PROPERTY,
            PointerProperty(type=GR2_PG_production_customization),
        )


def unregister_properties():
    """Remove every RNA property installed by :func:`register_properties`."""
    _OWNER_INDEX.clear()
    _MEMBER_ENTRY_CACHE.clear()
    if hasattr(bpy.types.Scene, _UI_PROPERTY):
        delattr(bpy.types.Scene, _UI_PROPERTY)
