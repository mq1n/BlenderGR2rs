"""Pure image-pixel validation and deterministic GR2 RGBA8 encoding."""

from __future__ import annotations

import math
from typing import Sequence


__all__ = ["checked_rgba_component_count", "rgba8_bytes"]


_GR2_INT32_MAX = 2_147_483_647


def checked_rgba_component_count(width: int, height: int, image_name: str) -> int:
    """Return the RGBA component count after checking GR2 allocation bounds."""
    width = int(width)
    height = int(height)
    label = str(image_name)
    if width <= 0 or height <= 0:
        raise ValueError(
            f"image {label!r} has invalid dimensions {width}x{height}; "
            "width and height must be positive"
        )

    row_stride = width * 4
    component_count = row_stride * height
    if (
        width > _GR2_INT32_MAX
        or height > _GR2_INT32_MAX
        or row_stride > _GR2_INT32_MAX
        or component_count > _GR2_INT32_MAX
    ):
        raise ValueError(
            f"image {label!r} dimensions {width}x{height} exceed the "
            "GR2 RGBA8 allocation limit"
        )
    return component_count


def rgba8_bytes(
    pixels: Sequence[float],
    *,
    width: int,
    height: int,
    image_name: str,
) -> bytes:
    """Quantize row-major Blender RGBA floats without changing orientation."""
    component_count = checked_rgba_component_count(width, height, image_name)
    actual_count = len(pixels)
    if actual_count != component_count:
        raise ValueError(
            f"image {str(image_name)!r} exposes {actual_count} pixel components; "
            f"expected exactly {component_count} for {int(width)}x{int(height)} RGBA"
        )

    encoded = bytearray(component_count)
    for index, component in enumerate(pixels):
        value = float(component)
        if not math.isfinite(value):
            raise ValueError(
                f"image {str(image_name)!r} pixel component {index} is non-finite"
            )
        if value <= 0.0:
            encoded[index] = 0
        elif value >= 1.0:
            encoded[index] = 255
        else:
            encoded[index] = int(value * 255.0 + 0.5)
    return bytes(encoded)
