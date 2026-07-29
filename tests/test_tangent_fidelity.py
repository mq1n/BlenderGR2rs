from __future__ import annotations

import importlib.util
from pathlib import Path
import sys
import unittest


ADDON_DIR = Path(__file__).resolve().parents[1] / "BlenderGR2rs"
PARSER_PATH = ADDON_DIR / "gr2_parser.py"
_SPEC = importlib.util.spec_from_file_location("gr2_parser_tangent_test", PARSER_PATH)
if _SPEC is None or _SPEC.loader is None:
    raise RuntimeError(f"could not load {PARSER_PATH}")
parser = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = parser
_SPEC.loader.exec_module(parser)


class TangentDocumentTests(unittest.TestCase):
    def test_mesh_tangent_frame_is_emitted_without_loss(self) -> None:
        tangents = [(1.0, 0.0, 0.0), (0.0, 1.0, 0.0)]
        binormals = [(0.0, 1.0, 0.0), (-1.0, 0.0, 0.0)]
        mesh = parser.MeshData(
            name="TangentMesh",
            positions=[(0.0, 0.0, 0.0), (1.0, 0.0, 0.0)],
            tangents=tangents,
            binormals=binormals,
        )

        document = parser.Gr2Writer()._document(
            "tangent.gr2",
            parser.Gr2Data(meshes=[mesh]),
        )

        self.assertEqual(document["meshes"][0]["tangents"], tangents)
        self.assertEqual(document["meshes"][0]["binormals"], binormals)


if __name__ == "__main__":
    unittest.main()
