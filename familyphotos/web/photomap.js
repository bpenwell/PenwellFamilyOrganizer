/* photomap.js: the map of the world on People › Places. Photos close together are one picture with a count; moving closer splits
   them up, and pressing one shows what is in it. The map (map/world.bin) and the names on it (/api/map/names) come with the app
   and are drawn here, so nothing about it is asked of the internet. Where each photo is: photomap.py.
   Loaded after app.js and uses its helpers ($, h, put, api, guard, icon, S, ...). Everything is in the map's own units: the world
   is a square of 2^20. Zoom is the usual one of web maps: at 0 the world is 256 pixels wide, each step doubles it. */
(function () {
  const WORLD = 1 << 20, BITS = 20, CLOSEST = 13, PIN = 54, SQUARES = 50;  // SQUARES: fewer than photomap.py's MOST_SQUARES
  const NEAR = 4.5;      // from this zoom on the exact coast is drawn instead of the light one
  const APART = 6.5;     // ... and photos that are only known by state or country are apart from the others
  const [LAND, LAKE, TOWN, ROAD, STATE, BORDER, DISPUTED] = [0, 1, 2, 3, 4, 5, 6];
  const M = { world: null, view: null, lib: null, names: {} };  // `view`: where the map was left, for coming back from the photos

  // what the filter chip in the Photos tab says
  window.spotName = (spot) => (spot === 'none' ? 'No place yet' : M.names[spot] || 'A spot on the map');

  async function world() {
    if (M.world) return M.world;
    const r = await fetch('/map/world.bin');
    if (!r.ok) throw new Error('The map couldn\'t be opened.');
    const buf = await r.arrayBuffer(), d = new DataView(buf), shapes = [[], []];
    let at = 8;
    const n = d.getUint32(at, true); at += 4;
    for (let i = 0; i < n; i++) {
      const s = { layer: d.getUint8(at + 1), zoom: d.getUint8(at + 2) / 10, at: at + 4, rings: d.getUint16(at + 4, true), path: null, x0: Infinity, y0: Infinity, x1: -Infinity, y1: -Infinity };
      const level = d.getUint8(at);
      at += 6;
      for (let k = 0; k < s.rings; k++) {
        let x = d.getInt32(at, true), y = d.getInt32(at + 4, true);
        const m = d.getUint32(at + 8, true);
        at += 12;
        for (let j = 0; ; j++) {
          if (x < s.x0) s.x0 = x; if (x > s.x1) s.x1 = x; if (y < s.y0) s.y0 = y; if (y > s.y1) s.y1 = y;
          if (j === m) break;
          x += d.getInt16(at, true); y += d.getInt16(at + 2, true); at += 4;
        }
      }
      shapes[level].push(s);
    }
    shapes.forEach((list) => list.sort((a, b) => a.layer - b.layer));
    M.world = { d, shapes };
    return M.world;
  }
  function pathOf(s) {
    if (s.path) return s.path;
    const d = M.world.d, p = new Path2D();
    let at = s.at + 2;
    for (let k = 0; k < s.rings; k++) {
      let x = d.getInt32(at, true), y = d.getInt32(at + 4, true);
      const m = d.getUint32(at + 8, true);
      at += 12;
      p.moveTo(x, y);
      for (let j = 0; j < m; j++) { x += d.getInt16(at, true); y += d.getInt16(at + 2, true); at += 4; p.lineTo(x, y); }
      if (s.layer <= TOWN) p.closePath();
    }
    return (s.path = p);
  }

  /* Which photos are one picture at a whole zoom: squares of 64 pixels, the fullest one first, which takes the ones around it
     whose photos are close by. `key` says which squares, and is the filter that opens exactly these photos. */
  function together(points, zoom) {
    const level = zoom + 2, down = BITS - level, reach = (PIN + 6) * WORLD / (256 * 2 ** zoom), out = [];
    for (const kind of zoom >= APART ? ['e', 'w'] : ['']) {
      const cells = new Map();
      for (const p of points) {
        if (kind && (kind === 'w') !== !!p[5]) continue;
        const cx = p[0] >> down, cy = p[1] >> down, k = `${cx}_${cy}`;
        let c = cells.get(k);
        if (!c) cells.set(k, c = { k, cx, cy, n: 0, sx: 0, sy: 0, top: p, parts: 0, x0: p[0], x1: p[0], y0: p[1], y1: p[1] });
        c.n += p[2]; c.sx += p[0] * p[2]; c.sy += p[1] * p[2]; c.parts++;
        if (p[2] > c.top[2]) c.top = p;
        c.x0 = Math.min(c.x0, p[0]); c.x1 = Math.max(c.x1, p[0]); c.y0 = Math.min(c.y0, p[1]); c.y1 = Math.max(c.y1, p[1]);
      }
      const taken = new Set(), made = [];
      const join = (g, o, squares) => {
        g.cells.push(...squares);
        g.n += o.n; g.sx += o.sx; g.sy += o.sy; g.parts += o.parts;
        g.x0 = Math.min(g.x0, o.x0); g.x1 = Math.max(g.x1, o.x1); g.y0 = Math.min(g.y0, o.y0); g.y1 = Math.max(g.y1, o.y1);
      };
      for (const c of [...cells.values()].sort((a, b) => b.n - a.n || (a.k < b.k ? -1 : 1))) {
        if (taken.has(c.k)) continue;
        taken.add(c.k);
        const g = { ...c, cells: [c.k], wide: kind === 'w' };
        for (let dx = -1; dx <= 1; dx++) for (let dy = -1; dy <= 1; dy++) {
          const o = cells.get(`${c.cx + dx}_${c.cy + dy}`);
          if (!o || taken.has(o.k) || Math.hypot(o.sx / o.n - c.sx / c.n, o.sy / o.n - c.sy / c.n) > reach) continue;
          taken.add(o.k);
          join(g, o, [o.k]);
        }
        // the middle of a picture moves as it takes others in: one that would lie over a fuller one now goes into it
        const under = made.find((m) => m.cells.length + g.cells.length <= SQUARES && Math.hypot(m.sx / m.n - g.sx / g.n, m.sy / m.n - g.sy / g.n) < reach * .85);
        if (under) join(under, g, g.cells); else made.push(g);
      }
      for (const g of made) {
        g.x = g.sx / g.n; g.y = g.sy / g.n;
        g.key = `${level}${kind}:${g.cells.sort().join(',')}`;
        out.push(g);
      }
    }
    return out;
  }
  const short = (n) => (n < 10000 ? n.toLocaleString() : n < 1e6 ? `${Math.floor(n / 1000)}k` : `${(n / 1e6).toFixed(1)}m`);

  // The map as one element. `places`: the family's named places; one with a `spot` is written on the map. start() once it's on the page.
  window.photoMap = function (places) {
    if (M.lib !== (S.lib && S.lib.id)) { M.view = null; M.names = {}; M.lib = S.lib && S.lib.id; }
    const canvas = h('canvas', { 'aria-hidden': 'true' }), pins = h('div', { class: 'pm-pins' });
    const card = h('section', { class: 'pm-card', hidden: true, 'aria-label': 'Photos at this spot' });
    const button = (pic, words, fn) => h('button', { title: words, 'aria-label': words, onclick: fn }, icon(pic));
    const box = h('div', { class: 'pm-box', tabindex: '0', role: 'application', 'aria-label': 'Map of your photos. Arrow keys move it, plus and minus zoom.' },
      canvas, pins,
      h('div', { class: 'pm-zoom' }, button('plus', 'Zoom in', () => zoomBy(1)), button('minus', 'Zoom out', () => zoomBy(-1)), button('expand', 'Show all your photos', () => fit(true))),
      h('div', { class: 'pm-from' }, 'Map: Natural Earth, GeoNames'), card);
    const line = h('p', { class: 'pm-line', role: 'status' }, 'Putting your photos on the map…');
    const el = h('section', { class: 'pm', 'aria-label': 'Photo map' },
      h('h2', {}, 'Photo map ', infoTip('A photo is on the map when the phone saved where it was taken, or when you tagged it with a place. The map is part of the app: nothing is sent over the internet.')),
      line, box);

    let W = 0, H = 0, view = M.view ? { ...M.view } : { x: WORLD / 2, y: WORLD * .4, z: 1 }, data = null, groups = new Map(), names = [], open = null, frame = 0, fly = 0;
    const shown = new Map();  // key → the picture on the page
    const alive = () => el.isConnected;
    const scale = (z = view.z) => 256 * 2 ** z / WORLD;
    const farthest = () => Math.max(0, Math.log2(Math.min(W, H * 1.5) / 256));
    const grouped = (zi) => { if (!groups.has(zi)) groups.set(zi, together(data ? data.points : [], zi)); return groups.get(zi); };
    const step = () => Math.max(0, Math.min(CLOSEST, Math.round(view.z)));

    function keepIn() {
      view.z = Math.max(farthest(), Math.min(CLOSEST, view.z));
      const half = (size) => Math.min(WORLD / 2, size / scale() / 2);
      view.x = Math.max(half(W), Math.min(WORLD - half(W), view.x));
      view.y = Math.max(half(H), Math.min(WORLD - half(H), view.y));
      M.view = { ...view };
    }
    function moved() { keepIn(); if (!frame) frame = requestAnimationFrame(() => { frame = 0; if (alive()) { placePins(); draw(); } }); askNames(); }
    const toX = (x) => (x - view.x) * scale() + W / 2, toY = (y) => (y - view.y) * scale() + H / 2;

    function draw() {
      const css = getComputedStyle(box), color = (k) => css.getPropertyValue(`--map-${k}`).trim(), dpr = window.devicePixelRatio || 1, g = canvas.getContext('2d');
      if (canvas.width !== Math.round(W * dpr) || canvas.height !== Math.round(H * dpr)) { canvas.width = Math.round(W * dpr); canvas.height = Math.round(H * dpr); }
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      g.fillStyle = color('water');
      g.fillRect(0, 0, W, H);
      if (!M.world) return;
      const k = scale(), x0 = view.x - W / 2 / k, x1 = view.x + W / 2 / k, y0 = view.y - H / 2 / k, y1 = view.y + H / 2 / k;
      g.setTransform(dpr * k, 0, 0, dpr * k, dpr * (W / 2 - view.x * k), dpr * (H / 2 - view.y * k));
      g.lineJoin = 'round';
      const look = { [LAND]: color('land'), [LAKE]: color('water'), [TOWN]: color('town'), [ROAD]: color('road'), [STATE]: color('state'), [BORDER]: color('border'), [DISPUTED]: color('border') };
      const wide = { [ROAD]: view.z > 8.5 ? 1.8 : 1, [STATE]: 1, [BORDER]: 1.5, [DISPUTED]: 1.2 };
      let layer = -1;
      for (const s of M.world.shapes[view.z < NEAR ? 0 : 1]) {
        if (s.x1 < x0 || s.x0 > x1 || s.y1 < y0 || s.y0 > y1 || s.zoom > view.z) continue;
        if (s.layer !== layer) {
          layer = s.layer;
          g.fillStyle = g.strokeStyle = look[layer];
          g.lineWidth = (wide[layer] || 1) / k;
          g.setLineDash(layer === DISPUTED ? [4 / k, 4 / k] : layer === STATE ? [5 / k, 2 / k] : []);
        }
        if (layer <= TOWN) g.fill(pathOf(s), 'evenodd'); else g.stroke(pathOf(s));
      }
      g.setLineDash([]);
      g.setTransform(dpr, 0, 0, dpr, 0, 0);
      words(g, color);
    }

    // The names, the most important first; one that would lie over another or over a picture is left out.
    function words(g, color) {
      const taken = [...shown.values()].map((p) => [p.sx - PIN / 2, p.sy - PIN / 2, p.sx + PIN / 2, p.sy + PIN / 2 + (p.word ? 16 : 0)]);
      g.textAlign = 'center'; g.textBaseline = 'middle'; g.lineJoin = 'round'; g.lineWidth = 3;
      const face = getComputedStyle(document.body).fontFamily;
      for (const [x, y, name, kind] of names) {
        const sx = toX(x), sy = toY(y), big = kind < 2, text = big ? name.toUpperCase() : name;
        if (sx < -40 || sx > W + 40 || sy < -10 || sy > H + 10) continue;
        g.font = kind === 0 ? `600 12px ${face}` : kind === 1 ? `600 11px ${face}` : kind === 3 ? `italic 12px ${face}` : `12px ${face}`;
        const dot = kind === 2, w = g.measureText(text).width / 2 + 4, ty = dot ? sy - 11 : sy, b = [sx - w, ty - 9, sx + w, ty + (dot ? 15 : 9)];
        if (taken.some((t) => t[0] < b[2] && t[2] > b[0] && t[1] < b[3] && t[3] > b[1])) continue;
        taken.push(b);
        g.strokeStyle = color('halo'); g.fillStyle = color(big ? 'wide-name' : kind === 3 ? 'nature-name' : 'name');
        g.strokeText(text, sx, ty); g.fillText(text, sx, ty);
        if (dot) { g.beginPath(); g.arc(sx, sy, 2.3, 0, 7); g.fill(); }
      }
    }
    let namesTimer = 0, namesTurn = 0;
    function askNames() {
      clearTimeout(namesTimer);
      namesTimer = setTimeout(async () => {
        if (!alive() || !W) return;
        const k = scale(), turn = ++namesTurn, x = W / k * .75, y = H / k * .75;  // a bit around it too, for the next small move
        const r = await apiRaw(`/api/map/names?${new URLSearchParams({ x0: view.x - x, x1: view.x + x, y0: view.y - y, y1: view.y + y, z: view.z.toFixed(2) })}`).catch(() => null);
        if (r && turn === namesTurn && alive()) { names = r.names; draw(); }
      }, 120);
    }

    function placePins() {
      const zi = step(), want = new Set(), called = new Map();
      const list = grouped(zi).filter((c) => { const x = toX(c.x), y = toY(c.y); return x > -PIN && x < W + PIN && y > -PIN && y < H + PIN; });
      // a place the family named is written under the picture it is in, the one with the most photos when there are
      // several. From far away only when it is most of what the picture stands for: half a country isn't the cabin
      for (const p of places) {
        if (!p.spot || !p.photos) continue;
        const down = BITS - zi - 2, cell = `${p.spot[0] >> down}_${p.spot[1] >> down}`, c = list.find((g) => !g.wide && g.cells.includes(cell));
        if (c && (view.z >= 7 || p.photos * 2 >= c.n) && !(called.has(c.key) && called.get(c.key).photos >= p.photos)) called.set(c.key, p);
      }
      for (const c of list) {
        want.add(c.key);
        let p = shown.get(c.key);
        const word = called.has(c.key) ? called.get(c.key).name : '';
        if (!p || p.word !== word) {
          if (p) p.el.remove();
          const label = `${plural(c.n, 'photo')}${word ? `, ${word}` : ''}${c.wide ? ', only the state or country is known' : ''}`;
          const b = h('button', { class: 'pm-pin' + (c.wide ? ' wide' : '') + (c.n > 999 ? ' many' : ''), title: label, 'aria-label': label, 'data-spot': c.key },
            h('img', { src: thumbSrc(c.top[3], c.top[4]), alt: '', decoding: 'async', draggable: 'false' }), h('span', { class: 'pm-n' }, short(c.n)), word ? h('span', { class: 'pm-word' }, word) : null);
          b.addEventListener('click', () => choose(c));
          b.addEventListener('dblclick', (e) => { e.stopPropagation(); closer(c); });
          pins.append(b);
          shown.set(c.key, p = { el: b, word });
        }
        p.sx = toX(c.x); p.sy = toY(c.y);
        p.el.style.transform = `translate(${p.sx - PIN / 2}px, ${p.sy - PIN / 2}px)`;
        p.el.classList.toggle('on', !!open && open.key === c.key);
      }
      for (const [k, p] of shown) if (!want.has(k)) { p.el.remove(); shown.delete(k); }
    }

    // ---- moving
    function go(to, still) {
      cancelAnimationFrame(fly);
      const from = { ...view }, began = performance.now(), long = 350;
      if (still || calm()) { Object.assign(view, to); moved(); return; }
      const tick = (now) => {
        if (!alive()) return;
        const t = Math.min(1, (now - began) / long), e = 1 - (1 - t) ** 3;
        view.z = from.z + (to.z - from.z) * e;
        // the middle moves with the zoom, so what somebody zooms in on stays where it is
        const a = 2 ** -from.z, b = 2 ** -to.z, part = Math.abs(a - b) < 1e-9 ? e : (a - 2 ** -view.z) / (a - b);
        view.x = from.x + (to.x - from.x) * part; view.y = from.y + (to.y - from.y) * part;
        moved();
        if (t < 1) fly = requestAnimationFrame(tick);
      };
      fly = requestAnimationFrame(tick);
    }
    function zoomAt(px, py, by, still) {
      const z = Math.max(farthest(), Math.min(CLOSEST, view.z + by)), k = scale(), k2 = scale(z);
      go({ z, x: view.x + (px - W / 2) * (1 / k - 1 / k2), y: view.y + (py - H / 2) * (1 / k - 1 / k2) }, still);
    }
    const zoomBy = (by) => zoomAt(W / 2, H / 2, by);
    function bounds(list, still, most = 9) {
      if (!list.length) return go({ x: WORLD / 2, y: WORLD * .4, z: farthest() }, still);
      let x0 = Infinity, x1 = -Infinity, y0 = Infinity, y1 = -Infinity;
      for (const b of list) { x0 = Math.min(x0, b[0]); y0 = Math.min(y0, b[1]); x1 = Math.max(x1, b[2]); y1 = Math.max(y1, b[3]); }
      const z = Math.min(most, Math.log2(Math.min((W - 110) / Math.max(1, x1 - x0), (H - 110) / Math.max(1, y1 - y0)) * WORLD / 256));
      return go({ x: (x0 + x1) / 2, y: (y0 + y1) / 2, z: Math.max(farthest(), z) }, still);
    }
    const fit = (anim) => bounds((data ? data.points : []).map((p) => [p[0], p[1], p[0], p[1]]), !anim);
    function closer(c) {
      close();
      if (c.parts < 2 || c.x1 - c.x0 + c.y1 - c.y0 < 4) return go({ x: c.x, y: c.y, z: Math.min(CLOSEST, Math.max(view.z + 2, 9)) });
      return bounds([[c.x0, c.y0, c.x1, c.y1]], false, CLOSEST);
    }

    // ---- one spot: what is in it
    function close() { if (!open) return; open = null; card.hidden = true; placePins(); }
    async function choose(c) {
      open = c; card.hidden = false;
      placePins();
      const mine = open, x = h('button', { class: 'pm-close', title: 'Close', 'aria-label': 'Close', onclick: () => { close(); box.focus({ preventScroll: true }); } }, icon('close'));
      put(card, x, h('h3', {}, plural(c.n, 'photo')), h('p', { class: 'muted small' }, 'Loading…'));
      const [r, list] = await Promise.all([guard(() => api(`/api/map/spot?spot=${encodeURIComponent(c.key)}`)),
        apiRaw(`/api/photos?${new URLSearchParams({ spot: c.key, nodocs: 1, limit: 9, order: 'favorites' })}`).catch(() => null)]);
      if (open !== mine || !alive()) return;
      if (!r) return void put(card, x, h('p', {}, 'These photos couldn\'t be loaded. Try again.'));
      const title = r.name || 'In this area';
      M.names[c.key] = title;
      const items = (list && list.items) || [];
      put(card, x, h('h3', {}, title),
        h('p', { class: 'muted small' }, plural(r.total, 'photo'), r.years.length ? ` · ${[...new Set(r.years)].join(' to ')}` : ''),
        h('div', { class: 'pm-photos' }, items.map((it, i) => h('button', { title: it.taken_at ? fmtDate(it.taken_at) : 'Unknown date', 'aria-label': `Open photo ${i + 1}`, onclick: () => openViewerList(items, i) },
          h('img', { src: thumbSrc(it.id, it.thumb), alt: '' }), it.kind === 'video' ? icon('play', 'pm-play') : null))),
        h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => see(c.key) }, r.total === 1 ? 'See this photo' : `See all ${r.total.toLocaleString()} photos`),
          c.parts > 1 && view.z < CLOSEST ? h('button', { onclick: () => closer(c) }, 'Zoom in here') : null),
        r.places.length > 1 || (r.places.length && r.places[0].n < r.total) ? h('div', { class: 'pm-places' }, r.places.map((p) => h('button', { class: 'chip', title: p.path.split('/').join(' › '), onclick: () => see(c.key, p) }, p.name, h('span', { class: 'muted' }, ` ${p.n.toLocaleString()}`)))) : null);
    }
    function see(spot, place) {
      resetFilterOnly(); S.q = ''; S.f.spot = spot;
      if (place) { S.f.tag = [String(place.id)]; S.tagNames[place.id] = place.name; }
      S.view = 'photos'; window.scrollTo(0, 0); showLibrary();
    }

    // ---- hands: drag, wheel, two fingers, keys
    const fingers = new Map();
    let dragged = false, was = null;
    const onMap = (e) => !e.target.closest('.pm-card, .pm-zoom');
    const middle = () => { const f = [...fingers.values()], b = box.getBoundingClientRect(); const x = f.reduce((s, p) => s + p.x, 0) / f.length - b.left, y = f.reduce((s, p) => s + p.y, 0) / f.length - b.top;
      return { x, y, far: f.length > 1 ? Math.hypot(f[0].x - f[1].x, f[0].y - f[1].y) : 0 }; };
    box.addEventListener('pointerdown', (e) => {
      if (!onMap(e) || e.button > 0) return;
      cancelAnimationFrame(fly);
      if (!fingers.size) dragged = false;
      fingers.set(e.pointerId, { x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY });
      was = middle();
    });
    box.addEventListener('pointermove', (e) => {
      const f = fingers.get(e.pointerId);
      if (!f) return;
      f.x = e.clientX; f.y = e.clientY;
      if (!dragged && fingers.size < 2 && Math.hypot(f.x - f.x0, f.y - f.y0) < 5) return;
      if (!dragged) { dragged = true; box.classList.add('dragging'); for (const id of fingers.keys()) try { box.setPointerCapture(id); } catch { /* it's gone already */ } }
      const at = middle();
      view.x -= (at.x - was.x) / scale(); view.y -= (at.y - was.y) / scale();
      if (at.far && was.far) zoomAt(at.x, at.y, Math.log2(at.far / was.far), true); else moved();
      was = at;
    });
    const up = (e) => { if (!fingers.delete(e.pointerId)) return; if (fingers.size) was = middle(); else box.classList.remove('dragging'); };
    box.addEventListener('pointerup', up);
    box.addEventListener('pointercancel', up);
    box.addEventListener('click', (e) => {  // the end of a drag isn't a press
      if (dragged && onMap(e)) { e.stopPropagation(); e.preventDefault(); dragged = false; } else if (e.target === canvas || e.target === pins) close();
    }, true);
    box.addEventListener('dblclick', (e) => { if (!onMap(e)) return; const b = box.getBoundingClientRect(); zoomAt(e.clientX - b.left, e.clientY - b.top, 1); });
    box.addEventListener('wheel', (e) => {
      if (!onMap(e) || (e.deltaY > 0 && view.z <= farthest() + .01)) return;  // all the way out: the page scrolls on
      e.preventDefault();
      cancelAnimationFrame(fly);
      const b = box.getBoundingClientRect(), by = -e.deltaY * (e.deltaMode ? .1 : .0025) * (e.ctrlKey ? 3 : 1);
      zoomAt(e.clientX - b.left, e.clientY - b.top, Math.max(-1, Math.min(1, by)), true);
    }, { passive: false });
    box.addEventListener('keydown', (e) => {
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      if (e.key === 'Escape' && open) { e.stopPropagation(); close(); return; }
      const by = { ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1] }[e.key];
      if (by && !e.target.closest('.pm-card')) go({ x: view.x + by[0] * 120 / scale(), y: view.y + by[1] * 120 / scale(), z: view.z });
      else if (e.key === '+' || e.key === '=') zoomBy(1);
      else if (e.key === '-') zoomBy(-1);
      else return;
      e.preventDefault(); e.stopPropagation();
    });

    async function start() {
      const size = () => { const first = !W; W = box.clientWidth; H = box.clientHeight; if (W && (data || !first)) moved(); };
      size();
      new ResizeObserver(size).observe(box);
      const theme = new MutationObserver(() => { if (!alive()) theme.disconnect(); else draw(); });
      theme.observe(document.documentElement, { attributes: true });
      world().then(() => { if (alive()) draw(); }).catch(() => { if (alive()) toast('The map couldn\'t be drawn. Your photos are fine.'); });
      data = await guard(() => api('/api/map'));
      if (!alive()) return;
      groups = new Map();
      if (!data) { put(line, 'Your photos couldn\'t be put on the map. Open this page again to try once more.'); return; }
      const rest = data.nowhere ? h('button', { class: 'link', onclick: () => see('none') }, `${plural(data.nowhere, 'photo')} with no place yet`) : null;
      put(line, data.on_map ? `${plural(data.on_map, 'photo')} on the map` : 'None of your photos has a place yet. Select some in Photos and press "This is…" to say where they were taken.', rest ? [data.on_map ? ' · ' : ' ', rest] : null);
      if (M.view) moved(); else fit(false);
    }
    return { el, start, show: (p) => { close(); el.scrollIntoView({ block: 'start', behavior: calm() ? 'auto' : 'smooth' }); go({ x: p.spot[0], y: p.spot[1], z: Math.max(view.z, 9) }); } };
  };
  window.photoMap.together = together;  // for the tests
})();
