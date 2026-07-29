# BlenderGR2rs

Blender add-on for Granny 3D (`.gr2`) asset work, built on the external `granny_rs` native library.

It is not a minimal importer. It is a production toolkit for a Granny pipeline: round-trip-faithful import/export, per-asset (mesh / material / texture / animation / sub-model) editing, game-script and `.mdatr` collision support, rig transfer, texture tooling, and a headless parity harness.

- Add-on name: **GrannyRs GR2 Importer/Exporter**, version **0.2.0** (`BlenderGR2rs/__init__.py:5-15`)
- 30 Python modules, ~100 registered Blender classes, 71 operators
- **The native `granny_rs` library is required.** Without it the add-on registers its UI but every GR2 read/write fails.

---

## Requirements

| | |
|---|---|
| Blender | `bl_info` declares **3.6.0** minimum (`__init__.py:9`). No runtime version gate exists. In practice the code targets modern Blender: `mesh.attributes` / `color_attributes` (`gr2_importer_meshes.py:351,480`), and `material.surface_render_method` (4.2+) behind `hasattr` guards (`gr2_importer_materials.py:702`). The headless parity runner hard-requires **Blender 5.2+** (`tests/headless_parity.py:345`). |
| Native library | **Required**, not optional. `granny_rs.dll` / `libgranny_rs.so` / `libgranny_rs.dylib`. Only `lib/win64/granny_rs.dll` ships in this repo. |
| Platform | Windows x64 works out of the box. Linux/macOS need a self-built native library (`lib/linux/`, `lib/macos/` are `.gitkeep` placeholders). |
| Python | Add-on runs in Blender's interpreter. The pure-Python test tier runs under any CPython 3.13+. |

### The native library is not optional

`gr2_native.initialize()` fails soft at registration time — it prints `Native library not found` and returns `False` (`gr2_native.py:558-577`), so the add-on still registers. But every entry point then refuses:

- Import: `gr2_importer.py:128-135` returns `{'CANCELLED'}` with `Native GR2 library is not available` (same gate at `:184`, `:272`, `:370`, `:438`, `:728`).
- Export: `gr2_native.export_gr2_document` returns `Native library does not provide full-file GR2 export` (`gr2_native.py:832-835`).
- Also disabled: embedded-texture decode, customization metadata, semantic snapshots, animation sampling, runtime skinning, texture repair, file counters.

`gr2_parser.py` contains a pure-Python `Gr2Parser`, but it is **dead code** — never instantiated, cannot write files, and its Oodle1/Bitknit decompression paths are stubs that return raw bytes (`gr2_parser.py:338-345`). Its dataclasses are used only as the export document schema. Earlier versions of this README claimed a pure-Python fallback; there is none.

---

## Installation

1. Copy the `BlenderGR2rs/` folder into your Blender add-ons directory, or zip it and use *Edit > Preferences > Add-ons > Install*:
   - Windows: `%APPDATA%\Blender Foundation\Blender\<version>\scripts\addons\`
   - macOS: `~/Library/Application Support/Blender/<version>/scripts/addons/`
   - Linux: `~/.config/blender/<version>/scripts/addons/`
2. Enable **GrannyRs GR2 Importer/Exporter**.
3. Place the native library (see below). Check the Blender console for `BlenderGR2rs: Native library loaded from ...`.

### Native library placement

`_get_library_path` (`gr2_native.py:156-215`) searches, first match wins:

1. `<addon>/lib/<name>` then `<addon>/<name>`
2. `<addon>/lib/win64/<name>` (or `win32`), `<addon>/lib/linux/<name>`, `<addon>/lib/macos/<name>`
3. `<addon>/../../../../target/release/<name>` — dev layout, add-on living inside the `granny_rs` Rust workspace
4. Windows only: first entry of `%PATH%`

```
BlenderGR2rs/
└── lib/
    ├── win64/granny_rs.dll          <- ships in this repo
    ├── linux/libgranny_rs.so        <- build yourself
    └── macos/libgranny_rs.dylib     <- build yourself
