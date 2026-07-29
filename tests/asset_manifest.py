"""Deterministic GR2 corpus discovery, classification, and manifest I/O.

This module is the single source of truth for the parity harness corpus. It
recursively discovers GR2 files under the checkout's ``assets`` root, locates
the approved five Meshy desktop source assets via an explicit allowlist, and
stratifies game-asset GR2 models by feature buckets derived from native
semantic snapshots when the native core is available (falling back to
deterministic filename heuristics).

It produces and consumes versioned compact-JSON manifests with:

* deterministic relative paths (forward slashes, sorted),
* portable corpus-root identifiers (not absolute machine paths) in each case,
* the source corpus for every case,
* feature buckets (``mesh``, ``skeleton``, ``animation``, ``texture``,
  ``multi_model``, ``lod``), and
* expected domain counters for the nine semantic snapshot domains.

External roots that are unavailable are recorded with explicit diagnostics in
``corpus_roots`` — they are never silently omitted.  Native snapshot failures
(per-file) are distinguished from native-API-unavailable and recorded as
explicit ``classification_error`` diagnostics on the case rather than silently
downgraded to heuristic coverage.

The module is import-safe without Blender: ``bpy`` and the addon native wrapper
are imported lazily so the pure-Python test suite can exercise discovery,
selection determinism, and manifest round-tripping without a Blender process.
"""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from typing import Any, Callable, Sequence

__all__ = [
    "SCHEMA_VERSION",
    "DEFAULT_ASSETS_ROOT",
    "DEFAULT_MESHY_ROOT",
    "DEFAULT_GAME_ASSETS_ROOT",
    "MESHY_ALLOWLIST",
    "GAME_ASSETS_TARGET",
    "DOMAINS",
    "FEATURE_FLAGS",
    "CORPUS_ROOT_NAMES",
    "CorpusRoot",
    "AssetCase",
    "Manifest",
    "discover_gr2_files",
    "discover_meshy_sources",
    "classify_snapshot",
    "classify_heuristic",
    "build_manifest",
    "load_manifest",
    "save_manifest",
    "select_game_assets_stratified",
    "resolve_case_path",
    "resolve_corpus_root",
]

# ---------------------------------------------------------------------------
# Constants
# ---------------------------------------------------------------------------

SCHEMA_VERSION: int = 2

#: In-repo GR2 asset root, derived from this module's own location so the
#: default manifest and real-corpus tests exercise the checked-out corpus on
#: any clone or drive.  ``GR2_ASSETS_ROOT`` overrides it.
_DEFAULTS_DIR = os.path.dirname(os.path.abspath(__file__))


def _resolve_assets_root(start: str) -> str:
    """Resolve the checked-out ``assets`` root for the layout ``start`` is in.

    The layout is chosen by path *shape*, never by probing for whichever
    ``assets`` directory happens to exist: ``<repo>/plugins/blender/tests``
    resolves to ``<repo>/assets``, and any other location (a standalone add-on
    copy) to its own parent's ``assets``.  A wrong guess would recursively scan
    an unrelated tree, so exactly one candidate is produced — missing or not,
    it is recorded as an explicit, diagnosable corpus root.
    """
    override = os.environ.get("GR2_ASSETS_ROOT", "").strip()
    if override:
        return os.path.normpath(override)
    blender_dir = os.path.dirname(start)
    plugins_dir = os.path.dirname(blender_dir)
    in_repo_layout = (
        os.path.basename(blender_dir).lower() == "blender"
        and os.path.basename(plugins_dir).lower() == "plugins"
    )
    base = os.path.dirname(plugins_dir) if in_repo_layout else os.path.dirname(start)
    return os.path.normpath(os.path.join(base, "assets"))


DEFAULT_ASSETS_ROOT: str = _resolve_assets_root(_DEFAULTS_DIR)

