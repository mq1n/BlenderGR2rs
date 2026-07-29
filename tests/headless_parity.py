"""Blender 5.2 headless GR2 import/export/reimport parity runner.

Invoke through Blender so ``bpy`` and the add-on native library are available::

    blender --background --python headless_parity.py -- \
        --manifest corpus.json --output parity-results.json

The JSON manifest is produced by :mod:`asset_manifest`.  Corpus discovery is
never performed here: a saved manifest is the reproducibility boundary.
"""

from __future__ import annotations

import argparse
import gc
import hashlib
import importlib.util
import json
import math
import os
import shutil
import struct
import sys
import tempfile
import time
import traceback
from pathlib import Path, PurePosixPath
from typing import Any, Iterable, Mapping, Sequence

__all__ = [
    "RESULT_SCHEMA_VERSION",
    "DOMAIN_NAMES",
    "SEMANTIC_TOLERANCES",
    "parse_args",
    "snapshot_scene",
    "run_manifest",
    "main",
]

RESULT_SCHEMA_VERSION = 1
DOMAIN_NAMES: tuple[str, ...] = (
    "textures",
    "materials",
    "skeletons",
    "vertex_datas",
    "tri_topologies",
    "meshes",
    "models",
    "track_groups",
    "animations",
)
SEMANTIC_TOLERANCES: dict[str, float | int] = {
    "absolute": 1.0e-6,
    "relative": 1.0e-5,
    "geometry_absolute": 3.0e-3,
    "transform_absolute": 1.0e-4,
    "animation_absolute": 1.0e-5,
    "max_differences": 64,
}

_ADDON_MODULE_NAME = "_granny_rs_blender_headless_parity"
_SCRIPT_DIR = Path(__file__).resolve().parent
_ADDON_DIR = _SCRIPT_DIR.parent / "BlenderGR2rs"
_MISSING = object()
_PATH_PROPERTY_MARKER = "<corpus-asset-path>"
_CAPTURE_CUSTOM_PROPERTIES = True


class RunnerError(RuntimeError):
    """A deterministic runner configuration or stage failure."""


class SceneSnapshotError(RunnerError):
    """A scene value could not be represented in the semantic snapshot."""

    def __init__(self, path: str, message: str):
        self.path = path
        super().__init__(f"{path}: {message}")


class SceneSnapshot(dict[str, Any]):
    """Serialized scene mapping with non-serialized geometry sidecars."""

    geometry_sidecars: dict[tuple[str, str], dict[str, Any]]


class _ArgumentParser(argparse.ArgumentParser):
    def error(self, message: str) -> None:
        raise RunnerError(message)


def _blender_script_arguments(argv: Sequence[str]) -> list[str]:
    values = list(argv)
    if "--" in values:
        return values[values.index("--") + 1 :]
    return values[1:]


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    """Parse runner arguments, excluding Blender's arguments before ``--``."""
    parser = _ArgumentParser(
        description="Run deterministic GR2 semantic parity cases in headless Blender."
    )
    parser.add_argument(
        "--manifest",
        required=True,
        help="JSON manifest previously emitted by asset_manifest.py",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="Structured JSON result path",
    )
    parser.add_argument(
        "--single-case",
        default="",
        help="Run only the exact case id (or exact relative_path)",
    )
    arguments = _blender_script_arguments(sys.argv) if argv is None else list(argv)
    return parser.parse_args(arguments)


def _base_result(manifest_path: str = "", single_case: str = "") -> dict[str, Any]:
    return {
        "schema_version": RESULT_SCHEMA_VERSION,
        "runner": "BlenderGR2rs.headless_parity",
        "manifest": os.path.abspath(manifest_path) if manifest_path else "",
        "single_case": single_case,
        "status": "error",
        "environment": {},
        "summary": {
            "selected": 0,
            "visited": 0,
            "passed": 0,
            "failed": 0,
            "skipped": 0,
            "domain_counters": {
                domain: {"visited": 0, "skipped": 0, "error": 0}
                for domain in DOMAIN_NAMES
            },
        },
        "cases": [],
        "failures": [],
    }


def _exception_record(exc: BaseException) -> dict[str, str]:
    return {
        "type": type(exc).__name__,
        "message": str(exc),
        "traceback": "".join(traceback.format_exception(type(exc), exc, exc.__traceback__)),
    }


def _atomic_write_json(path: str, payload: Mapping[str, Any]) -> None:
    output_path = Path(path).expanduser().resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)
    temporary_path = output_path.with_name(f".{output_path.name}.{os.getpid()}.tmp")
    text = json.dumps(
        payload,
        ensure_ascii=False,
        allow_nan=False,
        indent=2,
        sort_keys=True,
    ) + "\n"
    try:
        with temporary_path.open("w", encoding="utf-8", newline="\n") as handle:
            handle.write(text)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(temporary_path, output_path)
    finally:
        try:
            temporary_path.unlink()
        except FileNotFoundError:
            pass


def _write_or_print_result(output_path: str, result: dict[str, Any]) -> bool:
    try:
        _atomic_write_json(output_path, result)
    except BaseException as exc:
        result.setdefault("failures", []).append(
            {
                "stage": "result_write",
                "path": "output",
                "message": str(exc),
                "exception": _exception_record(exc),
            }
        )
        result["status"] = "error"
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
        return False
    return True


def _load_asset_manifest_module() -> Any:
    module_path = _SCRIPT_DIR / "asset_manifest.py"
    if not module_path.is_file():
        raise RunnerError(f"asset manifest helper is missing: {module_path}")
    module_name = "_granny_rs_blender_asset_manifest"
    module = sys.modules.get(module_name)
    if module is not None:
        return module
    spec = importlib.util.spec_from_file_location(module_name, module_path)
    if spec is None or spec.loader is None:
        raise RunnerError(f"cannot load asset manifest helper: {module_path}")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    try:
        spec.loader.exec_module(module)
    except BaseException:
        sys.modules.pop(module_name, None)
        raise
    return module


def _load_manifest_json(path: str) -> tuple[Any, list[dict[str, Any]]]:
    helper = _load_asset_manifest_module()
    if tuple(getattr(helper, "DOMAINS", ())) != DOMAIN_NAMES:
        raise RunnerError(
            "asset_manifest.DOMAIN_NAMES contract changed: "
            f"expected {DOMAIN_NAMES!r}, got {tuple(getattr(helper, 'DOMAINS', ()))!r}"
        )
    manifest = helper.load_manifest(os.path.abspath(path))
    cases: list[dict[str, Any]] = []
    for manifest_case in manifest.cases:
        case = manifest_case.to_dict()
        root_ref = manifest_case.root_ref
        if root_ref in manifest.corpus_roots:
            root_path = helper.resolve_corpus_root(root_ref, manifest.corpus_roots)
            resolved_path = helper.resolve_case_path(
                manifest_case, manifest.corpus_roots
            )
        elif os.path.isabs(root_ref):
            root_path = root_ref
            resolved_path = helper.resolve_case_path(manifest_case)
        else:
            raise RunnerError(
                f"case {manifest_case.id!r} references unknown corpus root "
                f"{root_ref!r}"
            )
        case["_root_path"] = os.path.abspath(os.path.normpath(root_path))
        case["_resolved_path"] = os.path.abspath(os.path.normpath(resolved_path))
        cases.append(case)
    _validate_cases(cases, int(manifest.schema_version), int(helper.SCHEMA_VERSION))
    return manifest, cases


def _validate_cases(
    cases: Sequence[Mapping[str, Any]], schema_version: int, expected_schema: int
) -> None:
    if schema_version != expected_schema:
        raise RunnerError(
            f"unsupported manifest schema_version {schema_version}; expected {expected_schema}"
        )
    seen_ids: set[str] = set()
    for index, case in enumerate(cases):
        prefix = f"cases[{index}]"
        case_id = case.get("id")
        if not isinstance(case_id, str) or not case_id:
            raise RunnerError(f"{prefix}.id must be a non-empty string")
        if case_id in seen_ids:
            raise RunnerError(f"{prefix}.id duplicates {case_id!r}")
        seen_ids.add(case_id)

        kind = case.get("kind")
        if kind not in {"gr2", "source"}:
            raise RunnerError(f"{prefix}.kind must be 'gr2' or 'source', got {kind!r}")
        classification_source = case.get("classification_source")
        if classification_source not in {"native_snapshot", "heuristic"}:
            raise RunnerError(
                f"{prefix}.classification_source must be "
                "'native_snapshot' or 'heuristic'"
            )
        if not isinstance(case.get("classification_error", ""), str):
            raise RunnerError(f"{prefix}.classification_error must be a string")
        root_ref = case.get("root_ref")
        root = case.get("_root_path")
        candidate = case.get("_resolved_path")
        relative_path = case.get("relative_path")
        if not isinstance(root_ref, str) or not root_ref:
            raise RunnerError(f"{prefix}.root_ref must be a non-empty string")
        if not isinstance(root, str) or not root or not os.path.isabs(root):
            raise RunnerError(f"{prefix}.root_ref did not resolve to an absolute path")
        if not isinstance(candidate, str) or not os.path.isabs(candidate):
            raise RunnerError(f"{prefix}.relative_path did not resolve to an absolute path")
        if not isinstance(relative_path, str) or not relative_path:
            raise RunnerError(f"{prefix}.relative_path must be a non-empty string")
        if "\\" in relative_path:
            raise RunnerError(f"{prefix}.relative_path must use forward slashes")
        relative = PurePosixPath(relative_path)
        if relative.is_absolute() or ".." in relative.parts:
            raise RunnerError(f"{prefix}.relative_path escapes its corpus root")
        try:
            common = os.path.commonpath((root, candidate))
        except ValueError as exc:
            raise RunnerError(f"{prefix}.relative_path is on a different volume") from exc
        if os.path.normcase(common) != os.path.normcase(root):
            raise RunnerError(f"{prefix}.relative_path escapes its corpus root")

        counters = case.get("domain_counters", {})
        if not isinstance(counters, dict):
            raise RunnerError(f"{prefix}.domain_counters must be an object")
        if kind == "gr2":
            missing = [domain for domain in DOMAIN_NAMES if domain not in counters]
            extra = sorted(set(counters).difference(DOMAIN_NAMES))
            if missing or extra:
                raise RunnerError(
                    f"{prefix}.domain_counters keys mismatch; missing={missing}, extra={extra}"
                )
        elif counters:
            raise RunnerError(f"{prefix}.domain_counters must be empty for source cases")
        for domain, value in counters.items():
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                raise RunnerError(
                    f"{prefix}.domain_counters.{domain} must be a non-negative integer"
                )


def _select_cases(
    cases: Sequence[dict[str, Any]], single_case: str
) -> list[dict[str, Any]]:
    ordered = sorted(cases, key=lambda case: (case["id"], case["relative_path"]))
    if not single_case:
        return ordered
    selected = [
        case
        for case in ordered
        if case["id"] == single_case or case["relative_path"] == single_case
    ]
    if not selected:
        raise RunnerError(f"single case was not found in the manifest: {single_case!r}")
    if len(selected) != 1:
        raise RunnerError(f"single case selector is ambiguous: {single_case!r}")
    return selected


def _load_addon_modules() -> tuple[Any, Any, Any, Any]:
    try:
        import bpy  # type: ignore
    except ImportError as exc:
        raise RunnerError("headless_parity.py must run inside Blender") from exc

    if bpy.app.version < (5, 2, 0):
        raise RunnerError(
            f"Blender 5.2 or newer is required, found {bpy.app.version_string}"
        )
    init_path = _ADDON_DIR / "__init__.py"
    if not init_path.is_file():
        raise RunnerError(f"add-on package is missing: {_ADDON_DIR}")

    package = sys.modules.get(_ADDON_MODULE_NAME)
    if package is None:
        spec = importlib.util.spec_from_file_location(
            _ADDON_MODULE_NAME,
            init_path,
            submodule_search_locations=[str(_ADDON_DIR)],
        )
        if spec is None or spec.loader is None:
            raise RunnerError(f"cannot load add-on package: {_ADDON_DIR}")
        package = importlib.util.module_from_spec(spec)
        sys.modules[_ADDON_MODULE_NAME] = package
        try:
            spec.loader.exec_module(package)
        except BaseException:
            for module_name in list(sys.modules):
                if module_name == _ADDON_MODULE_NAME or module_name.startswith(
                    f"{_ADDON_MODULE_NAME}."
                ):
                    sys.modules.pop(module_name, None)
            raise

    native = sys.modules.get(f"{_ADDON_MODULE_NAME}.gr2_native")
    importer = sys.modules.get(f"{_ADDON_MODULE_NAME}.gr2_importer")
    exporter = sys.modules.get(f"{_ADDON_MODULE_NAME}.gr2_exporter")
    if native is None or importer is None or exporter is None:
        raise RunnerError("add-on importer/exporter modules did not load")
    if not native.initialize():
        raise RunnerError("GrannyRs native library initialization failed")
    for api_name in ("semantic_snapshot", "compare_semantic_snapshots"):
        if not callable(getattr(native, api_name, None)):
            raise RunnerError(f"native semantic parity API is unavailable: {api_name}")
    return bpy, native, importer, exporter


def _reset_scene(bpy: Any) -> None:
    result = bpy.ops.wm.read_factory_settings(use_empty=True)
    if "FINISHED" not in result:
        raise RunnerError(f"factory scene reset failed: {sorted(result)!r}")
    if bpy.context.scene is None:
        raise RunnerError("factory scene reset did not create an active scene")
    gc.collect()


def _finite_float(value: Any, path: str) -> float:
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise SceneSnapshotError(path, f"expected a number, got {type(value).__name__}") from exc
    if not math.isfinite(number):
        raise SceneSnapshotError(path, f"non-finite number {number!r}")
    return number


def _vector(values: Iterable[Any], path: str) -> list[float]:
    return [
        _finite_float(value, f"{path}[{index}]")
        for index, value in enumerate(values)
    ]


def _matrix(matrix: Any, path: str) -> list[list[float]]:
    return [
        _vector(row, f"{path}[{row_index}]")
        for row_index, row in enumerate(matrix)
    ]


_GEOMETRY_QUANTUM = SEMANTIC_TOLERANCES["geometry_absolute"]
_SCALAR_QUANTUM = SEMANTIC_TOLERANCES["absolute"]


def _pack_record_value(buffer: bytearray, value: Any) -> None:
    """Pack one canonical geometry record without JSON or per-value hashing."""
    if isinstance(value, bool):
        buffer.extend(b"T" if value else b"F")
        return
    if isinstance(value, int):
        if -(1 << 63) <= value < (1 << 63):
            buffer.extend(b"i")
            buffer.extend(struct.pack("<q", value))
        else:
            encoded = str(value).encode("ascii")
            buffer.extend(b"I")
            buffer.extend(struct.pack("<I", len(encoded)))
            buffer.extend(encoded)
        return
    if isinstance(value, float):
        buffer.extend(b"d")
        buffer.extend(struct.pack("<d", value))
        return
    if isinstance(value, (tuple, list)):
        buffer.extend(b"[")
        buffer.extend(struct.pack("<I", len(value)))
        for child in value:
            _pack_record_value(buffer, child)
        return
    raise TypeError(f"geometry record contains {type(value).__name__}")


_HASH_CHUNK_BYTES = 1 << 20