```

**Windows hot-reload.** Blender file-locks a loaded DLL. Sidecar names are probed *before* `granny_rs.dll` (`gr2_native.py:175-182`): drop a fresh build as `granny_rs_next.dll` (or `_next2` … `_next7`) in `lib/win64/` and reload the add-on without restarting Blender.

There is no add-on preferences panel and no environment variable for the primary library path — placement is the only mechanism.

### Building the native library

The `granny_rs` Rust crate is **not in this repository** (no `Cargo.toml`, no `*.rs`, no `target/`). Obtain it separately (`bl_info.doc_url` → `github.com/granny_rs/granny_rs`), build it, and copy the artifact into `lib/<platform>/`.

`initialize()` performs **no ABI or version check**. A mismatched native library can abort the Blender process, since only the legacy texture path is subprocess-isolated.

### Environment variables

| Variable | Module | Effect |
|---|---|---|
| `GR2_LEGACY_GRANNY_DLL` | `gr2_native.py:224` | Path to RAD's `granny2_x64.dll` for embedded-texture decode parity. Optional, Windows only. |
| `GR2_TEXTURE_DECODER_PYTHON` | `gr2_native.py:353` | Interpreter used for the out-of-process texture decoder. Defaults to Blender's bundled Python. |
| `GR2_LEGACY_INPROCESS_TEXTURES` | `gr2_native.py:490` | `1/true/yes/on` decodes legacy textures in-process instead of in a subprocess. A RAD SDK crash then takes Blender with it. |
| `GR2_IMPORT_EMBEDDED_TEXTURES` / `GR2_DISABLE_EMBEDDED_TEXTURES` | `gr2_importer_materials.py:30-34` | Force embedded-texture import on / off. |
| `GR2_ASSET_BROWSER_DIR` | `gr2_addon_state.py:436` | Starting directory for the import/export file browsers. Unset starts in the user's home directory. |
| `GR2_ASSETS_ROOT` | `tests/asset_manifest.py:85` | Overrides the checked-out `assets` corpus root used by the manifest builder. |
| `GR2_MESHY_ROOT` | `tests/asset_manifest.py:103` | Meshy source-export root for the five allowlisted parity source assets. Optional; recorded as an unconfigured corpus root when unset. |
| `GR2_GAME_ASSETS_ROOT` | `tests/asset_manifest.py:109` | External game-asset root (textures/UI). Optional; recorded as an unconfigured corpus root when unset. |
| `GRANNY_RS_MDATR_CORPUS` | `tests/test_mdatr.py:547` | Real `.mdatr` corpus root for the optional test variants. Unset skips them. |
| `GR2_MESHY_FBX` | `tests/headless_image_export.py:288` | Enables the optional FBX image-roundtrip scenario. |

---

## Interface

### File menus

| Menu | Entry | Operator |
|---|---|---|
| File > Import | Granny GR2 (.gr2) | `import_scene.gr2` |
| File > Import | Granny GR2 Animation (.gr2) | `import_scene.gr2_animation` |
| File > Import | Granny GR2 Animations (.gr2) | `import_scene.gr2_animations` |
| File > Import | Granny GR2 Animation Folder | `import_scene.gr2_animation_folder` |
| File > Import | Granny GR2 Attachment (.gr2) | `import_scene.gr2_attachment` |
| File > Import | Game Collision/Height (.mdatr) | `import_scene.mdatr` |
| File > Export | Granny GR2 (.gr2) | `export_scene.gr2` |
| File > Export | Game Collision/Height (.mdatr) | `export_scene.mdatr` |

Appended in `__init__.py` `register()`; labels in `gr2_panels.py:1194-1209` and `__init__.py:270-275`.

### Panels

Everything lives in the **Properties editor** — there is no 3D-viewport N-panel tab (`bl_category` is never set) and no keymap entries.

*Properties > Object* — root panel **GR2 Tools** (`GR2_PT_object_tools`, `gr2_panels.py:1016`) with sub-panels:

`Target` · `Metadata` (→ `Disk Path`, `Model Counters`, `File Metadata`) · `Display` · `Import` · `Attachments` · `Sub-models` · `Playlist / Motion` · `Meshes` · `Textures` · `Materials` · `Camera` · `Addon` · `Production Customization` · `Production Rigging` · `Production MDATR`

*Properties > Data* — three top-level panels: `GR2 Production Customization`, `GR2 Production Rigging`, `GR2 Production MDATR` (`gr2_production_panels.py:1249-1276`).

*File browser sidebar* — `GR2 Import Settings` during `import_scene.gr2` (`gr2_panels.py:108`).

The list panels are backed by six PropertyGroup + UIList pairs (`gr2_ui_types.py`) for playlist, attachments, sub-models, meshes, materials and textures; each row shows per-item GR2 counters (vertices, triangles, bones, material/texture counts, duration, FPS).

### Background behavior worth knowing

- A persistent `frame_change_post` handler (`gr2_addon_state.py:4190`) drives exact-playback motions and **overrides `scene.render.fps` / `fps_base` scene-wide while a GR2 motion plays**, restoring them on stop.
- The `Display` toggles write viewport overlay state (`show_overlays`, `show_bones`, `show_floor`, `show_axis_*`, x-ray bone alpha…) across **all** 3D view spaces (`gr2_addon_state.py:1944-2082`). Those changes persist after the add-on is disabled.
- One-shot timers (10 ms) rebuild the list UIs and sync display flags after registration and on property changes.
- No network access, no auto-save, no auto-export.

---

## Import

```mermaid
graph LR
  A[.gr2 file] --> B[granny_rs native]
  B --> C[Armature + bones]
  B --> D[Meshes + attributes]
  B --> E[Materials + textures]
  B --> F[Actions]
  B --> G[Reflected metadata]
  G --> H[Customization payload on datablocks]
  C --> I[Baselines + fingerprints]
  D --> I
  E --> I
