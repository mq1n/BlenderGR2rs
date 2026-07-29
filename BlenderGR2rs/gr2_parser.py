# gr2_parser.py - Pure Python GR2 file parser
# Parses GR2 binary format directly when native library is not available

import struct
import zlib
from dataclasses import dataclass, field
from typing import Optional, List, Dict, Tuple, BinaryIO, Any

__all__ = [
    "Transform",
    "Bone",
    "Skeleton",
    "Material",
    "MeshData",
    "AnimationKey",
    "AnimationTrack",
    "Animation",
    "Texture",
    "Model",
    "Gr2Data",
    "GR2_MAGIC",
    "GR2_MAGIC_ALT",
    "Gr2Parser",
    "Gr2Writer",
]


@dataclass
class Transform:
    """Transform data for bones"""
    flags: int = 0
    position: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    orientation: Tuple[float, float, float, float] = (0.0, 0.0, 0.0, 1.0)  # Quaternion (x, y, z, w)
    scale_shear: List[List[float]] = field(default_factory=lambda: [[1, 0, 0], [0, 1, 0], [0, 0, 1]])


@dataclass
class Bone:
    """Bone data"""
    name: str = ""
    parent_index: int = -1
    local_transform: Transform = field(default_factory=Transform)
    inverse_world_transform: Optional[List[List[float]]] = None
    lod_error: Optional[float] = None


@dataclass
class Skeleton:
    """Skeleton data"""
    name: str = ""
    bones: List[Bone] = field(default_factory=list)
    lod_type: Optional[int] = None


@dataclass
class Material:
    """Material data"""
    name: str = ""
    diffuse_color: Tuple[float, float, float, float] = (1.0, 1.0, 1.0, 1.0)
    metallic: float = 0.0
    roughness: float = 0.5
    texture_maps: Dict[str, str] = field(default_factory=dict)
    maps: Optional[List[Dict[str, Any]]] = None
    texture: Optional[Dict[str, Any]] = None
    emit_scalar_overrides: bool = field(default=False, repr=False)


@dataclass
class MeshData:
    """Mesh geometry data"""
    name: str = ""
    positions: List[Tuple[float, float, float]] = field(default_factory=list)
    normals: List[Tuple[float, float, float]] = field(default_factory=list)
    tangents: List[Tuple[float, float, float]] = field(default_factory=list)
    binormals: List[Tuple[float, float, float]] = field(default_factory=list)
    uvs: List[Optional[Tuple[float, float]]] = field(default_factory=list)
    uv_layers: List[List[Optional[Tuple[float, float]]]] = field(default_factory=list)
    color_layers: List[List[Optional[Tuple[float, float, float, float]]]] = field(default_factory=list)
    color_layer_semantics: List[str] = field(default_factory=list)
    removed_color_components: List[str] = field(default_factory=list)
    indices: List[int] = field(default_factory=list)
    bone_indices: List[List[int]] = field(default_factory=list)
    bone_weights: List[List[float]] = field(default_factory=list)
    bone_bindings: List[int] = field(default_factory=list)
    bone_binding_names: List[str] = field(default_factory=list)
    bone_binding_bounds: List[Dict[str, Any]] = field(default_factory=list)
    material_indices: List[int] = field(default_factory=list)
    material_slot_indices: List[int] = field(default_factory=list)
    material_bindings: List[int] = field(default_factory=list)
    skeleton_index: int = -1
    source_vertex_data_path: Optional[str] = None
    source_vertex_indices: List[int] = field(default_factory=list)
    source_vertex_data_mesh_index: Optional[int] = None
    source_vertex_data_sha256: Optional[str] = None


@dataclass
class AnimationKey:
    """Single keyframe"""
    time: float = 0.0
    value: Any = None


@dataclass
class AnimationTrack:
    """Animation track for a single bone"""
    bone_name: str = ""
    flags: int = 0
    position_keys: List[AnimationKey] = field(default_factory=list)
    rotation_keys: List[AnimationKey] = field(default_factory=list)
    scale_keys: List[AnimationKey] = field(default_factory=list)
    raw_position_curve: Optional[Dict[str, Any]] = None
    raw_orientation_curve: Optional[Dict[str, Any]] = None
    raw_scale_shear_curve: Optional[Dict[str, Any]] = None


