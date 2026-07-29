"""Focused Blender 5.2 FBX image-to-GR2-to-Blender roundtrip probe."""

from __future__ import annotations

from array import array
import base64
import os
from pathlib import Path
import sys
import tempfile

import bpy


BLENDER_PLUGIN_ROOT = Path(__file__).resolve().parents[1]
for module_name in tuple(sys.modules):
    if module_name == "BlenderGR2rs" or module_name.startswith("BlenderGR2rs."):
        del sys.modules[module_name]
sys.path.insert(0, str(BLENDER_PLUGIN_ROOT))

from BlenderGR2rs import gr2_native  # noqa: E402
from BlenderGR2rs.gr2_exporter import Gr2Exporter, export_gr2  # noqa: E402
from BlenderGR2rs.gr2_image_export import rgba8_bytes  # noqa: E402
from BlenderGR2rs.gr2_importer import import_gr2  # noqa: E402


__all__ = ["main"]




def _reset_scene() -> None:
    if bpy.context.object is not None and bpy.context.object.mode != "OBJECT":
        bpy.ops.object.mode_set(mode="OBJECT")
    for obj in tuple(bpy.data.objects):
        bpy.data.objects.remove(obj, do_unlink=True)
    for datablocks in (
        bpy.data.meshes,
        bpy.data.armatures,
        bpy.data.materials,
        bpy.data.images,
        bpy.data.actions,
    ):
        for datablock in tuple(datablocks):
            try:
                datablocks.remove(datablock, do_unlink=True)
            except TypeError:
                datablocks.remove(datablock)
    for collection in tuple(bpy.data.collections):
        bpy.data.collections.remove(collection)


def _linked_images() -> tuple[bpy.types.Image, ...]:
    images: dict[int, bpy.types.Image] = {}
    for material in sorted(bpy.data.materials, key=lambda item: item.name):
        if not material.use_nodes or material.node_tree is None:
            continue
        for node in material.node_tree.nodes:
            if node.type != "TEX_IMAGE" or node.image is None:
                continue
            images.setdefault(int(node.image.as_pointer()), node.image)
    return tuple(sorted(images.values(), key=lambda image: image.name))


def _image_rgba8(image: bpy.types.Image, texture_name: str) -> tuple[int, int, bytes]:
    width = int(image.size[0])
    height = int(image.size[1])
    pixels = array("f", [0.0]) * (width * height * 4)
    image.pixels.foreach_get(pixels)
    return width, height, rgba8_bytes(
        pixels,
        width=width,
        height=height,
        image_name=texture_name,
    )


def _native_textures(filepath: Path) -> dict[str, tuple[int, int, bytes]]:
    source = gr2_native.Gr2File.load_from_path(str(filepath))
    if source is None:
        raise AssertionError(f"could not reopen exported GR2 {filepath}")
    textures: dict[str, tuple[int, int, bytes]] = {}
    try:
        for index in range(source.texture_count):
            texture = source.get_texture(index)
            if not texture:
                continue
            name = gr2_native.get_texture_name(texture)
            width, height = gr2_native.get_texture_dimensions(texture)
            rgba = gr2_native.copy_texture_rgba(
                texture,
                mip_index=0,
                allow_native_decode=True,
            )
            if name in textures:
                raise AssertionError(
                    f"exported GR2 duplicated texture name {name!r}"
                )
            textures[name] = (int(width), int(height), rgba or b"")
    finally:
        source.close()
    return textures