```

Import stamps source identity, GR2 metadata, per-datablock baselines and state fingerprints. The exporter later uses those to reproduce untouched data faithfully and rebuild only what you edited.

### `import_scene.gr2` options

Defaults from the operator (`gr2_operators.py:794-960`) and `import_gr2` (`gr2_importer.py:101-122`).

| Setting | Type | Default | Description |
|---|---|---|---|
| `import_scale` | float | `0.1` | Scale factor for positions (0.001–1000) |
| `import_meshes` | bool | `True` | Import mesh geometry |
| `import_skeletons` | bool | `True` | Import skeleton / armature |
| `import_animations` | bool | `True` | Import embedded animations |
| `import_materials` | bool | `True` | Import materials and textures |
| `flip_uv_v` | bool | `True` | Flip UV V coordinate |
| `rotate_x` | float | `0.0` | Extra X rotation applied to geometry |
| `placement_location` | vector | `(0,0,0)` | Root object position |
| `placement_rotation` | vector | `(-90°, 0, 0)` | Root object orientation — this is where the Y-up → Z-up conversion happens (`DEFAULT_PLACEMENT_ROTATION`, `gr2_importer.py:40-42`) |
| `placement_scale` | vector | `(1,1,1)` | Root object scale |
| `apply_model_initial_placement` | bool | `False` | Apply Granny's model initial placement matrix |
| `load_companion_msm` | bool | `True` | Auto-load a neighbouring `.msm` race script |
| `load_companion_motlist` | bool | `True` | Auto-load a neighbouring `motlist.txt` |
| `companion_motlist_exact_mesh_cache` | bool | `False` | Bake exact skinning for motlist motions (slow) |
| `embedded_exact_mesh_cache` | bool | `False` | **Legacy no-op.** Embedded animations use fast runtime exact playback and ignore it (`gr2_operators.py:832-836`) |

Note the coordinate handling: `rotate_x` defaults to `0.0` and the axis conversion is carried by `placement_rotation` on the root object, not by baking a rotation into vertices.

### What import produces

- **Meshes** — positions, normals, tangents/binormals (native channels when present, otherwise a computed frame), multiple UV layers, vertex colour and specular-colour layers, per-triangle material indices, bone weights/indices, custom attributes for normal baselines.
- **Skeletons** — bone hierarchy with local transforms and inverse-world matrices; LOD type/error range when the native library exposes them.
- **Animations** — one Blender action per GR2 animation, with `gr2_duration`, `gr2_time_step`, `gr2_oversampling`, `gr2_source_fps`, `gr2_frame_start/end` and exact-playback markers stamped on the action (`gr2_importer_animations.py:386-405`).
- **Materials** — node-based materials with usage-classified texture maps (diffuse, normal, roughness, metallic, AO, emissive, height, alpha, specular — `gr2_material_usage.py:11-44`); alpha handling switches to `surface_render_method='DITHERED'` / `blend_method='HASHED'`.
- **Textures** — embedded GR2 textures decoded via the native library; the optional RAD `granny2_x64.dll` path handles legacy encodings (including Bink/S3TC) out-of-process for crash isolation.
- **Metadata** — GR2 header, source/exporter/art-tool info, sub-model records and counters cached as JSON on the root armature (`gr2_metadata.py`).
- **Baselines** — JSON restore points plus a hidden material backup copy per imported material (`gr2_asset_baselines.py`), so GR2-managed state can be reset without re-importing.

---

## Export

**The exporter does not write the GR2 container itself.** It converts Blender data into a pure-Python document (`Gr2Data`, `gr2_parser.py:30-181`), serialises it to JSON, and hands it to the native writer `GrannyRsExportFromJson` (`gr2_exporter.py:505-509` → `gr2_parser.py:671-684` → `gr2_native.py:832-866`). Magic, sections, fixups, pointer width, endianness and compression are the native library's job; the add-on only selects `pointer_size`, `little_endian` and `compression`. JSON documents are capped at 512 MiB (`gr2_native.py:813`).

### Round-trip fidelity

This is the defining feature. Import records state fingerprints; export compares them and preserves source data wherever nothing changed:

- Fingerprints for mesh state and geometry, armature state, material state and graph (`gr2_exporter.py:1996-2020`, `2897-2907`, `3375-3425`).
- Original vertex bytes are reused by SHA-256-verified reference instead of being resampled (`source_vertex_data_path/indices/sha256`, `gr2_parser.py:158-161`).
- Raw animation curves are preserved verbatim (`raw_position_curve`, `raw_orientation_curve`, `raw_scale_shear_curve`).
- Source bone-binding OBBs, model records, reflected metadata and already-triangular faces (including intentional zero-area triangles) are preserved.

Edited data is rebuilt; untouched data is copied. Verification is *semantic* parity via native snapshot comparison (`tests/headless_parity.py`), not a byte-for-byte guarantee.

### `export_scene.gr2` options

| Setting | Type | Default | Description |
|---|---|---|---|
| `export_scale` | float | `10.0` | Scale factor for positions |
| `export_meshes` | bool | `True` | Export mesh geometry |
| `export_skeletons` | bool | `True` | Export armatures as skeletons |
| `export_animations` | bool | `True` | Export actions as animations |
| `export_materials` | bool | `True` | Export materials |
| `selected_only` | bool | `False` | Only export selected objects |
| `flip_uv_v` | bool | `True` | Flip UV V coordinate |
| `rotate_x` | float | `90.0` | X rotation (Z-up → Y-up) |
| `pointer_size` | enum | `AUTO` | `AUTO` / `4` (32-bit) / `8` (64-bit) |
| `endian` | enum | `AUTO` | `AUTO` / `LITTLE` / `BIG` |
| `compression` | enum | `AUTO` | `AUTO` / `none` / `oodle1` |

`AUTO` resolves from the imported source file or the stored customization export options.

The scripting entry point `export_gr2()` accepts five filtering arguments not exposed in the dialog — `root_armature_name`, `mesh_object_names`, `material_names`, `action_names` and `error_callback` — and takes `pointer_size` / `little_endian` / `compression` as raw values rather than `AUTO` enums (`gr2_exporter.py:52-71`).

### Export refuses rather than corrupting

`export_gr2` raises (and the operator reports) on: a topology-changing modifier on an imported mesh (`gr2_exporter.py:3978-3983`), a missing object-transform baseline, a non-invertible transform, native morph targets combined with base-geometry edits, a bone palette above 256 entries (`:4545-4548`), a rigid mesh without a valid source binding, conflicting external texture dependencies, and attempts to edit cube/array/mip-chain embedded textures (`:2431-2444`). Skinning is capped at the four strongest influences per vertex with a `0.001` weight floor.

### Export preflight

`gr2.validate_asset` runs `gr2_validation.py` before you write anything. Severities are `BLOCK` and `WARN`; results land on the armature as `gr2_export_preflight_status/summary/report` and render in the panel.

`BLOCK`: missing/empty mesh, polygons referencing a missing material slot, no armature modifier, no vertex groups matching bones, unweighted vertices, action with no bone F-curves or targeting missing bones.
`WARN`: empty material slots, zero or multiple UV layers, more than four influences per vertex, non-normalised weights, multiple image nodes in one material.

---

## Asset-level editing

Beyond whole-file import/export, the add-on treats each GR2 asset as an individually importable/exportable unit through the sub-model, mesh, material and texture lists.

| Area | Operators |
|---|---|
| Sub-models | `gr2.import_submodel`, `gr2.import_root_asset`, `gr2.export_root_asset` (asset types `ANIMATION` / `SUBMODEL` / `MESH` / `MATERIAL`) |
| Meshes | `gr2.select_mesh_asset`, `gr2.edit_mesh_asset`, `gr2.apply_mesh_customization`, `gr2.remove_mesh_asset` |
| Materials | `gr2.apply_material_asset`, `gr2.swap_material_asset`, `gr2.remove_material_asset`, `gr2.select_material_user` |
| Textures | `gr2.import_texture_asset`, `gr2.apply_texture_asset`, `gr2.export_texture_asset`, `gr2.reload_texture_asset`, `gr2.swap_texture_asset`, `gr2.remove_texture_asset`, `gr2.open_texture_asset`, `gr2.paint_texture_asset`, `gr2.edit_texture_source_path` |
| Texture flags | `gr2.set_texture_flag`, `gr2.generate_texture_alpha_mask` |
| Paths / clipboard | `gr2.edit_model_source_path`, `gr2.open_path_location`, `gr2.copy_text` |
| Validation / refresh | `gr2.validate_asset`, `gr2.refresh_assets` |

**Disk writes.** `gr2.export_root_asset` and `gr2.export_texture_asset` back up an existing target first (`_backup_existing_export_file`, `gr2_operators.py:2674`) and report the backup path. `export_scene.gr2` **overwrites without a backup**. `gr2.set_texture_flag` and `gr2.generate_texture_alpha_mask` only modify in-memory image data — persist them with the texture exporter.

### Texture tooling

- **DDS write is uncompressed BGRA8 only** (`gr2_texture_tools.py:268-329`). No DXT1/3/5 or BC7 encoding. DDS *reading* parses the 128-byte header for dimensions/mip count; pixel decode goes through the native library.
- Mip chains are generated by a pure-Python 2×2 box filter and can be baked into the exported DDS (`save_mipmaps`, default on).
- Alpha masks are derived from Rec.709 luminance with threshold/softness/invert, stored as `gr2_alpha_mask_*` image properties, and optionally baked into the exported alpha channel (`bake_auto_alpha_mask`, default on).
- Other formats (`.png`, `.tga`, `.jpg`, `.bmp`, `.tif`) are written by Blender's own image save path.
- `gr2_texture_repair.repair_gr2_material_textures` re-decodes embedded textures from the original file for scenes imported before native decoding existed.

---

## Animation playlist and motion playback

Imported animations populate a JSON playlist on the armature (`gr2_animation_playlist.py`). The `Playlist / Motion` panel drives:

`gr2.apply_animation` · `gr2.apply_playlist_item` · `gr2.next_animation` · `gr2.play_motion` · `gr2.stop_motion` · `gr2.reset_motion` · `gr2.refresh_playlist` · `gr2.clear_playlist`

Applying an action syncs `scene.render.fps` and the frame range from the action's GR2 metadata, resets `GR2Cache_` shape keys, and applies any linked shape-key actions. `gr2_motion_speed` (0.05–16.0) and `gr2_motion_fps` (0 = use metadata FPS) control playback. Animation importers additionally expose `exact_mesh_cache` (marked *Slow* — bakes Granny runtime skinning to shape keys) and `fast_pose_bake` (marked *Experimental*).

---

## Metin2 workflow

### Game scripts — `.msm` / `.msa` / `motlist.txt`

`gr2_game_scripts.py` is a pure text parser (brace/token tree, `//` comments, multi-encoding: utf-8-sig, cp1254, cp1252, latin-1).