#: Meshy export root (five approved OBJ/GLB/FBX source assets).  Optional and
#: machine-specific: configure it with the ``GR2_MESHY_ROOT`` environment
#: variable instead of baking a local path into the source.
DEFAULT_MESHY_ROOT: str = os.environ.get("GR2_MESHY_ROOT", "").strip()

#: External game-asset root.  Holds textures/UI; GR2 models are discovered
#: under the assets root's ``m2_*`` subtrees when this is empty.  Optional and
#: machine-specific: configure it with the ``GR2_GAME_ASSETS_ROOT``
#: environment variable.
DEFAULT_GAME_ASSETS_ROOT: str = os.environ.get("GR2_GAME_ASSETS_ROOT", "").strip()

#: The approved five Meshy desktop source filenames. Discovery restricts to
#: this allowlist so unrelated exports never enter the parity corpus.
MESHY_ALLOWLIST: tuple[str, ...] = (
    "Meshy_AI_Elemental_Thunderbird_0728212333_texture.obj",
    "Meshy_AI_Gothic_Black_Dress_0728120510_texture.glb",
    "Meshy_AI_Mireclaw_Behemoth_0728005513_texture.glb",
    "Meshy_AI_Realistic_symmetrical_0728212320_texture.glb",
    "Meshy_AI_The_object_is_a_dark__0728212327_texture.fbx",
)

#: Minimum number of unique game-asset GR2 models the selection must yield when
#: the source corpus permits it.
GAME_ASSETS_TARGET: int = 20

#: The nine semantic snapshot domains recorded as expected counters.
DOMAINS: tuple[str, ...] = (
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

#: Feature bucket flags, in canonical sorted order.
FEATURE_FLAGS: tuple[str, ...] = (
    "animation",
    "lod",
    "mesh",
    "multi_model",
    "skeleton",
    "texture",
)

#: Corpus-root identifier names used in manifests and case ``root_ref``.
CORPUS_ROOT_NAMES: tuple[str, ...] = (
    "assets",
    "meshy_desktop",
    "game_assets_external",
)

_MESHY_SOURCE_EXTENSIONS: tuple[str, ...] = (".obj", ".glb", ".fbx")

# Filenames that are almost certainly animation-only clips rather than models.
_ANIMATION_NAME_HINTS: tuple[str, ...] = (
    "run",
    "walk",
    "wait",
    "damage",
    "dead",
    "knockdown",
    "standup",
    "attack",
    "special",
    "sprint",
    "dance",
    "cycle",
)

_LOD_NAME_RE = re.compile(r"_lod[_-]?\d+", re.IGNORECASE)
_MULTI_MODEL_HINTS: tuple[str, ...] = ("crowd", "merged")

# SkeletonLodType enum values (from granny_rs::skeleton::SkeletonLodType).
# 0 = None, 1 = Estimated, 2 = Measured.  Non-zero means LOD data is present.
_SKELETON_LOD_NONE = 0


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class CorpusRoot:
    """A discovered corpus root with availability diagnostics."""

    name: str
    root: str
    available: bool
    file_count: int = 0
    diagnostic: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "root": self.root,
            "available": self.available,
            "file_count": self.file_count,
            "diagnostic": self.diagnostic,
        }


@dataclass(frozen=True)
class AssetCase:
    """One deterministic corpus entry.

    ``root_ref`` is a portable corpus-root identifier (key into
    ``Manifest.corpus_roots``).  The absolute filesystem path is resolved at
    runtime via ``resolve_case_path`` so manifests are portable across
    checkouts, drives, and operating systems.
    """

    id: str
    corpus: str
    kind: str
    root_ref: str
    relative_path: str
    feature_bucket: str
    classification_source: str
    domain_counters: dict[str, int] = field(default_factory=dict)
    classification_error: str = ""

    def to_dict(self) -> dict[str, Any]:
        result: dict[str, Any] = {
            "id": self.id,
            "corpus": self.corpus,
            "kind": self.kind,
            "root_ref": self.root_ref,
            "relative_path": self.relative_path,
            "feature_bucket": self.feature_bucket,
            "classification_source": self.classification_source,
            "domain_counters": dict(self.domain_counters),
        }
        if self.classification_error:
            result["classification_error"] = self.classification_error
        return result