@dataclass
class Animation:
    """Animation data"""
    name: str = ""
    duration: float = 0.0
    time_step: float = 0.0
    oversampling: float = 1.0
    default_loop_count: int = 0
    flags: int = 0
    tracks: List[AnimationTrack] = field(default_factory=list)
    skeleton_index: int = -1
    track_group_indices: Optional[List[int]] = None
    track_groups: List[Dict[str, Any]] = field(default_factory=list)
    owner_routes: Dict[str, List[str]] = field(default_factory=dict, repr=False)
    explicit_track_groups: bool = False
    source_id: str = ""


@dataclass
class Texture:
    """Texture data in the native ExportDocument schema."""
    name: str = ""
    texture_type: int = 0
    width: int = 0
    height: int = 0
    encoding: int = 1
    sub_format: int = 0
    layout: Optional[Dict[str, Any]] = None
    images: Optional[List[Dict[str, Any]]] = None


@dataclass 
class Model:
    """Model data (mesh + skeleton binding)"""
    name: str = ""
    skeleton_index: int = -1
    mesh_bindings: List[int] = field(default_factory=list)
    initial_placement: Optional[Transform] = None
    source_model_path: Optional[str] = None
    source_model_index: Optional[int] = None


@dataclass
class Gr2Data:
    """Complete GR2 file data"""
    units_per_meter: float = 1.0
    right_vector: Tuple[float, float, float] = (1.0, 0.0, 0.0)
    up_vector: Tuple[float, float, float] = (0.0, 0.0, 1.0)
    back_vector: Tuple[float, float, float] = (0.0, -1.0, 0.0)
    art_tool_name: str = ""
    exporter_name: str = ""
    source_name: str = ""
    textures: List[Texture] = field(default_factory=list)
    materials: List[Material] = field(default_factory=list)
    skeletons: List[Skeleton] = field(default_factory=list)
    meshes: List[MeshData] = field(default_factory=list)
    models: List[Model] = field(default_factory=list)
    track_groups: Optional[List[Dict[str, Any]]] = None
    animations: List[Animation] = field(default_factory=list)
    reflected_metadata: Dict[str, Any] = field(default_factory=dict)
    pointer_size: int = 4
    little_endian: bool = True
    compression: str = "none"
    source_metadata: Optional[Dict[str, Any]] = None


# GR2 Magic bytes
GR2_MAGIC = b'\xB8\x67\xB0\xCA\xF8\x6D\xB1\x0F'
GR2_MAGIC_ALT = b'\xCA\xB0\x67\xB8\x0F\xB1\x6D\xF8'  # Byte-swapped


