"""Versioned Blender persistence for native reflected GR2 customization data.

The native semantic snapshot and export document are the only representation of
reflected values.  Blender ID properties store that exact ``reflected_metadata``
map inside a small versioned envelope that also records semantic owner paths.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import math
import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Mapping, Optional, Sequence

__all__ = [
    "SCHEMA_VERSION",
    "CUSTOMIZATION_PROPERTY",
    "EXPORT_POINTER_SIZE_PROPERTY",
    "EXPORT_LITTLE_ENDIAN_PROPERTY",
    "EXPORT_COMPRESSION_PROPERTY",
    "ACTION_FINGERPRINT_PROPERTY",
    "MESH_STATE_FINGERPRINT_PROPERTY",
    "MESH_GEOMETRY_FINGERPRINT_PROPERTY",
    "MESH_LOOP_NORMALS_FINGERPRINT_PROPERTY",
    "ARMATURE_STATE_FINGERPRINT_PROPERTY",
    "MESH_OBJECT_MATRIX_PROPERTY",
    "MESH_OBJECT_LOCAL_MATRIX_PROPERTY",
    "ARMATURE_OBJECT_MATRIX_PROPERTY",
    "MATERIAL_STATE_FINGERPRINT_PROPERTY",
    "MATERIAL_GRAPH_FINGERPRINT_PROPERTY",
    "MATERIAL_IMPORTED_NAME_PROPERTY",
    "SOURCE_BONE_INDEX_PROPERTY",
    "SOURCE_BONE_IMPORTED_NAME_PROPERTY",
    "SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY",
    "SOURCE_MESH_IMPORTED_NAME_PROPERTY",
    "SOURCE_SKELETON_IMPORTED_NAME_PROPERTY",
    "SOURCE_TEXTURE_IMPORTED_NAME_PROPERTY",
    "SOURCE_BONE_NAMES_PROPERTY",
    "NULL_MATERIAL_PROPERTY",
    "MAX_BLOB_BYTES",
    "MAX_TOTAL_METADATA_BYTES",
    "CustomizationError",
    "ActionEditState",
    "OwnerAssociation",
    "ModelAssociation",
    "ExportOptions",
    "CustomizationPayload",
    "CLASSES",
    "dumps_payload",
    "loads_payload",
    "payload_from_owner",
    "source_id_from_owner",
    "owner_sources_match",
    "store_payload",
    "merge_payload",
    "transfer_file_payload",
    "extract_reflected_metadata",
    "prepare_customization_projection",
    "attach_imported_customization",
    "attach_animation_customization",
    "store_action_fingerprint",
    "action_edit_state",
    "mesh_state_fingerprint",
    "store_mesh_state_fingerprint",
    "armature_state_fingerprint",
    "store_armature_state_fingerprint",
    "material_state_fingerprint",
    "store_material_state_fingerprint",
    "refresh_material_state_fingerprint",
    "material_name_was_edited",
    "owner_associations",
    "namespaced_owner_associations",
    "owner_index",
    "collect_payloads",
    "collect_model_associations",
    "resolve_export_options",
    "validate_model_association_references",
    "collect_reflected_metadata",
    "set_reflected_value",
    "validate_owner_payload",
]

SCHEMA_VERSION = 2
CUSTOMIZATION_PROPERTY = "gr2_customization_json"
EXPORT_POINTER_SIZE_PROPERTY = "gr2_export_pointer_size"
EXPORT_LITTLE_ENDIAN_PROPERTY = "gr2_export_little_endian"
EXPORT_COMPRESSION_PROPERTY = "gr2_export_compression"
ACTION_FINGERPRINT_PROPERTY = "gr2_customization_action_fingerprint"
MESH_STATE_FINGERPRINT_PROPERTY = "gr2_customization_mesh_state_fingerprint"
MESH_GEOMETRY_FINGERPRINT_PROPERTY = "gr2_customization_mesh_geometry_fingerprint"
MESH_LOOP_NORMALS_FINGERPRINT_PROPERTY = "gr2_customization_mesh_loop_normals_fingerprint"
MESH_OBJECT_MATRIX_PROPERTY = "gr2_customization_mesh_object_matrix"
MESH_OBJECT_LOCAL_MATRIX_PROPERTY = "gr2_customization_mesh_object_local_matrix"
ARMATURE_OBJECT_MATRIX_PROPERTY = "gr2_customization_armature_object_matrix"
ARMATURE_STATE_FINGERPRINT_PROPERTY = "gr2_customization_armature_state_fingerprint"
MATERIAL_STATE_FINGERPRINT_PROPERTY = "gr2_customization_material_state_fingerprint"
MATERIAL_GRAPH_FINGERPRINT_PROPERTY = "gr2_customization_material_graph_fingerprint"
MATERIAL_IMPORTED_NAME_PROPERTY = "gr2_customization_material_imported_name"
SOURCE_BONE_INDEX_PROPERTY = "gr2_source_bone_index"
SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY = "gr2_source_animation_imported_name"
SOURCE_BONE_IMPORTED_NAME_PROPERTY = "gr2_source_bone_imported_name"
SOURCE_MESH_IMPORTED_NAME_PROPERTY = "gr2_source_mesh_imported_name"
SOURCE_SKELETON_IMPORTED_NAME_PROPERTY = "gr2_source_skeleton_imported_name"
SOURCE_TEXTURE_IMPORTED_NAME_PROPERTY = "gr2_source_texture_imported_name"
SOURCE_BONE_NAMES_PROPERTY = "gr2_source_bone_names_json"
NULL_MATERIAL_PROPERTY = "gr2_null_material_binding"

MAX_BLOB_BYTES = 128 * 1024 * 1024
MAX_TOTAL_METADATA_BYTES = 256 * 1024 * 1024
MAX_REFLECTION_DEPTH = 64
MAX_REFLECTION_NODES = 1_000_000
MAX_TYPE_MEMBERS = 65_536
MAX_OWNER_ASSOCIATIONS = 65_536
MAX_STRING_BYTES = 1024 * 1024
MAX_REFLECTED_ALLOCATION_BYTES = 256 * 1024 * 1024
MAX_TYPE_IDENTITY_BYTES = 128
MAX_TYPE_GRAPH_WORK = 1_000_000

_POINTER_SIZES = frozenset((4, 8))
_COMPRESSIONS = frozenset(("none", "oodle1"))
_MEMBER_TYPES = frozenset(
    (
        "End",
        "Inline",
        "Reference",
        "ReferenceToArray",
        "ArrayOfReferences",
        "VariantReference",
        "UnsupportedRemove",
        "ReferenceToVariantArray",
        "String",
        "Transform",
        "Real32",
        "Int8",
        "UInt8",
        "BinormalInt8",
        "NormalUInt8",
        "Int16",
        "UInt16",
        "BinormalInt16",
        "NormalUInt16",
        "Int32",
        "UInt32",
        "Real16",
        "EmptyReference",
    )
)
_REFLECTED_KINDS = frozenset(
    (
        "null",
        "bool",
        "signed",
        "unsigned",
        "real",
        "string",
        "bytes",
        "array",
        "typed_variant",
        "object",
    )
)

_OWNER_PATTERNS = (
    ("file", re.compile(r"(?:file|art_tool_info|exporter_info)")),
    ("model", re.compile(r"models\[(\d+)\]")),
    ("mesh", re.compile(r"meshes\[(\d+)\]")),
    ("material", re.compile(r"materials\[(\d+)\]")),
    ("texture", re.compile(r"textures\[(\d+)\]")),
    ("bone", re.compile(r"skeletons\[(\d+)\]\.bones\[(\d+)\]")),
    ("skeleton", re.compile(r"skeletons\[(\d+)\]")),
    ("animation", re.compile(r"animations\[(\d+)\]")),
    ("track", re.compile(r"track_groups\[(\d+)\]\.(?:transform_tracks|vector_tracks|text_tracks)\[(\d+)\]")),
    ("group", re.compile(r"track_groups\[(\d+)\]")),
)
_MATERIAL_GRAPH_OWNER_PATTERN = re.compile(
    r"materials\[(\d+)\]"
    r"(?:\.maps\[\d+\]\.material)*"
    r"(?:\.texture|\.maps\[\d+\]\.texture)?"
)
_REFLECTED_OWNER_KINDS = frozenset(
    ("file", "model", "mesh", "material", "texture", "bone", "skeleton", "animation", "group")
)


class CustomizationError(ValueError):
    """A customization schema error with an exact semantic member path."""

    def __init__(self, path: str, message: str):
        self.path = path or "customization"
        self.message = message
        super().__init__(f"{self.path}: {self.message}")

@dataclass(frozen=True)
class ActionEditState:
    unchanged: bool
    regenerate_all: bool
    edited_bones: frozenset[str] = frozenset()
    edited_curves: frozenset[tuple[str, str]] = frozenset()
    edited_owner_curves: frozenset[tuple[str, str]] = frozenset()


@dataclass
class _Budget:
    nodes: int = 0
    allocation_bytes: int = 0

    def consume(self, path: str, depth: int) -> None:
        if depth >= MAX_REFLECTION_DEPTH:
            raise CustomizationError(path, f"maximum nesting depth is {MAX_REFLECTION_DEPTH}")
        self.nodes += 1
        if self.nodes > MAX_REFLECTION_NODES:
            raise CustomizationError(path, f"maximum node count is {MAX_REFLECTION_NODES}")

    def allocate(self, byte_count: int, path: str) -> None:
        self.allocation_bytes += byte_count
        if self.allocation_bytes > MAX_REFLECTED_ALLOCATION_BYTES:
            raise CustomizationError(
                path,
                f"reflected allocation exceeds {MAX_REFLECTED_ALLOCATION_BYTES} bytes",
            )

def _utf8_size(value: str, path: str) -> int:
    try:
        return len(value.encode("utf-8"))
    except UnicodeEncodeError as exc:
        raise CustomizationError(path, "string is not valid UTF-8") from exc



def _checked_string(value: Any, path: str, *, allow_empty: bool = True) -> str:
    if not isinstance(value, str):
        raise CustomizationError(path, "expected a string")
    if not allow_empty and not value:
        raise CustomizationError(path, "must not be empty")
    if "\x00" in value:
        raise CustomizationError(path, "must not contain NUL")
    if _utf8_size(value, path) > MAX_STRING_BYTES:
        raise CustomizationError(path, f"UTF-8 string exceeds {MAX_STRING_BYTES} bytes")
    return value


def _checked_int(value: Any, path: str, minimum: int, maximum: int) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise CustomizationError(path, "expected an integer")
    if value < minimum or value > maximum:
        raise CustomizationError(path, f"must be in [{minimum}, {maximum}]")
    return value


def _owner_kind(path: str) -> str:
    for kind, pattern in _OWNER_PATTERNS:
        if pattern.fullmatch(path):
            return kind
    raise CustomizationError(path, "invalid semantic owner path")


def owner_index(path: str, kind: Optional[str] = None) -> Optional[int]:
    """Return the primary array index from a validated semantic owner path."""
    resolved_kind = _owner_kind(path)
    if kind is not None and resolved_kind != kind:
        return None
    match = re.search(r"\[(\d+)\]", path)
    return int(match.group(1)) if match else None


@dataclass(frozen=True)
class OwnerAssociation:
    path: str
    name: str = ""
    extra_fields: Mapping[str, Any] = field(default_factory=dict, compare=False)

    def __post_init__(self) -> None:
        _owner_kind(_checked_string(self.path, "customization.owners[].path", allow_empty=False))
        _checked_string(self.name, f"{self.path}.name")

    @property
    def kind(self) -> str:
        return _owner_kind(self.path)

    def to_dict(self) -> dict[str, Any]:
        value = copy.deepcopy(dict(self.extra_fields))
        value["path"] = self.path
        if self.name:
            value["name"] = self.name
        else:
            value.pop("name", None)
        return value

    @classmethod
    def from_value(cls, value: Any, path: str) -> "OwnerAssociation":
        if not isinstance(value, dict):
            raise CustomizationError(path, "expected an owner association object")
        owner_path = _checked_string(
            value.get("path"),
            f"{path}.path",
            allow_empty=False,
        )
        kind = _owner_kind(owner_path)
        name = _checked_string(value.get("name", ""), f"{path}.name")
        extras = {
            key: copy.deepcopy(item)
            for key, item in value.items()
            if key not in {"path", "name"}
        }
        _validate_owner_association_fields(owner_path, extras)
        if kind != "texture":
            _validate_json_value(extras, path, _Budget(), 0)
        return cls(owner_path, name, extras)


@dataclass(frozen=True)
class ModelAssociation:
    name: str
    skeleton_index: Optional[int]
    mesh_indices: tuple[Optional[int], ...]
    extra_fields: Mapping[str, Any] = field(default_factory=dict, compare=False)
    skeleton_source_name: Optional[str] = None
    mesh_source_names: tuple[Optional[str], ...] = ()

    def __post_init__(self) -> None:
        _checked_string(self.name, "models[].name")
        if self.skeleton_index is not None:
            _checked_int(self.skeleton_index, "models[].skeleton_index", 0, 2**31 - 1)
        local_meshes = [index for index in self.mesh_indices if index is not None]
        if len(set(local_meshes)) != len(local_meshes):
            raise CustomizationError("models[].mesh_indices", "contains duplicate mesh indices")
        for index in local_meshes:
            _checked_int(index, "models[].mesh_indices[]", 0, 2**31 - 1)
        if self.mesh_source_names and len(self.mesh_source_names) != len(self.mesh_indices):
            raise CustomizationError("models[].mesh_source_names", "must parallel mesh_indices")

    def to_dict(self) -> dict[str, Any]:
        value = copy.deepcopy(dict(self.extra_fields))
        value.update(
            {
                "name": self.name,
                "skeleton_index": self.skeleton_index,
                "skeleton_source_name": self.skeleton_source_name,
                "mesh_indices": list(self.mesh_indices),
                "mesh_source_names": list(
                    self.mesh_source_names
                    or (None,) * len(self.mesh_indices)
                ),
            }
        )
        return value

    @classmethod
    def from_value(cls, value: Any, path: str) -> "ModelAssociation":
        if not isinstance(value, dict):
            raise CustomizationError(path, "expected a model association object")
        name = _checked_string(value.get("name"), f"{path}.name")
        skeleton_index = value.get("skeleton_index")
        if skeleton_index is not None:
            skeleton_index = _checked_int(
                skeleton_index,
                f"{path}.skeleton_index",
                0,
                2**31 - 1,
            )
        raw_skeleton_name = value.get("skeleton_source_name")
        skeleton_source_name = (
            None
            if raw_skeleton_name is None
            else _checked_string(
                raw_skeleton_name,
                f"{path}.skeleton_source_name",
                allow_empty=False,
            )
        )
        raw_meshes = value.get("mesh_indices")
        if not isinstance(raw_meshes, list):
            raise CustomizationError(f"{path}.mesh_indices", "expected an array")
        meshes = tuple(
            None
            if item is None
            else _checked_int(
                item,
                f"{path}.mesh_indices[{index}]",
                0,
                2**31 - 1,
            )
            for index, item in enumerate(raw_meshes)
        )
        local_meshes = [index for index in meshes if index is not None]
        if len(set(local_meshes)) != len(local_meshes):
            raise CustomizationError(f"{path}.mesh_indices", "contains duplicate mesh indices")
        raw_mesh_names = value.get("mesh_source_names", [None] * len(meshes))
        if not isinstance(raw_mesh_names, list) or len(raw_mesh_names) != len(meshes):
            raise CustomizationError(
                f"{path}.mesh_source_names",
                "must be an array parallel to mesh_indices",
            )
        mesh_source_names = tuple(
            None
            if item is None
            else _checked_string(
                item,
                f"{path}.mesh_source_names[{index}]",
                allow_empty=False,
            )
            for index, item in enumerate(raw_mesh_names)
        )
        extras = {
            key: copy.deepcopy(item)
            for key, item in value.items()
            if key not in {
                "name",
                "skeleton_index",
                "skeleton_source_name",
                "mesh_indices",
                "mesh_source_names",
            }
        }
        unknown = set(extras) - {"initial_placement"}
        if unknown:
            field_name = sorted(unknown)[0]
            raise CustomizationError(
                f"{path}.{field_name}",
                "unknown model association field",
            )
        if "initial_placement" in extras:
            _validate_plain_transform(
                extras["initial_placement"],
                f"{path}.initial_placement",
            )
        return cls(
            name,
            skeleton_index,
            meshes,
            extras,
            skeleton_source_name,
            mesh_source_names,
        )


@dataclass(frozen=True)
class ExportOptions:
    pointer_size: int = 4
    little_endian: bool = True
    compression: str = "none"

    def __post_init__(self) -> None:
        if isinstance(self.pointer_size, bool) or self.pointer_size not in _POINTER_SIZES:
            raise CustomizationError("file.platform.pointer_size", "must be 4 or 8")
        if not isinstance(self.little_endian, bool):
            raise CustomizationError("file.platform.little_endian", "expected a boolean")
        if self.compression not in _COMPRESSIONS:
            raise CustomizationError(
                "file.platform.compression",
                "must be 'none' or 'oodle1'",
            )

    def to_dict(self) -> dict[str, Any]:
        return {
            "pointer_size": self.pointer_size,
            "little_endian": self.little_endian,
            "compression": self.compression,
        }

    @classmethod
    def from_mapping(cls, value: Mapping[str, Any], path: str = "file.platform") -> "ExportOptions":
        pointer_size = value.get("pointer_size")
        little_endian = value.get("little_endian")
        compression = value.get("compression")
        if isinstance(pointer_size, bool) or pointer_size not in _POINTER_SIZES:
            raise CustomizationError(f"{path}.pointer_size", "must be 4 or 8")
        if not isinstance(little_endian, bool):
            raise CustomizationError(f"{path}.little_endian", "expected a boolean")
        if compression not in _COMPRESSIONS:
            raise CustomizationError(f"{path}.compression", "must be 'none' or 'oodle1'")
        return cls(pointer_size, little_endian, compression)


@dataclass
class CustomizationPayload:
    owners: tuple[OwnerAssociation, ...] = ()
    reflected_metadata: dict[str, Any] = field(default_factory=dict)
    models: tuple[ModelAssociation, ...] = ()
    export_options: Optional[ExportOptions] = None
    extra_fields: dict[str, Any] = field(default_factory=dict)
    schema_version: int = SCHEMA_VERSION
    source_id: str = ""
    source_name: str = ""

    def to_dict(self) -> dict[str, Any]:
        value = copy.deepcopy(self.extra_fields)
        value["schema_version"] = self.schema_version
        value["source_id"] = self.source_id
        value["source_name"] = self.source_name
        value["owners"] = [owner.to_dict() for owner in self.owners]
        value["reflected_metadata"] = copy.deepcopy(self.reflected_metadata)
        if self.models:
            value["models"] = [model.to_dict() for model in self.models]
        else:
            value.pop("models", None)
        if self.export_options is not None:
            value.update(self.export_options.to_dict())
        else:
            for key in ("pointer_size", "little_endian", "compression"):
                value.pop(key, None)
        return value

    @classmethod
    def from_dict(cls, value: Any, path: str = "customization") -> "CustomizationPayload":
        if not isinstance(value, dict):
            raise CustomizationError(path, "expected an object")
        version = value.get("schema_version")
        if isinstance(version, bool) or not isinstance(version, int):
            raise CustomizationError(f"{path}.schema_version", "expected an integer")
        if version != SCHEMA_VERSION:
            raise CustomizationError(
                f"{path}.schema_version",
                f"unsupported version {version}; expected {SCHEMA_VERSION}",
            )

        source_id = _checked_string(
            value.get("source_id"),
            f"{path}.source_id",
            allow_empty=False,
        )
        source_name = _checked_string(
            value.get("source_name", ""),
            f"{path}.source_name",
        )
        raw_owners = value.get("owners")
        if not isinstance(raw_owners, list):
            raise CustomizationError(f"{path}.owners", "expected an array")
        if len(raw_owners) > MAX_OWNER_ASSOCIATIONS:
            raise CustomizationError(f"{path}.owners", "too many owner associations")
        owners = tuple(
            OwnerAssociation.from_value(owner, f"{path}.owners[{index}]")
            for index, owner in enumerate(raw_owners)
        )
        owner_paths = [owner.path for owner in owners]
        if len(set(owner_paths)) != len(owner_paths):
            raise CustomizationError(f"{path}.owners", "contains duplicate owner paths")
        owner_by_path = {owner.path: owner for owner in owners}

        option_keys = ("pointer_size", "little_endian", "compression")
        present_options = [key for key in option_keys if key in value]
        if present_options and len(present_options) != len(option_keys):
            missing = next(key for key in option_keys if key not in value)
            raise CustomizationError(
                f"file.platform.{missing}",
                "missing persisted export option",
            )
        export_options = (
            ExportOptions.from_mapping(value)
            if present_options
            else None
        )
        pointer_size = (
            export_options.pointer_size
            if export_options is not None
            else 4
        )

        metadata = value.get("reflected_metadata")
        if not isinstance(metadata, dict):
            raise CustomizationError(f"{path}.reflected_metadata", "expected an object")
        budget = _Budget()
        for metadata_path, variant in metadata.items():
            _validate_reflected_metadata_path(metadata_path)
            _validate_variant(
                variant,
                metadata_path,
                budget,
                0,
                pointer_size,
            )
            base = _metadata_association_owner_path(metadata_path)
            if base not in owner_paths and not (
                base in {"art_tool_info", "exporter_info"} and "file" in owner_paths
            ):
                raise CustomizationError(metadata_path, f"missing owner association '{base}'")
            associated_owner = owner_by_path.get(base)
            if (
                associated_owner is not None
                and associated_owner.kind == "material"
            ):
                _validate_material_graph_metadata_target(
                    metadata_path,
                    associated_owner,
                )

        raw_models = value.get("models", [])
        if not isinstance(raw_models, list):
            raise CustomizationError(f"{path}.models", "expected an array")
        models = tuple(
            ModelAssociation.from_value(model, f"models[{index}]")
            for index, model in enumerate(raw_models)
        )
        owners_by_path = {owner.path: owner for owner in owners}
        for index, model in enumerate(models):
            model_placement = model.extra_fields.get("initial_placement")
            owner = owners_by_path.get(f"models[{index}]")
            if (
                model_placement is not None
                and owner is not None
                and owner.extra_fields.get("initial_placement")
                != model_placement
            ):
                raise CustomizationError(
                    f"models[{index}].initial_placement",
                    "conflicts with projected model owner",
                )


        known = {
            "schema_version",
            "source_id",
            "source_name",
            "owners",
            "reflected_metadata",
            "models",
            *option_keys,
        }
        extras = {key: copy.deepcopy(item) for key, item in value.items() if key not in known}
        if "source_metadata" in extras:
            _validate_source_metadata(extras["source_metadata"])
        _validate_json_value(extras, path, budget, 0)
        return cls(
            owners=owners,
            reflected_metadata=copy.deepcopy(metadata),
            models=models,
            export_options=export_options,
            extra_fields=extras,
            schema_version=version,
            source_id=source_id,
            source_name=source_name,
        )


def _validate_json_value(value: Any, path: str, budget: _Budget, depth: int) -> None:
    budget.consume(path, depth)
    if value is None or isinstance(value, (bool, int)):
        return
    if isinstance(value, str):
        if path.endswith(".pixel_bytes_base64"):
            return
        _checked_string(value, path)
        return
    if isinstance(value, float):
        if not math.isfinite(value):
            raise CustomizationError(path, "number must be finite")
        return
    if isinstance(value, list):
        for index, item in enumerate(value):
            _validate_json_value(item, f"{path}[{index}]", budget, depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            _checked_string(key, f"{path}.<key>")
            _validate_json_value(item, f"{path}.{key}", budget, depth + 1)
        return
    raise CustomizationError(path, f"unsupported JSON value type {type(value).__name__}")

def _checked_real(value: Any, path: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise CustomizationError(path, "expected a finite real32 value")
    try:
        number = float(value)
    except (OverflowError, TypeError, ValueError) as exc:
        raise CustomizationError(path, "expected a finite real32 value") from exc
    if (
        not math.isfinite(number)
        or abs(number) > 3.4028234663852886e38
    ):
        raise CustomizationError(path, "expected a finite real32 value")
    return number


def _checked_real_array(
    value: Any,
    path: str,
    *,
    size: Optional[int] = None,
) -> list[float]:
    if not isinstance(value, list):
        raise CustomizationError(path, "expected an array")
    if size is not None and len(value) != size:
        raise CustomizationError(path, f"expected an array of length {size}")
    return [
        _checked_real(item, f"{path}[{index}]")
        for index, item in enumerate(value)
    ]


def _validate_required_object_fields(
    value: Any,
    path: str,
    required: frozenset[str],
) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected an object")
    missing = required - set(value)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{path}.{name}", "missing source metadata field")
    unknown = set(value) - required
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.{name}", "unknown source metadata field")
    return value


def _validate_source_metadata(value: Any) -> None:
    metadata = _validate_required_object_fields(
        value,
        "source_metadata",
        frozenset(("art_tool_info", "exporter_info")),
    )
    art_tool = metadata["art_tool_info"]
    if art_tool is not None:
        art_tool = _validate_required_object_fields(
            art_tool,
            "source_metadata.art_tool_info",
            frozenset(
                (
                    "tool_name",
                    "major_version",
                    "minor_version",
                    "revision",
                    "units_per_meter",
                    "origin",
                    "right_vector",
                    "up_vector",
                    "back_vector",
                )
            ),
        )
        _checked_string(
            art_tool["tool_name"],
            "source_metadata.art_tool_info.tool_name",
        )
        for field_name in ("major_version", "minor_version", "revision"):
            _checked_int(
                art_tool[field_name],
                f"source_metadata.art_tool_info.{field_name}",
                -(2**31),
                2**31 - 1,
            )
        _checked_real(
            art_tool["units_per_meter"],
            "source_metadata.art_tool_info.units_per_meter",
        )
        for field_name in (
            "origin",
            "right_vector",
            "up_vector",
            "back_vector",
        ):
            _checked_real_array(
                art_tool[field_name],
                f"source_metadata.art_tool_info.{field_name}",
                size=3,
            )
    exporter = metadata["exporter_info"]
    if exporter is not None:
        exporter = _validate_required_object_fields(
            exporter,
            "source_metadata.exporter_info",
            frozenset(
                (
                    "exporter_name",
                    "major_version",
                    "minor_version",
                    "customization",
                    "build_number",
                )
            ),
        )
        _checked_string(
            exporter["exporter_name"],
            "source_metadata.exporter_info.exporter_name",
        )
        for field_name in (
            "major_version",
            "minor_version",
            "customization",
            "build_number",
        ):
            _checked_int(
                exporter[field_name],
                f"source_metadata.exporter_info.{field_name}",
                -(2**31),
                2**31 - 1,
            )


def _validate_plain_transform(value: Any, path: str) -> None:
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected a transform object")
    required = {"flags", "position", "orientation", "scale_shear"}
    missing = required - set(value)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{path}.{name}", "missing transform field")
    unknown = set(value) - required
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(
            f"{path}.{name}",
            "unknown transform field",
        )
    _checked_int(value["flags"], f"{path}.flags", 0, 2**32 - 1)
    _checked_real_array(value["position"], f"{path}.position", size=3)
    orientation = _checked_real_array(
        value["orientation"],
        f"{path}.orientation",
        size=4,
    )
    if all(component == 0.0 for component in orientation):
        raise CustomizationError(
            f"{path}.orientation",
            "quaternion must not be all zero",
        )
    matrix = value["scale_shear"]
    if (
        isinstance(matrix, list)
        and len(matrix) == 9
        and not any(isinstance(item, list) for item in matrix)
    ):
        matrix = [matrix[0:3], matrix[3:6], matrix[6:9]]
        if isinstance(value, dict):
            value["scale_shear"] = matrix
    if not isinstance(matrix, list) or len(matrix) != 3:
        raise CustomizationError(
            f"{path}.scale_shear",
            "expected a flat or nested 3x3 matrix",
        )
    for row_index, row in enumerate(matrix):
        _checked_real_array(
            row,
            f"{path}.scale_shear[{row_index}]",
            size=3,
        )


def _validate_real_matrix(
    value: Any,
    path: str,
    *,
    rows: int,
    columns: int,
) -> None:
    if not isinstance(value, list) or len(value) != rows:
        raise CustomizationError(path, f"expected a {rows}x{columns} matrix")
    for row_index, row in enumerate(value):
        _checked_real_array(
            row,
            f"{path}[{row_index}]",
            size=columns,
        )


def _validate_timed_vectors(
    value: Any,
    path: str,
    *,
    dimension: Optional[int] = None,
) -> None:
    if not isinstance(value, list):
        raise CustomizationError(path, "expected an array")
    previous_time = -1.0
    for index, key in enumerate(value):
        key_path = f"{path}[{index}]"
        if not isinstance(key, Mapping):
            raise CustomizationError(key_path, "expected a key object")
        if "time" not in key:
            raise CustomizationError(f"{key_path}.time", "missing key field")
        if "value" not in key:
            raise CustomizationError(f"{key_path}.value", "missing key field")
        unknown = set(key) - {"time", "value"}
        if unknown:
            name = sorted(unknown)[0]
            raise CustomizationError(
                f"{key_path}.{name}",
                "unknown key field",
            )
        time = _checked_real(key["time"], f"{key_path}.time")
        if time < 0.0 or time < previous_time:
            raise CustomizationError(
                f"{key_path}.time",
                "key times must be nonnegative and ordered",
            )
        previous_time = time
        _checked_real_array(
            key["value"],
            f"{key_path}.value",
            size=dimension,
        )


def _validate_texture_fields(
    extras: Mapping[str, Any],
    owner_path: str,
) -> None:
    if "images_omitted" in extras and not isinstance(
        extras["images_omitted"],
        bool,
    ):
        raise CustomizationError(
            f"{owner_path}.images_omitted",
            "expected a boolean",
        )
    if "source_texture_index" in extras:
        _checked_int(
            extras["source_texture_index"],
            f"{owner_path}.source_texture_index",
            0,
            MAX_OWNER_ASSOCIATIONS - 1,
        )
    _checked_int(extras["texture_type"], f"{owner_path}.texture_type", 0, 1)
    _checked_int(extras["width"], f"{owner_path}.width", 0, 2**31 - 1)
    _checked_int(extras["height"], f"{owner_path}.height", 0, 2**31 - 1)
    _checked_int(extras["encoding"], f"{owner_path}.encoding", 0, 4)
    _checked_int(
        extras["sub_format"],
        f"{owner_path}.sub_format",
        -(2**31),
        2**31 - 1,
    )
    layout = extras["layout"]
    if not isinstance(layout, Mapping):
        raise CustomizationError(f"{owner_path}.layout", "expected an object")
    layout_fields = {
        "bytes_per_pixel",
        "shift_for_component",
        "bits_for_component",
    }
    if set(layout) != layout_fields:
        field_name = sorted(set(layout) ^ layout_fields)[0]
        raise CustomizationError(
            f"{owner_path}.layout.{field_name}",
            "invalid pixel layout field",
        )
    _checked_int(
        layout["bytes_per_pixel"],
        f"{owner_path}.layout.bytes_per_pixel",
        0,
        16,
    )
    shifts = layout["shift_for_component"]
    bits = layout["bits_for_component"]
    if not isinstance(shifts, list) or len(shifts) != 4:
        raise CustomizationError(
            f"{owner_path}.layout.shift_for_component",
            "expected an array of length 4",
        )
    if not isinstance(bits, list) or len(bits) != 4:
        raise CustomizationError(
            f"{owner_path}.layout.bits_for_component",
            "expected an array of length 4",
        )
    for index, (shift, bit_count) in enumerate(zip(shifts, bits)):
        checked_shift = _checked_int(
            shift,
            f"{owner_path}.layout.shift_for_component[{index}]",
            0,
            31,
        )
        checked_bits = _checked_int(
            bit_count,
            f"{owner_path}.layout.bits_for_component[{index}]",
            0,
            32,
        )
        if checked_shift + checked_bits > 32:
            raise CustomizationError(
                f"{owner_path}.layout.bits_for_component[{index}]",
                "component bit range exceeds 32 bits",
            )
    images = extras["images"]
    if not isinstance(images, list):
        raise CustomizationError(f"{owner_path}.images", "expected an array")
    for image_index, image in enumerate(images):
        image_path = f"{owner_path}.images[{image_index}]"
        if not isinstance(image, Mapping) or set(image) != {"mip_levels"}:
            raise CustomizationError(image_path, "expected a mip-level object")
        levels = image["mip_levels"]
        if not isinstance(levels, list):
            raise CustomizationError(
                f"{image_path}.mip_levels",
                "expected an array",
            )
        for mip_index, mip in enumerate(levels):
            mip_path = f"{image_path}.mip_levels[{mip_index}]"
            if not isinstance(mip, Mapping) or set(mip) != {
                "stride",
                "pixel_bytes_base64",
            }:
                raise CustomizationError(mip_path, "expected a mip object")
            _checked_int(
                mip["stride"],
                f"{mip_path}.stride",
                0,
                2**31 - 1,
            )
            encoded_pixels = mip["pixel_bytes_base64"]
            if not isinstance(encoded_pixels, str):
                raise CustomizationError(
                    f"{mip_path}.pixel_bytes_base64",
                    "expected a base64 string",
                )
            if _utf8_size(
                encoded_pixels,
                f"{mip_path}.pixel_bytes_base64",
            ) > MAX_BLOB_BYTES:
                raise CustomizationError(
                    f"{mip_path}.pixel_bytes_base64",
                    "base64 payload exceeds metadata limit",
                )
            try:
                decoded_pixels = base64.b64decode(
                    encoded_pixels,
                    validate=True,
                )
            except (binascii.Error, ValueError) as exc:
                raise CustomizationError(
                    f"{mip_path}.pixel_bytes_base64",
                    "expected canonical base64",
                ) from exc
            if base64.b64encode(decoded_pixels).decode("ascii") != encoded_pixels:
                raise CustomizationError(
                    f"{mip_path}.pixel_bytes_base64",
                    "expected canonical base64 padding",
                )


def _validate_compact_graph_texture(
    value: Any,
    path: str,
    budget: _Budget,
    depth: int,
) -> None:
    budget.consume(path, depth)
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected a texture object")
    required = {
        "name",
        "texture_type",
        "width",
        "height",
        "encoding",
        "sub_format",
        "layout",
        "images",
    }
    missing = required - set(value)
    unknown = set(value) - (
        required | {"images_omitted", "source_texture_index"}
    )
    if missing or unknown:
        name = sorted(missing or unknown)[0]
        raise CustomizationError(
            f"{path}.{name}",
            "invalid compact texture field",
        )
    _checked_string(value["name"], f"{path}.name")
    _validate_texture_fields(
        {key: item for key, item in value.items() if key != "name"},
        path,
    )


def _validate_material_graph_node(
    value: Any,
    path: str,
    budget: _Budget,
    depth: int,
) -> None:
    budget.consume(path, depth)
    if depth >= MAX_REFLECTION_DEPTH:
        raise CustomizationError(
            path,
            f"material graph nesting exceeds {MAX_REFLECTION_DEPTH} levels",
        )
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected a material object")
    required = {"name", "maps", "texture"}
    if set(value) != required:
        name = sorted(set(value) ^ required)[0]
        raise CustomizationError(
            f"{path}.{name}",
            "invalid canonical material field",
        )
    _checked_string(value["name"], f"{path}.name")
    _validate_material_graph_fields(
        value["maps"],
        value["texture"],
        path,
        budget,
        depth,
    )


def _validate_material_graph_fields(
    maps: Any,
    texture: Any,
    path: str,
    budget: _Budget,
    depth: int,
) -> None:
    if not isinstance(maps, list):
        raise CustomizationError(f"{path}.maps", "expected an array")
    if len(maps) > MAX_OWNER_ASSOCIATIONS:
        raise CustomizationError(
            f"{path}.maps",
            "too many material maps",
        )
    if texture is not None:
        _validate_compact_graph_texture(
            texture,
            f"{path}.texture",
            budget,
            depth + 1,
        )
    for map_index, material_map in enumerate(maps):
        map_path = f"{path}.maps[{map_index}]"
        budget.consume(map_path, depth + 1)
        if (
            not isinstance(material_map, Mapping)
            or set(material_map) != {"usage", "texture", "material"}
        ):
            raise CustomizationError(
                map_path,
                "expected a canonical material map object",
            )
        _checked_string(material_map["usage"], f"{map_path}.usage")
        if material_map["texture"] is not None:
            _validate_compact_graph_texture(
                material_map["texture"],
                f"{map_path}.texture",
                budget,
                depth + 2,
            )
        if material_map["material"] is not None:
            _validate_material_graph_node(
                material_map["material"],
                f"{map_path}.material",
                budget,
                depth + 1,
            )


_CURVE_FORMATS = frozenset(
    (
        "DaKeyframes32f",
        "DaK32fC32f",
        "DaIdentity",
        "DaConstant32f",
        "D3Constant32f",
        "D4Constant32f",
        "DaK16uC16u",
        "DaK8uC8u",
        "D4nK16uC15u",
        "D4nK8uC7u",
        "D3K16uC16u",
        "D3K8uC8u",
        "D9i1K16uC16u",
        "D9i3K16uC16u",
        "D9i1K8uC8u",
        "D9i3K8uC8u",
        "D3i1K32fC32f",
        "D3i1K16uC16u",
        "D3i1K8uC8u",
    )
)


_CURVE_DATA_FIELDS: dict[str, dict[str, str]] = {
    "DaKeyframes32f": {
        "dimension": "u16",
        "controls": "real_array",
    },
    "DaK32fC32f": {
        "knots": "real_array",
        "controls": "real_array",
    },
    "DaIdentity": {"dimension": "u16"},
    "DaConstant32f": {"controls": "real_array"},
    "D3Constant32f": {"controls": "real3"},
    "D4Constant32f": {"controls": "real4"},
    "DaK16uC16u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scale_offsets": "real_array",
        "knots_controls": "u16_array",
    },
    "DaK8uC8u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scale_offsets": "real_array",
        "knots_controls": "u8_array",
    },
    "D4nK16uC15u": {
        "scale_offset_table_entries": "u16",
        "one_over_knot_scale": "real",
        "knots_controls": "u16_array",
    },
    "D4nK8uC7u": {
        "scale_offset_table_entries": "u16",
        "one_over_knot_scale": "real",
        "knots_controls": "u8_array",
    },
    "D3K16uC16u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u16_array",
    },
    "D3K8uC8u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u8_array",
    },
    "D9i1K16uC16u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scale": "real",
        "control_offset": "real",
        "knots_controls": "u16_array",
    },
    "D9i3K16uC16u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u16_array",
    },
    "D9i1K8uC8u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scale": "real",
        "control_offset": "real",
        "knots_controls": "u8_array",
    },
    "D9i3K8uC8u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u8_array",
    },
    "D3i1K32fC32f": {
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "real_array",
    },
    "D3i1K16uC16u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u16_array",
    },
    "D3i1K8uC8u": {
        "one_over_knot_scale_trunc": "u16",
        "control_scales": "real3",
        "control_offsets": "real3",
        "knots_controls": "u8_array",
    },
}


def _validate_curve_data_payload(
    value: Any,
    variant: str,
    path: str,
) -> None:
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected a CurveData object")
    schema = _CURVE_DATA_FIELDS[variant]
    missing = set(schema) - set(value)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{path}.{name}", "missing CurveData field")
    unknown = set(value) - set(schema)
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.{name}", "unknown CurveData field")
    for field_name, field_type in schema.items():
        member_path = f"{path}.{field_name}"
        member_value = value[field_name]
        if field_type == "u16":
            _checked_int(member_value, member_path, 0, 2**16 - 1)
        elif field_type == "real":
            _checked_real(member_value, member_path)
        elif field_type == "real3":
            _checked_real_array(member_value, member_path, size=3)
        elif field_type == "real4":
            _checked_real_array(member_value, member_path, size=4)
        elif field_type == "real_array":
            _checked_real_array(member_value, member_path)
        elif field_type in {"u8_array", "u16_array"}:
            if not isinstance(member_value, list):
                raise CustomizationError(member_path, "expected an array")
            maximum = 2**8 - 1 if field_type == "u8_array" else 2**16 - 1
            for index, item in enumerate(member_value):
                _checked_int(item, f"{member_path}[{index}]", 0, maximum)


def _validate_raw_curve(value: Any, path: str) -> None:
    if not isinstance(value, Mapping):
        raise CustomizationError(path, "expected a raw Curve object")
    required = {"data", "degree", "format"}
    missing = required - set(value)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{path}.{name}", "missing raw Curve field")
    unknown = set(value) - required
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.{name}", "unknown raw Curve field")
    _checked_int(value["degree"], f"{path}.degree", 0, 255)
    curve_format = _checked_string(
        value["format"],
        f"{path}.format",
        allow_empty=False,
    )
    if curve_format not in _CURVE_FORMATS:
        raise CustomizationError(
            f"{path}.format",
            f"unknown CurveFormat {curve_format!r}",
        )
    data = value["data"]
    if not isinstance(data, Mapping) or len(data) != 1:
        raise CustomizationError(
            f"{path}.data",
            "expected one CurveData variant",
        )
    variant = next(iter(data))
    if variant not in _CURVE_FORMATS:
        raise CustomizationError(
            f"{path}.data.{variant}",
            "unknown CurveData variant",
        )
    if variant != curve_format:
        raise CustomizationError(
            f"{path}.format",
            f"does not match CurveData variant {variant!r}",
        )
    _validate_curve_data_payload(
        data[variant],
        variant,
        f"{path}.data.{variant}",
    )
    _validate_json_value(value, path, _Budget(), 0)


def _validate_mesh_bone_bindings(value: Any, path: str) -> None:
    if not isinstance(value, list):
        raise CustomizationError(path, "expected an array")
    if len(value) > 256:
        raise CustomizationError(path, "exceeds 256 mesh bone bindings")
    required = {
        "bone_name",
        "obb_min",
        "obb_max",
        "triangle_indices",
    }
    for binding_index, binding in enumerate(value):
        binding_path = f"{path}[{binding_index}]"
        if not isinstance(binding, Mapping):
            raise CustomizationError(binding_path, "expected an object")
        missing = required - set(binding)
        if missing:
            field_name = sorted(missing)[0]
            raise CustomizationError(
                f"{binding_path}.{field_name}",
                "missing bone binding field",
            )
        unknown = set(binding) - required
        if unknown:
            field_name = sorted(unknown)[0]
            raise CustomizationError(
                f"{binding_path}.{field_name}",
                "unknown bone binding field",
            )
        _checked_string(
            binding["bone_name"],
            f"{binding_path}.bone_name",
            allow_empty=False,
        )
        obb_min = _checked_real_array(
            binding["obb_min"],
            f"{binding_path}.obb_min",
            size=3,
        )
        obb_max = _checked_real_array(
            binding["obb_max"],
            f"{binding_path}.obb_max",
            size=3,
        )
        for axis, (minimum, maximum) in enumerate(
            zip(obb_min, obb_max)
        ):
            if minimum > maximum:
                raise CustomizationError(
                    f"{binding_path}.obb_min[{axis}]",
                    "must not exceed the matching obb_max component",
                )
        triangle_indices = binding["triangle_indices"]
        triangle_path = f"{binding_path}.triangle_indices"
        if not isinstance(triangle_indices, list):
            raise CustomizationError(
                triangle_path,
                "expected an array",
            )
        if len(triangle_indices) > 16_777_216:
            raise CustomizationError(
                triangle_path,
                "exceeds 16777216 triangle indices",
            )
        for triangle_index, value in enumerate(triangle_indices):
            _checked_int(
                value,
                f"{triangle_path}[{triangle_index}]",
                0,
                2**31 - 1,
            )


def _validate_mesh_material_indices(value: Any, path: str) -> None:
    if not isinstance(value, list):
        raise CustomizationError(path, "expected an array")
    if len(value) > MAX_OWNER_ASSOCIATIONS:
        raise CustomizationError(path, "too many mesh material bindings")
    for binding_index, source_index in enumerate(value):
        _checked_int(
            source_index,
            f"{path}[{binding_index}]",
            -1,
            2**31 - 1,
        )


def _validate_owner_association_fields(
    owner_path: str,
    extras: Mapping[str, Any],
) -> None:
    kind = _owner_kind(owner_path)
    required_by_kind = {
        "texture": {
            "texture_type",
            "width",
            "height",
            "encoding",
            "sub_format",
            "layout",
            "images",
        },
        "model": {"initial_placement"},
        "bone": {"parent_index"},
        "animation": {
            "duration",
            "time_step",
            "oversampling",
            "default_loop_count",
            "track_group_source_names",
            "flags",
            "track_group_indices",
        },
        "group": {
            "flags",
            "initial_placement",
            "transform_lod_errors",
            "loop_translation",
            "periodic_loop",
        },
    }
    required = required_by_kind.get(kind, set())
    if kind == "track":
        if ".transform_tracks[" in owner_path:
            required = {
                "flags",
                "position_keys",
                "rotation_keys",
                "scale_keys",
            }
        elif ".vector_tracks[" in owner_path:
            required = {"track_key", "dimension", "keys"}
        else:
            required = {"entries"}
    missing = required - set(extras)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{owner_path}.{name}", "missing owner field")
    if kind == "texture":
        allowed = set(required)
        allowed.add("images_omitted")
    elif kind == "bone":
        allowed = {
            "parent_index",
            "local_transform",
            "inverse_world_4x4",
            "lod_error",
        }
    elif kind == "skeleton":
        allowed = {"lod_type"}
    elif kind == "mesh":
        allowed = {"bone_bindings", "material_indices"}
    elif kind == "material":
        allowed = {"maps", "texture"}
    else:
        allowed = set(required)
    if kind == "track" and ".transform_tracks[" in owner_path:
        allowed.update(
            {
                "raw_position_curve",
                "raw_orientation_curve",
                "raw_scale_shear_curve",
            }
        )
    elif kind == "track" and ".vector_tracks[" in owner_path:
        allowed.add("raw_value_curve")
    unknown = set(extras) - allowed
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(
            f"{owner_path}.{name}",
            "unknown owner field",
        )

    if kind == "mesh" and "bone_bindings" in extras:
        _validate_mesh_bone_bindings(
            extras["bone_bindings"],
            f"{owner_path}.bone_bindings",
        )
    if kind == "mesh" and "material_indices" in extras:
        _validate_mesh_material_indices(
            extras["material_indices"],
            f"{owner_path}.material_indices",
        )

    if kind == "skeleton" and "lod_type" in extras:
        _checked_int(
            extras["lod_type"],
            f"{owner_path}.lod_type",
            0,
            2,
        )

    if kind == "texture":
        _validate_texture_fields(extras, owner_path)
    elif kind == "material":
        graph_fields = {"maps", "texture"}
        present_graph = graph_fields & set(extras)
        if present_graph and present_graph != graph_fields:
            name = sorted(graph_fields - present_graph)[0]
            raise CustomizationError(
                f"{owner_path}.{name}",
                "missing canonical material graph field",
            )
        if present_graph:
            _validate_material_graph_fields(
                extras["maps"],
                extras["texture"],
                owner_path,
                _Budget(),
                0,
            )
    elif kind == "model":
        _validate_plain_transform(
            extras["initial_placement"],
            f"{owner_path}.initial_placement",
        )
    elif kind == "bone":
        _checked_int(
            extras["parent_index"],
            f"{owner_path}.parent_index",
            -1,
            2**31 - 1,
        )
        fidelity_fields = {
            "local_transform",
            "inverse_world_4x4",
            "lod_error",
        }
        present_fidelity = fidelity_fields & set(extras)
        if present_fidelity and present_fidelity != fidelity_fields:
            name = sorted(fidelity_fields - present_fidelity)[0]
            raise CustomizationError(
                f"{owner_path}.{name}",
                "missing source bone fidelity field",
            )
        if present_fidelity:
            _validate_plain_transform(
                extras["local_transform"],
                f"{owner_path}.local_transform",
            )
            _validate_real_matrix(
                extras["inverse_world_4x4"],
                f"{owner_path}.inverse_world_4x4",
                rows=4,
                columns=4,
            )
            _checked_real(
                extras["lod_error"],
                f"{owner_path}.lod_error",
            )
    elif kind == "animation":
        duration = _checked_real(
            extras["duration"],
            f"{owner_path}.duration",
        )
        if duration < 0.0:
            raise CustomizationError(
                f"{owner_path}.duration",
                "must be nonnegative",
            )
        time_step = _checked_real(
            extras["time_step"],
            f"{owner_path}.time_step",
        )
        if time_step < 0.0:
            raise CustomizationError(
                f"{owner_path}.time_step",
                "must be nonnegative",
            )
        oversampling = _checked_real(
            extras["oversampling"],
            f"{owner_path}.oversampling",
        )
        if oversampling < 0.0:
            raise CustomizationError(
                f"{owner_path}.oversampling",
                "must be nonnegative",
            )
        _checked_int(
            extras["default_loop_count"],
            f"{owner_path}.default_loop_count",
            -(2**31),
            2**31 - 1,
        )
        _checked_int(
            extras["flags"],
            f"{owner_path}.flags",
            0,
            2**32 - 1,
        )
        raw_indices = extras["track_group_indices"]
        raw_source_names = extras["track_group_source_names"]
        if not isinstance(raw_indices, list):
            raise CustomizationError(
                f"{owner_path}.track_group_indices",
                "expected an array",
            )
        if (
            not isinstance(raw_source_names, list)
            or len(raw_source_names) != len(raw_indices)
        ):
            raise CustomizationError(
                f"{owner_path}.track_group_source_names",
                "must be an array parallel to track_group_indices",
            )
        local_indices = []
        for index, (item, source_name) in enumerate(
            zip(raw_indices, raw_source_names)
        ):
            if item is not None:
                local_indices.append(
                    _checked_int(
                        item,
                        f"{owner_path}.track_group_indices[{index}]",
                        0,
                        2**31 - 1,
                    )
                )
            if source_name is not None:
                _checked_string(
                    source_name,
                    f"{owner_path}.track_group_source_names[{index}]",
                    allow_empty=False,
                )
        if len(local_indices) != len(set(local_indices)):
            raise CustomizationError(
                f"{owner_path}.track_group_indices",
                "contains duplicate group indices",
            )
    elif kind == "group":
        _checked_int(extras["flags"], f"{owner_path}.flags", 0, 2**32 - 1)
        _validate_plain_transform(
            extras["initial_placement"],
            f"{owner_path}.initial_placement",
        )
        _checked_real_array(
            extras["transform_lod_errors"],
            f"{owner_path}.transform_lod_errors",
        )
        _checked_real_array(
            extras["loop_translation"],
            f"{owner_path}.loop_translation",
            size=3,
        )
        loop = extras["periodic_loop"]
        if loop is not None:
            if not isinstance(loop, Mapping):
                raise CustomizationError(
                    f"{owner_path}.periodic_loop",
                    "expected an object or null",
                )
            required_loop_fields = {
                "radius",
                "d_angle",
                "d_z",
                "basis_x",
                "basis_y",
                "axis",
            }
            missing_loop_fields = required_loop_fields - set(loop)
            if missing_loop_fields:
                name = sorted(missing_loop_fields)[0]
                raise CustomizationError(
                    f"{owner_path}.periodic_loop.{name}",
                    "missing periodic loop field",
                )
            unknown_loop_fields = set(loop) - required_loop_fields
            if unknown_loop_fields:
                name = sorted(unknown_loop_fields)[0]
                raise CustomizationError(
                    f"{owner_path}.periodic_loop.{name}",
                    "unknown periodic loop field",
                )
            for name in ("radius", "d_angle", "d_z"):
                _checked_real(loop[name], f"{owner_path}.periodic_loop.{name}")
            for name in ("basis_x", "basis_y", "axis"):
                _checked_real_array(
                    loop[name],
                    f"{owner_path}.periodic_loop.{name}",
                    size=3,
                )
    elif kind == "track":
        if ".transform_tracks[" in owner_path:
            _checked_int(
                extras["flags"],
                f"{owner_path}.flags",
                0,
                2**32 - 1,
            )
            _validate_timed_vectors(
                extras["position_keys"],
                f"{owner_path}.position_keys",
                dimension=3,
            )
            _validate_timed_vectors(
                extras["rotation_keys"],
                f"{owner_path}.rotation_keys",
                dimension=4,
            )
            _validate_timed_vectors(
                extras["scale_keys"],
                f"{owner_path}.scale_keys",
                dimension=9,
            )
            for field_name in (
                "raw_position_curve",
                "raw_orientation_curve",
                "raw_scale_shear_curve",
            ):
                if field_name in extras:
                    _validate_raw_curve(
                        extras[field_name],
                        f"{owner_path}.{field_name}",
                    )
        elif ".vector_tracks[" in owner_path:
            _checked_int(
                extras["track_key"],
                f"{owner_path}.track_key",
                0,
                2**32 - 1,
            )
            dimension = _checked_int(
                extras["dimension"],
                f"{owner_path}.dimension",
                1,
                65_536,
            )
            _validate_timed_vectors(
                extras["keys"],
                f"{owner_path}.keys",
                dimension=dimension,
            )
            if "raw_value_curve" in extras:
                _validate_raw_curve(
                    extras["raw_value_curve"],
                    f"{owner_path}.raw_value_curve",
                )
        else:
            entries = extras["entries"]
            if not isinstance(entries, list):
                raise CustomizationError(f"{owner_path}.entries", "expected an array")
            previous_time = -1.0
            for index, entry in enumerate(entries):
                entry_path = f"{owner_path}.entries[{index}]"
                if not isinstance(entry, Mapping):
                    raise CustomizationError(entry_path, "expected an entry object")
                if "time" not in entry:
                    raise CustomizationError(f"{entry_path}.time", "missing entry field")
                if "text" not in entry:
                    raise CustomizationError(f"{entry_path}.text", "missing entry field")
                unknown = set(entry) - {"time", "text"}
                if unknown:
                    name = sorted(unknown)[0]
                    raise CustomizationError(
                        f"{entry_path}.{name}",
                        "unknown entry field",
                    )
                time = _checked_real(entry["time"], f"{entry_path}.time")
                if time < 0.0 or time < previous_time:
                    raise CustomizationError(
                        f"{entry_path}.time",
                        "entry times must be nonnegative and ordered",
                    )
                previous_time = time
                _checked_string(entry["text"], f"{entry_path}.text")


@dataclass
class _TypeDefinitionContext:
    identities: dict[str, tuple[list[Any], str, str]] = field(
        default_factory=dict
    )
    references: list[tuple[str, str]] = field(default_factory=list)
    scanned_nodes: int = 0


@dataclass
class _TypeGraphWorkBudget:
    units: int = 0

    def consume(
        self,
        path: str,
        amount: int,
        operation: str,
    ) -> None:
        self.units += amount
        if self.units > MAX_TYPE_GRAPH_WORK:
            raise CustomizationError(
                path,
                f"{operation} work exceeds "
                f"{MAX_TYPE_GRAPH_WORK} nodes and members",
            )


def _checked_type_identity(value: Any, path: str) -> str:
    if not isinstance(value, str):
        raise CustomizationError(path, "expected string")
    message = "type identity must be 1..128 UTF-8 bytes without NUL"
    if not value or "\x00" in value:
        raise CustomizationError(path, message)
    try:
        byte_count = len(value.encode("utf-8"))
    except UnicodeEncodeError:
        raise CustomizationError(path, message) from None
    if byte_count > MAX_TYPE_IDENTITY_BYTES:
        raise CustomizationError(path, message)
    return value


def _collect_type_definition_identities(
    value: Any,
    path: str,
    context: _TypeDefinitionContext,
    depth: int,
) -> None:
    """Collect one type graph before resolving its forward references."""
    if depth >= MAX_REFLECTION_DEPTH:
        raise CustomizationError(
            path,
            f"maximum nesting depth is {MAX_REFLECTION_DEPTH}",
        )
    if isinstance(value, list):
        context.scanned_nodes += 1
        if context.scanned_nodes > MAX_REFLECTION_NODES:
            raise CustomizationError(
                path,
                f"maximum node count is {MAX_REFLECTION_NODES}",
            )
        for index, member in enumerate(value):
            if not isinstance(member, dict):
                continue
            reference_type = member.get("reference_type")
            if reference_type is not None:
                _collect_type_definition_identities(
                    reference_type,
                    f"{path}[{index}].reference_type",
                    context,
                    depth + 1,
                )
        return
    if not isinstance(value, dict):
        return

    if "$ref" in value:
        unknown = set(value) - {"$ref"}
        if unknown:
            name = sorted(unknown)[0]
            raise CustomizationError(f"{path}.{name}", "unknown field")
        reference_path = f"{path}.$ref"
        identity = _checked_type_identity(
            value["$ref"],
            reference_path,
        )
        context.references.append((identity, reference_path))
        return

    if "$id" in value:
        allowed = {"$id", "members"}
        unknown = set(value) - allowed
        if unknown:
            name = sorted(unknown)[0]
            raise CustomizationError(f"{path}.{name}", "unknown field")
        if "members" not in value:
            raise CustomizationError(
                f"{path}.members",
                "missing required field",
            )
        identity_path = f"{path}.$id"
        identity = _checked_type_identity(value["$id"], identity_path)
        existing = context.identities.get(identity)
        if existing is not None:
            raise CustomizationError(
                identity_path,
                f"duplicate type identity '{identity}' "
                f"(first at {existing[2]})",
            )
        members = value["members"]
        if not isinstance(members, list):
            raise CustomizationError(
                f"{path}.members",
                "expected array",
            )
        context.identities[identity] = (
            members,
            f"{path}.members",
            identity_path,
        )
        _collect_type_definition_identities(
            members,
            f"{path}.members",
            context,
            depth,
        )


def _validate_type_definition_node(
    value: Any,
    path: str,
    budget: _Budget,
    depth: int,
    context: _TypeDefinitionContext,
) -> None:
    if isinstance(value, dict):
        if "$ref" in value:
            return
        if "$id" in value:
            _validate_type_definition_node(
                value["members"],
                f"{path}.members",
                budget,
                depth,
                context,
            )
            return
        raise CustomizationError(
            path,
            "expected a type definition array or identity marker",
        )

    budget.consume(path, depth)
    if not isinstance(value, list) or not value:
        raise CustomizationError(
            path,
            "expected a non-empty type definition array",
        )
    if len(value) > MAX_TYPE_MEMBERS:
        raise CustomizationError(path, f"exceeds {MAX_TYPE_MEMBERS} members")
    end_indices = [
        index
        for index, member in enumerate(value)
        if isinstance(member, dict) and member.get("member_type") == "End"
    ]
    if not end_indices:
        raise CustomizationError(
            path,
            "type definition must contain an End member",
        )
    if end_indices != [len(value) - 1]:
        raise CustomizationError(
            f"{path}[{end_indices[0] + 1}]",
            "member appears after End marker",
        )
    referenced_types = {
        "Inline",
        "Reference",
        "ReferenceToArray",
        "ArrayOfReferences",
    }
    for index, member in enumerate(value):
        member_path = f"{path}[{index}]"
        if not isinstance(member, dict):
            raise CustomizationError(
                member_path,
                "expected a type member object",
            )
        required_fields = {
            "member_type",
            "name",
            "reference_type",
            "array_width",
            "extra",
        }
        missing = required_fields - set(member)
        if missing:
            missing_name = sorted(missing)[0]
            raise CustomizationError(
                f"{member_path}.{missing_name}",
                "missing required field",
            )
        unknown = set(member) - required_fields
        if unknown:
            unknown_name = sorted(unknown)[0]
            raise CustomizationError(
                f"{member_path}.{unknown_name}",
                "unknown type member field",
            )
        member_type = member["member_type"]
        if member_type not in _MEMBER_TYPES:
            raise CustomizationError(
                f"{member_path}.member_type",
                "unknown Granny member type",
            )
        name = member["name"]
        reference_type = member["reference_type"]
        array_width = _checked_int(
            member["array_width"],
            f"{member_path}.array_width",
            0,
            2**31 - 1,
        )
        extra = member["extra"]
        if not isinstance(extra, list) or len(extra) != 3:
            raise CustomizationError(
                f"{member_path}.extra",
                "expected exactly three integers",
            )
        for extra_index, item in enumerate(extra):
            _checked_int(
                item,
                f"{member_path}.extra[{extra_index}]",
                -(2**31),
                2**31 - 1,
            )
        if member_type == "End":
            if (
                name is not None
                or reference_type is not None
                or array_width != 0
                or extra != [0, 0, 0]
            ):
                raise CustomizationError(
                    member_path,
                    "End marker must use the canonical empty schema",
                )
            continue
        _checked_string(name, f"{member_path}.name", allow_empty=False)
        if member_type in referenced_types and reference_type is None:
            raise CustomizationError(
                f"{member_path}.reference_type",
                f"{member_type} member requires a referenced type",
            )
        if reference_type is not None:
            _validate_type_definition_node(
                reference_type,
                f"{member_path}.reference_type",
                budget,
                depth + 1,
                context,
            )


def _validate_type_def(
    value: Any,
    path: str,
    budget: _Budget,
    depth: int,
) -> _TypeDefinitionContext:
    context = _TypeDefinitionContext()
    _collect_type_definition_identities(value, path, context, depth)
    for identity, reference_path in context.references:
        if identity not in context.identities:
            raise CustomizationError(
                reference_path,
                f"unknown type identity '{identity}'",
            )
    _validate_type_definition_node(value, path, budget, depth, context)
    return context


def _resolved_type_definition(
    value: Any,
    path: str,
    context: _TypeDefinitionContext,
) -> tuple[list[Any], str, Optional[str]]:
    if isinstance(value, list):
        return value, path, None
    if "$id" in value:
        identity = value["$id"]
        members, members_path, _identity_path = context.identities[identity]
        return members, members_path, identity
    identity = value["$ref"]
    members, members_path, _identity_path = context.identities[identity]
    return members, members_path, identity


def _type_definition_fingerprint(
    type_def: Any,
    path: str,
    context: _TypeDefinitionContext,
) -> bytes:
    """Hash the native compatibility tree without expanding shared DAGs."""
    memo: dict[
        tuple[tuple[str, Any], frozenset[tuple[str, Any]]],
        bytes,
    ] = {}
    work_budget = _TypeGraphWorkBudget()

    def member_payload(member: Mapping[str, Any]) -> bytes:
        return json.dumps(
            {
                "array_width": member["array_width"],
                "extra": member["extra"],
                "member_type": member["member_type"],
                "name": member["name"],
            },
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        ).encode("utf-8")

    def finish(
        members: Sequence[Mapping[str, Any]],
        references: Sequence[Optional[bytes]],
    ) -> bytes:
        digest = hashlib.blake2b(digest_size=16)
        digest.update(b"gr2-type-definition-v1\0")
        digest.update(len(members).to_bytes(8, "little"))
        for member, reference in zip(members, references):
            payload = member_payload(member)
            digest.update(len(payload).to_bytes(8, "little"))
            digest.update(payload)
            if reference is None:
                digest.update(b"\0")
            else:
                digest.update(b"\1")
                digest.update(reference)
            if member["member_type"] == "End":
                break
        return digest.digest()

    end_member = {
        "member_type": "End",
        "name": None,
        "reference_type": None,
        "array_width": 0,
        "extra": [0, 0, 0],
    }
    end_fingerprint = finish((end_member,), (None,))

    def visit(
        node: Any,
        node_path: str,
        active: frozenset[tuple[str, Any]],
    ) -> bytes:
        members, members_path, identity = _resolved_type_definition(
            node,
            node_path,
            context,
        )
        node_key: tuple[str, Any] = (
            ("identity", identity)
            if identity is not None
            else ("legacy", id(members))
        )
        if node_key in active:
            return end_fingerprint
        cache_key = (node_key, active)
        cached = memo.get(cache_key)
        if cached is not None:
            return cached

        work_budget.consume(
            node_path,
            1 + len(members),
            "type fingerprint",
        )
        nested_active = active | frozenset((node_key,))
        references: list[Optional[bytes]] = []
        for index, member in enumerate(members):
            reference_type = member.get("reference_type")
            references.append(
                visit(
                    reference_type,
                    f"{members_path}[{index}].reference_type",
                    nested_active,
                )
                if reference_type is not None
                else None
            )
            if member["member_type"] == "End":
                break
        result = finish(members, references)
        memo[cache_key] = result
        return result

    return visit(type_def, path, frozenset())


def _validate_reflected_value(value: Any, path: str, budget: _Budget, depth: int) -> None:
    budget.consume(path, depth)
    if not isinstance(value, dict):
        raise CustomizationError(path, "expected a tagged ReflectedValue object")
    kind = value.get("kind")
    if kind not in _REFLECTED_KINDS:
        raise CustomizationError(f"{path}.kind", "unknown reflected value kind")
    has_value = "value" in value
    payload = value.get("value")
    if kind == "null":
        if has_value:
            raise CustomizationError(f"{path}.value", "null values must omit the value field")
    elif not has_value:
        raise CustomizationError(f"{path}.value", f"{kind} value is missing its payload")
    elif kind == "bool":
        if not isinstance(payload, bool):
            raise CustomizationError(f"{path}.value", "expected a boolean")
    elif kind == "signed":
        _checked_int(payload, f"{path}.value", -(2**63), 2**63 - 1)
    elif kind == "unsigned":
        _checked_int(payload, f"{path}.value", 0, 2**64 - 1)
    elif kind == "real":
        if isinstance(payload, bool) or not isinstance(payload, (int, float)):
            raise CustomizationError(f"{path}.value", "expected a finite number")
        try:
            finite_payload = float(payload)
        except (OverflowError, TypeError, ValueError) as exc:
            raise CustomizationError(
                f"{path}.value",
                "expected a finite number",
            ) from exc
        if not math.isfinite(finite_payload):
            raise CustomizationError(f"{path}.value", "expected a finite number")
    elif kind == "string":
        _checked_string(payload, f"{path}.value")
    elif kind == "bytes":
        value_path = f"{path}.value"
        if isinstance(payload, list):
            if len(payload) > MAX_BLOB_BYTES:
                raise CustomizationError(
                    value_path,
                    f"decoded byte array exceeds {MAX_BLOB_BYTES} bytes",
                )
            for index, item in enumerate(payload):
                _checked_int(
                    item,
                    f"{value_path}[{index}]",
                    0,
                    255,
                )
            decoded = bytes(payload)
            value["value"] = base64.b64encode(decoded).decode("ascii")
        elif isinstance(payload, str):
            maximum_encoded_bytes = 4 * ((MAX_BLOB_BYTES + 2) // 3)
            if len(payload) > maximum_encoded_bytes:
                raise CustomizationError(
                    value_path,
                    f"decoded byte array exceeds {MAX_BLOB_BYTES} bytes",
                )
            try:
                decoded = base64.b64decode(payload, validate=True)
            except (binascii.Error, ValueError):
                raise CustomizationError(
                    value_path,
                    "expected canonical padded RFC4648 base64",
                ) from None
            if base64.b64encode(decoded).decode("ascii") != payload:
                raise CustomizationError(
                    value_path,
                    "expected canonical padded RFC4648 base64",
                )
            if len(decoded) > MAX_BLOB_BYTES:
                raise CustomizationError(
                    value_path,
                    f"decoded byte array exceeds {MAX_BLOB_BYTES} bytes",
                )
        else:
            raise CustomizationError(
                value_path,
                "expected canonical base64 or legacy byte array",
            )
        budget.allocate(len(decoded), value_path)
    elif kind == "array":
        if not isinstance(payload, list):
            raise CustomizationError(f"{path}.value", "expected an array")
        for index, item in enumerate(payload):
            _validate_reflected_value(item, f"{path}.value[{index}]", budget, depth + 1)
    elif kind == "object":
        if not isinstance(payload, dict):
            raise CustomizationError(f"{path}.value", "expected an object")
        for name, item in payload.items():
            _checked_string(name, f"{path}.value.<member>", allow_empty=False)
            _validate_reflected_value(item, f"{path}.value.{name}", budget, depth + 1)
    elif kind == "typed_variant":
        if not isinstance(payload, dict):
            raise CustomizationError(f"{path}.value", "expected a typed variant object")
        if "type_def" not in payload:
            raise CustomizationError(f"{path}.value.type_def", "missing required field")
        if "value" not in payload:
            raise CustomizationError(f"{path}.value.value", "missing required field")
        nested_unknown = set(payload) - {"type_def", "value"}
        if nested_unknown:
            name = sorted(nested_unknown)[0]
            raise CustomizationError(
                f"{path}.value.{name}",
                "unknown typed variant field",
            )
        _validate_type_def(payload["type_def"], f"{path}.value.type_def", budget, depth + 1)
        _validate_reflected_value(payload["value"], f"{path}.value.value", budget, depth + 1)
    unknown = set(value) - {"kind", "value"}
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(
            f"{path}.{name}",
            "unknown ReflectedValue field",
        )


def _reflected_kind(value: Mapping[str, Any], path: str) -> str:
    kind = value.get("kind")
    if kind not in _REFLECTED_KINDS:
        raise CustomizationError(f"{path}.kind", "unknown reflected value kind")
    return str(kind)


def _fixed_reflected_items(
    value: Mapping[str, Any],
    width: int,
    path: str,
) -> tuple[Mapping[str, Any], ...]:
    if width == 1:
        return (value,)
    if _reflected_kind(value, path) != "array":
        raise CustomizationError(path, f"expected array of width {width}")
    items = value.get("value")
    if not isinstance(items, list) or len(items) != width:
        actual = len(items) if isinstance(items, list) else 0
        raise CustomizationError(path, f"expected array of width {width}, got {actual}")
    return tuple(items)


def _effective_array_width(member_type: str, array_width: int) -> int:
    if member_type in {
        "Reference",
        "ReferenceToArray",
        "ArrayOfReferences",
        "VariantReference",
        "ReferenceToVariantArray",
        "EmptyReference",
        "String",
    }:
        return 1
    return max(1, array_width)


def _is_compact_byte_reference_type(
    reference_type: Any,
    path: str,
    context: _TypeDefinitionContext,
) -> bool:
    members, _members_path, _identity = _resolved_type_definition(
        reference_type,
        path,
        context,
    )
    if len(members) != 2:
        return False
    byte_member, end_member = members
    return (
        isinstance(byte_member, Mapping)
        and byte_member.get("member_type") == "UInt8"
        and byte_member.get("name") == "UInt8"
        and byte_member.get("array_width") in {0, 1}
        and byte_member.get("extra") == [0, 0, 0]
        and byte_member.get("reference_type") is None
        and isinstance(end_member, Mapping)
        and end_member.get("member_type") == "End"
        and end_member.get("name") is None
        and end_member.get("reference_type") is None
        and end_member.get("array_width") == 0
        and end_member.get("extra") == [0, 0, 0]
    )


def _checked_type_size(
    type_def: Any,
    pointer_size: int,
    path: str,
    context: _TypeDefinitionContext,
    size_cache: Optional[dict[tuple[str, Any], int]] = None,
    work_budget: Optional[_TypeGraphWorkBudget] = None,
    active_nodes: frozenset[tuple[str, Any]] = frozenset(),
) -> int:
    if size_cache is None:
        size_cache = {}
    if work_budget is None:
        work_budget = _TypeGraphWorkBudget()
    members, members_path, identity = _resolved_type_definition(
        type_def,
        path,
        context,
    )
    node_key: tuple[str, Any] = (
        ("identity", identity)
        if identity is not None
        else ("legacy", id(members))
    )
    if node_key in active_nodes:
        cycle_path = (
            f"{path}.$ref"
            if isinstance(type_def, Mapping) and "$ref" in type_def
            else path
        )
        raise CustomizationError(
            cycle_path,
            "inline type identity cycle has no finite size",
        )
    cached = size_cache.get(node_key)
    if cached is not None:
        return cached
    work_budget.consume(
        path,
        1 + len(members),
        "type size",
    )
    active_nodes = active_nodes | frozenset((node_key,))

    unit_sizes = {
        "Int8": 1,
        "UInt8": 1,
        "BinormalInt8": 1,
        "NormalUInt8": 1,
        "Int16": 2,
        "UInt16": 2,
        "BinormalInt16": 2,
        "NormalUInt16": 2,
        "Real16": 2,
        "Int32": 4,
        "UInt32": 4,
        "Real32": 4,
        "Reference": pointer_size,
        "String": pointer_size,
        "EmptyReference": pointer_size,
        "ReferenceToArray": 4 + pointer_size,
        "ArrayOfReferences": 4 + pointer_size,
        "VariantReference": pointer_size * 2,
        "ReferenceToVariantArray": pointer_size * 2 + 4,
        "Transform": 68,
        "UnsupportedRemove": 0,
    }
    total = 0
    for index, member in enumerate(members):
        if member["member_type"] == "End":
            break
        member_type = member["member_type"]
        member_path = f"{members_path}[{index}]"
        if member_type == "Inline":
            unit = _checked_type_size(
                member["reference_type"],
                pointer_size,
                f"{member_path}.reference_type",
                context,
                size_cache,
                work_budget,
                active_nodes,
            )
        else:
            unit = unit_sizes[member_type]
        width = _effective_array_width(
            member_type,
            member["array_width"],
        )
        member_size = unit * width
        if member_size > MAX_REFLECTED_ALLOCATION_BYTES:
            raise CustomizationError(
                f"{member_path}.array_width",
                "reflected member exceeds 64 MiB",
            )
        total += member_size
        if total > MAX_REFLECTED_ALLOCATION_BYTES:
            raise CustomizationError(
                members_path,
                "reflected object exceeds 64 MiB",
            )
    size_cache[node_key] = total
    return total


def _check_type_graph_sizes(
    type_def: Any,
    pointer_size: int,
    path: str,
    context: _TypeDefinitionContext,
) -> None:
    """Check every distinct definition without expanding pointer cycles."""
    seen_identities: set[str] = set()
    seen_legacy_nodes: set[int] = set()
    size_cache: dict[tuple[str, Any], int] = {}
    work_budget = _TypeGraphWorkBudget()

    def visit(node: Any, node_path: str) -> None:
        members, members_path, identity = _resolved_type_definition(
            node,
            node_path,
            context,
        )
        if identity is not None:
            if identity in seen_identities:
                return
            seen_identities.add(identity)
        else:
            node_identity = id(members)
            if node_identity in seen_legacy_nodes:
                return
            seen_legacy_nodes.add(node_identity)
        work_budget.consume(
            node_path,
            1 + len(members),
            "type graph",
        )

        _checked_type_size(
            node,
            pointer_size,
            node_path,
            context,
            size_cache,
            work_budget,
        )
        for index, member in enumerate(members):
            if member["member_type"] == "End":
                break
            reference_type = member.get("reference_type")
            if reference_type is not None:
                visit(
                    reference_type,
                    f"{members_path}[{index}].reference_type",
                )

    visit(type_def, path)


def _validate_reflected_number(member_type: str, value: Mapping[str, Any], path: str) -> None:
    kind = _reflected_kind(value, path)
    number = value.get("value")
    signed_ranges = {
        "Int8": (-(2**7), 2**7 - 1),
        "BinormalInt8": (-(2**7), 2**7 - 1),
        "Int16": (-(2**15), 2**15 - 1),
        "BinormalInt16": (-(2**15), 2**15 - 1),
        "Int32": (-(2**31), 2**31 - 1),
    }
    unsigned_ranges = {
        "UInt8": (0, 2**8 - 1),
        "NormalUInt8": (0, 2**8 - 1),
        "UInt16": (0, 2**16 - 1),
        "NormalUInt16": (0, 2**16 - 1),
        "UInt32": (0, 2**32 - 1),
    }
    if member_type in signed_ranges:
        minimum, maximum = signed_ranges[member_type]
        if kind != "signed" or isinstance(number, bool) or not isinstance(number, int) or not minimum <= number <= maximum:
            raise CustomizationError(path, f"expected in-range {member_type} signed integer")
        return
    if member_type in unsigned_ranges:
        minimum, maximum = unsigned_ranges[member_type]
        if kind != "unsigned" or isinstance(number, bool) or not isinstance(number, int) or not minimum <= number <= maximum:
            raise CustomizationError(path, f"expected in-range {member_type} unsigned integer")
        return
    limit = 65_504.0 if member_type == "Real16" else 3.4028234663852886e38
    if kind != "real":
        raise CustomizationError(path, f"expected finite in-range {member_type} value")
    try:
        converted = _checked_real(number, path)
    except CustomizationError:
        raise CustomizationError(
            path,
            f"expected finite in-range {member_type} value",
        ) from None
    if abs(converted) > limit:
        raise CustomizationError(path, f"expected finite in-range {member_type} value")


def _validate_reflected_transform(value: Mapping[str, Any], path: str) -> None:
    if _reflected_kind(value, path) != "object" or not isinstance(value.get("value"), dict):
        raise CustomizationError(path, "expected transform object")
    fields = value["value"]
    allowed = {"flags", "position", "orientation", "scale_shear"}
    unknown = set(fields) - allowed
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.value.{name}", "unknown transform member")
    flags = fields.get("flags")
    if (
        not isinstance(flags, dict)
        or flags.get("kind") != "unsigned"
        or isinstance(flags.get("value"), bool)
        or not isinstance(flags.get("value"), int)
        or not 0 <= flags["value"] <= 2**32 - 1
    ):
        raise CustomizationError(f"{path}.value.flags", "expected u32")
    for name, count in (("position", 3), ("orientation", 4), ("scale_shear", 9)):
        array = fields.get(name)
        if not isinstance(array, dict) or array.get("kind") != "array":
            raise CustomizationError(f"{path}.value.{name}", "expected float array")
        items = array.get("value")
        if not isinstance(items, list) or len(items) != count:
            actual = len(items) if isinstance(items, list) else 0
            raise CustomizationError(
                f"{path}.value.{name}",
                f"expected {count} floats, got {actual}",
            )
        for index, item in enumerate(items):
            item_path = f"{path}.value.{name}.value[{index}]"
            if (
                not isinstance(item, dict)
                or item.get("kind") != "real"
            ):
                raise CustomizationError(
                    item_path,
                    "expected finite in-range f32",
                )
            try:
                _checked_real(item.get("value"), item_path)
            except CustomizationError:
                raise CustomizationError(
                    item_path,
                    "expected finite in-range f32",
                ) from None


def _reflected_back_reference(
    value: Mapping[str, Any],
    path: str,
) -> Optional[str]:
    if value.get("kind") != "object":
        return None
    fields = value.get("value")
    if not isinstance(fields, Mapping) or set(fields) != {"$ref"}:
        return None
    reference = fields["$ref"]
    if (
        not isinstance(reference, Mapping)
        or reference.get("kind") != "string"
        or not isinstance(reference.get("value"), str)
    ):
        return None
    reference_path = reference["value"]
    if not reference_path.startswith("$"):
        raise CustomizationError(path, "back-reference path must start with '$'")
    return reference_path


def _validate_typed_variant_node(
    value: Mapping[str, Any],
    path: str,
    pointer_size: int,
    budget: _Budget,
    depth: int,
) -> tuple[Any, ...]:
    if _reflected_kind(value, path) != "typed_variant":
        raise CustomizationError(path, "expected typed_variant value")
    payload = value.get("value")
    if not isinstance(payload, dict):
        raise CustomizationError(
            f"{path}.value",
            "expected typed variant object",
        )
    nested_type = payload.get("type_def")
    nested_value = payload.get("value")
    nested_type_path = f"{path}.value.type_def"
    nested_context = _validate_type_def(
        nested_type,
        nested_type_path,
        budget,
        depth,
    )
    _check_type_graph_sizes(
        nested_type,
        pointer_size,
        nested_type_path,
        nested_context,
    )
    fingerprint = _type_definition_fingerprint(
        nested_type,
        nested_type_path,
        nested_context,
    )
    if _reflected_back_reference(
        nested_value,
        f"{path}.value.value",
    ) is not None:
        return fingerprint
    _validate_reflected_object_against_type(
        nested_type,
        nested_value,
        f"{path}.value.value",
        pointer_size,
        budget,
        depth,
        nested_context,
    )
    return fingerprint


def _validate_reflected_member_against_type(
    member: Mapping[str, Any],
    value: Mapping[str, Any],
    path: str,
    pointer_size: int,
    budget: _Budget,
    depth: int,
    type_context: _TypeDefinitionContext,
) -> None:
    member_type = member["member_type"]
    width = _effective_array_width(member_type, member["array_width"])
    reference_type = member.get("reference_type")
    if member_type == "Inline":
        for index, item in enumerate(_fixed_reflected_items(value, width, path)):
            item_path = path if width == 1 else f"{path}.value[{index}]"
            _validate_reflected_object_against_type(
                reference_type,
                item,
                item_path,
                pointer_size,
                budget,
                depth,
                type_context,
            )
        return
    if member_type == "Reference":
        if _reflected_kind(value, path) == "null":
            return
        if _reflected_back_reference(value, path) is not None:
            return
        _validate_reflected_object_against_type(
            reference_type,
            value,
            path,
            pointer_size,
            budget,
            depth,
            type_context,
        )
        return
    if member_type in {"ReferenceToArray", "ArrayOfReferences"}:
        kind = _reflected_kind(value, path)
        if kind == "null":
            raise CustomizationError(
                path,
                "null array is not lossless; use an empty array or bytes",
            )
        if kind == "bytes":
            if not _is_compact_byte_reference_type(
                reference_type,
                path,
                type_context,
            ):
                raise CustomizationError(
                    path,
                    "byte arrays require a scalar UInt8 reference type",
                )
            return
        if kind == "array":
            items = value.get("value")
            if not isinstance(items, list):
                raise CustomizationError(path, "expected array value")
            if len(items) == 1:
                raise CustomizationError(
                    path,
                    "one-element array wrapper is not canonical; "
                    "use the scalar value",
                )
        elif kind == "object":
            items = [value]
        else:
            raise CustomizationError(path, "expected array value or single object")
        if (
            member_type == "ReferenceToArray"
            and len(items) > 1
            and any(
                _reflected_back_reference(item, path) is not None
                for item in items
            )
        ):
            raise CustomizationError(
                path,
                "back-references in contiguous arrays require exactly one element",
            )
        for index, item in enumerate(items):
            item_path = path if kind == "object" else f"{path}.value[{index}]"
            if (
                member_type == "ArrayOfReferences"
                and _reflected_kind(item, item_path) == "null"
            ):
                continue
            if _reflected_back_reference(item, item_path) is not None:
                continue
            _validate_reflected_object_against_type(
                reference_type,
                item,
                item_path,
                pointer_size,
                budget,
                depth,
                type_context,
            )
        return
    if member_type == "VariantReference":
        if _reflected_kind(value, path) == "null":
            return
        _validate_typed_variant_node(value, path, pointer_size, budget, depth)
        return
    if member_type == "ReferenceToVariantArray":
        kind = _reflected_kind(value, path)
        if kind == "null":
            raise CustomizationError(
                path,
                "null variant array is not lossless; use an empty array",
            )
        items = value.get("value") if kind == "array" else [value]
        if kind not in {"array", "typed_variant"} or not isinstance(items, list):
            raise CustomizationError(path, "expected array value or single typed_variant")
        if kind == "array" and len(items) == 1:
            raise CustomizationError(
                path,
                "one-element variant array wrapper is not canonical; "
                "use the scalar typed_variant",
            )
        fingerprint: Optional[bytes] = None
        for index, item in enumerate(items):
            item_path = (
                path
                if kind == "typed_variant"
                else f"{path}.value[{index}]"
            )
            if (
                not isinstance(item, dict)
                or item.get("kind") != "typed_variant"
            ):
                raise CustomizationError(
                    item_path,
                    "variant array item is not typed_variant",
                )
            current = _validate_typed_variant_node(
                item,
                item_path,
                pointer_size,
                budget,
                depth,
            )
            if fingerprint is not None and current != fingerprint:
                raise CustomizationError(
                    item_path,
                    "variant array item type differs from first item",
                )
            fingerprint = current
            nested_value = item.get("value", {}).get("value")
            if (
                _reflected_back_reference(
                    nested_value,
                    item_path,
                ) is not None
                and len(items) != 1
            ):
                raise CustomizationError(
                    item_path,
                    "back-references in contiguous variant arrays require "
                    "exactly one element",
                )
        return
    if member_type == "String":
        if _reflected_kind(value, path) not in {"null", "string"}:
            raise CustomizationError(path, "expected string value")
        return
    if member_type == "Transform":
        for index, item in enumerate(_fixed_reflected_items(value, width, path)):
            _validate_reflected_transform(
                item,
                path if width == 1 else f"{path}.value[{index}]",
            )
        return
    if member_type in {
        "Real32",
        "Real16",
        "Int8",
        "UInt8",
        "BinormalInt8",
        "NormalUInt8",
        "Int16",
        "UInt16",
        "BinormalInt16",
        "NormalUInt16",
        "Int32",
        "UInt32",
    }:
        for index, item in enumerate(_fixed_reflected_items(value, width, path)):
            _validate_reflected_number(
                member_type,
                item,
                path if width == 1 else f"{path}.value[{index}]",
            )
        return
    if member_type in {"EmptyReference", "UnsupportedRemove"}:
        if _reflected_kind(value, path) != "null":
            raise CustomizationError(path, "expected null value")
        return
    raise CustomizationError(path, f"unsupported reflected member type {member_type}")


def _validate_reflected_object_against_type(
    type_def: Any,
    value: Mapping[str, Any],
    path: str,
    pointer_size: int,
    budget: _Budget,
    depth: int,
    type_context: _TypeDefinitionContext,
) -> None:
    budget.consume(path, depth)
    members, _members_path, _identity = _resolved_type_definition(
        type_def,
        path,
        type_context,
    )
    if not isinstance(value, dict) or _reflected_kind(value, path) != "object":
        raise CustomizationError(path, "expected object value")
    fields = value.get("value")
    if not isinstance(fields, dict):
        raise CustomizationError(f"{path}.value", "expected an object")
    members_by_name: dict[str, Mapping[str, Any]] = {}
    for member in members:
        if member.get("member_type") != "End":
            # Reflected objects use the native map contract: when a source
            # type repeats a member name, the last declared value survives.
            members_by_name[member["name"]] = member
    unknown = set(fields) - set(members_by_name)
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.value.{name}", "member is not declared by type_def")
    for name, member in members_by_name.items():
        member_path = f"{path}.value.{name}"
        if name not in fields:
            raise CustomizationError(member_path, "missing reflected member")
        _validate_reflected_member_against_type(
            member,
            fields[name],
            member_path,
            pointer_size,
            budget,
            depth + 1,
            type_context,
        )


def _validate_variant(
    value: Any,
    path: str,
    budget: _Budget,
    depth: int,
    pointer_size: int = 4,
) -> None:
    budget.consume(path, depth)
    if not isinstance(value, dict):
        raise CustomizationError(path, "expected a Variant object")
    required = {"type_def", "values"}
    missing = required - set(value)
    if missing:
        name = sorted(missing)[0]
        raise CustomizationError(f"{path}.{name}", "missing required field")
    unknown = set(value) - required
    if unknown:
        name = sorted(unknown)[0]
        raise CustomizationError(f"{path}.{name}", "unknown Variant field")
    type_context = _validate_type_def(
        value["type_def"],
        f"{path}.type_def",
        budget,
        depth,
    )
    _validate_reflected_value(
        value["values"],
        f"{path}.values",
        budget,
        depth,
    )
    _check_type_graph_sizes(
        value["type_def"],
        pointer_size,
        f"{path}.type_def",
        type_context,
    )
    _validate_reflected_object_against_type(
        value["type_def"],
        value["values"],
        f"{path}.values",
        pointer_size,
        _Budget(),
        depth,
        type_context,
    )



def _validate_material_graph_metadata_target(
    path: str,
    association: OwnerAssociation,
) -> None:
    """Require a reflected material-graph path to select a real graph node."""
    target_path = _metadata_owner_path(path)
    root_path = association.path
    if target_path == root_path:
        return
    if not target_path.startswith(f"{root_path}."):
        raise CustomizationError(path, "invalid material graph owner path")

    node: Mapping[str, Any] = association.extra_fields
    current_path = root_path
    suffix = target_path[len(root_path) :]
    while suffix:
        if suffix == ".texture":
            if "texture" not in node:
                raise CustomizationError(
                    f"{current_path}.texture",
                    "missing canonical material graph field",
                )
            if node["texture"] is None:
                raise CustomizationError(
                    f"{current_path}.texture",
                    "reflected metadata owner is null",
                )
            return

        match = re.match(
            r"\.maps\[(\d+)\]\.(material|texture)",
            suffix,
        )
        if match is None:
            raise CustomizationError(path, "invalid material graph owner path")
        maps_path = f"{current_path}.maps"
        maps = node.get("maps")
        if not isinstance(maps, list):
            raise CustomizationError(
                maps_path,
                "missing canonical material graph field",
            )
        map_index = int(match.group(1))
        map_path = f"{maps_path}[{map_index}]"
        if map_index >= len(maps):
            raise CustomizationError(
                map_path,
                "material map index is out of range",
            )
        material_map = maps[map_index]
        branch = match.group(2)
        branch_path = f"{map_path}.{branch}"
        selected = material_map[branch]
        if selected is None:
            raise CustomizationError(
                branch_path,
                "reflected metadata owner is null",
            )
        suffix = suffix[match.end() :]
        if branch == "texture":
            if suffix:
                raise CustomizationError(
                    path,
                    "texture owner cannot contain material graph children",
                )
            return
        node = selected
        current_path = branch_path
def _metadata_owner_path(path: str) -> str:
    return path[: -len(".extended_data")] if path.endswith(".extended_data") else path

def _metadata_association_owner_path(path: str) -> str:
    """Map a structural Variant slot to its Blender-associated root owner."""
    owner_path = _metadata_owner_path(path)
    match = _MATERIAL_GRAPH_OWNER_PATTERN.fullmatch(owner_path)
    if match is not None:
        return f"materials[{int(match.group(1))}]"
    return owner_path




def _validate_reflected_metadata_path(path: Any) -> str:
    path = _checked_string(path, "customization.reflected_metadata.<key>", allow_empty=False)
    if not path.endswith(".extended_data"):
        raise CustomizationError(path, "reflected metadata path must end in .extended_data")
    base = _metadata_owner_path(path)
    graph_match = _MATERIAL_GRAPH_OWNER_PATTERN.fullmatch(base)
    if graph_match is not None:
        kind = "texture" if base.endswith(".texture") else "material"
    else:
        kind = _owner_kind(base)
    if kind not in _REFLECTED_OWNER_KINDS:
        raise CustomizationError(path, "owner has no native Variant slot")
    return path


def _reject_json_constant(value: str) -> None:
    raise CustomizationError("customization", f"non-finite JSON constant {value} is not allowed")
def dumps_payload(
    payload: CustomizationPayload,
    *,
    max_bytes: int = MAX_BLOB_BYTES,
) -> str:
    """Encode a validated payload as deterministic compact Blender-safe JSON."""
    normalized = CustomizationPayload.from_dict(payload.to_dict())
    try:
        text = json.dumps(
            normalized.to_dict(),
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
            sort_keys=True,
        )
    except (TypeError, ValueError) as exc:
        raise CustomizationError("customization", f"cannot encode JSON: {exc}") from exc
    size = _utf8_size(text, "customization")
    if size > max_bytes:
        raise CustomizationError(
            "customization",
            f"JSON size {size} exceeds {max_bytes} bytes",
        )
    return text


def loads_payload(value: Any, path: str = "customization") -> CustomizationPayload:
    """Decode and validate a versioned customization JSON property."""
    if isinstance(value, bytes):
        if len(value) > MAX_BLOB_BYTES:
            raise CustomizationError(path, f"JSON exceeds {MAX_BLOB_BYTES} bytes")
        try:
            text = value.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CustomizationError(path, "JSON is not valid UTF-8") from exc
    elif isinstance(value, str):
        if _utf8_size(value, path) > MAX_BLOB_BYTES:
            raise CustomizationError(path, f"JSON exceeds {MAX_BLOB_BYTES} bytes")
        text = value
    else:
        raise CustomizationError(path, "custom property must be a JSON string")
    try:
        decoded = json.loads(text, parse_constant=_reject_json_constant)
    except CustomizationError:
        raise
    except (TypeError, ValueError, RecursionError, json.JSONDecodeError) as exc:
        raise CustomizationError(path, f"invalid JSON: {exc}") from exc
    payload = CustomizationPayload.from_dict(decoded, path)
    _animation_group_indices(payload)
    return payload


def _prop_get(owner: Any, key: str, default: Any = None) -> Any:
    if owner is None:
        return default
    try:
        return owner.get(key, default)
    except (AttributeError, TypeError, ReferenceError):
        return default


def _prop_set(owner: Any, key: str, value: Any) -> None:
    if owner is None:
        raise CustomizationError("customization", "cannot persist metadata on a missing owner")
    try:
        owner[key] = value
    except (AttributeError, TypeError, ReferenceError) as exc:
        raise CustomizationError("customization", f"owner cannot store Blender custom properties: {exc}") from exc

def _fingerprint_json(value: Any) -> str:
    return json.dumps(
        value,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
        sort_keys=True,
    )


def _fingerprint_hash(value: Any) -> str:
    return hashlib.sha256(
        _fingerprint_json(value).encode("utf-8")
    ).hexdigest()


def _bone_name_from_data_path(data_path: str) -> Optional[str]:
    match = re.search(r'pose\.bones\["((?:\\.|[^"\\])*)"\]', data_path)
    if match is None:
        return None
    try:
        return json.loads(f'"{match.group(1)}"')
    except (TypeError, ValueError, json.JSONDecodeError):
        return match.group(1)


def _rna_scalar_snapshot(
    owner: Any,
    fallback_fields: Sequence[str] = (),
) -> dict[str, Any]:
    identifiers = set(fallback_fields)
    properties = getattr(
        getattr(owner, "bl_rna", None),
        "properties",
        (),
    ) or ()
    identifiers.update(
        str(getattr(prop, "identifier", "") or "")
        for prop in properties
    )
    settings: dict[str, Any] = {}
    for identifier in sorted(identifiers):
        if not identifier or identifier == "rna_type":
            continue
        try:
            value = getattr(owner, identifier)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
        if isinstance(value, (bool, int, float, str)) or value is None:
            settings[identifier] = value
        elif isinstance(value, Sequence) and not isinstance(
            value,
            (str, bytes),
        ):
            items = list(value)
            if all(
                isinstance(item, (bool, int, float, str))
                or item is None
                for item in items
            ):
                settings[identifier] = items
    return settings


def _modifier_snapshot(modifier: Any) -> dict[str, Any]:
    return {
        "type": str(getattr(modifier, "type", "") or ""),
        "settings": _rna_scalar_snapshot(
            modifier,
            (
                "active",
                "blend_in",
                "blend_out",
                "influence",
                "mode",
                "mute",
                "phase_multiplier",
                "phase_offset",
                "scale",
                "strength",
                "use_additive",
                "use_influence",
                "use_restricted_range",
            ),
        ),
    }


def _curve_channel(data_path: str, bone_name: Optional[str]) -> str:
    if bone_name is None:
        return "other"
    if data_path.endswith(".location"):
        return "position"
    if data_path.endswith(
        (
            ".rotation_quaternion",
            ".rotation_euler",
            ".rotation_axis_angle",
        )
    ):
        return "orientation"
    if data_path.endswith(".scale"):
        return "scale_shear"
    return "other"


def _action_curve_records(
    action: Any,
) -> list[tuple[Optional[str], str, dict[str, Any]]]:
    records: list[tuple[Optional[str], str, dict[str, Any]]] = []
    seen: set[int] = set()

    def append_curve(fcurve: Any, scope: Sequence[Any]) -> None:
        if fcurve is None or id(fcurve) in seen:
            return
        seen.add(id(fcurve))
        data_path = str(getattr(fcurve, "data_path", "") or "")
        points = []
        for point in getattr(fcurve, "keyframe_points", ()) or ():
            co = getattr(point, "co", (0.0, 0.0))
            handle_left = getattr(point, "handle_left", co)
            handle_right = getattr(point, "handle_right", co)
            points.append(
                {
                    "co": [float(co[0]), float(co[1])],
                    "interpolation": str(
                        getattr(point, "interpolation", "") or ""
                    ),
                    "handle_left": [
                        float(handle_left[0]),
                        float(handle_left[1]),
                    ],
                    "handle_right": [
                        float(handle_right[0]),
                        float(handle_right[1]),
                    ],
                    "handle_left_type": str(
                        getattr(point, "handle_left_type", "") or ""
                    ),
                    "handle_right_type": str(
                        getattr(point, "handle_right_type", "") or ""
                    ),
                    "easing": str(getattr(point, "easing", "") or ""),
                    "back": float(getattr(point, "back", 0.0)),
                    "amplitude": float(
                        getattr(point, "amplitude", 0.0)
                    ),
                    "period": float(getattr(point, "period", 0.0)),
                    "type": str(getattr(point, "type", "") or ""),
                }
            )
        sampled_points = []
        for point in getattr(fcurve, "sampled_points", ()) or ():
            co = getattr(point, "co", (0.0, 0.0))
            sampled_points.append([float(co[0]), float(co[1])])
        group = getattr(fcurve, "group", None)
        modifiers = [
            _modifier_snapshot(modifier)
            for modifier in getattr(fcurve, "modifiers", ()) or ()
        ]
        record = {
            "scope": list(scope),
            "data_path": data_path,
            "array_index": int(getattr(fcurve, "array_index", 0)),
            "extrapolation": str(
                getattr(fcurve, "extrapolation", "") or ""
            ),
            "group": (
                _rna_scalar_snapshot(
                    group,
                    ("name", "mute", "lock"),
                )
                if group is not None
                else None
            ),
            "mute": bool(getattr(fcurve, "mute", False)),
            "modifiers": modifiers,
            "points": points,
            "sampled_points": sampled_points,
            "auto_smoothing": str(
                getattr(fcurve, "auto_smoothing", "") or ""
            ),
        }
        bone_name = _bone_name_from_data_path(data_path)
        records.append(
            (bone_name, _curve_channel(data_path, bone_name), record)
        )

    for layer_index, layer in enumerate(getattr(action, "layers", ()) or ()):
        for strip_index, strip in enumerate(
            getattr(layer, "strips", ()) or ()
        ):
            bags = []
            single_bag = getattr(strip, "channelbag", None)
            if single_bag is not None:
                bags.append(single_bag)
            bags.extend(
                getattr(strip, "channelbags", ()) or ()
            )
            seen_bags: set[int] = set()
            for bag_index, bag in enumerate(bags):
                if id(bag) in seen_bags:
                    continue
                seen_bags.add(id(bag))
                scope = (
                    "layered",
                    layer_index,
                    strip_index,
                    bag_index,
                    int(getattr(bag, "slot_handle", -1)),
                )
                for fcurve in getattr(bag, "fcurves", ()) or ():
                    append_curve(fcurve, scope)
    for fcurve in getattr(action, "fcurves", ()) or ():
        append_curve(fcurve, ("legacy",))
    records.sort(key=lambda item: _fingerprint_json(item[2]))
    return records

def _action_structure_snapshot(action: Any) -> dict[str, Any]:
    layers = []
    for layer_index, layer in enumerate(
        getattr(action, "layers", ()) or ()
    ):
        strips = []
        for strip_index, strip in enumerate(
            getattr(layer, "strips", ()) or ()
        ):
            bags = []
            single_bag = getattr(strip, "channelbag", None)
            if single_bag is not None:
                bags.append(single_bag)
            bags.extend(getattr(strip, "channelbags", ()) or ())
            unique_bags = []
            seen_bags: set[int] = set()
            for bag in bags:
                if id(bag) in seen_bags:
                    continue
                seen_bags.add(id(bag))
                unique_bags.append(
                    _rna_scalar_snapshot(
                        bag,
                        ("slot_handle",),
                    )
                )
            strips.append(
                {
                    "index": strip_index,
                    "settings": _rna_scalar_snapshot(
                        strip,
                        (
                            "name",
                            "type",
                            "mute",
                            "influence",
                            "blend_type",
                            "frame_start",
                            "frame_end",
                            "frame_offset",
                            "scale",
                            "repeat",
                        ),
                    ),
                    "channelbags": unique_bags,
                }
            )
        layers.append(
            {
                "index": layer_index,
                "settings": _rna_scalar_snapshot(
                    layer,
                    ("name", "mute", "influence", "mix_mode"),
                ),
                "strips": strips,
            }
        )
    markers = []
    for marker_index, marker in enumerate(
        getattr(action, "pose_markers", ()) or ()
    ):
        camera = getattr(marker, "camera", None)
        markers.append(
            {
                "index": marker_index,
                "settings": _rna_scalar_snapshot(
                    marker,
                    ("name", "frame"),
                ),
                "camera": str(getattr(camera, "name", "") or ""),
            }
        )
    return {"layers": layers, "pose_markers": markers}


def _metadata_curve_fingerprints(action: Any) -> dict[str, dict[str, str]]:
    payload = payload_from_owner(action)
    if payload is None:
        return {}
    result: dict[str, dict[str, str]] = {}
    for owner in payload.owners:
        if owner.kind != "track":
            continue
        fields: tuple[tuple[str, str, str], ...]
        if ".transform_tracks[" in owner.path:
            fields = (
                ("raw_position_curve", "position_keys", "position"),
                (
                    "raw_orientation_curve",
                    "rotation_keys",
                    "orientation",
                ),
                (
                    "raw_scale_shear_curve",
                    "scale_keys",
                    "scale_shear",
                ),
            )
        elif ".vector_tracks[" in owner.path:
            fields = (("raw_value_curve", "keys", "value"),)
        else:
            continue
        for raw_field, key_field, channel in fields:
            if raw_field not in owner.extra_fields:
                continue
            result.setdefault(owner.path, {})[channel] = (
                _fingerprint_hash(owner.extra_fields[key_field])
            )
    return result


def _action_fingerprint_document(action: Any) -> dict[str, Any]:
    slots = []
    for slot_index, slot in enumerate(getattr(action, "slots", ()) or ()):
        slots.append(
            {
                "index": slot_index,
                "identifier": str(
                    getattr(slot, "identifier", "") or ""
                ),
                "name": str(getattr(slot, "name", "") or ""),
                "target_id_type": str(
                    getattr(slot, "target_id_type", "") or ""
                ),
                "id_type": str(getattr(slot, "id_type", "") or ""),
                "settings": _rna_scalar_snapshot(
                    slot,
                    (
                        "identifier",
                        "name",
                        "target_id_type",
                        "id_type",
                    ),
                ),
            }
        )
    tracks: dict[str, dict[str, list[dict[str, Any]]]] = {}
    other: list[dict[str, Any]] = []
    has_modifiers = False
    for bone_name, channel, record in _action_curve_records(action):
        if record["modifiers"]:
            has_modifiers = True
        if bone_name is None:
            other.append(record)
        else:
            tracks.setdefault(bone_name, {}).setdefault(
                channel,
                [],
            ).append(record)
    action_settings = {
        "id_root": str(getattr(action, "id_root", "") or ""),
        "use_frame_range": bool(
            getattr(action, "use_frame_range", False)
        ),
        "frame_start": float(getattr(action, "frame_start", 0.0)),
        "frame_end": float(getattr(action, "frame_end", 0.0)),
        "use_cyclic": bool(getattr(action, "use_cyclic", False)),
        "gr2_fps": _prop_get(action, "gr2_fps", None),
        "gr2_import_scale": _prop_get(
            action,
            "gr2_import_scale",
            None,
        ),
        "gr2_rotate_x": _prop_get(action, "gr2_rotate_x", None),
        "gr2_duration": _prop_get(action, "gr2_duration", None),
        "gr2_time_step": _prop_get(action, "gr2_time_step", None),
        "gr2_oversampling": _prop_get(
            action,
            "gr2_oversampling",
            None,
        ),
        "runtime": {
            property_name: _prop_get(action, property_name, None)
            for property_name in (
                "gr2_source_fps",
                "gr2_frame_start",
                "gr2_frame_end",
                "gr2_runtime_exact_playback",
                "gr2_animation_path",
                "gr2_model_path",
                "gr2_model_index",
                "gr2_skeleton_index",
                "gr2_animation_index",
            )
        },
    }
    document = {
        "version": 5,
        "slots": _fingerprint_hash(slots),
        "settings": _fingerprint_hash(action_settings),
        "structure": _fingerprint_hash(
            _action_structure_snapshot(action)
        ),
        "other": _fingerprint_hash(other),
        "has_modifiers": has_modifiers,
        "tracks": {
            name: {
                channel: _fingerprint_hash(records)
                for channel, records in sorted(channels.items())
            }
            for name, channels in sorted(tracks.items())
        },
        "metadata_curves": _metadata_curve_fingerprints(action),
    }
    document["action"] = _fingerprint_hash(document)
    return document


def store_action_fingerprint(action: Any) -> None:
    """Persist the exact editable Action state observed immediately after import."""
    _prop_set(
        action,
        ACTION_FINGERPRINT_PROPERTY,
        _fingerprint_json(_action_fingerprint_document(action)),
    )


def action_edit_state(action: Any) -> ActionEditState:
    """Compare current Action curves/slots with their import-time fingerprint."""
    current = _action_fingerprint_document(action)
    raw = _prop_get(action, ACTION_FINGERPRINT_PROPERTY, "")
    try:
        baseline = json.loads(raw) if isinstance(raw, str) else None
    except (TypeError, ValueError, json.JSONDecodeError):
        baseline = None
    if (
        not isinstance(baseline, dict)
        or baseline.get("version") != 5
        or not isinstance(baseline.get("tracks"), dict)
        or not isinstance(baseline.get("metadata_curves"), dict)
    ):
        current_curves = frozenset(
            (bone_name, channel)
            for bone_name, channels in current["tracks"].items()
            for channel in channels
        )
        current_owner_curves = frozenset(
            (owner_path, channel)
            for owner_path, channels in current[
                "metadata_curves"
            ].items()
            for channel in channels
        )
        return ActionEditState(
            unchanged=False,
            regenerate_all=True,
            edited_bones=frozenset(current["tracks"]),
            edited_curves=current_curves,
            edited_owner_curves=current_owner_curves,
        )
    if (
        baseline.get("action") == current["action"]
        and not current["has_modifiers"]
    ):
        return ActionEditState(True, False)

    baseline_tracks = baseline["tracks"]
    current_tracks = current["tracks"]
    edited_curves = frozenset(
        (bone_name, channel)
        for bone_name in set(baseline_tracks) | set(current_tracks)
        for channel in (
            set(baseline_tracks.get(bone_name, {}))
            | set(current_tracks.get(bone_name, {}))
        )
        if baseline_tracks.get(bone_name, {}).get(channel)
        != current_tracks.get(bone_name, {}).get(channel)
    )
    baseline_metadata = baseline["metadata_curves"]
    current_metadata = current["metadata_curves"]
    edited_owner_curves = frozenset(
        (owner_path, channel)
        for owner_path in set(baseline_metadata) | set(current_metadata)
        for channel in (
            set(baseline_metadata.get(owner_path, {}))
            | set(current_metadata.get(owner_path, {}))
        )
        if baseline_metadata.get(owner_path, {}).get(channel)
        != current_metadata.get(owner_path, {}).get(channel)
    )
    regenerate_all = (
        bool(current["has_modifiers"])
        or baseline.get("slots") != current["slots"]
        or baseline.get("other") != current["other"]
        or baseline.get("settings") != current["settings"]
        or baseline.get("structure") != current["structure"]
    )
    edited_bones = frozenset(
        bone_name
        for bone_name, _channel in edited_curves
    )
    if (
        not edited_curves
        and not edited_owner_curves
        and not regenerate_all
    ):
        regenerate_all = True
    return ActionEditState(
        unchanged=False,
        regenerate_all=regenerate_all,
        edited_bones=edited_bones,
        edited_curves=edited_curves,
        edited_owner_curves=edited_owner_curves,
    )

def _mesh_fingerprint_value(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, str)):
        return value
    if isinstance(value, float):
        return value.hex()
    if isinstance(value, Mapping):
        return {
            str(key): _mesh_fingerprint_value(item)
            for key, item in sorted(
                value.items(),
                key=lambda pair: str(pair[0]),
            )
        }
    if isinstance(value, (bytes, bytearray)):
        return bytes(value).hex()
    if isinstance(value, Sequence):
        return [_mesh_fingerprint_value(item) for item in value]
    name = getattr(value, "name", None)
    if name is not None:
        return {
            "type": type(value).__name__,
            "name": str(name),
        }
    try:
        return [_mesh_fingerprint_value(item) for item in value]
    except (ReferenceError, TypeError):
        return {
            "type": type(value).__name__,
            "value": str(value),
        }


def _modifier_fingerprint(modifier: Any) -> dict[str, Any]:
    state: dict[str, Any] = {}
    rna = getattr(modifier, "bl_rna", None)
    properties = getattr(rna, "properties", ()) or ()
    for descriptor in properties:
        identifier = str(getattr(descriptor, "identifier", "") or "")
        if (
            not identifier
            or identifier == "rna_type"
            or bool(getattr(descriptor, "is_readonly", False))
        ):
            continue
        try:
            value = getattr(modifier, identifier)
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            continue
        state[identifier] = _mesh_fingerprint_value(value)
    for identifier in (
        "name",
        "type",
        "show_viewport",
        "show_render",
        "vertex_group",
        "invert_vertex_group",
        "use_deform_preserve_volume",
    ):
        if identifier in state or not hasattr(modifier, identifier):
            continue
        try:
            state[identifier] = _mesh_fingerprint_value(
                getattr(modifier, identifier)
            )
        except (AttributeError, ReferenceError, RuntimeError, TypeError):
            pass
    target = getattr(modifier, "object", None)
    if target is not None:
        state["object"] = str(getattr(target, "name", ""))
    return dict(sorted(state.items()))


def mesh_state_fingerprint(owner: Any) -> str:
    """Hash editable mesh/topology/weights plus native bind and modifier state."""
    mesh = getattr(owner, "data", None)
    group_names = {
        int(getattr(group, "index", index)): str(getattr(group, "name", ""))
        for index, group in enumerate(
            getattr(owner, "vertex_groups", ()) or ()
        )
    }
    vertices: list[Any] = []
    normalized_weights: list[Any] = []
    for vertex in getattr(mesh, "vertices", ()) or ():
        co = getattr(vertex, "co", (0.0, 0.0, 0.0))
        vertices.append([float(component).hex() for component in co])
        weights: list[tuple[str, int, float]] = []
        for assignment in getattr(vertex, "groups", ()) or ():
            try:
                group_index = int(assignment.group)
                weight = float(assignment.weight)
            except (AttributeError, OverflowError, TypeError, ValueError):
                continue
            if not math.isfinite(weight) or weight <= 0.0:
                continue
            weights.append(
                (
                    group_names.get(group_index, ""),
                    group_index,
                    weight,
                )
            )
        total = sum(weight for _name, _index, weight in weights)
        normalized_weights.append(
            [
                [name, index, (weight / total).hex()]
                for name, index, weight in sorted(weights)
            ]
            if total > 0.0
            else []
        )
    polygons = [
        [int(index) for index in getattr(polygon, "vertices", ())]
        for polygon in getattr(mesh, "polygons", ()) or ()
    ]
    edges = [
        [int(index) for index in getattr(edge, "vertices", ())]
        for edge in getattr(mesh, "edges", ()) or ()
    ]
    key_data = getattr(mesh, "shape_keys", None)
    key_blocks = list(getattr(key_data, "key_blocks", ()) or ())
    key_index = {id(key): index for index, key in enumerate(key_blocks)}
    shape_keys = {
        "use_relative": bool(getattr(key_data, "use_relative", True)),
        "eval_time": float(getattr(key_data, "eval_time", 0.0)).hex(),
        "blocks": [
            {
                "name": str(getattr(key, "name", "")),
                "value": float(getattr(key, "value", 0.0)).hex(),
                "mute": bool(getattr(key, "mute", False)),
                "frame": float(getattr(key, "frame", 0.0)).hex(),
                "vertex_group": str(getattr(key, "vertex_group", "")),
                "interpolation": str(
                    getattr(key, "interpolation", "")
                ),
                "relative_key": {
                    "name": str(
                        getattr(
                            getattr(key, "relative_key", None),
                            "name",
                            "",
                        )
                    ),
                    "index": key_index.get(
                        id(getattr(key, "relative_key", None)),
                        -1,
                    ),
                },
                "data": [
                    [
                        float(component).hex()
                        for component in getattr(point, "co", ())
                    ]
                    for point in getattr(key, "data", ()) or ()
                ],
            }
            for key in key_blocks
        ],
    }
    bind_properties = {
        name: _mesh_fingerprint_value(_prop_get(owner, name, None))
        for name in (
            "gr2_import_scale",
            "gr2_rotate_x",
            "gr2_mesh_type",
            "gr2_mesh_binding_names_json",
            "gr2_mesh_binding_bone_count",
            "gr2_mesh_binding_bone_indices",
            "gr2_rigid_binding_bone_index",
            "gr2_rigid_bind_matrix4x4",
            "gr2_rigid_bind_pose_applied",
            "gr2_root_armature",
        )
    }
    document = {
        "version": 1,
        "vertices": vertices,
        "polygons": polygons,
        "edges": edges,
        "shape_keys": shape_keys,
        "weights": normalized_weights,
        "groups": sorted(
            [[index, name] for index, name in group_names.items()]
        ),
        "bind": bind_properties,
        "modifiers": [
            _modifier_fingerprint(modifier)
            for modifier in getattr(owner, "modifiers", ()) or ()
        ],
    }
    return _fingerprint_hash(document)


def mesh_geometry_fingerprint(owner: Any) -> str:
    """Hash source-index identity and topology, excluding editable positions."""
    mesh = getattr(owner, "data", None)
    return _fingerprint_hash(
        {
            "version": 2,
            "vertex_count": len(getattr(mesh, "vertices", ()) or ()),
            "polygons": [
                [int(index) for index in getattr(polygon, "vertices", ())]
                for polygon in getattr(mesh, "polygons", ()) or ()
            ],
            "edges": [
                [int(index) for index in getattr(edge, "vertices", ())]
                for edge in getattr(mesh, "edges", ()) or ()
            ],
        }
    )


def mesh_loop_normals_fingerprint(mesh: Any) -> str:
    """Hash Blender's editable split-normal field."""
    return _fingerprint_hash(
        {
            "version": 1,
            "normals": [
                [
                    float(component).hex()
                    for component in getattr(loop, "normal", (0.0, 0.0, 0.0))
                ]
                for loop in getattr(mesh, "loops", ()) or ()
            ],
        }
    )


