// Height-slice marching for tools/terrain.py --method slices ("relief mapping").
// The height map is cut into horizontal slices; for each pixel the view ray steps down from the top slice until the
// ground is at or above the slice, then bisects between the last two slices so the steps don't show (refine 0 keeps
// them, a terraced contour-model look). No mesh: detail comes straight from the height grid.
// Pixels already hit by an earlier (more detailed) layer are skipped, and that layer's box can be excluded so a
// coarser layer never answers inside it. Depth goes to zb as 1/view-depth, so terrain_raster.c's finish() adds sky
// and haze the same way for both methods.
// gcc -O3 -march=native -ffast-math -fopenmp -shared -fPIC terrain_march.c -o terrain_march.so
#include <math.h>
#include <omp.h>

typedef struct { const float *g; int gw, gh; float ox, oz, kpp, gx, gy, ex0, ez0, ex1, ez1; } Layer;

static inline float ground(const Layer *L, float wx, float wz) {      // exaggerated height (km) at world x, z
  if (wx > L->ex0 && wx < L->ex1 && wz > L->ez0 && wz < L->ez1) return -1e9f;   // inside the excluded box: air
  float x = (wx - L->ox) / L->kpp * L->gx, y = (wz - L->oz) / L->kpp * L->gy;
  if (x < 0 || y < 0 || x > L->gw - 1.001f || y > L->gh - 1.001f) return -1e9f;
  int i = (int)x, j = (int)y; float u = x - i, v = y - j; const float *p = L->g + j * L->gw + i;
  return (p[0] * (1 - u) + p[1] * u) * (1 - v) + (p[L->gw] * (1 - u) + p[L->gw + 1] * u) * v;
}

// ray parameter where a ray starting inside the box [x0, x1] x [z0, z1] leaves it
static inline float exit_t(float ex, float ez, float dx, float dz, float x0, float z0, float x1, float z1) {
  float tx = dx > 1e-9f ? (x1 - ex) / dx : dx < -1e-9f ? (x0 - ex) / dx : 1e30f;
  float tz = dz > 1e-9f ? (z1 - ez) / dz : dz < -1e-9f ? (z0 - ez) / dz : 1e30f;
  return tx < tz ? tx : tz;
}

// eye, fwd, right, up: camera (fwd unit length); foc: focal length in pixels.
// g: gw x gh heights over the texture; (ox, oz): world km of texture pixel (0, 0); kpp: km per texture pixel.
// ex0..ez1: world box treated as air (ex0 >= ex1: none). out RGB and zb are shared by all layers.
int march(int W, int H, const float *eye, const float *fwd, const float *right, const float *up, float foc,
          const float *g, int gw, int gh, float hmin, float hmax, float ox, float oz, float kpp,
          const unsigned char *tex, int TW, int TH, int nslices, int nrefine,
          float ex0, float ez0, float ex1, float ez1, unsigned char *out, float *zb) {
  Layer L = { g, gw, gh, ox, oz, kpp, (float)(gw - 1) / TW, (float)(gh - 1) / TH, ex0, ez0, ex1, ez1 };
  if (nslices < 1) nslices = 1;
  int hits = 0;
  #pragma omp parallel for schedule(dynamic, 8) reduction(+:hits)
  for (int y = 0; y < H; y++) {
    for (int x = 0; x < W; x++) {
      int i = y * W + x;
      if (zb[i] > 0) continue;                                             // a more detailed layer already hit
      float a = (x + 0.5f - W * 0.5f) / foc, b = (H * 0.5f - y - 0.5f) / foc;
      // ray d = fwd + a*right + b*up: its fwd component is 1, so the ray parameter t is the view depth
      float dx = fwd[0] + a * right[0] + b * up[0], dy = fwd[1] + a * right[1] + b * up[1], dz = fwd[2] + a * right[2] + b * up[2];
      if (dy >= -1e-6f) continue;                                          // at or above the horizon: sky
      // only march where the ray is over this layer and outside the excluded box (eye inside both boxes)
      float tlo = 0, thi = exit_t(eye[0], eye[2], dx, dz, ox, oz, ox + TW * kpp, oz + TH * kpp);
      if (ex0 < ex1 && eye[0] > ex0 && eye[0] < ex1 && eye[2] > ez0 && eye[2] < ez1) tlo = exit_t(eye[0], eye[2], dx, dz, ex0, ez0, ex1, ez1);
      if (thi <= tlo) continue;
      float prev = hmax; int found = 0; float hit = 0;
      for (int k = 0; k <= nslices; k++) {
        float h = hmax - (hmax - hmin) * k / nslices;
        float t = (h - eye[1]) / dy;
        if (t <= tlo) { prev = h; continue; }                               // above the eye, or still in the excluded box
        if (t > thi) break;                                                  // past this layer's edge: leave it to the next
        if (ground(&L, eye[0] + t * dx, eye[2] + t * dz) >= h) {
          float hi = prev, lo = h;
          for (int r = 0; r < nrefine; r++) {
            float m = 0.5f * (hi + lo), tm = (m - eye[1]) / dy;
            if (tm > 0 && ground(&L, eye[0] + tm * dx, eye[2] + tm * dz) >= m) lo = m; else hi = m;
          }
          hit = nrefine ? 0.5f * (hi + lo) : h; found = 1; break;
        }
        prev = h;
      }
      if (!found) continue;
      float t = (hit - eye[1]) / dy;
      float u = (eye[0] + t * dx - ox) / kpp, v = (eye[2] + t * dz - oz) / kpp;
      if (u < 0) u = 0; if (v < 0) v = 0; if (u > TW - 1.001f) u = TW - 1.001f; if (v > TH - 1.001f) v = TH - 1.001f;
      int iu = (int)u, iv = (int)v; float fu = u - iu, fv = v - iv;
      const unsigned char *p = tex + 4 * (iv * TW + iu), *p2 = p + 4 * TW;
      unsigned char *o = out + 3 * i;
      for (int c = 0; c < 3; c++) {
        float top = p[c] + (p[c + 4] - p[c]) * fu, bot = p2[c] + (p2[c + 4] - p2[c]) * fu;
        o[c] = (unsigned char)(top + (bot - top) * fv + 0.5f);
      }
      zb[i] = 1.0f / t; hits++;
    }
  }
  return hits;
}
