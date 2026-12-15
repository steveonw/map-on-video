#!/usr/bin/env python3
"""Experimental: 3D terrain shots without a browser or GPU, by draping native MapLibre's flat map over real terrain.

Native MapLibre has no 3D terrain (maplibre-native#252), and MapLibre GL JS in headless Chrome renders terrain at
about 375 ms a 1080p frame here (software WebGL). This tool splits the job instead:

  1. native MapLibre draws a flat, north-up map image of a box once (labels off): ~0.2 s for 52 x 36 km at z12
  2. elevation tiles (Mapzen terrarium on AWS Open Data) give a height grid of the same box (same Web Mercator pixels)
  3. hill shading is baked into the map image (what MapLibre's hillshade layer does)
  4. two boxes, a detailed one around the camera target and a big coarse one behind it, carry the land to the horizon
  5. a small C rasterizer (tools/terrain_raster.c) drapes the image over the height mesh: ~55 ms a 1080p frame,
     or, with --method slices, tools/terrain_march.c steps each pixel's view ray down through height slices
     (relief mapping, no mesh): ~130 ms smooth, ~70 ms with --refine 0 for a terraced contour-model look

The camera takes the same numbers as MapLibre GL JS (centre on the ground, zoom, pitch, bearing, 36.87 degree view).

  python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --out still.png
  python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --glide 6 --seconds 8 --out glide.mp4
  python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --method slices --refine 0 --out terraced.png

Needs: native MapLibre from tools/setup.sh (--node), xvfb-run, gcc with OpenMP, numpy, Pillow, ffmpeg for MP4.
Not yet: labels, the route line, routevid3.py integration. See tools/README_terrain.md.
"""
import argparse, ctypes, hashlib, json, math, os, subprocess, sys, time, urllib.request
import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "map-on-video terrain (github.com/steveonw/map-on-video)"
FOV = 36.87                      # MapLibre GL JS default vertical field of view
EARTH = 40075016.686
CREDIT = "OpenFreeMap © OpenMapTiles · Data from OpenStreetMap · Terrain: Mapzen tiles, USGS 3DEP/SRTM/GMTED · Preview"
rad = math.pi / 180


# ---------------------------------------------------------------- Web Mercator (512 px world at zoom 0, as MapLibre)
def merc(lon, lat, ws):
    return (lon + 180) / 360 * ws, (1 - math.log(math.tan(lat * rad) + 1 / math.cos(lat * rad)) / math.pi) / 2 * ws


def unmerc(x, y, ws):
    return x / ws * 360 - 180, math.degrees(math.atan(math.sinh(math.pi * (1 - 2 * y / ws))))


def km_per_px(lat, zoom):
    return EARTH * math.cos(lat * rad) / (512 * 2 ** zoom) / 1000


def box_around(lon, lat, half_x_km, half_z_km, zoom):
    """Lon/lat box of +-half_x_km east-west and +-half_z_km north-south around a point (Mercator-straight edges)."""
    ws = 512 * 2 ** zoom; x, y = merc(lon, lat, ws); k = km_per_px(lat, zoom)
    lon0, lat1 = unmerc(x - half_x_km / k, y - half_z_km / k, ws)
    lon1, lat0 = unmerc(x + half_x_km / k, y + half_z_km / k, ws)
    return lon0, lon1, lat0, lat1


# ---------------------------------------------------------------- hill shading baked into the map image
def hillshade_factor(h, dx_m, dz_m, exag=1.4, strength=1.15):
    """Brightness factor per height sample: 1 on flat ground, lighter facing the north-west light, darker away.
    h rows run north to south, columns west to east; dx_m, dz_m = sample spacing in metres."""
    gz, gx = np.gradient(h.astype(np.float64) * exag, dz_m, dx_m)
    nx, ny = -gx, gz                                     # surface normal (east, north, up=1), unnormalised
    L = np.array([-0.55, 0.55, 0.63]); L /= np.linalg.norm(L)
    shade = (nx * L[0] + ny * L[1] + L[2]) / np.sqrt(nx ** 2 + ny ** 2 + 1)
    return np.clip(1 + strength * (shade - L[2]), 0.45, 1.25).astype(np.float32)