@dataclass
class Manifest:
    """A versioned parity corpus manifest."""

    schema_version: int
    corpus_roots: dict[str, CorpusRoot]
    cases: list[AssetCase]
    summary: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "generated_at": self.summary.get("generated_at", ""),
            "corpus_roots": {
                name: root.to_dict() for name, root in self.corpus_roots.items()
            },
            "cases": [case.to_dict() for case in self.cases],
            "summary": self.summary,
        }


# ---------------------------------------------------------------------------
# Discovery
# ---------------------------------------------------------------------------


def _to_forward_slashes(path: str) -> str:
    """Normalize a path to forward slashes for portable manifest storage."""
    return path.replace(os.sep, "/").replace("\\", "/")


def discover_gr2_files(root: str) -> list[str]:
    """Recursively and deterministically discover ``*.gr2`` files under root.

    Returns absolute paths sorted by their forward-slash relative path so the
    ordering is stable across platforms and drives.
    """
    if not root or not os.path.isdir(root):
        return []

    found: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if name.lower().endswith(".gr2"):
                found.append(os.path.join(dirpath, name))

    # Sort by relative forward-slash path for deterministic, portable order.
    found.sort(key=lambda p: _to_forward_slashes(os.path.relpath(p, root)))
    return found


def discover_meshy_sources(root: str) -> list[str]:
    """Discover the approved Meshy desktop source assets.

    Only filenames in :data:`MESHY_ALLOWLIST` are accepted, so unrelated
    exports never enter the parity corpus.  Returns absolute paths sorted by
    relative path.  Missing allowlist entries are silently absent here; the
    manifest builder records them as diagnostics.
    """
    if not root or not os.path.isdir(root):
        return []

    allowset = {name.lower() for name in MESHY_ALLOWLIST}
    found: list[str] = []
    for dirpath, _dirnames, filenames in os.walk(root):
        for name in filenames:
            if name.lower() not in allowset:
                continue
            found.append(os.path.join(dirpath, name))

    found.sort(key=lambda p: _to_forward_slashes(os.path.relpath(p, root)))
    return found


def _probe_corpus_root(name: str, root: str, file_count: int, available: bool,
                       diagnostic: str = "") -> CorpusRoot:
    return CorpusRoot(
        name=name,
        root=root,
        available=available,
        file_count=file_count,
        diagnostic=diagnostic,
    )


# ---------------------------------------------------------------------------
# Feature classification
# ---------------------------------------------------------------------------


def _empty_counters() -> dict[str, int]:
    return {domain: 0 for domain in DOMAINS}


def _count_domain(snapshot: dict[str, Any], domain: str) -> int:
    value = snapshot.get(domain)
    if isinstance(value, list):
        return len(value)
    if isinstance(value, dict):
        return len(value)
    if isinstance(value, int):
        return value
    return 0


def classify_snapshot(snapshot: dict[str, Any]) -> tuple[str, dict[str, int]]:
    """Classify a native semantic snapshot into a feature bucket + counters.

    The bucket is a ``+``-joined sorted set of feature flags. Counters cover
    the nine semantic domains.  LOD is detected from native semantic fields
    (skeleton ``lod_type`` and track-group ``transform_lod_errors``), not
    filename patterns.
    """
    counters = {domain: _count_domain(snapshot, domain) for domain in DOMAINS}

    flags: set[str] = set()
    if counters["meshes"] > 0:
        flags.add("mesh")
    if counters["skeletons"] > 0:
        flags.add("skeleton")
    if counters["animations"] > 0:
        flags.add("animation")
    if counters["textures"] > 0:
        flags.add("texture")
    if counters["models"] > 1:
        flags.add("multi_model")
    if _snapshot_has_lod(snapshot):
        flags.add("lod")

    bucket = _format_bucket(flags)
    return bucket, counters


