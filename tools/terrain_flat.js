// Native MapLibre draws one flat, north-up, untilted map image for tools/terrain.py (labels left out: text draped
// over hillsides smears). Usage: node terrain_flat.js cfg.json
// cfg: {node_modules, style_url, center: [lon, lat], zoom, width, height, out, cache, ua}
const C = JSON.parse(require('fs').readFileSync(process.argv[2]));
const mbgl = require(C.node_modules + '/@maplibre/maplibre-gl-native');
const fs = require('fs'), path = require('path'), https = require('https'), crypto = require('crypto');
fs.mkdirSync(C.cache, { recursive: true });
let net = 0;
function get(url) {   // same sha1(URL) disk cache idea as routevid3.py's worker
  const f = path.join(C.cache, crypto.createHash('sha1').update(url).digest('hex'));
  if (fs.existsSync(f)) return Promise.resolve({ data: fs.readFileSync(f) });
  net++;
  return new Promise((res, rej) => {
    const go = (n) => https.get(url, { headers: { 'User-Agent': C.ua } }, (r) => {
      const b = []; r.on('data', (d) => b.push(d)); r.on('end', () => {
        const data = Buffer.concat(b);
        if (r.statusCode === 200) { fs.writeFileSync(f, data); res({ data }); }
        else if (r.statusCode === 204 || r.statusCode === 404) res({ data: Buffer.alloc(0) });
        else if (n > 0) setTimeout(() => go(n - 1), 1500); else rej(new Error('HTTP ' + r.statusCode + ' ' + url));
      });
    }).on('error', (e) => (n > 0 ? setTimeout(() => go(n - 1), 1500) : rej(e)));
    go(3);
  });
}
(async () => {
  const style = JSON.parse((await get(C.style_url)).data.toString());
  style.layers = style.layers.filter((l) => l.type !== 'symbol');
  const map = new mbgl.Map({ request: (r, cb) => get(r.url).then((x) => cb(null, x)).catch((e) => cb(e)), ratio: 1 });
  map.load(style);
  const t0 = Date.now();
  const buf = await new Promise((res, rej) => map.render({ zoom: C.zoom, center: C.center, width: C.width, height: C.height, bearing: 0, pitch: 0 },
    (e, b) => (e ? rej(e) : res(b))));
  fs.writeFileSync(C.out, buf);
  console.log(JSON.stringify({ ms: Date.now() - t0, net }));
  map.release();
})().catch((e) => { console.error(e.message || e); process.exit(1); });