# ---------------------------------------------------------------- one layer: map image + height grid of a box
def fetch(url, path):
    if os.path.exists(path): return open(path, "rb").read()
    for k in range(4):
        try:
            data = urllib.request.urlopen(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=60).read()
            open(path, "wb").write(data); return data
        except Exception as e:
            if k == 3: raise SystemExit(f"download failed: {url} ({e})")
            time.sleep(2 + 3 * k)


def build_layer(A, name, box, tex_zoom, dem_z, nx):
    from PIL import Image
    import io
    lon0, lon1, lat0, lat1 = box
    key = hashlib.sha1(json.dumps([round(v, 5) for v in box] + [tex_zoom, dem_z, nx, A.style, A.exag]).encode()).hexdigest()[:12]
    d = f"{A.work}/layers/{name}_{key}"
    if os.path.exists(f"{d}/meta.json"):
        return json.load(open(f"{d}/meta.json")), d
    os.makedirs(d, exist_ok=True); t0 = time.time()
    ws = 512 * 2 ** tex_zoom
    x0, y0 = merc(lon0, lat1, ws); x1, y1 = merc(lon1, lat0, ws)
    W, H = int(round(x1 - x0)), int(round(y1 - y0))
    if max(W, H) > 8192: raise SystemExit(f"{name} map image would be {W}x{H}: lower the zoom or the box")
    clon, clat = unmerc((x0 + x1) / 2, (y0 + y1) / 2, ws)
    cfg = {"node_modules": f"{A.node}/node_modules", "style_url": A.style, "center": [clon, clat], "zoom": tex_zoom,
           "width": W, "height": H, "out": f"{d}/flat.rgba", "cache": f"{A.cache}/tiles", "ua": UA}
    json.dump(cfg, open(f"{d}/flat.json", "w"))
    r = subprocess.run(["xvfb-run", "-a", "-s", "-screen 0 1024x768x24", "node", f"{HERE}/terrain_flat.js", f"{d}/flat.json"],
                       capture_output=True, text=True)
    if r.returncode: raise SystemExit(f"native MapLibre failed for {name}: {r.stderr.strip()[-400:]}")
    flat_ms = json.loads(r.stdout.strip().splitlines()[-1])["ms"]
    tex = np.fromfile(f"{d}/flat.rgba", np.uint8).reshape(H, W, 4)
    # heights from terrarium tiles (256 px tiles: z12 is ~30 m a sample at 39 N)
    wd = 256 * 2 ** dem_z
    dx0, dy0 = merc(lon0, lat1, wd); dx1, dy1 = merc(lon1, lat0, wd)
    tx0, tx1, ty0, ty1 = int(dx0 // 256), int(dx1 // 256), int(dy0 // 256), int(dy1 // 256)
    mos = np.zeros(((ty1 - ty0 + 1) * 256, (tx1 - tx0 + 1) * 256), np.float32)
    os.makedirs(f"{A.cache}/terrain", exist_ok=True)
    for ty in range(ty0, ty1 + 1):
        for tx in range(tx0, tx1 + 1):
            raw = fetch(f"https://s3.amazonaws.com/elevation-tiles-prod/terrarium/{dem_z}/{tx}/{ty}.png",
                        f"{A.cache}/terrain/terrarium_{dem_z}_{tx}_{ty}.png")
            a = np.asarray(Image.open(io.BytesIO(raw)).convert("RGB")).astype(np.float32)
            mos[(ty - ty0) * 256:(ty - ty0 + 1) * 256, (tx - tx0) * 256:(tx - tx0 + 1) * 256] = a[..., 0] * 256 + a[..., 1] + a[..., 2] / 256 - 32768
    nz = max(2, int(round(nx * H / W)))
    X, Y = np.meshgrid(np.linspace(dx0 - tx0 * 256, dx1 - tx0 * 256, nx + 1), np.linspace(dy0 - ty0 * 256, dy1 - ty0 * 256, nz + 1))
    i0 = np.clip(np.floor(Y).astype(int), 0, mos.shape[0] - 2); j0 = np.clip(np.floor(X).astype(int), 0, mos.shape[1] - 2)
    fy, fx = Y - i0, X - j0
    hgt = (mos[i0, j0] * (1 - fx) * (1 - fy) + mos[i0, j0 + 1] * fx * (1 - fy) + mos[i0 + 1, j0] * (1 - fx) * fy + mos[i0 + 1, j0 + 1] * fx * fy)
    kpp = km_per_px(clat, tex_zoom)
    k = hillshade_factor(hgt, W * kpp * 1000 / nx, H * kpp * 1000 / nz, A.exag)
    kimg = np.asarray(Image.fromarray(k, mode="F").resize((W, H), Image.BILINEAR))
    lit = np.clip(tex[:, :, :3].astype(np.float32) * kimg[..., None], 0, 255).astype(np.uint8)
    np.dstack([lit, np.full((H, W), 255, np.uint8)]).tofile(f"{d}/tex.rgba")
    hgt.astype(np.float32).tofile(f"{d}/heights.f32")
    os.remove(f"{d}/flat.rgba")
    meta = {"name": name, "box": list(box), "tex_zoom": tex_zoom, "dem_z": dem_z, "W": W, "H": H, "NX": nx, "NZ": nz,
            "center": [clon, clat], "width_km": W * kpp, "depth_km": H * kpp, "flat_ms": flat_ms,
            "build_s": round(time.time() - t0, 1), "dem_tiles": (tx1 - tx0 + 1) * (ty1 - ty0 + 1)}
    json.dump(meta, open(f"{d}/meta.json", "w"), indent=1)
    return meta, d


# ---------------------------------------------------------------- C rasterizer
def compile_lib(work, name):
    so = f"{work}/{name}.so"; src = f"{HERE}/{name}.c"
    if not os.path.exists(so) or os.path.getmtime(so) < os.path.getmtime(src):
        os.makedirs(work, exist_ok=True)
        subprocess.run(["gcc", "-O3", "-march=native", "-ffast-math", "-fopenmp", "-shared", "-fPIC", src, "-o", so], check=True)
    return ctypes.CDLL(so)


def load_march(work):
    lib = compile_lib(work, "terrain_march")
    f32, u8 = (np.ctypeslib.ndpointer(t, flags="C") for t in (np.float32, np.uint8))
    c_f, c_i = ctypes.c_float, ctypes.c_int
    lib.march.argtypes = [c_i, c_i, f32, f32, f32, f32, c_f, f32, c_i, c_i, c_f, c_f, c_f, c_f, c_f, u8, c_i, c_i, c_i, c_i,
                          c_f, c_f, c_f, c_f, u8, f32]
    lib.march.restype = c_i
    return lib


def load_raster(work):
    lib = compile_lib(work, "terrain_raster")
    f32, u8, i32 = (np.ctypeslib.ndpointer(t, flags="C") for t in (np.float32, np.uint8, np.int32))
    lib.raster.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_int, i32, f32, f32, f32, f32, f32, u8, ctypes.c_int, ctypes.c_int,
                           u8, f32, ctypes.POINTER(ctypes.c_int)]
    lib.finish.argtypes = [ctypes.c_int, ctypes.c_int, u8, f32, u8, u8, ctypes.c_float, ctypes.c_float]
    return lib