- `.msm` → `BaseModelFileName`, `MotionListFileName`, `ShapeData` (source/target skins), `AttachingData` (type, bone name, collision type, sphere radius/position, effect file).
- `.msa` → `MotionFileName`, `MotionDuration`.
- `motlist.txt` → whitespace-separated `mode script_name msa_file [percent]` entries, each resolved to a motion `.gr2`.

On import, companion scripts next to the model are found automatically (`{stem}.msm` → `shape.msm` → scan for a matching `BaseModelFileName`; `motlist.txt` in the same directory). The MSM payload is stored as `gr2_msm_script_json`, sphere `AttachingData` becomes parented empty previews, and the motlist populates the animation playlist and imports the referenced motions. `gr2.load_msm_script` and `gr2.load_motlist` do the same on demand.

Scope limits: `ShapeData` skins are parsed and stored but **not** auto-applied — there is no mesh/variant swapping. Effect files and non-sphere attaching types are stored, not instantiated.

### `.mdatr` collision and height data

`gr2_mdatr.py` implements the `AttributeData` binary contract: a 14-byte header, collision primitives (`PLANE`, `BOX`, `SPHERE`, `CYLINDER`, `AABB`, `OBB`), named height triangle-vertex streams, and preserved trailing bytes. It is a collision/height record format — not a heightmap image or terrain grid.

