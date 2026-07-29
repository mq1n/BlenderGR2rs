"""Texture flag, alpha-mask, and DDS mipmap helpers for BlenderGR2rs."""

import os
import struct

import bpy

GR2_TEXTURE_FLAG_ALPHA_SPECULAR = 1 << 5
GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK = 1 << 6


def texture_flags(image) -> int:
    if image is None:
        return 0
    try:
        return int(image.get("gr2_texture_flags", 0) or 0)
    except Exception:
        return 0


def texture_has_flag(image, flag: int) -> bool:
    return bool(texture_flags(image) & int(flag))


def set_texture_flag(image, flag: int, value: bool) -> int:
    flags = texture_flags(image)
    flag = int(flag)
    if value:
        flags |= flag
    else:
        flags &= ~flag
    if image is not None:
        image["gr2_texture_flags"] = int(flags)
        image["gr2_texture_alpha_specular"] = bool(flags & GR2_TEXTURE_FLAG_ALPHA_SPECULAR)
        image["gr2_texture_auto_alpha_mask"] = bool(flags & GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK)
        if flag == GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK and not value:
            image["gr2_alpha_mask_auto_generate"] = False
    return int(flags)


def read_dds_metadata(filepath: str) -> dict:
    try:
        path = bpy.path.abspath(filepath or "")
    except Exception:
        path = filepath or ""
    if not path or not os.path.isfile(path):
        return {}

    try:
        with open(path, "rb") as handle:
            data = handle.read(128)
    except OSError:
        return {}
    if len(data) < 128 or data[:4] != b"DDS ":
        return {}

    try:
        header = struct.unpack("<31I", data[4:128])
    except struct.error:
        return {}

    mip_count = int(header[6] or 1)
    return {
        "width": int(header[3]),
        "height": int(header[2]),
        "mip_count": max(1, mip_count),
        "flags": int(header[1]),
    }


def update_texture_metadata(image, source_path: str = ""):
    if image is None:
        return
    path = source_path or getattr(image, "filepath_raw", "") or getattr(image, "filepath", "") or ""
    metadata = read_dds_metadata(path)
    if metadata:
        image["gr2_dds_mip_count"] = int(metadata["mip_count"])
        image["gr2_dds_width"] = int(metadata["width"])
        image["gr2_dds_height"] = int(metadata["height"])
        image["gr2_texture_mip_count"] = int(metadata["mip_count"])
    else:
        for key in ("gr2_dds_mip_count", "gr2_dds_width", "gr2_dds_height"):
            if key in image:
                del image[key]
        image["gr2_texture_mip_count"] = int(full_mip_count_for_size(
            int(image.size[0]) if image.size else 0,
            int(image.size[1]) if image.size else 0,
        ))


def full_mip_count_for_size(width: int, height: int) -> int:
    width = max(0, int(width or 0))
    height = max(0, int(height or 0))
    if width <= 0 or height <= 0:
        return 0
    count = 1
    while width > 1 or height > 1:
        width = max(1, width // 2)
        height = max(1, height // 2)
        count += 1
    return count


def image_mip_count(image) -> int:
    if image is None:
        return 0
    for key in ("gr2_texture_mip_count", "gr2_dds_mip_count"):
        try:
            value = int(image.get(key, 0) or 0)
        except Exception:
            value = 0
        if value > 0:
            return value
    width = int(image.size[0]) if image.size else 0
    height = int(image.size[1]) if image.size else 0
    return full_mip_count_for_size(width, height)


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, float(value)))


def _image_pixels(image) -> tuple[list[float], int, int]:
    if image is None or not image.size:
        return [], 0, 0
    width = int(image.size[0])
    height = int(image.size[1])
    if width <= 0 or height <= 0:
        return [], 0, 0
    pixels = list(image.pixels)
    expected = width * height * 4
    if len(pixels) < expected:
        return [], 0, 0
    return pixels[:expected], width, height


def apply_alpha_mask_to_pixels(
    pixels: list[float],
    *,
    threshold: float = 0.5,
    softness: float = 0.0,
    invert: bool = False,
) -> list[float]:
    threshold = _clamp01(threshold)
    softness = max(0.0, min(1.0, float(softness or 0.0)))
    output = list(pixels)
    low = threshold - (softness * 0.5)
    high = threshold + (softness * 0.5)
    span = max(1e-6, high - low)
    for index in range(0, len(output), 4):
        r, g, b = output[index], output[index + 1], output[index + 2]
        luminance = _clamp01((0.2126 * r) + (0.7152 * g) + (0.0722 * b))
        if softness <= 0.0:
            alpha = 1.0 if luminance >= threshold else 0.0
        else:
            alpha = _clamp01((luminance - low) / span)
            alpha = alpha * alpha * (3.0 - (2.0 * alpha))
        output[index + 3] = 1.0 - alpha if invert else alpha
    return output