def store_mesh_state_fingerprint(owner: Any) -> None:
    """Persist the post-import/post-bind state used to guard source OBB reuse."""
    _prop_set(
        owner,
        MESH_STATE_FINGERPRINT_PROPERTY,
        mesh_state_fingerprint(owner),
    )
    _prop_set(
        owner,
        MESH_GEOMETRY_FINGERPRINT_PROPERTY,
        mesh_geometry_fingerprint(owner),
    )


def armature_state_fingerprint(owner: Any) -> str:
    """Hash the editable hierarchy and bind matrices used for skeleton export."""
    bones = list(
        getattr(getattr(owner, "data", None), "bones", ()) or ()
    )
    def identity(value: Any) -> tuple[str, int]:
        pointer = getattr(value, "as_pointer", None)
        if callable(pointer):
            try:
                return ("rna", int(pointer()))
            except (ReferenceError, RuntimeError, TypeError, ValueError):
                pass
        return ("python", id(value))

    bone_indices = {
        identity(bone): index
        for index, bone in enumerate(bones)
    }
    document = {
        "version": 2,
        "bones": [
            {
                "parent_index": bone_indices.get(
                    identity(getattr(bone, "parent", None)),
                    -1,
                ),
                "matrix_local": _mesh_fingerprint_value(
                    getattr(bone, "matrix_local", ())
                ),
                "source_index": _mesh_fingerprint_value(
                    _prop_get(bone, SOURCE_BONE_INDEX_PROPERTY, None)
                ),
            }
            for bone in bones
        ],
        "coordinate": {
            "import_scale": _mesh_fingerprint_value(
                _prop_get(owner, "gr2_import_scale", None)
            ),
            "rotate_x": _mesh_fingerprint_value(
                _prop_get(owner, "gr2_rotate_x", None)
            ),
        },
    }
    return _fingerprint_hash(document)


