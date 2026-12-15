"""Find places where a route doubles back on itself: off at an exit, round a side road, back on at the same place.

A via given as a town can pull the router off the highway (the corridor points are taken from a first route that
drove into the town): Front Royal, VA put a 3-mile loop through VA-79, VA-55 and a church drive into a Woodbridge to
Las Vegas trip, and the turn list hid it behind "Turn left to stay on I-66". Normal driving never comes back within
about 100 m of a spot it passed 0.4-6 miles earlier; loop ramps of a cloverleaf are shorter than that.
"""
import math
import numpy as np


def find_doublebacks(lon, lat, cum_mi, near_m=100.0, min_mi=0.4, max_mi=6.0):
    """lon, lat: route points; cum_mi: miles along the route at each point. Returns [(mile_out, mile_back), ...],
    one entry per loop (merged when they overlap)."""
    lon, lat, cum = (np.asarray(v, float) for v in (lon, lat, cum_mi))
    if len(lon) < 3: return []
    # resample every ~25 m so long straight segments can't hide a crossing between their end points
    step = 25 / 1609.344
    m = np.arange(0, cum[-1], step)
    x = np.interp(m, cum, lon) * 111320 * math.cos(math.radians(float(np.mean(lat))))
    y = np.interp(m, cum, lat) * 110540
    cell = near_m
    grid = {}
    for i, (a, b) in enumerate(zip((x // cell).astype(int), (y // cell).astype(int))):
        grid.setdefault((a, b), []).append(i)
    hits = []
    for (a, b), idx in grid.items():
        cand = [j for da in (-1, 0, 1) for db in (-1, 0, 1) for j in grid.get((a + da, b + db), ())]
        for i in idx:
            for j in cand:
                if j <= i: continue
                gap = m[j] - m[i]
                if min_mi <= gap <= max_mi and (x[i] - x[j]) ** 2 + (y[i] - y[j]) ** 2 <= near_m ** 2:
                    hits.append((m[i], m[j]))
    hits.sort()
    loops = []
    for a, b in hits:
        if loops and a <= loops[-1][1]: loops[-1] = (loops[-1][0], max(loops[-1][1], b))
        else: loops.append((a, b))
    return [(round(a, 1), round(b, 1)) for a, b in loops]
