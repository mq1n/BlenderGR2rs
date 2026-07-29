"""Out-of-process RAD Granny texture decoder.

Blender is sensitive to native DLL crashes. This helper keeps RAD's Granny SDK
decoder outside Blender while still letting the addon import self-contained Bink
textures with Granny Viewer parity.
"""

from __future__ import annotations

import argparse
import ctypes
import os
import sys
from ctypes import POINTER, Structure, c_bool, c_char_p, c_int32, c_uint8, c_void_p


class _FileInfoTexturePrefix(Structure):
    _pack_ = 4
    _fields_ = [
        ("art_tool_info", c_void_p),
        ("exporter_info", c_void_p),
        ("from_file_name", c_char_p),
        ("texture_count", c_int32),
        ("textures", POINTER(c_void_p)),
    ]


def _load_library(path: str):
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(os.path.dirname(path))
    loader = ctypes.WinDLL if sys.platform.startswith("win") else ctypes.CDLL
    dll = loader(path)
    dll.GrannyReadEntireFile.argtypes = [c_char_p]
    dll.GrannyReadEntireFile.restype = c_void_p
    dll.GrannyGetFileInfo.argtypes = [c_void_p]
    dll.GrannyGetFileInfo.restype = c_void_p
    if hasattr(dll, "GrannyFreeFile"):
        dll.GrannyFreeFile.argtypes = [c_void_p]
        dll.GrannyFreeFile.restype = None
    dll.GrannyCopyTextureImage.argtypes = [
        c_void_p,
        c_int32,
        c_int32,
        c_void_p,
        c_int32,
        c_int32,
        c_int32,
        c_void_p,
    ]
    dll.GrannyCopyTextureImage.restype = c_bool
    return dll


def _encode_path(path: str) -> bytes:
    try:
        return path.encode("utf-8")
    except UnicodeEncodeError:
        return os.fsencode(path)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--dll", required=True)
    parser.add_argument("--file", required=True)
    parser.add_argument("--texture-index", required=True, type=int)
    parser.add_argument("--mip-index", required=True, type=int)
    parser.add_argument("--width", required=True, type=int)
    parser.add_argument("--height", required=True, type=int)
    parser.add_argument("--out", required=True)
    args = parser.parse_args()

    if args.width <= 0 or args.height <= 0:
        print("invalid dimensions", file=sys.stderr)
        return 2
    byte_count = args.width * args.height * 4
    if byte_count <= 0 or byte_count > 256 * 1024 * 1024:
        print("invalid byte count", file=sys.stderr)
        return 2

    dll = _load_library(args.dll)
    rgba8888 = c_void_p.in_dll(dll, "GrannyRGBA8888PixelFormat").value
    if not rgba8888:
        print("GrannyRGBA8888PixelFormat unavailable", file=sys.stderr)
        return 3

    handle = dll.GrannyReadEntireFile(_encode_path(args.file))
    if not handle:
        print(f"failed to read {args.file}", file=sys.stderr)
        return 4

    try:
        info_ptr = dll.GrannyGetFileInfo(c_void_p(handle))
        if not info_ptr:
            print("GrannyGetFileInfo returned null", file=sys.stderr)
            return 5
        info = _FileInfoTexturePrefix.from_address(info_ptr)
        if args.texture_index < 0 or args.texture_index >= int(info.texture_count):
            print("texture index out of range", file=sys.stderr)
            return 6
        texture = info.textures[args.texture_index]
        if not texture:
            print("texture pointer is null", file=sys.stderr)
            return 7

        pixels = (c_uint8 * byte_count)()
        ok = dll.GrannyCopyTextureImage(
            c_void_p(texture),
            0,
            int(args.mip_index),
            c_void_p(rgba8888),
            int(args.width),
            int(args.height),
            int(args.width * 4),
            pixels,
        )
        if not ok:
            print("GrannyCopyTextureImage failed", file=sys.stderr)
            return 8

        with open(args.out, "wb") as out_file:
            out_file.write(bytes(pixels))
        return 0
    finally:
        if hasattr(dll, "GrannyFreeFile"):
            dll.GrannyFreeFile(c_void_p(handle))


if __name__ == "__main__":
    raise SystemExit(main())