def material_state_fingerprint(owner: Any, *, graph_only: bool = False) -> str:
    """Hash material state, optionally excluding editable PBR scalars."""
    node_tree = getattr(owner, "node_tree", None)
    nodes = list(getattr(node_tree, "nodes", ()) or ())
    links = list(getattr(node_tree, "links", ()) or ())
    node_records: list[dict[str, Any]] = []
    for node in sorted(
        nodes,
        key=lambda item: (
            str(getattr(item, "name", "")),
            str(getattr(item, "type", "")),
        ),
    ):
        image = getattr(node, "image", None)
        inputs = []
        for socket in getattr(node, "inputs", ()) or ():
            scalar_input = (
                str(getattr(node, "type", "")) == "BSDF_PRINCIPLED"
                and str(getattr(socket, "name", ""))
                in {"Base Color", "Metallic", "Roughness"}
            )
            default_value = (
                None
                if graph_only and scalar_input
                else (
                    _mesh_fingerprint_value(socket.default_value)
                    if hasattr(socket, "default_value")
                    else None
                )
            )
            inputs.append(
                {
                    "name": str(getattr(socket, "name", "")),
                    "identifier": str(
                        getattr(socket, "identifier", "")
                    ),
                    "default": default_value,
                }
            )
        image_record = None
        if image is not None:
            image_record = {
                "name": str(getattr(image, "name", "")),
                "filepath": str(getattr(image, "filepath", "")),
                "filepath_raw": str(
                    getattr(image, "filepath_raw", "")
                ),
                "source": str(getattr(image, "source", "")),
                "size": _mesh_fingerprint_value(
                    getattr(image, "size", ())
                ),
                "is_dirty": bool(getattr(image, "is_dirty", False)),
                "texture_name": _mesh_fingerprint_value(
                    _prop_get(image, "gr2_texture_name", None)
                ),
            }
        node_records.append(
            {
                "name": str(getattr(node, "name", "")),
                "type": str(getattr(node, "type", "")),
                "label": str(getattr(node, "label", "")),
                "mute": bool(getattr(node, "mute", False)),
                "inputs": inputs,
                "image": image_record,
            }
        )
    link_records = sorted(
        [
            [
                str(getattr(getattr(link, "from_node", None), "name", "")),
                str(
                    getattr(
                        getattr(link, "from_socket", None),
                        "identifier",
                        getattr(
                            getattr(link, "from_socket", None),
                            "name",
                            "",
                        ),
                    )
                ),
                str(getattr(getattr(link, "to_node", None), "name", "")),
                str(
                    getattr(
                        getattr(link, "to_socket", None),
                        "identifier",
                        getattr(
                            getattr(link, "to_socket", None),
                            "name",
                            "",
                        ),
                    )
                ),
            ]
            for link in links
        ]
    )
    document = {
        "version": 2,
        "use_nodes": bool(getattr(owner, "use_nodes", False)),
        "diffuse_color": (
            None
            if graph_only
            else _mesh_fingerprint_value(
                getattr(owner, "diffuse_color", ())
            )
        ),
        "nodes": node_records,
        "links": link_records,
        "two_sided": _mesh_fingerprint_value(
            _prop_get(owner, "gr2_two_sided", None)
        ),
        "applied_texture": _mesh_fingerprint_value(
            _prop_get(owner, "gr2_applied_texture_name", None)
        ),
    }
    return _fingerprint_hash(document)