def _assert_scene_image_roundtrip(label: str) -> None:
    source_images = _linked_images()
    if not source_images:
        raise AssertionError("scene has no material-linked image")

    expected: dict[str, tuple[int, int, bytes]] = {}
    for image in source_images:
        texture_name = Gr2Exporter._portable_texture_name(image)
        normalized_name = texture_name.replace("\\", "/")
        if (
            normalized_name.startswith("/")
            or bool(os.path.splitdrive(normalized_name)[0])
            or ".." in normalized_name.split("/")
        ):
            raise AssertionError(
                f"unsafe portable texture name {texture_name!r}"
            )
        if texture_name in expected:
            raise AssertionError(f"duplicate portable texture name {texture_name!r}")
        expected[texture_name] = _image_rgba8(image, texture_name)

    with tempfile.TemporaryDirectory(prefix="gr2_image_export_") as directory:
        export_path = Path(directory) / f"{label}.gr2"
        probe = Gr2Exporter(bpy.context, str(export_path))
        objects = probe._get_export_objects()
        probe._preflight_customization(objects)
        probe._export_materials([obj for obj in objects if obj.type == "MESH"])
        probe._collect_customization(objects)
        collected = {texture.name: texture for texture in probe.gr2_data.textures}
        if len(probe.gr2_data.textures) != len(expected):
            raise AssertionError(
                "export data emitted duplicate or unrelated top-level textures"
            )
        for texture_name, (width, height, rgba) in expected.items():
            texture = collected.get(texture_name)
            if texture is None:
                raise AssertionError(
                    f"export data omitted new Blender image {texture_name!r}"
                )
            if (
                texture.texture_type != 0
                or texture.sub_format != 0
                or texture.layout != {
                    "bytes_per_pixel": 4,
                    "shift_for_component": [0, 8, 16, 24],
                    "bits_for_component": [8, 8, 8, 8],
                }
                or not isinstance(texture.images, list)
                or len(texture.images) != 1
                or len(texture.images[0].get("mip_levels", ())) != 1
            ):
                raise AssertionError(
                    f"export data emitted a non-canonical raw RGBA8 layout "
                    f"for {texture_name!r}"
                )
            mip = texture.images[0]["mip_levels"][0]
            collected_rgba = base64.b64decode(
                mip["pixel_bytes_base64"],
                validate=True,
            )
            if (
                (texture.width, texture.height) != (width, height)
                or texture.encoding != 1
                or mip["stride"] != width * 4
                or collected_rgba != rgba
            ):
                raise AssertionError(
                    f"export data did not preserve RGBA image {texture_name!r}"
                )

        export_result = export_gr2(bpy.context, str(export_path))
        if "FINISHED" not in export_result or not export_path.is_file():
            raise AssertionError(f"GR2 export returned {sorted(export_result)!r}")

        native = _native_textures(export_path)
        if len(native) != len(expected):
            raise AssertionError(
                "exported GR2 emitted duplicate or unrelated top-level textures"
            )
        for texture_name, expected_texture in expected.items():
            actual_texture = native.get(texture_name)
            if actual_texture is None:
                raise AssertionError(f"exported GR2 omitted texture {texture_name!r}")
            if actual_texture != expected_texture:
                raise AssertionError(
                    f"exported texture {texture_name!r} differs: "
                    f"expected {expected_texture[0]}x{expected_texture[1]} "
                    f"with {len(expected_texture[2])} bytes, got "
                    f"{actual_texture[0]}x{actual_texture[1]} "
                    f"with {len(actual_texture[2])} bytes"
                )

        _reset_scene()
        import_result = import_gr2(bpy.context, str(export_path))
        if "FINISHED" not in import_result:
            raise AssertionError(f"GR2 reimport returned {sorted(import_result)!r}")
        reimported_images = _linked_images()
        if not reimported_images:
            raise AssertionError("reimported GR2 material has no linked image")
        actual_images = {
            str(image.get("gr2_texture_name", "")): image
            for image in reimported_images
        }
        for texture_name, expected_texture in expected.items():
            image = actual_images.get(texture_name)
            if image is None:
                raise AssertionError(
                    f"reimported material omitted linked texture {texture_name!r}"
                )
            actual_texture = _image_rgba8(image, texture_name)
            if actual_texture != expected_texture:
                raise AssertionError(
                    f"reimported texture {texture_name!r} changed dimensions, "
                    "RGBA values, alpha, or row orientation"
                )


