# gr2_native.py - Native library bindings for granny_rs
# Uses ctypes to interface with the granny_rs FFI (C API)

import ctypes
from collections import OrderedDict
import json
import os
import platform
import shutil
import subprocess
import sys
import tempfile
from ctypes import (
    c_void_p, c_char_p, c_int32, c_uint32, c_uint8, c_float,
    POINTER, Structure, byref, create_string_buffer
)
from typing import Optional, List, Tuple
from pathlib import Path

# Type aliases matching granny_rs FFI
Bool32 = c_int32
Int32 = c_int32
UInt32 = c_uint32
UInt8 = c_uint8
Real32 = c_float

# Library handle
_lib: Optional[ctypes.CDLL] = None
_initialized: bool = False
_legacy_lib: Optional[ctypes.CDLL] = None
_legacy_initialized: bool = False
_legacy_rgba8888: Optional[int] = None
_legacy_file_cache: dict[str, tuple[c_void_p, c_void_p]] = {}
_texture_source_cache: dict[int, tuple[str, int]] = {}
_LEGACY_SUBPROCESS_CACHE_MAX_BYTES = 128 * 1024 * 1024
_legacy_subprocess_cache: OrderedDict[
    tuple[str, int, int, int, int, int],
    bytes,
] = OrderedDict()


class GrannyFile(Structure):
    """Opaque handle to a loaded GR2 file"""
    _fields_ = [("_opaque", c_void_p)]


class FileInfo(Structure):
    """File info structure containing counts and pointers to data"""
    pass  # Opaque - we access via FFI functions


class _FileInfoRawPrefix(Structure):
    """Prefix of granny_rs FileInfoRaw used for source/exporter metadata."""

    _pack_ = 4
    _fields_ = [
        ("art_tool_info", c_void_p),
        ("exporter_info", c_void_p),
        ("from_file_name", c_char_p),
    ]


class _LegacyFileInfoTexturePrefix(Structure):
    """Prefix of RAD Granny's granny_file_info up to the texture array."""

    _pack_ = 4
    _fields_ = [
        ("art_tool_info", c_void_p),
        ("exporter_info", c_void_p),
        ("from_file_name", c_char_p),
        ("texture_count", Int32),
        ("textures", POINTER(c_void_p)),
    ]


class _ArtToolInfoRawPrefix(Structure):
    """Prefix of granny_art_tool_info; excludes trailing variant data."""

    _pack_ = 4
    _fields_ = [
        ("from_art_tool_name", c_char_p),
        ("art_tool_major_revision", Int32),
        ("art_tool_minor_revision", Int32),
        ("art_tool_pointer_size", Int32),
        ("units_per_meter", Real32),
        ("origin", Real32 * 3),
        ("right_vector", Real32 * 3),
        ("up_vector", Real32 * 3),
        ("back_vector", Real32 * 3),
    ]


class _ExporterInfoRawPrefix(Structure):
    """Prefix of granny_exporter_info; excludes trailing variant data."""

    _pack_ = 4
    _fields_ = [
        ("exporter_name", c_char_p),
        ("exporter_major_revision", Int32),
        ("exporter_minor_revision", Int32),
        ("exporter_customization", Int32),
        ("exporter_build_number", Int32),
    ]


class _SkeletonRawPrefix(Structure):
    """Prefix of granny_skeleton for source-file model list metadata."""

    _pack_ = 4
    _fields_ = [
        ("name", c_char_p),
        ("bone_count", Int32),
        ("bones", c_void_p),
        ("lod_type", Int32),
    ]


class GrannyRsFileInfoCounts(Structure):
    """Counts of various elements in a GR2 file"""
    _fields_ = [
        ("texture_count", UInt32),
        ("material_count", UInt32),
        ("skeleton_count", UInt32),
        ("vertex_data_count", UInt32),
        ("tri_topology_count", UInt32),
        ("mesh_count", UInt32),
        ("model_count", UInt32),
        ("track_group_count", UInt32),
        ("animation_count", UInt32),
    ]


class Transform(Structure):
    """Transform structure for bones and objects"""
    _fields_ = [
        ("flags", UInt32),
        ("position", Real32 * 3),
        ("orientation", Real32 * 4),
        ("scale_shear", (Real32 * 3) * 3),
    ]


class _BoneRawPrefix(Structure):
    """Prefix of granny_bone up to LODError."""

    _pack_ = 4
    _fields_ = [
        ("name", c_char_p),
        ("parent_index", Int32),
        ("local_transform", Transform),
        ("inverse_world_4x4", Real32 * 16),
        ("lod_error", Real32),
    ]


def _get_library_path() -> Optional[Path]:
    """Get the path to the granny_rs native library"""
    system = platform.system().lower()
    machine = platform.machine().lower()
    
    # Determine library name based on platform
    if system == "windows":
        lib_name = "granny_rs.dll"
    elif system == "darwin":
        lib_name = "libgranny_rs.dylib"
    else:  # Linux and others
        lib_name = "libgranny_rs.so"
    
    # Search paths in order of preference
    search_paths = []
    lib_names = [lib_name]
    if system == "windows":
        # Blender keeps loaded DLLs locked on Windows. This sidecar name lets a
        # rebuilt native library be picked up after addon reload without killing
        # the active Blender process.
        lib_names.insert(0, "granny_rs_next7.dll")
        lib_names.insert(1, "granny_rs_next6.dll")
        lib_names.insert(2, "granny_rs_next5.dll")
        lib_names.insert(3, "granny_rs_next4.dll")
        lib_names.insert(4, "granny_rs_next3.dll")
        lib_names.insert(5, "granny_rs_next2.dll")
        lib_names.insert(6, "granny_rs_next.dll")
    
    # 1. Addon directory
    addon_dir = Path(__file__).parent
    for name in lib_names:
        search_paths.append(addon_dir / "lib" / name)
        search_paths.append(addon_dir / name)
    
    # 2. Platform-specific subdirectory
    if system == "windows":
        if "64" in machine or machine == "amd64":
            for name in lib_names:
                search_paths.append(addon_dir / "lib" / "win64" / name)
        else:
            for name in lib_names:
                search_paths.append(addon_dir / "lib" / "win32" / name)
    elif system == "darwin":
        search_paths.append(addon_dir / "lib" / "macos" / lib_name)
    else:
        search_paths.append(addon_dir / "lib" / "linux" / lib_name)
    
    # 3. Parent directories (for development)
    granny_rs_root = addon_dir.parent.parent.parent.parent
    target_release = granny_rs_root / "target" / "release" / lib_name
    search_paths.append(target_release)
    
    # 4. System paths
    if system == "windows":
        search_paths.append(Path(os.environ.get("PATH", "").split(os.pathsep)[0]) / lib_name)
    
    for path in search_paths:
        if path.exists():
            return path
    
    return None


def _get_legacy_library_path() -> Optional[Path]:
    """Find RAD's Granny DLL for texture decode parity when it is installed."""
    if platform.system().lower() != "windows":
        return None

    env_path = os.environ.get("GR2_LEGACY_GRANNY_DLL", "").strip()
    addon_dir = Path(__file__).parent
    # Development checkout: <repo>/plugins/blender/BlenderGR2rs -> <repo>.
    repo_root = addon_dir.parent.parent.parent
    candidates = []
    if env_path:
        candidates.append(Path(env_path))
    candidates.extend(
        [
            addon_dir / "lib" / "win64" / "granny2_x64.dll",
            addon_dir / "granny2_x64.dll",
            repo_root / "lib" / "win64" / "granny2_x64.dll",
            repo_root / "granny_rs" / "target" / "release" / "granny2_x64.dll",
            repo_root / "granny_rs" / "target" / "debug" / "granny2_x64.dll",
        ]
    )

    for path in candidates:
        try:
            if path.exists():
                return path
        except OSError:
            continue
    return None


def _initialize_legacy_texture_decoder() -> bool:
    """Load RAD's Granny DLL lazily for embedded texture image conversion."""
    global _legacy_initialized, _legacy_lib, _legacy_rgba8888

    if _legacy_initialized:
        return _legacy_lib is not None and _legacy_rgba8888 is not None

    _legacy_initialized = True
    lib_path = _get_legacy_library_path()
    if lib_path is None:
        return False

    try:
        if hasattr(os, "add_dll_directory"):
            os.add_dll_directory(str(lib_path.parent))
        loader = ctypes.WinDLL if platform.system().lower() == "windows" else ctypes.CDLL
        legacy = loader(str(lib_path))
        legacy.GrannyReadEntireFile.argtypes = [c_char_p]
        legacy.GrannyReadEntireFile.restype = c_void_p
        legacy.GrannyGetFileInfo.argtypes = [c_void_p]
        legacy.GrannyGetFileInfo.restype = c_void_p
        if hasattr(legacy, "GrannyFreeFile"):
            legacy.GrannyFreeFile.argtypes = [c_void_p]
            legacy.GrannyFreeFile.restype = None
        legacy.GrannyCopyTextureImage.argtypes = [
            c_void_p,
            Int32,
            Int32,
            c_void_p,
            Int32,
            Int32,
            Int32,
            c_void_p,
        ]
        legacy.GrannyCopyTextureImage.restype = ctypes.c_bool
        rgba8888 = c_void_p.in_dll(legacy, "GrannyRGBA8888PixelFormat").value
        if not rgba8888:
            return False

        _legacy_lib = legacy
        _legacy_rgba8888 = int(rgba8888)
        print(f"BlenderGR2rs: Loaded legacy Granny texture decoder from {lib_path}")
        return True
    except Exception as exc:
        print(f"BlenderGR2rs: Legacy Granny texture decoder unavailable: {exc}")
        _legacy_lib = None
        _legacy_rgba8888 = None
        return False


def _normalize_legacy_path(path: str) -> str:
    try:
        return os.path.normcase(os.path.abspath(path))
    except OSError:
        return path


def _legacy_file_for_path(path: str) -> Optional[tuple[c_void_p, c_void_p]]:
    """Load a GR2 through RAD's DLL and cache the handle for texture decoding."""
    if not path or not _initialize_legacy_texture_decoder() or _legacy_lib is None:
        return None

    key = _normalize_legacy_path(path)
    cached = _legacy_file_cache.get(key)
    if cached:
        return cached

    try:
        handle = _legacy_lib.GrannyReadEntireFile(path.encode("utf-8"))
        if not handle:
            return None
        info = _legacy_lib.GrannyGetFileInfo(c_void_p(handle))
        if not info:
            if hasattr(_legacy_lib, "GrannyFreeFile"):
                _legacy_lib.GrannyFreeFile(c_void_p(handle))
            return None

        cached = (c_void_p(handle), c_void_p(info))
        _legacy_file_cache[key] = cached
        return cached
    except Exception as exc:
        print(f"BlenderGR2rs: Legacy Granny failed to load '{path}': {exc}")
        return None


def _ptr_value(ptr) -> int:
    if not ptr:
        return 0
    if isinstance(ptr, c_void_p):
        return int(ptr.value or 0)
    try:
        return int(ptr)
    except (TypeError, ValueError):
        return 0


def _register_texture_source(texture_ptr, source_path: str, texture_index: int) -> None:
    value = _ptr_value(texture_ptr)
    if value and source_path:
        _texture_source_cache[value] = (source_path, int(texture_index))


def _legacy_decoder_python() -> Optional[str]:
    configured = os.environ.get("GR2_TEXTURE_DECODER_PYTHON", "").strip()
    if configured:
        return configured

    for candidate in (shutil.which("python"), shutil.which("python.exe")):
        if candidate:
            return candidate

    # When Blender is launched without a normal Python on PATH, use Blender's
    # bundled interpreter. sys.executable points at blender.exe in that case.
    executable = Path(sys.executable)
    if executable.name.lower() == "blender.exe":
        for version in ("5.1", "5.0", f"{sys.version_info.major}.{sys.version_info.minor}"):
            candidate = executable.parent / version / "python" / "bin" / "python.exe"
            if candidate.exists():
                return str(candidate)

    return None