Import materialises one wireframe mesh object per record into a dedicated, isolatable collection, colour-coded by primitive type, with versioned JSON state (schema v1) that keeps the original bytes zlib-compressed alongside per-record baselines. **Untouched records re-export byte-identically**; only edited ones are re-canonicalised. Writes are atomic.

Operators: `import_scene.mdatr`, `export_scene.mdatr`, `gr2.mdatr_validate`, `gr2.mdatr_select`, `gr2.mdatr_visibility`, `gr2.mdatr_isolate`, `gr2.mdatr_edit_collision`, `gr2.mdatr_cleanup`.

Position and rotation are edited with normal Blender transforms and baked from the world matrix on export; `gr2.mdatr_edit_collision` covers type, name and dimensions. There is no height-record editor.

### Customization

`gr2_customization.py` (schema v2) is **versioned persistence of the GR2 file's own reflected metadata**, not an appearance/variant system. It stores owner-scoped `extended_data`, model associations and per-owner export platform options (`pointer_size`, `little_endian`, `compression`) as ID properties, so a re-export reproduces them.

The `Production Customization` panel lets you pick an owner (`file`, `models[N]`, `meshes[N]`, `materials[N]`, `textures[N]`, `skeletons[N].bones[N]`, `animations[N]`, track entries), browse its reflected members, and edit scalar or string values (`gr2.customization_edit_member` / `apply_member` / `reset_member`) plus the platform triplet (`gr2.customization_edit_platform` / `apply_platform` / `reset_platform`). Array, object and byte-blob kinds are read-only; blobs are capped at 128 MB.

