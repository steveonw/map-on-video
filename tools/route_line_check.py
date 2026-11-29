#!/usr/bin/env python3
"""Picture check for a finished routevid3 MP4: is the red route line there, does it grow, does it reach the dot?

  python3 tools/route_line_check.py trip.mp4 [--json stats.json]

Reads only the finished video (decoded at 640x360), so it judges what a viewer sees, not what the
plan meant to draw. Per frame it measures: red route pixels (the line colour #d62020), the blue
you-are-here dot, the gap from the dot to the nearest red pixel, and whether the camera is still.

FAIL when
  - the red line is missing from more than 20% of map frames after the overview,
  - in held views where the dot travels, the line does not grow in most of them,
  - the dot sits more than 18 px (at 640 wide) from the line in more than 20% of those frames.
WARN when the narration is more than 2 LU away from -14 LUFS (renders before --lufs came out near -23).
Exit 1 on any FAIL. It does not judge whether the route is the right one: read the turn list.

Tested on a Woodbridge -> Dulles render and on four copies with the line broken on purpose (never drawn,
stuck at the start of each view, lagging the dot, drawn grey): the good ones passed, every broken one failed
all three line checks. Colours are the renderer's (#d62020 line, blue dot): change them together.
"""
import argparse, json, os, subprocess, sys
import numpy as np
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from tools import loudness

W, H = 640, 360
p = argparse.ArgumentParser(); p.add_argument('video'); p.add_argument('--json'); a = p.parse_args()

fps = eval(subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'v:0', '-show_entries', 'stream=r_frame_rate',
                           '-of', 'csv=p=0', a.video], capture_output=True, text=True).stdout.strip())
ch = json.loads(subprocess.run(['ffprobe', '-v', 'error', '-show_chapters', '-of', 'json', a.video],
                               capture_output=True, text=True).stdout or '{}').get('chapters', [])
pr = subprocess.Popen(['ffmpeg', '-nostdin', '-v', 'error', '-i', a.video, '-vf', f'scale={W}:{H}', '-f', 'rawvideo',
                       '-pix_fmt', 'rgb24', '-'], stdout=subprocess.PIPE)
MAP = (slice(int(H * .14), int(H * .86)), slice(0, W))   # clear of the title card band and the bottom bar
rows = []; prev = None
while True:
    b = pr.stdout.read(W * H * 3)
    if len(b) < W * H * 3: break
    f = np.frombuffer(b, np.uint8).reshape(H, W, 3).astype(np.int16); m = f[MAP]
    R, G, B = m[..., 0], m[..., 1], m[..., 2]
    red = (R > 150) & (G < 90) & (B < 90) & (R - G > 100)
    dot = (B > 190) & (R < 90) & (G > 70) & (G < 160)
    gray = m.mean(2); still = prev is not None and float(np.abs(gray - prev).mean()) < 1.5; prev = gray
    nd = int(dot.sum()); gap = None; cx = cy = None
    if nd >= 12:
        ys, xs = np.nonzero(dot); cy, cx = float(ys.mean()), float(xs.mean())
        ry, rx = np.nonzero(red)
        if len(ry): gap = float(np.sqrt((ry - cy) ** 2 + (rx - cx) ** 2).min())
    rows.append(dict(red=int(red.sum()), dot=nd, gap=gap, still=still, cx=cx, cy=cy))
pr.wait()
n = len(rows); t = lambda k: k / fps
start = int((float(ch[1]['start_time']) if len(ch) > 1 else 0.1 * n / fps) * fps)   # skip the overview chapter
R = []
def add(level, msg): R.append((level, msg)); print(f'{level}: {msg}')

# 1. the line is there
body = rows[start:]
missing = [k for k, r in enumerate(body) if r['red'] < 25]
share = len(missing) / max(1, len(body))
add('FAIL' if share > .2 else 'PASS', f'red route line missing in {share * 100:.0f}% of frames after the overview'
    + (f' (first at {t(start + missing[0]):.1f}s)' if missing else ''))

# 2. held views where the dot travels: does the line grow?
holds, k = [], start
while k < n:
    if rows[k]['still']:
        j = k
        while j + 1 < n and rows[j + 1]['still']: j += 1
        if j - k >= 2 * fps: holds.append((k, j))
        k = j + 1
    else: k += 1
moving = []
for k, j in holds:
    a_, b_ = rows[k + int(.3 * fps)], rows[j - int(.3 * fps)]
    if a_['cx'] is None or b_['cx'] is None: continue
    if np.hypot(b_['cx'] - a_['cx'], b_['cy'] - a_['cy']) < 8: continue          # dot did not travel
    moving.append((k, j, b_['red'] - a_['red']))
grew = [h for h in moving if h[2] > 15]
if moving:
    add('FAIL' if len(grew) < .7 * len(moving) else 'PASS',
        f'line grew in {len(grew)} of {len(moving)} held views where the dot travels'
        + ('' if len(grew) == len(moving) else ': not at ' + ', '.join(f'{t(k):.1f}s' for k, j, d in moving if d <= 15)[:200]))
else: add('WARN', 'no held view with a travelling dot found: growth not checked')

# 3. the line reaches the dot
gaps = [(k, rows[k]['gap']) for h in moving for k in range(h[0] + int(.5 * fps), h[1])]
far = [(k, g) for k, g in gaps if g is None or g > 18]
if gaps:
    fs = len(far) / len(gaps); worst = max((g if g is not None else 1e9) for _, g in gaps)
    add('FAIL' if fs > .2 else 'PASS', f'dot more than 18 px from the line in {fs * 100:.0f}% of travelling frames'
        + (f' (worst {"no line" if worst >= 1e9 else f"{worst:.0f} px"}, first at {t(far[0][0]):.1f}s)' if far else ''))

# 4. narration loudness
if subprocess.run(['ffprobe', '-v', 'error', '-select_streams', 'a', '-show_entries', 'stream=index', '-of', 'csv=p=0', a.video],
                  capture_output=True, text=True).stdout.strip():
    lu = loudness.integrated(a.video)
    add('WARN' if abs(lu - loudness.TARGET) > 2 else 'PASS', f'narration at {lu:.1f} LUFS (target {loudness.TARGET:.0f})')

fails = sum(l == 'FAIL' for l, _ in R)
print(f'{fails} fail · {n} frames · {len(holds)} held views, {len(moving)} with a travelling dot')
if a.json: json.dump(dict(rows=rows, holds=holds, results=R), open(a.json, 'w'))
sys.exit(1 if fails else 0)
