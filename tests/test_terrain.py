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


@unittest.skipUnless(shutil.which("gcc"), "needs gcc")
class SliceMarch(unittest.TestCase):
    """tools/terrain_march.c: --method slices."""
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(); cls.march = T.load_march(cls.dir); cls.raster = T.load_raster(cls.dir)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir)

    W = H = 48
    a = math.sqrt(0.5)
    cam = [np.array(v, np.float32) for v in ([0, 1, 0], [0, -a, -a], [1, 0, 0], [0, a, -a])]   # eye, fwd, right, up: 45 deg down

    def marched(self, g, ox, oz, kpp, tex, TW, TH, skip=(1, 1, 0, 0), slices=16, refine=5):
        out = np.zeros(self.W * self.H * 3, np.uint8); zb = np.zeros(self.W * self.H, np.float32)
        g = np.ascontiguousarray(g, np.float32)
        n = self.march.march(self.W, self.H, *self.cam, self.W / 2, g, g.shape[1], g.shape[0], float(g.min()), float(g.max()),
                             ox, oz, kpp, tex, TW, TH, slices, refine, *skip, out, zb)
        return n, out.reshape(self.H, self.W, 3), zb.reshape(self.H, self.W)

    def test_flat_ground_depth_and_colour(self):
        tex = np.tile(np.array([200, 30, 30, 255], np.uint8), 16)                    # 4x4 red
        n, img, zb = self.marched(np.zeros((3, 3)), -500, -500, 250.0, tex, 4, 4)     # 1000 km of flat ground
        self.assertEqual(n, self.W * self.H)               # every ray looks down here (the top row lands ~68 km out)
        self.assertAlmostEqual(float(zb[self.H // 2, self.W // 2]), 1 / math.sqrt(2), delta=0.03)   # 45 deg from 1 km up
        self.assertEqual(tuple(img[self.H // 2, self.W // 2]), (200, 30, 30))

    def test_excluded_box_is_left_to_the_detailed_layer(self):
        tex = np.tile(np.array([0, 0, 255, 255], np.uint8), 16)
        n, _, _ = self.marched(np.zeros((3, 3)), -50, -50, 25.0, tex, 4, 4, skip=(-50, -50, 50, 50))
        self.assertEqual(n, 0)

    def test_agrees_with_the_mesh_on_a_hill(self):
        NX = 64; x = np.linspace(-4, 4, NX + 1)                                     # 8 x 8 km, a 0.6 km hill 3 km ahead
        X, Z = np.meshgrid(x, x); g = 0.6 * np.exp(-((X ** 2 + (Z + 3) ** 2) / 2.0))
        TW = 256; tex = np.ascontiguousarray(np.tile(np.array([90, 160, 90, 255], np.uint8), TW * TW))
        _, _, zs = self.marched(g, -4, -4, 8 / TW, tex, TW, TW, slices=32, refine=6)
        # the same grid as triangles through terrain_raster.c (wound as terrain.py's Scene)
        P = np.stack([X.ravel(), g.ravel(), Z.ravel()], 1)
        a = (np.arange(NX)[:, None] * (NX + 1) + np.arange(NX)[None, :]).ravel()
        tri = np.stack([np.stack([a, a + NX + 1, a + 1], 1), np.stack([a + 1, a + NX + 1, a + NX + 2], 1)], 1).reshape(-1).astype(np.int32)
        eye, fwd, right, up = (v.astype(np.float64) for v in self.cam); d = P - eye; cz = d @ fwd
        iw = np.where(cz > 0.05, 1 / np.maximum(cz, 1e-6), 0).astype(np.float32); f = self.W / 2
        sx = (self.W / 2 + f * (d @ right) * iw).astype(np.float32); sy = (self.H / 2 - f * (d @ up) * iw).astype(np.float32)
        uv = np.zeros(len(P), np.float32); out = np.zeros(self.W * self.H * 3, np.uint8); zm = np.zeros(self.W * self.H, np.float32)
        import ctypes; n = ctypes.c_int(0)
        self.raster.raster(self.W, self.H, len(tri) // 3, tri, sx, sy, iw, uv, uv, tex, TW, TW, out, zm, ctypes.byref(n))
        zm = zm.reshape(self.H, self.W); both = (zm > 0) & (zs > 0)
        self.assertGreater(both.mean(), 0.8)
        rel = np.abs(1 / zs[both] - 1 / zm[both]) / (1 / zm[both])
        self.assertLess(float(np.median(rel)), 0.01)                                  # same depths, within 1 %


if __name__ == "__main__":
    unittest.main()