def material_name_was_edited(owner: Any) -> bool:
    """Return whether a Blender material was renamed after its import."""
    baseline = _prop_get(owner, MATERIAL_IMPORTED_NAME_PROPERTY, None)
    return (
        not isinstance(baseline, str)
        or str(getattr(owner, "name", "")) != baseline
    )


def refresh_material_state_fingerprint(owner: Any) -> None:
    """Refresh only the editable graph baseline, preserving rename history."""
    _prop_set(
        owner,
        MATERIAL_STATE_FINGERPRINT_PROPERTY,
        material_state_fingerprint(owner),
    )
    _prop_set(
        owner,
        MATERIAL_GRAPH_FINGERPRINT_PROPERTY,
        material_state_fingerprint(owner, graph_only=True),
    )


def store_material_state_fingerprint(owner: Any) -> None:
    """Persist the initial source name and editable graph baseline."""
    _prop_set(
        owner,
        MATERIAL_IMPORTED_NAME_PROPERTY,
        str(getattr(owner, "name", "")),
    )
    refresh_material_state_fingerprint(owner)


def store_armature_state_fingerprint(owner: Any) -> None:
    """Persist the post-import state used to guard exact source bone reuse."""
    _prop_set(
        owner,
        ARMATURE_STATE_FINGERPRINT_PROPERTY,
        armature_state_fingerprint(owner),
    )


