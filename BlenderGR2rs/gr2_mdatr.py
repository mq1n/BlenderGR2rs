"""Strict MDATR binary model, parser, serializer, and coordinates.

The format contract is the one consumed by ``eterGameLib/AttributeData.cpp``:
a 14-byte ``AttributeData`` header, little-endian counts, variable-size collision
records, then named height vertex streams.  Parsed records retain their exact
source bytes.  An untouched record therefore serializes byte-for-byte, while a
new or replaced record uses the canonical encoding implemented here.

Sibling GR2/MDATR pairs use the same X/Y/Z basis (Z is height).  The
coordinate helpers consequently apply only the add-on's default GR2 unit scale.
MDATR quaternions are stored as ``(x, y, z, w)``; Blender exposes them as
``(w, x, y, z)``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import IntEnum
import math
import os
from pathlib import Path
import struct
from typing import Iterable, Sequence


__all__ = [
    "BinaryReader",
    "CollisionRecord",
    "CollisionType",
    "DEFAULT_IMPORT_SCALE",
    "FLOAT32_MAX",
    "HeightRecord",
    "MAX_COLLISION_COUNT",
    "MAX_HEIGHT_COUNT",
    "MAX_HEIGHT_VERTEX_COUNT",
    "MDATR_HEADER",
    "MdatrDocument",
    "MdatrFormatError",
    "MdatrLimitError",
    "NAME_FIELD_SIZE",
    "QUATERNION_TOLERANCE",
    "blender_to_game_position",
    "blender_to_game_quaternion",
    "blender_to_game_vector",
    "collision_dimension_count",
    "game_to_blender_position",
    "game_to_blender_quaternion",
    "game_to_blender_vector",
    "parse_mdatr",
    "read_mdatr",
    "serialize_mdatr",
    "write_mdatr",
]


MDATR_HEADER = b"AttributeData\0"
NAME_FIELD_SIZE = 32
MAX_COLLISION_COUNT = 1 << 20
MAX_HEIGHT_COUNT = 1 << 20
MAX_HEIGHT_VERTEX_COUNT = 1 << 20
FLOAT32_MAX = struct.unpack("<f", bytes.fromhex("ffff7f7f"))[0]
QUATERNION_TOLERANCE = 1.0e-4
DEFAULT_IMPORT_SCALE = 0.1

_MIN_COLLISION_RECORD_SIZE = 4 + NAME_FIELD_SIZE + 12 + 4 + 16
_MIN_HEIGHT_RECORD_SIZE = NAME_FIELD_SIZE + 4


class MdatrFormatError(ValueError):
    """Raised when bytes do not form a supported, valid MDATR document."""


class MdatrLimitError(MdatrFormatError):
    """Raised when a declared MDATR count exceeds the client safety limits."""


class CollisionType(IntEnum):
    """On-disk ``ECollisionType`` values from the game client."""

    PLANE = 0
    BOX = 1
    SPHERE = 2
    CYLINDER = 3
    AABB = 4
    OBB = 5


_DIMENSION_COUNTS = {
    CollisionType.PLANE: 2,
    CollisionType.BOX: 3,
    CollisionType.SPHERE: 1,
    CollisionType.CYLINDER: 2,
    CollisionType.AABB: 3,
    CollisionType.OBB: 3,
}


def collision_dimension_count(collision_type: CollisionType | int) -> int:
    """Return the number of serialized dimensions for ``collision_type``."""

    try:
        normalized_type = CollisionType(collision_type)
    except (TypeError, ValueError) as exc:
        raise ValueError(f"unsupported MDATR collision type: {collision_type!r}") from exc
    return _DIMENSION_COUNTS[normalized_type]


class BinaryReader:
    """Bounds-checked little-endian reader with byte-offset diagnostics."""

    __slots__ = ("_data", "_offset")

    def __init__(self, data: bytes | bytearray | memoryview) -> None:
        try:
            view = memoryview(data)
        except TypeError as exc:
            raise TypeError("MDATR input must be a bytes-like object") from exc
        try:
            self._data = view.cast("B")
        except TypeError as exc:
            raise TypeError("MDATR input must be a contiguous byte buffer") from exc
        self._offset = 0

    @property
    def offset(self) -> int:
        return self._offset

    @property
    def remaining(self) -> int:
        return len(self._data) - self._offset

    @property
    def size(self) -> int:
        return len(self._data)

    def _require(self, size: int, context: str) -> int:
        if isinstance(size, bool) or not isinstance(size, int):
            raise TypeError("read size must be an integer")
        if size < 0:
            raise ValueError("read size must not be negative")
        end = self._offset + size
        if end > len(self._data):
            raise MdatrFormatError(
                f"{context}: need {size} bytes at offset {self._offset}, "
                f"only {self.remaining} remain"
            )
        return end

    def require(self, size: int, context: str) -> None:
        """Verify that ``size`` bytes remain without advancing the reader."""

        self._require(size, context)

    def read_exact(self, size: int, context: str = "data") -> bytes:
        end = self._require(size, context)
        result = self._data[self._offset : end].tobytes()
        self._offset = end
        return result

    def read_u32(self, context: str = "u32") -> int:
        end = self._require(4, context)
        result = struct.unpack_from("<I", self._data, self._offset)[0]
        self._offset = end
        return result

    def read_f32_tuple(self, count: int, context: str) -> tuple[float, ...]:
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("float count must be an integer")
        if count < 0:
            raise ValueError("float count must not be negative")
        byte_count = count * 4
        end = self._require(byte_count, context)
        if count:
            result = struct.unpack_from(f"<{count}f", self._data, self._offset)
        else:
            result = ()
        self._offset = end
        return result

    def read_vec3_tuple(
        self, count: int, context: str
    ) -> tuple[tuple[float, float, float], ...]:
        if isinstance(count, bool) or not isinstance(count, int):
            raise TypeError("vertex count must be an integer")
        if count < 0:
            raise ValueError("vertex count must not be negative")
        byte_count = count * 12
        end = self._require(byte_count, context)
        data = self._data[self._offset : end]
        result = tuple(struct.iter_unpack("<3f", data))
        self._offset = end
        return result

    def bytes_between(self, start: int, end: int, context: str = "slice") -> bytes:
        if not isinstance(start, int) or not isinstance(end, int):
            raise TypeError("slice bounds must be integers")
        if start < 0 or end < start or end > len(self._data):
            raise ValueError(
                f"invalid {context} bounds {start}:{end} for {len(self._data)} bytes"
            )
        return self._data[start:end].tobytes()

    def read_remaining(self) -> bytes:
        return self.read_exact(self.remaining, "trailing bytes")


def _validated_name_bytes(name: str, context: str) -> bytes:
    if not isinstance(name, str):
        raise TypeError(f"{context} must be a string")
    if "\0" in name:
        raise ValueError(f"{context} must not contain NUL characters")
    encoded = name.encode("utf-8", errors="strict")
    if len(encoded) > NAME_FIELD_SIZE:
        raise ValueError(
            f"{context} encodes to {len(encoded)} bytes; maximum is {NAME_FIELD_SIZE}"
        )
    return encoded


def _canonical_name_field(name: str, context: str) -> bytes:
    return _validated_name_bytes(name, context).ljust(NAME_FIELD_SIZE, b"\0")


def _decode_name_field(raw: bytes, context: str) -> str:
    if len(raw) != NAME_FIELD_SIZE:
        raise MdatrFormatError(
            f"{context}: expected {NAME_FIELD_SIZE} name bytes, got {len(raw)}"
        )
    terminator = raw.find(b"\0")
    encoded = raw if terminator < 0 else raw[:terminator]
    try:
        return encoded.decode("utf-8", errors="strict")
    except UnicodeDecodeError as exc:
        raise MdatrFormatError(
            f"{context}: name prefix is not valid UTF-8 at byte {exc.start}"
        ) from exc


def _float_tuple(
    values: Iterable[float], expected_count: int, context: str
) -> tuple[float, ...]:
    try:
        items = tuple(values)
    except TypeError as exc:
        raise TypeError(f"{context} must be an iterable of numbers") from exc
    if len(items) != expected_count:
        raise ValueError(
            f"{context} must contain {expected_count} values, got {len(items)}"
        )

    normalized = []
    for index, value in enumerate(items):
        try:
            number = float(value)
        except (TypeError, ValueError, OverflowError) as exc:
            raise TypeError(f"{context}[{index}] must be a real number") from exc
        if not math.isfinite(number):
            raise ValueError(f"{context}[{index}] must be finite")
        if abs(number) > FLOAT32_MAX:
            raise ValueError(f"{context}[{index}] is outside the finite f32 range")
        normalized.append(number)
    return tuple(normalized)


def _validated_quaternion(
    values: Iterable[float], context: str
) -> tuple[float, float, float, float]:
    quaternion = _float_tuple(values, 4, context)
    norm = math.sqrt(math.fsum(component * component for component in quaternion))
    if abs(norm - 1.0) > QUATERNION_TOLERANCE:
        raise ValueError(
            f"{context} must be normalized; length is {norm:.9g}"
        )
    return quaternion  # type: ignore[return-value]


def _canonical_quaternion(
    quaternion: Sequence[float],
) -> tuple[float, float, float, float]:
    norm = math.sqrt(math.fsum(component * component for component in quaternion))
    return tuple(component / norm for component in quaternion)  # type: ignore[return-value]


def _collision_state(record: CollisionRecord) -> tuple[object, ...]:
    return (
        record.type,
        record.name,
        record.position,
        record.dimensions,
        record.rotation,
    )


@dataclass(frozen=True, slots=True)
class CollisionRecord:
    """One immutable MDATR collision primitive.

    ``rotation`` uses the file/game component order ``(x, y, z, w)``.
    ``dimensions`` has exactly :func:`collision_dimension_count` entries.
    """

    type: CollisionType
    name: str
    position: tuple[float, float, float]
    dimensions: tuple[float, ...]
    rotation: tuple[float, float, float, float]
    _source_bytes: bytes | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )
    _source_name_bytes: bytes | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )
    _source_state: tuple[object, ...] | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )

    def __post_init__(self) -> None:
        try:
            collision_type = CollisionType(self.type)
        except (TypeError, ValueError) as exc:
            raise ValueError(f"unsupported MDATR collision type: {self.type!r}") from exc
        object.__setattr__(self, "type", collision_type)
        _validated_name_bytes(self.name, "collision name")

        position = _float_tuple(self.position, 3, "collision position")
        dimension_count = collision_dimension_count(collision_type)
        dimensions = _float_tuple(
            self.dimensions, dimension_count, "collision dimensions"
        )
        rotation = _validated_quaternion(self.rotation, "collision rotation")
        object.__setattr__(self, "position", position)
        object.__setattr__(self, "dimensions", dimensions)
        object.__setattr__(self, "rotation", rotation)

    @property
    def name_bytes(self) -> bytes:
        """Return the exact parsed 32-byte field, or a canonical new field."""

        if (
            self._source_name_bytes is not None
            and self._source_state == _collision_state(self)
        ):
            return self._source_name_bytes
        return _canonical_name_field(self.name, "collision name")

    def _serialize(self) -> bytes:
        if self._source_bytes is not None and self._source_state == _collision_state(self):
            return self._source_bytes
        rotation = _canonical_quaternion(self.rotation)
        return b"".join(
            (
                struct.pack("<I", int(self.type)),
                _canonical_name_field(self.name, "collision name"),
                struct.pack("<3f", *self.position),
                struct.pack(f"<{len(self.dimensions)}f", *self.dimensions),
                struct.pack("<4f", *rotation),
            )
        )


def _height_state(record: HeightRecord) -> tuple[object, ...]:
    return (record.name, record.vertices)


@dataclass(frozen=True, slots=True)
class HeightRecord:
    """One immutable named stream of height triangle vertices."""

    name: str
    vertices: tuple[tuple[float, float, float], ...]
    _source_bytes: bytes | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )
    _source_name_bytes: bytes | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )
    _source_state: tuple[object, ...] | None = field(
        default=None, init=False, repr=False, compare=False, hash=False
    )

    def __post_init__(self) -> None:
        _validated_name_bytes(self.name, "height name")
        try:
            source_vertices = tuple(self.vertices)
        except TypeError as exc:
            raise TypeError("height vertices must be an iterable of vec3 values") from exc
        if len(source_vertices) > MAX_HEIGHT_VERTEX_COUNT:
            raise MdatrLimitError(
                f"height vertex count {len(source_vertices)} exceeds "
                f"limit {MAX_HEIGHT_VERTEX_COUNT}"
            )
        if len(source_vertices) % 3:
            raise ValueError(
                f"height vertex count {len(source_vertices)} must be divisible by 3"
            )
        vertices = tuple(
            _float_tuple(vertex, 3, f"height vertex {index}")
            for index, vertex in enumerate(source_vertices)
        )
        object.__setattr__(self, "vertices", vertices)

    @property
    def name_bytes(self) -> bytes:
        """Return the exact parsed 32-byte field, or a canonical new field."""

        if self._source_name_bytes is not None and self._source_state == _height_state(self):
            return self._source_name_bytes
        return _canonical_name_field(self.name, "height name")

    def _serialize(self) -> bytes:
        if len(self.vertices) % 3:
            raise ValueError(
                f"height vertex count {len(self.vertices)} must be divisible by 3"
            )
        if self._source_bytes is not None and self._source_state == _height_state(self):
            return self._source_bytes
        flattened = tuple(
            component for vertex in self.vertices for component in vertex
        )
        vertex_bytes = (
            struct.pack(f"<{len(flattened)}f", *flattened) if flattened else b""
        )
        return b"".join(
            (
                _canonical_name_field(self.name, "height name"),
                struct.pack("<I", len(self.vertices)),
                vertex_bytes,
            )
        )


@dataclass(frozen=True, slots=True)
class MdatrDocument:
    """Immutable MDATR collisions, height records, and preserved trailing data."""

    collisions: tuple[CollisionRecord, ...] = ()
    heights: tuple[HeightRecord, ...] = ()
    trailing_bytes: bytes = b""

    def __post_init__(self) -> None:
        try:
            collisions = tuple(self.collisions)
            heights = tuple(self.heights)
        except TypeError as exc:
            raise TypeError("MDATR records must be iterable") from exc
        if len(collisions) > MAX_COLLISION_COUNT:
            raise MdatrLimitError(
                f"collision count {len(collisions)} exceeds limit {MAX_COLLISION_COUNT}"
            )
        if len(heights) > MAX_HEIGHT_COUNT:
            raise MdatrLimitError(
                f"height count {len(heights)} exceeds limit {MAX_HEIGHT_COUNT}"
            )
        for index, record in enumerate(collisions):
            if not isinstance(record, CollisionRecord):
                raise TypeError(f"collisions[{index}] must be a CollisionRecord")
        for index, record in enumerate(heights):
            if not isinstance(record, HeightRecord):
                raise TypeError(f"heights[{index}] must be a HeightRecord")
        try:
            trailing_view = memoryview(self.trailing_bytes)
            trailing_bytes = trailing_view.cast("B").tobytes()
        except (TypeError, ValueError) as exc:
            raise TypeError("trailing_bytes must be a contiguous bytes-like buffer") from exc
        object.__setattr__(self, "collisions", collisions)
        object.__setattr__(self, "heights", heights)
        object.__setattr__(self, "trailing_bytes", trailing_bytes)

    @property
    def trailing_byte_count(self) -> int:
        return len(self.trailing_bytes)

    @property
    def diagnostics(self) -> tuple[str, ...]:
        if not self.trailing_bytes:
            return ()
        return (
            f"document contains {len(self.trailing_bytes)} trailing bytes "
            "ignored by the game client",
        )

    @classmethod
    def from_bytes(
        cls,
        data: bytes | bytearray | memoryview,
        *,
        allow_trailing_bytes: bool = True,
    ) -> MdatrDocument:
        return parse_mdatr(data, allow_trailing_bytes=allow_trailing_bytes)

    @classmethod
    def from_file(
        cls,
        path: str | os.PathLike[str],
        *,
        allow_trailing_bytes: bool = True,
    ) -> MdatrDocument:
        return read_mdatr(path, allow_trailing_bytes=allow_trailing_bytes)

    def to_bytes(self) -> bytes:
        return serialize_mdatr(self)

    def to_file(self, path: str | os.PathLike[str]) -> None:
        write_mdatr(path, self)


def _validate_count(count: int, limit: int, context: str) -> None:
    if count > limit:
        raise MdatrLimitError(f"{context} {count} exceeds limit {limit}")


def parse_mdatr(
    data: bytes | bytearray | memoryview,
    *,
    allow_trailing_bytes: bool = True,
) -> MdatrDocument:
    """Parse MDATR bytes, preserving exact bytes for every untouched record.

    The authoritative client ignores bytes after the declared records.  They are
    preserved and reported through :attr:`MdatrDocument.diagnostics` by default;
    pass ``allow_trailing_bytes=False`` when a canonical-only input is required.
    """

    if not isinstance(allow_trailing_bytes, bool):
        raise TypeError("allow_trailing_bytes must be a bool")
    reader = BinaryReader(data)
    header = reader.read_exact(len(MDATR_HEADER), "MDATR header")
    if header != MDATR_HEADER:
        raise MdatrFormatError(
            f"invalid MDATR header {header!r}; expected {MDATR_HEADER!r}"
        )

    collision_count = reader.read_u32("collision count")
    height_count = reader.read_u32("height count")
    _validate_count(collision_count, MAX_COLLISION_COUNT, "collision count")
    _validate_count(height_count, MAX_HEIGHT_COUNT, "height count")

    minimum_record_bytes = (
        collision_count * _MIN_COLLISION_RECORD_SIZE
        + height_count * _MIN_HEIGHT_RECORD_SIZE
    )
    reader.require(
        minimum_record_bytes,
        f"declared {collision_count} collision and {height_count} height records",
    )

    collisions = []
    for index in range(collision_count):
        start = reader.offset
        type_offset = reader.offset
        type_value = reader.read_u32(f"collision {index} type")
        try:
            collision_type = CollisionType(type_value)
        except ValueError as exc:
            raise MdatrFormatError(
                f"collision {index} type at offset {type_offset}: "
                f"unsupported value {type_value}"
            ) from exc

        raw_name = reader.read_exact(NAME_FIELD_SIZE, f"collision {index} name")
        name = _decode_name_field(raw_name, f"collision {index} name")
        position = reader.read_f32_tuple(3, f"collision {index} position")
        dimensions = reader.read_f32_tuple(
            collision_dimension_count(collision_type),
            f"collision {index} dimensions",
        )
        rotation = reader.read_f32_tuple(4, f"collision {index} rotation")
        try:
            record = CollisionRecord(
                type=collision_type,
                name=name,
                position=position,  # type: ignore[arg-type]
                dimensions=dimensions,
                rotation=rotation,  # type: ignore[arg-type]
            )
        except (TypeError, ValueError) as exc:
            raise MdatrFormatError(f"collision {index}: {exc}") from exc
        source_bytes = reader.bytes_between(start, reader.offset, f"collision {index}")
        object.__setattr__(record, "_source_bytes", source_bytes)
        object.__setattr__(record, "_source_name_bytes", raw_name)
        object.__setattr__(record, "_source_state", _collision_state(record))
        collisions.append(record)

    heights = []
    for index in range(height_count):
        start = reader.offset
        raw_name = reader.read_exact(NAME_FIELD_SIZE, f"height {index} name")
        name = _decode_name_field(raw_name, f"height {index} name")
        vertex_count = reader.read_u32(f"height {index} vertex count")
        _validate_count(
            vertex_count,
            MAX_HEIGHT_VERTEX_COUNT,
            f"height {index} vertex count",
        )
        if vertex_count % 3:
            raise MdatrFormatError(
                f"height {index} vertex count {vertex_count} must be divisible by 3"
            )
        vertices = reader.read_vec3_tuple(
            vertex_count, f"height {index} vertices"
        )
        try:
            record = HeightRecord(name=name, vertices=vertices)
        except (TypeError, ValueError) as exc:
            raise MdatrFormatError(f"height {index}: {exc}") from exc
        source_bytes = reader.bytes_between(start, reader.offset, f"height {index}")
        object.__setattr__(record, "_source_bytes", source_bytes)
        object.__setattr__(record, "_source_name_bytes", raw_name)
        object.__setattr__(record, "_source_state", _height_state(record))
        heights.append(record)

    if reader.remaining and not allow_trailing_bytes:
        raise MdatrFormatError(
            f"{reader.remaining} trailing bytes at offset {reader.offset}"
        )
    trailing_bytes = reader.read_remaining()
    return MdatrDocument(
        collisions=tuple(collisions),
        heights=tuple(heights),
        trailing_bytes=trailing_bytes,
    )


def serialize_mdatr(document: MdatrDocument) -> bytes:
    """Serialize a document, canonicalizing only new or replaced records."""

    if not isinstance(document, MdatrDocument):
        raise TypeError("document must be an MdatrDocument")
    parts = [
        MDATR_HEADER,
        struct.pack("<II", len(document.collisions), len(document.heights)),
    ]
    parts.extend(record._serialize() for record in document.collisions)
    parts.extend(record._serialize() for record in document.heights)
    parts.append(document.trailing_bytes)
    return b"".join(parts)


def read_mdatr(
    path: str | os.PathLike[str],
    *,
    allow_trailing_bytes: bool = True,
) -> MdatrDocument:
    """Read and parse one MDATR file."""

    return parse_mdatr(
        Path(path).read_bytes(), allow_trailing_bytes=allow_trailing_bytes
    )


def write_mdatr(path: str | os.PathLike[str], document: MdatrDocument) -> None:
    """Serialize ``document`` to ``path`` without modifying other files."""

    Path(path).write_bytes(serialize_mdatr(document))


def _coordinate_scale(scale: float) -> float:
    try:
        normalized = float(scale)
    except (TypeError, ValueError, OverflowError) as exc:
        raise TypeError("coordinate scale must be a real number") from exc
    if not math.isfinite(normalized) or normalized <= 0.0:
        raise ValueError("coordinate scale must be finite and greater than zero")
    return normalized


def _scaled_vec3(
    value: Iterable[float], scale: float, context: str
) -> tuple[float, float, float]:
    vector = _float_tuple(value, 3, context)
    normalized_scale = _coordinate_scale(scale)
    result = tuple(component * normalized_scale for component in vector)
    if not all(math.isfinite(component) for component in result):
        raise ValueError(f"{context} conversion produced a non-finite value")
    return result  # type: ignore[return-value]


def game_to_blender_position(
    value: Iterable[float], *, scale: float = DEFAULT_IMPORT_SCALE
) -> tuple[float, float, float]:
    """Convert a game-space position to Blender space (same axes, scaled)."""

    return _scaled_vec3(value, scale, "game position")


def blender_to_game_position(
    value: Iterable[float], *, scale: float = DEFAULT_IMPORT_SCALE
) -> tuple[float, float, float]:
    """Convert a Blender-space position back to game space."""

    normalized_scale = _coordinate_scale(scale)
    return _scaled_vec3(value, 1.0 / normalized_scale, "Blender position")


def game_to_blender_vector(
    value: Iterable[float], *, scale: float = DEFAULT_IMPORT_SCALE
) -> tuple[float, float, float]:
    """Convert a game-space displacement or dimensions vector to Blender."""

    return _scaled_vec3(value, scale, "game vector")


def blender_to_game_vector(
    value: Iterable[float], *, scale: float = DEFAULT_IMPORT_SCALE
) -> tuple[float, float, float]:
    """Convert a Blender displacement or dimensions vector back to game space."""

    normalized_scale = _coordinate_scale(scale)
    return _scaled_vec3(value, 1.0 / normalized_scale, "Blender vector")


def game_to_blender_quaternion(
    value: Iterable[float],
) -> tuple[float, float, float, float]:
    """Reorder a normalized game quaternion from ``xyzw`` to Blender ``wxyz``."""

    x, y, z, w = _validated_quaternion(value, "game quaternion")
    return (w, x, y, z)


def blender_to_game_quaternion(
    value: Iterable[float],
) -> tuple[float, float, float, float]:
    """Reorder a normalized Blender quaternion from ``wxyz`` to game ``xyzw``."""

    w, x, y, z = _validated_quaternion(value, "Blender quaternion")
    return (x, y, z, w)