def scenario_packed_generated_image_roundtrips() -> None:
    _reset_scene()
    with tempfile.TemporaryDirectory(prefix="gr2_packed_fixture_") as directory:
        source_path = Path(directory) / "portable_fixture.png"
        generated = bpy.data.images.new(
            "PortableGeneratedSource",
            2,
            2,
            alpha=True,
        )
        generated.pixels = (
            1.0, 0.0, 0.0, 0.25,
            0.0, 1.0, 0.0, 0.5,
            0.0, 0.0, 1.0, 0.75,
            1.0, 1.0, 0.0, 1.0,
        )
        if generated.source != "GENERATED":
            raise AssertionError("live generated fixture has the wrong source type")
        generated_name = "live_generated.png"
        generated_texture = Gr2Exporter._new_image_texture(
            generated_name,
            generated,
        )
        generated_mip = generated_texture.images[0]["mip_levels"][0]
        generated_rgba = base64.b64decode(
            generated_mip["pixel_bytes_base64"],
            validate=True,
        )
        if generated_rgba != _image_rgba8(generated, generated_name)[2]:
            raise AssertionError("live generated image changed during RGBA8 export")
        generated.filepath_raw = str(source_path)
        generated.file_format = "PNG"
        generated.save()
        bpy.data.images.remove(generated)

        image = bpy.data.images.load(str(source_path), check_existing=False)
        image.name = "PortablePackedImage"
        image.pack()
        if image.source != "FILE" or image.packed_file is None:
            raise AssertionError(
                "portable fixture did not become a packed generated source file"
            )
        source_path.unlink()

        mesh = bpy.data.meshes.new("PortableImageMeshData")
        mesh.from_pydata(
            ((0.0, 0.0, 0.0), (1.0, 0.0, 0.0), (0.0, 1.0, 0.0)),
            (),
            ((0, 1, 2),),
        )
        mesh.update()
        material = bpy.data.materials.new("PortableImageMaterial")
        material.use_nodes = True
        nodes = material.node_tree.nodes
        bsdf = next(node for node in nodes if node.type == "BSDF_PRINCIPLED")
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        material.node_tree.links.new(
            texture.outputs["Color"],
            bsdf.inputs["Base Color"],
        )
        mesh.materials.append(material)
        obj = bpy.data.objects.new("PortableImageMesh", mesh)
        bpy.context.scene.collection.objects.link(obj)
        _assert_scene_image_roundtrip("portable_image")


def scenario_meshy_fbx_image_roundtrips() -> None:
    configured = os.environ.get("GR2_MESHY_FBX", "").strip()
    if not configured:
        raise AssertionError(
            "GR2_MESHY_FBX must name an FBX fixture for the optional integration scenario"
        )
    source_path = Path(configured)
    if not source_path.is_file():
        raise AssertionError(f"configured Meshy FBX fixture is missing: {source_path}")
    _reset_scene()
    result = bpy.ops.import_scene.fbx(filepath=str(source_path))
    if "FINISHED" not in result:
        raise AssertionError(f"FBX import returned {sorted(result)!r}")
    _assert_scene_image_roundtrip("meshy_image")


def scenario_colliding_texture_names_refuse() -> None:
    _reset_scene()
    images = (
        bpy.data.images.new("FirstImage", 1, 1, alpha=True),
        bpy.data.images.new("SecondImage", 1, 1, alpha=True),
    )
    materials = []
    for index, image in enumerate(images):
        image["gr2_texture_name"] = "shared.png"
        image.pixels = (float(index), 0.0, 0.0, 1.0)
        material = bpy.data.materials.new(f"CollisionMaterial{index}")
        material.use_nodes = True
        nodes = material.node_tree.nodes
        bsdf = next(
            node
            for node in nodes
            if node.type == "BSDF_PRINCIPLED"
        )
        texture = nodes.new("ShaderNodeTexImage")
        texture.image = image
        material.node_tree.links.new(
            texture.outputs["Color"],
            bsdf.inputs["Base Color"],
        )
        materials.append(material)

    exporter = Gr2Exporter(bpy.context, "collision.gr2")
    exporter._convert_material(materials[0])
    try:
        exporter._convert_material(materials[1])
    except ValueError as exc:
        expected = (
            "portable texture name 'shared.png' is used by unrelated Blender "
            "images 'FirstImage' and 'SecondImage'"
        )
        if str(exc) != expected:
            raise AssertionError(f"unexpected collision error: {exc}") from exc
    else:
        raise AssertionError(
            "distinct images with the same portable texture name were accepted"
        )


SCENARIOS = (
    scenario_colliding_texture_names_refuse,
    scenario_packed_generated_image_roundtrips,
)
if os.environ.get("GR2_MESHY_FBX", "").strip():
    SCENARIOS += (scenario_meshy_fbx_image_roundtrips,)


def main() -> None:
    if not gr2_native.initialize():
        raise AssertionError("worktree native library is unavailable")
    for scenario in SCENARIOS:
        scenario()
        print(f"PASS {scenario.__name__}")
    print(f"PASS headless_image_export ({len(SCENARIOS)} scenario)")


if __name__ == "__main__":
    main()