def _snapshot_has_lod(snapshot: dict[str, Any]) -> bool:
    """Detect LOD presence from native semantic fields.

    Inspects skeleton ``lod_type`` (non-zero = LOD data present) and
    track-group ``transform_lod_errors`` (non-empty = LOD data present).
    Falls back to model/mesh name patterns only as a secondary signal.
    """
    # --- Skeleton LOD type --------------------------------------------------
    skeletons = snapshot.get("skeletons")
    if isinstance(skeletons, list):
        for skel in skeletons:
            if not isinstance(skel, dict):
                continue
            lod_type = skel.get("lod_type")
            if isinstance(lod_type, int) and lod_type != _SKELETON_LOD_NONE:
                return True
            # Bones with non-default lod_error also indicate LOD data.
            bones = skel.get("bones")
            if isinstance(bones, list):
                for bone in bones:
                    if not isinstance(bone, dict):
                        continue
                    lod_error = bone.get("lod_error")
                    if isinstance(lod_error, (int, float)) and lod_error >= 0.0:
                        return True

    # --- Track-group transform LOD errors ----------------------------------
    track_groups = snapshot.get("track_groups")
    if isinstance(track_groups, list):
        for group in track_groups:
            if not isinstance(group, dict):
                continue
            lod_errors = group.get("transform_lod_errors")
            if isinstance(lod_errors, list) and len(lod_errors) > 0:
                return True

    # --- Secondary: name pattern (catches LOD data without semantic fields) -
    for key in ("models", "meshes"):
        entries = snapshot.get(key)
        if not isinstance(entries, list):
            continue
        for entry in entries:
            if not isinstance(entry, dict):
                continue
            name = entry.get("name")
            if isinstance(name, str) and _LOD_NAME_RE.search(name):
                return True
    return False


def classify_heuristic(relative_path: str) -> tuple[str, dict[str, int]]:
    """Classify a GR2 file by deterministic filename/path heuristics.

    Used when the native semantic snapshot is unavailable. Counters are left
    empty (the native core owns binary/coordinate rules); the bucket still
    captures structural intent for stratified selection.
    """
    rel = _to_forward_slashes(relative_path).lower()
    name = os.path.basename(rel)
    stem = os.path.splitext(name)[0]

    flags: set[str] = set()

    # Every GR2 is assumed to carry mesh geometry.
    flags.add("mesh")

    if "skeleton" in rel or _looks_like_model(stem):
        flags.add("skeleton")

    if any(hint in stem for hint in _ANIMATION_NAME_HINTS) or "phase_matched" in rel:
        flags.add("animation")

    if "texture" in stem or "s3tc" in stem or "ycocg" in stem:
        flags.add("texture")

    if any(hint in rel for hint in _MULTI_MODEL_HINTS) or "crowd" in rel:
        flags.add("multi_model")

    if _LOD_NAME_RE.search(stem):
        flags.add("lod")

    return _format_bucket(flags), _empty_counters()


def _looks_like_model(stem: str) -> bool:
    """Heuristic: a stem that is not an animation clip likely carries a skeleton."""
    if any(hint in stem for hint in _ANIMATION_NAME_HINTS):
        return False
    # Pure numeric stems (e.g. "00", "34_1") are animation clips in game corpora.
    if re.fullmatch(r"[0-9_]+", stem):
        return False
    return True


def _format_bucket(flags: set[str]) -> str:
    return "+".join(flag for flag in FEATURE_FLAGS if flag in flags)


# ---------------------------------------------------------------------------
# Native snapshot loading (lazy, Blender-optional)
# ---------------------------------------------------------------------------

# Sentinel for "native API unavailable" (no bpy / no loader function).
_NATIVE_UNAVAILABLE = "native_unavailable"


