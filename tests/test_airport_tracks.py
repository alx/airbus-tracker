"""Surface replay must never connect observations across signal breaks."""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts/processing"))
from export_trajectories import ground_tracks


def point(t, **kwargs):
    return {
        "ts_utc": t,
        "lat": 43.63,
        "lon": 1.36,
        "new_leg": False,
        "on_ground": True,
        "stale": False,
        **kwargs,
    }


def tracks(points):
    return list(ground_tracks(points, 0, 43.63, 1.36))


class AirportTracks(unittest.TestCase):
    def test_bad_fixes_interrupt_replay(self):
        for changes in (
            {"stale": True},
            {"on_ground": False},
            {"on_ground": None},
            {"lat": 44},
            {"lon": float("nan")},
            {"lat": None},
        ):
            self.assertFalse(tracks([point(1), point(5, **changes), point(9)]))
        self.assertFalse(tracks([point(1), point(5), point(5), point(9)]))

    def test_gaps_jumps_legs_and_day_boundaries(self):
        for end in (point(62), point(2, lat=43.65), point(10, new_leg=True)):
            self.assertFalse(tracks([point(1), end]))
        self.assertFalse(tracks([point(86390), point(86400)]))
        self.assertFalse(tracks([point(-1), point(0)]))
        self.assertEqual(len(tracks([point(1), point(61), point(122), point(125)])), 2)

    def test_preserve_endpoints_and_turns(self):
        (path,) = tracks([point(1), point(2), point(5, lon=1.3603), point(9)])
        self.assertEqual(path, [[1.36, 43.63, 1], [1.3603, 43.63, 5], [1.36, 43.63, 9]])
