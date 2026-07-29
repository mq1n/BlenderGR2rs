from __future__ import annotations

import dataclasses
import hashlib
import importlib.util
import math
import os
from pathlib import Path
import struct
import sys
import tempfile
import unittest
from unittest import mock


ADDON_DIRECTORY = Path(__file__).resolve().parents[1] / "BlenderGR2rs"
MODULE_PATH = ADDON_DIRECTORY / "gr2_mdatr.py"
SPEC = importlib.util.spec_from_file_location("gr2_mdatr_test_target", MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError(f"Cannot load {MODULE_PATH}")
mdatr = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = mdatr
SPEC.loader.exec_module(mdatr)


HEADER = b"AttributeData\0"
DIMENSION_COUNTS = {
    mdatr.CollisionType.PLANE: 2,
    mdatr.CollisionType.BOX: 3,
    mdatr.CollisionType.SPHERE: 1,
    mdatr.CollisionType.CYLINDER: 2,
    mdatr.CollisionType.AABB: 3,
    mdatr.CollisionType.OBB: 3,
}


def _name_field(name: str) -> bytes:
    encoded = name.encode("utf-8")
    if len(encoded) > 32:
        raise ValueError("test name is too long")
    return encoded.ljust(32, b"\0")


def _collision_bytes(
    collision_type: mdatr.CollisionType,
    name_bytes: bytes,
    position: tuple[float, float, float],
    dimensions: tuple[float, ...],
    rotation: tuple[float, float, float, float],
) -> bytes:
    return b"".join(
        (
            struct.pack("<I", int(collision_type)),
            name_bytes,
            struct.pack("<3f", *position),
            struct.pack(f"<{len(dimensions)}f", *dimensions),
            struct.pack("<4f", *rotation),
        )
    )


def _height_bytes(
    name_bytes: bytes,
    vertices: tuple[tuple[float, float, float], ...],
) -> bytes:
    flattened = tuple(component for vertex in vertices for component in vertex)
    return b"".join(
        (
            name_bytes,
            struct.pack("<I", len(vertices)),
            struct.pack(f"<{len(flattened)}f", *flattened),
        )
    )


def _document_bytes(
    collisions: tuple[bytes, ...] = (),
    heights: tuple[bytes, ...] = (),
    trailing: bytes = b"",
) -> bytes:
    return b"".join(
        (
            HEADER,
            struct.pack("<II", len(collisions), len(heights)),
            *collisions,
            *heights,
            trailing,
        )
    )


class TestCollisionTypes(unittest.TestCase):
    def test_enum_values_match_the_client_format(self) -> None:
        self.assertEqual(
            [int(item) for item in mdatr.CollisionType],
            [0, 1, 2, 3, 4, 5],
        )

    def test_dimension_count_covers_all_six_types(self) -> None:
        for collision_type, expected in DIMENSION_COUNTS.items():
            with self.subTest(collision_type=collision_type):
                self.assertEqual(
                    mdatr.collision_dimension_count(collision_type), expected
                )

        with self.assertRaises(ValueError):
            mdatr.collision_dimension_count(99)


class TestSyntheticRoundTrips(unittest.TestCase):
    def test_parser_and_canonical_writer_cover_every_collision_type(self) -> None:
        raw_collisions = []
        expected = []
        for index, (collision_type, dimension_count) in enumerate(
            DIMENSION_COUNTS.items()
        ):
            position = (float(index), float(index + 1), float(index + 2))
            dimensions = tuple(float(index + 10 + i) for i in range(dimension_count))
            rotation = (0.0, 0.0, 0.0, 1.0)
            name = f"Collision{index}"
            raw_collisions.append(
                _collision_bytes(
                    collision_type,
                    _name_field(name),
                    position,
                    dimensions,
                    rotation,
                )
            )
            expected.append(
                (collision_type, name, position, dimensions, rotation)
            )

        vertices = (
            (-1.0, -2.0, -3.0),
            (1.0, 2.0, 3.0),
            (4.0, 5.0, 6.0),
        )
        raw = _document_bytes(
            tuple(raw_collisions),
            (_height_bytes(_name_field("Height00"), vertices),),
        )

        document = mdatr.parse_mdatr(raw)
        self.assertEqual(len(document.collisions), 6)
        for record, expected_record in zip(document.collisions, expected):
            self.assertEqual(
                (
                    record.type,
                    record.name,
                    record.position,
                    record.dimensions,
                    record.rotation,
                ),
                expected_record,
            )
        self.assertEqual(document.heights[0].name, "Height00")
        self.assertEqual(document.heights[0].vertices, vertices)
        self.assertEqual(document.to_bytes(), raw)

        rebuilt = mdatr.MdatrDocument(
            collisions=tuple(
                mdatr.CollisionRecord(
                    type=record.type,
                    name=record.name,
                    position=record.position,
                    dimensions=record.dimensions,
                    rotation=record.rotation,
                )
                for record in document.collisions
            ),
            heights=(
                mdatr.HeightRecord(name="Height00", vertices=vertices),
            ),
        )
        self.assertEqual(mdatr.serialize_mdatr(rebuilt), raw)

    def test_untouched_raw_name_and_float_bits_are_preserved_per_record(self) -> None:
        dirty_name = b"Odd\0" + (b"\xa5" * 28)
        almost_unit = struct.unpack("<f", bytes.fromhex("ffff7f3f"))[0]
        first = _collision_bytes(
            mdatr.CollisionType.PLANE,
            dirty_name,
            (1.0, 2.0, 3.0),
            (4.0, 5.0),
            (0.0, 0.0, 0.0, almost_unit),
        )
        second_name = b"Keep\0" + (b"\x5a" * 27)
        second = _collision_bytes(
            mdatr.CollisionType.SPHERE,
            second_name,
            (6.0, 7.0, 8.0),
            (9.0,),
            (-0.0, 0.0, 0.0, 1.0),
        )
        raw = _document_bytes((first, second))

        document = mdatr.MdatrDocument.from_bytes(raw)
        self.assertEqual(document.collisions[0].name, "Odd")
        self.assertEqual(document.collisions[0].name_bytes, dirty_name)
        self.assertEqual(document.collisions[1].name_bytes, second_name)
        self.assertEqual(document.to_bytes(), raw)

        edited_first = dataclasses.replace(
            document.collisions[0], position=(10.0, 20.0, 30.0)
        )
        edited = dataclasses.replace(
            document,
            collisions=(edited_first, document.collisions[1]),
        )
        output = edited.to_bytes()
        expected_first = _collision_bytes(
            mdatr.CollisionType.PLANE,
            _name_field("Odd"),
            (10.0, 20.0, 30.0),
            (4.0, 5.0),
            (0.0, 0.0, 0.0, 1.0),
        )
        self.assertEqual(output, _document_bytes((expected_first, second)))
        self.assertEqual(mdatr.parse_mdatr(output).to_bytes(), output)

    def test_height_name_padding_and_vertex_order_are_preserved(self) -> None:
        raw_name = b"Height\0" + (b"\xcc" * 25)
        vertices = (
            (3.0, 2.0, 1.0),
            (-1.0, -2.0, -3.0),
            (0.0, -0.0, 9.0),
        )
        raw_height = _height_bytes(raw_name, vertices)
        raw = _document_bytes(heights=(raw_height,))

        record = mdatr.parse_mdatr(raw).heights[0]
        self.assertEqual(record.name, "Height")
        self.assertEqual(record.name_bytes, raw_name)
        self.assertEqual(record.vertices, vertices)
        self.assertEqual(mdatr.parse_mdatr(raw).to_bytes(), raw)

    def test_file_helpers_round_trip_without_importing_blender(self) -> None:
        document = mdatr.MdatrDocument(
            collisions=(
                mdatr.CollisionRecord(
                    type=mdatr.CollisionType.SPHERE,
                    name="Sphere",
                    position=(1.0, 2.0, 3.0),
                    dimensions=(4.0,),
                    rotation=(0.0, 0.0, 0.0, 1.0),
                ),
            )
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "sample.mdatr"
            mdatr.write_mdatr(path, document)
            self.assertEqual(mdatr.read_mdatr(path), document)

            second_path = Path(directory) / "second.mdatr"
            document.to_file(second_path)
            self.assertEqual(
                mdatr.MdatrDocument.from_file(second_path).to_bytes(),
                document.to_bytes(),
            )


class TestImmutabilityAndValidation(unittest.TestCase):
    def test_models_are_frozen_and_normalize_input_containers_to_tuples(self) -> None:
        position = [1.0, 2.0, 3.0]
        dimensions = [4.0]
        rotation = [0.0, 0.0, 0.0, 1.0]
        record = mdatr.CollisionRecord(
            type=mdatr.CollisionType.SPHERE,
            name="Sphere",
            position=position,
            dimensions=dimensions,
            rotation=rotation,
        )
        height = mdatr.HeightRecord(
            name="Height",
            vertices=[
                [1.0, 2.0, 3.0],
                [4.0, 5.0, 6.0],
                [7.0, 8.0, 9.0],
            ],
        )
        document = mdatr.MdatrDocument(collisions=[record], heights=[height])

        position[0] = 99.0
        dimensions[0] = 99.0
        rotation[3] = 0.0
        self.assertEqual(record.position, (1.0, 2.0, 3.0))
        self.assertEqual(record.dimensions, (4.0,))
        self.assertEqual(record.rotation, (0.0, 0.0, 0.0, 1.0))
        self.assertEqual(
            height.vertices,
            (
                (1.0, 2.0, 3.0),
                (4.0, 5.0, 6.0),
                (7.0, 8.0, 9.0),
            ),
        )
        self.assertIsInstance(document.collisions, tuple)
        self.assertIsInstance(document.heights, tuple)

        with self.assertRaises(dataclasses.FrozenInstanceError):
            record.name = "Changed"
        with self.assertRaises(dataclasses.FrozenInstanceError):
            height.vertices = ()
        with self.assertRaises(dataclasses.FrozenInstanceError):
            document.collisions = ()

    def test_height_records_and_serialization_require_complete_triangles(self) -> None:
        for vertex_count in (1, 2, 4):
            vertices = tuple((float(index), 0.0, 0.0) for index in range(vertex_count))
            with self.subTest(vertex_count=vertex_count), self.assertRaisesRegex(
                ValueError, "divisible by 3"
            ):
                mdatr.HeightRecord(name="Height", vertices=vertices)

        record = mdatr.HeightRecord(
            name="Height",
            vertices=((0.0, 0.0, 0.0),) * 3,
        )
        object.__setattr__(record, "vertices", ((0.0, 0.0, 0.0),))
        with self.assertRaisesRegex(ValueError, "divisible by 3"):
            mdatr.serialize_mdatr(mdatr.MdatrDocument(heights=(record,)))

    def test_document_requires_a_bytes_like_trailing_buffer(self) -> None:
        for invalid in (3, "trailer", [1, 2, 3]):
            with self.subTest(invalid=invalid), self.assertRaises(TypeError):
                mdatr.MdatrDocument(trailing_bytes=invalid)

        for source in (bytearray(b"tail"), memoryview(b"tail")):
            with self.subTest(source_type=type(source).__name__):
                document = mdatr.MdatrDocument(trailing_bytes=source)
                self.assertEqual(document.trailing_bytes, b"tail")
                self.assertIsInstance(document.trailing_bytes, bytes)

    def test_rejects_non_finite_and_non_float32_values(self) -> None:
        valid = {
            "type": mdatr.CollisionType.BOX,
            "name": "Box",
            "position": (1.0, 2.0, 3.0),
            "dimensions": (4.0, 5.0, 6.0),
            "rotation": (0.0, 0.0, 0.0, 1.0),
        }
        for field, value in (
            ("position", (math.nan, 2.0, 3.0)),
            ("position", (math.inf, 2.0, 3.0)),
            ("dimensions", (4.0, -math.inf, 6.0)),
            ("dimensions", (4.0, 1.0e100, 6.0)),
            ("rotation", (0.0, math.nan, 0.0, 1.0)),
        ):
            with self.subTest(field=field, value=value):
                arguments = dict(valid)
                arguments[field] = value
                with self.assertRaises(ValueError):
                    mdatr.CollisionRecord(**arguments)

        with self.assertRaises(ValueError):
            mdatr.HeightRecord(
                name="Height",
                vertices=(
                    (0.0, 1.0, math.inf),
                    (0.0, 0.0, 0.0),
                    (0.0, 0.0, 0.0),
                ),
            )

    def test_rejects_invalid_quaternions(self) -> None:
        for rotation in (
            (0.0, 0.0, 0.0, 0.0),
            (0.0, 0.0, 0.0, 2.0),
            (1.0, 1.0, 1.0, 1.0),
        ):
            with self.subTest(rotation=rotation), self.assertRaises(ValueError):
                mdatr.CollisionRecord(
                    type=mdatr.CollisionType.SPHERE,
                    name="Sphere",
                    position=(0.0, 0.0, 0.0),
                    dimensions=(1.0,),
                    rotation=rotation,
                )

    def test_rejects_wrong_shapes_types_and_names(self) -> None:
        base = {
            "type": mdatr.CollisionType.CYLINDER,
            "name": "Cylinder",
            "position": (0.0, 0.0, 0.0),
            "dimensions": (1.0, 2.0),
            "rotation": (0.0, 0.0, 0.0, 1.0),
        }
        for field, value in (
            ("type", 99),
            ("name", "embedded\0nul"),
            ("name", "x" * 33),
            ("position", (0.0, 0.0)),
            ("dimensions", (1.0,)),
            ("rotation", (0.0, 0.0, 1.0)),
        ):
            with self.subTest(field=field, value=value):
                arguments = dict(base)
                arguments[field] = value
                with self.assertRaises((TypeError, ValueError)):
                    mdatr.CollisionRecord(**arguments)

        with self.assertRaises(ValueError):
            mdatr.HeightRecord(
                name="Height",
                vertices=((1.0, 2.0), (0.0, 0.0, 0.0), (0.0, 0.0, 0.0)),
            )
        with self.assertRaises(ValueError):
            mdatr.HeightRecord(name="\udcff", vertices=())


class TestMalformedInput(unittest.TestCase):
    def setUp(self) -> None:
        collision = _collision_bytes(
            mdatr.CollisionType.SPHERE,
            _name_field("Sphere"),
            (1.0, 2.0, 3.0),
            (4.0,),
            (0.0, 0.0, 0.0, 1.0),
        )
        self.valid = _document_bytes((collision,))

    def test_every_truncation_of_a_valid_document_fails(self) -> None:
        for length in range(len(self.valid)):
            with self.subTest(length=length), self.assertRaises(
                mdatr.MdatrFormatError
            ):
                mdatr.parse_mdatr(self.valid[:length])

    def test_bad_header_and_unknown_collision_type_fail_clearly(self) -> None:
        with self.assertRaisesRegex(mdatr.MdatrFormatError, "header"):
            mdatr.parse_mdatr(b"NotAttribute!\0" + self.valid[14:])

        unknown = HEADER + struct.pack("<II", 1, 0) + struct.pack("<I", 99)
        unknown += b"\0" * 80
        with self.assertRaisesRegex(mdatr.MdatrFormatError, "collision 0.*type"):
            mdatr.parse_mdatr(unknown)

    def test_oversized_counts_are_rejected_before_allocation(self) -> None:
        too_many = mdatr.MAX_COLLISION_COUNT + 1
        with self.assertRaisesRegex(mdatr.MdatrLimitError, "collision count"):
            mdatr.parse_mdatr(HEADER + struct.pack("<II", too_many, 0))

        too_many = mdatr.MAX_HEIGHT_COUNT + 1
        with self.assertRaisesRegex(mdatr.MdatrLimitError, "height count"):
            mdatr.parse_mdatr(HEADER + struct.pack("<II", 0, too_many))

        oversized_height = b"".join(
            (
                HEADER,
                struct.pack("<II", 0, 1),
                _name_field("Height"),
                struct.pack("<I", mdatr.MAX_HEIGHT_VERTEX_COUNT + 1),
            )
        )
        with self.assertRaisesRegex(mdatr.MdatrLimitError, "vertex count"):
            mdatr.parse_mdatr(oversized_height)

    def test_parser_rejects_incomplete_height_triangles(self) -> None:
        incomplete = _document_bytes(
            heights=(
                _height_bytes(
                    _name_field("Height"),
                    ((0.0, 0.0, 0.0),),
                ),
            )
        )
        with self.assertRaisesRegex(mdatr.MdatrFormatError, "divisible by 3"):
            mdatr.parse_mdatr(incomplete)

    def test_binary_reader_reports_bounds_and_rejects_invalid_sizes(self) -> None:
        reader = mdatr.BinaryReader(b"\x01\x02\x03")
        self.assertEqual(reader.offset, 0)
        self.assertEqual(reader.remaining, 3)
        self.assertEqual(reader.read_exact(2, "prefix"), b"\x01\x02")
        self.assertEqual(reader.offset, 2)
        with self.assertRaisesRegex(mdatr.MdatrFormatError, "offset 2"):
            reader.read_u32("count")
        with self.assertRaises(ValueError):
            reader.read_exact(-1, "negative")

    def test_non_finite_binary_values_are_rejected(self) -> None:
        collision = _collision_bytes(
            mdatr.CollisionType.SPHERE,
            _name_field("Sphere"),
            (math.inf, 2.0, 3.0),
            (4.0,),
            (0.0, 0.0, 0.0, 1.0),
        )
        with self.assertRaisesRegex(mdatr.MdatrFormatError, "position"):
            mdatr.parse_mdatr(_document_bytes((collision,)))

    def test_trailing_bytes_are_preserved_and_can_be_strictly_rejected(self) -> None:
        raw = self.valid + b"ignored-by-client\0\xff"
        document = mdatr.parse_mdatr(raw)
        self.assertEqual(document.trailing_bytes, b"ignored-by-client\0\xff")
        self.assertEqual(document.trailing_byte_count, 19)
        self.assertTrue(document.diagnostics)
        self.assertEqual(document.to_bytes(), raw)

        with mock.patch.object(
            mdatr.BinaryReader,
            "read_remaining",
            side_effect=AssertionError("strict mode must reject before copying"),
        ):
            with self.assertRaisesRegex(mdatr.MdatrFormatError, "trailing"):
                mdatr.parse_mdatr(raw, allow_trailing_bytes=False)


class TestCoordinateConversion(unittest.TestCase):
    def test_game_and_blender_positions_and_vectors_are_exact_inverses(self) -> None:
        game = (10.0, -20.0, 30.0)
        blender = (1.0, -2.0, 3.0)
        self.assertEqual(mdatr.game_to_blender_position(game), blender)
        self.assertEqual(mdatr.blender_to_game_position(blender), game)
        self.assertEqual(mdatr.game_to_blender_vector(game), blender)
        self.assertEqual(mdatr.blender_to_game_vector(blender), game)

        custom = mdatr.game_to_blender_position(game, scale=0.25)
        self.assertEqual(custom, (2.5, -5.0, 7.5))
        self.assertEqual(
            mdatr.blender_to_game_position(custom, scale=0.25), game
        )

    def test_quaternion_conversion_only_changes_component_order(self) -> None:
        game_xyzw = (0.1, -0.2, 0.3, 0.9273618495495703)
        blender_wxyz = mdatr.game_to_blender_quaternion(game_xyzw)
        self.assertEqual(blender_wxyz, (game_xyzw[3], *game_xyzw[:3]))
        self.assertEqual(
            mdatr.blender_to_game_quaternion(blender_wxyz), game_xyzw
        )

    def test_coordinate_helpers_reject_bad_shapes_and_scales(self) -> None:
        for scale in (0.0, -1.0, math.inf, math.nan):
            with self.subTest(scale=scale), self.assertRaises(ValueError):
                mdatr.game_to_blender_position((1.0, 2.0, 3.0), scale=scale)
        with self.assertRaises(ValueError):
            mdatr.game_to_blender_vector((1.0, 2.0))
        with self.assertRaises(ValueError):
            mdatr.game_to_blender_quaternion((0.0, 0.0, 1.0))


#: Optional external corpus root for the locked real-sample fixtures.  Point
#: ``GRANNY_RS_MDATR_CORPUS`` at the game asset source tree that holds them;
#: the tests skip when it is unset so no machine-specific path is baked in.
_REAL_SAMPLE_ROOT_ENV = os.environ.get("GRANNY_RS_MDATR_CORPUS", "").strip()
REAL_SAMPLE_ROOT = Path(_REAL_SAMPLE_ROOT_ENV) if _REAL_SAMPLE_ROOT_ENV else None
REAL_SAMPLES = (
    {
        "path": "zone/n/milgyo/milgyo_building03.mdatr",
        "sha256": "3362132c5aa5f37c14e51d9df8c61c489a505d7c91ebebef7a7dc7f7205da22f",
        "collision_count": 14,
        "height_vertex_counts": (),
        "type_counts": {0: 8, 2: 4, 3: 2},
        "trailing_bytes": 0,
    },
    {
        "path": "zone/b/building/b1-022-10m-bridge.mdatr",
        "sha256": "672aaca176ee45854dea51aa41e319e6615f0d09e96154a3a849a4815635e270",
        "collision_count": 2,
        "height_vertex_counts": (6,),
        "type_counts": {0: 2},
        "trailing_bytes": 0,
    },
    {
        "path": "zone/otherworld/otherworld_floor_01_height.mdatr",
        "sha256": "5ec55155bd537def80161b79d777ecda63b3dd963be6175149ae1d7a28b058ac",
        "collision_count": 0,
        "height_vertex_counts": (3672,),
        "type_counts": {},
        "trailing_bytes": 0,
    },
    {
        "path": "zone/dungeon/haven_dungeon/skipia_collision.mdatr",
        "sha256": "b803a13b77296ccda64f4e2ac1bbbf4375d9c65ca659cec599199b1b3241c95c",
        "collision_count": 0,
        "height_vertex_counts": (),
        "type_counts": {},
        "trailing_bytes": 468,
    },
)
COORDINATE_REFERENCE = {
    "path": "zone/otherworld/otherworld_floor_01_height.gr2",
    "sha256": "a804ec977ab8bccde21409c9683455b10e874974f10841c326277967a661ffe8",
}


class TestDiscoveredRealVariants(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        if REAL_SAMPLE_ROOT is None or not REAL_SAMPLE_ROOT.is_dir():
            raise unittest.SkipTest(
                "Set GRANNY_RS_MDATR_CORPUS to the game asset corpus root"
            )

    def test_representative_paths_hashes_semantics_and_identity(self) -> None:
        for fixture in REAL_SAMPLES:
            with self.subTest(path=fixture["path"]):
                path = REAL_SAMPLE_ROOT / fixture["path"]
                self.assertTrue(path.is_file(), f"missing locked fixture: {path}")
                raw = path.read_bytes()
                self.assertEqual(
                    hashlib.sha256(raw).hexdigest(), fixture["sha256"]
                )
                document = mdatr.parse_mdatr(raw)
                self.assertEqual(document.to_bytes(), raw)
                self.assertEqual(
                    len(document.collisions), fixture["collision_count"]
                )
                self.assertEqual(
                    tuple(len(record.vertices) for record in document.heights),
                    fixture["height_vertex_counts"],
                )
                type_counts = {
                    int(collision_type): sum(
                        record.type is collision_type
                        for record in document.collisions
                    )
                    for collision_type in mdatr.CollisionType
                    if any(
                        record.type is collision_type
                        for record in document.collisions
                    )
                }
                self.assertEqual(type_counts, fixture["type_counts"])
                self.assertEqual(
                    document.trailing_byte_count, fixture["trailing_bytes"]
                )

    def test_locked_trailing_variant_is_visible_and_strict_mode_rejects_it(self) -> None:
        fixture = REAL_SAMPLES[-1]
        raw = (REAL_SAMPLE_ROOT / fixture["path"]).read_bytes()
        document = mdatr.parse_mdatr(raw)
        self.assertEqual(document.trailing_byte_count, 468)
        self.assertEqual(document.to_bytes(), raw)
        with self.assertRaises(mdatr.MdatrFormatError):
            mdatr.parse_mdatr(raw, allow_trailing_bytes=False)

    def test_coordinate_reference_hash_is_locked(self) -> None:
        path = REAL_SAMPLE_ROOT / COORDINATE_REFERENCE["path"]
        self.assertTrue(path.is_file(), f"missing coordinate reference: {path}")
        self.assertEqual(
            hashlib.sha256(path.read_bytes()).hexdigest(),
            COORDINATE_REFERENCE["sha256"],
        )


if __name__ == "__main__":
    unittest.main()