---

## Rigging

Two operators (`gr2_rigging.py:4045`), surfaced in the `Production Rigging` panel. Both force Object mode, are fully transactional, and refuse ambiguous input rather than producing a bad rig.

**`gr2.transfer_model_rig`** — transfer an armature plus barycentric skin weights from a rigged source mesh onto a target mesh. Bone matching is deterministic with a fixed precedence: explicit override → normalised exact name → hierarchy alias (semantic role + L/R side) → spatial (bone-head distance). Options: `armature_mode` (`COPY`/`REUSE`), `overrides_json`, `spatial_tolerance` (0.05), `ambiguity_epsilon` (1e-6), `max_influences` (4, up to 32), `minimum_weight` (1e-5), `fallback_bone`, `retarget_action`. The source mesh is never mutated; failures roll back the target's vertex groups.

**`gr2.generate_humanoid_autorig`** — fit a mirrored 18-bone humanoid template onto selected neutral-pose meshes using geometric landmark inference, then auto-weight (nearest bone-segment with quadratic falloff plus Laplacian smoothing, capped at 4 influences). Options: `armature_name`, `smooth_iterations` (2), `min_confidence` (0.58). Below the confidence threshold, or on non-humanoid/ambiguous geometry, it refuses and rolls the scene back.

Not provided: IK/control-rig generation, rest-pose repair, retargeting between differently-bound skeletons (explicitly refused), specific bone naming. Bone roles are generic humanoid names with `.L` / `.R` suffixes.