def _copy_texture_rgba_legacy_subprocess(
    source_path: str,
    texture_index: int,
    *,
    mip_index: int,
    width: int,
    height: int,
) -> Optional[bytes]:
    """Decode via a helper process so the RAD SDK cannot crash Blender."""
    dll_path = _get_legacy_library_path()
    python_exe = _legacy_decoder_python()
    helper_path = Path(__file__).with_name("gr2_legacy_texture_decode.py")
    if not dll_path or not python_exe or not helper_path.exists():
        return None

    try:
        mtime = int(os.path.getmtime(source_path))
    except OSError:
        return None

    cache_key = (
        _normalize_legacy_path(source_path),
        int(mtime),
        int(texture_index),
        int(mip_index),
        int(width),
        int(height),
    )
    cached = _legacy_subprocess_cache.get(cache_key)
    if cached is not None:
        _legacy_subprocess_cache.move_to_end(cache_key)
        return cached

    out_path = ""
    try:
        with tempfile.NamedTemporaryFile(prefix="gr2_tex_", suffix=".rgba", delete=False) as out_file:
            out_path = out_file.name

        cmd = [
            python_exe,
            str(helper_path),
            "--dll",
            str(dll_path),
            "--file",
            source_path,
            "--texture-index",
            str(int(texture_index)),
            "--mip-index",
            str(int(mip_index)),
            "--width",
            str(int(width)),
            "--height",
            str(int(height)),
            "--out",
            out_path,
        ]
        startupinfo = None
        if platform.system().lower() == "windows":
            startupinfo = subprocess.STARTUPINFO()
            startupinfo.dwFlags |= subprocess.STARTF_USESHOWWINDOW

        result = subprocess.run(
            cmd,
            capture_output=True,
            check=False,
            startupinfo=startupinfo,
            timeout=90,
        )
        if result.returncode != 0:
            stderr = result.stderr.decode("utf-8", errors="replace").strip()
            if stderr:
                print(f"BlenderGR2rs: Legacy texture helper failed: {stderr}")
            return None

        with open(out_path, "rb") as in_file:
            data = in_file.read()
        expected = int(width) * int(height) * 4
        if len(data) != expected:
            print(
                "BlenderGR2rs: Legacy texture helper returned "
                f"{len(data)} bytes, expected {expected}"
            )
            return None

        if len(data) <= _LEGACY_SUBPROCESS_CACHE_MAX_BYTES:
            _legacy_subprocess_cache[cache_key] = data
            _legacy_subprocess_cache.move_to_end(cache_key)
            cached_bytes = sum(
                len(value) for value in _legacy_subprocess_cache.values()
            )
            while (
                cached_bytes > _LEGACY_SUBPROCESS_CACHE_MAX_BYTES
                and _legacy_subprocess_cache
            ):
                _, removed = _legacy_subprocess_cache.popitem(last=False)
                cached_bytes -= len(removed)
        return data
    except Exception as exc:
        print(f"BlenderGR2rs: Legacy texture helper error: {exc}")
        return None
    finally:
        if out_path:
            try:
                os.remove(out_path)
            except OSError:
                pass


def _copy_texture_rgba_legacy_inprocess(
    source_path: str,
    texture_index: int,
    *,
    mip_index: int,
    width: int,
    height: int,
) -> Optional[bytes]:
    """Copy texture pixels with RAD Granny in-process for explicit debugging."""
    if os.environ.get("GR2_LEGACY_INPROCESS_TEXTURES", "").strip().lower() not in {
        "1",
        "true",
        "yes",
        "on",
    }:
        return None

    legacy_file = _legacy_file_for_path(source_path)
    if not legacy_file or _legacy_lib is None or _legacy_rgba8888 is None:
        return None

    _, info_ptr = legacy_file
    try:
        info = _LegacyFileInfoTexturePrefix.from_address(info_ptr.value)
        if texture_index < 0 or texture_index >= int(info.texture_count) or not info.textures:
            return None
        legacy_texture = info.textures[texture_index]
        if not legacy_texture:
            return None

        buf_size = width * height * 4
        if buf_size <= 0 or buf_size > 256 * 1024 * 1024:
            return None
        buf = (UInt8 * buf_size)()
        ok = _legacy_lib.GrannyCopyTextureImage(
            c_void_p(legacy_texture),
            0,
            int(mip_index),
            c_void_p(_legacy_rgba8888),
            int(width),
            int(height),
            int(width * 4),
            buf,
        )
        if ok:
            return bytes(buf)
    except Exception as exc:
        print(f"BlenderGR2rs: Legacy Granny texture decode failed: {exc}")
    return None


def _copy_texture_rgba_legacy(
    texture_ptr,
    *,
    mip_index: int,
    width: int,
    height: int,
) -> Optional[bytes]:
    """Copy texture pixels with RAD Granny for parity with Granny Viewer."""
    texture_source = _texture_source_cache.get(_ptr_value(texture_ptr))
    if not texture_source or width <= 0 or height <= 0:
        return None

    source_path, texture_index = texture_source
    return _copy_texture_rgba_legacy_subprocess(
        source_path,
        texture_index,
        mip_index=mip_index,
        width=width,
        height=height,
    ) or _copy_texture_rgba_legacy_inprocess(
        source_path,
        texture_index,
        mip_index=mip_index,
        width=width,
        height=height,
    )


def initialize() -> bool:
    """Initialize the native library. Returns True if successful."""
    global _lib, _initialized
    
    if _initialized:
        return _lib is not None
    
    _initialized = True
    
    lib_path = _get_library_path()
    if lib_path is None:
        print("BlenderGR2rs: Native library not found")
        return False
    
    try:
        _lib = ctypes.CDLL(str(lib_path))
        _setup_function_prototypes()
        print(f"BlenderGR2rs: Loaded native library from {lib_path}")
        return True
    except OSError as e:
        print(f"BlenderGR2rs: Failed to load native library: {e}")
        _lib = None
        return False


def shutdown():
    """Shutdown and cleanup the native library"""
    global _lib, _initialized, _legacy_lib, _legacy_initialized, _legacy_rgba8888
    if _legacy_lib is not None:
        for handle, _info in list(_legacy_file_cache.values()):
            try:
                if handle and hasattr(_legacy_lib, "GrannyFreeFile"):
                    _legacy_lib.GrannyFreeFile(handle)
            except Exception:
                pass
    _legacy_file_cache.clear()
    _texture_source_cache.clear()
    _legacy_subprocess_cache.clear()
    _legacy_lib = None
    _legacy_initialized = False
    _legacy_rgba8888 = None
    _lib = None
    _initialized = False


def is_available() -> bool:
    """Check if native library is available"""
    return _lib is not None


def get_lib():
    """Get the native library handle"""
    return _lib


def _try_set_func(name: str, argtypes, restype, *, warn: bool = True):
    """Try to set up a function prototype, return True if successful."""
    global _lib
    if _lib is None:
        return False
    try:
        func = getattr(_lib, name)
        func.argtypes = argtypes
        func.restype = restype
        return True
    except AttributeError:
        if warn:
            print(f"BlenderGR2rs: Warning - Function '{name}' not found in library")
        return False