class _StreamingRecordDigest:
    __slots__ = ("_buffer", "_hasher", "count", "domain")

    def __init__(self, domain: str) -> None:
        self.domain = domain
        self.count = 0
        self._buffer = bytearray()
        self._hasher = hashlib.blake2b(
            digest_size=16,
            person=b"gr2scene-batch",
        )
        encoded_domain = domain.encode("ascii")
        self._hasher.update(struct.pack("<I", len(encoded_domain)))
        self._hasher.update(encoded_domain)

    def _flush(self) -> None:
        if not self._buffer:
            return
        view = memoryview(self._buffer)
        self._hasher.update(view)
        view.release()
        self._buffer.clear()

    def add(self, value: Any) -> None:
        self._buffer.extend(b"R")
        _pack_record_value(self._buffer, value)
        self.count += 1
        if len(self._buffer) >= _HASH_CHUNK_BYTES:
            self._flush()

    def finish(self) -> dict[str, Any]:
        self._flush()
        self._hasher.update(b"C")
        self._hasher.update(struct.pack("<Q", self.count))
        return {
            "encoding": "sequence-blake2b128-stream-v1",
            "domain": self.domain,
            "count": self.count,
            "digest": self._hasher.hexdigest(),
        }


def _new_record_digest(domain: str) -> _StreamingRecordDigest:
    return _StreamingRecordDigest(domain)


def _minimal_cyclic_rotation(values: list[Any]) -> list[Any]:
    """Return the lexicographically minimal cyclic rotation in O(n)."""
    count = len(values)
    if count < 2:
        return values
    doubled = values + values
    left, right, offset = 0, 1, 0
    while left < count and right < count and offset < count:
        lhs = doubled[left + offset]
        rhs = doubled[right + offset]
        if lhs == rhs:
            offset += 1
            continue
        if lhs > rhs:
            left = left + offset + 1
            if left == right:
                left += 1
        else:
            right = right + offset + 1
            if left == right:
                right += 1
        offset = 0
    start = min(left, right)
    return doubled[start : start + count]




def _flatten_attribute_value(value: Any, path: str) -> list[Any]:
    if isinstance(value, (bool, int, float)):
        return [value]
    try:
        children = list(value)
    except TypeError as exc:
        raise SceneSnapshotError(
            path, f"unsupported attribute value {type(value).__name__}"
        ) from exc
    flattened: list[Any] = []
    for index, child in enumerate(children):
        if isinstance(child, (bool, int, float)):
            flattened.append(child)
        else:
            flattened.extend(
                _flatten_attribute_value(child, f"{path}[{index}]")
            )
    return flattened


def _raw_attribute_value(
    attribute: Any, value_index: int, path: str
) -> tuple[int, float, tuple[int | float, ...]]:
    element = attribute.data[value_index]
    raw_value = _MISSING
    for member_name in ("vector", "color", "value"):
        if hasattr(element, member_name):
            raw_value = getattr(element, member_name)
            break
    if raw_value is _MISSING:
        raise SceneSnapshotError(
            path,
            f"unsupported {attribute.data_type} attribute storage",
        )
    values = _flatten_attribute_value(raw_value, path)
    if all(isinstance(value, (bool, int)) for value in values):
        return 0, 0.0, tuple(int(value) for value in values)
    quantum = (
        _GEOMETRY_QUANTUM
        if attribute.data_type
        in {"FLOAT_VECTOR", "FLOAT2", "QUATERNION", "FLOAT4X4"}
        else _SCALAR_QUANTUM
    )
    return 1, quantum, tuple(
        _finite_float(value, f"{path}[{index}]")
        for index, value in enumerate(values)
    )




def _looks_like_path_key(key: str) -> bool:
    lowered = key.lower()
    return lowered == "path" or lowered.endswith("_path") or "filepath" in lowered


def _stable_runtime_string(value: str, key: str = "") -> str:
    if key.lower().endswith("uuid"):
        return "<runtime-uuid>"
    if value.startswith("__GR2Baseline_Material_"):
        return "__GR2Baseline_Material_<runtime-uuid>"
    return value


def _json_property_value(
    value: Any,
    path: str,
    bpy: Any,
    *,
    key: str = "",
    depth: int = 0,
) -> Any:
    if depth > 32:
        raise SceneSnapshotError(path, "custom-property nesting exceeds 32 levels")
    if value is None or isinstance(value, (bool, int)):
        return value
    if isinstance(value, float):
        return _finite_float(value, path)
    if isinstance(value, str):
        stable_value = _stable_runtime_string(value, key)
        if stable_value != value:
            return stable_value
        if key == "source_id":
            return "<source-id>" if value else ""
        if _looks_like_path_key(key):
            return _PATH_PROPERTY_MARKER if value else ""
        stripped = value.strip()
        if stripped[:1] in {"{", "["}:
            try:
                parsed = json.loads(stripped)
            except (TypeError, ValueError):
                return value
            return _json_property_value(
                parsed, path, bpy, key=key, depth=depth + 1
            )
        return value
    if isinstance(value, bytes):
        return {"encoding": "hex", "value": value.hex()}
    if isinstance(value, bpy.types.ID):
        return {"id_type": value.bl_rna.identifier, "name": value.name}
    if isinstance(value, Mapping) or hasattr(value, "items"):
        try:
            items = list(value.items())
        except (AttributeError, TypeError) as exc:
            raise SceneSnapshotError(path, "property mapping cannot be enumerated") from exc
        return {
            str(child_key): _json_property_value(
                child_value,
                f"{path}.{child_key}",
                bpy,
                key=str(child_key),
                depth=depth + 1,
            )
            for child_key, child_value in sorted(items, key=lambda item: str(item[0]))
            if str(child_key) != "source_section_compression"
        }
    if hasattr(value, "to_list"):
        try:
            values = value.to_list()
        except (TypeError, ValueError) as exc:
            raise SceneSnapshotError(path, "property array cannot be enumerated") from exc
        return [
            _json_property_value(
                child,
                f"{path}[{index}]",
                bpy,
                key=key,
                depth=depth + 1,
            )
            for index, child in enumerate(values)
        ]
    if isinstance(value, Sequence) or (
        hasattr(value, "__iter__") and hasattr(value, "__len__")
    ):
        try:
            values = list(value)
        except (TypeError, ValueError) as exc:
            raise SceneSnapshotError(path, "property sequence cannot be enumerated") from exc
        return [
            _json_property_value(
                child,
                f"{path}[{index}]",
                bpy,
                key=key,
                depth=depth + 1,
            )
            for index, child in enumerate(values)
        ]
    raise SceneSnapshotError(
        path, f"unsupported custom-property type {type(value).__name__}"
    )


def _custom_properties(id_block: Any, path: str, bpy: Any) -> dict[str, Any]:
    if not _CAPTURE_CUSTOM_PROPERTIES:
        return {}
    properties: dict[str, Any] = {}
    for raw_key in sorted(id_block.keys(), key=str):
        key = str(raw_key)
        if key in {
            "_RNA_UI",
            "gr2_metadata_json",
            "gr2_original_filename",
            "gr2_customization_mesh_state_fingerprint",
            "gr2_customization_action_fingerprint",
            "gr2_customization_armature_state_fingerprint",
            "gr2_customization_material_state_fingerprint",
            "gr2_customization_json",
        }:
            continue
        if not key.startswith("gr2_"):
            continue
        properties[key] = _json_property_value(
            id_block[raw_key], f"{path}.properties.{key}", bpy, key=key
        )
    return properties


def _snapshot_modifier(modifier: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": modifier.name,
        "type": modifier.type,
        "show_viewport": bool(modifier.show_viewport),
        "show_render": bool(modifier.show_render),
    }
    for attribute in (
        "vertex_group",
        "use_bone_envelopes",
        "use_deform_preserve_volume",
        "use_vertex_groups",
    ):
        if hasattr(modifier, attribute):
            record[attribute] = getattr(modifier, attribute)
    target = getattr(modifier, "object", None)
    if target is not None:
        record["object"] = target.name
    return record


def _snapshot_constraint(constraint: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": constraint.name,
        "type": constraint.type,
        "influence": float(constraint.influence),
        "mute": bool(constraint.mute),
    }
    target = getattr(constraint, "target", None)
    if target is not None:
        record["target"] = target.name
    if hasattr(constraint, "subtarget"):
        record["subtarget"] = constraint.subtarget
    return record


def _snapshot_mesh(mesh: Any, obj: Any, path: str, bpy: Any) -> dict[str, Any]:
    attributes = sorted(mesh.attributes, key=lambda item: item.name)
    uv_layers = list(mesh.uv_layers)
    ordered_groups = sorted(
        obj.vertex_groups,
        key=lambda group: (_stable_runtime_string(group.name), group.index),
    )
    group_rank = {
        int(group.index): rank for rank, group in enumerate(ordered_groups)
    }
    skin_group_names = [
        _stable_runtime_string(group.name) for group in ordered_groups
    ]
    color_attributes = sorted(mesh.color_attributes, key=lambda item: item.name)
    represented_names = {
        "position",
        *(layer.name for layer in uv_layers),
        *(attribute.name for attribute in color_attributes),
        "custom_normal",
    }
    corner_attributes = [
        attribute
        for attribute in attributes
        if (
            attribute.domain in {"POINT", "CORNER"}
            and attribute.name not in represented_names
            and not bool(getattr(attribute, "is_internal", False))
        )
    ]
    attribute_schemas = [
        {
            "name": attribute.name,
            "domain": attribute.domain,
            "data_type": attribute.data_type,
            "count": len(attribute.data),
            "is_internal": bool(getattr(attribute, "is_internal", False)),
        }
        for attribute in attributes
    ]
    uv_layer_schemas = [
        {
            "name": layer.name,
            "loop_count": len(layer.data),
            "active_render": bool(layer.active_render),
            "active_clone": bool(layer.active_clone),
        }
        for layer in uv_layers
    ]
    color_attribute_schemas = [
        {
            "name": attribute.name,
            "domain": attribute.domain,
            "data_type": attribute.data_type,
            "count": len(attribute.data),
        }
        for attribute in color_attributes
    ]

    corner_vectors = getattr(mesh, "corner_normals", ())
    triangle_record_digest = _new_record_digest(
        "rendered-triangle-corners-v1"
    )
    raw_triangles: list[Any] = []
    for polygon_index, polygon in enumerate(mesh.polygons):
        raw_corners: list[Any] = []
        for corner_index, (vertex_index, loop_index) in enumerate(
            zip(polygon.vertices, polygon.loop_indices)
        ):
            normal = (
                corner_vectors[loop_index].vector
                if loop_index < len(corner_vectors)
                else mesh.vertices[vertex_index].normal
            )
            corner_path = (
                f"{path}.triangles[{polygon_index}].corners[{corner_index}]"
            )
            raw_position = tuple(
                _finite_float(value, f"{corner_path}.position")
                for value in mesh.vertices[vertex_index].co
            )
            raw_normal = tuple(
                _finite_float(value, f"{corner_path}.normal")
                for value in normal
            )
            raw_uvs = tuple(
                tuple(
                    _finite_float(value, f"{corner_path}.uvs[{layer_index}]")
                    for value in layer.data[loop_index].uv
                )
                for layer_index, layer in enumerate(uv_layers)
            )
            raw_colors = tuple(
                tuple(
                    _finite_float(
                        value,
                        f"{corner_path}.colors[{attribute_index}]",
                    )
                    for value in attribute.data[
                        loop_index
                        if attribute.domain == "CORNER"
                        else vertex_index
                    ].color
                )
                for attribute_index, attribute in enumerate(color_attributes)
            )
            raw_extras = tuple(
                _raw_attribute_value(
                    attribute,
                    loop_index
                    if attribute.domain == "CORNER"
                    else vertex_index,
                    f"{corner_path}.attributes[{attribute_index}]",
                )
                for attribute_index, attribute in enumerate(corner_attributes)
            )
            raw_weights: list[tuple[int, float]] = []
            for assignment in mesh.vertices[vertex_index].groups:
                rank = group_rank.get(int(assignment.group))
                if rank is None:
                    raise SceneSnapshotError(
                        f"{corner_path}.weights",
                        "corner references an unknown vertex group",
                    )
                raw_weights.append(
                    (
                        rank,
                        _finite_float(
                            assignment.weight,
                            f"{corner_path}.weights[{rank}]",
                        ),
                    )
                )
            raw_weights.sort()
            raw_corners.append(
                (
                    raw_position,
                    raw_normal,
                    raw_uvs,
                    raw_colors,
                    raw_extras,
                    tuple(raw_weights),
                )
            )
        canonical_raw_corners = tuple(
            _minimal_cyclic_rotation(raw_corners)
        )
        raw_triangle = (
            int(polygon.material_index),
            False,  # Explicit corner normals already capture rendered smoothing.
            canonical_raw_corners,
        )
        raw_triangles.append(raw_triangle)
        triangle_record_digest.add(raw_triangle)

    shape_keys: list[dict[str, Any]] = []
    raw_shape_keys: list[Any] = []
    if mesh.shape_keys is not None:
        for key_index, key_block in enumerate(mesh.shape_keys.key_blocks):
            shape_record_digest = _new_record_digest(
                "shape-key-point-pairs-v1"
            )
            raw_shape_points: list[Any] = []
            for point_index, point in enumerate(key_block.data):
                raw_shape_point = (
                    tuple(
                        _finite_float(
                            value,
                            (
                                f"{path}.shape_keys[{key_index}]"
                                f".base_positions[{point_index}]"
                            ),
                        )
                        for value in mesh.vertices[point_index].co
                    ),
                    tuple(
                        _finite_float(
                            value,
                            (
                                f"{path}.shape_keys[{key_index}]"
                                f".positions[{point_index}]"
                            ),
                        )
                        for value in point.co
                    ),
                )
                raw_shape_points.append(raw_shape_point)
                shape_record_digest.add(raw_shape_point)
            shape_keys.append(
                {
                    "name": key_block.name,
                    "relative_key": (
                        key_block.relative_key.name if key_block.relative_key else ""
                    ),
                    "frame": _finite_float(
                        key_block.frame, f"{path}.shape_keys[{key_index}].frame"
                    ),
                    "vertex_count": len(key_block.data),
                }
            )
            raw_shape_keys.append(
                (
                    key_block.name,
                    key_block.relative_key.name if key_block.relative_key else "",
                    float(key_block.frame),
                    raw_shape_points,
                    shape_record_digest.finish(),
                )
            )

    return {
        "name": mesh.name,
        "vertex_count": len(mesh.vertices),
        "edge_count": len(mesh.edges),
        "loop_count": len(mesh.loops),
        "polygon_count": len(mesh.polygons),
        "materials": [
            _stable_runtime_string(material.name) if material else None
            for material in mesh.materials
        ],
        "uv_layers": uv_layer_schemas,
        "active_uv_index": int(mesh.uv_layers.active_index),
        "color_attributes": color_attribute_schemas,
        "active_color_name": getattr(
            mesh.color_attributes, "active_color_name", ""
        ),
        "default_color_name": getattr(
            mesh.color_attributes, "default_color_name", ""
        ),
        "attributes": attribute_schemas,
        "shape_keys": shape_keys,
        "skin_groups": skin_group_names,
        "_raw_geometry": {
            "extra_attribute_names": tuple(
                _stable_runtime_string(attribute.name)
                for attribute in corner_attributes
            ),
            "triangles": raw_triangles,
            "triangle_exact_gate": triangle_record_digest.finish(),
            "shape_keys": raw_shape_keys,
        },
        "properties": _custom_properties(mesh, path, bpy),
    }