class Gr2Parser:
    """Parser for GR2 binary files"""
    
    def __init__(self, filepath: str):
        self.filepath = filepath
        self.data: Optional[Gr2Data] = None
        self._file: Optional[BinaryIO] = None
        self._big_endian: bool = False
        self._pointer_size: int = 4
        self._sections: List[Dict] = []
        self._section_data: List[bytes] = []
    
    def parse(self) -> Optional[Gr2Data]:
        """Parse the GR2 file and return structured data"""
        try:
            with open(self.filepath, 'rb') as f:
                self._file = f
                return self._parse_file()
        except Exception as e:
            print(f"BlenderGR2rs: Parse error: {e}")
            import traceback
            traceback.print_exc()
            return None
    
    def _parse_file(self) -> Optional[Gr2Data]:
        """Internal parse implementation"""
        # Read and validate magic
        magic = self._file.read(8)
        
        if magic == GR2_MAGIC:
            self._big_endian = False
        elif magic == GR2_MAGIC_ALT:
            self._big_endian = True
        else:
            print(f"BlenderGR2rs: Invalid GR2 magic: {magic.hex()}")
            return None
        
        # Read header
        header = self._read_header()
        if header is None:
            return None
        
        # Read sections
        if not self._read_sections(header):
            return None
        
        # Parse file info from first section
        self.data = Gr2Data(
            pointer_size=self._pointer_size,
            little_endian=not self._big_endian,
        )
        self._parse_file_info()
        
        return self.data
    
    def _read_header(self) -> Optional[Dict]:
        """Read GR2 file header"""
        fmt = '>IIIIIIII' if self._big_endian else '<IIIIIIII'
        
        # Header size varies by version, read essential fields
        header_data = self._file.read(24)
        if len(header_data) < 24:
            return None
        
        values = struct.unpack(fmt[:7] + 'I', header_data)
        
        header = {
            'header_size': values[0],
            'magic_value': values[1],
            'file_size': values[2],
            'crc32': values[3],
            'section_count': values[4],
            'type_section': values[5],
        }
        
        # Read remaining header based on size
        remaining = header['header_size'] - 32 - 24  # 32 for magic, 24 already read
        if remaining > 0:
            self._file.read(remaining)
        
        return header
    
    def _read_sections(self, header: Dict) -> bool:
        """Read section headers and data"""
        section_count = header.get('section_count', 0)
        if section_count == 0 or section_count > 32:
            # Try to estimate from file
            section_count = 6  # Common default
        
        fmt = '>IIIIII' if self._big_endian else '<IIIIII'
        
        self._sections = []
        
        # Read section descriptors
        for _ in range(section_count):
            section_data = self._file.read(24)  # Minimum section header
            if len(section_data) < 24:
                break
            
            values = struct.unpack(fmt, section_data)
            section = {
                'compression': values[0],
                'data_offset': values[1],
                'compressed_size': values[2],
                'uncompressed_size': values[3],
                'alignment': values[4],
                'first_16bit_offset': values[5],
            }
            self._sections.append(section)
        
        # Read section data
        for section in self._sections:
            self._file.seek(section['data_offset'])
            raw_data = self._file.read(section['compressed_size'])
            
            # Decompress if needed
            if section['compression'] > 0:
                try:
                    decompressed = self._decompress_section(
                        raw_data, 
                        section['compression'],
                        section['uncompressed_size']
                    )
                    self._section_data.append(decompressed)
                except Exception as e:
                    print(f"BlenderGR2rs: Decompression failed: {e}")
                    self._section_data.append(raw_data)
            else:
                self._section_data.append(raw_data)
        
        return len(self._section_data) > 0
    
    def _decompress_section(self, data: bytes, compression: int, expected_size: int) -> bytes:
        """Decompress section data"""
        if compression == 0:
            return data
        elif compression == 1:  # Oodle0
            return self._decompress_oodle0(data, expected_size)
        elif compression == 2:  # Oodle1  
            return self._decompress_oodle1(data, expected_size)
        elif compression == 3:  # Bitknit
            return self._decompress_bitknit(data, expected_size)
        else:
            print(f"BlenderGR2rs: Unknown compression type {compression}")
            return data
    
    def _decompress_oodle0(self, data: bytes, expected_size: int) -> bytes:
        """Decompress Oodle0 (similar to zlib)"""
        try:
            return zlib.decompress(data, -15, expected_size)
        except zlib.error:
            return data
    
    def _decompress_oodle1(self, data: bytes, expected_size: int) -> bytes:
        """Decompress Oodle1 - simplified implementation"""
        # Oodle1 uses a proprietary format
        # For now, return raw data - full implementation requires native library
        return data
    
    def _decompress_bitknit(self, data: bytes, expected_size: int) -> bytes:
        """Decompress Bitknit"""
        # Bitknit is a proprietary format
        return data
    
    def _parse_file_info(self):
        """Parse file info structure from section data"""
        if not self._section_data:
            return
        
        # First section typically contains the type tree and FileInfo
        section0 = self._section_data[0] if len(self._section_data) > 0 else b""
        
        # Try to extract basic information by scanning for patterns
        self._extract_names(section0)
        self._extract_geometry(section0)
    
    def _extract_names(self, data: bytes):
        """Extract string names from section data"""
        # Find null-terminated strings that look like names
        strings = []
        current = b""
        
        for byte in data:
            if byte == 0:
                if len(current) >= 2 and len(current) <= 256:
                    try:
                        s = current.decode('utf-8', errors='ignore')
                        if s.isprintable() and any(c.isalpha() for c in s):
                            strings.append(s)
                    except UnicodeError:
                        pass
                current = b""
            elif 32 <= byte <= 126:  # Printable ASCII
                current += bytes([byte])
            else:
                current = b""
        
        # Categorize strings
        for s in strings:
            lower = s.lower()
            if any(ext in lower for ext in ['.dds', '.tga', '.png', '.jpg', 'texture']):
                if not any(t.name == s for t in self.data.textures):
                    self.data.textures.append(Texture(name=s))
            elif 'material' in lower or 'mat_' in lower:
                if not any(m.name == s for m in self.data.materials):
                    self.data.materials.append(Material(name=s))
    
    def _extract_geometry(self, data: bytes):
        """Try to extract vertex/index data from sections"""
        if len(self._section_data) < 2:
            return
        
        # Vertex data is typically in section 1
        vertex_section = self._section_data[1] if len(self._section_data) > 1 else b""
        
        if len(vertex_section) < 12:
            return
        
        # Try to detect vertex format by scanning for float patterns
        mesh = MeshData(name="Mesh_0")
        
        # Simple heuristic: try to read as floats
        offset = 0
        positions = []
        
        fmt = '>fff' if self._big_endian else '<fff'
        
        while offset + 12 <= len(vertex_section):
            try:
                x, y, z = struct.unpack_from(fmt, vertex_section, offset)
                # Filter out obviously invalid values
                if all(abs(v) < 10000 for v in (x, y, z)):
                    positions.append((x, y, z))
                offset += 12
                # Stop after a reasonable number of vertices
                if len(positions) > 100000:
                    break
            except struct.error:
                break
        
        if positions:
            mesh.positions = positions
            # Generate simple triangle indices
            for i in range(0, len(positions) - 2, 3):
                mesh.indices.extend([i, i + 1, i + 2])
            
            self.data.meshes.append(mesh)