def _setup_function_prototypes():
    """Setup function prototypes for the FFI functions"""
    if _lib is None:
        return
    
    # File reading - these are required
    _try_set_func('GrannyReadEntireFile', [c_char_p], c_void_p)
    _try_set_func('GrannyReadEntireFileFromMemory', [c_int32, c_void_p, c_char_p], c_void_p)
    _try_set_func('GrannyFreeFile', [c_void_p], None)
    _try_set_func('GrannyGetFileInfo', [c_void_p], c_void_p)
    _try_set_func(
        'GrannyRsExportFromJson',
        [c_char_p, c_char_p, c_void_p, Int32],
        Bool32,
    )
    _try_set_func(
        'GrannyRsCustomizationMetadataAsJson',
        [
            c_void_p, Int32,
            c_void_p, Int32, POINTER(Int32),
            c_void_p, Int32,
        ],
        Bool32,
        warn=False,
    )
    _try_set_func(
        'GrannyRsSemanticSnapshotPath',
        [c_char_p, c_void_p, Int32, POINTER(Int32), c_void_p, Int32],
        Bool32,
        warn=False,
    )
    _try_set_func(
        'GrannyRsCompareSemanticSnapshots',
        [
            c_char_p, c_char_p, c_char_p,
            c_void_p, Int32, POINTER(Int32), c_void_p, Int32,
        ],
        Bool32,
        warn=False,
    )
    
    # File info queries
    _try_set_func('GrannyRsFileInfoGetMeshCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetMesh', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsFileInfoGetSkeletonCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetSkeleton', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsFileInfoGetAnimationCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetAnimation', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsFileInfoGetMaterialCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetMaterial', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsFileInfoGetModelCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetModel', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsGetModelName', [c_void_p, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetModelMeshCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetModelMesh', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsGetModelSkeleton', [c_void_p], c_void_p)
    _try_set_func('GrannyGetModelInitialPlacement4x4', [c_void_p, POINTER(Real32)], None)
    
    # Mesh queries
    _try_set_func('GrannyGetMeshVertexCount', [c_void_p], Int32)
    _try_set_func('GrannyGetMeshTriangleCount', [c_void_p], Int32)
    _try_set_func('GrannyGetMeshIndexCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetMeshName', [c_void_p, c_char_p, Int32], Int32)
    _try_set_func('GrannyRsCopyMeshPositions', [c_void_p, POINTER(Real32), Int32], Int32)
    _try_set_func('GrannyRsCopyMeshNormals', [c_void_p, POINTER(Real32), Int32], Int32)
    _try_set_func('GrannyRsMeshHasTangents', [c_void_p], Bool32)
    _try_set_func('GrannyRsCopyMeshTangents', [c_void_p, POINTER(Real32), Int32], Int32)
    _try_set_func('GrannyRsMeshHasBinormals', [c_void_p], Bool32)
    _try_set_func('GrannyRsCopyMeshBinormals', [c_void_p, POINTER(Real32), Int32], Int32)
    _try_set_func('GrannyRsCopyMeshUVs', [c_void_p, Int32, POINTER(Real32), Int32], Int32)
    _try_set_func('GrannyRsGetMeshUVChannelCount', [c_void_p], Int32)
    _try_set_func('GrannyCopyMeshIndices', [c_void_p, Int32, c_void_p], None)
    _try_set_func('GrannyRsCopyMeshBoneWeights', [c_void_p, POINTER(Int32), Int32, POINTER(Real32), Int32], Int32)
    _try_set_func(
        'GrannyRsDeformSkinnedMeshPositions',
        [
            POINTER(Real32), Int32,
            POINTER(Int32), Int32,
            POINTER(Int32), POINTER(Real32), Int32,
            POINTER(Real32), POINTER(Bool32), Int32, Int32,
            POINTER(Real32), Bool32,
            Real32, Real32,
            POINTER(Real32), Int32,
        ],
        Bool32,
    )
    _try_set_func('GrannyRsGetMeshBoneBindingCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetMeshBoneBindingName', [c_void_p, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyNewMeshBinding', [c_void_p, c_void_p, c_void_p], c_void_p)
    _try_set_func('GrannyFreeMeshBinding', [c_void_p], None)
    _try_set_func('GrannyGetMeshBindingBoneCount', [c_void_p], Int32)
    _try_set_func('GrannyGetMeshBindingFromBoneIndices', [c_void_p], POINTER(Int32))
    
    # Skeleton queries
    _try_set_func('GrannyRsGetSkeletonBoneCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetSkeletonName', [c_void_p, c_char_p, Int32], Int32)
    _try_set_func('GrannyGetBoneCountForLOD', [c_void_p, Real32], Int32)
    _try_set_func('GrannyRsGetSkeletonLODType', [c_void_p], Int32)
    _try_set_func('GrannyRsGetSkeletonLODErrorRange', [c_void_p, POINTER(Real32), POINTER(Real32)], Bool32)
    # Real DLL exports (matching ffi/skeleton_ffi.rs)
    _try_set_func('GrannyRsGetSkeletonBoneName', [c_void_p, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetSkeletonBoneParentIndex', [c_void_p, Int32], Int32)
    _try_set_func('GrannyRsGetSkeletonBoneLocalTransform', [c_void_p, Int32, POINTER(Transform)], Bool32)
    _try_set_func('GrannyRsGetSkeletonBoneInverseWorld', [c_void_p, Int32, POINTER(Real32)], Bool32)
    # Legacy names kept for backwards compat in case an older DLL is loaded
    _try_set_func(
        'GrannyRsGetBoneLocalPosition',
        [c_void_p, Int32, POINTER(Real32)],
        Bool32,
        warn=False,
    )
    _try_set_func('GrannyRsGetBoneParent', [c_void_p, Int32], Int32, warn=False)
    
    # Animation queries  
    _try_set_func('GrannyRsGetAnimationName', [c_void_p, c_char_p, Int32], Int32)
    _try_set_func('GrannyRsGetAnimationDuration', [c_void_p], Real32)
    _try_set_func('GrannyRsGetAnimationTimeStep', [c_void_p], Real32)
    _try_set_func('GrannyRsGetAnimationOversampling', [c_void_p], Real32)
    _try_set_func('GrannyRsGetAnimationTrackGroupCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetAnimationTrackGroupName', [c_void_p, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetTextTrackCount', [c_void_p, Int32], Int32)
    _try_set_func('GrannyRsGetTextTrackName', [c_void_p, Int32, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetTextTrackEntryCount', [c_void_p, Int32, Int32], Int32)
    _try_set_func('GrannyRsGetTextTrackEntry', [c_void_p, Int32, Int32, Int32, POINTER(Real32), c_char_p, Int32], Bool32)

    # Model instance / runtime animation sampling
    _try_set_func('GrannyInstantiateModel', [c_void_p], c_void_p)
    _try_set_func('GrannyFreeModelInstance', [c_void_p], None)
    _try_set_func('GrannyGetSourceSkeleton', [c_void_p], c_void_p)
    _try_set_func('GrannyNewLocalPose', [Int32], c_void_p)
    _try_set_func('GrannyFreeLocalPose', [c_void_p], None)
    _try_set_func('GrannyNewWorldPose', [Int32], c_void_p)
    _try_set_func('GrannyFreeWorldPose', [c_void_p], None)
    _try_set_func('GrannyPlayControlledAnimation', [Real32, c_void_p, c_void_p], c_void_p)
    _try_set_func('GrannySetModelClock', [c_void_p, Real32], None)
    _try_set_func('GrannySampleModelAnimationsAccelerated', [c_void_p, Int32, c_void_p, c_void_p, c_void_p], None)
    _try_set_func('GrannyGetWorldPose4x4', [c_void_p, Int32], POINTER(Real32))
    _try_set_func('GrannyGetWorldPoseComposite4x4', [c_void_p, Int32], POINTER(Real32))
    
    # Material queries
    _try_set_func('GrannyRsGetMaterialName', [c_void_p, c_char_p, Int32], Int32)
    _try_set_func('GrannyRsGetMeshMaterialCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetMeshMaterial', [c_void_p, Int32], c_void_p)
    
    # Texture queries
    _try_set_func('GrannyRsFileInfoGetTextureCount', [c_void_p], Int32)
    _try_set_func('GrannyRsFileInfoGetTexture', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsFileInfoGetTextureName', [c_void_p, Int32, c_char_p, Int32], Int32)
    _try_set_func('GrannyRsGetTextureName', [c_void_p, c_char_p, Int32], Int32)
    _try_set_func('GrannyRsGetTextureWidth', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureHeight', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureType', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureEncoding', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureSubFormat', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureImageCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetTextureMipLevelCount', [c_void_p, Int32], Int32)
    _try_set_func('GrannyRsGetTextureMipDimensions', [c_void_p, Int32, POINTER(Int32), POINTER(Int32)], Int32)
    _try_set_func('GrannyRsCopyTextureImageRGBA', [c_void_p, Int32, Int32, POINTER(UInt8), Int32], Int32)
    _try_set_func('GrannyRsGetMaterialDiffuseTexture', [c_void_p], c_void_p)
    
    _try_set_func('GrannyRsGetMeshMorphTargetCount', [c_void_p], Int32)
    # Vertex color queries
    _try_set_func('GrannyRsGetMeshDiffuseColorChannelCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetMeshSpecularColorChannelCount', [c_void_p], Int32)
    _try_set_func('GrannyRsCopyMeshVertexColors', [c_void_p, Int32, POINTER(Real32), Int32], Bool32)
    _try_set_func('GrannyRsCopyMeshSpecularColors', [c_void_p, Int32, POINTER(Real32), Int32], Bool32)
    
    # Material map queries
    _try_set_func('GrannyRsGetMaterialMapCount', [c_void_p], Int32)
    _try_set_func('GrannyRsGetMaterialMapUsage', [c_void_p, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetMaterialMapTexture', [c_void_p, Int32], c_void_p)
    _try_set_func('GrannyRsGetMaterialMapTextureName', [c_void_p, Int32, c_char_p, Int32], Bool32)
    _try_set_func('GrannyRsGetMaterialDirectTexture', [c_void_p], c_void_p)
    _try_set_func(
        'GrannyRsGetMaterialPbrScalars',
        [c_void_p, POINTER(Real32), POINTER(Real32), POINTER(Real32)],
        Bool32,
    )
    
    # Triangle group queries (for multi-material meshes)
    _try_set_func('GrannyGetMeshTriangleGroupCount', [c_void_p], Int32)
    _try_set_func('GrannyGetMeshTriangleGroups', [c_void_p], c_void_p)


_MAX_EXPORT_JSON_BYTES = 512 * 1024 * 1024


def _encode_export_document(document: dict) -> bytearray:
    encoder = json.JSONEncoder(
        ensure_ascii=False,
        allow_nan=False,
        separators=(",", ":"),
    )
    payload = bytearray()
    for chunk in encoder.iterencode(document):
        payload.extend(chunk.encode("utf-8"))
        if len(payload) > _MAX_EXPORT_JSON_BYTES:
            raise ValueError(
                f"GR2 export document exceeds the {_MAX_EXPORT_JSON_BYTES // (1024 * 1024)} MiB native input limit"
            )
    return payload


def export_gr2_document(filepath: str, document: dict) -> Tuple[bool, str]:
    """Serialize evaluated Blender data through the native GR2 writer."""
    if not _lib or not hasattr(_lib, 'GrannyRsExportFromJson'):
        return False, "Native library does not provide full-file GR2 export"
    try:
        payload = _encode_export_document(document)
    except (TypeError, ValueError) as exc:
        return False, f"Invalid GR2 export data: {exc}"
    payload.append(0)
    payload_buffer = (ctypes.c_char * len(payload)).from_buffer(payload)
    payload_pointer = ctypes.cast(payload_buffer, c_char_p)

    status_buffer = create_string_buffer(4096)
    try:
        ok = bool(
            _lib.GrannyRsExportFromJson(
                payload_pointer,
                os.fsencode(filepath),
                status_buffer,
                len(status_buffer),
            )
        )
    except Exception as exc:
        return False, f"Native GR2 export call failed: {exc}"

    status_text = status_buffer.value.decode("utf-8", errors="replace")
    try:
        status = json.loads(status_text) if status_text else {}
        message = str(status.get("message", "") or "")
    except (TypeError, ValueError):
        message = status_text
    return ok, message or ("Export complete" if ok else "Native GR2 export failed")

_SEMANTIC_ERROR_BUFFER_SIZE = 4096


def _native_sized_json_call(
    function,
    arguments: tuple,
    operation: str,
    *,
    initial_capacity: int = 0,
):
    """Call a native sized JSON writer, optionally avoiding its size-query pass."""
    required = Int32(0)
    error_buffer = create_string_buffer(_SEMANTIC_ERROR_BUFFER_SIZE)
    capacity = int(initial_capacity)
    output = None

    if capacity > 1:
        try:
            output = create_string_buffer(capacity)
            ok = bool(
                function(
                    *arguments,
                    output,
                    capacity,
                    byref(required),
                    error_buffer,
                    len(error_buffer),
                )
            )
        except Exception as exc:
            raise RuntimeError(f"{operation} output call failed: {exc}") from exc
        if not ok:
            returned_size = int(required.value)
            if returned_size <= capacity:
                message = error_buffer.value.decode("utf-8", errors="replace")
                raise RuntimeError(message or f"{operation} output call failed")
            capacity = returned_size
            output = None
    else:
        try:
            ok = bool(
                function(
                    *arguments,
                    None,
                    0,
                    byref(required),
                    error_buffer,
                    len(error_buffer),
                )
            )
        except Exception as exc:
            raise RuntimeError(f"{operation} size query failed: {exc}") from exc
        if not ok:
            message = error_buffer.value.decode("utf-8", errors="replace")
            raise RuntimeError(message or f"{operation} size query failed")
        capacity = int(required.value)

    if capacity <= 1:
        raise RuntimeError(
            f"{operation} returned invalid required buffer size {capacity}"
        )

    if output is None:
        try:
            output = create_string_buffer(capacity)
        except (MemoryError, OverflowError, ValueError) as exc:
            raise RuntimeError(
                f"{operation} could not allocate its {capacity}-byte output buffer: {exc}"
            ) from exc
        error_buffer.value = b""
        try:
            ok = bool(
                function(
                    *arguments,
                    output,
                    capacity,
                    byref(required),
                    error_buffer,
                    len(error_buffer),
                )
            )
        except Exception as exc:
            raise RuntimeError(f"{operation} output call failed: {exc}") from exc
        if not ok:
            message = error_buffer.value.decode("utf-8", errors="replace")
            raise RuntimeError(message or f"{operation} output call failed")

    returned_size = int(required.value)
    if returned_size <= 1 or returned_size > capacity:
        raise RuntimeError(
            f"{operation} returned unsafe output size {returned_size} "
            f"for a {capacity}-byte buffer"
        )
    if output[returned_size - 1] != b"\0":
        raise RuntimeError(f"{operation} returned output without a trailing NUL")
    payload = ctypes.string_at(output, returned_size - 1)
    if b"\0" in payload:
        raise RuntimeError(f"{operation} returned truncated JSON containing a NUL")
    try:
        return json.loads(payload)
    except (UnicodeDecodeError, TypeError, ValueError) as exc:
        raise RuntimeError(f"{operation} returned malformed JSON: {exc}") from exc


def load_customization_metadata(
    gr2_file,
    *,
    max_json_bytes: int = 8 * 1024 * 1024,
) -> Tuple[Optional[dict], str]:
    """Load bounded customization JSON directly from an open Granny file."""
    if not _lib or not hasattr(_lib, 'GrannyRsCustomizationMetadataAsJson'):
        return None, "Native library does not provide customization metadata"
    if not isinstance(gr2_file, Gr2File) or not gr2_file._handle:
        return None, "Customization metadata requires an open Gr2File handle"
    if (
        isinstance(max_json_bytes, bool)
        or not isinstance(max_json_bytes, int)
        or max_json_bytes <= 0
        or max_json_bytes >= 2**31 - 1
    ):
        return None, "Customization metadata max_json_bytes is out of range"

    function = _lib.GrannyRsCustomizationMetadataAsJson
    required = Int32(0)
    error_buffer = create_string_buffer(_SEMANTIC_ERROR_BUFFER_SIZE)
    try:
        ok = bool(
            function(
                gr2_file._handle,
                max_json_bytes,
                None,
                0,
                byref(required),
                error_buffer,
                len(error_buffer),
            )
        )
    except Exception as exc:
        return None, f"Customization metadata size query failed: {exc}"
    if not ok:
        return None, error_buffer.value.decode("utf-8", errors="replace")

    capacity = int(required.value)
    if capacity <= 1:
        return None, (
            "Customization metadata returned invalid required buffer size "
            f"{capacity}"
        )
    if capacity > max_json_bytes + 1:
        return None, (
            "Customization metadata exceeds the configured limit: "
            f"{capacity - 1} > {max_json_bytes} bytes"
        )
    try:
        output = create_string_buffer(capacity)
    except (MemoryError, OverflowError, ValueError) as exc:
        return None, (
            "Customization metadata could not allocate its "
            f"{capacity}-byte output buffer: {exc}"
        )

    error_buffer.value = b""
    try:
        ok = bool(
            function(
                gr2_file._handle,
                max_json_bytes,
                output,
                capacity,
                byref(required),
                error_buffer,
                len(error_buffer),
            )
        )
    except Exception as exc:
        return None, f"Customization metadata output call failed: {exc}"
    if not ok:
        return None, error_buffer.value.decode("utf-8", errors="replace")

    returned_size = int(required.value)
    if (
        returned_size <= 1
        or returned_size > capacity
        or returned_size > max_json_bytes + 1
    ):
        return None, (
            "Customization metadata returned unsafe output size "
            f"{returned_size} for a {capacity}-byte buffer"
        )
    if output[returned_size - 1] != b"\0":
        return None, "Customization metadata output has no trailing NUL"
    payload = ctypes.string_at(output, returned_size - 1)
    if b"\0" in payload:
        return None, "Customization metadata output contains an embedded NUL"
    try:
        decoded = json.loads(payload)
    except (UnicodeDecodeError, TypeError, ValueError) as exc:
        return None, f"Customization metadata returned malformed JSON: {exc}"
    if not isinstance(decoded, dict):
        return None, "Customization metadata JSON root is not an object"
    return decoded, ""


def _semantic_snapshot_path(filepath) -> dict:
    if not _lib or not hasattr(_lib, 'GrannyRsSemanticSnapshotPath'):
        raise RuntimeError("Native library does not provide semantic snapshots")
    try:
        encoded_path = os.fsencode(filepath)
    except (TypeError, ValueError, OSError) as exc:
        raise TypeError(f"Semantic snapshot source must be a filesystem path: {exc}") from exc
    if b"\0" in encoded_path:
        raise ValueError("Semantic snapshot source path contains a NUL byte")

    snapshot = _native_sized_json_call(
        _lib.GrannyRsSemanticSnapshotPath,
        (encoded_path,),
        "Native semantic snapshot",
    )
    if not isinstance(snapshot, dict):
        raise RuntimeError("Native semantic snapshot did not return a JSON object")
    return snapshot


def load_semantic_snapshot(filepath: str) -> Tuple[Optional[dict], str]:
    """Load a canonical pointer-free semantic snapshot through the native core."""
    try:
        return _semantic_snapshot_path(filepath), ""
    except (OSError, RuntimeError, TypeError, ValueError) as exc:
        return None, str(exc)


def semantic_snapshot(path_or_file) -> dict:
    """Return the native semantic snapshot for a path or path-backed Gr2File."""
    if isinstance(path_or_file, Gr2File):
        if not path_or_file._source_path:
            raise ValueError(
                "Cannot snapshot an in-memory Gr2File because it has no source path"
            )
        path_or_file = path_or_file._source_path
    elif not isinstance(path_or_file, (str, bytes, os.PathLike)):
        raise TypeError(
            "semantic_snapshot expects a filesystem path or a loaded Gr2File"
        )
    return _semantic_snapshot_path(path_or_file)


def _semantic_snapshot_operand(value, label: str) -> dict:
    if isinstance(value, dict):
        return value
    if isinstance(value, Gr2File) or isinstance(value, os.PathLike):
        return semantic_snapshot(value)
    if isinstance(value, str):
        if os.path.exists(value):
            return semantic_snapshot(value)
        if value.lstrip().startswith("{"):
            try:
                snapshot = json.loads(value)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    f"{label} semantic snapshot JSON is malformed: {exc}"
                ) from exc
        else:
            return semantic_snapshot(value)
    elif isinstance(value, bytes):
        if os.path.exists(value):
            return semantic_snapshot(value)
        if value.lstrip().startswith(b"{"):
            try:
                snapshot = json.loads(value.decode("utf-8"))
            except (UnicodeDecodeError, TypeError, ValueError) as exc:
                raise ValueError(
                    f"{label} semantic snapshot JSON is malformed: {exc}"
                ) from exc
        else:
            return semantic_snapshot(value)
    else:
        raise TypeError(
            f"{label} semantic snapshot must be a dict, JSON object, path, "
            "or loaded Gr2File"
        )
    if not isinstance(snapshot, dict):
        raise ValueError(f"{label} semantic snapshot JSON must contain an object")
    return snapshot


def _compact_json_payload(value, label: str) -> bytes:
    try:
        payload = json.dumps(
            value,
            ensure_ascii=False,
            allow_nan=False,
            separators=(",", ":"),
        ).encode("utf-8")
    except (TypeError, ValueError) as exc:
        raise ValueError(f"{label} is not valid JSON data: {exc}") from exc
    if b"\0" in payload:
        raise ValueError(f"{label} JSON contains a NUL byte")
    return payload


def _semantic_tolerance_payload(tolerances):
    if tolerances is None:
        return None
    if isinstance(tolerances, dict):
        return _compact_json_payload(tolerances, "Semantic tolerances")
    if isinstance(tolerances, str):
        payload = tolerances.encode("utf-8")
    elif isinstance(tolerances, bytes):
        payload = tolerances
    else:
        raise TypeError("tolerances must be a dict, JSON object, or None")
    if b"\0" in payload:
        raise ValueError("Semantic tolerances JSON contains a NUL byte")
    return payload


def compare_semantic_snapshots(a, b, tolerances=None) -> List[dict]:
    """Compare semantic snapshots through the authoritative native comparator."""
    if not _lib or not hasattr(_lib, 'GrannyRsCompareSemanticSnapshots'):
        raise RuntimeError("Native library does not provide semantic comparison")

    expected = _semantic_snapshot_operand(a, "Expected")
    actual = _semantic_snapshot_operand(b, "Actual")
    differences = _native_sized_json_call(
        _lib.GrannyRsCompareSemanticSnapshots,
        (
            _compact_json_payload(expected, "Expected semantic snapshot"),
            _compact_json_payload(actual, "Actual semantic snapshot"),
            _semantic_tolerance_payload(tolerances),
        ),
        "Native semantic comparison",
        initial_capacity=4 * 1024 * 1024,
    )
    if not isinstance(differences, list) or not all(
        isinstance(difference, dict) for difference in differences
    ):
        raise RuntimeError(
            "Native semantic comparison did not return a JSON array of differences"
        )
    return differences


class Gr2File:
    """High-level wrapper for a loaded GR2 file"""
    
    def __init__(self, handle: c_void_p, source_path: str = ""):
        self._handle = handle
        self._file_info: Optional[c_void_p] = None
        self._source_path = source_path
        self._texture_ptrs: set[int] = set()
    
    @classmethod
    def load_from_path(cls, path: str) -> Optional['Gr2File']:
        """Load a GR2 file from disk"""
        if _lib is None:
            print("BlenderGR2rs: Native library not loaded")
            return None
        
        path_bytes = path.encode('utf-8')
        handle = _lib.GrannyReadEntireFile(path_bytes)
        if not handle:
            print(f"BlenderGR2rs: Failed to load file: {path}")
            return None
        
        # Store handle as c_void_p to preserve 64-bit pointer
        gr2 = cls(c_void_p(handle), path)
        file_info = _lib.GrannyGetFileInfo(c_void_p(handle))
        gr2._file_info = c_void_p(file_info) if file_info else None
        print("BlenderGR2rs: Loaded file successfully")
        return gr2
    
    @classmethod
    def load_from_bytes(cls, data: bytes, name: str = "memory") -> Optional['Gr2File']:
        """Load a GR2 file from memory"""
        if _lib is None:
            return None
        
        name_bytes = name.encode('utf-8')
        data_ptr = (c_uint8 * len(data)).from_buffer_copy(data)
        handle = _lib.GrannyReadEntireFileFromMemory(len(data), data_ptr, name_bytes)
        if not handle:
            return None
        
        gr2 = cls(c_void_p(handle), "")
        file_info = _lib.GrannyGetFileInfo(c_void_p(handle))
        gr2._file_info = c_void_p(file_info) if file_info else None
        return gr2
    
    def __del__(self):
        self.close()
    
    def close(self):
        """Free the loaded file"""
        for texture_ptr in self._texture_ptrs:
            _texture_source_cache.pop(texture_ptr, None)
        self._texture_ptrs.clear()
        if self._handle and _lib is not None:
            _lib.GrannyFreeFile(self._handle)
            self._handle = None
            self._file_info = None
    
    @property
    def mesh_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        return _lib.GrannyRsFileInfoGetMeshCount(self._file_info)
    
    @property
    def skeleton_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        return _lib.GrannyRsFileInfoGetSkeletonCount(self._file_info)
    
    @property
    def animation_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        return _lib.GrannyRsFileInfoGetAnimationCount(self._file_info)
    
    @property
    def material_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        return _lib.GrannyRsFileInfoGetMaterialCount(self._file_info)

    @property
    def model_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        try:
            if hasattr(_lib, 'GrannyRsFileInfoGetModelCount'):
                return _lib.GrannyRsFileInfoGetModelCount(self._file_info)
        except Exception:
            pass
        return 0
    
    @property
    def texture_count(self) -> int:
        if not self._file_info or not _lib:
            return 0
        try:
            if hasattr(_lib, 'GrannyRsFileInfoGetTextureCount'):
                return _lib.GrannyRsFileInfoGetTextureCount(self._file_info)
        except Exception:
            pass
        return 0
    
    def get_texture(self, index: int) -> Optional[c_void_p]:
        """Get a texture by index"""
        if not self._file_info or not _lib:
            return None
        try:
            if hasattr(_lib, 'GrannyRsFileInfoGetTexture'):
                result = _lib.GrannyRsFileInfoGetTexture(self._file_info, index)
                if not result:
                    return None
                ptr = c_void_p(result)
                ptr_value = _ptr_value(ptr)
                if self._source_path and ptr_value:
                    _register_texture_source(ptr, self._source_path, index)
                    self._texture_ptrs.add(ptr_value)
                return ptr
        except Exception:
            pass
        return None
    
    def get_mesh(self, index: int) -> Optional[c_void_p]:
        """Get a mesh by index"""
        if not self._file_info or not _lib:
            return None
        result = _lib.GrannyRsFileInfoGetMesh(self._file_info, index)
        return c_void_p(result) if result else None
    
    def get_skeleton(self, index: int) -> Optional[c_void_p]:
        """Get a skeleton by index"""
        if not self._file_info or not _lib:
            return None
        result = _lib.GrannyRsFileInfoGetSkeleton(self._file_info, index)
        return c_void_p(result) if result else None
    
    def get_animation(self, index: int) -> Optional[c_void_p]:
        """Get an animation by index"""
        if not self._file_info or not _lib:
            return None
        result = _lib.GrannyRsFileInfoGetAnimation(self._file_info, index)
        return c_void_p(result) if result else None
    
    def get_material(self, index: int) -> Optional[c_void_p]:
        """Get a material by index"""
        if not self._file_info or not _lib:
            return None
        result = _lib.GrannyRsFileInfoGetMaterial(self._file_info, index)
        return c_void_p(result) if result else None

    def get_model(self, index: int) -> Optional[c_void_p]:
        """Get a model by index"""
        if not self._file_info or not _lib:
            return None
        try:
            if hasattr(_lib, 'GrannyRsFileInfoGetModel'):
                result = _lib.GrannyRsFileInfoGetModel(self._file_info, index)
                return c_void_p(result) if result else None
        except Exception as e:
            print(f"BlenderGR2rs: get_model error (idx={index}): {e}")
        return None

    def get_source_metadata(self) -> dict:
        """Return ArtToolInfo/ExporterInfo metadata from FileInfoRaw."""
        return get_file_info_source_metadata(self._file_info)


def _decode_granny_bytes(value) -> str:
    if not value:
        return ""
    if isinstance(value, str):
        return value
    raw = bytes(value)
    for encoding in ("utf-8", "mbcs", "cp949", "shift_jis", "latin-1"):
        try:
            return raw.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return raw.decode("utf-8", errors="replace")


def _raw_pointer_value(ptr) -> int:
    if ptr is None:
        return 0
    if isinstance(ptr, c_void_p):
        return int(ptr.value or 0)
    try:
        return int(ptr or 0)
    except (TypeError, ValueError):
        return 0


def _triple(values) -> tuple:
    return tuple(float(values[index]) for index in range(3))


def get_file_info_source_metadata(file_info_ptr) -> dict:
    """Read source tool/exporter metadata from a native FileInfoRaw pointer."""
    address = _raw_pointer_value(file_info_ptr)
    if not address:
        return {}
    try:
        raw = _FileInfoRawPrefix.from_address(address)
        metadata = {
            "from_file_name": _decode_granny_bytes(raw.from_file_name),
        }

        art_address = _raw_pointer_value(raw.art_tool_info)
        if art_address:
            art = _ArtToolInfoRawPrefix.from_address(art_address)
            metadata["art_tool"] = {
                "name": _decode_granny_bytes(art.from_art_tool_name),
                "major": int(art.art_tool_major_revision),
                "minor": int(art.art_tool_minor_revision),
                "pointer_size": int(art.art_tool_pointer_size),
                "units_per_meter": float(art.units_per_meter),
                "origin": _triple(art.origin),
                "right_vector": _triple(art.right_vector),
                "up_vector": _triple(art.up_vector),
                "back_vector": _triple(art.back_vector),
            }

        exporter_address = _raw_pointer_value(raw.exporter_info)
        if exporter_address:
            exporter = _ExporterInfoRawPrefix.from_address(exporter_address)
            metadata["exporter"] = {
                "name": _decode_granny_bytes(exporter.exporter_name),
                "major": int(exporter.exporter_major_revision),
                "minor": int(exporter.exporter_minor_revision),
                "customization": int(exporter.exporter_customization),
                "build": int(exporter.exporter_build_number),
            }
        return metadata
    except Exception as e:
        print(f"BlenderGR2rs: source metadata read failed: {e}")
        return {}


def get_mesh_name(mesh_ptr) -> str:
    """Get mesh name from pointer"""
    if not mesh_ptr or not _lib:
        return ""
    buf = create_string_buffer(256)
    _lib.GrannyRsGetMeshName(mesh_ptr, buf, 256)
    return buf.value.decode('utf-8', errors='ignore')


def get_mesh_vertex_count(mesh_ptr) -> int:
    """Get vertex count for a mesh"""
    if not mesh_ptr or not _lib:
        return 0
    return _lib.GrannyGetMeshVertexCount(mesh_ptr)


def get_mesh_index_count(mesh_ptr) -> int:
    """Get index count for a mesh"""
    if not mesh_ptr or not _lib:
        return 0
    return _lib.GrannyGetMeshIndexCount(mesh_ptr)


def get_mesh_triangle_count(mesh_ptr) -> int:
    """Get triangle count for a mesh, falling back to index_count / 3."""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyGetMeshTriangleCount'):
            return int(_lib.GrannyGetMeshTriangleCount(mesh_ptr))
    except Exception:
        pass
    index_count = get_mesh_index_count(mesh_ptr)
    return index_count // 3 if index_count > 0 else 0


def copy_mesh_positions(mesh_ptr) -> List[Tuple[float, float, float]]:
    """Copy mesh vertex positions"""
    if not mesh_ptr or not _lib:
        return []
    
    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return []
    
    buf = (Real32 * (vertex_count * 3))()
    copied = _lib.GrannyRsCopyMeshPositions(mesh_ptr, buf, vertex_count * 3)
    
    if copied <= 0:
        return []
    
    positions = []
    for i in range(vertex_count):
        positions.append((buf[i*3], buf[i*3+1], buf[i*3+2]))
    return positions


def copy_mesh_normals(mesh_ptr) -> List[Tuple[float, float, float]]:
    """Copy mesh vertex normals"""
    if not mesh_ptr or not _lib:
        return []
    
    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return []
    
    buf = (Real32 * (vertex_count * 3))()
    copied = _lib.GrannyRsCopyMeshNormals(mesh_ptr, buf, vertex_count * 3)
    
    if copied <= 0:
        return []
    
    normals = []
    for i in range(vertex_count):
        normals.append((buf[i*3], buf[i*3+1], buf[i*3+2]))
    return normals


def copy_mesh_tangents(mesh_ptr) -> List[Tuple[float, float, float]]:
    """Copy a present mesh tangent channel without synthesizing one."""
    if not mesh_ptr or not _lib or not hasattr(_lib, 'GrannyRsCopyMeshTangents'):
        return []
    if (
        hasattr(_lib, 'GrannyRsMeshHasTangents')
        and _lib.GrannyRsMeshHasTangents(mesh_ptr) <= 0
    ):
        return []

    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return []

    buf = (Real32 * (vertex_count * 3))()
    copied = _lib.GrannyRsCopyMeshTangents(
        mesh_ptr,
        buf,
        vertex_count * 3,
    )
    if copied <= 0:
        return []
    return [
        (buf[index * 3], buf[index * 3 + 1], buf[index * 3 + 2])
        for index in range(vertex_count)
    ]


def copy_mesh_binormals(mesh_ptr) -> List[Tuple[float, float, float]]:
    """Copy a present mesh binormal channel without synthesizing one."""
    if not mesh_ptr or not _lib or not hasattr(_lib, 'GrannyRsCopyMeshBinormals'):
        return []
    if (
        hasattr(_lib, 'GrannyRsMeshHasBinormals')
        and _lib.GrannyRsMeshHasBinormals(mesh_ptr) <= 0
    ):
        return []

    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return []

    buf = (Real32 * (vertex_count * 3))()
    copied = _lib.GrannyRsCopyMeshBinormals(
        mesh_ptr,
        buf,
        vertex_count * 3,
    )
    if copied <= 0:
        return []
    return [
        (buf[index * 3], buf[index * 3 + 1], buf[index * 3 + 2])
        for index in range(vertex_count)
    ]


def get_mesh_uv_channel_count(mesh_ptr) -> int:
    """Return the number of texture-coordinate channels on a mesh."""
    if (
        not mesh_ptr
        or not _lib
        or not hasattr(_lib, "GrannyRsGetMeshUVChannelCount")
    ):
        return 0
    try:
        return max(0, int(_lib.GrannyRsGetMeshUVChannelCount(mesh_ptr)))
    except Exception as exc:
        print(f"BlenderGR2rs: get mesh UV channel count error: {exc}")
        return 0


def copy_mesh_uvs(mesh_ptr, channel: int = 0) -> List[Tuple[float, float]]:
    """Copy mesh UV coordinates"""
    if not mesh_ptr or not _lib:
        return []
    
    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return []
    
    buf = (Real32 * (vertex_count * 2))()
    copied = _lib.GrannyRsCopyMeshUVs(mesh_ptr, channel, buf, vertex_count * 2)
    
    if copied <= 0:
        return []
    
    uvs = []
    for i in range(vertex_count):
        uvs.append((buf[i*2], buf[i*2+1]))
    return uvs


def copy_mesh_indices(mesh_ptr) -> List[int]:
    """Copy mesh triangle indices"""
    if not mesh_ptr or not _lib:
        return []
    
    index_count = get_mesh_index_count(mesh_ptr)
    if index_count <= 0:
        return []
    
    # Use 32-bit indices
    buf = (c_uint32 * index_count)()
    _lib.GrannyCopyMeshIndices(mesh_ptr, 4, buf)
    
    return list(buf)


def copy_mesh_bone_weights(mesh_ptr, max_weights_per_vertex: int = 4):
    """Copy per-vertex bone indices and weights for a skinned mesh.

    Granny stores at most 4 (bone, weight) pairs per vertex. The DLL exports
    ``GrannyRsCopyMeshBoneWeights`` which fills two parallel buffers:

      indices:  Int32  array of size ``vertex_count * max_weights_per_vertex``
      weights:  Real32 array of size ``vertex_count * max_weights_per_vertex``

    Returns ``(indices, weights, max_weights_per_vertex)`` on success, or
    ``(None, None, 0)`` if the mesh has no skinning data or the call fails.

    Both arrays are flat lists of length ``vertex_count * max_weights_per_vertex``.
    Vertex ``v`` reads from ``[v * stride : (v + 1) * stride]``.

    A bone-index of 0 paired with a weight of 0 is the conventional "unused
    slot" filler - callers should skip slots whose weight is zero.
    """
    if not mesh_ptr or not _lib:
        return None, None, 0
    if not hasattr(_lib, 'GrannyRsCopyMeshBoneWeights'):
        return None, None, 0

    vertex_count = get_mesh_vertex_count(mesh_ptr)
    if vertex_count <= 0:
        return None, None, 0

    stride = max(1, int(max_weights_per_vertex))
    total = vertex_count * stride
    idx_buf = (Int32 * total)()
    wt_buf = (Real32 * total)()

    try:
        copied = _lib.GrannyRsCopyMeshBoneWeights(
            mesh_ptr, idx_buf, total, wt_buf, total
        )
    except Exception as e:
        print(f"BlenderGR2rs: copy_mesh_bone_weights error: {e}")
        return None, None, 0

    if copied <= 0:
        return None, None, 0

    return list(idx_buf), list(wt_buf), stride


def native_runtime_skinning_available() -> bool:
    return bool(_lib and hasattr(_lib, 'GrannyRsDeformSkinnedMeshPositions'))


def create_real32_buffer(values):
    if not values:
        return None
    buf = (Real32 * len(values))()
    for index, value in enumerate(values):
        buf[index] = float(value)
    return buf


def create_runtime_matrix_buffers(skeleton_bone_count: int):
    bone_count = max(0, int(skeleton_bone_count or 0))
    if bone_count <= 0:
        return None, None
    return (Real32 * (bone_count * 16))(), (Bool32 * bone_count)()


def fill_runtime_matrix_buffer(matrices, matrix_buffer, matrix_valid_buffer) -> bool:
    if matrix_buffer is None or matrix_valid_buffer is None:
        return False
    bone_count = len(matrix_valid_buffer)
    for bone_index in range(bone_count):
        matrix_valid_buffer[bone_index] = 0
    if not matrices:
        return True
    for bone_index, matrix in enumerate(matrices[:bone_count]):
        if matrix is None:
            continue
        base = bone_index * 16
        for offset in range(16):
            matrix_buffer[base + offset] = float(matrix[offset])
        matrix_valid_buffer[bone_index] = 1
    return True


def create_runtime_skinning_buffers(positions, influences):
    if not positions or influences is None:
        return None
    vertex_count = len(positions)
    if vertex_count <= 0:
        return None

    position_len = vertex_count * 3
    position_buffer = (Real32 * position_len)()
    influence_offsets = (Int32 * (vertex_count + 1))()
    influence_bones = []
    influence_weights = []

    for vertex_index, position in enumerate(positions):
        pos_base = vertex_index * 3
        position_buffer[pos_base] = float(position[0])
        position_buffer[pos_base + 1] = float(position[1])
        position_buffer[pos_base + 2] = float(position[2])
        influence_offsets[vertex_index] = len(influence_bones)
        vertex_influences = influences[vertex_index] if vertex_index < len(influences) else ()
        for bone_index, weight in vertex_influences:
            weight = float(weight)
            if weight <= 0.0:
                continue
            influence_bones.append(int(bone_index))
            influence_weights.append(weight)

    influence_offsets[vertex_count] = len(influence_bones)
    influence_count = len(influence_bones)
    bone_buffer_len = max(1, influence_count)
    bone_buffer = (Int32 * bone_buffer_len)()
    weight_buffer = (Real32 * bone_buffer_len)()
    for index, bone_index in enumerate(influence_bones):
        bone_buffer[index] = int(bone_index)
        weight_buffer[index] = float(influence_weights[index])

    return {
        "position_buffer": position_buffer,
        "position_len": position_len,
        "influence_offsets": influence_offsets,
        "influence_offsets_len": vertex_count + 1,
        "influence_bones": bone_buffer,
        "influence_weights": weight_buffer,
        "influence_count": influence_count,
        "output_buffer": (Real32 * position_len)(),
    }


def deform_skinned_positions_native(
    skinning_buffers,
    matrix_buffer,
    matrix_valid_buffer,
    skeleton_bone_count: int,
    model_placement_buffer,
    rotate_cos: float,
    rotate_sin: float,
):
    if not native_runtime_skinning_available():
        return None
    if not skinning_buffers or matrix_buffer is None or matrix_valid_buffer is None:
        return None

    has_model_placement = 1 if model_placement_buffer is not None else 0
    try:
        ok = _lib.GrannyRsDeformSkinnedMeshPositions(
            skinning_buffers["position_buffer"],
            int(skinning_buffers["position_len"]),
            skinning_buffers["influence_offsets"],
            int(skinning_buffers["influence_offsets_len"]),
            skinning_buffers["influence_bones"],
            skinning_buffers["influence_weights"],
            int(skinning_buffers["influence_count"]),
            matrix_buffer,
            matrix_valid_buffer,
            int(len(matrix_valid_buffer)),
            int(skeleton_bone_count),
            model_placement_buffer,
            has_model_placement,
            Real32(float(rotate_cos)),
            Real32(float(rotate_sin)),
            skinning_buffers["output_buffer"],
            int(skinning_buffers["position_len"]),
        )
    except Exception as exc:
        print(f"BlenderGR2rs: native skinning error: {exc}")
        return None
    return skinning_buffers["output_buffer"] if ok else None


def copy_mesh_bone_binding_names(mesh_ptr) -> List[str]:
    """Return mesh-level BoneBinding names in mesh-local bone-index order."""
    if not mesh_ptr or not _lib:
        return []
    if not hasattr(_lib, 'GrannyRsGetMeshBoneBindingCount') or not hasattr(_lib, 'GrannyRsGetMeshBoneBindingName'):
        return []

    try:
        count = int(_lib.GrannyRsGetMeshBoneBindingCount(mesh_ptr))
    except Exception as e:
        print(f"BlenderGR2rs: get mesh bone binding count error: {e}")
        return []
    if count <= 0 or count > 4096:
        return []

    names: List[str] = []
    for index in range(count):
        buf = create_string_buffer(256)
        try:
            ok = _lib.GrannyRsGetMeshBoneBindingName(mesh_ptr, int(index), buf, 256)
        except Exception as e:
            print(f"BlenderGR2rs: get mesh bone binding name error: {e}")
            return []
        if ok:
            names.append(buf.value.decode('utf-8', errors='ignore'))
        else:
            names.append("")
    return names


def copy_mesh_binding_bone_indices(mesh_ptr, from_skeleton_ptr, to_skeleton_ptr=None) -> Optional[List[int]]:
    """Return the mesh-local bone-index to skeleton bone-index mapping.

    Per-vertex bone indices in a Granny mesh address the mesh's BoneBindings
    table, not necessarily the file skeleton directly. ``GrannyNewMeshBinding``
    resolves that table against the skeleton by name and exposes the map that
    Granny's runtime uses for skinning.
    """
    if not mesh_ptr or not from_skeleton_ptr or not _lib:
        return None
    required = (
        'GrannyNewMeshBinding',
        'GrannyFreeMeshBinding',
        'GrannyGetMeshBindingBoneCount',
        'GrannyGetMeshBindingFromBoneIndices',
    )
    if any(not hasattr(_lib, name) for name in required):
        return None

    target_skeleton_ptr = to_skeleton_ptr or from_skeleton_ptr
    binding = None
    try:
        raw_binding = _lib.GrannyNewMeshBinding(
            mesh_ptr, from_skeleton_ptr, target_skeleton_ptr
        )
        if not raw_binding:
            return None
        binding = c_void_p(raw_binding)

        count = int(_lib.GrannyGetMeshBindingBoneCount(binding))
        if count <= 0:
            return None

        indices_ptr = _lib.GrannyGetMeshBindingFromBoneIndices(binding)
        if not indices_ptr:
            return None

        return [int(indices_ptr[i]) for i in range(count)]
    except Exception as e:
        print(f"BlenderGR2rs: copy_mesh_binding_bone_indices error: {e}")
        return None
    finally:
        if binding:
            try:
                _lib.GrannyFreeMeshBinding(binding)
            except Exception:
                pass


def get_skeleton_name(skeleton_ptr) -> str:
    """Get skeleton name"""
    if not skeleton_ptr or not _lib:
        return ""
    try:
        buf = create_string_buffer(256)
        _lib.GrannyRsGetSkeletonName(skeleton_ptr, buf, 256)
        return buf.value.decode('utf-8', errors='ignore')
    except Exception:
        return ""


def get_model_name(model_ptr) -> str:
    """Get a model name when the DLL exposes model metadata."""
    if not model_ptr or not _lib:
        return ""
    try:
        if hasattr(_lib, 'GrannyRsGetModelName'):
            buf = create_string_buffer(256)
            if _lib.GrannyRsGetModelName(model_ptr, buf, 256):
                return buf.value.decode('utf-8', errors='ignore')
    except Exception as e:
        print(f"BlenderGR2rs: get_model_name error: {e}")
    return ""


def get_model_mesh_count(model_ptr) -> int:
    """Return the number of meshes referenced by a model binding."""
    if not model_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetModelMeshCount'):
            return int(_lib.GrannyRsGetModelMeshCount(model_ptr))
    except Exception:
        pass
    return 0


def get_model_mesh(model_ptr, index: int) -> Optional[c_void_p]:
    """Return a mesh pointer from a model mesh binding."""
    if not model_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetModelMesh'):
            result = _lib.GrannyRsGetModelMesh(model_ptr, index)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None


def get_model_skeleton(model_ptr) -> Optional[c_void_p]:
    """Return the model's skeleton pointer when available."""
    if not model_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetModelSkeleton'):
            result = _lib.GrannyRsGetModelSkeleton(model_ptr)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None


def get_model_initial_placement4x4(model_ptr) -> Optional[List[float]]:
    """Return a model's Granny initial placement matrix as 16 row-major floats."""
    if not model_ptr or not _lib:
        return None
    try:
        if not hasattr(_lib, 'GrannyGetModelInitialPlacement4x4'):
            return None
        buf = (Real32 * 16)()
        _lib.GrannyGetModelInitialPlacement4x4(model_ptr, buf)
        return [float(buf[i]) for i in range(16)]
    except Exception as e:
        print(f"BlenderGR2rs: get_model_initial_placement4x4 error: {e}")
        return None


def get_skeleton_bone_count(skeleton_ptr) -> int:
    """Get bone count for skeleton"""
    if not skeleton_ptr or not _lib:
        return 0
    try:
        return _lib.GrannyRsGetSkeletonBoneCount(skeleton_ptr)
    except Exception:
        return 0


def get_skeleton_lod_type(skeleton_ptr) -> int:
    """Return the raw Granny skeleton LOD type through the safe Rust FFI."""
    if not skeleton_ptr or not _lib:
        return -1
    try:
        if hasattr(_lib, 'GrannyRsGetSkeletonLODType'):
            return int(_lib.GrannyRsGetSkeletonLODType(skeleton_ptr))
    except Exception:
        pass
    return -1


def skeleton_lod_label(lod_type: int) -> str:
    """Human-readable Granny skeleton LOD type."""
    return {
        0: "No Skeleton LOD",
        1: "Estimated Skeleton LOD",
        2: "Measured Skeleton LOD",
    }.get(int(lod_type), "Unknown Skeleton LOD")


def get_skeleton_lod_error_range(skeleton_ptr) -> Optional[Tuple[float, float]]:
    """Return min/max bone LOD errors through the safe Rust FFI."""
    if not skeleton_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetSkeletonLODErrorRange'):
            min_error = Real32()
            max_error = Real32()
            ok = _lib.GrannyRsGetSkeletonLODErrorRange(
                skeleton_ptr,
                byref(min_error),
                byref(max_error),
            )
            if ok:
                return (float(min_error.value), float(max_error.value))
    except Exception:
        pass
    return None


def get_skeleton_bone_count_for_lod(skeleton_ptr, allowed_error: float) -> int:
    """Return Granny's LOD-filtered bone count for a given allowed error."""
    if not skeleton_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyGetBoneCountForLOD'):
            return int(_lib.GrannyGetBoneCountForLOD(skeleton_ptr, float(allowed_error)))
    except Exception:
        pass
    return 0


def get_bone_name(skeleton_ptr, bone_index: int) -> str:
    """Get bone name by index from the Granny skeleton.

    Uses ``GrannyRsGetSkeletonBoneName`` which reads the C-layout BoneRaw struct
    and resolves the name pointer through the file's section table.
    Falls back to a synthetic ``Bone_N`` name only when the DLL call fails.
    """
    if not skeleton_ptr or not _lib:
        return f"Bone_{bone_index}"
    try:
        if hasattr(_lib, 'GrannyRsGetSkeletonBoneName'):
            buf = create_string_buffer(256)
            ok = _lib.GrannyRsGetSkeletonBoneName(skeleton_ptr, bone_index, buf, 256)
            if ok:
                name = buf.value.decode('utf-8', errors='ignore')
                if name:
                    return name
    except Exception as e:
        print(f"BlenderGR2rs: get_bone_name error (idx={bone_index}): {e}")
    return f"Bone_{bone_index}"


def get_bone_parent_index(skeleton_ptr, bone_index: int) -> int:
    """Get parent bone index (-1 for root)."""
    if not skeleton_ptr or not _lib:
        return -1
    try:
        # Real export
        if hasattr(_lib, 'GrannyRsGetSkeletonBoneParentIndex'):
            return _lib.GrannyRsGetSkeletonBoneParentIndex(skeleton_ptr, bone_index)
        # Legacy fallback
        if hasattr(_lib, 'GrannyRsGetBoneParent'):
            return _lib.GrannyRsGetBoneParent(skeleton_ptr, bone_index)
    except Exception as e:
        print(f"BlenderGR2rs: get_bone_parent_index error (idx={bone_index}): {e}")
    return -1


def get_bone_local_transform(skeleton_ptr, bone_index: int) -> Optional[dict]:
    """Get bone local transform (position, orientation, scale_shear).

    Preferred path uses ``GrannyRsGetSkeletonBoneLocalTransform`` which fills the
    full Granny ``Transform`` struct (flags, position[3], orientation[4],
    scale_shear[3][3]). Returns a dict with keys ``position`` (3-tuple),
    ``orientation`` (4-tuple, x,y,z,w) and ``scale_shear`` (3x3 row-major tuples).

    Falls back to the position-only legacy export if present, then to identity.
    """
    if not skeleton_ptr or not _lib:
        return None

    # Preferred: full transform
    try:
        if hasattr(_lib, 'GrannyRsGetSkeletonBoneLocalTransform'):
            xform = Transform()
            ok = _lib.GrannyRsGetSkeletonBoneLocalTransform(
                skeleton_ptr, bone_index, ctypes.byref(xform)
            )
            if ok:
                pos = (xform.position[0], xform.position[1], xform.position[2])
                ori = (xform.orientation[0], xform.orientation[1],
                       xform.orientation[2], xform.orientation[3])
                ss = tuple(
                    (xform.scale_shear[r][0], xform.scale_shear[r][1], xform.scale_shear[r][2])
                    for r in range(3)
                )
                return {
                    'flags': int(xform.flags),
                    'position': pos,
                    'orientation': ori,
                    'scale_shear': ss,
                }
    except Exception as e:
        print(f"BlenderGR2rs: get_bone_local_transform error (idx={bone_index}): {e}")

    # Legacy fallback: position only
    try:
        if hasattr(_lib, 'GrannyRsGetBoneLocalPosition'):
            buf = (Real32 * 3)()
            if _lib.GrannyRsGetBoneLocalPosition(skeleton_ptr, bone_index, buf):
                return {
                    'flags': 0,
                    'position': (buf[0], buf[1], buf[2]),
                    'orientation': (0.0, 0.0, 0.0, 1.0),
                    'scale_shear': ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
                }
    except Exception:
        pass

    return {
        'flags': 0,
        'position': (0.0, 0.0, 0.0),
        'orientation': (0.0, 0.0, 0.0, 1.0),
        'scale_shear': ((1.0, 0.0, 0.0), (0.0, 1.0, 0.0), (0.0, 0.0, 1.0)),
    }




def get_bone_inverse_world(skeleton_ptr, bone_index: int):
    """Get the bone's inverse-world (bind-pose) matrix as a 16-float row-major list.

    Returns a list of 16 ``float`` values laid out row-major to match Granny's
    ``matrix_4x4`` C layout, or ``None`` if the call fails or the function is
    not exported by the loaded DLL.

    The matrix transforms a vertex in mesh world-space coordinates (the dressed
    bind pose) into the bone's local coordinate frame. Inverting it yields the
    bone's world bind-pose transform.
    """
    if not skeleton_ptr or not _lib:
        return None
    if not hasattr(_lib, 'GrannyRsGetSkeletonBoneInverseWorld'):
        return None
    try:
        buf = (Real32 * 16)()
        ok = _lib.GrannyRsGetSkeletonBoneInverseWorld(skeleton_ptr, bone_index, buf)
        if ok:
            return [float(buf[i]) for i in range(16)]
    except Exception as e:
        print(f"BlenderGR2rs: get_bone_inverse_world error (idx={bone_index}): {e}")
    return None


def get_animation_name(anim_ptr) -> str:
    """Get animation name"""
    if not anim_ptr or not _lib:
        return ""
    buf = create_string_buffer(256)
    _lib.GrannyRsGetAnimationName(anim_ptr, buf, 256)
    return buf.value.decode('utf-8', errors='ignore')


def get_animation_duration(anim_ptr) -> float:
    """Get animation duration in seconds"""
    if not anim_ptr or not _lib:
        return 0.0
    return _lib.GrannyRsGetAnimationDuration(anim_ptr)


def get_animation_time_step(anim_ptr) -> float:
    """Get animation time step in seconds, or 0 when unavailable."""
    if not anim_ptr or not _lib:
        return 0.0
    try:
        if hasattr(_lib, 'GrannyRsGetAnimationTimeStep'):
            return float(_lib.GrannyRsGetAnimationTimeStep(anim_ptr))
    except Exception as e:
        print(f"BlenderGR2rs: get_animation_time_step error: {e}")
    return 0.0


def get_animation_oversampling(anim_ptr) -> float:
    """Get animation oversampling factor, or 1 when unavailable."""
    if not anim_ptr or not _lib:
        return 1.0
    try:
        if hasattr(_lib, 'GrannyRsGetAnimationOversampling'):
            value = float(_lib.GrannyRsGetAnimationOversampling(anim_ptr))
            if value > 0.0:
                return value
    except Exception as e:
        print(f"BlenderGR2rs: get_animation_oversampling error: {e}")
    return 1.0


def get_animation_text_entries(anim_ptr, track_group_index: int = 0):
    """Return text-track entries as ``(time, text, track_name)`` tuples."""
    if not anim_ptr or not _lib:
        return []
    if not all(hasattr(_lib, name) for name in (
        'GrannyRsGetTextTrackCount',
        'GrannyRsGetTextTrackName',
        'GrannyRsGetTextTrackEntryCount',
        'GrannyRsGetTextTrackEntry',
    )):
        return []

    entries = []
    try:
        text_track_count = _lib.GrannyRsGetTextTrackCount(anim_ptr, track_group_index)
        for text_track_index in range(max(0, text_track_count)):
            name_buf = create_string_buffer(256)
            track_name = ""
            if _lib.GrannyRsGetTextTrackName(
                anim_ptr, track_group_index, text_track_index, name_buf, 256
            ):
                track_name = name_buf.value.decode('utf-8', errors='ignore')

            entry_count = _lib.GrannyRsGetTextTrackEntryCount(
                anim_ptr, track_group_index, text_track_index
            )
            for entry_index in range(max(0, entry_count)):
                time_value = Real32()
                text_buf = create_string_buffer(512)
                ok = _lib.GrannyRsGetTextTrackEntry(
                    anim_ptr,
                    track_group_index,
                    text_track_index,
                    entry_index,
                    byref(time_value),
                    text_buf,
                    512,
                )
                if ok:
                    text = text_buf.value.decode('utf-8', errors='ignore')
                    entries.append((float(time_value.value), text, track_name))
    except Exception as e:
        print(f"BlenderGR2rs: get_animation_text_entries error: {e}")
    return entries


class ModelAnimationSampler:
    """Small owner for Granny model-instance animation sampling resources."""

    def __init__(self, model_ptr, anim_ptr, bone_count: int):
        if _lib is None:
            raise RuntimeError("Native library not loaded")
        missing = [
            name for name in (
                'GrannyInstantiateModel',
                'GrannyFreeModelInstance',
                'GrannyNewLocalPose',
                'GrannyFreeLocalPose',
                'GrannyNewWorldPose',
                'GrannyFreeWorldPose',
                'GrannyPlayControlledAnimation',
                'GrannySetModelClock',
                'GrannySampleModelAnimationsAccelerated',
                'GrannyGetWorldPose4x4',
            )
            if not hasattr(_lib, name)
        ]
        if missing:
            raise RuntimeError("Native library missing animation sampler exports: " + ", ".join(missing))
        if not model_ptr:
            raise RuntimeError("Model pointer is null")
        if not anim_ptr:
            raise RuntimeError("Animation pointer is null")
        if bone_count <= 0:
            raise RuntimeError("Invalid bone count")

        self.bone_count = int(bone_count)
        self.instance = c_void_p()
        self.local_pose = c_void_p()
        self.world_pose = c_void_p()
        self.control = c_void_p()
        self.has_composite_matrices = hasattr(_lib, 'GrannyGetWorldPoseComposite4x4')

        try:
            self.instance = c_void_p(_lib.GrannyInstantiateModel(model_ptr))
            if not self.instance:
                raise RuntimeError("GrannyInstantiateModel failed")

            self.local_pose = c_void_p(_lib.GrannyNewLocalPose(self.bone_count))
            self.world_pose = c_void_p(_lib.GrannyNewWorldPose(self.bone_count))
            if not self.local_pose or not self.world_pose:
                raise RuntimeError("Failed to allocate Granny pose buffers")

            self.control = c_void_p(_lib.GrannyPlayControlledAnimation(
                Real32(0.0), anim_ptr, self.instance
            ))
            if not self.control:
                raise RuntimeError("GrannyPlayControlledAnimation failed")
        except Exception:
            self.close()
            raise

    def close(self):
        """Release owned Granny sampling resources."""
        global _lib
        if _lib is None:
            self.instance = None
            self.local_pose = None
            self.world_pose = None
            return

        if self.world_pose:
            try:
                _lib.GrannyFreeWorldPose(self.world_pose)
            except Exception:
                pass
            self.world_pose = None

        if self.local_pose:
            try:
                _lib.GrannyFreeLocalPose(self.local_pose)
            except Exception:
                pass
            self.local_pose = None

        if self.instance:
            try:
                _lib.GrannyFreeModelInstance(self.instance)
            except Exception:
                pass
            self.instance = None

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, tb):
        self.close()

    def __del__(self):
        self.close()

    def _sample_pose_matrices(self, time_seconds: float, getter_name: str, bone_indices=None):
        if not self.instance or not self.local_pose or not self.world_pose:
            raise RuntimeError("Sampler is closed")

        getter = getattr(_lib, getter_name, None)
        if getter is None:
            raise RuntimeError(f"Native library missing {getter_name}")

        _lib.GrannySetModelClock(self.instance, Real32(float(time_seconds)))
        _lib.GrannySampleModelAnimationsAccelerated(
            self.instance, self.bone_count, None, self.local_pose, self.world_pose
        )

        if bone_indices is None:
            matrices = []
            iterable = range(self.bone_count)
            sparse = False
        else:
            matrices = [None] * self.bone_count
            iterable = bone_indices
            sparse = True

        for bone_index in iterable:
            bone_index = int(bone_index)
            if bone_index < 0 or bone_index >= self.bone_count:
                continue
            ptr = getter(self.world_pose, bone_index)
            if not ptr:
                if not sparse:
                    matrices.append(None)
                continue
            matrix = [float(ptr[i]) for i in range(16)]
            if sparse:
                matrices[bone_index] = matrix
            else:
                matrices.append(matrix)
        return matrices

    def sample_world_matrices(self, time_seconds: float):
        """Sample current animation and return per-bone row-major world matrices."""
        return self._sample_pose_matrices(time_seconds, 'GrannyGetWorldPose4x4')

    def sample_composite_matrices(self, time_seconds: float):
        """Sample current animation and return per-bone row-major skinning matrices."""
        return self._sample_pose_matrices(time_seconds, 'GrannyGetWorldPoseComposite4x4')

    def sample_composite_matrices_subset(self, time_seconds: float, bone_indices):
        """Sample current animation and return sparse composite matrices for selected bones."""
        return self._sample_pose_matrices(
            time_seconds,
            'GrannyGetWorldPoseComposite4x4',
            bone_indices=bone_indices,
        )


def sample_model_bind_composite_matrices(model_ptr, bone_count: int):
    """Return Granny runtime composite matrices for a model at bind pose.

    Rigid item GR2s still have a model skeleton and mesh binding. The game
    samples the child model through Granny and renders rigid meshes with the
    resulting composite matrix, so raw vertices must be moved through the same
    bind-pose composite before a Blender bone-parented attachment matches game
    placement.
    """
    if _lib is None:
        raise RuntimeError("Native library not loaded")
    missing = [
        name for name in (
            'GrannyInstantiateModel',
            'GrannyFreeModelInstance',
            'GrannyNewLocalPose',
            'GrannyFreeLocalPose',
            'GrannyNewWorldPose',
            'GrannyFreeWorldPose',
            'GrannySampleModelAnimationsAccelerated',
            'GrannyGetWorldPoseComposite4x4',
        )
        if not hasattr(_lib, name)
    ]
    if missing:
        raise RuntimeError("Native library missing bind composite exports: " + ", ".join(missing))
    if not model_ptr:
        raise RuntimeError("Model pointer is null")
    if bone_count <= 0:
        raise RuntimeError("Invalid bone count")

    instance = c_void_p()
    local_pose = c_void_p()
    world_pose = c_void_p()
    try:
        instance = c_void_p(_lib.GrannyInstantiateModel(model_ptr))
        if not instance:
            raise RuntimeError("GrannyInstantiateModel failed")

        local_pose = c_void_p(_lib.GrannyNewLocalPose(int(bone_count)))
        world_pose = c_void_p(_lib.GrannyNewWorldPose(int(bone_count)))
        if not local_pose or not world_pose:
            raise RuntimeError("Failed to allocate Granny pose buffers")

        _lib.GrannySampleModelAnimationsAccelerated(
            instance, int(bone_count), None, local_pose, world_pose
        )

        matrices = []
        for bone_index in range(int(bone_count)):
            ptr = _lib.GrannyGetWorldPoseComposite4x4(world_pose, bone_index)
            matrices.append([float(ptr[i]) for i in range(16)] if ptr else None)
        return matrices
    finally:
        if world_pose:
            try:
                _lib.GrannyFreeWorldPose(world_pose)
            except Exception:
                pass
        if local_pose:
            try:
                _lib.GrannyFreeLocalPose(local_pose)
            except Exception:
                pass
        if instance:
            try:
                _lib.GrannyFreeModelInstance(instance)
            except Exception:
                pass


def get_material_name(material_ptr) -> str:
    """Get material name"""
    if not material_ptr or not _lib:
        return ""
    try:
        buf = create_string_buffer(256)
        _lib.GrannyRsGetMaterialName(material_ptr, buf, 256)
        return buf.value.decode('utf-8', errors='ignore')
    except Exception as e:
        print(f"BlenderGR2rs: Error getting material name: {e}")
        return ""


def get_mesh_material_count(mesh_ptr) -> int:
    """Get number of materials for a mesh"""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetMeshMaterialCount'):
            return _lib.GrannyRsGetMeshMaterialCount(mesh_ptr)
    except Exception:
        pass
    return 0


def get_mesh_material(mesh_ptr, index: int):
    """Get material pointer for a mesh by index"""
    if not mesh_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetMeshMaterial'):
            result = _lib.GrannyRsGetMeshMaterial(mesh_ptr, index)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None


def get_texture_name(texture_ptr) -> str:
    """Get texture name"""
    if not texture_ptr or not _lib:
        return ""
    try:
        if hasattr(_lib, 'GrannyRsGetTextureName'):
            buf = create_string_buffer(256)
            _lib.GrannyRsGetTextureName(texture_ptr, buf, 256)
            return buf.value.decode('utf-8', errors='ignore')
    except Exception:
        pass
    return ""


def get_texture_dimensions(texture_ptr) -> tuple:
    """Get texture width and height"""
    if not texture_ptr or not _lib:
        return (0, 0)
    try:
        width = 0
        height = 0
        if hasattr(_lib, 'GrannyRsGetTextureWidth'):
            width = _lib.GrannyRsGetTextureWidth(texture_ptr)
        if hasattr(_lib, 'GrannyRsGetTextureHeight'):
            height = _lib.GrannyRsGetTextureHeight(texture_ptr)
        return (width, height)
    except Exception:
        return (0, 0)


def get_texture_type(texture_ptr) -> int:
    """Get Granny texture type enum value."""
    if not texture_ptr or not _lib:
        return -1
    try:
        if hasattr(_lib, 'GrannyRsGetTextureType'):
            return int(_lib.GrannyRsGetTextureType(texture_ptr))
    except Exception:
        pass
    return -1


def get_texture_encoding(texture_ptr) -> int:
    """Get Granny texture encoding enum value."""
    if not texture_ptr or not _lib:
        return -1
    try:
        if hasattr(_lib, 'GrannyRsGetTextureEncoding'):
            return int(_lib.GrannyRsGetTextureEncoding(texture_ptr))
    except Exception:
        pass
    return -1


def get_texture_sub_format(texture_ptr) -> int:
    """Get Granny texture encoding sub-format value."""
    if not texture_ptr or not _lib:
        return -1
    try:
        if hasattr(_lib, 'GrannyRsGetTextureSubFormat'):
            return int(_lib.GrannyRsGetTextureSubFormat(texture_ptr))
    except Exception:
        pass
    return -1


def get_texture_image_count(texture_ptr) -> int:
    """Get number of Granny texture images."""
    if not texture_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetTextureImageCount'):
            return int(_lib.GrannyRsGetTextureImageCount(texture_ptr))
    except Exception:
        pass
    return 0


def get_texture_mip_count(texture_ptr, image_index: int = 0) -> int:
    """Get number of mip levels for one Granny texture image."""
    if not texture_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetTextureMipLevelCount'):
            return int(_lib.GrannyRsGetTextureMipLevelCount(texture_ptr, image_index))
    except Exception:
        pass
    return 0


def get_texture_mip_dimensions(texture_ptr, mip_index: int = 0) -> tuple:
    """Get dimensions for one Granny texture mip level."""
    if not texture_ptr or not _lib:
        return (0, 0)
    try:
        if hasattr(_lib, 'GrannyRsGetTextureMipDimensions'):
            width = Int32()
            height = Int32()
            ok = _lib.GrannyRsGetTextureMipDimensions(texture_ptr, mip_index, byref(width), byref(height))
            if ok:
                return (int(width.value), int(height.value))
    except Exception:
        pass
    return (0, 0)


def copy_texture_rgba(
    texture_ptr,
    *,
    mip_index: int = 0,
    allow_native_decode: bool = False,
) -> Optional[bytes]:
    """Copy texture data as RGBA bytes.

    Embedded texture decoding is intentionally opt-in. When RAD's Granny DLL is
    available, prefer it for image conversion so Bink texture output matches
    Granny Viewer. Fall back to granny_rs when the legacy decoder is absent.
    """
    if not texture_ptr or not _lib:
        return None
    if not allow_native_decode:
        return None
    try:
        if not hasattr(_lib, 'GrannyRsCopyTextureImageRGBA'):
            return None
        
        width, height = get_texture_mip_dimensions(texture_ptr, mip_index)
        if width <= 0 or height <= 0:
            width, height = get_texture_dimensions(texture_ptr)
        if width <= 0 or height <= 0:
            return None
        
        # Allocate buffer for RGBA data (4 bytes per pixel)
        buf_size = width * height * 4
        if buf_size <= 0 or buf_size > 256 * 1024 * 1024:
            return None

        legacy_data = _copy_texture_rgba_legacy(
            texture_ptr,
            mip_index=int(mip_index),
            width=int(width),
            height=int(height),
        )
        if legacy_data:
            return legacy_data

        buf = (UInt8 * buf_size)()
        
        result = _lib.GrannyRsCopyTextureImageRGBA(texture_ptr, 0, int(mip_index), buf, buf_size)
        if result > 0:
            return bytes(buf)
    except Exception as e:
        print(f"BlenderGR2rs: Error copying texture: {e}")
    return None


def get_material_diffuse_texture(material_ptr):
    """Get diffuse texture from material"""
    if not material_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialDiffuseTexture'):
            result = _lib.GrannyRsGetMaterialDiffuseTexture(material_ptr)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None


def get_material_map_count(material_ptr) -> int:
    """Get number of maps in a material"""
    if not material_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialMapCount'):
            return _lib.GrannyRsGetMaterialMapCount(material_ptr)
    except Exception:
        pass
    return 0


def get_material_map_usage(material_ptr, index: int) -> str:
    """Get the usage string for a material map"""
    if not material_ptr or not _lib:
        return ""
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialMapUsage'):
            buf = create_string_buffer(256)
            result = _lib.GrannyRsGetMaterialMapUsage(material_ptr, index, buf, 256)
            if result:
                return buf.value.decode('utf-8', errors='ignore')
    except Exception:
        pass
    return ""


def get_material_map_texture(material_ptr, index: int):
    """Get the texture pointer for a material map"""
    if not material_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialMapTexture'):
            result = _lib.GrannyRsGetMaterialMapTexture(material_ptr, index)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None


def get_material_map_texture_name(material_ptr, index: int) -> str:
    """Get the texture name for a material map"""
    if not material_ptr or not _lib:
        return ""
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialMapTextureName'):
            buf = create_string_buffer(256)
            result = _lib.GrannyRsGetMaterialMapTextureName(material_ptr, index, buf, 256)
            if result:
                return buf.value.decode('utf-8', errors='ignore')
    except Exception:
        pass
    return ""


def get_material_direct_texture(material_ptr):
    """Get direct texture from material"""
    if not material_ptr or not _lib:
        return None
    try:
        if hasattr(_lib, 'GrannyRsGetMaterialDirectTexture'):
            result = _lib.GrannyRsGetMaterialDirectTexture(material_ptr)
            return c_void_p(result) if result else None
    except Exception:
        pass
    return None

def get_material_pbr_scalars(material_ptr):
    """Return authored diffuse, metallic, and roughness scalar values."""
    if not material_ptr or not _lib or not hasattr(
        _lib,
        'GrannyRsGetMaterialPbrScalars',
    ):
        return None
    diffuse = (Real32 * 4)()
    metallic = Real32()
    roughness = Real32()
    try:
        found = _lib.GrannyRsGetMaterialPbrScalars(
            material_ptr,
            diffuse,
            byref(metallic),
            byref(roughness),
        )
    except Exception:
        return None
    if not found:
        return None
    return {
        "diffuse_color": tuple(float(value) for value in diffuse),
        "metallic": float(metallic.value),
        "roughness": float(roughness.value),
    }



def material_has_diffuse_color_map(material_ptr) -> bool:
    """Check if material has a 'Diffuse Color' map without texture"""
    if not material_ptr:
        return False
    
    # Check if material has texture - if yes, it's not a solid color material
    diffuse_tex = get_material_diffuse_texture(material_ptr)
    if diffuse_tex:
        return False
    
    # Check maps for "Diffuse Color" usage
    map_count = get_material_map_count(material_ptr)
    for i in range(map_count):
        usage = get_material_map_usage(material_ptr, i)
        if "Diffuse" in usage and "Color" in usage:
            return True
    return False


def get_mesh_triangle_group_count(mesh_ptr) -> int:
    """Get number of triangle groups (material groups) in a mesh"""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyGetMeshTriangleGroupCount'):
            return _lib.GrannyGetMeshTriangleGroupCount(mesh_ptr)
    except Exception:
        pass
    return 0


def get_mesh_triangle_groups(mesh_ptr) -> List[dict]:
    """Get triangle groups as list of {material_index, tri_first, tri_count}"""
    if not mesh_ptr or not _lib:
        return []
    try:
        if not hasattr(_lib, 'GrannyGetMeshTriangleGroups'):
            return []
        
        count = get_mesh_triangle_group_count(mesh_ptr)
        if count <= 0:
            return []
        
        # RawTriMaterialGroup is 3 Int32s: material_index, tri_first, tri_count
        groups_ptr = _lib.GrannyGetMeshTriangleGroups(mesh_ptr)
        if not groups_ptr:
            return []
        
        groups = []
        ptr = c_void_p(groups_ptr)
        for i in range(count):
            # Read 3 Int32 values
            offset = i * 12  # 3 * 4 bytes
            data = (Int32 * 3).from_address(ptr.value + offset)
            groups.append({
                'material_index': data[0],
                'tri_first': data[1],
                'tri_count': data[2]
            })
        return groups
    except Exception as e:
        print(f"BlenderGR2rs: Error getting triangle groups: {e}")
    return []


def get_mesh_morph_target_count(mesh_ptr) -> int:
    """Get the number of native morph targets on a mesh."""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetMeshMorphTargetCount'):
            return _lib.GrannyRsGetMeshMorphTargetCount(mesh_ptr)
    except Exception:
        pass
    return 0


def get_mesh_vertex_color_count(mesh_ptr) -> int:
    """Get number of vertex color channels"""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetMeshDiffuseColorChannelCount'):
            return _lib.GrannyRsGetMeshDiffuseColorChannelCount(mesh_ptr)
    except Exception:
        pass
    return 0
def get_mesh_specular_color_count(mesh_ptr) -> int:
    """Get the number of specular vertex-color channels."""
    if not mesh_ptr or not _lib:
        return 0
    try:
        if hasattr(_lib, 'GrannyRsGetMeshSpecularColorChannelCount'):
            return _lib.GrannyRsGetMeshSpecularColorChannelCount(mesh_ptr)
    except Exception:
        pass
    return 0



def copy_mesh_vertex_colors(mesh_ptr, channel: int = 0) -> Optional[List[tuple]]:
    """Copy vertex colors as list of (r, g, b, a) tuples"""
    if not mesh_ptr or not _lib:
        return None
    try:
        if not hasattr(_lib, 'GrannyRsCopyMeshVertexColors'):
            return None
        
        vertex_count = _lib.GrannyGetMeshVertexCount(mesh_ptr)
        if vertex_count <= 0:
            return None
        
        # 4 floats per vertex (RGBA)
        buf_size = vertex_count * 4
        buf = (Real32 * buf_size)()
        
        result = _lib.GrannyRsCopyMeshVertexColors(mesh_ptr, channel, buf, buf_size)
        if result:
            colors = []
            for i in range(vertex_count):
                base = i * 4
                colors.append((buf[base], buf[base + 1], buf[base + 2], buf[base + 3]))
            return colors
    except Exception as e:
        print(f"BlenderGR2rs: Error copying vertex colors: {e}")
    return None
def copy_mesh_specular_colors(
    mesh_ptr,
    channel: int = 0,
) -> Optional[List[tuple]]:
    """Copy specular vertex colors as (r, g, b, a) tuples."""
    if not mesh_ptr or not _lib:
        return None
    try:
        if not hasattr(_lib, 'GrannyRsCopyMeshSpecularColors'):
            return None
        vertex_count = _lib.GrannyGetMeshVertexCount(mesh_ptr)
        if vertex_count <= 0:
            return None
        buf_size = vertex_count * 4
        buf = (Real32 * buf_size)()
        result = _lib.GrannyRsCopyMeshSpecularColors(
            mesh_ptr,
            channel,
            buf,
            buf_size,
        )
        if result:
            return [
                tuple(buf[index * 4 + offset] for offset in range(4))
                for index in range(vertex_count)
            ]
    except Exception as exc:
        print(f"BlenderGR2rs: Error copying specular vertex colors: {exc}")
    return None

