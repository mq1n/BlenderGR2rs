"""Canonical material-map usage classification shared by Blender bridges."""

from __future__ import annotations


__all__ = [
    "classify_material_usage",
    "material_usage_uses_color_space",
    "merge_material_usages",
]


def classify_material_usage(usage: str) -> str | None:
    """Map Granny and PBR usage labels to Blender shader semantics."""
    normalized = str(usage).strip().casefold()
    if (
        "diffuse" in normalized
        or "albedo" in normalized
        or "base" in normalized
        or (
            "color" in normalized
            and not any(
                token in normalized
                for token in ("specular", "ambient", "emiss", "illum")
            )
        )
    ):
        return "diffuse"
    if (
        "ambient" in normalized
        or "occlusion" in normalized
        or normalized in {"ao", "ambient color"}
    ):
        return "ambient_occlusion"
    if "metal" in normalized:
        return "metallic"
    if "rough" in normalized:
        return "roughness"
    if "alpha" in normalized or "opacity" in normalized:
        return "alpha"
    if "emiss" in normalized or "illum" in normalized:
        return "emissive"
    if "specular" in normalized:
        return "specular"
    if "normal" in normalized or "bump" in normalized:
        return "normal"
    if "height" in normalized or "displace" in normalized:
        return "height"
    return None


def material_usage_uses_color_space(usage: str) -> bool:
    """Return whether image colors must remain color-managed rather than data."""
    return classify_material_usage(usage) in {"diffuse", "emissive"}


def merge_material_usages(
    declared_usage: str,
    discovered_usages: set[str],
) -> set[str]:
    """Merge an imported Granny label with graph-derived portable map keys."""
    merged = set(discovered_usages)
    declared = classify_material_usage(declared_usage)
    if declared is not None:
        merged.add(declared)
    return merged