def payload_from_owner(
    owner: Any,
    path: str = "customization",
    *,
    decoded_by_raw: Optional[dict[str, CustomizationPayload]] = None,
) -> Optional[CustomizationPayload]:
    raw = _prop_get(owner, CUSTOMIZATION_PROPERTY)
    if raw in (None, ""):
        return None
    if decoded_by_raw is None:
        return loads_payload(raw, path)
    if isinstance(raw, bytes):
        try:
            canonical_raw = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise CustomizationError(
                "reflected_metadata",
                f"JSON is not UTF-8: {exc}",
            ) from exc
    else:
        canonical_raw = str(raw)
    payload = decoded_by_raw.get(canonical_raw)
    if payload is None:
        payload = loads_payload(canonical_raw, path)
        decoded_by_raw[canonical_raw] = payload
    return payload


def source_id_from_owner(owner: Any) -> Optional[str]:
    """Return stable imported-file identity for one Blender owner."""
    payload = payload_from_owner(owner)
    return payload.source_id if payload is not None else None


def owner_sources_match(required_owner: Any, target_owner: Any) -> bool:
    """Require imported target ownership when the source owner has identity."""
    required_source_id = source_id_from_owner(required_owner)
    return (
        required_source_id is None
        or source_id_from_owner(target_owner) == required_source_id
    )


