"""Pure-Python tests for the deterministic asset manifest.

These tests run without Blender or the native core. They exercise recursive
discovery, deterministic ordering, every ``gr2_base`` GR2, the approved five
Meshy desktop sources, stratified >=20 game-asset selection, feature classification
(native semantic LOD, case-insensitive routing), manifest round-tripping with
portable corpus-root identifiers, and explicit diagnostics for unavailable
roots and native snapshot failures.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from typing import Any

# Import the module under test in a way that works both when run directly
# (``python test_asset_manifest.py`` from the tests dir) and when run as a
# package module (``python -m plugins.blender.tests.test_asset_manifest``
# from the repo root). The package path resolves first; the sys.path shim
# covers the direct-script case.
try:
    from plugins.blender.tests import asset_manifest as am  # type: ignore  # noqa: E402
except ImportError:
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import asset_manifest as am  # type: ignore  # noqa: E402


# ---------------------------------------------------------------------------
# Test fixtures
# ---------------------------------------------------------------------------


def _build_fake_assets(root: str) -> None:
    """Create a miniature mirror of the real assets tree under root."""
    gr2_base = [
        "gr2_base/GrannyRocks.gr2",
        "gr2_base/attachment/baton.gr2",
        "gr2_base/attachment/cape.gr2",
        "gr2_base/bare_pixo_mesh.gr2",
        "gr2_base/crowd_scene/reference.gr2",
        "gr2_base/crowd_scene/run_fast.gr2",
        "gr2_base/crowd_scene/walk_slow.gr2",
        "gr2_base/extended_data/lights_and_camera.gr2",
        "gr2_base/gryphon.gr2",
        "gr2_base/gstate/ares_merged.gr2",
        "gr2_base/gstate/sedna.gr2",
        "gr2_base/phase_matched/model.gr2",
        "gr2_base/phase_matched/run_fast.gr2",
        "gr2_base/pixo_dance.gr2",
        "gr2_base/pixo_run.gr2",
        "gr2_base/pixo_run_walk.gr2",
        "gr2_base/run_cycle_fast.gr2",
        "gr2_base/run_cycle_slow.gr2",
        "gr2_base/s3tc_texture.gr2",
        "gr2_base/s3tc_texture_compressed.gr2",
        "gr2_base/walk_cycle_fast.gr2",
        "gr2_base/walk_cycle_slow.gr2",
        "gr2_base/ycocg_texture.gr2",
    ]
    game_assets = [
        "m2_n2/12zi_dragon_boss/12zi_dragon_boss.gr2",
        "m2_n2/12zi_dragon_boss/front_damage.gr2",
        "m2_n2/12zi_dragon_boss/front_dead.gr2",
        "m2_n2/12zi_dragon_boss/front_knockdown.gr2",
        "m2_n2/12zi_dragon_boss/front_standup.gr2",
        "m2_n2/12zi_dragon_boss/normal_attack1.gr2",
        "m2_n2/12zi_dragon_boss/normal_attack2.gr2",
        "m2_n2/12zi_dragon_boss/run.gr2",
        "m2_n2/12zi_dragon_boss/special_attack1.gr2",
        "m2_n2/12zi_dragon_boss/special_attack2.gr2",
        "m2_n2/12zi_dragon_boss/special_attack3.gr2",
        "m2_n2/12zi_dragon_boss/wait.gr2",
        "m2_n2/blue_dragon/00.gr2",
        "m2_n2/blue_dragon/00_1.gr2",
        "m2_n2/blue_dragon/03.gr2",
        "m2_n2/blue_dragon/20.gr2",
        "m2_n2/blue_dragon/24.gr2",
        "m2_n2/blue_dragon/25.gr2",
        "m2_n2/blue_dragon/26.gr2",
        "m2_n2/blue_dragon/27.gr2",
        "m2_n2/blue_dragon/28.gr2",
        "m2_n2/blue_dragon/30.gr2",
        "m2_n2/blue_dragon/30_1.gr2",
        "m2_n2/blue_dragon/31.gr2",
        "m2_n2/blue_dragon/34.gr2",
        "m2_n2/blue_dragon/34_1.gr2",
        "m2_n2/blue_dragon/37.gr2",
        "m2_n2/blue_dragon/blue_dragon.gr2",
        "m2_n2/blue_dragon/blue_dragon_gold.gr2",
        "m2_n2/blue_dragon/blue_dragon_purple.gr2",
        "m2_n2/blue_dragon/blue_dragon_red.gr2",
        "m2_o/12zi_dragon_boss/12zi_dragon_boss.gr2",
        "m2_o/12zi_dragon_boss/run.gr2",
        "m2_o/12zi_dragon_boss/wait.gr2",
        "m2_o/blue_dragon/blue_dragon.gr2",
        "m2_o/blue_dragon/blue_dragon_lod_01.gr2",
        "m2_o/warrior_4-1.gr2",
    ]
    for rel in gr2_base + game_assets:
        full = os.path.join(root, rel.replace("/", os.sep))
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "wb") as handle:
            handle.write(b"GR2-stub")


def _build_fake_meshy(root: str) -> None:
    """Create the approved five Meshy desktop source assets under root."""
    # Exactly the allowlist, plus extra files that must be excluded.
    files = list(am.MESHY_ALLOWLIST) + [
        "Meshy_AI_Elemental_Thunderbird_0728212333_texture.mtl",
        "Meshy_AI_Elemental_Thunderbird_0728212333_texture.png",
        "Unrelated_Export.obj",
    ]
    os.makedirs(root, exist_ok=True)
    for name in files:
        with open(os.path.join(root, name), "wb") as handle:
            handle.write(b"meshy-stub")


def _heuristic_classifier(absolute: str, rel: str) -> tuple[str, dict[str, int], str, str]:
    """Deterministic classifier that never touches the native core."""
    bucket, counters = am.classify_heuristic(rel)
    return bucket, counters, "heuristic", ""


def _native_fail_classifier(absolute: str, rel: str) -> tuple[str, dict[str, int], str, str]:
    """Simulates native API present but per-file snapshot failure."""
    bucket, counters = am.classify_heuristic(rel)
    return bucket, counters, "heuristic", "native semantic snapshot failed: simulated"


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestDiscovery(unittest.TestCase):
    def test_discover_gr2_files_recursive_and_sorted(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            _build_fake_assets(root)
            files = am.discover_gr2_files(root)
            rels = [am._to_forward_slashes(os.path.relpath(f, root)) for f in files]
            # Recursive: picks up nested files.
            self.assertIn("gr2_base/attachment/baton.gr2", rels)
            self.assertIn("m2_n2/blue_dragon/blue_dragon.gr2", rels)
            # Sorted by relative path.
            self.assertEqual(rels, sorted(rels))
            # Only .gr2 files.
            self.assertTrue(all(r.endswith(".gr2") for r in rels))

    def test_discover_gr2_files_missing_root(self) -> None:
        self.assertEqual(am.discover_gr2_files(os.path.join("no", "such", "path")), [])

    def test_discover_meshy_sources_allowlist_only(self) -> None:
        with tempfile.TemporaryDirectory() as root:
            _build_fake_meshy(root)
            sources = am.discover_meshy_sources(root)
            # Exactly the five approved assets — no extras.
            self.assertEqual(len(sources), 5)
            names = sorted(os.path.basename(s) for s in sources)
            self.assertEqual(names, sorted(am.MESHY_ALLOWLIST))
            # No .mtl, .png, or unrelated exports.
            self.assertFalse(any(s.endswith(".mtl") for s in sources))
            self.assertFalse(any(s.endswith(".png") for s in sources))
            self.assertFalse(any("Unrelated" in s for s in sources))

    def test_discover_meshy_sources_missing_root(self) -> None:
        self.assertEqual(am.discover_meshy_sources(os.path.join("no", "such", "meshy")), [])


class TestHeuristicClassification(unittest.TestCase):
    def test_model_file_has_mesh_and_skeleton(self) -> None:
        bucket, _ = am.classify_heuristic("gr2_base/GrannyRocks.gr2")
        flags = set(bucket.split("+")) if bucket else set()
        self.assertIn("mesh", flags)
        self.assertIn("skeleton", flags)

    def test_animation_clip_has_animation_flag(self) -> None:
        bucket, _ = am.classify_heuristic("m2_n2/12zi_dragon_boss/run.gr2")
        flags = set(bucket.split("+")) if bucket else set()
        self.assertIn("animation", flags)

    def test_texture_file_has_texture_flag(self) -> None:
        bucket, _ = am.classify_heuristic("gr2_base/s3tc_texture.gr2")
        flags = set(bucket.split("+")) if bucket else set()
        self.assertIn("texture", flags)

    def test_lod_file_has_lod_flag(self) -> None:
        bucket, _ = am.classify_heuristic("m2_o/blue_dragon/blue_dragon_lod_01.gr2")
        flags = set(bucket.split("+")) if bucket else set()
        self.assertIn("lod", flags)

    def test_crowd_scene_has_multi_model(self) -> None:
        bucket, _ = am.classify_heuristic("gr2_base/crowd_scene/run_fast.gr2")
        flags = set(bucket.split("+")) if bucket else set()
        self.assertIn("multi_model", flags)

    def test_bucket_flags_are_sorted(self) -> None:
        bucket, _ = am.classify_heuristic("gr2_base/crowd_scene/run_fast.gr2")
        flags = bucket.split("+")
        self.assertEqual(flags, sorted(flags))

    def test_heuristic_counters_empty(self) -> None:
        _, counters = am.classify_heuristic("gr2_base/GrannyRocks.gr2")
        self.assertEqual(counters, {domain: 0 for domain in am.DOMAINS})


class TestSnapshotClassification(unittest.TestCase):
    def test_classify_snapshot_counts_domains(self) -> None:
        snapshot: dict[str, Any] = {
            "textures": [{"name": "t1"}, {"name": "t2"}],
            "materials": [{}],
            "skeletons": [{}],
            "vertex_datas": [{}, {}, {}],
            "tri_topologies": [{}],
            "meshes": [{}, {}],
            "models": [{}],
            "track_groups": [],
            "animations": [{}, {}, {}, {}],
        }
        bucket, counters = am.classify_snapshot(snapshot)
        self.assertEqual(counters["textures"], 2)
        self.assertEqual(counters["meshes"], 2)
        self.assertEqual(counters["animations"], 4)
        self.assertEqual(counters["models"], 1)
        flags = set(bucket.split("+"))
        self.assertIn("mesh", flags)
        self.assertIn("skeleton", flags)
        self.assertIn("animation", flags)
        self.assertIn("texture", flags)
        self.assertNotIn("multi_model", flags)

    def test_classify_snapshot_multi_model(self) -> None:
        snapshot = {"models": [{}, {}], "meshes": [{}]}
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertIn("multi_model", bucket)

    def test_classify_snapshot_lod_from_skeleton_lod_type(self) -> None:
        snapshot = {
            "skeletons": [{"lod_type": 1, "bones": []}],
            "models": [{"name": "model"}],
            "meshes": [],
        }
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertIn("lod", bucket)

    def test_classify_snapshot_lod_from_bone_lod_error(self) -> None:
        snapshot = {
            "skeletons": [{"lod_type": 0, "bones": [{"lod_error": 0.5}]}],
            "models": [{"name": "model"}],
            "meshes": [],
        }
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertIn("lod", bucket)

    def test_classify_snapshot_lod_from_track_group(self) -> None:
        snapshot = {
            "track_groups": [{"transform_lod_errors": [1.0, 0.5]}],
            "models": [{"name": "model"}],
            "meshes": [],
        }
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertIn("lod", bucket)

    def test_classify_snapshot_lod_from_name_secondary(self) -> None:
        snapshot = {"models": [{"name": "blue_dragon_lod_01"}], "meshes": []}
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertIn("lod", bucket)

    def test_classify_snapshot_no_lod_when_no_data(self) -> None:
        snapshot = {
            "skeletons": [{"lod_type": 0, "bones": [{"lod_error": -1.0}]}],
            "track_groups": [{"transform_lod_errors": []}],
            "models": [{"name": "model"}],
            "meshes": [],
        }
        bucket, _ = am.classify_snapshot(snapshot)
        self.assertNotIn("lod", bucket)

    def test_classify_snapshot_empty(self) -> None:
        bucket, counters = am.classify_snapshot({})
        self.assertEqual(bucket, "")
        self.assertEqual(counters, {domain: 0 for domain in am.DOMAINS})


class TestStratifiedSelection(unittest.TestCase):
    def _make_game_assets_cases(self, n: int) -> list[am.AssetCase]:
        return [
            am.AssetCase(
                id=f"game_assets/m2_n2/blue_dragon/{i:02d}.gr2",
                corpus="game_assets",
                kind="gr2",
                root_ref="assets",
                relative_path=f"m2_n2/blue_dragon/{i:02d}.gr2",
                feature_bucket=("animation" if i % 2 else "mesh+skeleton"),
                classification_source="heuristic",
                domain_counters={},
            )
            for i in range(n)
        ]

    def test_select_returns_target_when_source_permits(self) -> None:
        cases = self._make_game_assets_cases(40)
        selected = am.select_game_assets_stratified(cases, target=20)
        self.assertEqual(len(selected), 20)

    def test_select_returns_all_when_insufficient(self) -> None:
        cases = self._make_game_assets_cases(10)
        selected = am.select_game_assets_stratified(cases, target=20)
        self.assertEqual(len(selected), 10)

    def test_select_unique_ids(self) -> None:
        cases = self._make_game_assets_cases(30)
        selected = am.select_game_assets_stratified(cases, target=20)
        ids = [c.id for c in selected]
        self.assertEqual(len(ids), len(set(ids)))

    def test_select_deterministic(self) -> None:
        cases = self._make_game_assets_cases(40)
        first = am.select_game_assets_stratified(cases, target=20)
        second = am.select_game_assets_stratified(cases, target=20)
        self.assertEqual([c.id for c in first], [c.id for c in second])

    def test_select_stratified_across_buckets(self) -> None:
        cases = self._make_game_assets_cases(40)
        selected = am.select_game_assets_stratified(cases, target=20)
        buckets = {c.feature_bucket for c in selected}
        # Both buckets should be represented in a stratified selection.
        self.assertIn("animation", buckets)
        self.assertIn("mesh+skeleton", buckets)


class TestManifestBuild(unittest.TestCase):
    def test_build_manifest_full_fake_corpus(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )

            # gr2_base: all 23 fake gr2_base files.
            gr2_base = [c for c in manifest.cases if c.corpus == "gr2_base"]
            self.assertEqual(len(gr2_base), 23)

            # Game assets: >=20 unique when source permits (36 fake candidates).
            game_assets = [c for c in manifest.cases if c.corpus == "game_assets"]
            self.assertGreaterEqual(len(game_assets), 20)
            self.assertEqual(len({c.id for c in game_assets}), len(game_assets))

            # Meshy: exactly the five approved source assets.
            meshy_cases = [c for c in manifest.cases if c.corpus == "meshy_desktop"]
            self.assertEqual(len(meshy_cases), 5)
            self.assertTrue(all(c.kind == "source" for c in meshy_cases))

            # Unavailable external game-asset root has explicit diagnostics.
            ext = manifest.corpus_roots["game_assets_external"]
            self.assertFalse(ext.available)
            self.assertNotEqual(ext.diagnostic, "")

    def test_build_manifest_deterministic(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            kwargs = dict(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            m1 = am.build_manifest(**kwargs)
            m2 = am.build_manifest(**kwargs)
            self.assertEqual([c.id for c in m1.cases], [c.id for c in m2.cases])

    def test_build_manifest_summary_counts(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            self.assertEqual(manifest.summary["total_cases"], len(manifest.cases))
            self.assertEqual(manifest.summary["by_corpus"]["gr2_base"], 23)
            self.assertEqual(manifest.summary["by_corpus"]["meshy_desktop"], 5)
            self.assertGreaterEqual(manifest.summary["game_assets_unique_count"], 20)
            self.assertTrue(manifest.summary["game_assets_source_permits"])

    def test_build_manifest_case_ids_unique(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            ids = [c.id for c in manifest.cases]
            self.assertEqual(len(ids), len(set(ids)))

    def test_build_manifest_relative_paths_forward_slash(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            for case in manifest.cases:
                self.assertNotIn("\\", case.relative_path)

    def test_build_manifest_portable_root_ref(self) -> None:
        """Cases store portable root_ref, not absolute machine paths."""
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            for case in manifest.cases:
                self.assertIn(case.root_ref, am.CORPUS_ROOT_NAMES)
                # root_ref is a short identifier, not an absolute path.
                self.assertFalse(os.path.isabs(case.root_ref))

    def test_build_manifest_native_failure_recorded(self) -> None:
        """Native API present but per-file failure records explicit error."""
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_native_fail_classifier,
            )
            gr2 = [c for c in manifest.cases if c.kind == "gr2"]
            self.assertTrue(all(c.classification_error for c in gr2))
            self.assertGreater(manifest.summary["classification_error_count"], 0)

    def test_build_manifest_case_insensitive_routing(self) -> None:
        """Corpus routing is case-insensitive for directory components."""
        with tempfile.TemporaryDirectory() as root:
            # Create files with uppercase directory names.
            for rel in ["GR2_BASE/GrannyRocks.gr2", "M2_N2/blue_dragon/run.gr2"]:
                full = os.path.join(root, rel.replace("/", os.sep))
                os.makedirs(os.path.dirname(full), exist_ok=True)
                with open(full, "wb") as h:
                    h.write(b"stub")
            manifest = am.build_manifest(
                assets_root=root,
                meshy_root=os.path.join("no", "meshy"),
                game_assets_root=os.path.join("no", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            corpora = {c.corpus for c in manifest.cases}
            self.assertIn("gr2_base", corpora)
            self.assertIn("game_assets", corpora)

    def test_build_manifest_meshy_missing_allowlist_diagnostic(self) -> None:
        """Missing allowlist entries produce explicit diagnostics."""
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy:
            _build_fake_assets(assets)
            # Only create 2 of the 5 approved Meshy files.
            os.makedirs(meshy, exist_ok=True)
            for name in am.MESHY_ALLOWLIST[:2]:
                with open(os.path.join(meshy, name), "wb") as h:
                    h.write(b"stub")
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
            )
            root = manifest.corpus_roots["meshy_desktop"]
            self.assertFalse(root.available)
            self.assertIn("missing", root.diagnostic)


class TestManifestIO(unittest.TestCase):
    def test_round_trip(self) -> None:
        with tempfile.TemporaryDirectory() as assets, \
                tempfile.TemporaryDirectory() as meshy, \
                tempfile.TemporaryDirectory() as tmp:
            _build_fake_assets(assets)
            _build_fake_meshy(meshy)
            manifest = am.build_manifest(
                assets_root=assets,
                meshy_root=meshy,
                game_assets_root=os.path.join("no", "such", "game_assets"),
                game_assets_target=20,
                classify=_heuristic_classifier,
                generated_at="2026-07-29T00:00:00Z",
            )
            path = os.path.join(tmp, "manifest.json")
            am.save_manifest(manifest, path)
            loaded = am.load_manifest(path)

            self.assertEqual(loaded.schema_version, am.SCHEMA_VERSION)
            self.assertEqual([c.id for c in loaded.cases], [c.id for c in manifest.cases])
            self.assertEqual(
                loaded.summary["by_corpus"], manifest.summary["by_corpus"]
            )
            self.assertEqual(loaded.summary["generated_at"], "2026-07-29T00:00:00Z")

    def test_round_trip_preserves_domain_counters(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case = am.AssetCase(
                id="gr2_base/x.gr2",
                corpus="gr2_base",
                kind="gr2",
                root_ref="assets",
                relative_path="gr2_base/x.gr2",
                feature_bucket="mesh+skeleton",
                classification_source="native_snapshot",
                domain_counters={"meshes": 3, "skeletons": 1},
            )
            manifest = am.Manifest(
                schema_version=am.SCHEMA_VERSION,
                corpus_roots={"assets": am.CorpusRoot("assets", "/tmp", True, 1)},
                cases=[case],
                summary={"generated_at": "", "total_cases": 1},
            )
            path = os.path.join(tmp, "manifest.json")
            am.save_manifest(manifest, path)
            loaded = am.load_manifest(path)
            self.assertEqual(loaded.cases[0].domain_counters, {"meshes": 3, "skeletons": 1})
            self.assertEqual(loaded.cases[0].root_ref, "assets")

    def test_round_trip_preserves_classification_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            case = am.AssetCase(
                id="gr2_base/x.gr2",
                corpus="gr2_base",
                kind="gr2",
                root_ref="assets",
                relative_path="gr2_base/x.gr2",
                feature_bucket="mesh",
                classification_source="heuristic",
                domain_counters={},
                classification_error="native snapshot failed: test",
            )
            manifest = am.Manifest(
                schema_version=am.SCHEMA_VERSION,
                corpus_roots={},
                cases=[case],
                summary={"generated_at": "", "total_cases": 1},
            )
            path = os.path.join(tmp, "manifest.json")
            am.save_manifest(manifest, path)
            loaded = am.load_manifest(path)
            self.assertEqual(loaded.cases[0].classification_error, "native snapshot failed: test")

    def test_load_rejects_wrong_schema_version(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = os.path.join(tmp, "manifest.json")
            with open(path, "w", encoding="utf-8") as handle:
                json.dump({"schema_version": 999, "cases": []}, handle)
            with self.assertRaises(ValueError):
                am.load_manifest(path)

    def test_save_manifest_compact_json(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            manifest = am.Manifest(
                schema_version=am.SCHEMA_VERSION,
                corpus_roots={},
                cases=[],
                summary={"generated_at": "", "total_cases": 0},
            )
            path = os.path.join(tmp, "manifest.json")
            am.save_manifest(manifest, path)
            with open(path, "r", encoding="utf-8") as handle:
                content = handle.read()
            # Compact separators, no pretty-printing whitespace.
            self.assertNotIn(", ", content)
            self.assertNotIn(": ", content)


class TestResolveCasePath(unittest.TestCase):
    def test_resolve_via_corpus_roots(self) -> None:
        case = am.AssetCase(
            id="x",
            corpus="gr2_base",
            kind="gr2",
            root_ref="assets",
            relative_path="gr2_base/GrannyRocks.gr2",
            feature_bucket="",
            classification_source="heuristic",
        )
        roots = {"assets": am.CorpusRoot("assets", r"C:\repo\assets", True, 1)}
        resolved = am.resolve_case_path(case, roots)
        self.assertTrue(resolved.endswith(os.path.join("gr2_base", "GrannyRocks.gr2")))

    def test_resolve_unknown_root_ref_raises(self) -> None:
        case = am.AssetCase(
            id="x",
            corpus="gr2_base",
            kind="gr2",
            root_ref="nonexistent",
            relative_path="x.gr2",
            feature_bucket="",
            classification_source="heuristic",
        )
        roots = {"assets": am.CorpusRoot("assets", "/tmp", True, 1)}
        with self.assertRaises(KeyError):
            am.resolve_case_path(case, roots)


class TestRealCorpusIfPresent(unittest.TestCase):
    """Smoke tests against the real checkout corpus when present."""

    def setUp(self) -> None:
        self.assets = am.DEFAULT_ASSETS_ROOT
        self.meshy = am.DEFAULT_MESHY_ROOT
        if not os.path.isdir(self.assets):
            self.skipTest(f"real assets root not present: {self.assets}")

    def test_real_gr2_base_all_discovered(self) -> None:
        files = am.discover_gr2_files(self.assets)
        gr2_base = [
            am._to_forward_slashes(os.path.relpath(f, self.assets))
            for f in files
            if am._to_forward_slashes(os.path.relpath(f, self.assets)).lower().startswith("gr2_base/")
        ]
        # The canonical corpus has 30 gr2_base files.
        self.assertEqual(len(gr2_base), 30)

    def test_real_manifest_gr2_base_and_game_assets(self) -> None:
        manifest = am.build_manifest(
            assets_root=self.assets,
            meshy_root=self.meshy,
            game_assets_root=am.DEFAULT_GAME_ASSETS_ROOT,
            game_assets_target=am.GAME_ASSETS_TARGET,
            classify=_heuristic_classifier,
        )
        gr2_base = [c for c in manifest.cases if c.corpus == "gr2_base"]
        self.assertEqual(len(gr2_base), 30)
        game_assets = [c for c in manifest.cases if c.corpus == "game_assets"]
        self.assertGreaterEqual(len(game_assets), am.GAME_ASSETS_TARGET)
        self.assertTrue(manifest.summary["game_assets_source_permits"])

    def test_real_meshy_five_approved(self) -> None:
        if not os.path.isdir(self.meshy):
            self.skipTest(f"Meshy root not present: {self.meshy}")
        manifest = am.build_manifest(
            assets_root=self.assets,
            meshy_root=self.meshy,
            game_assets_root=am.DEFAULT_GAME_ASSETS_ROOT,
            game_assets_target=am.GAME_ASSETS_TARGET,
            classify=_heuristic_classifier,
        )
        meshy_cases = [c for c in manifest.cases if c.corpus == "meshy_desktop"]
        self.assertEqual(len(meshy_cases), 5)
        names = sorted(os.path.basename(am.resolve_case_path(c, manifest.corpus_roots)) for c in meshy_cases)
        self.assertEqual(names, sorted(am.MESHY_ALLOWLIST))

    def test_real_game_assets_external_diagnostic(self) -> None:
        manifest = am.build_manifest(
            assets_root=self.assets,
            meshy_root=self.meshy,
            game_assets_root=am.DEFAULT_GAME_ASSETS_ROOT,
            game_assets_target=am.GAME_ASSETS_TARGET,
            classify=_heuristic_classifier,
        )
        ext = manifest.corpus_roots["game_assets_external"]
        # Whether available or not, the diagnostic must be explicit (non-empty
        # when unavailable, and the root must always be recorded).
        if not ext.available:
            self.assertNotEqual(ext.diagnostic, "")
        self.assertIn("game_assets_external", manifest.corpus_roots)

    def test_real_manifest_portable_root_refs(self) -> None:
        """Real manifest cases use portable root_ref identifiers."""
        manifest = am.build_manifest(
            assets_root=self.assets,
            meshy_root=self.meshy,
            game_assets_root=am.DEFAULT_GAME_ASSETS_ROOT,
            game_assets_target=am.GAME_ASSETS_TARGET,
            classify=_heuristic_classifier,
        )
        for case in manifest.cases:
            self.assertIn(case.root_ref, am.CORPUS_ROOT_NAMES)
            self.assertFalse(os.path.isabs(case.root_ref))

    def test_real_manifest_native_counter_assertions(self) -> None:
        """When native classification is available, require real counters.

        This test runs the default (native-first) classifier.  If the native
        core is available, every GR2 case must have ``classification_source ==
        "native_snapshot"``, exact nine-domain counter keys, and at least one
        nonzero domain counter.  If the native core is unavailable, the test
        verifies that all cases are ``heuristic`` with zero counters and zero
        classification errors (clean fallback, not masked failures).
        """
        manifest = am.build_manifest(
            assets_root=self.assets,
            meshy_root=self.meshy,
            game_assets_root=am.DEFAULT_GAME_ASSETS_ROOT,
            game_assets_target=am.GAME_ASSETS_TARGET,
        )
        gr2_cases = [c for c in manifest.cases if c.kind == "gr2"]
        self.assertTrue(len(gr2_cases) > 0)

        native_count = manifest.summary.get("native_snapshot_count", 0)
        error_count = manifest.summary.get("classification_error_count", 0)

        if native_count > 0:
            # Native core is available — require real counters.
            self.assertEqual(error_count, 0,
                             "native snapshot failures must not be masked")
            for case in gr2_cases:
                self.assertEqual(case.classification_source, "native_snapshot")
                self.assertEqual(set(case.domain_counters.keys()), set(am.DOMAINS))
                self.assertTrue(any(v > 0 for v in case.domain_counters.values()),
                                f"all-zero counters for {case.id}")
        else:
            # Native core unavailable — clean heuristic fallback.
            self.assertEqual(error_count, 0,
                             "heuristic fallback must not produce errors")
            for case in gr2_cases:
                self.assertEqual(case.classification_source, "heuristic")
                self.assertFalse(case.classification_error)


if __name__ == "__main__":
    unittest.main()
