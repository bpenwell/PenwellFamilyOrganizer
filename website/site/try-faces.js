"use strict";
/* Looks for the same people in a few photos, inside the browser (try.html). Nothing here sends a photo, or anything found in one, anywhere: the only
   requests are for the files below, from our own site, and only after somebody said yes. It uses the same two open models as the app
   (familyphotos/faces.py): YuNet finds faces, SFace (the small int8 version) turns each into 128 numbers, and faces with similar numbers go together.
   The .bin files are packed (gzip) because CloudFront doesn't pack files this big by itself. Where they come from: assets/try/NOTICE.txt. */
window.TryFaces = (() => {
  const DIR = "/assets/try/", SIDE = 640, LEAST = 28, SURE = 0.82, ALIKE = 0.5;   // as in the app: MIN_FACE_PX, MIN_SCORE, GROUP_SIM
  const SPOTS = [[38.2946, 51.6963], [73.5318, 51.5014], [56.0252, 71.7366], [41.5493, 92.3655], [70.7299, 92.2041]];   // where SFace wants eyes, nose and mouth
  let finder, reader, loading;

  const script = (src) => new Promise((ok, no) => { const s = document.createElement("script"); s.src = src; s.onload = ok; s.onerror = () => no(new Error("load")); document.head.append(s); });
  async function unpacked(name, got) {
    const r = await fetch(DIR + name);
    if (!r.ok) throw new Error("load");
    const count = new TransformStream({ transform(part, out) { got(part.length); out.enqueue(part); } });
    return new Response(r.body.pipeThrough(count).pipeThrough(new DecompressionStream("gzip"))).arrayBuffer();
  }
  const TOTAL = 10150000;   // bytes of the three files, for the bar
  function load(progress) {
    return loading ||= (async () => {
      let sum = 0;
      const got = (n) => { sum += n; progress(Math.min(1, sum / TOTAL)); };
      const [wasm, find, read] = await Promise.all([unpacked("ort-wasm-simd.bin", got), unpacked("yunet.bin", got), unpacked("sface.bin", got), script(DIR + "ort.wasm.min.js")]);
      ort.env.wasm.numThreads = 1;
      ort.env.logLevel = "error";
      ort.env.wasm.wasmPaths = { "ort-wasm-simd.wasm": URL.createObjectURL(new Blob([wasm], { type: "application/wasm" })) };
      finder = await ort.InferenceSession.create(find, { executionProviders: ["wasm"], logSeverityLevel: 3 });
      reader = await ort.InferenceSession.create(read, { executionProviders: ["wasm"], logSeverityLevel: 3 });
    })().catch((e) => { loading = null; throw e; });
  }

  const canvas = (w, h) => Object.assign(document.createElement("canvas"), { width: w, height: h });
  const pen = (c) => c.getContext("2d", { willReadFrequently: true });
  // the picture as the models want it: one color after the other
  function colors(ctx, w, h, order) {
    const px = ctx.getImageData(0, 0, w, h).data, out = new Float32Array(3 * w * h), n = w * h;
    for (let i = 0; i < n; i++) for (let c = 0; c < 3; c++) out[c * n + i] = px[i * 4 + order[c]];
    return new ort.Tensor("float32", out, [1, 3, h, w]);
  }
  const over = (a, b) => {
    const w = Math.min(a.x + a.w, b.x + b.w) - Math.max(a.x, b.x), h = Math.min(a.y + a.h, b.y + b.h) - Math.max(a.y, b.y);
    return w > 0 && h > 0 ? w * h / (a.w * a.h + b.w * b.h - w * h) : 0;
  };
  async function find(pic) {
    const scale = SIDE / Math.max(pic.width, pic.height), c = canvas(SIDE, SIDE), ctx = pen(c);
    ctx.drawImage(pic, 0, 0, pic.width * scale, pic.height * scale);
    const o = await finder.run({ input: colors(ctx, SIDE, SIDE, [2, 1, 0]) }), seen = [];
    for (const s of [8, 16, 32]) {
      const cols = SIDE / s, cls = o["cls_" + s].data, obj = o["obj_" + s].data, box = o["bbox_" + s].data, kps = o["kps_" + s].data;
      for (let i = 0; i < cls.length; i++) {
        const score = Math.sqrt(Math.min(1, Math.max(0, cls[i])) * Math.min(1, Math.max(0, obj[i])));
        if (score < SURE) continue;
        const col = i % cols, row = Math.floor(i / cols), w = Math.exp(box[i * 4 + 2]) * s, h = Math.exp(box[i * 4 + 3]) * s;
        const f = { score, w, h, x: (col + box[i * 4]) * s - w / 2, y: (row + box[i * 4 + 1]) * s - h / 2, spots: [] };
        for (let k = 0; k < 5; k++) f.spots.push([(kps[i * 10 + k * 2] + col) * s / scale, (kps[i * 10 + k * 2 + 1] + row) * s / scale]);
        for (const k of ["x", "y", "w", "h"]) f[k] /= scale;
        seen.push(f);
      }
    }
    seen.sort((a, b) => b.score - a.score);
    return seen.filter((f, i) => Math.min(f.w, f.h) >= LEAST && !seen.slice(0, i).some((g) => !g.gone && over(f, g) > 0.3 && (f.gone = true)));
  }
  // turn, size and move the face so its eyes, nose and mouth are where the model expects them (least squares)
  function upright(pic, spots) {
    const mid = (p) => [0, 1].map((k) => p.reduce((s, q) => s + q[k], 0) / 5), from = mid(spots), to = mid(SPOTS);
    let a = 0, b = 0, d = 0;
    spots.forEach((p, i) => {
      const x = p[0] - from[0], y = p[1] - from[1], u = SPOTS[i][0] - to[0], v = SPOTS[i][1] - to[1];
      a += x * u + y * v; b += x * v - y * u; d += x * x + y * y;
    });
    a /= d; b /= d;
    const c = canvas(112, 112), ctx = pen(c);
    ctx.setTransform(a, b, -b, a, to[0] - a * from[0] + b * from[1], to[1] - b * from[0] - a * from[1]);
    ctx.drawImage(pic, 0, 0);
    return ctx;
  }
  async function read(pic, face) {
    const o = await reader.run({ [reader.inputNames[0]]: colors(upright(pic, face.spots), 112, 112, [0, 1, 2]) }), v = o[reader.outputNames[0]].data;
    const long = Math.hypot(...v);
    return Float32Array.from(v, (x) => x / long);
  }
  async function opened(file) {   // never bigger than it has to be, and the right way up
    const pic = await createImageBitmap(file, { imageOrientation: "from-image" }), k = Math.min(1, 1280 / Math.max(pic.width, pic.height));
    const c = canvas(Math.round(pic.width * k), Math.round(pic.height * k));
    pen(c).drawImage(pic, 0, 0, c.width, c.height);
    pic.close();
    return c;
  }
  async function look(file) {
    const pic = await opened(file), faces = await find(pic);
    for (const f of faces) f.code = await read(pic, f);
    return { pic, faces };
  }
  const alike = (a, b) => { let s = 0; for (let i = 0; i < a.length; i++) s += a[i] * b[i]; return s; };
  // Groups join while the two most alike are alike enough on average; two faces in one photo are never the same person.
  function group(photos) {
    let sets = photos.flatMap((p, n) => p.faces.map((f) => [{ n, f }]));
    for (;;) {
      let best = ALIKE, pair = null;
      for (let i = 0; i < sets.length; i++) for (let j = i + 1; j < sets.length; j++) {
        if (sets[i].some((a) => sets[j].some((b) => a.n === b.n))) continue;
        let s = 0;
        for (const a of sets[i]) for (const b of sets[j]) s += alike(a.f.code, b.f.code);
        s /= sets[i].length * sets[j].length;
        if (s > best) { best = s; pair = [i, j]; }
      }
      if (!pair) break;
      sets[pair[0]] = sets[pair[0]].concat(sets[pair[1]]);
      sets.splice(pair[1], 1);
    }
    return sets.filter((s) => s.length > 1).sort((a, b) => b.length - a.length);
  }
  const works = () => "DecompressionStream" in window && "createImageBitmap" in window && "WebAssembly" in window;
  return { load, look, group, alike, works };
})();
