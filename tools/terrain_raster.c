// Textured-terrain rasterizer for tools/terrain.py: the core of a software renderer and nothing else
// (edge functions, 1/w depth buffer, perspective-correct u/w v/w, bilinear texels; ideas as in cpu3d,
// github.com/alparn/cpu3d). The map image already carries its colours and hill shading, so there is no lighting.
// OpenMP threads split the screen into horizontal bands. terrain.py compiles it on first use:
// gcc -O3 -march=native -ffast-math -fopenmp -shared -fPIC terrain_raster.c -o terrain_raster.so
#include <math.h>
#include <string.h>
#include <omp.h>

static inline float edge(float ax, float ay, float bx, float by, float px, float py) {
  return (bx - ax) * (py - ay) - (by - ay) * (px - ax);
}

// sx, sy: screen position; iw: 1/w (0 = behind camera, skip); uw, vw: u/w, v/w (u, v in texels)
// out: RGB bytes; zb: 1/w depth (0 = empty). Draw several layers into the same buffers.
void raster(int W, int H, int ntri, const int *idx, const float *sx, const float *sy, const float *iw,
            const float *uw, const float *vw, const unsigned char *tex, int TW, int TH,
            unsigned char *out, float *zb, int *drawn) {
  int total = 0;
  #pragma omp parallel reduction(+:total)
  {
    int nt = omp_get_num_threads(), id = omp_get_thread_num();
    int y0 = H * id / nt, y1 = H * (id + 1) / nt;
    for (int t = 0; t < ntri; t++) {
      int a = idx[3 * t], b = idx[3 * t + 1], c = idx[3 * t + 2];
      if (iw[a] <= 0 || iw[b] <= 0 || iw[c] <= 0) continue;            // touches the near plane: off screen here
      float ax = sx[a], ay = sy[a], bx = sx[b], by = sy[b], cx = sx[c], cy = sy[c];
      float area = edge(ax, ay, bx, by, cx, cy);
      if (area >= 0) continue;                                          // back face (screen y points down)
      int minx = (int)floorf(fminf(ax, fminf(bx, cx))), maxx = (int)ceilf(fmaxf(ax, fmaxf(bx, cx)));
      int miny = (int)floorf(fminf(ay, fminf(by, cy))), maxy = (int)ceilf(fmaxf(ay, fmaxf(by, cy)));
      if (minx < 0) minx = 0; if (maxx > W - 1) maxx = W - 1;
      if (miny < y0) miny = y0; if (maxy > y1 - 1) maxy = y1 - 1;
      if (minx > maxx || miny > maxy) continue;
      float inv = 1.0f / area;
      // planes over the screen: value = base + dx * x + dy * y (once per triangle)
      float w0x = -(cy - by) * inv, w0y = (cx - bx) * inv;              // weights of a, b, c as linear functions
      float w1x = -(ay - cy) * inv, w1y = (ax - cx) * inv;
      float w2x = -(by - ay) * inv, w2y = (bx - ax) * inv;
      float px0 = minx + 0.5f, py0 = miny + 0.5f;
      float e0 = edge(bx, by, cx, cy, px0, py0) * inv, e1 = edge(cx, cy, ax, ay, px0, py0) * inv, e2 = edge(ax, ay, bx, by, px0, py0) * inv;
      float iz_a = iw[a], iz_b = iw[b], iz_c = iw[c];
      if (id == 0) total++;
      for (int y = miny; y <= maxy; y++) {
        float l0 = e0, l1 = e1, l2 = e2;
        unsigned char *o = out + 3 * (y * W + minx); float *z = zb + y * W + minx;
        for (int x = minx; x <= maxx; x++, o += 3, z++) {
          if (l0 >= 0 && l1 >= 0 && l2 >= 0) {
            float q = l0 * iz_a + l1 * iz_b + l2 * iz_c;
            if (q > *z) {
              *z = q;
              float rq = 1.0f / q;
              float u = (l0 * uw[a] + l1 * uw[b] + l2 * uw[c]) * rq, v = (l0 * vw[a] + l1 * vw[b] + l2 * vw[c]) * rq;
              // bilinear texel fetch
              if (u < 0) u = 0; if (v < 0) v = 0; if (u > TW - 1.001f) u = TW - 1.001f; if (v > TH - 1.001f) v = TH - 1.001f;
              int iu = (int)u, iv = (int)v; float fu = u - iu, fv = v - iv;
              const unsigned char *p = tex + 4 * (iv * TW + iu), *p2 = p + 4 * TW;
              for (int k = 0; k < 3; k++) {
                float top = p[k] + (p[k + 4] - p[k]) * fu, bot = p2[k] + (p2[k + 4] - p2[k]) * fu;
                o[k] = (unsigned char)(top + (bot - top) * fv + 0.5f);
              }
            }
          }
          l0 += w0x; l1 += w1x; l2 += w2x;
        }
        e0 += w0y; e1 += w1y; e2 += w2y;
      }
    }
  }
  *drawn = total;
}

// sky gradient where nothing was drawn, distance haze where something was
void finish(int W, int H, unsigned char *out, const float *zb, const unsigned char *top, const unsigned char *bot,
            float fog_near, float fog_far) {
  #pragma omp parallel for
  for (int y = 0; y < H; y++) {
    float t = (float)y / (H - 1); unsigned char sky[3];
    for (int k = 0; k < 3; k++) sky[k] = (unsigned char)(top[k] + (bot[k] - top[k]) * t);
    for (int x = 0; x < W; x++) {
      int i = y * W + x; unsigned char *o = out + 3 * i;
      if (zb[i] <= 0) { o[0] = sky[0]; o[1] = sky[1]; o[2] = sky[2]; continue; }
      float d = 1.0f / zb[i], f = (d - fog_near) / (fog_far - fog_near);
      if (f <= 0) continue; if (f > 1) f = 1; f *= f;
      for (int k = 0; k < 3; k++) o[k] = (unsigned char)(o[k] + (bot[k] - o[k]) * f);
    }
  }
}
