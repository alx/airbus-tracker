"""Unit tests for scripts/processing/export_trajectories.py pure helpers.

Run with: make test   (or  python3 -m unittest discover -s tests -v)
The processing scripts live outside the package path, so they are loaded by
file path with importlib rather than a static import the analyzer cannot see.
"""
import importlib.util
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]


def _load(name):
    spec = importlib.util.spec_from_file_location(
        name, _ROOT / "scripts" / "processing" / (name + ".py")
    )
    if spec is None or spec.loader is None:
        raise ImportError(f"cannot load processing module: {name}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_et = _load("export_trajectories")
simplify = _et.simplify
stride = _et.stride
haversine_km = _et.haversine_km
_perp = _et._perp


class TestHaversine(unittest.TestCase):
    def test_zero_distance(self):
        self.assertAlmostEqual(haversine_km(43.6291, 1.3638, 43.6291, 1.3638), 0.0, places=6)

    def test_one_degree_latitude(self):
        # R = 6371.0088 km -> 1 deg of latitude is ~111.19 km
        self.assertAlmostEqual(haversine_km(0.0, 0.0, 1.0, 0.0), 111.19, places=1)

    def test_symmetry(self):
        d1 = haversine_km(43.6, 1.3, 44.0, 2.0)
        d2 = haversine_km(44.0, 2.0, 43.6, 1.3)
        self.assertAlmostEqual(d1, d2, places=9)


class TestPerp(unittest.TestCase):
    def test_point_on_segment(self):
        self.assertAlmostEqual(_perp((0.0, 1.0), (0.0, 0.0), (0.0, 2.0)), 0.0, places=9)

    def test_point_off_segment(self):
        self.assertAlmostEqual(_perp((1.0, 0.0), (0.0, 0.0), (0.0, 2.0)), 1.0, places=9)

    def test_degenerate_segment_is_point_distance(self):
        # a == b falls back to the plain point-to-point distance (3-4-5 triangle)
        self.assertAlmostEqual(_perp((3.0, 4.0), (0.0, 0.0), (0.0, 0.0)), 5.0, places=9)


class TestSimplify(unittest.TestCase):
    def test_keeps_endpoints(self):
        pts = [(0.0, 0.0), (0.0, 1.0), (0.0, 2.0), (0.0, 3.0)]
        out = simplify(pts, 0.0004)
        self.assertEqual(out[0], pts[0])
        self.assertEqual(out[-1], pts[-1])

    def test_collinear_collapse_to_endpoints(self):
        pts = [(0.0, float(i)) for i in range(10)]
        self.assertEqual(len(simplify(pts, 0.0004)), 2)

    def test_deviant_point_retained(self):
        pts = [(0.0, 0.0), (1.0, 2.0), (0.0, 4.0)]
        self.assertEqual(len(simplify(pts, 0.0004)), 3)

    def test_short_input_passthrough(self):
        pts = [(0.0, 0.0), (1.0, 1.0)]
        self.assertEqual(simplify(pts, 0.0004), pts)


class TestStride(unittest.TestCase):
    def test_caps_length(self):
        self.assertEqual(len(stride(list(range(1000)), 250)), 250)

    def test_preserves_endpoints(self):
        pts = list(range(1000))
        out = stride(pts, 250)
        self.assertEqual(out[0], pts[0])
        self.assertEqual(out[-1], pts[-1])

    def test_short_input_unchanged(self):
        pts = [1, 2, 3]
        self.assertEqual(stride(pts, 250), pts)


if __name__ == "__main__":
    unittest.main()