class Scene:
    """Layers in one km frame: x east, y up (exaggerated), z south; origin = the first (detailed) layer's centre."""

    def __init__(self, layers, exag):
        self.exag = exag; ref = layers[0][0]
        self.ws = 512 * 2 ** ref["tex_zoom"]; self.kpp = km_per_px(ref["center"][1], ref["tex_zoom"])
        self.o = merc(*ref["center"], self.ws)
        self.L = []
        for k, (M, d) in enumerate(layers):
            NX, NZ = M["NX"], M["NZ"]
            h = np.fromfile(f"{d}/heights.f32", np.float32).reshape(NZ + 1, NX + 1)
            cx, cz = self.xz(*M["center"])
            gx, gz = np.meshgrid(np.linspace(-.5, .5, NX + 1) * M["width_km"] + cx, np.linspace(-.5, .5, NZ + 1) * M["depth_km"] + cz)
            P = np.stack([gx.ravel(), (h * exag / 1000 - 0.04 * k).ravel(), gz.ravel()], 1)   # coarser layers sit 40 m lower
            U, V = np.meshgrid(np.linspace(0, M["W"] - 1, NX + 1), np.linspace(0, M["H"] - 1, NZ + 1))
            a = (np.arange(NZ)[:, None] * (NX + 1) + np.arange(NX)[None, :]).ravel()
            tri = np.stack([np.stack([a, a + NX + 1, a + 1], 1), np.stack([a + 1, a + NX + 1, a + NX + 2], 1)], 1).reshape(-1, 3)
            gk = np.ascontiguousarray(h * exag / 1000, np.float32)                               # for --method slices
            box = (cx - M["width_km"] / 2, cz - M["depth_km"] / 2, cx + M["width_km"] / 2, cz + M["depth_km"] / 2)
            self.L.append(dict(M=M, h=h, c=(cx, cz), P=P, U=U.ravel(), V=V.ravel(), tri=np.ascontiguousarray(tri, np.int32).ravel(),
                               ntri=len(tri), tex=np.fromfile(f"{d}/tex.rgba", np.uint8), gk=gk, box=box,
                               kpp=M["width_km"] / M["W"], hmin=float(gk.min()), hmax=float(gk.max())))

    def xz(self, lon, lat):
        x, y = merc(lon, lat, self.ws); return (x - self.o[0]) * self.kpp, (y - self.o[1]) * self.kpp

    def ground(self, x, z):
        """Exaggerated ground height in km from the most detailed layer covering (x, z)."""
        for L in self.L:
            M = L["M"]; fx = ((x - L["c"][0]) / M["width_km"] + .5) * M["NX"]; fz = ((z - L["c"][1]) / M["depth_km"] + .5) * M["NZ"]
            if 0 <= fx < M["NX"] and 0 <= fz < M["NZ"]:
                i, j = int(fx), int(fz); u, v = fx - i, fz - j; h = L["h"]
                return float(((h[j, i] * (1 - u) + h[j, i + 1] * u) * (1 - v) + (h[j + 1, i] * (1 - u) + h[j + 1, i + 1] * u) * v) * self.exag / 1000)
        return 0.0

    def ground_smooth(self, x, z, r=0.3):
        return float(np.mean([self.ground(x + dx, z + dz) for dx, dz in ((0, 0), (r, 0), (-r, 0), (0, r), (0, -r))]))