class Gr2Writer:
    """Serialize exporter data through granny_rs' canonical native writer."""

    def __init__(self):
        self.last_error: str = ""

    @staticmethod
    def _transform_payload(transform: Transform) -> Dict[str, Any]:
        return {
            "flags": int(transform.flags),
            "position": list(transform.position),
            "orientation": list(transform.orientation),
            "scale_shear": [list(row) for row in transform.scale_shear],
        }

    def _bone_payload(self, bone: Bone) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "name": bone.name,
            "parent_index": int(bone.parent_index),
            "transform": self._transform_payload(bone.local_transform),
        }
        if bone.inverse_world_transform is not None:
            payload["inverse_world_4x4"] = [
                [float(component) for component in row]
                for row in bone.inverse_world_transform
            ]
        if bone.lod_error is not None:
            payload["lod_error"] = float(bone.lod_error)
        return payload

    @staticmethod
    def _material_payload(material: Material) -> Dict[str, Any]:
        if material.maps is not None or material.texture is not None:
            payload: Dict[str, Any] = {
                "name": material.name,
                "maps": material.maps if material.maps is not None else [],
                "texture": material.texture,
            }
            if material.emit_scalar_overrides:
                payload["diffuse_color"] = [
                    float(value) for value in material.diffuse_color
                ]
                payload["metallic"] = float(material.metallic)
                payload["roughness"] = float(material.roughness)
            return payload
        return {
            "name": material.name,
            "texture_maps": dict(material.texture_maps),
            "diffuse_color": [float(value) for value in material.diffuse_color],
            "metallic": float(material.metallic),
            "roughness": float(material.roughness),
        }

    @staticmethod
    def _texture_payload(texture: Texture) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "name": texture.name,
            "texture_type": int(texture.texture_type),
            "width": int(texture.width),
            "height": int(texture.height),
            "encoding": int(texture.encoding),
            "sub_format": int(texture.sub_format),
        }
        if texture.layout is not None:
            payload["layout"] = dict(texture.layout)
        if texture.images is not None:
            payload["images"] = list(texture.images)
        return payload

    @staticmethod
    def _key_payload(key: AnimationKey) -> Dict[str, Any]:
        return {"time": float(key.time), "value": list(key.value)}

    def _transform_track_payload(
        self,
        track: AnimationTrack,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "name": track.bone_name,
            "flags": int(track.flags),
            "position_keys": [
                self._key_payload(key)
                for key in track.position_keys
            ],
            "rotation_keys": [
                self._key_payload(key)
                for key in track.rotation_keys
            ],
            "scale_keys": [
                self._key_payload(key)
                for key in track.scale_keys
            ],
        }
        for field_name in (
            "raw_position_curve",
            "raw_orientation_curve",
            "raw_scale_shear_curve",
        ):
            value = getattr(track, field_name)
            if value is not None:
                payload[field_name] = value
        return payload

    def _animation_payload(
        self,
        animation: Animation,
        *,
        global_groups: bool,
    ) -> Dict[str, Any]:
        payload: Dict[str, Any] = {
            "name": animation.name,
            "duration": float(animation.duration),
            "time_step": float(animation.time_step),
            "oversampling": float(animation.oversampling),
            "default_loop_count": int(animation.default_loop_count),
            "flags": int(animation.flags),
            "skeleton_index": int(animation.skeleton_index),
        }
        if global_groups:
            payload["track_group_indices"] = list(
                animation.track_group_indices or []
            )
        else:
            payload["track_groups"] = (
                animation.track_groups
                if animation.explicit_track_groups
                else [{
                    "name": animation.name,
                    "transform_tracks": [
                        self._transform_track_payload(track)
                        for track in animation.tracks
                    ],
                }]
            )
        return payload

    def _document(self, filepath: str, data: Gr2Data) -> Dict[str, Any]:
        document = {
            "source_name": data.source_name,
            "art_tool_name": data.art_tool_name or "Blender",
            "exporter_name": data.exporter_name or "BlenderGR2rs",
            "units_per_meter": float(data.units_per_meter),
            "right_vector": list(data.right_vector),
            "up_vector": list(data.up_vector),
            "back_vector": list(data.back_vector),
            "pointer_size": int(data.pointer_size),
            "little_endian": bool(data.little_endian),
            "compression": data.compression,
            "reflected_metadata": dict(data.reflected_metadata),
            "textures": [
                self._texture_payload(texture)
                for texture in data.textures
            ],
            "materials": [
                self._material_payload(material)
                for material in data.materials
            ],
            "skeletons": [
                {
                    "name": skeleton.name,
                    **(
                        {"lod_type": int(skeleton.lod_type)}
                        if skeleton.lod_type is not None
                        else {}
                    ),
                    "bones": [
                        self._bone_payload(bone)
                        for bone in skeleton.bones
                    ],
                }
                for skeleton in data.skeletons
            ],
            "meshes": [
                {
                    "name": mesh.name,
                    "positions": mesh.positions,
                    "normals": mesh.normals,
                    "tangents": mesh.tangents,
                    "binormals": mesh.binormals,
                    "uvs": mesh.uvs,
                    "color_layers": mesh.color_layers,
                    "color_layer_semantics": mesh.color_layer_semantics,
                    "removed_color_components": mesh.removed_color_components,
                    "uv_layers": mesh.uv_layers,
                    "indices": mesh.indices,
                    "bone_indices": mesh.bone_indices,
                    "bone_weights": mesh.bone_weights,
                    "bone_bindings": mesh.bone_bindings,
                    "bone_binding_names": mesh.bone_binding_names,
                    "bone_binding_bounds": mesh.bone_binding_bounds,
                    "material_indices": mesh.material_indices,
                    "material_slot_indices": mesh.material_slot_indices,
                    "material_bindings": mesh.material_bindings,
                    "skeleton_index": int(mesh.skeleton_index),
                    "source_vertex_data_path": mesh.source_vertex_data_path,
                    "source_vertex_indices": mesh.source_vertex_indices,
                    "source_vertex_data_mesh_index": mesh.source_vertex_data_mesh_index,
                    "source_vertex_data_sha256": mesh.source_vertex_data_sha256,
                }
                for mesh in data.meshes
            ],
            "models": [
                {
                    "name": model.name,
                    "skeleton_index": (
                        int(model.skeleton_index)
                        if int(model.skeleton_index) >= 0
                        else None
                    ),
                    "mesh_indices": [int(index) for index in model.mesh_bindings],
                    "source_model_path": model.source_model_path,
                    "source_model_index": model.source_model_index,
                    "initial_placement": (
                        self._transform_payload(model.initial_placement)
                        if model.initial_placement is not None
                        else None
                    ),
                }
                for model in data.models
            ],
            "animations": [
                self._animation_payload(
                    animation,
                    global_groups=data.track_groups is not None,
                )
                for animation in data.animations
            ],
        }
        if data.source_metadata is not None:
            document["source_metadata"] = data.source_metadata
        if data.track_groups is not None:
            document["track_groups"] = data.track_groups
        return document

    def write(self, filepath: str, data: Gr2Data) -> bool:
        """Write a standards-compliant GR2 file using the native serializer."""
        from . import gr2_native

        ok, message = gr2_native.export_gr2_document(
            filepath,
            self._document(filepath, data),
        )
        self.last_error = "" if ok else message
        if not ok:
            print(f"BlenderGR2rs: Write error: {message}")
        return ok
