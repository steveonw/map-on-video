"""tools/terrain.py: Mercator boxes, baked hill shading and the C rasterizer, on tiny synthetic data (no network)."""
import math, os, shutil, sys, tempfile, unittest
import numpy as np
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from tools import terrain as T


class Mercator(unittest.TestCase):
    def test_round_trip(self):
        ws = 512 * 2 ** 12.3
        for lon, lat in [(-79.55, 39.12), (0, 0), (151.2, -33.9)]:
            lo, la = T.unmerc(*T.merc(lon, lat, ws), ws)
            self.assertAlmostEqual(lo, lon, 9); self.assertAlmostEqual(la, lat, 9)

    def test_box_size_in_km(self):
        lon0, lon1, lat0, lat1 = T.box_around(-79.55, 39.12, 20, 10, 12)
        ws = 512 * 2 ** 12; k = T.km_per_px(39.12, 12)
        x0, y0 = T.merc(lon0, lat1, ws); x1, y1 = T.merc(lon1, lat0, ws)
        self.assertAlmostEqual((x1 - x0) * k, 40, delta=0.05)
        self.assertAlmostEqual((y1 - y0) * k, 20, delta=0.05)
        self.assertLess(lat0, 39.12); self.assertGreater(lat1, 39.12)


class Hillshade(unittest.TestCase):
    def test_flat_ground_keeps_colours(self):
        k = T.hillshade_factor(np.full((20, 30), 500.0), 30, 30)
        self.assertTrue(np.allclose(k, 1, atol=1e-5))

    def test_slopes_facing_the_light_are_brighter(self):
        z = np.arange(40)[:, None] * 0 + np.arange(40)[None, :] * 10.0      # rises to the east: faces west
        west = T.hillshade_factor(z, 30, 30); east = T.hillshade_factor(-z, 30, 30)
        self.assertGreater(west.mean(), 1.0); self.assertLess(east.mean(), 1.0)


@unittest.skipUnless(shutil.which("gcc"), "needs gcc")
class Raster(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(); cls.lib = T.load_raster(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    def draw(self, quads, W=64, H=48):
        """quads: (x0, x1, y0, y1, depth, rgb) screen rectangles, each two triangles with one solid-colour texture."""
        import ctypes
        out = np.zeros(W * H * 3, np.uint8); zb = np.zeros(W * H, np.float32); n = ctypes.c_int(0)
        for x0, x1, y0, y1, depth, rgb in quads:
            sx = np.array([x0, x1, x0, x1], np.float32); sy = np.array([y0, y0, y1, y1], np.float32)
            iw = np.full(4, 1 / depth, np.float32)
            tex = np.tile(np.array([*rgb, 255], np.uint8), 4)                 # 2x2 texture
            uw = np.array([0, 1, 0, 1], np.float32) * iw; vw = np.array([0, 0, 1, 1], np.float32) * iw
            tri = np.array([0, 2, 1, 1, 2, 3], np.int32)                    # wound like terrain.py's grid
            self.lib.raster(W, H, 2, tri, sx, sy, iw, uw, vw, tex, 2, 2, out, zb, ctypes.byref(n))
        return out.reshape(H, W, 3), zb.reshape(H, W)

    def test_fills_the_quad_and_nothing_else(self):
        img, zb = self.draw([(10, 30, 5, 25, 2.0, (200, 40, 40))])
        self.assertEqual(tuple(img[15, 20]), (200, 40, 40))
        self.assertEqual(tuple(img[40, 50]), (0, 0, 0))
        self.assertAlmostEqual(float(zb[15, 20]), 0.5, places=5)
        self.assertEqual(int((zb > 0).sum()), 20 * 20)                      # no cracks, no double edges

    def test_nearer_surface_wins_in_any_order(self):
        far, near = (0, 40, 0, 40, 5.0, (0, 0, 255)), (10, 20, 10, 20, 1.0, (0, 255, 0))
        for order in ([far, near], [near, far]):
            img, _ = self.draw(order)
            self.assertEqual(tuple(img[15, 15]), (0, 255, 0)); self.assertEqual(tuple(img[30, 30]), (0, 0, 255))

    def test_back_faces_are_skipped(self):
        img, zb = self.draw([(30, 10, 5, 25, 2.0, (255, 255, 255))])        # mirrored: winding flips
        self.assertEqual(int((zb > 0).sum()), 0)


if __name__ == "__main__":
    unittest.main()