def _snapshot_armature(armature: Any, path: str, bpy: Any) -> dict[str, Any]:
    bones: list[dict[str, Any]] = []
    for index, bone in enumerate(armature.bones):
        bone_path = f"{path}.bones[{index}]"
        bones.append(
            {
                "name": bone.name,
                "parent": bone.parent.name if bone.parent else None,
                "transform": {
                    "head_local": _vector(
                        bone.head_local, f"{bone_path}.transform.head_local"
                    ),
                    "tail_local": _vector(
                        bone.tail_local, f"{bone_path}.transform.tail_local"
                    ),
                    "matrix_local": _matrix(
                        bone.matrix_local, f"{bone_path}.transform.matrix_local"
                    ),
                },
                "use_deform": bool(bone.use_deform),
                "inherit_scale": bone.inherit_scale,
                "properties": _custom_properties(bone, bone_path, bpy),
            }
        )
    return {
        "name": armature.name,
        "bones": bones,
        "properties": _custom_properties(armature, path, bpy),
    }


def _snapshot_vertex_groups(obj: Any, path: str) -> list[dict[str, Any]]:
    groups = sorted(obj.vertex_groups, key=lambda group: group.index)
    assigned_counts = {int(group.index): 0 for group in groups}
    if obj.type == "MESH":
        for vertex in obj.data.vertices:
            for assignment in vertex.groups:
                group_index = int(assignment.group)
                if group_index not in assigned_counts:
                    raise SceneSnapshotError(
                        f"{path}[{group_index}]",
                        "vertex references an unknown vertex group",
                    )
                _finite_float(
                    assignment.weight,
                    f"{path}[{group_index}].weights[{vertex.index}]",
                )
                assigned_counts[group_index] += 1
    return [
        {
            "index": int(group.index),
            "name": group.name,
            "lock_weight": bool(group.lock_weight),
            "assigned_vertex_count": assigned_counts[int(group.index)],
        }
        for group in groups
    ]


def _snapshot_object(obj: Any, path: str, bpy: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": obj.name,
        "type": obj.type,
        "data_name": obj.data.name if obj.data else None,
        "parent": obj.parent.name if obj.parent else None,
        "parent_type": obj.parent_type,
        "parent_bone": obj.parent_bone,
        "transform": {
            "matrix_local": _matrix(
                obj.matrix_local, f"{path}.transform.matrix_local"
            ),
            "matrix_world": _matrix(
                obj.matrix_world, f"{path}.transform.matrix_world"
            ),
        },
        "rotation_mode": obj.rotation_mode,
        "hide_viewport": bool(obj.hide_viewport),
        "hide_render": bool(obj.hide_render),
        "modifiers": [_snapshot_modifier(modifier) for modifier in obj.modifiers],
        "constraints": [
            _snapshot_constraint(constraint) for constraint in obj.constraints
        ],
        "vertex_groups": _snapshot_vertex_groups(
            obj, f"{path}.vertex_groups"
        ),
        "properties": _custom_properties(obj, path, bpy),
    }
    if obj.type == "MESH":
        record["mesh"] = _snapshot_mesh(
            obj.data, obj, f"{path}.mesh", bpy
        )
    elif obj.type == "ARMATURE":
        record["armature"] = _snapshot_armature(
            obj.data, f"{path}.armature", bpy
        )
    return record


def _snapshot_socket_default(socket: Any, path: str, bpy: Any) -> Any:
    if not hasattr(socket, "default_value"):
        return _MISSING
    return _json_property_value(socket.default_value, path, bpy)


def _snapshot_material(material: Any, path: str, bpy: Any) -> dict[str, Any]:
    record: dict[str, Any] = {
        "name": _stable_runtime_string(material.name),
        "use_nodes": bool(material.use_nodes),
        "diffuse_color": _vector(material.diffuse_color, f"{path}.diffuse_color"),
        "metallic": _finite_float(material.metallic, f"{path}.metallic"),
        "roughness": _finite_float(material.roughness, f"{path}.roughness"),
        "two_sided": not bool(
            getattr(material, "use_backface_culling", False)
        ),
        "properties": _custom_properties(material, path, bpy),
        "nodes": [],
        "links": [],
    }
    for attribute in ("surface_render_method", "use_transparency_overlap"):
        if hasattr(material, attribute):
            record[attribute] = getattr(material, attribute)
    if not material.use_nodes or material.node_tree is None:
        return record

    nodes: list[dict[str, Any]] = []
    for node_index, node in enumerate(sorted(material.node_tree.nodes, key=lambda item: item.name)):
        node_path = f"{path}.nodes[{node_index}]"
        inputs: list[dict[str, Any]] = []
        for input_index, socket in enumerate(node.inputs):
            input_record: dict[str, Any] = {
                "name": socket.name,
                "identifier": socket.identifier,
                "linked": bool(socket.is_linked),
            }
            if not socket.is_linked:
                default = _snapshot_socket_default(
                    socket, f"{node_path}.inputs[{input_index}].default", bpy
                )
                if default is not _MISSING:
                    input_record["default"] = default
            inputs.append(input_record)
        node_record: dict[str, Any] = {
            "name": node.name,
            "type": node.bl_idname,
            "label": node.label,
            "mute": bool(node.mute),
            "inputs": inputs,
        }
        image = getattr(node, "image", None)
        if image is not None:
            node_record["image"] = image.name
        nodes.append(node_record)
    record["nodes"] = nodes
    record["links"] = sorted(
        (
            {
                "from_node": link.from_node.name,
                "from_socket": link.from_socket.identifier,
                "to_node": link.to_node.name,
                "to_socket": link.to_socket.identifier,
            }
            for link in material.node_tree.links
        ),
        key=lambda item: (
            item["from_node"],
            item["from_socket"],
            item["to_node"],
            item["to_socket"],
        ),
    )
    return record


def _snapshot_image(image: Any, path: str, bpy: Any) -> dict[str, Any]:
    raw_filepath = bpy.path.abspath(image.filepath) if image.filepath else ""
    return {
        "name": image.name,
        "source": image.source,
        "size": [int(value) for value in image.size],
        "channels": int(image.channels),
        "alpha_mode": image.alpha_mode,
        "file_format": image.file_format,
        "colorspace": image.colorspace_settings.name,
        "filepath_basename": os.path.basename(raw_filepath).replace("\\", "/"),
        "texture_view_source": _stable_runtime_string(
            image.get("gr2_texture_view_source", "")
        ),
        "source_texture_imported_name": _stable_runtime_string(
            image.get("gr2_source_texture_imported_name", "")
        ),
        "packed": image.packed_file is not None,
        "properties": _custom_properties(image, path, bpy),
    }


def _snapshot_fcurve(fcurve: Any, path: str) -> dict[str, Any]:
    points: list[dict[str, Any]] = []
    for point_index, point in enumerate(fcurve.keyframe_points):
        point_path = f"{path}.points[{point_index}]"
        points.append(
            {
                "co": _vector(point.co, f"{point_path}.co"),
                "handle_left": _vector(
                    point.handle_left, f"{point_path}.handle_left"
                ),
                "handle_right": _vector(
                    point.handle_right, f"{point_path}.handle_right"
                ),
                "handle_left_type": point.handle_left_type,
                "handle_right_type": point.handle_right_type,
                "interpolation": point.interpolation,
                "easing": point.easing,
                "type": point.type,
            }
        )
    return {
        "data_path": fcurve.data_path,
        "array_index": int(fcurve.array_index),
        "extrapolation": fcurve.extrapolation,
        "group": fcurve.group.name if fcurve.group else None,
        "points": points,
        "modifiers": [modifier.type for modifier in fcurve.modifiers],
    }


def _layered_action_curves(action: Any) -> list[dict[str, Any]]:
    records: list[dict[str, Any]] = []
    layers = list(getattr(action, "layers", ()))
    slots = list(getattr(action, "slots", ()))
    for layer_index, layer in enumerate(layers):
        for strip_index, strip in enumerate(layer.strips):
            if not hasattr(strip, "channelbag"):
                continue
            for slot_index, slot in enumerate(slots):
                channelbag = strip.channelbag(slot, ensure=False)
                if channelbag is None:
                    continue
                for fcurve_index, fcurve in enumerate(channelbag.fcurves):
                    records.append(
                        {
                            "layer_index": layer_index,
                            "layer_name": layer.name,
                            "strip_index": strip_index,
                            "slot_index": slot_index,
                            "slot_identifier": slot.identifier,
                            "slot_name_display": slot.name_display,
                            "slot_id_type": slot.target_id_type,
                            "fcurve": _snapshot_fcurve(
                                fcurve,
                                (
                                    f"actions[{action.name!r}].layers[{layer_index}]"
                                    f".strips[{strip_index}].slots[{slot_index}]"
                                    f".fcurves[{fcurve_index}]"
                                ),
                            ),
                        }
                    )
    return records


def _snapshot_action(action: Any, path: str, bpy: Any) -> dict[str, Any]:
    layered = _layered_action_curves(action)
    curves: list[dict[str, Any]]
    if layered:
        curves = layered
    else:
        legacy = list(getattr(action, "fcurves", ()))
        curves = [
            {
                "fcurve": _snapshot_fcurve(
                    fcurve, f"{path}.fcurves[{index}]"
                )
            }
            for index, fcurve in enumerate(legacy)
        ]
    return {
        "name": action.name,
        "frame_range": _vector(action.frame_range, f"{path}.frame_range"),
        "use_frame_range": bool(action.use_frame_range),
        "frame_start": _finite_float(action.frame_start, f"{path}.frame_start"),
        "frame_end": _finite_float(action.frame_end, f"{path}.frame_end"),
        "curves": curves,
        "properties": _custom_properties(action, path, bpy),
    }


def _snapshot_scene_impl(bpy: Any) -> dict[str, Any]:
    """Create a deterministic, pointer-free Blender datablock/association snapshot."""
    scene = bpy.context.scene
    objects = sorted(bpy.data.objects, key=lambda item: (item.type, item.name))
    materials = sorted(bpy.data.materials, key=lambda item: item.name)
    images = sorted(bpy.data.images, key=lambda item: item.name)
    actions = sorted(bpy.data.actions, key=lambda item: item.name)

    parent_by_collection: dict[str, str | None] = {
        collection.name: None for collection in bpy.data.collections
    }
    for parent in bpy.data.collections:
        for child in parent.children:
            parent_by_collection[child.name] = parent.name
    collections: list[dict[str, Any]] = []
    for collection in sorted(bpy.data.collections, key=lambda item: item.name):
        properties = _custom_properties(
            collection, f"collections[{collection.name!r}]", bpy
        )
        display_name = (
            "<asset-collection>"
            if properties.get("gr2_source_path") == _PATH_PROPERTY_MARKER
            else collection.name
        )
        collections.append(
            {
                "name": display_name,
                "parent": parent_by_collection.get(collection.name),
                "objects": sorted(obj.name for obj in collection.objects),
                "children": sorted(child.name for child in collection.children),
                "properties": properties,
            }
        )

    return {
        "scene": {
            "name": scene.name,
            "frame_start": int(scene.frame_start),
            "frame_end": int(scene.frame_end),
            "fps": int(scene.render.fps),
            "fps_base": _finite_float(scene.render.fps_base, "scene.fps_base"),
            "unit_system": scene.unit_settings.system,
            "unit_scale": _finite_float(
                scene.unit_settings.scale_length, "scene.unit_scale"
            ),
            "view_transform": scene.view_settings.view_transform,
            "look": scene.view_settings.look,
            "properties": _custom_properties(scene, "scene", bpy),
        },
        "collections": collections,
        "objects": [
            _snapshot_object(obj, f"objects[{index}]", bpy)
            for index, obj in enumerate(objects)
        ],
        "materials": [
            _snapshot_material(material, f"materials[{index}]", bpy)
            for index, material in enumerate(materials)
        ],
        "images": [
            _snapshot_image(image, f"images[{index}]", bpy)
            for index, image in enumerate(images)
        ],
        "actions": [
            _snapshot_action(action, f"actions[{index}]", bpy)
            for index, action in enumerate(actions)
        ],
    }


def snapshot_scene(
    bpy: Any,
    *,
    include_custom_properties: bool = True,
) -> SceneSnapshot:
    """Create a deterministic scene snapshot with raw geometry kept sidecar-only."""
    global _CAPTURE_CUSTOM_PROPERTIES
    previous = _CAPTURE_CUSTOM_PROPERTIES
    _CAPTURE_CUSTOM_PROPERTIES = bool(include_custom_properties)
    try:
        snapshot = SceneSnapshot(_snapshot_scene_impl(bpy))
        sidecars: dict[tuple[str, str], dict[str, Any]] = {}
        for obj in snapshot.get("objects", []):
            mesh = obj.get("mesh") if isinstance(obj, dict) else None
            if not isinstance(mesh, dict):
                continue
            raw_geometry = mesh.pop("_raw_geometry", None)
            if isinstance(raw_geometry, dict):
                sidecars[(str(obj.get("type", "")), str(obj.get("name", "")))] = (
                    raw_geometry
                )
        snapshot.geometry_sidecars = sidecars
        return snapshot
    finally:
        _CAPTURE_CUSTOM_PROPERTIES = previous


def _scene_summary(snapshot: Mapping[str, Any]) -> dict[str, Any]:
    objects = snapshot.get("objects", [])
    model_indices: set[int] = set()
    for record in objects:
        properties = record.get("properties", {})
        value = properties.get("gr2_model_index")
        if isinstance(value, int) and not isinstance(value, bool):
            model_indices.add(value)
    for collection in snapshot.get("collections", []):
        value = collection.get("properties", {}).get("gr2_model_index")
        if isinstance(value, int) and not isinstance(value, bool):
            model_indices.add(value)
    return {
        "object_count": len(objects),
        "mesh_object_count": sum(record.get("type") == "MESH" for record in objects),
        "armature_object_count": sum(
            record.get("type") == "ARMATURE" for record in objects
        ),
        "material_count": len(snapshot.get("materials", [])),
        "image_count": len(snapshot.get("images", [])),
        "action_count": len(snapshot.get("actions", [])),
        "model_indices": sorted(model_indices),
    }


_MAX_GEOMETRY_FAILURES = 64
_MAX_RECORDED_DIFFERENCES = 64


def _tolerance_close(expected: float, actual: float, absolute: float) -> bool:
    limit = max(
        absolute,
        SEMANTIC_TOLERANCES["relative"]
        * max(abs(expected), abs(actual)),
    )
    return abs(expected - actual) <= limit


def _float_sequence_close(
    expected: Sequence[float],
    actual: Sequence[float],
    absolute: float,
) -> bool:
    return len(expected) == len(actual) and all(
        _tolerance_close(float(lhs), float(rhs), absolute)
        for lhs, rhs in zip(expected, actual)
    )


def _corner_close(
    expected: Any,
    actual: Any,
    ignored_actual_extra_indices: frozenset[int] = frozenset(),
) -> bool:
    if len(expected) != len(actual):
        return False
    if not _float_sequence_close(expected[0], actual[0], _GEOMETRY_QUANTUM):
        return False
    if not _float_sequence_close(expected[1], actual[1], _GEOMETRY_QUANTUM):
        return False
    for expected_layers, actual_layers, tolerance in (
        (expected[2], actual[2], _GEOMETRY_QUANTUM),
        (expected[3], actual[3], _SCALAR_QUANTUM),
    ):
        if len(expected_layers) != len(actual_layers):
            return False
        if any(
            not _float_sequence_close(lhs, rhs, tolerance)
            for lhs, rhs in zip(expected_layers, actual_layers)
        ):
            return False
    actual_extras = (
        tuple(
            value
            for index, value in enumerate(actual[4])
            if index not in ignored_actual_extra_indices
        )
        if ignored_actual_extra_indices
        else actual[4]
    )
    if len(expected[4]) != len(actual_extras):
        return False
    for lhs, rhs in zip(expected[4], actual_extras):
        if lhs[0] != rhs[0] or len(lhs[2]) != len(rhs[2]):
            return False
        if lhs[0] == 0:
            if lhs[2] != rhs[2]:
                return False
        elif not _float_sequence_close(lhs[2], rhs[2], max(lhs[1], rhs[1])):
            return False
    if len(expected[5]) != len(actual[5]):
        return False
    return all(
        lhs[0] == rhs[0]
        and _tolerance_close(lhs[1], rhs[1], _SCALAR_QUANTUM)
        for lhs, rhs in zip(expected[5], actual[5])
    )