def _store_export_properties(owner: Any, options: ExportOptions) -> None:
    _prop_set(owner, EXPORT_POINTER_SIZE_PROPERTY, int(options.pointer_size))
    _prop_set(owner, EXPORT_LITTLE_ENDIAN_PROPERTY, bool(options.little_endian))
    _prop_set(owner, EXPORT_COMPRESSION_PROPERTY, options.compression)


def store_payload(owner: Any, payload: CustomizationPayload) -> None:
    _prop_set(owner, CUSTOMIZATION_PROPERTY, dumps_payload(payload))
    if payload.export_options is not None:
        _store_export_properties(owner, payload.export_options)


def _merged_payload(left: Optional[CustomizationPayload], right: CustomizationPayload) -> CustomizationPayload:
    if left is None:
        return copy.deepcopy(right)
    if left.source_id != right.source_id:
        raise CustomizationError(
            "customization.source_id",
            "cannot merge metadata from different source files onto one owner",
        )
    if left.source_name and right.source_name and left.source_name != right.source_name:
        raise CustomizationError(
            "customization.source_name",
            "conflicting source names for one source namespace",
        )
    owners_by_path = {owner.path: owner for owner in left.owners}
    for owner in right.owners:
        previous = owners_by_path.get(owner.path)
        if previous is not None:
            if previous.name != owner.name:
                raise CustomizationError(
                    f"{owner.path}.name",
                    "conflicting owner association names",
                )
            if previous.to_dict() != owner.to_dict():
                raise CustomizationError(
                    owner.path,
                    "conflicting owner association fields",
                )
        else:
            owners_by_path[owner.path] = owner
    metadata = copy.deepcopy(left.reflected_metadata)
    for path, value in right.reflected_metadata.items():
        if path in metadata and metadata[path] != value:
            raise CustomizationError(path, "conflicting reflected metadata values")
        metadata[path] = copy.deepcopy(value)
    models = left.models or right.models
    if (
        left.models
        and right.models
        and tuple(model.to_dict() for model in left.models)
        != tuple(model.to_dict() for model in right.models)
    ):
        raise CustomizationError("models", "conflicting model associations")
    options = left.export_options or right.export_options
    if left.export_options and right.export_options and left.export_options != right.export_options:
        raise CustomizationError("file.platform", "conflicting persisted export options")
    extras = copy.deepcopy(left.extra_fields)
    for key, value in right.extra_fields.items():
        if key in extras and extras[key] != value:
            raise CustomizationError(f"customization.{key}", "conflicting unknown persisted field")
        extras[key] = copy.deepcopy(value)
    return CustomizationPayload(
        owners=tuple(
            sorted(owners_by_path.values(), key=lambda owner: _owner_sort_key(owner.path))
        ),
        reflected_metadata=metadata,
        models=models,
        export_options=options,
        extra_fields=extras,
        source_id=left.source_id,
        source_name=left.source_name or right.source_name,
    )