def _load_native_snapshot(filepath: str) -> tuple[dict[str, Any] | None, str]:
    """Load a native semantic snapshot.

    Returns ``(snapshot, status)`` where status is:

    * ``""`` (empty) — success, ``snapshot`` is a dict.
    * ``"native_unavailable"`` — the native API is not present (no bpy or no
      ``load_semantic_snapshot`` binding).  Caller should fall back to
      heuristic classification.
    * any other non-empty string — the native API was present but rejected
      this file.  Caller must record an explicit classification error rather
      than silently downgrading to heuristic.
    """
    try:
        import bpy  # noqa: F401  — ensures we are inside Blender
        from BlenderGR2rs import gr2_native  # type: ignore
    except Exception:
        return None, _NATIVE_UNAVAILABLE

    try:
        if not gr2_native.initialize():
            return None, "native library failed to initialize"
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return None, f"native library initialization failed: {exc}"

    loader: Callable[[str], tuple[dict[str, Any] | None, str]] | None = getattr(
        gr2_native, "load_semantic_snapshot", None
    )
    if loader is None:
        return None, _NATIVE_UNAVAILABLE
    snapshot, message = loader(filepath)
    if snapshot is None:
        return None, message or "native semantic snapshot failed"
    return snapshot, ""


# ---------------------------------------------------------------------------
# Selection
# ---------------------------------------------------------------------------


def select_game_assets_stratified(
    cases: Sequence[AssetCase], target: int = GAME_ASSETS_TARGET
) -> list[AssetCase]:
    """Select at least ``target`` unique game-asset cases, stratified by bucket.

    Selection is deterministic: cases are sorted by relative path, then
    round-robined across feature buckets (sorted) so every bucket contributes
    before any bucket contributes a second entry. Returns exactly ``target``
    entries when the source permits, otherwise all available game-asset cases.
    """
    game_assets = [case for case in cases if case.corpus == "game_assets"]
    if len(game_assets) <= target:
        return list(game_assets)

    # Deterministic ordering.
    ordered = sorted(game_assets, key=lambda c: c.relative_path)

    # Group by feature bucket, buckets sorted for stable round-robin order.
    by_bucket: dict[str, list[AssetCase]] = {}
    for case in ordered:
        by_bucket.setdefault(case.feature_bucket, []).append(case)
    bucket_order = sorted(by_bucket.keys())

    selected: list[AssetCase] = []
    seen_ids: set[str] = set()
    indices: dict[str, int] = {bucket: 0 for bucket in bucket_order}

    while len(selected) < target:
        progressed = False
        for bucket in bucket_order:
            if len(selected) >= target:
                break
            pool = by_bucket[bucket]
            idx = indices[bucket]
            if idx >= len(pool):
                continue
            case = pool[idx]
            indices[bucket] = idx + 1
            if case.id not in seen_ids:
                seen_ids.add(case.id)
                selected.append(case)
                progressed = True
        if not progressed:
            break

    return selected


# ---------------------------------------------------------------------------
# Manifest construction
# ---------------------------------------------------------------------------

# Corpus routing prefixes (lowercased) for case-insensitive matching.
_GR2_BASE_PREFIX = "gr2_base/"
_GAME_ASSETS_PREFIXES = ("m2_n2/", "m2_o/")


def _route_gr2_case(rel: str) -> str | None:
    """Route a GR2 relative path to a corpus name, case-insensitively.

    Returns ``"gr2_base"``, ``"game_assets"``, or ``None`` (unrouted).
    """
    rel_lower = rel.lower()
    if rel_lower.startswith(_GR2_BASE_PREFIX):
        return "gr2_base"
    for prefix in _GAME_ASSETS_PREFIXES:
        if rel_lower.startswith(prefix):
            return "game_assets"
    return None