---

## Preview camera

`gr2.create_update_preview_camera` builds a camera + empty-target pair orbiting the imported model, driven by 16 object properties (projection, distance and clamps, yaw/pitch and clamps, target, FOV, near/far, orbit/pan/zoom sensitivity, ortho scale). `gr2.frame_preview_camera_model` fits the model from its bounds, `gr2.snap_camera_target_to_bounds` centres the target, `gr2.set_preview_camera_active` makes it the scene camera, `gr2.reset_camera_config` restores defaults (`gr2_camera.py`).

---

## Scripting API

Import and export are callable directly. The add-on folder name contains a hyphen, so it is not a valid Python identifier — import it through `sys.modules` or `importlib` rather than a plain `import` statement.

```python
import bpy, importlib

gr2_importer = importlib.import_module("BlenderGR2rs.gr2_importer")
gr2_exporter = importlib.import_module("BlenderGR2rs.gr2_exporter")

# context and filepath are required positional arguments
result = gr2_importer.import_gr2(
    bpy.context,
    "path/to/model.gr2",
    import_scale=0.1,
    import_meshes=True,
    import_skeletons=True,
    import_animations=True,
)                                    # -> {'FINISHED'} or {'CANCELLED'}

result = gr2_exporter.export_gr2(
    bpy.context,
    "path/to/output.gr2",
    export_scale=10.0,
    selected_only=True,
    error_callback=print,
)
```

Other public entry points: `import_gr2_submodel`, `import_gr2_mesh_to_root`, `import_gr2_material_to_root`, `import_gr2_animation`, `import_gr2_animations`, `import_gr2_attachment` (`gr2_importer.py:25-37`); `gr2_mdatr.read_mdatr` / `write_mdatr` / `parse_mdatr` / `serialize_mdatr`; `gr2_rigging.transfer_model_rig` / `build_humanoid_autorig` / `map_bones`.