def merge_payload(owner: Any, payload: CustomizationPayload, path: str = "customization") -> None:
    store_payload(owner, _merged_payload(payload_from_owner(owner, path), payload))


def transfer_file_payload(source: Any, target: Any) -> None:
    """Copy a reference-closed source payload from a temporary owner."""
    payload = payload_from_owner(source)
    if payload is not None:
        merge_payload(target, payload)


def _owner_sort_key(path: str) -> tuple[Any, ...]:
    parts = re.split(r"(\d+)", path)
    return tuple(int(part) if part.isdigit() else part for part in parts)


def extract_reflected_metadata(projection: Mapping[str, Any]) -> dict[str, Any]:
    """Return the exact bounded native reflected-metadata projection."""
    if not isinstance(projection, Mapping):
        raise CustomizationError("file", "customization projection must be an object")
    raw = projection.get("reflected_metadata")
    if not isinstance(raw, Mapping):
        raise CustomizationError("reflected_metadata", "projection field must be an object")
    platform = projection.get("platform", {})
    pointer_size = platform.get("pointer_size", 4) if isinstance(platform, Mapping) else 4
    if pointer_size not in _POINTER_SIZES:
        pointer_size = 4
    result = copy.deepcopy(dict(raw))
    budget = _Budget()
    for metadata_path, variant in result.items():
        _validate_reflected_metadata_path(metadata_path)
        _validate_variant(variant, metadata_path, budget, 0, pointer_size)
    encoded = json.dumps(
        result,
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    total_size = _utf8_size(encoded, "reflected_metadata")
    if total_size > MAX_TOTAL_METADATA_BYTES:
        raise CustomizationError("reflected_metadata", "bounded projection exceeds Blender payload limit")
    return result


def _projection_associations(projection: Mapping[str, Any]) -> dict[str, OwnerAssociation]:
    raw_source_name = projection.get("source_name")
    source_name = (
        ""
        if raw_source_name is None
        else _checked_string(raw_source_name, "file.source_name")
    )
    associations: dict[str, OwnerAssociation] = {
        "file": OwnerAssociation("file", source_name)
    }
    owners = projection.get("owners")
    if not isinstance(owners, Mapping):
        raise CustomizationError("owners", "projection field must be an object")
    expected_domains = {
        "textures",
        "materials",
        "skeletons",
        "meshes",
        "models",
        "track_groups",
        "animations",
    }
    unknown_domains = set(owners) - expected_domains
    if unknown_domains:
        name = sorted(unknown_domains)[0]
        raise CustomizationError(f"owners.{name}", "unknown owner domain")

    def add(
        record: Any,
        record_path: str,
        expected_kind: str,
        *,
        omit: Sequence[str] = (),
    ) -> None:
        if not isinstance(record, dict):
            raise CustomizationError(record_path, "expected an owner association object")
        value = {key: item for key, item in record.items() if key not in omit}
        association = OwnerAssociation.from_value(value, record_path)
        if association.kind != expected_kind:
            raise CustomizationError(
                f"{record_path}.path",
                f"expected a {expected_kind} owner path",
            )
        previous = associations.get(association.path)
        if (
            previous is not None
            and previous.to_dict() != association.to_dict()
        ):
            raise CustomizationError(
                association.path,
                "conflicting projected owner records",
            )
        associations[association.path] = association

    for domain in sorted(expected_domains):
        records = owners.get(domain, [])
        if not isinstance(records, list):
            raise CustomizationError(f"owners.{domain}", "owner domain must be an array")
        for index, record in enumerate(records):
            record_path = f"owners.{domain}[{index}]"
            if domain == "skeletons":
                add(record, record_path, "skeleton", omit=("bones",))
                if not isinstance(record, dict):
                    continue
                bones = record.get("bones", [])
                if not isinstance(bones, list):
                    raise CustomizationError(f"{record_path}.bones", "expected an array")
                for bone_index, bone in enumerate(bones):
                    add(bone, f"{record_path}.bones[{bone_index}]", "bone")
            elif domain == "track_groups":
                track_fields = (
                    "transform_tracks",
                    "vector_tracks",
                    "text_tracks",
                )
                add(record, record_path, "group", omit=track_fields)
                if not isinstance(record, dict):
                    continue
                for track_field in track_fields:
                    tracks = record.get(track_field, [])
                    if not isinstance(tracks, list):
                        raise CustomizationError(
                            f"{record_path}.{track_field}",
                            "expected an array",
                        )
                    for track_index, track in enumerate(tracks):
                        add(
                            track,
                            f"{record_path}.{track_field}[{track_index}]",
                            "track",
                        )
            else:
                expected_kind = {
                    "textures": "texture",
                    "materials": "material",
                    "meshes": "mesh",
                    "models": "model",
                    "animations": "animation",
                }[domain]
                add(record, record_path, expected_kind)
    return associations


def prepare_customization_projection(
    projection: Mapping[str, Any],
    *,
    source_identity: str = "",
) -> CustomizationPayload:
    """Validate a bounded native projection before any Blender scene mutation."""
    if not isinstance(projection, Mapping):
        raise CustomizationError("file", "customization projection must be an object")
    version = projection.get("version")
    if version != 1:
        raise CustomizationError("file.projection.version", f"unsupported projection version {version}")
    raw_source_name = projection.get("source_name")
    source_name = (
        ""
        if raw_source_name is None
        else _checked_string(raw_source_name, "file.source_name")
    )
    platform = projection.get("platform")
    if not isinstance(platform, Mapping):
        raise CustomizationError("file.platform", "projection field must be an object")
    options = ExportOptions.from_mapping(platform)
    associations = _projection_associations(projection)
    metadata = extract_reflected_metadata(projection)
    raw_models = projection.get("models", [])
    if not isinstance(raw_models, list):
        raise CustomizationError("models", "projection field must be an array")
    models = tuple(
        ModelAssociation.from_value(model, f"models[{index}]")
        for index, model in enumerate(raw_models)
    )
    known = {
        "version",
        "source_id",
        "source_name",
        "platform",
        "owners",
        "reflected_metadata",
        "models",
    }
    extras = {
        key: copy.deepcopy(value)
        for key, value in projection.items()
        if key not in known
    }
    if "source_metadata" in extras:
        _validate_source_metadata(extras["source_metadata"])
    _validate_json_value(extras, "file", _Budget(), 0)
    raw_source_id = projection.get("source_id")
    if raw_source_id is None:
        try:
            encoded = json.dumps(
                projection,
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
                sort_keys=True,
            ).encode("utf-8")
        except (TypeError, ValueError, RecursionError, UnicodeEncodeError) as exc:
            raise CustomizationError(
                "file",
                f"customization projection is not valid JSON: {exc}",
            ) from exc
        if source_identity:
            encoded = source_identity.encode("ascii") + b"\0" + encoded
        source_id = hashlib.sha256(encoded).hexdigest()
    else:
        source_id = _checked_string(
            raw_source_id,
            "file.source_id",
            allow_empty=False,
        )
    payload = CustomizationPayload(
        owners=tuple(sorted(associations.values(), key=lambda item: _owner_sort_key(item.path))),
        reflected_metadata=metadata,
        models=models,
        export_options=options,
        extra_fields=extras,
        source_id=source_id,
        source_name=source_name,
    )
    _animation_group_indices(payload)
    validate_model_association_references((payload,))
    dumps_payload(payload, max_bytes=MAX_TOTAL_METADATA_BYTES)
    _validate_attachment_envelopes(payload)
    return payload


def _same_path(left: Any, right: Any) -> bool:
    if not left or not right:
        return False
    try:
        return os.path.normcase(os.path.abspath(str(left))) == os.path.normcase(os.path.abspath(str(right)))
    except (OSError, TypeError, ValueError):
        return str(left) == str(right)


def _context_actions(context: Any) -> list[Any]:
    blend_data = getattr(context, "blend_data", None)
    return list(getattr(blend_data, "actions", []) or [])


def _actions_for_snapshot(
    context: Any,
    filepath: str,
    animation_count: int,
    actions: Optional[Iterable[Any]] = None,
) -> dict[int, list[Any]]:
    result: dict[int, list[Any]] = {}
    unindexed: list[Any] = []
    candidates = (
        list(actions)
        if actions is not None
        else _context_actions(context)
    )
    for action in candidates:
        if not _same_path(_prop_get(action, "gr2_animation_path", ""), filepath):
            continue
        raw_index = _prop_get(action, "gr2_animation_index", None)
        if isinstance(raw_index, bool) or not isinstance(raw_index, int) or raw_index < 0:
            unindexed.append(action)
            continue
        result.setdefault(raw_index, []).append(action)
    if animation_count == 1 and unindexed:
        result.setdefault(0, []).extend(unindexed)
    return result


def _animation_group_indices(payload: CustomizationPayload) -> dict[int, list[int]]:
    result: dict[int, list[int]] = {}
    groups = tuple(owner for owner in payload.owners if owner.kind == "group")
    group_paths = {owner.path for owner in groups}
    groups_by_name: dict[str, list[int]] = {}
    for owner in groups:
        index = owner_index(owner.path, "group")
        if index is not None and owner.name:
            groups_by_name.setdefault(owner.name, []).append(index)
    for association in payload.owners:
        if association.kind != "animation":
            continue
        animation_index = owner_index(association.path, "animation")
        if animation_index is None:
            continue
        raw_indices = association.extra_fields.get("track_group_indices", [])
        raw_names = association.extra_fields.get(
            "track_group_source_names",
            [None] * len(raw_indices),
        )
        indices: list[int] = []
        seen: set[int] = set()
        for offset, (raw_index, raw_name) in enumerate(
            zip(raw_indices, raw_names)
        ):
            member_path = (
                f"{association.path}.track_group_indices[{offset}]"
            )
            index = raw_index
            if index is None and raw_name is not None:
                matches = groups_by_name.get(raw_name, [])
                if not matches:
                    continue
                if len(matches) != 1:
                    raise CustomizationError(
                        member_path,
                        f"cannot uniquely resolve track group {raw_name!r}",
                    )
                index = matches[0]
            if index is None:
                raise CustomizationError(
                    member_path,
                    "missing track group index and source name",
                )
            group_path = f"track_groups[{index}]"
            if group_path not in group_paths:
                raise CustomizationError(
                    member_path,
                    f"references missing {group_path}",
                )
            resolved_index = int(index)
            if resolved_index in seen:
                raise CustomizationError(
                    member_path,
                    "duplicates an earlier resolved track group",
                )
            seen.add(resolved_index)
            indices.append(resolved_index)
        result[animation_index] = indices
    return result




def _payload_for_paths(
    paths: Iterable[str],
    template: CustomizationPayload,
    *,
    include_root_state: bool = False,
    include_source_state: bool = False,
) -> CustomizationPayload:
    path_set = set(paths)
    selected_metadata = {
        path: copy.deepcopy(value)
        for path, value in template.reflected_metadata.items()
        if _metadata_association_owner_path(path) in path_set
        or (
            _metadata_association_owner_path(path)
            in {"art_tool_info", "exporter_info"}
            and "file" in path_set
        )
    }
    selected_owners = tuple(
        association
        for association in template.owners
        if association.path in path_set
    )
    return CustomizationPayload(
        owners=selected_owners,
        reflected_metadata=selected_metadata,
        models=template.models if include_root_state else (),
        export_options=(
            template.export_options
            if include_root_state or include_source_state
            else None
        ),
        extra_fields=(
            copy.deepcopy(template.extra_fields)
            if include_root_state or include_source_state
            else {}
        ),
        source_id=template.source_id,
        source_name=template.source_name,
    )

def _validate_attachment_envelopes(
    payload: CustomizationPayload,
) -> None:
    group_indices = _animation_group_indices(payload)
    tracks_by_group: dict[int, list[str]] = {}
    for association in payload.owners:
        if association.kind != "track":
            continue
        group_index = owner_index(association.path, "group")
        if group_index is not None:
            tracks_by_group.setdefault(group_index, []).append(
                association.path
            )
    for association in payload.owners:
        paths = [association.path]
        if association.kind == "animation":
            animation_index = owner_index(association.path, "animation")
            if animation_index is not None:
                for group_index in group_indices.get(animation_index, []):
                    paths.append(f"track_groups[{group_index}]")
                    paths.extend(tracks_by_group.get(group_index, ()))
        envelope = _payload_for_paths(
            paths,
            payload,
            include_root_state=association.kind == "file",
        )
        dumps_payload(envelope, max_bytes=MAX_BLOB_BYTES)


def attach_imported_customization(
    importer: Any,
    prepared: CustomizationPayload | Mapping[str, Any],
) -> None:
    """Attach a prevalidated bounded projection after a GR2 import."""
    payload = (
        prepared
        if isinstance(prepared, CustomizationPayload)
        else prepare_customization_projection(prepared)
    )
    associations = {owner.path: owner for owner in payload.owners}
    collection = getattr(importer, "collection", None)
    if collection is None:
        raise CustomizationError("file", "import did not create a collection metadata owner")

    assigned_paths = {"file", "art_tool_info", "exporter_info"}
    merge_payload(
        collection,
        _payload_for_paths(("file",), payload, include_root_state=True),
        "file.customization",
    )

    meshes = getattr(importer, "meshes", {}) or {}
    for index, owner in meshes.items():
        path = f"meshes[{int(index)}]"
        merge_payload(owner, _payload_for_paths((path,), payload), path)
        assigned_paths.add(path)

    materials = getattr(importer, "materials", {}) or {}
    for index, owner in materials.items():
        path = f"materials[{int(index)}]"
        merge_payload(owner, _payload_for_paths((path,), payload), path)
        assigned_paths.add(path)

    images_by_index: dict[int, Any] = {}
    indexed_images = (
        getattr(importer, "texture_images_by_index", {}) or {}
    )
    if isinstance(indexed_images, Mapping):
        for raw_index, image in indexed_images.items():
            if (
                image is not None
                and isinstance(raw_index, int)
                and not isinstance(raw_index, bool)
                and raw_index >= 0
            ):
                images_by_index[int(raw_index)] = image
    seen_images = {id(image) for image in images_by_index.values()}
    for image in (getattr(importer, "texture_cache", {}) or {}).values():
        if image is None or id(image) in seen_images:
            continue
        seen_images.add(id(image))
        index = _prop_get(image, "gr2_texture_index", None)
        if isinstance(index, int) and not isinstance(index, bool) and index >= 0:
            images_by_index.setdefault(index, image)
    for index, image in images_by_index.items():
        path = f"textures[{index}]"
        merge_payload(image, _payload_for_paths((path,), payload), path)
        assigned_paths.add(path)

    armatures = getattr(importer, "armatures", {}) or {}
    for skeleton_index, armature in armatures.items():
        skeleton_path = f"skeletons[{int(skeleton_index)}]"
        merge_payload(armature, _payload_for_paths((skeleton_path,), payload), skeleton_path)
        assigned_paths.add(skeleton_path)
        for current_index, bone in enumerate(
            getattr(getattr(armature, "data", None), "bones", []) or []
        ):
            source_index = _prop_get(
                bone,
                SOURCE_BONE_INDEX_PROPERTY,
                current_index,
            )
            if (
                isinstance(source_index, bool)
                or not isinstance(source_index, int)
                or source_index < 0
            ):
                source_index = current_index
            bone_path = f"{skeleton_path}.bones[{source_index}]"
            merge_payload(
                bone,
                _payload_for_paths((bone_path,), payload),
                bone_path,
            )
            assigned_paths.add(bone_path)
        if payload.export_options is not None:
            _store_export_properties(armature, payload.export_options)

        source_bones = sorted(
            (
                (
                    int(owner.path.rsplit(".bones[", 1)[1][:-1]),
                    owner.name,
                )
                for owner in payload.owners
                if owner.kind == "bone"
                and owner.path.startswith(f"{skeleton_path}.bones[")
                and owner.path.endswith("]")
            ),
            key=lambda item: item[0],
        )
        _prop_set(
            armature,
            SOURCE_BONE_NAMES_PROPERTY,
            json.dumps(
                [name for _index, name in source_bones],
                ensure_ascii=False,
                allow_nan=False,
                separators=(",", ":"),
            ),
        )
    for model_index in range(len(payload.models)):
        path = f"models[{model_index}]"
        candidates = [
            owner
            for owner in armatures.values()
            if _prop_get(owner, "gr2_model_index", -1) == model_index
        ]
        if not candidates:
            candidates = [
                owner
                for owner in meshes.values()
                if _prop_get(owner, "gr2_model_index", -1) == model_index
            ]
        merge_payload(
            candidates[0] if candidates else collection,
            _payload_for_paths((path,), payload),
            path,
        )
        assigned_paths.add(path)

    animation_indices = [
        owner_index(owner.path, "animation")
        for owner in payload.owners
        if owner.kind == "animation"
    ]
    animation_count = max(
        (index for index in animation_indices if index is not None),
        default=-1,
    ) + 1
    actions_by_animation = _actions_for_snapshot(
        importer.context,
        importer.filepath,
        animation_count,
        getattr(importer, "_imported_actions", ()),
    )
    group_indices = _animation_group_indices(payload)
    animation_owners = {
        index: owner
        for owner in payload.owners
        if owner.kind == "animation"
        for index in (owner_index(owner.path, "animation"),)
        if index is not None
    }
    for animation_index, actions in actions_by_animation.items():
        animation_path = f"animations[{animation_index}]"
        paths = [animation_path]
        for group_index in group_indices.get(animation_index, []):
            group_path = f"track_groups[{group_index}]"
            paths.append(group_path)
            paths.extend(
                association.path
                for association in payload.owners
                if association.kind == "track"
                and association.path.startswith(f"{group_path}.")
            )
        for action in actions:
            animation_owner = animation_owners.get(animation_index)
            if animation_owner is not None:
                if _prop_get(
                    action,
                    SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY,
                    None,
                ) is None:
                    _prop_set(
                        action,
                        SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY,
                        str(getattr(action, "name", "")),
                    )
                for property_name, field_name in (
                    ("gr2_duration", "duration"),
                    ("gr2_time_step", "time_step"),
                    ("gr2_oversampling", "oversampling"),
                    ("gr2_default_loop_count", "default_loop_count"),
                    ("gr2_animation_flags", "flags"),
                ):
                    if field_name in animation_owner.extra_fields:
                        _prop_set(
                            action,
                            property_name,
                            animation_owner.extra_fields[field_name],
                        )
            merge_payload(action, _payload_for_paths(paths, payload), animation_path)
            store_action_fingerprint(action)
        if actions:
            assigned_paths.update(paths)

    fallback_paths = set(associations) - assigned_paths
    fallback_paths.update(
        _metadata_association_owner_path(path)
        for path in payload.reflected_metadata
        if _metadata_association_owner_path(path) not in assigned_paths
    )
    if fallback_paths:
        merge_payload(
            collection,
            _payload_for_paths(fallback_paths, payload),
            "file.customization",
        )


def attach_animation_customization(
    context: Any,
    filepath: str,
    prepared: CustomizationPayload | Mapping[str, Any],
    *,
    actions: Optional[Iterable[Any]] = None,
) -> None:
    """Attach projected animation/group/track owners to external actions."""
    payload = (
        prepared
        if isinstance(prepared, CustomizationPayload)
        else prepare_customization_projection(prepared)
    )
    animation_indices = [
        owner_index(owner.path, "animation")
        for owner in payload.owners
        if owner.kind == "animation"
    ]
    animation_count = max(
        (index for index in animation_indices if index is not None),
        default=-1,
    ) + 1
    actions_by_animation = _actions_for_snapshot(
        context,
        filepath,
        animation_count,
        actions,
    )
    group_indices = _animation_group_indices(payload)
    animation_owners = {
        index: owner
        for owner in payload.owners
        if owner.kind == "animation"
        for index in (owner_index(owner.path, "animation"),)
        if index is not None
    }
    for animation_index, actions in actions_by_animation.items():
        paths = ["file", f"animations[{animation_index}]"]
        for group_index in group_indices.get(animation_index, []):
            group_path = f"track_groups[{group_index}]"
            paths.append(group_path)
            paths.extend(
                association.path
                for association in payload.owners
                if association.kind == "track"
                and association.path.startswith(f"{group_path}.")
            )
        for action in actions:
            animation_owner = animation_owners.get(animation_index)
            if animation_owner is not None:
                if _prop_get(
                    action,
                    SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY,
                    None,
                ) is None:
                    _prop_set(
                        action,
                        SOURCE_ANIMATION_IMPORTED_NAME_PROPERTY,
                        str(getattr(action, "name", "")),
                    )
                for property_name, field_name in (
                    ("gr2_duration", "duration"),
                    ("gr2_time_step", "time_step"),
                    ("gr2_oversampling", "oversampling"),
                    ("gr2_default_loop_count", "default_loop_count"),
                    ("gr2_animation_flags", "flags"),
                ):
                    if field_name in animation_owner.extra_fields:
                        _prop_set(
                            action,
                            property_name,
                            animation_owner.extra_fields[field_name],
                        )
            merge_payload(
                action,
                _payload_for_paths(
                    paths,
                    payload,
                    include_source_state=True,
                ),
                f"animations[{animation_index}]",
            )
            store_action_fingerprint(action)


def owner_associations(owner: Any, kind: Optional[str] = None) -> tuple[OwnerAssociation, ...]:
    payload = payload_from_owner(owner)
    if payload is None:
        return ()
    return tuple(association for association in payload.owners if kind is None or association.kind == kind)

def namespaced_owner_associations(
    owner: Any,
    kind: Optional[str] = None,
    *,
    decoded_by_raw: Optional[dict[str, CustomizationPayload]] = None,
) -> tuple[tuple[str, OwnerAssociation], ...]:
    payload = payload_from_owner(
        owner,
        decoded_by_raw=decoded_by_raw,
    )
    if payload is None:
        return ()
    return tuple(
        (payload.source_id, association)
        for association in payload.owners
        if kind is None or association.kind == kind
    )



def collect_payloads(
    owners: Iterable[Any],
    *,
    decoded_by_raw: Optional[dict[str, CustomizationPayload]] = None,
) -> tuple[CustomizationPayload, ...]:
    """Decode and merge owner fragments once without copying accumulated trees."""
    seen_owners: set[int] = set()
    if decoded_by_raw is None:
        decoded_by_raw = {}
    seen_raw_by_source: dict[str, set[str]] = {}
    accumulators: dict[str, dict[str, Any]] = {}
    source_order: list[str] = []
    missing = object()

    def models_equal(
        left: tuple[ModelAssociation, ...],
        right: tuple[ModelAssociation, ...],
    ) -> bool:
        if len(left) != len(right):
            return False
        return all(
            left_model.name == right_model.name
            and left_model.skeleton_index == right_model.skeleton_index
            and left_model.mesh_indices == right_model.mesh_indices
            and left_model.skeleton_source_name
            == right_model.skeleton_source_name
            and left_model.mesh_source_names == right_model.mesh_source_names
            and left_model.extra_fields == right_model.extra_fields
            for left_model, right_model in zip(left, right)
        )

    for owner in owners:
        if owner is None or id(owner) in seen_owners:
            continue
        seen_owners.add(id(owner))
        raw = _prop_get(owner, CUSTOMIZATION_PROPERTY)
        if raw in (None, ""):
            continue
        if isinstance(raw, bytes):
            try:
                canonical_raw = raw.decode("utf-8")
            except UnicodeDecodeError as exc:
                raise CustomizationError(
                    "reflected_metadata",
                    f"JSON is not UTF-8: {exc}",
                ) from exc
        else:
            canonical_raw = str(raw)

        payload = decoded_by_raw.get(canonical_raw)
        if payload is None:
            payload = loads_payload(canonical_raw)
            decoded_by_raw[canonical_raw] = payload

        source_seen = seen_raw_by_source.setdefault(payload.source_id, set())
        if canonical_raw in source_seen:
            continue
        source_seen.add(canonical_raw)

        accumulator = accumulators.get(payload.source_id)
        if accumulator is None:
            source_order.append(payload.source_id)
            accumulators[payload.source_id] = {
                "owners": {item.path: item for item in payload.owners},
                "reflected_metadata": dict(payload.reflected_metadata),
                "models": payload.models,
                "export_options": payload.export_options,
                "extra_fields": dict(payload.extra_fields),
                "source_name": payload.source_name,
            }
            continue

        source_name = accumulator["source_name"]
        if source_name and payload.source_name and source_name != payload.source_name:
            raise CustomizationError(
                "customization.source_name",
                "conflicting source names for one source namespace",
            )
        if not source_name:
            accumulator["source_name"] = payload.source_name

        owners_by_path = accumulator["owners"]
        for association in payload.owners:
            previous = owners_by_path.get(association.path)
            if previous is None:
                owners_by_path[association.path] = association
                continue
            if previous.name != association.name:
                raise CustomizationError(
                    f"{association.path}.name",
                    "conflicting owner association names",
                )
            if previous.extra_fields != association.extra_fields:
                raise CustomizationError(
                    association.path,
                    "conflicting owner association fields",
                )

        metadata = accumulator["reflected_metadata"]
        for path, value in payload.reflected_metadata.items():
            previous = metadata.get(path, missing)
            if previous is not missing and previous != value:
                raise CustomizationError(
                    path,
                    "conflicting reflected metadata values",
                )
            if previous is missing:
                metadata[path] = value

        current_models = accumulator["models"]
        if current_models and payload.models:
            if not models_equal(current_models, payload.models):
                raise CustomizationError(
                    "models",
                    "conflicting model associations",
                )
        elif payload.models:
            accumulator["models"] = payload.models

        current_options = accumulator["export_options"]
        if (
            current_options is not None
            and payload.export_options is not None
            and current_options != payload.export_options
        ):
            raise CustomizationError(
                "file.platform",
                "conflicting persisted export options",
            )
        if current_options is None:
            accumulator["export_options"] = payload.export_options

        extras = accumulator["extra_fields"]
        for key, value in payload.extra_fields.items():
            previous = extras.get(key, missing)
            if previous is not missing and previous != value:
                raise CustomizationError(
                    f"customization.{key}",
                    "conflicting unknown persisted field",
                )
            if previous is missing:
                extras[key] = value

    total_size = 0
    result: list[CustomizationPayload] = []
    for source_id in source_order:
        accumulator = accumulators[source_id]
        payload = CustomizationPayload(
            owners=tuple(
                sorted(
                    accumulator["owners"].values(),
                    key=lambda owner: _owner_sort_key(owner.path),
                )
            ),
            reflected_metadata=accumulator["reflected_metadata"],
            models=accumulator["models"],
            export_options=accumulator["export_options"],
            extra_fields=accumulator["extra_fields"],
            source_id=source_id,
            source_name=accumulator["source_name"],
        )
        encoded = dumps_payload(
            payload,
            max_bytes=MAX_TOTAL_METADATA_BYTES,
        )
        total_size += _utf8_size(encoded, "reflected_metadata")
        if total_size > MAX_TOTAL_METADATA_BYTES:
            raise CustomizationError(
                "reflected_metadata",
                "aggregate unique Blender metadata is too large",
            )
        result.append(payload)
    return tuple(result)


def collect_model_associations(
    payloads: Iterable[CustomizationPayload],
) -> tuple[tuple[str, tuple[ModelAssociation, ...]], ...]:
    tables: dict[str, tuple[ModelAssociation, ...]] = {}
    order: list[str] = []
    for payload in payloads:
        if not payload.models:
            continue
        previous = tables.get(payload.source_id)
        if (
            previous is not None
            and tuple(model.to_dict() for model in previous)
            != tuple(model.to_dict() for model in payload.models)
        ):
            raise CustomizationError(
                f"sources.{payload.source_id}.models",
                "conflicting persisted model associations for one source",
            )
        if previous is None:
            order.append(payload.source_id)
            tables[payload.source_id] = payload.models
    return tuple((source_id, tables[source_id]) for source_id in order)

def validate_model_association_references(
    payloads: Iterable[CustomizationPayload],
) -> None:
    payload_list = tuple(payloads)
    source_indices: set[tuple[str, str, int]] = set()
    source_names: dict[tuple[str, str, str], list[int]] = {}
    for payload in payload_list:
        for owner in payload.owners:
            if owner.kind not in {"mesh", "skeleton"}:
                continue
            index = owner_index(owner.path, owner.kind)
            if index is None:
                continue
            source_indices.add((payload.source_id, owner.kind, index))
            if owner.name:
                source_names.setdefault(
                    (payload.source_id, owner.kind, owner.name),
                    [],
                ).append(index)

    def resolve(
        source_id: str,
        kind: str,
        index: Optional[int],
        source_name: Optional[str],
        path: str,
    ) -> Optional[int]:
        if index is not None:
            resolved = int(index)
            if (source_id, kind, resolved) not in source_indices:
                raise CustomizationError(
                    path,
                    f"references missing {kind} source index {resolved}",
                )
            return resolved
        matches = tuple(
            dict.fromkeys(
                source_names.get(
                    (source_id, kind, source_name or ""),
                    (),
                )
            )
        )
        if not matches:
            if source_name is not None:
                return None
            raise CustomizationError(
                path,
                f"missing {kind} source index and name",
            )
        if len(matches) != 1:
            raise CustomizationError(
                path,
                f"cannot uniquely resolve {kind} source name {source_name!r}",
            )
        return matches[0]

    for source_id, models in collect_model_associations(payload_list):
        for model_index, model in enumerate(models):
            resolved_meshes: set[int] = set()
            mesh_names = (
                model.mesh_source_names
                or (None,) * len(model.mesh_indices)
            )
            for offset, (index, source_name) in enumerate(
                zip(model.mesh_indices, mesh_names)
            ):
                path = f"models[{model_index}].mesh_indices[{offset}]"
                resolved = resolve(
                    source_id,
                    "mesh",
                    index,
                    source_name,
                    path,
                )
                if resolved is None:
                    continue
                if resolved in resolved_meshes:
                    raise CustomizationError(
                        path,
                        "duplicates an earlier resolved mesh",
                    )
                resolved_meshes.add(resolved)
            if (
                model.skeleton_index is not None
                or model.skeleton_source_name is not None
            ):
                resolve(
                    source_id,
                    "skeleton",
                    model.skeleton_index,
                    model.skeleton_source_name,
                    f"models[{model_index}].skeleton_index",
                )


def _owner_export_options(owner: Any, payload: Optional[CustomizationPayload]) -> Optional[ExportOptions]:
    raw_values = {
        "pointer_size": _prop_get(owner, EXPORT_POINTER_SIZE_PROPERTY, None),
        "little_endian": _prop_get(owner, EXPORT_LITTLE_ENDIAN_PROPERTY, None),
        "compression": _prop_get(owner, EXPORT_COMPRESSION_PROPERTY, None),
    }
    if all(value is None for value in raw_values.values()):
        return payload.export_options if payload else None
    defaults = payload.export_options if payload and payload.export_options else ExportOptions()
    values = {
        "pointer_size": defaults.pointer_size if raw_values["pointer_size"] is None else raw_values["pointer_size"],
        "little_endian": defaults.little_endian if raw_values["little_endian"] is None else raw_values["little_endian"],
        "compression": defaults.compression if raw_values["compression"] is None else raw_values["compression"],
    }
    return ExportOptions.from_mapping(values)


def resolve_export_options(
    owners: Iterable[Any],
    *,
    pointer_size: Optional[int] = None,
    little_endian: Optional[bool] = None,
    compression: Optional[str] = None,
    decoded_by_raw: Optional[dict[str, CustomizationPayload]] = None,
) -> ExportOptions:
    """Resolve explicit overrides over consistent imported source defaults."""
    if (
        pointer_size is not None
        and little_endian is not None
        and compression is not None
    ):
        return ExportOptions(pointer_size, little_endian, compression)
    persisted_defaults: list[ExportOptions] = []
    property_values: list[ExportOptions] = []
    seen = set()
    for owner in owners:
        if owner is None or id(owner) in seen:
            continue
        seen.add(id(owner))
        payload = payload_from_owner(
            owner,
            decoded_by_raw=decoded_by_raw,
        )
        if payload is not None and payload.export_options is not None:
            persisted_defaults.append(payload.export_options)
        has_properties = any(
            _prop_get(owner, key, None) is not None
            for key in (
                EXPORT_POINTER_SIZE_PROPERTY,
                EXPORT_LITTLE_ENDIAN_PROPERTY,
                EXPORT_COMPRESSION_PROPERTY,
            )
        )
        if has_properties:
            property_values.append(_owner_export_options(owner, payload))

    explicit = {
        "pointer_size": pointer_size,
        "little_endian": little_endian,
        "compression": compression,
    }
    standard = ExportOptions()
    resolved: dict[str, Any] = {}
    for field_name, explicit_value in explicit.items():
        if explicit_value is not None:
            resolved[field_name] = explicit_value
            continue
        persisted_values = {
            getattr(candidate, field_name)
            for candidate in persisted_defaults
        }
        if len(persisted_values) > 1:
            raise CustomizationError(
                f"file.platform.{field_name}",
                "conflicting imported source defaults",
            )
        baseline = (
            next(iter(persisted_values))
            if persisted_values
            else getattr(standard, field_name)
        )
        overrides = {
            getattr(candidate, field_name)
            for candidate in property_values
            if getattr(candidate, field_name) != baseline
        }
        if len(overrides) > 1:
            raise CustomizationError(
                f"file.platform.{field_name}",
                "conflicting Blender export overrides",
            )
        resolved[field_name] = next(iter(overrides)) if overrides else baseline
    return ExportOptions(**resolved)


def collect_reflected_metadata(
    payloads: Iterable[CustomizationPayload],
    owner_path_remap: Mapping[tuple[str, str], Sequence[str]],
    *,
    pointer_size: int = 4,
) -> dict[str, Any]:
    """Collect exact native Variants through source-namespaced owner remaps."""
    result: dict[str, Any] = {}
    for payload in payloads:
        for source_path, variant in payload.reflected_metadata.items():
            source_owner = _metadata_owner_path(source_path)
            association_owner = _metadata_association_owner_path(source_path)
            targets = owner_path_remap.get(
                (payload.source_id, association_owner),
                (),
            )
            if (
                not targets
                and association_owner in {"art_tool_info", "exporter_info"}
                and (payload.source_id, "file") in owner_path_remap
            ):
                targets = (association_owner,)
            structural_suffix = source_owner[len(association_owner) :]
            for target_owner in targets:
                target_path = (
                    f"{target_owner}{structural_suffix}.extended_data"
                )
                _validate_reflected_metadata_path(target_path)
                if target_path in result and result[target_path] != variant:
                    raise CustomizationError(
                        target_path,
                        "conflicting reflected metadata values",
                    )
                result[target_path] = copy.deepcopy(variant)
    budget = _Budget()
    for path, variant in result.items():
        _validate_variant(variant, path, budget, 0, pointer_size)
    return dict(sorted(result.items(), key=lambda item: _owner_sort_key(item[0])))


def set_reflected_value(
    owner: Any,
    metadata_path: str,
    member_path: Sequence[str | int],
    reflected_value: Mapping[str, Any],
) -> None:
    """Replace one tagged reflected member without rewriting untouched siblings."""
    payload = payload_from_owner(owner, metadata_path)
    if payload is None or metadata_path not in payload.reflected_metadata:
        raise CustomizationError(metadata_path, "owner has no reflected metadata at this path")
    replacement = copy.deepcopy(dict(reflected_value))
    budget = _Budget()
    target_path = f"{metadata_path}.values"
    for token in member_path:
        target_path += f"[{token}]" if isinstance(token, int) else f".value.{token}"
    _validate_reflected_value(replacement, target_path, budget, 0)

    variant = payload.reflected_metadata[metadata_path]
    current = variant["values"]
    if not member_path:
        variant["values"] = replacement
    else:
        for offset, token in enumerate(member_path[:-1]):
            if isinstance(token, int):
                if current.get("kind") != "array" or not isinstance(current.get("value"), list):
                    raise CustomizationError(target_path, f"member token {offset} does not address an array")
                if token < 0 or token >= len(current["value"]):
                    raise CustomizationError(target_path, f"array index {token} is out of range")
                current = current["value"][token]
            else:
                if current.get("kind") != "object" or not isinstance(current.get("value"), dict):
                    raise CustomizationError(target_path, f"member token {offset} does not address an object")
                if token not in current["value"]:
                    raise CustomizationError(target_path, f"unknown reflected member '{token}'")
                current = current["value"][token]
        final = member_path[-1]
        if isinstance(final, int):
            if current.get("kind") != "array" or not isinstance(current.get("value"), list):
                raise CustomizationError(target_path, "final token does not address an array")
            if final < 0 or final >= len(current["value"]):
                raise CustomizationError(target_path, f"array index {final} is out of range")
            current["value"][final] = replacement
        else:
            if current.get("kind") != "object" or not isinstance(current.get("value"), dict):
                raise CustomizationError(target_path, "final token does not address an object")
            if final not in current["value"]:
                raise CustomizationError(target_path, f"unknown reflected member '{final}'")
            current["value"][final] = replacement
    store_payload(owner, payload)


def validate_owner_payload(owner: Any, fallback_path: str = "customization") -> None:
    payload = payload_from_owner(owner, fallback_path)
    if payload is not None:
        dumps_payload(payload)
    _owner_export_options(owner, payload)


CLASSES: tuple[type, ...] = ()
