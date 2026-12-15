"""tools/route_loops.py (routes that double back) and speech text spoken mid-sentence, on synthetic data."""
import math, os, sys, unittest
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools import route_loops
from tools import speech as sp

MI = 1609.344
LAT0 = 39.0
DEG_X = 111320 * math.cos(math.radians(LAT0))   # metres per degree of longitude here


def route(points_m):
    """[(x, y) metres] -> lon, lat, miles along the route."""
    p = np.asarray(points_m, float)
    d = np.r_[0, np.cumsum(np.hypot(*np.diff(p, axis=0).T))] / MI
    return -78 + p[:, 0] / DEG_X, LAT0 + p[:, 1] / 110540, d


class DoubleBack(unittest.TestCase):
    def test_straight_highway_has_none(self):
        self.assertEqual(route_loops.find_doublebacks(*route([(0, 0), (30000, 0)])), [])

    def test_exit_side_road_and_back_on_is_found(self):
        # 8 km of highway, off for 2 km up a side road and back down it, then on for 8 km more (like Front Royal)
        pts = [(0, 0), (8000, 0), (8000, 2000), (8030, 2000), (8030, 0), (16000, 0)]
        loops = route_loops.find_doublebacks(*route(pts))
        self.assertEqual(len(loops), 1)
        a, b = loops[0]
        self.assertGreaterEqual(a, 8000 / MI - 0.1); self.assertLessEqual(b, (8000 + 4030) / MI + 0.1)

    def test_cloverleaf_loop_ramp_is_not_a_doubleback(self):
        # 270-degree loop ramp of radius 60 m (~0.18 mi): too short to count
        ang = np.linspace(0, 1.5 * math.pi, 40)
        ramp = [(5000 + 60 * math.sin(a), -60 + 60 * math.cos(a)) for a in ang]
        pts = [(0, 0)] + ramp + [(4940, -5000)]
        self.assertEqual(route_loops.find_doublebacks(*route(pts)), [])

    def test_detour_that_rejoins_elsewhere_is_not_a_doubleback(self):
        # off at one exit, round three sides of a block 3 km x 2 km, back on 2 km further along: a real detour
        pts = [(0, 0), (8000, 0), (8000, 3000), (10000, 3000), (10000, 0), (18000, 0)]
        self.assertEqual(route_loops.find_doublebacks(*route(pts)), [])

    def test_out_and_back_on_one_road_is_always_found(self):
        pts = [(0, 0), (8000, 0), (8000, 6000), (8050, 6000), (8050, 0), (16000, 0)]   # 3.7 mi up a road and back
        self.assertEqual(len(route_loops.find_doublebacks(*route(pts))), 1)


class MidSentence(unittest.TestCase):
    def test_state_route_lowercase_mid_sentence(self):
        self.assertEqual(sp.speak("SR-643 (Purcell Road)", cap=False), "state route six forty-three, Purcell Road")
        self.assertTrue(sp.speak("SR-643 (Purcell Road)").startswith("State route"))

    def test_business_route_spoken(self):
        self.assertIn("business", sp.speak("US-93 Bus."))


if __name__ == "__main__":
    unittest.main()