Failures are reported through `error_callback` and the return set — these functions do not raise for user-level errors.

---

## Testing

No pytest, no CI, no `pyproject.toml`. Two tiers, both stdlib.

### Pure Python (no Blender, no native library)

`unittest` scripts that load the bpy-free add-on modules by file path:

```bash
python tests/test_asset_manifest.py
python tests/test_customization.py
python tests/test_rigging.py
python tests/test_mdatr.py
python tests/test_image_export.py
python tests/test_material_usage.py
python tests/test_tangent_fidelity.py
```

There is no `tests/__init__.py`; invoke each script directly. Real-corpus cases skip when the asset roots are absent.

### Blender headless runners (need Blender + the native library)

```bash
blender --background --python tests/headless_coordinates.py
blender --background --python tests/headless_image_export.py
blender --background --factory-startup --python tests/headless_mdatr.py
blender --background --python tests/headless_rigging.py
blender --background --python tests/headless_tangent_fidelity.py
blender --background --python tests/headless_parity.py -- --manifest corpus.json --output parity-results.json
```

These are standalone scripts, not unittest modules; they print `PASS <scenario>` and raise on failure. Only `headless_parity.py` takes arguments (after Blender's `--` separator) and it requires Blender 5.2+, `--background`, a working native library with `semantic_snapshot` / `compare_semantic_snapshots`, and a corpus manifest. It exits `0` only on `passed`/`skipped`.

`headless_parity.py` is the round-trip gate: native semantic snapshot of the source GR2 → Blender import → GR2 re-export → native snapshot compare within tolerance → Blender re-import → structural compare.

### Corpus manifest

`tests/asset_manifest.py` is a library with no CLI:

```bash
python -c "import sys; sys.path.insert(0,'tests'); import asset_manifest as am; am.save_manifest(am.build_manifest(), 'corpus.json')"
```

---

## Troubleshooting

**`Native GR2 library is not available` / `Native library not found`** — the DLL is missing from every search path. Verify `BlenderGR2rs/lib/win64/granny_rs.dll` exists (or the platform equivalent) and check the console for the load path. Nothing works without it; there is no fallback.

**Blender crashes on import** — most likely an ABI mismatch between the add-on and `granny_rs.dll`. There is no version check. Rebuild the native library from the matching revision. If it happens only on textured assets, try clearing `GR2_LEGACY_INPROCESS_TEXTURES` so legacy decoding runs in its subprocess again.

**Model orientation looks wrong** — the axis conversion lives in `placement_rotation` (default `-90°` about X), not `rotate_x` (default `0°`). Change the root object's orientation, or set `rotate_x` if the geometry itself needs baking.

**UVs appear flipped** — toggle `Flip UV V`.

**Export is blocked** — run `gr2.validate_asset` and read the preflight report in the panel. `BLOCK` items must be fixed; common causes are unweighted vertices, no armature modifier, or a polygon referencing a missing material slot.

**Export raises about a topology-changing modifier** — the exporter refuses to reuse native vertex data behind a modifier that changes the vertex count. Apply the modifier (`gr2.apply_mesh_customization`) or remove it.

**Textures are missing after import** — run texture repair from the panel; it re-decodes embedded textures from the original file for materials that ended up without an image.

**Missing bones in an animation** — bone names must match the armature exactly; for rig transfer use `overrides_json` to map mismatches explicitly.

---

## Known rough edges

- No native ABI/version check; a mismatched library can abort Blender.
- Display toggles mutate viewport overlays globally and do not restore on disable.
- No add-on preferences, no keymaps, no CI.
- DDS export is uncompressed BGRA8 only.
- `ShapeData` skins, effect files and non-sphere attaching data are parsed but not applied.

---

## License

MIT — see [LICENSE](LICENSE).
