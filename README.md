# map-on-video

Turn a drive from A to B into a short narrated **route-briefing video**, something like Google Maps as a video.
You give it two places and get an MP4 that plays offline on any phone or player.

- **Overview** of the whole trip, with a title card and a spoken summary (miles, driving time, number of key turns).
- **The camera holds still while each line is spoken, then flies to the next view in the pause.**
  Flights use the van Wijk & Nuij smooth zoom-and-pan curve (the same curve as MapLibre's `flyTo`).
- **Street-level close-ups at every key turn.** The map is rotated so the direction of travel points up,
  tilted 40°, with 3D buildings and a big instruction card that's readable on a phone.
- **A red route line and a blue position dot** that sit on the road to the pixel, even in tilted views and
  during camera flights.
- **Narration** from a local Kokoro voice. The timestamps of each spoken sentence set the pacing.
- **Extras:** "Now entering <State>" chips at borders; a bottom strip with miles done and left, time left and
  the next turn; a progress bar; soft subtitles; and a chapter for each line.

| Test route | Distance | Video | Size | Render time (2 CPU cores, no GPU) |
| --- | --- | --- | --- | --- |
| New York City Hall → Hollywood & Vine | 2,800 mi | 3:43 | 46 MB | 4.5 min |
| Potomac Mills, VA → Wise, VA | 379 mi | 3:02 | 34 MB | 3 min |

It's a **preview, not navigation**. The routing comes from the free OSRM demo server and can differ from what Google picks.

## Quick start

```bash
# 0. setup, once (rerunnable): system and Python packages, native MapLibre, the voice in the right layout,
#    the speech-check model, then a one-word voice test; prints the --narrate and --asr-dir paths
bash tools/setup.sh

# 1. plan: prints the route, key turns, border crossings and the spoken script (nothing drawn)
python3 routevid3.py --from "Potomac Mills, Woodbridge VA" --to "Wise, Wise County, Virginia" \
  --from-label "Potomac Mills" --to-label "Wise, Virginia" --contact you@example.com \
  --narrate voices/kokoro-v1 --work wise --plan-only

# 2. check by eye: every narrated view in one image (about 0.5 s a view), or a few full-size stills
python3 routevid3.py --work wise --contact-sheet sheet.jpg
python3 routevid3.py --work wise --stills 2,12,20,45

# 3. render (faster than real time; run long trips in the background)
python3 routevid3.py --work wise --out briefing.mp4
```

The first run saves the trip's settings in `<work>/args.json`, so steps 2 and 3 need only `--work` and can't
render a different route from the one you reviewed. Pass an option again to change it (the script says so).

On first run the script installs `@maplibre/maplibre-gl-native@6.4.1` (pinned: the version in the measurements)
into its cache folder (`~/.cache/routevid`) and calls `xvfb-run` itself.

**The voice:** download Kokoro v1.0 from Hugging Face `onnx-community/Kokoro-82M-v1.0-ONNX` and keep its layout:
`<folder>/onnx/model.onnx`, `<folder>/tokenizer.json` and `<folder>/voices/af_heart.bin` (`tools/narrate.py` reads
those exact subpaths; a flat folder doesn't work). Pass `<folder>` with `--narrate`.
Leave out `--narrate` for a silent video with estimated pacing.

**Start and end points:** give a street address or landmark. A whole town or city ("Woodbridge, Virginia") starts the
route at whatever point Nominatim picked; `--plan-only` warns about it (also in `<work>/warnings.json`).

**Force a route:** `--via "Breezewood, PA"` (repeatable, in order) routes through places, e.g. to match the route you
will really drive; no turn is made at the via itself.

**Outside the US:** `--units auto` (default) shows and says miles in the US and UK and kilometres elsewhere. US road
and state conventions (VA-234, ", MO") apply only on US trips, so CA-9113 in Spain is "C A ninety-one thirteen".
Hard place names can be respelled for the voice in `data/pronounce.json` (subtitles keep the real spelling).

**Options:** `--voice am_michael`, `--max-turns N`, `--turns-json file` (hand-fix the turn list),
`--style <MapLibre style URL>`, `--crf 24`, `--maxrate 3M` (bitrate cap; flights over cities cost the most),
`--lufs -14` (narration loudness; 0 keeps it as recorded, which is about -23 LUFS),
`--cache DIR` (saved with the trip), and the pack options below.

**Check the narration:** `tools/check_audio.py` runs speech recognition over `narration.wav` and flags lines
that don't match the script. It needs `sherpa-onnx-zipformer-small-en-2023-06-26` from the sherpa-onnx `asr-models`
release. A narrated render writes `<work>/plan_check.json` for it, so just run
`python3 tools/check_audio.py <work>/plan_check.json --asr-dir <model folder>`.

**Check the picture:** `python3 tools/route_line_check.py trip.mp4` reads the finished video and fails it if the red
route line is missing, stops growing while the dot travels, or falls behind the dot; it also warns when the narration
is far from -14 LUFS. About 30 s for a 2-minute video. It does not judge whether the route is right: read the turn list.

## Render offline from an asset pack

A **pack** is one ZIP holding everything a trip needs: the route, the place names, and every map tile, font and sprite its
cameras will show. With a pack, the renderer needs no network at all. Packs let a machine with internet do the
fetching and another machine without it do the rendering, and the same pack gives the same video on both.

```bash
python3 routevid3.py --work wise --make-pack wise-pack.zip          # online: fetch exactly what the video needs
python3 routevid3.py --assets wise-pack.zip --work wise2 --stills 2,33
python3 routevid3.py --work wise2 --out briefing.mp4                # no network used
python3 routevid3.py --assets partial.zip --work w --asset-plan needs.json   # what a pack still lacks, and which camera needs it
```

Missing map data stops the video (`--on-missing fail`, the default); stills and `--asset-plan` draw it blank instead.
"Blank" differs by resource (empty tile, no glyphs, empty sprite), because native MapLibre segfaults or hangs on the
wrong one; `tests/test_native_blank.py` checks it when native MapLibre is installed. Either way every
miss is listed in `<work>/missing.json`. `tools/onepass_to_pack.py` converts the browser fetcher's one-pass ZIPs.
The format, the URL mapping and validation are specified in [docs/PACK_FORMAT.md](docs/PACK_FORMAT.md).
A portable MapLibre bundle can be unpacked into `<cache>/node3` (`node_modules/` plus `lib/` for its shared libraries);
the script adds `lib/` to the library path.

## Review the turn list

Wrong or missing turns are the worst failure, so look at the `--plan-only` output before rendering. Its `review:`
block lists every decision step that is *not* in the turn list, with the reason (over the turn cap, merged with a
nearby turn, short road, same road); check those first (also in `<work>/turn_review.json`). Forks where the road keeps
its number (I-64/I-75, I-57/I-64) and turns where a route number jogs through town are turns too. To override,
pass `--turns-json` with `[{"steps": [i, ...], "title": "...", "text": "..."}]`. The first entry is START and the
last is DESTINATION; step numbers come from the OSRM step list.

## Multi-leg trips with flights (`worldtrip.py`)

`worldtrip.py` makes an overview video of a journey with several legs, such as a fly-drive holiday or a trip
around the world. Drives use OSRM roads, and flights are drawn as great-circle arcs with a small plane. Each
narrated line gets one held, north-up camera at country or continent scale, so there are no turn-by-turn
close-ups. Longitudes are unwrapped, so routes and camera moves cross the date line without jumping. It reuses
routevid3's map worker (extracted from `routevid3.py`, so there's still one copy), `tools/narrate.py` and the
same tile cache.

```bash
python3 worldtrip.py --trip my_trip.json --work work --draft drafted.json            # write holds + narration from the data
python3 worldtrip.py --trip examples/woodbridge_world.json --work work --plan-only     # legs, borders, script
python3 worldtrip.py --trip examples/woodbridge_world.json --work work --narrate <voice dir> --contact-sheet sheet.jpg
python3 worldtrip.py --trip examples/woodbridge_world.json --work work --narrate <voice dir> --stills 3,82,110
python3 worldtrip.py --trip examples/woodbridge_world.json --work work --narrate <voice dir> --out world.mp4
```

The trip file lists stops (with coordinates) and legs. Each leg is `drive` or `flight` (`hours` for the
flight time) with one or more `holds`. Each hold has a spoken `text` and an on-screen `card`. A hold's `to_mile`
(miles from the start of the leg) splits a long drive into several views. With `--draft`, a file of just stops
and legs is enough: it fills in holds, cards and narration (countries or states crossed, the biggest cities passed,
distances, estimated flight times, the date line) and keeps anything already written. Borders come from Natural Earth
(countries, downloaded once; US states from `data/admin1.geojson`).
**Pixel-art sprites:** `--sprites DIR` swaps the dot and plane for 8-bit sprites: a car that turns with the road (8
directions, with hysteresis so wiggly roads don't flicker), a plane on the arcs (one nose-up frame rotated with a
RotSprite-style method, so it looks the same every way), map pins that bounce in with a sparkle as each stop is
reached, and a traveller who waves at the end. DIR holds four 8x sheets on magenta (`P1-01.png` car, `P1-02.png` plane,
`P1-03.png` traveller, `P2-04.png` pins and sparkle; layout in `tools/sprites.py`); `--sprite-scale 3` (default) draws
32 px sprites at 96 px. A ready set is in `examples/sprites/` (with the prompts that made it); try
`--trip examples/corridor_h_sprites.json --sprites examples/sprites`.
`examples/woodbridge_world.json` (Woodbridge, VA, eastward round the world, 19,483 mi) renders a 2:42 video in
about 10 minutes on 2 cores.

## Terrain shots (experimental)

`tools/terrain.py` renders real 3D terrain under the map without a browser or GPU: native MapLibre draws the flat map
once, elevation tiles become a mesh, and a small C rasterizer drapes the map over it, at about 50–60 ms a 1080p frame
(MapLibre GL JS with terrain in headless Chrome: about 375 ms). Stills and straight glides only for now; labels, the
route line and `routevid3.py` integration are next. Details and measurements: [tools/README_terrain.md](tools/README_terrain.md).

```bash
python3 tools/terrain.py --camera=-79.55,39.12,12.3,72,-70 --glide 6 --seconds 8 --out glide.mp4
```

## Map data rules

- **Never use `tile.openstreetmap.org`.** The OSM Foundation's tile servers forbid any pre-emptive fetching,
  and a video renderer does exactly that. OSM *data* is free; their *tile servers* are not for this.
- **Maps: [OpenFreeMap](https://openfreemap.org)** vector tiles (styles liberty, bright, positron). They're free,
  need no key, and allow commercial and video use with the credit
  "OpenFreeMap © OpenMapTiles Data from OpenStreetMap", which appears on every frame. Every tile, font and
  sprite is cached on disk, so re-renders fetch nothing.
- **Routing:** OSRM demo server. **Place lookup:** Nominatim, 1 request per second, with your contact in
  the User-Agent. Both are meant for light use, and results are cached.
- **For a real product:** use MapTiler, Stadia or Mapbox with a key, or self-host Protomaps PMTiles and
  Valhalla. Never commit an API key.

## How it renders

1. **Plan.** Geocode the two places, get the route, pick the key turns, find state borders (Natural Earth), and
   write one spoken line per turn and per travel leg.
2. **Narrate.** `tools/narrate.py` voices each line. Its exact timestamps decide how long each line's view is held, and
   every pause is stretched to fit the camera flight that follows it.
3. **Cameras.** Each line gets one camera: the whole route (intro and outro), a north-up view fitted to a travel
   leg, or a tilted close-up at a turn. Cameras are computed in Python (Web Mercator), because native MapLibre
   has no `project()` or `cameraForBounds`.
4. **One map worker.** Native MapLibre runs in Node under `xvfb-run`. It reads JSON commands on stdin and writes raw
   1920×1080 frames on stdout: about 50 ms per frame in the countryside and 200 ms over Manhattan.
5. **Held views use an ID-image trick.** Each hold makes three renders: the map without the route, the map with
   the full route, and a hidden "ID image" whose route colours encode miles along the trip
   (R = i % 256, G = i / 256, B = 255). NumPy then reveals the red line up to the dot's mile and places the dot
   and turn markers at the matching pixels. That's pixel-accurate even under tilt, and costs about 10 ms per frame,
   because only the route's bounding box is recomposited.
6. **Flights render live.** The red line is filtered to the boundary mile with `setFilter`, and the blue dot is a
   MapLibre circle layer at that mile, so it stays on the road while the camera moves. 3D buildings are hidden
   during flights, then fade in when the camera settles. Big rotations get longer flights (at most about
   135° a second), so a U-turn reads as a turn rather than a spin.
7. **Encode.** ffmpeg (H.264 `-tune animation`, bitrate capped), plus AAC narration levelled to -14 LUFS (two-pass
   loudnorm, `--lufs`), soft subtitles and chapters.

More detail: [docs/RESULTS.md](docs/RESULTS.md) (version history and measurements) and the two AI-review handouts in [docs/](docs/).

## Layout

```
routevid3.py          the tool (one file)
worldtrip.py          multi-leg overview videos: drives plus great-circle flights
examples/             trip files for worldtrip.py
tools/setup.sh        one-command setup with a voice self-check
tools/speech.py       spoken-text rules: numbers, road names, US-only conventions, units, respellings
tools/narrate.py      local TTS (Kokoro / sherpa-onnx) -> narration.wav + exact sentence timestamps
tools/check_audio.py  speech-recognition check of the narration against the script
tools/route_line_check.py  picture check of a finished MP4: red line present, growing, at the dot; loudness
tools/loudness.py     narration levelling to -14 LUFS (two-pass loudnorm) and a loudness meter
tools/pack.py         asset packs: URL mapping, validation, reading and writing (route-video-pack-v1)
tools/onepass_to_pack.py  converts a browser one-pass ZIP into a pack
tools/route_loops.py  finds places where a route doubles back (a --via pulling it off the highway)
tools/terrain.py      experimental 3D terrain stills and glides (README_terrain.md); terrain_raster.c (mesh),
                      terrain_march.c (--method slices), terrain_flat.js
data/admin1.geojson   US, Canada and Mexico state/province borders (Natural Earth, public domain)
data/pronounce.json   place name -> respelling for the voice
tests/                python3 -m unittest discover -s tests
docs/                 pack format, AI-review handouts and measured results
```

## License

MIT. Map data © OpenStreetMap contributors (ODbL), tiles by OpenFreeMap / OpenMapTiles, borders from Natural Earth (public domain).