def generate_alpha_mask(
    image,
    *,
    threshold: float = 0.5,
    softness: float = 0.0,
    invert: bool = False,
) -> bool:
    pixels, width, height = _image_pixels(image)
    if not pixels or width <= 0 or height <= 0:
        return False

    pixels = apply_alpha_mask_to_pixels(
        pixels,
        threshold=threshold,
        softness=softness,
        invert=invert,
    )
    image.pixels = pixels
    try:
        image.alpha_mode = "CHANNEL_PACKED"
    except Exception:
        pass
    image["gr2_alpha_mask_threshold"] = float(threshold)
    image["gr2_alpha_mask_softness"] = float(softness)
    image["gr2_alpha_mask_invert"] = bool(invert)
    image["gr2_alpha_mask_auto_generate"] = True
    image["gr2_alpha_mask_manual"] = False
    set_texture_flag(image, GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK, True)
    image.update()
    return True


def _next_mip(pixels: list[float], width: int, height: int) -> tuple[list[float], int, int]:
    next_width = max(1, width // 2)
    next_height = max(1, height // 2)
    result = [0.0] * (next_width * next_height * 4)
    for y in range(next_height):
        for x in range(next_width):
            accum = [0.0, 0.0, 0.0, 0.0]
            samples = 0
            for sy in range(y * 2, min(height, (y * 2) + 2)):
                for sx in range(x * 2, min(width, (x * 2) + 2)):
                    source = ((sy * width) + sx) * 4
                    accum[0] += pixels[source]
                    accum[1] += pixels[source + 1]
                    accum[2] += pixels[source + 2]
                    accum[3] += pixels[source + 3]
                    samples += 1
            target = ((y * next_width) + x) * 4
            inv = 1.0 / max(1, samples)
            result[target] = accum[0] * inv
            result[target + 1] = accum[1] * inv
            result[target + 2] = accum[2] * inv
            result[target + 3] = accum[3] * inv
    return result, next_width, next_height


def _rgba_floats_to_bgra_bytes(pixels: list[float]) -> bytes:
    data = bytearray(len(pixels))
    out = 0
    for index in range(0, len(pixels), 4):
        r = int(round(_clamp01(pixels[index]) * 255.0))
        g = int(round(_clamp01(pixels[index + 1]) * 255.0))
        b = int(round(_clamp01(pixels[index + 2]) * 255.0))
        a = int(round(_clamp01(pixels[index + 3]) * 255.0))
        data[out] = b
        data[out + 1] = g
        data[out + 2] = r
        data[out + 3] = a
        out += 4
    return bytes(data)


def dds_mip_levels_from_image(
    image,
    *,
    save_mipmaps: bool = True,
    bake_auto_alpha_mask: bool = True,
) -> tuple[list[tuple[int, int, list[float]]], int, int]:
    pixels, width, height = _image_pixels(image)
    if not pixels:
        return [], 0, 0

    if (
        bake_auto_alpha_mask
        and texture_has_flag(image, GR2_TEXTURE_FLAG_AUTO_ALPHA_MASK)
        and bool(image.get("gr2_alpha_mask_auto_generate", False))
    ):
        pixels = apply_alpha_mask_to_pixels(
            pixels,
            threshold=float(image.get("gr2_alpha_mask_threshold", 0.5) or 0.5),
            softness=float(image.get("gr2_alpha_mask_softness", 0.0) or 0.0),
            invert=bool(image.get("gr2_alpha_mask_invert", False)),
        )

    levels = [(width, height, pixels)]
    if save_mipmaps:
        mip_pixels = pixels
        mip_width = width
        mip_height = height
        while mip_width > 1 or mip_height > 1:
            mip_pixels, mip_width, mip_height = _next_mip(mip_pixels, mip_width, mip_height)
            levels.append((mip_width, mip_height, mip_pixels))
    return levels, width, height


def write_dds_rgba(
    image,
    filepath: str,
    *,
    save_mipmaps: bool = True,
    bake_auto_alpha_mask: bool = True,
) -> int:
    levels, width, height = dds_mip_levels_from_image(
        image,
        save_mipmaps=save_mipmaps,
        bake_auto_alpha_mask=bake_auto_alpha_mask,
    )
    if not levels:
        raise ValueError("Image has no readable RGBA pixels")

    mip_count = len(levels)
    flags = 0x0000100F
    if mip_count > 1:
        flags |= 0x00020000
    caps = 0x00001000
    if mip_count > 1:
        caps |= 0x00000008 | 0x00400000

    ddspf = (
        32,
        0x00000041,
        0,
        32,
        0x00FF0000,
        0x0000FF00,
        0x000000FF,
        0xFF000000,
    )
    header = (
        124,
        flags,
        int(height),
        int(width),
        int(width) * 4,
        0,
        int(mip_count),
        *([0] * 11),
        *ddspf,
        caps,
        0,
        0,
        0,
        0,
    )

    directory = os.path.dirname(filepath)
    if directory:
        os.makedirs(directory, exist_ok=True)
    with open(filepath, "wb") as handle:
        handle.write(b"DDS ")
        handle.write(struct.pack("<31I", *header))
        for _mip_width, _mip_height, mip_pixels in levels:
            handle.write(_rgba_floats_to_bgra_bytes(mip_pixels))

    update_texture_metadata(image, filepath)
    image["gr2_dds_last_saved_mip_count"] = int(mip_count)
    return int(mip_count)