def _build_gr2_cases(
    gr2_files: list[str],
    root: str,
    root_ref: str,
    classify: Callable[[str, str], tuple[str, dict[str, int], str, str]],
) -> list[AssetCase]:
    """Build gr2_base and game_assets cases from discovered GR2 files.

    ``classify`` returns ``(bucket, counters, source, error)``.  When
    ``error`` is non-empty the case records it as a ``classification_error``
    rather than silently downgrading.
    """
    cases: list[AssetCase] = []
    for absolute in gr2_files:
        rel = _to_forward_slashes(os.path.relpath(absolute, root))
        corpus = _route_gr2_case(rel)
        if corpus is None:
            continue
        bucket, counters, source, error = classify(absolute, rel)
        case_id = rel if corpus == "gr2_base" else f"{corpus}/{rel}"
        cases.append(
            AssetCase(
                id=case_id,
                corpus=corpus,
                kind="gr2",
                root_ref=root_ref,
                relative_path=rel,
                feature_bucket=bucket,
                classification_source=source,
                domain_counters=counters,
                classification_error=error,
            )
        )
    return cases


def _build_meshy_cases(
    sources: list[str], root: str, root_ref: str
) -> list[AssetCase]:
    """Build meshy_desktop cases from allowlisted source files."""
    cases: list[AssetCase] = []
    for absolute in sources:
        rel = _to_forward_slashes(os.path.relpath(absolute, root))
        cases.append(
            AssetCase(
                id=f"meshy_desktop/{rel}",
                corpus="meshy_desktop",
                kind="source",
                root_ref=root_ref,
                relative_path=rel,
                feature_bucket="",
                classification_source="heuristic",
                domain_counters={},
            )
        )
    return cases


def _classify_with_native_or_heuristic(
    absolute: str, rel: str
) -> tuple[str, dict[str, int], str, str]:
    """Classify using native snapshot when available, heuristic as fallback.

    Distinguishes "native API unavailable" (legitimate heuristic fallback)
    from "native snapshot failed for this file" (explicit error recorded).
    """
    snapshot, status = _load_native_snapshot(absolute)
    if snapshot is not None:
        bucket, counters = classify_snapshot(snapshot)
        return bucket, counters, "native_snapshot", ""
    if status == _NATIVE_UNAVAILABLE:
        bucket, counters = classify_heuristic(rel)
        return bucket, counters, "heuristic", ""
    # Native API was present but rejected this file — record explicit error.
    bucket, counters = classify_heuristic(rel)
    return bucket, counters, "heuristic", status


