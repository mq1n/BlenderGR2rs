"""Material and texture import helpers for GR2 imports."""

from typing import List, Optional, Tuple
import os

import bpy

from . import gr2_native
from . import gr2_customization
from . import gr2_texture_tools
from .gr2_material_usage import (
    classify_material_usage,
    material_usage_uses_color_space,
)
from .gr2_asset_baselines import (
    snapshot_gr2_image_baseline,
    snapshot_gr2_material_baseline,
)
__all__ = ["Gr2MaterialImportMixin"]


EMBEDDED_TEXTURE_DECODE_VERSION = 5


class Gr2MaterialImportMixin:
    def _embedded_texture_decode_enabled(self) -> bool:
        """Return whether native embedded texture decoding is enabled."""
        import os

        value = os.environ.get("GR2_IMPORT_EMBEDDED_TEXTURES")
        if value is not None:
            return value.strip().lower() in {"1", "true", "yes", "on"}
        value = os.environ.get("GR2_DISABLE_EMBEDDED_TEXTURES", "")
        return value.strip().lower() not in {"1", "true", "yes", "on"}

    def _make_all_zero_alpha_opaque(self, rgba_data: bytes) -> bytes:
        """Make decoded color maps visible when the native decoder emitted no alpha.

        Granny Bink color maps often do not carry an alpha plane. The importer
        still stores them as RGBA images for Blender, where an all-zero alpha
        channel premultiplies the visible color to black. Preserve real alpha
        data, but treat all-zero alpha with non-zero RGB as an opaque color map.
        """
        if len(rgba_data) < 4:
            return rgba_data

        has_rgb = False
        has_alpha = False
        for index, value in enumerate(rgba_data):
            channel = index % 4
            if channel == 3:
                has_alpha = has_alpha or value != 0
            else:
                has_rgb = has_rgb or value != 0
            if has_rgb and has_alpha:
                return rgba_data

        if has_alpha or not has_rgb:
            return rgba_data

        fixed = bytearray(rgba_data)
        for index in range(3, len(fixed), 4):
            fixed[index] = 255
        return bytes(fixed)

    def _make_image_all_zero_alpha_opaque(self, image) -> bool:
        """Repair an existing Blender image with RGB data but all-zero alpha."""
        if not image or not getattr(image, "pixels", None):
            return False

        try:
            pixels = list(image.pixels)
        except Exception:
            return False
        if len(pixels) < 4:
            return False

        has_rgb = False
        has_alpha = False
        for index, value in enumerate(pixels):
            channel = index % 4
            if channel == 3:
                has_alpha = has_alpha or value > 0.0
            else:
                has_rgb = has_rgb or value > 0.0
            if has_rgb and has_alpha:
                return False

        if has_alpha or not has_rgb:
            return False

        for index in range(3, len(pixels), 4):
            pixels[index] = 1.0
        image.pixels = pixels
        image["gr2_zero_alpha_repaired"] = True
        try:
            image.pack()
        except Exception:
            pass
        return True

    def _image_has_real_external_source(self, image) -> bool:
        """Return whether an image points at an existing external texture file."""
        if not image:
            return False

        import os

        for attr in ("filepath_raw", "filepath"):
            path = getattr(image, attr, "") or ""
            if not path:
                continue
            try:
                path = bpy.path.abspath(path)
            except Exception:
                pass
            if os.path.exists(path):
                return True
        return False

    def _write_embedded_texture_pixels(
        self,
        image,
        rgba_data: bytes,
        width: int,
        height: int,
        tex_name: str,
        mip_index: int = 0,
    ) -> bool:
        """Write decoded embedded RGBA bytes into a Blender image."""
        if not image or width <= 0 or height <= 0 or not rgba_data:
            return False

        expected = width * height * 4
        if len(rgba_data) < expected:
            return False

        try:
            if int(image.size[0]) != width or int(image.size[1]) != height:
                image.scale(width, height)
            image.pixels = [b / 255.0 for b in rgba_data[:expected]]
            image["gr2_embedded_texture"] = True
            image["gr2_embedded_decode_version"] = EMBEDDED_TEXTURE_DECODE_VERSION
            image["gr2_texture_decoded_mip_index"] = int(mip_index)
            if mip_index > 0:
                image["gr2_embedded_mip_index"] = mip_index
            elif "gr2_embedded_mip_index" in image:
                del image["gr2_embedded_mip_index"]
            image.pack()
            self._configure_loaded_image(image, tex_name)
            snapshot_gr2_image_baseline(image)
            return True
        except Exception:
            return False

    def _decode_embedded_texture_pixels(self, tex_ptr, width: int, height: int):
        """Decode one embedded texture, returning RGBA bytes and mip dimensions."""
        if width <= 0 or height <= 0 or not self._embedded_texture_decode_enabled():
            return None

        mip_count = max(1, gr2_native.get_texture_mip_count(tex_ptr))
        for mip_index in range(mip_count):
            mip_width, mip_height = gr2_native.get_texture_mip_dimensions(tex_ptr, mip_index)
            if mip_width <= 0 or mip_height <= 0:
                mip_width = max(1, width >> mip_index)
                mip_height = max(1, height >> mip_index)
            rgba_data = gr2_native.copy_texture_rgba(
                tex_ptr,
                mip_index=mip_index,
                allow_native_decode=True,
            )
            if not rgba_data:
                continue
            return (
                self._make_all_zero_alpha_opaque(rgba_data),
                mip_width,
                mip_height,
                mip_index,
            )

        return None

    def _refresh_embedded_texture_image(self, image, tex_ptr, tex_name: str, width: int, height: int) -> bool:
        """Re-decode a packed embedded texture image when no external file backs it."""
        if not image or self._image_has_real_external_source(image):
            return False
        if not getattr(image, "packed_file", None) and not image.get("gr2_embedded_texture", False):
            return False

        mip_count = max(1, gr2_native.get_texture_mip_count(tex_ptr))
        decoded = self._decode_embedded_texture_pixels(tex_ptr, width, height)
        if not decoded:
            return False
        rgba_data, mip_width, mip_height, mip_index = decoded
        written = self._write_embedded_texture_pixels(
            image,
            rgba_data,
            mip_width,
            mip_height,
            tex_name,
            mip_index,
        )
        if written:
            image["gr2_texture_mip_count"] = int(mip_count)
            image["gr2_embedded_available_mips"] = int(mip_count)
        return written

    def _load_embedded_texture(self, tex_ptr, tex_name: str, width: int, height: int):
        """Decode an embedded GR2 texture, falling back to lower mips if needed."""
        mip_count = max(1, gr2_native.get_texture_mip_count(tex_ptr))
        decoded = self._decode_embedded_texture_pixels(tex_ptr, width, height)
        if not decoded:
            return None

        rgba_data, mip_width, mip_height, mip_index = decoded
        image = bpy.data.images.new(tex_name, mip_width, mip_height, alpha=True)
        if self._write_embedded_texture_pixels(image, rgba_data, mip_width, mip_height, tex_name, mip_index):
            image["gr2_texture_mip_count"] = int(mip_count)
            image["gr2_embedded_available_mips"] = int(mip_count)
            return image
        return None

    def _import_materials(self):
        """Import materials from GR2 data"""
        if not self.gr2_file:
            return
        
        import os
        
        # First, load all textures into a cache
        texture_cache = {}  # name -> bpy.types.Image
        gr2_dir = os.path.dirname(self.filepath)
        
        # Try to load embedded textures from GR2 file
        try:
            tex_count = self.gr2_file.texture_count
            print(f"BlenderGR2rs: Found {tex_count} textures in file")
            
            for tex_idx in range(tex_count):
                try:
                    tex_ptr = self.gr2_file.get_texture(tex_idx)
                    if not tex_ptr:
                        continue
                    
                    tex_name = gr2_native.get_texture_name(tex_ptr) or f"Texture_{tex_idx}"
                    width, height = gr2_native.get_texture_dimensions(tex_ptr)
                    
                    print(f"BlenderGR2rs: Texture '{tex_name}' dimensions: {width}x{height}")
                    
                    # Projection compaction relies on the exact embedded bytes;
                    # otherwise preserve the game-friendly external preference.
                    force_embedded = tex_idx in getattr(
                        self,
                        "_required_embedded_texture_indices",
                        set(),
                    )
                    image = (
                        None
                        if force_embedded
                        else self._load_external_texture(gr2_dir, tex_name)
                    )
                    if image:
                        image["gr2_texture_index"] = int(tex_idx)
                        image["gr2_texture_name"] = tex_name
                        image[
                            gr2_customization.SOURCE_TEXTURE_IMPORTED_NAME_PROPERTY
                        ] = tex_name
                        image["gr2_source_path"] = self.filepath
                        snapshot_gr2_image_baseline(image)
                        self.texture_images_by_index[int(tex_idx)] = image
                        self._cache_texture(texture_cache, tex_name, image)
                        print(f"BlenderGR2rs: Loaded external texture '{tex_name}'")
                        continue

                    image = self._load_embedded_texture(tex_ptr, tex_name, width, height)
                    if image:
                        image["gr2_texture_index"] = int(tex_idx)
                        image["gr2_texture_name"] = tex_name
                        image[
                            gr2_customization.SOURCE_TEXTURE_IMPORTED_NAME_PROPERTY
                        ] = tex_name
                        image["gr2_source_path"] = self.filepath
                        self.texture_images_by_index[int(tex_idx)] = image
                        self._cache_texture(texture_cache, tex_name, image)
                        print(
                            f"BlenderGR2rs: Loaded embedded texture "
                            f"'{tex_name}' ({image.size[0]}x{image.size[1]})"
                        )
                        continue
                        
                except Exception as e:
                    print(f"BlenderGR2rs: Error loading texture {tex_idx}: {e}")
        except Exception as e:
            print(f"BlenderGR2rs: Error getting texture count: {e}")
        
        self.texture_cache = texture_cache
        
        # Now import materials
        try:
            mat_count = self.gr2_file.material_count
            print(f"BlenderGR2rs: Found {mat_count} materials")
            
            for idx in range(mat_count):
                if getattr(self, "only_material_indices", None) is not None and idx not in self.only_material_indices:
                    continue
                try:
                    mat_ptr = self.gr2_file.get_material(idx)
                    if mat_ptr:
                        mat_name = gr2_native.get_material_name(mat_ptr) or f"Material_{idx}"
                    else:
                        mat_name = f"Material_{idx}"
                    
                    material = bpy.data.materials.new(name=mat_name)
                    material.use_nodes = True
                    material["gr2_material_index"] = int(idx)
                    material["gr2_material_name"] = mat_name
                    material["gr2_source_path"] = self.filepath
                    
                    # Check if material has diffuse color (no texture) based on map count
                    # From official viewer: textured materials have "Sub-mapped channels: 0"
                    # Diffuse color materials have "Sub-mapped channels: 1 Diffuse Color"
                    is_diffuse_color_only = False
                    if mat_ptr:
                        map_count = gr2_native.get_material_map_count(mat_ptr)
                        if map_count > 0 and gr2_native.material_has_diffuse_color_map(mat_ptr):
                            is_diffuse_color_only = True
                    
                    # Setup material textures (skip name matching for diffuse color materials)
                    self._setup_material_textures(material, mat_ptr, mat_name, texture_cache, 
                                                   force_diffuse_color=is_diffuse_color_only)
                    snapshot_gr2_material_baseline(material)
                    
                    self.materials[idx] = material
                    # Cache by pointer value for mesh material binding lookup
                    if mat_ptr and mat_ptr.value is not None:
                        self.material_ptr_cache[mat_ptr.value] = material
                    print(f"BlenderGR2rs: Imported material '{material.name}' (ptr={mat_ptr.value if mat_ptr else 'None'}, diffuse_only={is_diffuse_color_only})")
                except Exception as e:
                    print(f"BlenderGR2rs: Error importing material {idx}: {e}")
                    # Create a placeholder material
                    material = bpy.data.materials.new(name=f"Material_{idx}")
                    material.use_nodes = True
                    material["gr2_material_index"] = int(idx)
                    material["gr2_material_name"] = f"Material_{idx}"
                    material["gr2_source_path"] = self.filepath
                    snapshot_gr2_material_baseline(material)
                    self.materials[idx] = material
        except Exception as e:
            print(f"BlenderGR2rs: Error getting material count: {e}")

    def _cache_texture(self, cache: dict, name: str, image):
        """Cache a texture by various name forms"""
        base_name = name.replace('\\', '/').split('/')[-1]
        stem = base_name.rsplit('.', 1)[0] if '.' in base_name else base_name
        cache[name] = image
        cache[base_name] = image
        cache[base_name.lower()] = image
        cache[stem] = image
        cache[stem.lower()] = image

    def _normalize_texture_key(self, name: str) -> str:
        """Normalize a texture name for cache keys"""
        if not name:
            return ""
        base_name = name.replace('\\', '/').split('/')[-1]
        stem = base_name.rsplit('.', 1)[0] if '.' in base_name else base_name
        return stem.lower()

    def _find_cached_texture(self, cache: dict, tex_name: str):
        """Find a cached texture by various name forms"""
        if not tex_name:
            return None
        if tex_name in cache:
            return cache[tex_name]
        base_name = tex_name.replace('\\', '/').split('/')[-1]
        stem = base_name.rsplit('.', 1)[0] if '.' in base_name else base_name
        for key in [base_name, base_name.lower(), stem, stem.lower()]:
            if key in cache:
                return cache[key]
        return None

    def _get_material_texture_candidates(self, mat_ptr) -> Tuple[List[str], bool]:
        """Collect possible diffuse texture names for a material"""
        names: List[str] = []
        has_texture_ref = False

        if not mat_ptr:
            return names, has_texture_ref

        color_map_only = gr2_native.material_has_diffuse_color_map(mat_ptr)
        has_real_texture_ptr = False

        def add_name(name: str):
            if name and name not in names:
                names.append(name)

        def is_texture_name(name: str) -> bool:
            if not name:
                return False
            lower = name.lower()
            if lower.endswith(('.dds', '.tga', '.png', '.jpg', '.jpeg', '.bmp')):
                return True
            return self._find_cached_texture(self.texture_cache, name) is not None

        diffuse_tex = gr2_native.get_material_diffuse_texture(mat_ptr)
        if diffuse_tex:
            has_real_texture_ptr = True
            has_texture_ref = True
            add_name(gr2_native.get_texture_name(diffuse_tex))

        direct_tex = gr2_native.get_material_direct_texture(mat_ptr)
        if direct_tex:
            has_real_texture_ptr = True
            has_texture_ref = True
            add_name(gr2_native.get_texture_name(direct_tex))

        map_count = gr2_native.get_material_map_count(mat_ptr)
        for i in range(map_count):
            usage = gr2_native.get_material_map_usage(mat_ptr, i) or ""
            usage_lower = usage.lower()
            is_diffuse = "diffuse" in usage_lower or "albedo" in usage_lower or "base" in usage_lower
            if not is_diffuse and "color" in usage_lower:
                if "specular" not in usage_lower and "ambient" not in usage_lower and "emiss" not in usage_lower:
                    is_diffuse = True
            if not is_diffuse:
                continue

            tex_ptr = gr2_native.get_material_map_texture(mat_ptr, i)
            tex_name = gr2_native.get_material_map_texture_name(mat_ptr, i)
            if tex_ptr:
                has_real_texture_ptr = True
                has_texture_ref = True
                if tex_name:
                    add_name(tex_name)
                else:
                    add_name(gr2_native.get_texture_name(tex_ptr))
            elif tex_name and is_texture_name(tex_name):
                has_texture_ref = True
                add_name(tex_name)

        # If this material only has a diffuse-color map and we couldn't resolve any
        # texture names at all, treat it as non-textured. Otherwise, keep any names
        # we found (some exporters store texture references by name only).
        if color_map_only and not has_real_texture_ptr and not names:
            return [], False

        return names, has_texture_ref

    def _load_external_texture(self, directory: str, tex_name: str):
        """Try to load external texture file"""
        
        if os.path.isfile(tex_name):
            try:
                image = bpy.data.images.load(tex_name)
                self._configure_loaded_image(image, tex_name)
                snapshot_gr2_image_baseline(image)
                return image
            except Exception:
                pass

        # Clean up texture name
        base_name = tex_name.replace('\\', '/').split('/')[-1]
        stem = base_name.rsplit('.', 1)[0] if '.' in base_name else base_name
        
        # Try common extensions
        extensions = ['.dds', '.png', '.tga', '.jpg', '.jpeg', '.bmp', '']
        
        for ext in extensions:
            # Try with extension
            for name in [base_name, stem + ext, stem]:
                filepath = os.path.join(directory, name)
                if os.path.exists(filepath):
                    try:
                        image = bpy.data.images.load(filepath)
                        self._configure_loaded_image(image, filepath)
                        snapshot_gr2_image_baseline(image)
                        return image
                    except Exception:
                        pass
        return None

    def _configure_loaded_image(self, image, source_path: str = ""):
        """Normalize Blender Image settings for GR2 textures.

        Many GR2 pipelines store masks/specular/etc in the DDS alpha channel while still
        relying on the RGB data even when alpha == 0. Some loaders mark DDS as premultiplied,
        which can cause RGB to appear black where alpha is 0. Treat DDS alpha as channel-packed
        to preserve RGB.
        """
        if not image:
            return

        try:
            prev_alpha_mode = getattr(image, "alpha_mode", None)
            # Granny-era game textures are color maps first.  Their alpha channel
            # is frequently mask/specular data, not material opacity, so keep RGB
            # independent of alpha for Blender's color output.
            try:
                image.alpha_mode = "CHANNEL_PACKED"
            except Exception:
                image.alpha_mode = "STRAIGHT"
            if getattr(image, "colorspace_settings", None):
                try:
                    image.colorspace_settings.name = "sRGB"
                except Exception:
                    pass

            if prev_alpha_mode and prev_alpha_mode != getattr(image, "alpha_mode", None):
                print(f"BlenderGR2rs: Set image alpha_mode='{image.alpha_mode}' for '{image.name}'")
        except Exception:
            pass
        gr2_texture_tools.update_texture_metadata(image, source_path)

    def _set_principled_default(self, principled, names, value):
        """Set the first matching unlinked Principled BSDF input."""
        if not principled:
            return
        for name in names:
            socket = principled.inputs.get(name)
            if not socket or socket.is_linked:
                continue
            try:
                socket.default_value = value
            except Exception:
                pass
            return

    def _configure_gr2_material_preview(self, material, principled=None):
        """Use opaque legacy color-map material settings for GR2 previews.

        Granny Viewer renders these assets through a fixed-function, non-PBR
        path. Blender's modern material defaults can make the same textures look
        faded or semi-transparent, especially in Material Preview with AgX.
        """
        if not material:
            return

        try:
            color = list(material.diffuse_color)
            while len(color) < 4:
                color.append(1.0)
            color[3] = 1.0
            material.diffuse_color = color
        except Exception:
            pass

        try:
            material.blend_method = "OPAQUE"
        except Exception:
            pass
        try:
            material.show_transparent_back = False
        except Exception:
            pass

        self._set_principled_default(principled, ("Alpha",), 1.0)
        self._set_principled_default(principled, ("Metallic",), 0.0)
        self._set_principled_default(principled, ("Roughness",), 1.0)
        self._set_principled_default(principled, ("Specular IOR Level", "Specular"), 0.0)


    def _setup_material_textures(self, material, mat_ptr, mat_name: str, texture_cache: dict, force_diffuse_color: bool = False):
        """Setup textures for a material using Principled BSDF
        
        Args:
            force_diffuse_color: If True, prefer a placeholder diffuse color when no texture is resolved.
        """
        if not material.use_nodes:
            return
        
        nodes = material.node_tree.nodes
        links = material.node_tree.links
        
        # Find Principled BSDF node
        principled = None
        for node in nodes:
            if node.type == 'BSDF_PRINCIPLED':
                principled = node
                break
        
        if not principled:
            return

        self._configure_gr2_material_preview(material, principled)
        pbr_scalars = gr2_native.get_material_pbr_scalars(mat_ptr)
        if pbr_scalars:
            diffuse = pbr_scalars["diffuse_color"]
            material.diffuse_color = diffuse
            self._set_principled_default(
                principled,
                ("Base Color",),
                diffuse,
            )
            self._set_principled_default(
                principled,
                ("Metallic",),
                pbr_scalars["metallic"],
            )
            self._set_principled_default(
                principled,
                ("Roughness",),
                pbr_scalars["roughness"],
            )
        
        placeholder_diffuse_color = (0.8, 0.2, 0.2, 1.0)
        diffuse_only_color = None
        if force_diffuse_color:
            # Material uses solid diffuse color - the actual value is in extended data which
            # we don't parse yet, so keep a visible placeholder (common for cloth/sash).
            diffuse_only_color = placeholder_diffuse_color
        
        declared_maps = []
        if mat_ptr:
            gr2_dir = os.path.dirname(self.filepath)
            for map_index in range(gr2_native.get_material_map_count(mat_ptr)):
                usage = (
                    gr2_native.get_material_map_usage(mat_ptr, map_index)
                    or "diffuse"
                )
                tex_ptr = gr2_native.get_material_map_texture(
                    mat_ptr,
                    map_index,
                )
                tex_name = gr2_native.get_material_map_texture_name(
                    mat_ptr,
                    map_index,
                )
                if not tex_name and tex_ptr:
                    tex_name = gr2_native.get_texture_name(tex_ptr)
                if not tex_name:
                    continue
                mapped_image = self._find_cached_texture(
                    texture_cache,
                    tex_name,
                )
                if mapped_image is None:
                    mapped_image = self._load_external_texture(
                        gr2_dir,
                        tex_name,
                    )
                    if mapped_image is not None:
                        self._cache_texture(
                            texture_cache,
                            tex_name,
                            mapped_image,
                        )
                if mapped_image is not None:
                    declared_maps.append((str(usage), mapped_image))

        if declared_maps:
            view_cache = getattr(self, "_texture_color_space_views", None)
            if view_cache is None:
                view_cache = {}
                self._texture_color_space_views = view_cache
            resolved_maps = []
            for usage, source_image in declared_maps:
                uses_color = material_usage_uses_color_space(usage)
                key = (int(source_image.as_pointer()), uses_color)
                mapped_image = view_cache.get(key)
                if mapped_image is None:
                    if uses_color:
                        mapped_image = source_image
                        try:
                            mapped_image.colorspace_settings.name = "sRGB"
                        except Exception:
                            pass
                    else:
                        mapped_image = source_image.copy()
                        mapped_image.name = f"{source_image.name}__Data"
                        mapped_image["gr2_texture_view_source"] = source_image.name
                        try:
                            mapped_image.colorspace_settings.name = "Non-Color"
                        except Exception:
                            pass
                    view_cache[key] = mapped_image
                resolved_maps.append((usage, mapped_image))
            declared_maps = resolved_maps

        if declared_maps:
            for map_index, (usage, mapped_image) in enumerate(declared_maps):
                usage_lower = usage.lower()
                usage_kind = classify_material_usage(usage)
                tex_node = nodes.new("ShaderNodeTexImage")
                tex_node.image = mapped_image
                tex_node.location = (-500, 300 - map_index * 220)
                tex_node["gr2_texture_usage"] = usage_lower

                target = None
                output = tex_node.outputs.get("Color")
                if usage_kind == "diffuse":
                    target = principled.inputs.get("Base Color")
                elif usage_kind == "metallic":
                    target = principled.inputs.get("Metallic")
                elif usage_kind == "roughness":
                    target = principled.inputs.get("Roughness")
                elif usage_kind == "alpha":
                    target = principled.inputs.get("Alpha")
                    alpha_output = tex_node.outputs.get("Alpha")
                    if alpha_output is not None:
                        output = alpha_output
                    try:
                        if hasattr(material, "surface_render_method"):
                            material.surface_render_method = "DITHERED"
                        elif hasattr(material, "blend_method"):
                            material.blend_method = "HASHED"
                        material.show_transparent_back = True
                    except (AttributeError, TypeError, ValueError):
                        pass
                elif usage_kind == "emissive":
                    target = principled.inputs.get("Emission Color")
                    if target is None:
                        target = principled.inputs.get("Emission")
                elif usage_kind == "specular":
                    target = principled.inputs.get("Specular IOR Level")
                    if target is None:
                        target = principled.inputs.get("Specular")
                elif usage_kind == "normal":
                    normal_map = nodes.new("ShaderNodeNormalMap")
                    normal_map.location = (-250, 300 - map_index * 220)
                    links.new(output, normal_map.inputs["Color"])
                    output = normal_map.outputs["Normal"]
                    target = principled.inputs.get("Normal")
                elif usage_kind == "height":
                    bump = nodes.new("ShaderNodeBump")
                    bump.location = (-250, 300 - map_index * 220)
                    links.new(output, bump.inputs["Height"])
                    output = bump.outputs["Normal"]
                    target = principled.inputs.get("Normal")
                if target is not None and output is not None:
                    links.new(output, target)
                print(
                    f"BlenderGR2rs: Assigned {usage!r} texture "
                    f"'{mapped_image.name}' to material '{material.name}'"
                )
            return

        # Check if material has a texture reference in GR2 data
        image = None
        texture_names, has_texture_ref = self._get_material_texture_candidates(mat_ptr)
        
        for tex_name in texture_names:
            image = self._find_cached_texture(texture_cache, tex_name)
            if image:
                break
        
        # Resolve only declared or name-matched sibling textures. Loading every
        # image beside a GR2 can pull unrelated files into Blender (notably when
        # exporting to a shared temp directory) and scales poorly on game trees.
        if not image:
            gr2_dir = os.path.dirname(self.filepath)
            for candidate in [*texture_names, mat_name]:
                if not candidate:
                    continue
                image = self._load_external_texture(gr2_dir, candidate)
                if image:
                    self._cache_texture(texture_cache, candidate, image)
                    break

        # 2. Try matching by material name (even if GR2 has no explicit texture refs).
        if not image and mat_name:
            base_name = mat_name.replace('\\', '/').split('/')[-1]
            stem = base_name.rsplit('.', 1)[0] if '.' in base_name else base_name
            for key in [mat_name, base_name, base_name.lower(), stem, stem.lower()]:
                image = self._find_cached_texture(texture_cache, key)
                if image:
                    break
        
        # 3. Try partial match
        if not image and mat_name:
            mat_lower = mat_name.lower()
            for key, tex in texture_cache.items():
                if mat_lower in key.lower() or key.lower() in mat_lower:
                    image = tex
                    break
        
        if image:
            # Create image texture node
            tex_node = nodes.new('ShaderNodeTexImage')
            tex_node.image = image
            tex_node.location = (-300, 300)
            try:
                tex_node.extension = 'REPEAT'
                tex_node.interpolation = 'Linear'
            except Exception:
                pass

            # Connect to Principled BSDF Base Color
            links.new(tex_node.outputs['Color'], principled.inputs['Base Color'])
            print(f"BlenderGR2rs: Assigned texture '{image.name}' to material '{material.name}'")
        else:
            if diffuse_only_color:
                principled.inputs['Base Color'].default_value = diffuse_only_color
                print(f"BlenderGR2rs: Set diffuse color for material '{material.name}' (no texture)")
            # No texture - check if material has a "Diffuse Color" map (solid color)
            elif mat_ptr and gr2_native.material_has_diffuse_color_map(mat_ptr):
                # Material uses solid diffuse color - set a placeholder
                principled.inputs['Base Color'].default_value = placeholder_diffuse_color
                print(f"BlenderGR2rs: Set placeholder diffuse color for material '{material.name}'")
            else:
                # Neutral fallback instead of VertexColor (which turns black when absent)
                principled.inputs['Base Color'].default_value = (0.8, 0.8, 0.8, 1.0)
                print(f"BlenderGR2rs: No texture found for material '{material.name}'")

    def _source_material_indices(
        self,
        mesh_index: int,
        binding_count: int,
    ) -> Tuple[int, ...]:
        """Read the required native-authoritative binding material map."""
        owner_path = f"meshes[{int(mesh_index)}]"
        payload = getattr(self, "_prepared_customization", None)
        if payload is None:
            raise gr2_customization.CustomizationError(
                f"{owner_path}.material_indices",
                "missing native customization projection",
            )
        association = next(
            (
                owner
                for owner in payload.owners
                if owner.path == owner_path
            ),
            None,
        )
        if association is None:
            raise gr2_customization.CustomizationError(
                owner_path,
                "missing mesh owner association",
            )
        raw_indices = association.extra_fields.get("material_indices")
        if raw_indices is None:
            raise gr2_customization.CustomizationError(
                f"{owner_path}.material_indices",
                "missing native material binding map",
            )
        if len(raw_indices) != binding_count:
            raise gr2_customization.CustomizationError(
                f"{owner_path}.material_indices",
                f"expected {binding_count} mesh material bindings",
            )
        return tuple(int(index) for index in raw_indices)



    def _get_material_for_binding(
        self,
        mat_ptr,
        *,
        source_index: int,
        binding_path: str,
    ) -> Optional[bpy.types.Material]:
        """Resolve a non-null binding by its native-proven source index."""
        if not self.import_materials:
            return None
        if source_index < 0:
            raise gr2_customization.CustomizationError(
                binding_path,
                "non-null binding has no source material",
            )
        material = self.materials.get(source_index)
        if material is None:
            raise gr2_customization.CustomizationError(
                binding_path,
                f"source material index {source_index} was not imported",
            )
        if mat_ptr and mat_ptr.value is not None:
            self.material_ptr_cache[mat_ptr.value] = material
        return material

    def _apply_triangle_groups(self, mesh, groups: List[dict], material_count: int):
        """Assign polygon material indices based on triangle groups"""
        if not groups:
            return

        face_count = len(mesh.polygons)
        for group in groups:
            mat_index = group.get('material_index', 0)
            tri_first = group.get('tri_first', 0)
            tri_count = group.get('tri_count', 0)
            if tri_count <= 0 or tri_first < 0:
                continue
            if mat_index < 0 or mat_index >= material_count:
                continue
            start = tri_first
            end = min(tri_first + tri_count, face_count)
            for face_index in range(start, end):
                mesh.polygons[face_index].material_index = mat_index