def camera(scene, x, z, zoom, pitch, bearing, W, H, lat, clearance=0.2):
    """MapLibre-style camera: target on the ground, distance = (H/2)/tan(fov/2) screen pixels at that zoom."""
    ty = scene.ground_smooth(x, z)
    dist = H / 2 / math.tan(FOV / 2 * rad) * km_per_px(lat, zoom)
    fx, fz = math.sin(bearing * rad), -math.cos(bearing * rad)
    eye = np.array([x - fx * dist * math.sin(pitch * rad), ty + dist * math.cos(pitch * rad), z - fz * dist * math.sin(pitch * rad)])
    eye[1] = max(eye[1], scene.ground(eye[0], eye[2]) + clearance)          # never inside a hill
    fwd = np.array([x, ty, z]) - eye; fwd /= np.linalg.norm(fwd)
    right = np.cross(fwd, [0, 1, 0]); right /= np.linalg.norm(right)
    return eye, fwd, right, np.cross(right, fwd)


def render(lib, scene, cam, W, H, sky=((140, 184, 230), (219, 232, 245)), fog=(45.0, 220.0)):
    eye, fwd, right, up = cam
    foc = H / 2 / math.tan(FOV / 2 * rad)
    out = np.zeros(H * W * 3, np.uint8); zb = np.zeros(H * W, np.float32); n = ctypes.c_int(0)
    for L in scene.L:
        d = L["P"] - eye
        cz = d @ fwd
        iw = np.where(cz > 0.05, 1 / np.maximum(cz, 1e-6), 0).astype(np.float32)
        sx = (W / 2 + foc * (d @ right) * iw).astype(np.float32); sy = (H / 2 - foc * (d @ up) * iw).astype(np.float32)
        lib.raster(W, H, L["ntri"], L["tri"], sx, sy, iw, (L["U"] * iw).astype(np.float32), (L["V"] * iw).astype(np.float32),
                   L["tex"], L["M"]["W"], L["M"]["H"], out, zb, ctypes.byref(n))
    lib.finish(W, H, out, zb, np.array(sky[0], np.uint8), np.array(sky[1], np.uint8), fog[0], fog[1])
    return out.reshape(H, W, 3)