def build_manifest(
    *,
    assets_root: str = DEFAULT_ASSETS_ROOT,
    meshy_root: str = DEFAULT_MESHY_ROOT,
    game_assets_root: str = DEFAULT_GAME_ASSETS_ROOT,
    game_assets_target: int = GAME_ASSETS_TARGET,
    classify: Callable[[str, str], tuple[str, dict[str, int], str, str]] | None = None,
    generated_at: str = "",
) -> Manifest:
    """Build a deterministic parity corpus manifest.

    ``classify`` defaults to native-snapshot-first with heuristic fallback.
    Pass a custom classifier for tests or when the native core is known absent.

    Cases store ``root_ref`` (a portable corpus-root identifier) instead of
    absolute machine paths.  Use :func:`resolve_case_path` to resolve the
    absolute path at runtime from the manifest's ``corpus_roots``.
    """
    if classify is None:
        classify = _classify_with_native_or_heuristic

    # --- Corpus root probes -------------------------------------------------
    gr2_files = discover_gr2_files(assets_root)
    assets_root_norm = os.path.normpath(assets_root)
    assets_available = os.path.isdir(assets_root_norm) and len(gr2_files) > 0
    assets_diagnostic = "" if assets_available else (
        "assets root not found or contains no .gr2 files"
    )
    corpus_roots: dict[str, CorpusRoot] = {
        "assets": _probe_corpus_root(
            "assets", assets_root_norm, len(gr2_files),
            assets_available, assets_diagnostic,
        ),
    }

    # --- gr2_base + game-asset cases (from assets root) --------------------
    gr2_cases = _build_gr2_cases(gr2_files, assets_root_norm, "assets", classify)
    game_assets_candidates = [c for c in gr2_cases if c.corpus == "game_assets"]
    gr2_base_cases = [c for c in gr2_cases if c.corpus == "gr2_base"]

    # --- Meshy sources ------------------------------------------------------
    meshy_root_norm = os.path.normpath(meshy_root) if meshy_root else ""
    meshy_sources = discover_meshy_sources(meshy_root_norm)
    meshy_available = (
        bool(meshy_root_norm)
        and os.path.isdir(meshy_root_norm)
        and len(meshy_sources) > 0
    )
    # Build explicit diagnostics for missing allowlist entries.
    discovered_names = {os.path.basename(p) for p in meshy_sources}
    missing = [
        name for name in MESHY_ALLOWLIST
        if name not in discovered_names
    ]
    if not meshy_root_norm:
        meshy_diagnostic = (
            "Meshy source root not configured; set GR2_MESHY_ROOT to include it"
        )
    elif not meshy_available:
        meshy_diagnostic = (
            "Meshy source root not found or contains no approved source assets"
        )
    elif missing:
        meshy_diagnostic = (
            f"missing {len(missing)} of {len(MESHY_ALLOWLIST)} approved Meshy "
            f"assets: {', '.join(missing)}"
        )
    else:
        meshy_diagnostic = ""
    corpus_roots["meshy_desktop"] = _probe_corpus_root(
        "meshy_desktop", meshy_root_norm, len(meshy_sources),
        meshy_available and not missing,
        meshy_diagnostic,
    )
    meshy_cases = _build_meshy_cases(meshy_sources, meshy_root_norm, "meshy_desktop")

    # --- External game-asset root ------------------------------------------
    game_assets_root_norm = (
        os.path.normpath(game_assets_root) if game_assets_root else ""
    )
    game_assets_external_gr2 = discover_gr2_files(game_assets_root_norm)
    game_assets_external_available = bool(game_assets_root_norm) and os.path.isdir(
        game_assets_root_norm
    )
    game_assets_external_diagnostic: str
    if not game_assets_root_norm:
        game_assets_external_diagnostic = (
            "external game-asset root not configured; "
            "set GR2_GAME_ASSETS_ROOT to include it"
        )
    elif not game_assets_external_available:
        game_assets_external_diagnostic = "external game-asset root not found"
    elif len(game_assets_external_gr2) == 0:
        game_assets_external_diagnostic = (
            "external game-asset root contains 0 .gr2 files; "
            "game-asset GR2 models sourced from assets/m2_* instead"
        )
    else:
        game_assets_external_diagnostic = ""
    corpus_roots["game_assets_external"] = _probe_corpus_root(
        "game_assets_external", game_assets_root_norm, len(game_assets_external_gr2),
        game_assets_external_available and len(game_assets_external_gr2) > 0,
        game_assets_external_diagnostic,
    )

    # --- Stratified game-asset selection -----------------------------------
    game_assets_selected = select_game_assets_stratified(game_assets_candidates, game_assets_target)
    game_assets_source_permits = len(game_assets_candidates) >= game_assets_target

    # --- Assemble cases in deterministic order -----------------------------
    cases = (
        sorted(gr2_base_cases, key=lambda c: c.relative_path)
        + sorted(game_assets_selected, key=lambda c: c.relative_path)
        + sorted(meshy_cases, key=lambda c: c.relative_path)
    )

    # --- Summary -----------------------------------------------------------
    by_corpus: dict[str, int] = {}
    by_bucket: dict[str, int] = {}
    classification_errors = 0
    native_count = 0
    for case in cases:
        by_corpus[case.corpus] = by_corpus.get(case.corpus, 0) + 1
        by_bucket[case.feature_bucket] = by_bucket.get(case.feature_bucket, 0) + 1
        if case.classification_error:
            classification_errors += 1
        if case.classification_source == "native_snapshot":
            native_count += 1

    summary: dict[str, Any] = {
        "generated_at": generated_at,
        "total_cases": len(cases),
        "by_corpus": dict(sorted(by_corpus.items())),
        "by_feature_bucket": dict(sorted(by_bucket.items())),
        "game_assets_target": game_assets_target,
        "game_assets_unique_count": len(game_assets_selected),
        "game_assets_source_permits": game_assets_source_permits,
        "game_assets_available_candidates": len(game_assets_candidates),
        "native_snapshot_count": native_count,
        "classification_error_count": classification_errors,
    }

    return Manifest(
        schema_version=SCHEMA_VERSION,
        corpus_roots=corpus_roots,
        cases=cases,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# Manifest I/O
# ---------------------------------------------------------------------------


def save_manifest(manifest: Manifest, path: str) -> None:
    """Write a compact-JSON manifest to ``path``."""
    os.makedirs(os.path.dirname(os.path.abspath(path)) or ".", exist_ok=True)
    with open(path, "w", encoding="utf-8") as handle:
        json.dump(manifest.to_dict(), handle, ensure_ascii=False, separators=(",", ":"))
        handle.write("\n")


def _case_from_dict(data: dict[str, Any]) -> AssetCase:
    return AssetCase(
        id=data["id"],
        corpus=data["corpus"],
        kind=data["kind"],
        root_ref=data.get("root_ref", data.get("root", "")),
        relative_path=data["relative_path"],
        feature_bucket=data.get("feature_bucket", ""),
        classification_source=data.get("classification_source", "heuristic"),
        domain_counters=dict(data.get("domain_counters", {})),
        classification_error=data.get("classification_error", ""),
    )


def _root_from_dict(name: str, data: dict[str, Any]) -> CorpusRoot:
    return CorpusRoot(
        name=name,
        root=data["root"],
        available=bool(data.get("available", False)),
        file_count=int(data.get("file_count", 0)),
        diagnostic=data.get("diagnostic", ""),
    )


def load_manifest(path: str) -> Manifest:
    """Read a versioned JSON manifest from ``path``."""
    with open(path, "r", encoding="utf-8") as handle:
        data = json.load(handle)

    schema_version = int(data.get("schema_version", 0))
    if schema_version != SCHEMA_VERSION:
        raise ValueError(
            f"unsupported manifest schema_version {schema_version}; "
            f"expected {SCHEMA_VERSION}"
        )

    corpus_roots: dict[str, CorpusRoot] = {
        name: _root_from_dict(name, root_data)
        for name, root_data in data.get("corpus_roots", {}).items()
    }
    cases = [_case_from_dict(case_data) for case_data in data.get("cases", [])]
    summary = data.get("summary", {})
    summary.setdefault("generated_at", data.get("generated_at", ""))

    return Manifest(
        schema_version=schema_version,
        corpus_roots=corpus_roots,
        cases=cases,
        summary=summary,
    )


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def resolve_corpus_root(root_ref: str, corpus_roots: dict[str, CorpusRoot]) -> str:
    """Resolve a portable ``root_ref`` to an absolute filesystem path."""
    if root_ref not in corpus_roots:
        raise KeyError(f"unknown corpus root reference: {root_ref!r}")
    return corpus_roots[root_ref].root


def resolve_case_path(
    case: AssetCase, corpus_roots: dict[str, CorpusRoot] | None = None
) -> str:
    """Resolve a case to its absolute filesystem path.

    When ``corpus_roots`` is provided (the typical runtime path), the case's
    ``root_ref`` is resolved from the manifest's corpus-root table.  Otherwise
    falls back to ``case.root_ref`` treated as a literal path (for backward
    compatibility with older manifests that stored absolute paths in ``root``).
    """
    if corpus_roots is not None:
        root = resolve_corpus_root(case.root_ref, corpus_roots)
    else:
        root = case.root_ref
    return os.path.normpath(os.path.join(root, case.relative_path))
