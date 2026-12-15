# Terrain shots (experimental): `tools/terrain.py`

Real 3D terrain under the map, on 2 CPU cores with no GPU and no browser. Not wired into `routevid3.py` yet:
it renders a still or a straight glide from a MapLibre-style camera, so the look and speed can be judged first.

```bash
bash tools/setup.sh                                    # native MapLibre in ~/.cache/routevid/node3 (or pass --node)
python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --out still.png
python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --glide 6 --seconds 8 --out glide.mp4
python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --method slices --refine 0 --out terraced.png
```

`--camera` is `LON,LAT,ZOOM,PITCH,BEARING` with the same meaning as in MapLibre (the centre sits on the ground,
36.87° vertical view). Write `--camera=...` with an `=` so a leading minus sign isn't read as an option.

## Why not the obvious ways

- **Native MapLibre has no 3D terrain.** The style spec marks `terrain` as GL JS only (maplibre-native#252). Work on a
  native version exists on a `feature/terrain-3d` branch; MapLibre's March 2026 newsletter says a production version
  needs serious graphics engineering. The MapLibre bounty programme that covered it ended on 31 March 2026.
- **MapLibre GL JS in headless Chrome** does terrain, and a worker that speaks the map worker's JSON would bridge it.
  Measured here with SwiftShader/llvmpipe: about 160–180 ms a 1080p frame flat and **about 375 ms with terrain**,
  most of it reading the frame back out of Chrome.

## How this tool does it (the puzzle pieces)

1. **Flat map, once:** native MapLibre draws a north-up, untilted image of a box, labels left out (text draped over
   hillsides smears). 52 × 36 km at z12 is 3495 × 2403 pixels and took 162 ms once the tiles were cached.
2. **Heights:** Mapzen terrarium tiles from AWS Open Data (`elevation-tiles-prod`), decoded as
   `R*256 + G + B/256 - 32768` metres and resampled to a grid over the same box. Both are Web Mercator pixels,
   so the map and the heights line up by construction.
3. **Hill shading baked in:** a light from the north-west, computed from the height grid with NumPy and multiplied
   into the map image (what MapLibre's hillshade layer does). No lighting is needed at render time.
4. **Two boxes:** a detailed one around the shot (texture zoom = camera zoom, at most about 4000 pixels a side) and a
   3.5 times bigger one two zooms coarser, 40 m lower so the detailed one wins where they overlap. That carries the
   land to the horizon (the clipmap idea from game engines).
5. **Drape:** `terrain_raster.c`, about 120 lines: edge functions, a 1/w depth buffer, perspective-correct texture
   coordinates and bilinear texels, two OpenMP threads in screen bands, plus sky and distance haze. The core ideas
   are the ones [cpu3d](https://github.com/alparn/cpu3d) documents; its full pipeline (shadow maps, ambient
   occlusion, filmic tone curve) rendered the same drape in about 235 ms a 1080p frame and bleached the map colours.
6. **Camera:** MapLibre's numbers, with the target on the (smoothed) ground and the eye kept at least 200 m above it.

## Two ways to drape: `--method mesh` (default) or `--method slices`

- **mesh:** the height grid becomes triangles and `terrain_raster.c` fills them. Fastest.
- **slices** (`terrain_march.c`): the height map is cut into horizontal slices, and each pixel's view ray steps down
  from the top slice until the ground is at or above it, then bisects between the last two slices (relief mapping).
  It needs no mesh, so detail comes straight from the height grid (useful for low, close shots, where a mesh needs
  ever more triangles). `--slices 16 --refine 5` (default) matches the mesh: a test checks the two agree on a hill
  within 1 %. `--refine 0` keeps the steps for a terraced, contour-model look.
- Layers: each pixel tries the detailed box first; the coarse layer only marches outside it.
- Where it came from: the parallax-layers idea with the height map cut into layers. Stacking whole slices works but
  draws every slice over the whole screen (24 slices: ~840 ms a frame); marching per pixel stops at the first hit.

Measured in one run on the 2-core machine (it was slower than in the table below that day, so compare the ratios):
mesh 64–85 ms, slices 211–254 ms (about 2.7×), slices with `--refine 0` 107–146 ms (about 1.5×).

## Measured (2 cores, no GPU, 1920 × 1080)

| Method | Time a frame |
| --- | --- |
| Native MapLibre, flat, as `routevid3.py` renders today | about 50 ms (rural), 180 ms (Manhattan) |
| MapLibre GL JS with terrain in headless Chrome | about 375 ms |
| This tool's drape via cpu3d (2 threads) | about 235 ms |
| **This tool, C rasterizer**, 350-sample mesh (343k triangles) | **about 51–60 ms** |
| Same, 700-sample mesh (1.37M triangles) | about 100 ms |
| Glide to MP4 including the ffmpeg pipe (veryfast, CRF 20) | about 77 ms (192 frames in 21.5 s) |

First run from empty caches (Corridor H, 62 × 45 km near box): 27.8 s, nearly all of it tile downloads (70 + 64
elevation tiles, map tiles); the second build of a box takes about 1 s. The map image is drawn once per box, not
per frame.

## Not done yet

- **Labels and the route line.** Draw them on top, the way holds already place the dot: project points with the
  terrain height and composite. The ID-image trick would need a draped ID image.
- **`routevid3.py` integration:** a terrain flag for flights and tilted close-ups, using this renderer for moving
  shots and native MapLibre for the rest.
- **Close-ups:** at zoom 15+ the detailed box needs a third, finer ring around the target.
- **Fewer triangles:** `pymartini` (Mapbox's RTIN mesher, NumPy only) would drop most triangles on smooth ground.
- **Camera match:** frames are close to GL JS but not identical yet (GL JS hides the sky at this pitch).

## Data and credit

Terrain tiles: Mapzen terrain on AWS Open Data. The USGS asks for credit when its data is published; every frame
carries `Terrain: Mapzen tiles, USGS 3DEP/SRTM/GMTED`. Outside the US other sources apply: see
<https://github.com/tilezen/joerd/blob/master/docs/attribution.md> and add the right line before publishing.
Map credit as in the main tool: `OpenFreeMap © OpenMapTiles · Data from OpenStreetMap`.