def _triangle_close(
    expected: Any,
    actual: Any,
    ignored_actual_extra_indices: frozenset[int] = frozenset(),
) -> bool:
    if expected[:2] != actual[:2] or len(expected[2]) != len(actual[2]):
        return False
    corners = actual[2]
    for offset in range(len(corners)):
        if all(
            _corner_close(
                lhs,
                corners[(index + offset) % len(corners)],
                ignored_actual_extra_indices,
            )
            for index, lhs in enumerate(expected[2])
        ):
            return True
    return not expected[2] and not corners


def _triangle_cell(
    triangle: Any, cell_size: float = _GEOMETRY_QUANTUM
) -> tuple[int, int, int]:
    corners = triangle[2]
    if not corners:
        return (0, 0, 0)
    return tuple(
        math.floor(
            sum(float(corner[0][axis]) for corner in corners)
            / len(corners)
            / cell_size
        )
        for axis in range(3)
    )


def _triangle_summary(triangle: Any) -> dict[str, Any]:
    return {
        "material_index": triangle[0],
        "use_smooth": triangle[1],
        "corner_count": len(triangle[2]),
        "centroid": [
            (
                sum(float(corner[0][axis]) for corner in triangle[2])
                / len(triangle[2])
                if triangle[2]
                else 0.0
            )
            for axis in range(3)
        ],
    }


def _match_triangle_multiset(
    expected: Sequence[Any],
    actual: Sequence[Any],
    path: str,
    ignored_actual_extra_indices: frozenset[int] = frozenset(),
) -> tuple[list[dict[str, Any]], int]:
    maximum = max(
        (
            abs(float(value))
            for triangles in (expected, actual)
            for triangle in triangles
            for corner in triangle[2]
            for value in corner[0]
        ),
        default=0.0,
    )
    cell_size = max(
        _GEOMETRY_QUANTUM,
        SEMANTIC_TOLERANCES["relative"] * maximum,
    )
    buckets: dict[tuple[Any, ...], list[tuple[int, Any]]] = {}
    for index, triangle in enumerate(actual):
        key = (
            triangle[0],
            triangle[1],
            len(triangle[2]),
            *_triangle_cell(triangle, cell_size),
        )
        buckets.setdefault(key, []).append((index, triangle))
    differences: list[dict[str, Any]] = []
    mismatch_count = 0
    for expected_index, triangle in enumerate(expected):
        cell = _triangle_cell(triangle, cell_size)
        matched = False
        for x_offset in (-1, 0, 1):
            for y_offset in (-1, 0, 1):
                for z_offset in (-1, 0, 1):
                    key = (
                        triangle[0],
                        triangle[1],
                        len(triangle[2]),
                        cell[0] + x_offset,
                        cell[1] + y_offset,
                        cell[2] + z_offset,
                    )
                    candidates = buckets.get(key)
                    if not candidates:
                        continue
                    for candidate_index, (_, candidate) in enumerate(candidates):
                        if _triangle_close(
                            triangle,
                            candidate,
                            ignored_actual_extra_indices,
                        ):
                            candidates.pop(candidate_index)
                            matched = True
                            break
                    if matched:
                        break
                if matched:
                    break
            if matched:
                break
        if not matched:
            mismatch_count += 1
            if len(differences) < _MAX_GEOMETRY_FAILURES:
                differences.append(
                    {
                        "path": f"{path}.expected[{expected_index}]",
                        "expected": _triangle_summary(triangle),
                        "actual": None,
                    }
                )
    for candidates in buckets.values():
        for actual_index, triangle in candidates:
            mismatch_count += 1
            if len(differences) < _MAX_GEOMETRY_FAILURES:
                differences.append(
                    {
                        "path": f"{path}.actual[{actual_index}]",
                        "expected": None,
                        "actual": _triangle_summary(triangle),
                    }
                )
    return differences, mismatch_count


def _point_pair_cell(
    pair: Any, cell_size: float = _GEOMETRY_QUANTUM
) -> tuple[int, int, int]:
    return tuple(math.floor(float(value) / cell_size) for value in pair[0])


def _match_point_pairs(
    expected: Sequence[Any],
    actual: Sequence[Any],
    path: str,
) -> tuple[list[dict[str, Any]], int]:
    maximum = max(
        (
            abs(float(value))
            for pairs in (expected, actual)
            for pair in pairs
            for value in pair[0]
        ),
        default=0.0,
    )
    cell_size = max(
        _GEOMETRY_QUANTUM,
        SEMANTIC_TOLERANCES["relative"] * maximum,
    )
    buckets: dict[tuple[int, int, int], list[tuple[int, Any]]] = {}
    for index, pair in enumerate(actual):
        buckets.setdefault(_point_pair_cell(pair, cell_size), []).append(
            (index, pair)
        )
    differences: list[dict[str, Any]] = []
    mismatch_count = 0
    for expected_index, pair in enumerate(expected):
        cell = _point_pair_cell(pair, cell_size)
        matched = False
        for x_offset in (-1, 0, 1):
            for y_offset in (-1, 0, 1):
                for z_offset in (-1, 0, 1):
                    candidates = buckets.get(
                        (
                            cell[0] + x_offset,
                            cell[1] + y_offset,
                            cell[2] + z_offset,
                        )
                    )
                    if not candidates:
                        continue
                    for candidate_index, (_, candidate) in enumerate(candidates):
                        if _float_sequence_close(
                            pair[0], candidate[0], _GEOMETRY_QUANTUM
                        ) and _float_sequence_close(
                            pair[1], candidate[1], _GEOMETRY_QUANTUM
                        ):
                            candidates.pop(candidate_index)
                            matched = True
                            break
                    if matched:
                        break
                if matched:
                    break
            if matched:
                break
        if not matched:
            mismatch_count += 1
            if len(differences) < _MAX_GEOMETRY_FAILURES:
                differences.append(
                    {
                        "path": f"{path}.expected[{expected_index}]",
                        "expected": {"base_position": list(pair[0])},
                        "actual": None,
                    }
                )
    for candidates in buckets.values():
        for actual_index, pair in candidates:
            mismatch_count += 1
            if len(differences) < _MAX_GEOMETRY_FAILURES:
                differences.append(
                    {
                        "path": f"{path}.actual[{actual_index}]",
                        "expected": None,
                        "actual": {"base_position": list(pair[0])},
                    }
                )
    return differences, mismatch_count




def _transform_position_world(
    matrix: Sequence[Sequence[float]],
    position: Sequence[float],
    path: str,
) -> tuple[float, float, float]:
    x, y, z = float(position[0]), float(position[1]), float(position[2])
    world_x = (
        float(matrix[0][0]) * x
        + float(matrix[0][1]) * y
        + float(matrix[0][2]) * z
        + float(matrix[0][3])
    )
    world_y = (
        float(matrix[1][0]) * x
        + float(matrix[1][1]) * y
        + float(matrix[1][2]) * z
        + float(matrix[1][3])
    )
    world_z = (
        float(matrix[2][0]) * x
        + float(matrix[2][1]) * y
        + float(matrix[2][2]) * z
        + float(matrix[2][3])
    )
    w = (
        float(matrix[3][0]) * x
        + float(matrix[3][1]) * y
        + float(matrix[3][2]) * z
        + float(matrix[3][3])
    )
    if not math.isfinite(w) or abs(w) <= 1.0e-15:
        raise SceneSnapshotError(
            path,
            "world position has an invalid homogeneous divisor",
        )
    inverse_w = 1.0 / w
    result = (
        world_x * inverse_w,
        world_y * inverse_w,
        world_z * inverse_w,
    )
    if not all(math.isfinite(value) for value in result):
        raise SceneSnapshotError(path, "world position is non-finite")
    return result


def _world_normal_matrix(
    matrix: Sequence[Sequence[float]],
    path: str,
) -> tuple[tuple[float, float, float], ...]:
    a, b, c = (float(matrix[0][index]) for index in range(3))
    d, e, f = (float(matrix[1][index]) for index in range(3))
    g, h, i = (float(matrix[2][index]) for index in range(3))
    cofactors = (
        (e * i - f * h, f * g - d * i, d * h - e * g),
        (c * h - b * i, a * i - c * g, b * g - a * h),
        (b * f - c * e, c * d - a * f, a * e - b * d),
    )
    determinant = a * cofactors[0][0] + b * cofactors[0][1] + c * cofactors[0][2]
    if not math.isfinite(determinant) or abs(determinant) <= 1.0e-15:
        raise SceneSnapshotError(path, "mesh world transform has a singular 3x3 basis")
    return tuple(
        tuple(value / determinant for value in row)
        for row in cofactors
    )


def _normalized_matrix_direction(
    matrix: Sequence[Sequence[float]],
    direction: Sequence[float],
    path: str,
) -> tuple[float, float, float]:
    x, y, z = float(direction[0]), float(direction[1]), float(direction[2])
    world_x = (
        float(matrix[0][0]) * x
        + float(matrix[0][1]) * y
        + float(matrix[0][2]) * z
    )
    world_y = (
        float(matrix[1][0]) * x
        + float(matrix[1][1]) * y
        + float(matrix[1][2]) * z
    )
    world_z = (
        float(matrix[2][0]) * x
        + float(matrix[2][1]) * y
        + float(matrix[2][2]) * z
    )
    length_squared = (
        world_x * world_x
        + world_y * world_y
        + world_z * world_z
    )
    if not math.isfinite(length_squared) or length_squared <= 1.0e-30:
        raise SceneSnapshotError(path, "world direction is zero or non-finite")
    inverse_length = 1.0 / math.sqrt(length_squared)
    return (
        world_x * inverse_length,
        world_y * inverse_length,
        world_z * inverse_length,
    )


_WORLD_PROJECTION_INVARIANTS_CHECKED = False