def render_slices(march, raster, scene, cam, W, H, slices=16, refine=5, sky=((140, 184, 230), (219, 232, 245)), fog=(45.0, 220.0)):
    """Same picture as render(), by marching each pixel's ray down through height slices; detailed layer first."""
    eye, fwd, right, up = (np.asarray(v, np.float32) for v in cam)
    foc = H / 2 / math.tan(FOV / 2 * rad)
    out = np.zeros(H * W * 3, np.uint8); zb = np.zeros(H * W, np.float32)
    skip = (1.0, 1.0, 0.0, 0.0)                                       # nothing excluded for the first layer
    for L in scene.L:
        M = L["M"]
        march.march(W, H, eye, fwd, right, up, foc, L["gk"], M["NX"] + 1, M["NZ"] + 1, L["hmin"], L["hmax"],
                    L["box"][0], L["box"][1], L["kpp"], L["tex"], M["W"], M["H"], slices, refine, *skip, out, zb)
        skip = L["box"]                                               # coarser layers stay out of this one's box
    raster.finish(W, H, out, zb, np.array(sky[0], np.uint8), np.array(sky[1], np.uint8), fog[0], fog[1])
    return out.reshape(H, W, 3)


def credit_strip(W, H):
    """Attribution, drawn once as an RGBA strip and blended into every frame."""
    from PIL import Image, ImageDraw, ImageFont
    fs = max(12, H // 60)
    try: font = ImageFont.truetype("DejaVuSans.ttf", fs)
    except OSError: font = ImageFont.load_default()
    im = Image.new("RGBA", (W, fs + 12), (0, 0, 0, 0)); d = ImageDraw.Draw(im)
    tw = d.textlength(CREDIT, font=font)
    d.rectangle([W - tw - 24, 0, W, fs + 12], fill=(255, 255, 255, 170))
    d.text((W - tw - 14, 5), CREDIT, font=font, fill=(40, 40, 40, 255))
    a = np.asarray(im).astype(np.float32); return a[..., :3], a[..., 3:] / 255


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--camera", required=True, help="LON,LAT,ZOOM,PITCH,BEARING as in MapLibre (use --camera=... for a minus sign)")
    ap.add_argument("--out", required=True, help=".png (one still) or .mp4")
    ap.add_argument("--glide", type=float, default=0, help="km the camera target travels along the bearing (MP4)")
    ap.add_argument("--seconds", type=float, default=6)
    ap.add_argument("--fps", type=int, default=24)
    ap.add_argument("--size", default="1920x1080")
    ap.add_argument("--exag", type=float, default=1.4, help="terrain exaggeration (MapLibre default style: 1.0-1.5)")
    ap.add_argument("--mesh", type=int, default=350, help="height samples across the detailed box (more = finer, slower)")
    ap.add_argument("--method", choices=["mesh", "slices"], default="mesh",
                    help="mesh: triangles, fastest; slices: per-pixel height-slice marching, no mesh")
    ap.add_argument("--slices", type=int, default=16, help="--method slices: height slices")
    ap.add_argument("--refine", type=int, default=5, help="--method slices: bisection steps (0 = terraced look)")
    ap.add_argument("--work", default="terrain_work")
    ap.add_argument("--cache", default=os.path.expanduser("~/.cache/routevid"))
    ap.add_argument("--node", default=None, help="folder holding node_modules/@maplibre/maplibre-gl-native (default: <cache>/node3)")
    ap.add_argument("--style", default="https://tiles.openfreemap.org/styles/liberty")
    A = ap.parse_args()
    A.node = A.node or f"{A.cache}/node3"
    A.mp4 = A.out.lower().endswith(".mp4")
    if not os.path.exists(f"{A.node}/node_modules/@maplibre/maplibre-gl-native"):
        raise SystemExit(f"native MapLibre not found in {A.node}: run tools/setup.sh (or pass --node)")
    lon, lat, zoom, pitch, bearing = (float(v) for v in A.camera.split(","))
    W, H = (int(v) for v in A.size.lower().split("x"))
    os.makedirs(A.work, exist_ok=True)
    t_all = time.time()

    # boxes: detailed one around the shot (texture zoom = camera zoom, at most ~4000 px a side), coarse one 3.5x bigger
    dist_km = H / 2 / math.tan(FOV / 2 * rad) * km_per_px(lat, zoom)
    g = A.glide if A.mp4 else 0
    mid_lon, mid_lat = lon, lat
    if g:
        ws = 512 * 2 ** zoom; x, y = merc(lon, lat, ws); k = km_per_px(lat, zoom)
        mid_lon, mid_lat = unmerc(x + math.sin(bearing * rad) * g / 2 / k, y - math.cos(bearing * rad) * g / 2 / k, ws)
    half = max(15.0, 1.6 * dist_km) + g / 2
    tz = min(zoom, math.log2(4000 * EARTH * math.cos(lat * rad) / 1000 / (512 * 2 * half)))
    near_box = box_around(mid_lon, mid_lat, half, half * 0.72, tz)
    far_box = box_around(mid_lon, mid_lat, half * 3.5, half * 3.5, tz - 2)
    dz = int(min(13, max(6, round(tz))))
    layers = [build_layer(A, "near", near_box, round(tz, 2), dz, A.mesh), build_layer(A, "far", far_box, round(tz - 2, 2), dz - 2, A.mesh)]
    for M, _ in layers:
        print(f"{M['name']}: {M['W']}x{M['H']} map image at z{M['tex_zoom']} ({M['width_km']:.0f} x {M['depth_km']:.0f} km, "
              f"native draw {M['flat_ms']} ms), {M['dem_tiles']} height tiles at z{M['dem_z']}, built in {M['build_s']} s")
    lib = load_raster(A.work)
    march = load_march(A.work) if A.method == "slices" else None
    scene = Scene(layers, A.exag)
    cred_rgb, cred_a = credit_strip(W, H)

    def frame(i, n):
        f = i / max(1, n - 1)
        x, z = scene.xz(lon, lat)
        x += math.sin(bearing * rad) * g * f; z -= math.cos(bearing * rad) * g * f
        cam = camera(scene, x, z, zoom, pitch, bearing, W, H, lat)
        img = (render_slices(march, lib, scene, cam, W, H, A.slices, A.refine) if march else render(lib, scene, cam, W, H))
        s = img[H - cred_rgb.shape[0]:].astype(np.float32)
        img[H - cred_rgb.shape[0]:] = (s * (1 - cred_a) + cred_rgb * cred_a).astype(np.uint8)
        return img

    times = []
    if not A.mp4:
        from PIL import Image
        for _ in range(3): a = time.time(); img = frame(0, 1); times.append(time.time() - a)
        Image.fromarray(img).save(A.out)
    else:
        n = max(2, int(A.seconds * A.fps))
        ff = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "rgb24", "-s", f"{W}x{H}",
                               "-r", str(A.fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast", "-crf", "20", "-pix_fmt", "yuv420p", A.out],
                              stdin=subprocess.PIPE)
        for i in range(n):
            a = time.time(); img = frame(i, n); times.append(time.time() - a); ff.stdin.write(img.tobytes())
        ff.stdin.close(); ff.wait()
    ms = sorted(times)[len(times) // 2] * 1000
    how = f"slices ({A.slices}, refine {A.refine})" if march else "mesh"
    print(f"{A.out}: {len(times)} frame(s) at {W}x{H} by {how}, median {ms:.0f} ms a frame, total {time.time() - t_all:.1f} s")


if __name__ == "__main__":
    main()