def _check_world_projection_invariants() -> None:
    global _WORLD_PROJECTION_INVARIANTS_CHECKED
    if _WORLD_PROJECTION_INVARIANTS_CHECKED:
        return
    matrix = (
        (0.0, -1.0, 0.0, 2.0),
        (1.0, 0.0, 0.0, 3.0),
        (0.0, 0.0, 1.0, 4.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    position = _transform_position_world(matrix, (1.0, 0.0, 0.0), "invariant.position")
    normal_matrix = _world_normal_matrix(matrix, "invariant.normal_matrix")
    normal = _normalized_matrix_direction(
        normal_matrix,
        (1.0, 0.0, 0.0),
        "invariant.normal",
    )
    if not _float_sequence_close(position, (2.0, 4.0, 4.0), 1.0e-12):
        raise RunnerError("world position projection invariant failed")
    if not _float_sequence_close(normal, (0.0, 1.0, 0.0), 1.0e-12):
        raise RunnerError("world normal projection invariant failed")
    scale_matrix = (
        (2.0, 0.0, 0.0, 0.0),
        (0.0, 3.0, 0.0, 0.0),
        (0.0, 0.0, 4.0, 0.0),
        (0.0, 0.0, 0.0, 1.0),
    )
    scaled_normal = _normalized_matrix_direction(
        _world_normal_matrix(scale_matrix, "invariant.scale_normal_matrix"),
        (1.0, 1.0, 0.0),
        "invariant.scale_normal",
    )
    expected_scaled_normal = (
        3.0 / math.sqrt(13.0),
        2.0 / math.sqrt(13.0),
        0.0,
    )
    if not _float_sequence_close(
        scaled_normal,
        expected_scaled_normal,
        1.0e-12,
    ):
        raise RunnerError("inverse-transpose normal projection invariant failed")
    _WORLD_PROJECTION_INVARIANTS_CHECKED = True


def _project_interchange_geometry_to_world(snapshot: SceneSnapshot) -> None:
    """Rewrite source-format mesh sidecars in place to rendered world space."""
    _check_world_projection_invariants()
    image_identities = {
        str(image.get("name", "")): _normalized_image_identity(
            image.get("filepath_basename") or image.get("name", "")
        )
        for image in snapshot.get("images", [])
        if isinstance(image, dict)
    }
    _materials, material_aliases = _projected_materials_and_aliases(
        snapshot,
        image_identities,
    )
    objects = {
        (str(record.get("type", "")), str(record.get("name", ""))): record
        for record in snapshot.get("objects", [])
        if isinstance(record, dict)
    }
    for object_key, raw_geometry in snapshot.geometry_sidecars.items():
        record = objects.get(object_key)
        if record is None:
            raise SceneSnapshotError(
                f"objects[{object_key[0]}:{object_key[1]}]",
                "mesh sidecar has no matching object record",
            )
        mesh_record = record.get("mesh")
        if not isinstance(mesh_record, dict):
            raise SceneSnapshotError(
                f"objects[{object_key[0]}:{object_key[1]}].mesh",
                "mesh sidecar has no matching mesh record",
            )
        canonical_slots, material_index_by_source = _canonical_material_slots(
            mesh_record.get("materials", []),
            material_aliases,
        )
        mesh_record["materials"] = canonical_slots
        matrix = record.get("transform", {}).get("matrix_world")
        if not isinstance(matrix, list) or len(matrix) != 4:
            raise SceneSnapshotError(
                f"objects[{object_key[0]}:{object_key[1]}].transform.matrix_world",
                "mesh object has no 4x4 world matrix",
            )
        object_path = f"objects[{object_key[0]}:{object_key[1]}].mesh"
        normal_matrix = _world_normal_matrix(
            matrix,
            f"{object_path}.world_normal_matrix",
        )
        attribute_names = tuple(raw_geometry.get("extra_attribute_names", ()))
        triangles = raw_geometry.get("triangles", [])
        triangle_digest = _new_record_digest("world-rendered-triangle-corners-v1")
        for triangle_index, triangle in enumerate(triangles):
            corners: list[Any] = []
            for corner_index, corner in enumerate(triangle[2]):
                corner_path = (
                    f"{object_path}.triangles[{triangle_index}]"
                    f".corners[{corner_index}]"
                )
                extras = list(corner[4])
                for attribute_index, attribute_name in enumerate(attribute_names):
                    if str(attribute_name).casefold() not in _INTERCHANGE_DERIVED_FRAME_CHANNELS:
                        continue
                    kind, quantum, values = extras[attribute_index]
                    if kind != 1 or len(values) < 3:
                        raise SceneSnapshotError(
                            f"{corner_path}.attributes[{attribute_index}]",
                            "tangent-frame channel must contain at least three floats",
                        )
                    direction = _normalized_matrix_direction(
                        matrix,
                        values[:3],
                        f"{corner_path}.attributes[{attribute_index}]",
                    )
                    extras[attribute_index] = (
                        kind,
                        quantum,
                        (*direction, *values[3:]),
                    )
                corners.append(
                    (
                        _transform_position_world(
                            matrix,
                            corner[0],
                            f"{corner_path}.position",
                        ),
                        _normalized_matrix_direction(
                            normal_matrix,
                            corner[1],
                            f"{corner_path}.normal",
                        ),
                        corner[2],
                        corner[3],
                        tuple(extras),
                        corner[5],
                    )
                )
            world_triangle = (
                material_index_by_source.get(
                    int(triangle[0]),
                    int(triangle[0]),
                ),
                False,
                tuple(_minimal_cyclic_rotation(corners)),
            )
            triangles[triangle_index] = world_triangle
            triangle_digest.add(world_triangle)
        raw_geometry["triangle_exact_gate"] = triangle_digest.finish()

        shape_keys = raw_geometry.get("shape_keys", [])
        for shape_index, shape in enumerate(shape_keys):
            points = shape[3]
            shape_digest = _new_record_digest("world-shape-key-point-pairs-v1")
            for point_index, point_pair in enumerate(points):
                world_pair = (
                    _transform_position_world(
                        matrix,
                        point_pair[0],
                        f"{object_path}.shape_keys[{shape_index}].base[{point_index}]",
                    ),
                    _transform_position_world(
                        matrix,
                        point_pair[1],
                        f"{object_path}.shape_keys[{shape_index}].value[{point_index}]",
                    ),
                )
                points[point_index] = world_pair
                shape_digest.add(world_pair)
            shape_keys[shape_index] = (
                shape[0],
                shape[1],
                shape[2],
                points,
                shape_digest.finish(),
            )


_INTERCHANGE_DERIVED_FRAME_CHANNELS = frozenset(
    {
        "gr2_normal",
        "gr2_tangent",
        "gr2_binormal",
        "gr2_blender_normal_baseline",
    }
)




def _align_interchange_derived_frame_channels(
    source: SceneSnapshot,
    reimported: SceneSnapshot,
) -> None:
    """Ignore exporter-derived frame channels only when source lacked them."""
    shared = set(source.geometry_sidecars).intersection(
        reimported.geometry_sidecars
    )
    for key in shared:
        source_raw = source.geometry_sidecars[key]
        reimported_raw = reimported.geometry_sidecars[key]
        source_names = tuple(source_raw.get("extra_attribute_names", ()))
        reimported_names = tuple(
            reimported_raw.get("extra_attribute_names", ())
        )
        source_name_set = {str(name).casefold() for name in source_names}
        removed = frozenset(
            index
            for index, name in enumerate(reimported_names)
            if (
                str(name).casefold() in _INTERCHANGE_DERIVED_FRAME_CHANNELS
                and str(name).casefold() not in source_name_set
            )
        )
        if not removed:
            continue
        normal_index = next(
            (
                index
                for index in removed
                if str(reimported_names[index]).casefold() == "gr2_normal"
            ),
            None,
        )
        if normal_index is not None:
            aligned_triangles = []
            for triangle in reimported_raw.get("triangles", ()):
                aligned_corners = []
                for corner in triangle[2]:
                    extras = corner[4]
                    normal_extra = (
                        extras[normal_index]
                        if normal_index < len(extras)
                        else None
                    )
                    if (
                        normal_extra is not None
                        and normal_extra[0] == 1
                        and len(normal_extra[2]) >= 3
                    ):
                        aligned_corners.append(
                            (
                                corner[0],
                                tuple(normal_extra[2][:3]),
                                corner[2],
                                corner[3],
                                corner[4],
                                corner[5],
                            )
                        )
                    else:
                        aligned_corners.append(corner)
                aligned_triangles.append(
                    (triangle[0], triangle[1], tuple(aligned_corners))
                )
            reimported_raw["triangles"] = aligned_triangles
        reimported_raw["extra_attribute_names"] = tuple(
            name
            for index, name in enumerate(reimported_names)
            if index not in removed
        )
        reimported_raw["ignored_extra_attribute_indices"] = removed
        reimported_raw["triangle_exact_gate"] = {
            "encoding": "forced-tolerance-fallback-after-channel-alignment",
            "count": len(reimported_raw.get("triangles", ())),
        }


def _compare_scene_geometry(
    expected: SceneSnapshot,
    actual: SceneSnapshot,
) -> list[dict[str, Any]]:
    differences: list[dict[str, Any]] = []
    expected_sidecars = expected.geometry_sidecars
    actual_sidecars = actual.geometry_sidecars
    for key in sorted(set(expected_sidecars).intersection(actual_sidecars)):
        expected_raw = expected_sidecars[key]
        actual_raw = actual_sidecars[key]
        object_path = f"objects[{key[0]}:{key[1]}].mesh"
        expected_attribute_names = tuple(
            expected_raw.get("extra_attribute_names", ())
        )
        actual_attribute_names = tuple(
            actual_raw.get("extra_attribute_names", ())
        )
        if expected_attribute_names != actual_attribute_names:
            differences.append(
                {
                    "path": f"{object_path}.extra_attribute_names",
                    "expected": list(expected_attribute_names),
                    "actual": list(actual_attribute_names),
                }
            )
        ignored_actual_extra_indices = frozenset(
            actual_raw.get("ignored_extra_attribute_indices", ())
        )
        if (
            expected_raw.get("triangle_exact_gate")
            != actual_raw.get("triangle_exact_gate")
        ):
            found, mismatch_count = _match_triangle_multiset(
                expected_raw.get("triangles", ()),
                actual_raw.get("triangles", ()),
                f"{object_path}.triangles",
                ignored_actual_extra_indices,
            )
            differences.extend(found)
            if mismatch_count > len(found):
                differences.append(
                    {
                        "path": f"{object_path}.triangles.mismatch_count",
                        "expected": 0,
                        "actual": mismatch_count,
                    }
                )
        expected_shapes = {
            (shape[0], shape[1]): shape for shape in expected_raw.get("shape_keys", ())
        }
        actual_shapes = {
            (shape[0], shape[1]): shape for shape in actual_raw.get("shape_keys", ())
        }
        for shape_key in sorted(set(expected_shapes).intersection(actual_shapes)):
            expected_shape = expected_shapes[shape_key]
            actual_shape = actual_shapes[shape_key]
            if expected_shape[4] != actual_shape[4]:
                found, mismatch_count = _match_point_pairs(
                    expected_shape[3],
                    actual_shape[3],
                    f"{object_path}.shape_keys[{shape_key[0]}].positions",
                )
                differences.extend(found)
                if mismatch_count > len(found):
                    differences.append(
                        {
                            "path": (
                                f"{object_path}.shape_keys[{shape_key[0]}]"
                                ".positions.mismatch_count"
                            ),
                            "expected": 0,
                            "actual": mismatch_count,
                        }
                    )
    expected.geometry_sidecars = {}
    actual.geometry_sidecars = {}
    return differences


_IMAGE_IDENTITY_EXTENSIONS = (
    ".png",
    ".jpg",
    ".jpeg",
    ".tga",
    ".dds",
    ".bmp",
    ".tif",
    ".tiff",
    ".exr",
    ".hdr",
)


def _normalized_image_identity(value: Any) -> str:
    name = os.path.basename(str(value or "").replace("\\", "/")).casefold()
    prefix, separator, suffix = name.rpartition(".")
    if separator and len(suffix) == 3 and suffix.isdigit():
        name = prefix
    for extension in _IMAGE_IDENTITY_EXTENSIONS:
        if name.endswith(extension):
            name = name[: -len(extension)]
            break
    return name


def _socket_token(value: Any) -> str:
    return "".join(character for character in str(value).casefold() if character.isalnum())


def _texture_socket_usage(node_type: str, socket_name: Any) -> str | None:
    node_token = _socket_token(node_type)
    socket_token = _socket_token(socket_name)
    if "principled" in node_token or "diffusebsdf" in node_token:
        if socket_token in {"basecolor", "color"}:
            return "diffuse"
        if "metallic" in socket_token or "metalness" in socket_token:
            return "metallic"
        if "roughness" in socket_token:
            return "roughness"
        if "alpha" in socket_token or "opacity" in socket_token:
            return "alpha"
        if "normal" in socket_token:
            return "normal"
        if "emission" in socket_token:
            return "emissive"
        if "specular" in socket_token:
            return "specular"
    if "bump" in node_token and ("height" in socket_token or "distance" in socket_token):
        return "height"
    if "displacement" in node_token and "height" in socket_token:
        return "height"
    return None


def _material_texture_usages(
    material: Mapping[str, Any],
    image_identities: Mapping[str, str],
) -> list[dict[str, str]]:
    nodes = [
        node for node in material.get("nodes", []) if isinstance(node, dict)
    ]
    node_by_name = {
        str(node.get("name", "")): node
        for node in nodes
    }
    outgoing: dict[str, list[Mapping[str, Any]]] = {}
    for link in material.get("links", []):
        if isinstance(link, dict):
            outgoing.setdefault(str(link.get("from_node", "")), []).append(link)
    usages: set[tuple[str, str]] = set()
    for image_node in nodes:
        image_name = image_node.get("image")
        if not isinstance(image_name, str) or not image_name:
            continue
        identity = image_identities.get(
            image_name,
            _normalized_image_identity(image_name),
        )
        pending = [str(image_node.get("name", ""))]
        visited: set[str] = set()
        while pending:
            from_node = pending.pop()
            if from_node in visited:
                continue
            visited.add(from_node)
            for link in outgoing.get(from_node, []):
                target_name = str(link.get("to_node", ""))
                target = node_by_name.get(target_name, {})
                usage = _texture_socket_usage(
                    str(target.get("type", "")),
                    link.get("to_socket", ""),
                )
                if usage is not None:
                    usages.add((usage, identity))
                else:
                    pending.append(target_name)
    return [
        {"usage": usage, "image": identity}
        for usage, identity in sorted(usages)
    ]


def _material_input_default(
    material: Mapping[str, Any],
    socket_tokens: frozenset[str],
) -> Any:
    for node in material.get("nodes", []):
        if not isinstance(node, dict) or "principled" not in _socket_token(
            node.get("type", "")
        ):
            continue
        for socket in node.get("inputs", []):
            if not isinstance(socket, dict) or bool(socket.get("linked", False)):
                continue
            token = _socket_token(
                socket.get("identifier") or socket.get("name", "")
            )
            if token in socket_tokens and "default" in socket:
                return socket["default"]
    return _MISSING


def _project_interchange_material(
    material: Mapping[str, Any],
    image_identities: Mapping[str, str],
) -> dict[str, Any]:
    diffuse = list(material.get("diffuse_color", [0.8, 0.8, 0.8, 1.0]))
    base_default = _material_input_default(
        material,
        frozenset({"basecolor", "color"}),
    )
    if isinstance(base_default, list) and len(base_default) >= 3:
        base_color = [float(value) for value in base_default[:3]]
    else:
        base_color = [float(value) for value in diffuse[:3]]

    metallic_default = _material_input_default(
        material,
        frozenset({"metallic", "metalness"}),
    )
    alpha_default = _material_input_default(
        material,
        frozenset({"alpha", "opacity"}),
    )
    metallic = (
        float(metallic_default)
        if isinstance(metallic_default, (int, float))
        and not isinstance(metallic_default, bool)
        else float(material.get("metallic", 0.0))
    )
    alpha = (
        float(alpha_default)
        if isinstance(alpha_default, (int, float))
        and not isinstance(alpha_default, bool)
        else float(diffuse[3] if len(diffuse) > 3 else 1.0)
    )
    textures = _material_texture_usages(material, image_identities)
    properties = material.get("properties", {})
    two_sided = (
        properties.get("gr2_two_sided")
        if isinstance(properties, dict) and "gr2_two_sided" in properties
        else material.get("two_sided", True)
    )
    return {
        "name": material.get("name", ""),
        "base_color": base_color,
        "metallic": metallic,
        "alpha": alpha,
        "alpha_mode": (
            "BLEND"
            if alpha < 1.0 - SEMANTIC_TOLERANCES["absolute"]
            or any(texture["usage"] == "alpha" for texture in textures)
            else "OPAQUE"
        ),
        "two_sided": bool(two_sided),
        "textures": textures,
    }


def _blender_duplicate_base_name(name: str) -> str | None:
    base, separator, suffix = name.rpartition(".")
    if separator and len(suffix) == 3 and suffix.isdigit() and base:
        return base
    return None


def _projected_materials_and_aliases(
    snapshot: Mapping[str, Any],
    image_identities: Mapping[str, str],
) -> tuple[list[dict[str, Any]], dict[str, str]]:
    rendered_material_names = {
        str(name)
        for obj in snapshot.get("objects", [])
        if isinstance(obj, dict)
        for mesh in (obj.get("mesh"),)
        if isinstance(mesh, dict)
        for name in mesh.get("materials", [])
        if name is not None
    }
    projected = sorted(
        (
            _project_interchange_material(material, image_identities)
            for material in snapshot.get("materials", [])
            if isinstance(material, dict)
            and (
                not rendered_material_names
                or str(material.get("name", "")) in rendered_material_names
            )
        ),
        key=lambda material: str(material["name"]),
    )
    by_name = {
        str(material["name"]): material
        for material in projected
    }
    aliases: dict[str, str] = {}
    canonical: list[dict[str, Any]] = []
    for material in projected:
        name = str(material["name"])
        base_name = _blender_duplicate_base_name(name)
        base = by_name.get(base_name) if base_name is not None else None
        appearance = {
            key: value for key, value in material.items() if key != "name"
        }
        base_appearance = (
            {key: value for key, value in base.items() if key != "name"}
            if base is not None
            else None
        )
        if base_name is not None and appearance == base_appearance:
            aliases[name] = base_name
            continue
        aliases[name] = name
        canonical.append(material)
    return canonical, aliases


def _canonical_material_slots(
    slots: Sequence[Any],
    aliases: Mapping[str, str],
) -> tuple[list[Any], dict[int, int]]:
    canonical_slots: list[Any] = []
    index_by_slot: dict[Any, int] = {}
    old_to_new: dict[int, int] = {}
    for old_index, raw_name in enumerate(slots):
        name = (
            aliases.get(str(raw_name), str(raw_name))
            if raw_name is not None
            else None
        )
        new_index = index_by_slot.get(name)
        if new_index is None:
            new_index = len(canonical_slots)
            canonical_slots.append(name)
            index_by_slot[name] = new_index
        old_to_new[old_index] = new_index
    return canonical_slots, old_to_new


_MATERIAL_PROJECTION_INVARIANTS_CHECKED = False


def _check_material_projection_invariants() -> None:
    global _MATERIAL_PROJECTION_INVARIANTS_CHECKED
    if _MATERIAL_PROJECTION_INVARIANTS_CHECKED:
        return
    projected = _project_interchange_material(
        {
            "name": "Material",
            "diffuse_color": [0.1, 0.2, 0.3, 1.0],
            "metallic": 0.0,
            "roughness": 0.5,
            "two_sided": True,
            "nodes": [
                {"name": "Generated Image Name", "type": "ShaderNodeTexImage", "image": "A.DDS"},
                {"name": "Generated Shader Name", "type": "ShaderNodeBsdfPrincipled", "inputs": []},
            ],
            "links": [
                {
                    "from_node": "Generated Image Name",
                    "to_node": "Generated Shader Name",
                    "to_socket": "Base Color",
                }
            ],
        },
        {"A.DDS": "a"},
    )
    if projected["textures"] != [{"usage": "diffuse", "image": "a"}]:
        raise RunnerError("material texture-usage projection invariant failed")
    if "nodes" in projected or "links" in projected:
        raise RunnerError("material topology projection invariant failed")
    canonical, aliases = _projected_materials_and_aliases(
        {
            "materials": [
                {"name": "Material", "diffuse_color": [0.8, 0.8, 0.8, 1.0]},
                {"name": "Material.001", "diffuse_color": [0.8, 0.8, 0.8, 1.0]},
            ]
        },
        {},
    )
    if len(canonical) != 1 or aliases.get("Material.001") != "Material":
        raise RunnerError("generated material deduplication invariant failed")
    slots, indices = _canonical_material_slots(
        ["Material", "Material.001"],
        aliases,
    )
    if slots != ["Material"] or indices != {0: 0, 1: 0}:
        raise RunnerError("material slot remapping invariant failed")
    _MATERIAL_PROJECTION_INVARIANTS_CHECKED = True


def _project_interchange_scene_snapshot(
    snapshot: dict[str, Any],
) -> dict[str, Any]:
    """Keep only GR2-representable scene semantics for source-format parity.

    OBJ/FBX/GLB imports do not have GR2 bookkeeping properties or model
    collections, and GR2 does not encode Blender color-management or viewport
    state.  Removing those harness-generated differences keeps the comparison
    focused on geometry, rigging, animation, and material associations.
    """
    _check_material_projection_invariants()
    def interchange_image_identity(image: dict[str, Any]) -> str:
        properties = image.get("properties")
        imported_name = (
            image.get("source_texture_imported_name")
            or image.get("texture_view_source")
            or (
                properties.get("gr2_source_texture_imported_name")
                or properties.get("gr2_texture_view_source")
                if isinstance(properties, dict)
                else ""
            )
        )
        return _normalized_image_identity(
            imported_name
            or image.get("filepath_basename")
            or image.get("name", "")
        )

    image_identities = {
        str(image.get("name", "")): interchange_image_identity(image)
        for image in snapshot.get("images", [])
        if isinstance(image, dict)
    }
    projected_images: list[tuple[str, tuple[Any, ...]]] = []
    original_families: set[tuple[str, tuple[Any, ...]]] = set()
    view_families: dict[
        tuple[str, tuple[Any, ...]],
        tuple[str, tuple[Any, ...]],
    ] = {}
    for image in snapshot.get("images", []):
        if not isinstance(image, dict):
            continue
        record = (
            image_identities.get(
                str(image.get("name", "")),
                _normalized_image_identity(image.get("name", "")),
            ),
            tuple(image.get("size", [])),
        )
        if image.get("texture_view_source"):
            view_families.setdefault(record, record)
        else:
            projected_images.append(record)
            original_families.add(record)
    projected_images.extend(
        record
        for family, record in view_families.items()
        if family not in original_families
    )
    snapshot["images"] = [
        {"identity": identity, "size": list(size)}
        for identity, size in sorted(projected_images)
    ]
    projected_materials, material_aliases = _projected_materials_and_aliases(
        snapshot,
        image_identities,
    )
    snapshot["materials"] = projected_materials
    snapshot.pop("collections", None)
    scene = snapshot.get("scene")
    if isinstance(scene, dict):
        for key in ("name", "view_transform", "look"):
            scene.pop(key, None)
    for obj in snapshot.get("objects", []):
        if not isinstance(obj, dict):
            continue
        for key in ("rotation_mode", "hide_viewport", "hide_render"):
            obj.pop(key, None)
        obj.pop("vertex_groups", None)
        mesh = obj.get("mesh")
        if isinstance(mesh, dict):
            mesh["materials"], _material_index_by_source = (
                _canonical_material_slots(
                    mesh.get("materials", []),
                    material_aliases,
                )
            )
            obj.pop("transform", None)
            for key in (
                "vertex_count",
                "edge_count",
                "loop_count",
                "skin_groups",
                "attributes",
                "triangles",
                "extra_attribute_names",
                "active_uv_index",
                "active_color_name",
                "default_color_name",
            ):
                mesh.pop(key, None)
            mesh["uv_layers"] = [
                {"name": layer.get("name", "")}
                for layer in mesh.get("uv_layers", [])
                if isinstance(layer, dict)
            ]
            mesh["color_attributes"] = [
                {
                    "name": attribute.get("name", ""),
                    "data_type": attribute.get("data_type", ""),
                }
                for attribute in mesh.get("color_attributes", [])
                if isinstance(attribute, dict)
            ]
            for shape_key in mesh.get("shape_keys", []):
                if isinstance(shape_key, dict):
                    shape_key.pop("vertex_count", None)
        for modifier in obj.get("modifiers", []):
            if isinstance(modifier, dict):
                modifier.pop("show_viewport", None)
                modifier.pop("show_render", None)

    stack: list[Any] = [snapshot]
    while stack:
        value = stack.pop()
        if isinstance(value, dict):
            value.pop("properties", None)
            stack.extend(value.values())
        elif isinstance(value, list):
            stack.extend(value)
    return snapshot


def _new_domain_state(case: Mapping[str, Any]) -> dict[str, dict[str, Any]]:
    counters = case.get("domain_counters", {})
    return {
        domain: {
            "manifest": counters.get(domain),
            "observed": None,
            "visited": False,
            "skipped": False,
            "failure_paths": [],
        }
        for domain in DOMAIN_NAMES
    }


def _case_prefix(case_id: str) -> str:
    return f"cases[{json.dumps(case_id, ensure_ascii=False)}]"


def _append_failure(
    case_result: dict[str, Any],
    *,
    stage: str,
    path: str,
    message: str,
    domain: str | None = None,
    difference_path: str | None = None,
    expected: Any = _MISSING,
    actual: Any = _MISSING,
    exception: BaseException | None = None,
) -> dict[str, Any]:
    failure: dict[str, Any] = {
        "stage": stage,
        "path": path,
        "message": message,
    }
    if domain is not None:
        failure["domain"] = domain
    if difference_path is not None:
        failure["difference_path"] = difference_path
    if expected is not _MISSING:
        failure["expected"] = _compact_difference_value(expected)
    if actual is not _MISSING:
        failure["actual"] = _compact_difference_value(actual)
    if exception is not None:
        failure["exception"] = _exception_record(exception)
    case_result["failures"].append(failure)
    if domain in case_result["domains"]:
        paths = case_result["domains"][domain]["failure_paths"]
        if path not in paths:
            paths.append(path)
    return failure


def _compact_difference_value(value: Any, _depth: int = 0) -> Any:
    if isinstance(value, str) and len(value) > 512:
        encoded = value.encode("utf-8", errors="surrogatepass")
        return {
            "type": "string",
            "length": len(value),
            "blake2b_128": hashlib.blake2b(
                encoded, digest_size=16
            ).hexdigest(),
        }
    if isinstance(value, (tuple, list)):
        if _depth < 4 and len(value) <= 16:
            return [
                _compact_difference_value(item, _depth + 1)
                for item in value
            ]
        return {"type": "array", "length": len(value)}
    if isinstance(value, dict):
        if _depth < 4 and len(value) <= 16:
            return {
                str(key): _compact_difference_value(value[key], _depth + 1)
                for key in sorted(value, key=lambda item: str(item))
            }
        return {"type": "object", "keys": sorted(str(key) for key in value)}
    return value


def _mark_observed_domains(
    case_result: dict[str, Any],
    source_snapshot: Mapping[str, Any],
    classification_source: str,
) -> None:
    prefix = _case_prefix(case_result["id"])
    for domain in DOMAIN_NAMES:
        state = case_result["domains"][domain]
        value = source_snapshot.get(domain, _MISSING)
        domain_path = f"{prefix}.native_source.{domain}"
        if value is _MISSING or not isinstance(value, list):
            _append_failure(
                case_result,
                stage="source_snapshot",
                path=domain_path,
                message="native semantic domain must be an array",
                domain=domain,
                expected="array",
                actual="missing" if value is _MISSING else type(value).__name__,
            )
            continue
        observed = len(value)
        state["observed"] = observed
        state["visited"] = observed > 0
        state["skipped"] = observed == 0
        expected = state["manifest"]
        should_assert = classification_source == "native_snapshot" or (
            isinstance(expected, int) and expected > 0
        )
        if should_assert and observed != expected:
            _append_failure(
                case_result,
                stage="manifest_coverage",
                path=domain_path,
                message="manifest domain counter does not match native snapshot",
                domain=domain,
                expected=expected,
                actual=observed,
            )


def _mark_all_domain_errors(case_result: dict[str, Any], failure_path: str) -> None:
    for domain, state in case_result["domains"].items():
        if state["observed"] is None or state["observed"] > 0:
            if failure_path not in state["failure_paths"]:
                state["failure_paths"].append(failure_path)


def _native_domain_from_path(path: str) -> str | None:
    root = path.split(".", 1)[0].split("[", 1)[0]
    return root if root in DOMAIN_NAMES else None


def _scene_domain_from_path(path: str) -> str | None:
    if path.startswith("materials"):
        return "materials"
    if path.startswith("images"):
        return "textures"
    if path.startswith("actions") or path.startswith("scene.frame") or ".fps" in path:
        return "animations"
    if path.startswith("collections"):
        return "models"
    if path.startswith("objects"):
        if ".mesh" in path or ".vertex_groups" in path:
            return "meshes"
        if ".armature" in path:
            return "skeletons"
        return "models"
    return None


def _validate_differences(differences: Any, api_name: str) -> list[dict[str, Any]]:
    if not isinstance(differences, list):
        raise RunnerError(f"{api_name} returned {type(differences).__name__}, expected list")
    result: list[dict[str, Any]] = []
    for index, difference in enumerate(
        differences[:_MAX_RECORDED_DIFFERENCES]
    ):
        if not isinstance(difference, dict):
            raise RunnerError(f"{api_name}[{index}] must be an object")
        path = difference.get("path")
        if not isinstance(path, str):
            raise RunnerError(f"{api_name}[{index}].path must be a string")
        result.append(difference)
    return result


def _record_differences(
    case_result: dict[str, Any],
    differences: Sequence[Mapping[str, Any]],
    *,
    stage: str,
    path_root: str,
    scene: bool,
) -> None:
    prefix = _case_prefix(case_result["id"])
    for difference in differences:
        difference_path = str(difference["path"])
        domain = (
            _scene_domain_from_path(difference_path)
            if scene
            else _native_domain_from_path(difference_path)
        )
        full_path = f"{prefix}.{path_root}"
        if difference_path:
            full_path += f".{difference_path}"
        _append_failure(
            case_result,
            stage=stage,
            path=full_path,
            message="semantic values differ",
            domain=domain,
            difference_path=difference_path,
            expected=difference.get("expected", _MISSING),
            actual=difference.get("actual", _MISSING),
        )


def _run_import(importer: Any, bpy: Any, source_path: str) -> None:
    result = importer.import_gr2(bpy.context, source_path)
    if "FINISHED" not in result:
        raise RunnerError(f"GR2 import returned {sorted(result)!r}")


def _run_model_import(
    importer: Any, bpy: Any, source_path: str, model_index: int
) -> None:
    result = importer.import_gr2_submodel(
        bpy.context,
        source_path,
        model_index=model_index,
    )
    if "FINISHED" not in result:
        raise RunnerError(
            f"GR2 submodel import {model_index} returned {sorted(result)!r}"
        )


def _run_export(exporter: Any, bpy: Any, export_path: str) -> None:
    result = exporter.export_gr2(bpy.context, export_path)
    if "FINISHED" not in result:
        raise RunnerError(f"GR2 export returned {sorted(result)!r}")
    if not os.path.isfile(export_path):
        raise RunnerError("GR2 exporter reported success without creating a file")
    if os.path.getsize(export_path) <= 0:
        raise RunnerError("GR2 exporter created an empty file")


def _run_source_import(bpy: Any, source_path: str) -> None:
    extension = Path(source_path).suffix.lower()
    if extension == ".obj":
        result = bpy.ops.wm.obj_import(filepath=source_path)
    elif extension == ".fbx":
        result = bpy.ops.import_scene.fbx(filepath=source_path)
    elif extension in {".glb", ".gltf"}:
        result = bpy.ops.import_scene.gltf(filepath=source_path)
    else:
        raise RunnerError(
            f"unsupported source interchange extension {extension!r}; "
            "expected OBJ, FBX, GLB, or GLTF"
        )
    if "FINISHED" not in result:
        raise RunnerError(
            f"{extension.removeprefix('.').upper()} import returned {sorted(result)!r}"
        )
    if not any(obj.type == "MESH" for obj in bpy.context.scene.objects):
        raise RunnerError("source interchange import materialized no mesh objects")


def _timed_call(
    case_result: dict[str, Any],
    stage: str,
    function: Any,
    /,
    *args: Any,
    **kwargs: Any,
) -> Any:
    case_id = case_result["id"]
    started_at_unix = time.time()
    print(
        (
            f"HEADLESS_PARITY START case={case_id!r} stage={stage!r} "
            f"timestamp_unix={started_at_unix:.6f}"
        ),
        flush=True,
    )
    started = time.perf_counter()
    status = "passed"
    try:
        return function(*args, **kwargs)
    except BaseException:
        status = "failed"
        raise
    finally:
        elapsed = time.perf_counter() - started
        finished_at_unix = time.time()
        timings = case_result.setdefault("timings_seconds", {})
        timings[stage] = round(float(timings.get(stage, 0.0)) + elapsed, 6)
        invocations = case_result.setdefault("timing_invocations", {})
        invocations[stage] = int(invocations.get(stage, 0)) + 1
        case_result.setdefault("timing_events", []).append(
            {
                "stage": stage,
                "status": status,
                "started_at_unix": round(started_at_unix, 6),
                "finished_at_unix": round(finished_at_unix, 6),
                "seconds": round(elapsed, 6),
            }
        )
        print(
            (
                f"HEADLESS_PARITY END case={case_id!r} stage={stage!r} "
                f"status={status} seconds={elapsed:.6f} "
                f"timestamp_unix={finished_at_unix:.6f}"
            ),
            flush=True,
        )


def _probe_models(
    case_result: dict[str, Any],
    source_snapshot: Mapping[str, Any],
    source_path: str,
    bpy: Any,
    importer: Any,
) -> None:
    models = source_snapshot.get("models")
    if not isinstance(models, list):
        return
    prefix = _case_prefix(case_result["id"])
    for model_index in range(len(models)):
        visit: dict[str, Any] = {
            "model_index": model_index,
            "status": "failed",
            "scene": {},
        }
        case_result["model_visits"].append(visit)
        model_path = f"{prefix}.models[{model_index}]"
        try:
            _timed_call(
                case_result,
                f"model[{model_index}].reset",
                _reset_scene,
                bpy,
            )
            _timed_call(
                case_result,
                f"model[{model_index}].import",
                _run_model_import,
                importer,
                bpy,
                source_path,
                model_index,
            )
            scene = _timed_call(
                case_result,
                f"model[{model_index}].scene_snapshot",
                snapshot_scene,
                bpy,
            )
            summary = _scene_summary(scene)
            visit["scene"] = summary
            if model_index not in summary["model_indices"]:
                raise RunnerError(
                    "submodel import did not materialize its model index in Blender data"
                )
            visit["status"] = "passed"
        except BaseException as exc:
            failure_path = f"{model_path}.import"


            _append_failure(
                case_result,
                stage="model_import",
                path=failure_path,
                message=str(exc),
                domain="models",
                exception=exc,
            )
            visit["failure_path"] = failure_path
        finally:
            try:
                _timed_call(
                    case_result,
                    f"model[{model_index}].cleanup",
                    _reset_scene,
                    bpy,
                )
            except BaseException as exc:
                failure_path = f"{model_path}.cleanup"
                _append_failure(
                    case_result,
                    stage="model_cleanup",
                    path=failure_path,
                    message=str(exc),
                    domain="models",
                    exception=exc,
                )
                visit["status"] = "failed"
                visit["cleanup_failure_path"] = failure_path

def _probe_customization_derived_contract() -> None:
    exporter_module = sys.modules.get(
        f"{_ADDON_MODULE_NAME}.gr2_exporter"
    )
    parser_module = sys.modules.get(f"{_ADDON_MODULE_NAME}.gr2_parser")
    if exporter_module is None or parser_module is None:
        raise RunnerError("customization probe modules did not load")
    transform = {
        "flags": 7,
        "position": [1.0, 2.0, 3.0],
        "orientation": [0.0, 0.0, 0.0, 1.0],
        "scale_shear": [
            [1.0, 0.0, 0.0],
            [0.0, 1.0, 0.0],
            [0.0, 0.0, 1.0],
        ],
    }
    identity = exporter_module.Gr2Exporter._similarity_transform(
        transform,
        1.0,
        0.0,
    )
    if identity != transform:
        raise RunnerError("identity source Transform was not preserved")
    changed = exporter_module.Gr2Exporter._similarity_transform(
        transform,
        2.0,
        90.0,
    )
    if any(
        not math.isclose(actual, expected, abs_tol=1.0e-6)
        for actual, expected in zip(
            changed["position"],
            (2.0, -6.0, 4.0),
        )
    ):
        raise RunnerError("source Transform scale/axis conversion is wrong")

    class ProbeMaterial:
        name = "MaterialCandidateProbe"

        @staticmethod
        def get(_key: str, default: Any = None) -> Any:
            return default

    probe_exporter = object.__new__(exporter_module.Gr2Exporter)
    probe_exporter.selected_only = True
    probe_exporter.mesh_object_names = ()
    probe_exporter.material_names = ()
    probe_exporter.action_names = ()
    probe_exporter.export_materials = True
    material = ProbeMaterial()
    mesh_data = type("ProbeMeshData", (), {"materials": (material,)})()
    armature_data = type("ProbeArmatureData", (), {})()
    mesh_object = type(
        "ProbeMeshObject",
        (),
        {"type": "MESH", "data": mesh_data},
    )()
    armature_object = type(
        "ProbeArmatureObject",
        (),
        {"type": "ARMATURE", "data": armature_data},
    )()
    candidates = probe_exporter._material_export_candidates(
        [mesh_object, armature_object]
    )
    if candidates != [material]:
        raise RunnerError(
            "mixed MESH+ARMATURE material candidate scope is wrong: "
            f"{candidates!r}"
        )

    mesh = parser_module.MeshData(
        name="BindingMutationProbe",
        positions=[
            (0.0, 0.0, 0.0),
            (2.0, 0.0, 0.0),
            (0.0, 3.0, 0.0),
        ],
        indices=[0, 1, 2],
        bone_bindings=[0, 1],
        bone_indices=[
            [0, 0, 0, 0],
            [0, 0, 0, 0],
            [1, 0, 0, 0],
        ],
        bone_weights=[
            [1.0, 0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0],
            [1.0, 0.0, 0.0, 0.0],
        ],
    )
    bounds = exporter_module.Gr2Exporter._recompute_binding_bounds(
        mesh,
        rigid=False,
    )
    expected = [
        {
            "obb_min": [0.0, 0.0, 0.0],
            "obb_max": [2.0, 0.0, 0.0],
            "triangle_indices": [0],
        },
        {
            "obb_min": [0.0, 3.0, 0.0],
            "obb_max": [0.0, 3.0, 0.0],
            "triangle_indices": [0],
        },
    ]
    if bounds != expected:
        raise RunnerError(f"binding mutation bounds mismatch: {bounds!r}")


def _probe_mesh_binding_contract(bpy: Any) -> dict[str, int]:
    """Assert Blender retained source rigid/null/OBB state for re-export."""
    _probe_customization_derived_contract()
    customization_module = sys.modules.get(
        f"{_ADDON_MODULE_NAME}.gr2_customization"
    )
    if customization_module is None:
        raise RunnerError("customization module did not load")
    summary = {
        "source_meshes": 0,
        "rigid_meshes": 0,
        "bone_binding_bounds": 0,
        "null_material_groups": 0,
    }
    for obj in bpy.context.scene.objects:
        if obj.type != "MESH":
            continue
        raw_payload = obj.get("gr2_customization_json", "")
        if not isinstance(raw_payload, str) or not raw_payload:
            continue
        try:
            payload = json.loads(raw_payload)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RunnerError(
                f"mesh {obj.name!r} has invalid customization JSON"
            ) from exc
        baseline_fingerprint = obj.get(
            customization_module.MESH_STATE_FINGERPRINT_PROPERTY,
            "",
        )
        if (
            not isinstance(baseline_fingerprint, str)
            or not baseline_fingerprint
            or customization_module.mesh_state_fingerprint(obj)
            != baseline_fingerprint
        ):
            raise RunnerError(
                f"mesh {obj.name!r} has no matching post-import fingerprint"
            )
        vertices = getattr(obj.data, "vertices", ())
        if vertices:
            original = vertices[0].co.copy()
            try:
                vertices[0].co.x = float(vertices[0].co.x) + 0.125
                if (
                    customization_module.mesh_state_fingerprint(obj)
                    == baseline_fingerprint
                ):
                    raise RunnerError(
                        f"mesh {obj.name!r} vertex mutation was not detected"
                    )
            finally:
                vertices[0].co = original
                obj.data.update()
        owners = payload.get("owners", []) if isinstance(payload, dict) else []
        mesh_owners = [
            owner
            for owner in owners
            if isinstance(owner, dict)
            and str(owner.get("path", "")).startswith("meshes[")
        ]
        if len(mesh_owners) != 1:
            raise RunnerError(
                f"mesh {obj.name!r} must retain exactly one source mesh owner"
            )
        summary["source_meshes"] += 1
        bindings = mesh_owners[0].get("bone_bindings", [])
        if not isinstance(bindings, list):
            raise RunnerError(
                f"mesh {obj.name!r} bone_bindings must be an array"
            )
        for binding_index, binding in enumerate(bindings):
            if not isinstance(binding, dict):
                raise RunnerError(
                    f"mesh {obj.name!r} binding {binding_index} is not an object"
                )
            for field_name in ("obb_min", "obb_max"):
                bound = binding.get(field_name)
                if (
                    not isinstance(bound, list)
                    or len(bound) != 3
                    or not all(
                        isinstance(value, (int, float))
                        and not isinstance(value, bool)
                        and math.isfinite(float(value))
                        for value in bound
                    )
                ):
                    raise RunnerError(
                        f"mesh {obj.name!r} binding {binding_index} "
                        f"has invalid {field_name}"
                    )
            summary["bone_binding_bounds"] += 1

        if str(obj.get("gr2_mesh_type", "")).upper() == "RIGID":
            summary["rigid_meshes"] += 1
            try:
                binding_indices = [
                    int(value)
                    for value in obj.get(
                        "gr2_mesh_binding_bone_indices",
                        (),
                    )
                ]
            except (TypeError, ValueError) as exc:
                raise RunnerError(
                    f"rigid mesh {obj.name!r} has invalid binding indices"
                ) from exc
            if len(bindings) != 1 or len(binding_indices) != 1:
                raise RunnerError(
                    f"rigid mesh {obj.name!r} must retain one binding and OBB"
                )

        raw_layout = obj.get("gr2_source_material_layout", "")
        if not isinstance(raw_layout, str) or not raw_layout:
            continue
        try:
            layout = json.loads(raw_layout)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise RunnerError(
                f"mesh {obj.name!r} has invalid source material layout"
            ) from exc
        null_indices = layout.get("null_binding_indices", [])
        groups = layout.get("groups", [])
        if not isinstance(null_indices, list) or not isinstance(groups, list):
            raise RunnerError(
                f"mesh {obj.name!r} has malformed source material layout"
            )
        binding_slots = layout.get("binding_slots", [])
        if not isinstance(binding_slots, list):
            raise RunnerError(
                f"mesh {obj.name!r} binding_slots must be an array"
            )
        for binding_index in null_indices:
            if (
                isinstance(binding_index, bool)
                or not isinstance(binding_index, int)
                or binding_index < 0
                or binding_index >= len(binding_slots)
            ):
                raise RunnerError(
                    f"mesh {obj.name!r} has invalid null binding index"
                )
            slot_index = binding_slots[binding_index]
            if (
                isinstance(slot_index, bool)
                or not isinstance(slot_index, int)
                or slot_index < 0
                or slot_index >= len(obj.data.materials)
            ):
                raise RunnerError(
                    f"mesh {obj.name!r} null binding has no placeholder slot"
                )
            material = obj.data.materials[slot_index]
            if (
                material is None
                or not material.get("gr2_null_material_binding", False)
            ):
                raise RunnerError(
                    f"mesh {obj.name!r} null binding slot is not marked"
                )
        null_indices = set(null_indices)
        summary["null_material_groups"] += sum(
            1
            for group in groups
            if isinstance(group, dict)
            and group.get("material_index") in null_indices
            and int(group.get("tri_count", 0)) > 0
        )
    return summary


def _new_case_result(case: Mapping[str, Any], source_path: str) -> dict[str, Any]:
    return {
        "id": case["id"],
        "corpus": case["corpus"],
        "kind": case["kind"],
        "relative_path": case["relative_path"],
        "root_ref": case.get("root_ref", ""),
        "source_path": source_path,
        "feature_bucket": case.get("feature_bucket", ""),
        "classification_source": case.get("classification_source", "heuristic"),
        "classification_error": case.get("classification_error", ""),
        "status": "failed",
        "domains": _new_domain_state(case),
        "model_visits": [],
        "stages": {},
        "scene_snapshots": {},
        "mesh_contract": {},
        "export": {},
        "timings_seconds": {},
        "timing_invocations": {},
        "timing_events": [],
        "failures": [],
    }


def _run_gr2_case(
    case: Mapping[str, Any],
    source_path: str,
    case_dir: Path,
    bpy: Any,
    native: Any,
    importer: Any,
    exporter: Any,
) -> dict[str, Any]:
    result = _new_case_result(case, source_path)
    prefix = _case_prefix(result["id"])
    source_snapshot: dict[str, Any] | None = None
    imported_scene: dict[str, Any] | None = None
    exported_snapshot: dict[str, Any] | None = None
    reimported_scene: dict[str, Any] | None = None
    exported_path = case_dir / "roundtrip.gr2"

    if not os.path.isfile(source_path):
        failure_path = f"{prefix}.source"
        _append_failure(
            result,
            stage="source",
            path=failure_path,
            message=f"source file does not exist: {source_path}",
        )
        _mark_all_domain_errors(result, failure_path)
        return result

    try:
        snapshot = _timed_call(
            result,
            "source_snapshot",
            native.semantic_snapshot,
            source_path,
        )
        if not isinstance(snapshot, dict):
            raise RunnerError(
                f"semantic_snapshot returned {type(snapshot).__name__}, expected dict"
            )
        source_snapshot = snapshot
        result["stages"]["source_snapshot"] = "passed"
        _mark_observed_domains(
            result, source_snapshot, str(case.get("classification_source", "heuristic"))
        )
    except BaseException as exc:
        failure_path = f"{prefix}.native_source"
        _append_failure(
            result,
            stage="source_snapshot",
            path=failure_path,
            message=str(exc),
            exception=exc,
        )
        _mark_all_domain_errors(result, failure_path)
        result["stages"]["source_snapshot"] = "failed"
        return result

    _probe_models(result, source_snapshot, source_path, bpy, importer)

    try:
        _timed_call(result, "reset_before_import", _reset_scene, bpy)
        _timed_call(
            result,
            "import",
            _run_import,
            importer,
            bpy,
            source_path,
        )
        result["stages"]["import"] = "passed"
    except BaseException as exc:
        failure_path = f"{prefix}.import"
        _append_failure(
            result,
            stage="import",
            path=failure_path,
            message=str(exc),
            exception=exc,
        )
        _mark_all_domain_errors(result, failure_path)
        result["stages"]["import"] = "failed"

    if result["stages"].get("import") == "passed":
        try:
            result["mesh_contract"]["import"] = _timed_call(
                result,
                "mesh_contract_import",
                _probe_mesh_binding_contract,
                bpy,
            )
            result["stages"]["mesh_contract_import"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.mesh_contract_import"
            _append_failure(
                result,
                stage="mesh_contract_import",
                path=failure_path,
                message=str(exc),
                domain="meshes",
                exception=exc,
            )
            result["stages"]["mesh_contract_import"] = "failed"

        try:
            imported_scene = _timed_call(
                result,
                "scene_snapshot_import",
                snapshot_scene,
                bpy,
            )
            result["scene_snapshots"]["import"] = _scene_summary(imported_scene)
            result["stages"]["scene_snapshot"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.scene_import"
            _append_failure(
                result,
                stage="scene_snapshot",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["scene_snapshot"] = "failed"

        try:
            _timed_call(
                result,
                "export",
                _run_export,
                exporter,
                bpy,
                str(exported_path),
            )
            result["export"] = {"file_size": exported_path.stat().st_size}
            result["stages"]["export"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.export"
            _append_failure(
                result,
                stage="export",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["export"] = "failed"
    else:
        result["stages"]["scene_snapshot"] = "skipped"
        result["stages"]["export"] = "skipped"

    if result["stages"].get("export") == "passed":
        try:
            snapshot = _timed_call(
                result,
                "export_snapshot",
                native.semantic_snapshot,
                str(exported_path),
            )
            if not isinstance(snapshot, dict):
                raise RunnerError(
                    f"semantic_snapshot returned {type(snapshot).__name__}, expected dict"
                )
            exported_snapshot = snapshot
            result["stages"]["export_snapshot"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.native_export"
            _append_failure(
                result,
                stage="export_snapshot",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["export_snapshot"] = "failed"

        if exported_snapshot is not None:
            try:
                differences = _validate_differences(
                    _timed_call(
                        result,
                        "native_compare",
                        native.compare_semantic_snapshots,
                        source_snapshot,
                        exported_snapshot,
                        tolerances=SEMANTIC_TOLERANCES,
                    ),
                    "compare_semantic_snapshots",
                )
                _record_differences(
                    result,
                    differences,
                    stage="native_compare",
                    path_root="native_compare",
                    scene=False,
                )
                result["stages"]["native_compare"] = (
                    "passed" if not differences else "failed"
                )
            except BaseException as exc:
                failure_path = f"{prefix}.native_compare"
                _append_failure(
                    result,
                    stage="native_compare",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(result, failure_path)
                result["stages"]["native_compare"] = "failed"
        else:
            result["stages"]["native_compare"] = "skipped"

        try:
            _timed_call(result, "reset_before_reimport", _reset_scene, bpy)
            _timed_call(
                result,
                "reimport",
                _run_import,
                importer,
                bpy,
                str(exported_path),
            )
            result["stages"]["reimport"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.reimport"
            _append_failure(
                result,
                stage="reimport",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["reimport"] = "failed"

        if result["stages"].get("reimport") == "passed":
            try:
                result["mesh_contract"]["reimport"] = _timed_call(
                    result,
                    "mesh_contract_reimport",
                    _probe_mesh_binding_contract,
                    bpy,
                )
                result["stages"]["mesh_contract_reimport"] = "passed"
            except BaseException as exc:
                failure_path = f"{prefix}.mesh_contract_reimport"
                _append_failure(
                    result,
                    stage="mesh_contract_reimport",
                    path=failure_path,
                    message=str(exc),
                    domain="meshes",
                    exception=exc,
                )
                result["stages"]["mesh_contract_reimport"] = "failed"

            try:
                reimported_scene = _timed_call(
                    result,
                    "scene_snapshot_reimport",
                    snapshot_scene,
                    bpy,
                )
                result["scene_snapshots"]["reimport"] = _scene_summary(
                    reimported_scene
                )
                result["stages"]["reimport_scene_snapshot"] = "passed"
            except BaseException as exc:
                failure_path = f"{prefix}.scene_reimport"
                _append_failure(
                    result,
                    stage="reimport_scene_snapshot",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(result, failure_path)
                result["stages"]["reimport_scene_snapshot"] = "failed"
        else:
            result["stages"]["reimport_scene_snapshot"] = "skipped"

        if imported_scene is not None and reimported_scene is not None:
            try:
                geometry_differences = _timed_call(
                    result,
                    "scene_geometry_compare",
                    _compare_scene_geometry,
                    imported_scene,
                    reimported_scene,
                )
                _record_differences(
                    result,
                    geometry_differences,
                    stage="scene_geometry_compare",
                    path_root="scene_compare",
                    scene=True,
                )
                imported_scene = _project_interchange_scene_snapshot(imported_scene)
                reimported_scene = _project_interchange_scene_snapshot(
                    reimported_scene
                )
                differences = _validate_differences(
                    _timed_call(
                        result,
                        "scene_structural_compare",
                        native.compare_semantic_snapshots,
                        imported_scene,
                        reimported_scene,
                        tolerances=SEMANTIC_TOLERANCES,
                    ),
                    "compare_semantic_snapshots",
                )
                _record_differences(
                    result,
                    differences,
                    stage="scene_compare",
                    path_root="scene_compare",
                    scene=True,
                )
                result["stages"]["scene_compare"] = (
                    "passed"
                    if not geometry_differences and not differences
                    else "failed"
                )
            except BaseException as exc:
                failure_path = f"{prefix}.scene_compare"
                _append_failure(
                    result,
                    stage="scene_compare",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(result, failure_path)
                result["stages"]["scene_compare"] = "failed"
        else:
            result["stages"]["scene_compare"] = "skipped"
    else:
        for stage in (
            "export_snapshot",
            "native_compare",
            "reimport",
            "reimport_scene_snapshot",
            "scene_compare",
        ):
            result["stages"][stage] = "skipped"

    result["status"] = "passed" if not result["failures"] else "failed"
    return result


def _run_source_case(
    case: Mapping[str, Any],
    source_path: str,
    case_dir: Path,
    bpy: Any,
    native: Any,
    importer: Any,
    exporter: Any,
) -> dict[str, Any]:
    result = _new_case_result(case, source_path)
    prefix = _case_prefix(result["id"])
    exported_path = case_dir / "roundtrip.gr2"
    imported_scene: dict[str, Any] | None = None
    exported_snapshot: dict[str, Any] | None = None
    reimported_scene: dict[str, Any] | None = None
    result["source_format"] = Path(source_path).suffix.lower().removeprefix(".")
    result["stages"]["source_snapshot"] = "not_applicable"
    result["stages"]["native_compare"] = "not_applicable"
    result["native_compare_reason"] = (
        "interchange source has no native GR2 semantic snapshot"
    )

    if not os.path.isfile(source_path):
        failure_path = f"{prefix}.source"
        _append_failure(
            result,
            stage="source",
            path=failure_path,
            message=f"source manifest path does not exist: {source_path}",
        )
        _mark_all_domain_errors(result, failure_path)
        return result

    try:
        _timed_call(result, "reset_before_import", _reset_scene, bpy)
        _timed_call(
            result,
            "source_import",
            _run_source_import,
            bpy,
            source_path,
        )
        result["stages"]["import"] = "passed"
    except BaseException as exc:
        failure_path = f"{prefix}.import"
        _append_failure(
            result,
            stage="import",
            path=failure_path,
            message=str(exc),
            exception=exc,
        )
        _mark_all_domain_errors(result, failure_path)
        result["stages"]["import"] = "failed"

    if result["stages"].get("import") == "passed":
        try:
            imported_scene = _timed_call(
                result,
                "scene_snapshot_import",
                snapshot_scene,
                bpy,
                include_custom_properties=False,
            )
            result["scene_snapshots"]["import"] = _scene_summary(imported_scene)
            result["stages"]["scene_snapshot"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.scene_import"
            _append_failure(
                result,
                stage="scene_snapshot",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["scene_snapshot"] = "failed"

        try:
            _timed_call(
                result,
                "export",
                _run_export,
                exporter,
                bpy,
                str(exported_path),
            )
            result["export"] = {"file_size": exported_path.stat().st_size}
            result["stages"]["export"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.export"
            _append_failure(
                result,
                stage="export",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["export"] = "failed"
    else:
        result["stages"]["scene_snapshot"] = "skipped"
        result["stages"]["export"] = "skipped"

    if result["stages"].get("export") == "passed":
        try:
            snapshot = _timed_call(
                result,
                "export_snapshot",
                native.semantic_snapshot,
                str(exported_path),
            )
            if not isinstance(snapshot, dict):
                raise RunnerError(
                    f"semantic_snapshot returned {type(snapshot).__name__}, expected dict"
                )
            exported_snapshot = snapshot
            _mark_observed_domains(result, exported_snapshot, "heuristic")
            result["stages"]["export_snapshot"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.native_export"
            _append_failure(
                result,
                stage="export_snapshot",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["export_snapshot"] = "failed"

        if exported_snapshot is not None:
            first_visit = len(result["model_visits"])
            _probe_models(
                result,
                exported_snapshot,
                str(exported_path),
                bpy,
                importer,
            )
            for visit in result["model_visits"][first_visit:]:
                visit["origin"] = "exported_gr2"

        try:
            _timed_call(result, "reset_before_reimport", _reset_scene, bpy)
            _timed_call(
                result,
                "reimport",
                _run_import,
                importer,
                bpy,
                str(exported_path),
            )
            result["stages"]["reimport"] = "passed"
        except BaseException as exc:
            failure_path = f"{prefix}.reimport"
            _append_failure(
                result,
                stage="reimport",
                path=failure_path,
                message=str(exc),
                exception=exc,
            )
            _mark_all_domain_errors(result, failure_path)
            result["stages"]["reimport"] = "failed"

        if result["stages"].get("reimport") == "passed":
            try:
                reimported_scene = _timed_call(
                    result,
                    "scene_snapshot_reimport",
                    snapshot_scene,
                    bpy,
                    include_custom_properties=False,
                )
                result["scene_snapshots"]["reimport"] = _scene_summary(
                    reimported_scene
                )
                result["stages"]["reimport_scene_snapshot"] = "passed"
            except BaseException as exc:
                failure_path = f"{prefix}.scene_reimport"
                _append_failure(
                    result,
                    stage="reimport_scene_snapshot",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(result, failure_path)
                result["stages"]["reimport_scene_snapshot"] = "failed"
        else:
            result["stages"]["reimport_scene_snapshot"] = "skipped"

        if imported_scene is not None and reimported_scene is not None:
            try:
                _timed_call(
                    result,
                    "scene_source_geometry_to_world",
                    _project_interchange_geometry_to_world,
                    imported_scene,
                )
                _timed_call(
                    result,
                    "scene_reimport_geometry_to_world",
                    _project_interchange_geometry_to_world,
                    reimported_scene,
                )
                _timed_call(
                    result,
                    "scene_interchange_channel_alignment",
                    _align_interchange_derived_frame_channels,
                    imported_scene,
                    reimported_scene,
                )
                geometry_differences = _timed_call(
                    result,
                    "scene_geometry_compare",
                    _compare_scene_geometry,
                    imported_scene,
                    reimported_scene,
                )
                _record_differences(
                    result,
                    geometry_differences,
                    stage="scene_geometry_compare",
                    path_root="scene_compare",
                    scene=True,
                )
                imported_scene = _project_interchange_scene_snapshot(imported_scene)
                reimported_scene = _project_interchange_scene_snapshot(
                    reimported_scene
                )
                differences = _validate_differences(
                    _timed_call(
                        result,
                        "scene_structural_compare",
                        native.compare_semantic_snapshots,
                        imported_scene,
                        reimported_scene,
                        tolerances=SEMANTIC_TOLERANCES,
                    ),
                    "compare_semantic_snapshots",
                )
                _record_differences(
                    result,
                    differences,
                    stage="scene_compare",
                    path_root="scene_compare",
                    scene=True,
                )
                result["stages"]["scene_compare"] = (
                    "passed"
                    if not geometry_differences and not differences
                    else "failed"
                )
            except BaseException as exc:
                failure_path = f"{prefix}.scene_compare"
                _append_failure(
                    result,
                    stage="scene_compare",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(result, failure_path)
                result["stages"]["scene_compare"] = "failed"
        else:
            result["stages"]["scene_compare"] = "skipped"
    else:
        for stage in (
            "export_snapshot",
            "reimport",
            "reimport_scene_snapshot",
            "scene_compare",
        ):
            result["stages"][stage] = "skipped"

    result["status"] = "passed" if not result["failures"] else "failed"
    return result


def _aggregate_result(result: dict[str, Any]) -> None:
    summary = result["summary"]
    summary["visited"] = len(result["cases"])
    summary["passed"] = sum(case["status"] == "passed" for case in result["cases"])
    summary["failed"] = sum(case["status"] == "failed" for case in result["cases"])
    summary["skipped"] = sum(case["status"] == "skipped" for case in result["cases"])
    counters = {
        domain: {"visited": 0, "skipped": 0, "error": 0}
        for domain in DOMAIN_NAMES
    }
    for case in result["cases"]:
        for domain, state in case["domains"].items():
            counters[domain]["visited"] += int(bool(state["visited"]))
            counters[domain]["skipped"] += int(bool(state["skipped"]))
            counters[domain]["error"] += int(bool(state["failure_paths"]))
    summary["domain_counters"] = counters

    if result["failures"]:
        result["status"] = "error"
    elif summary["failed"]:
        result["status"] = "failed"
    elif result["cases"] and summary["skipped"] == len(result["cases"]):
        result["status"] = "skipped"
    else:
        result["status"] = "passed"


def run_manifest(
    manifest_path: str,
    *,
    single_case: str = "",
) -> dict[str, Any]:
    """Execute selected saved-manifest cases and return structured results."""
    result = _base_result(manifest_path, single_case)
    bpy: Any | None = None
    temporary_root: Path | None = None
    try:
        manifest, all_cases = _load_manifest_json(manifest_path)
        cases = _select_cases(all_cases, single_case)
        result["manifest_schema_version"] = int(manifest.schema_version)
        result["manifest_generated_at"] = str(
            manifest.summary.get("generated_at", "")
        )
        result["summary"]["selected"] = len(cases)

        bpy, native, importer, exporter = _load_addon_modules()
        result["environment"] = {
            "blender_version": bpy.app.version_string,
            "python_version": sys.version.split()[0],
            "background": bool(bpy.app.background),
            "addon_path": str(_ADDON_DIR),
        }
        if not bpy.app.background:
            raise RunnerError("headless parity runner requires Blender --background")

        temporary_root = Path(tempfile.mkdtemp(prefix="granny_rs_headless_parity_"))
        for case_index, case in enumerate(cases):
            source_path = case["_resolved_path"]
            case_dir = temporary_root / f"{case_index:04d}"
            case_dir.mkdir(parents=False, exist_ok=False)
            try:
                if case["kind"] == "source":
                    case_result = _run_source_case(
                        case,
                        source_path,
                        case_dir,
                        bpy,
                        native,
                        importer,
                        exporter,
                    )
                else:
                    case_result = _run_gr2_case(
                        case,
                        source_path,
                        case_dir,
                        bpy,
                        native,
                        importer,
                        exporter,
                    )
            except BaseException as exc:
                case_result = _new_case_result(case, source_path)
                failure_path = f"{_case_prefix(case['id'])}.runner"
                _append_failure(
                    case_result,
                    stage="runner",
                    path=failure_path,
                    message=str(exc),
                    exception=exc,
                )
                _mark_all_domain_errors(case_result, failure_path)
            finally:
                if bpy is not None:
                    try:
                        _reset_scene(bpy)
                    except BaseException as exc:
                        if "case_result" not in locals():
                            case_result = _new_case_result(case, source_path)
                        failure_path = f"{_case_prefix(case['id'])}.cleanup.scene"
                        _append_failure(
                            case_result,
                            stage="cleanup",
                            path=failure_path,
                            message=str(exc),
                            exception=exc,
                        )
                        case_result["status"] = "failed"
                try:
                    shutil.rmtree(case_dir)
                except FileNotFoundError:
                    pass
                except BaseException as exc:
                    if "case_result" not in locals():
                        case_result = _new_case_result(case, source_path)
                    failure_path = f"{_case_prefix(case['id'])}.cleanup.files"
                    _append_failure(
                        case_result,
                        stage="cleanup",
                        path=failure_path,
                        message=str(exc),
                        exception=exc,
                    )
                    case_result["status"] = "failed"
            if case_result["failures"]:
                case_result["status"] = "failed"
            result["cases"].append(case_result)
            del case_result

    except BaseException as exc:
        result["failures"].append(
            {
                "stage": "runner",
                "path": "runner",
                "message": str(exc),
                "exception": _exception_record(exc),
            }
        )
    finally:
        if bpy is not None:
            try:
                _reset_scene(bpy)
            except BaseException as exc:
                result["failures"].append(
                    {
                        "stage": "cleanup",
                        "path": "cleanup.scene",
                        "message": str(exc),
                        "exception": _exception_record(exc),
                    }
                )
        if temporary_root is not None:
            try:
                shutil.rmtree(temporary_root)
            except FileNotFoundError:
                pass
            except BaseException as exc:
                result["failures"].append(
                    {
                        "stage": "cleanup",
                        "path": "cleanup.files",
                        "message": str(exc),
                        "exception": _exception_record(exc),
                    }
                )
        _aggregate_result(result)
    return result


def _extract_output_argument(argv: Sequence[str]) -> str:
    arguments = _blender_script_arguments(argv)
    for index, value in enumerate(arguments):
        if value == "--output" and index + 1 < len(arguments):
            return arguments[index + 1]
        if value.startswith("--output="):
            return value.partition("=")[2]
    return ""


def main(argv: Sequence[str] | None = None) -> int:
    """CLI entry point.  A result is emitted for every runtime exception."""
    output_path = _extract_output_argument(sys.argv) if argv is None else ""
    result: dict[str, Any]
    try:
        args = parse_args(argv)
        output_path = args.output
        result = run_manifest(args.manifest, single_case=args.single_case)
    except BaseException as exc:
        result = _base_result()
        result["failures"].append(
            {
                "stage": "arguments",
                "path": "arguments",
                "message": str(exc),
                "exception": _exception_record(exc),
            }
        )
        _aggregate_result(result)
    write_succeeded = True
    if output_path:
        write_succeeded = _write_or_print_result(output_path, result)
    else:
        print(json.dumps(result, ensure_ascii=False, allow_nan=False, sort_keys=True))
    return (
        0
        if write_succeeded and result["status"] in {"passed", "skipped"}
        else 1
    )


if __name__ == "__main__":
    raise SystemExit(main())
