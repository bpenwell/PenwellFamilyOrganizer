/* peoplemap.js: People › People map. One connected drawing: every group (circles.py) is an island of its own color, and
 * how far apart two islands are says how close the groups are (`bonds`: relationships somebody entered, then the photos
 * they share). Inside a group people stand close, with lines for who belongs with whom; between groups there is one line,
 * thicker the closer they are. Loaded after people.js and uses its helpers and those of app.js. */
(function () {
  const HUES = ['#c4622d', '#3f7fb0', '#5b8c5a', '#a8568a', '#c9992b', '#6f66b3', '#3a9188', '#b8473f'];
  const LINK_BACK = { parent: 'child', child: 'parent', grandparent: 'grandchild', grandchild: 'grandparent', 'aunt/uncle': 'niece/nephew', 'niece/nephew': 'aunt/uncle' };
  const NEAR = 58, FAR = 400;  // the room between the closest two groups, and between two that hardly have anything together
  const SHORE = 26;  // how far an island reaches around its people
  const BACK = 1.8;  // how much bigger a group's name gets, while the map is small
  const key = (n) => n.trim().toLowerCase();
  let kept = null;  // who was looked at, and how near, while their details were open

  const joinNames = (names) => names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
  function coupleName(names) {  // "Sam and Alex Sample" when they share a last name
    const parts = names.map((n) => n.trim().split(/\s+/));
    const last = parts[0] && parts[0][parts[0].length - 1];
    return names.length > 1 && parts.every((p) => p.length > 1 && p[p.length - 1] === last) ? `${joinNames(parts.map((p) => p.slice(0, -1).join(' ')))} ${last}` : joinNames(names);
  }
  const titleNames = (names) => names.length > 3 ? `${names.slice(0, 2).join(', ')} and ${names.length - 2} others` : joinNames(names);

  // ------------------------------------------------ where everybody goes
  // Moves boxes ({x, y, w, h}, x and y in the middle) apart until there is `gap` between every two of them.
  function apart(boxes, gap) {
    for (let pass = 0; pass < 400; pass++) {
      let hit = false;
      for (let i = 0; i < boxes.length; i++) for (let j = i + 1; j < boxes.length; j++) {
        const a = boxes[i], b = boxes[j], dx = b.x - a.x, dy = b.y - a.y;
        const ox = (a.w + b.w) / 2 + gap - Math.abs(dx), oy = (a.h + b.h) / 2 + gap - Math.abs(dy);
        if (ox <= 0.5 || oy <= 0.5) continue;
        hit = true;
        if (ox < oy) { const s = (dx < 0 ? -ox : ox) / 2; a.x -= s; b.x += s; } else { const s = (dy < 0 ? -oy : oy) / 2; a.y -= s; b.y += s; }
      }
      if (!hit) return;
    }
  }

  // The people of one group around 0,0: a home as a small family tree, a circle around the one in the most photos,
  // people who only have somebody else in common in rows.
  function inside(g, box) {
    const all = g.people.map(box);
    const rows = (list, most, y) => {
      for (let i = 0; i < list.length; i += most) {
        const row = list.slice(i, i + most), high = Math.max(...row.map((b) => b.h));
        let x = -row.reduce((n, b) => n + b.w + 14, -14) / 2;
        for (const b of row) { b.x = x + b.w / 2; b.y = y + high - b.h / 2; x += b.w + 14; }
        y += high + 16;
      }
      return y;
    };
    if (g.kind === 'family') {
      const heads = all.slice(0, g.heads.length), kids = all.slice(g.heads.length);
      const y = heads.length ? rows(heads, 6, 0) + 26 : 0;
      rows(kids, kids.length > 8 ? 5 : kids.length > 4 ? Math.ceil(kids.length / 2) : 4, y);
    } else if (g.kind === 'circle' && all.length > 2 && all.length < 16) {
      const W = Math.max(...all.map((b) => b.w)), H = Math.max(...all.map((b) => b.h));
      // the ones in the most photos in the middle: nobody, one or three, and the rest in one ring around them
      const core = all.length < 5 ? 0 : all.length < 10 ? 1 : 3, n = all.length - core;
      const around = (list, r) => list.forEach((b, i) => {
        const turn = -Math.PI / 2 + i * 2 * Math.PI / list.length;
        b.x = Math.cos(turn) * r * (W + 14); b.y = Math.sin(turn) * r * (H + 4);
      });
      around(all.slice(0, core), core > 1 ? 0.62 : 0);
      around(all.slice(core), Math.max(core ? (core > 1 ? 1.5 : 1) : 0.6, n / 6.2));
      apart(all, 8);
    } else rows(all, all.length < 4 ? 3 : Math.ceil(Math.sqrt(all.length * 1.7)), 0);
    return all;
  }

  // Where the middle of every group goes. The room two groups should have between them follows from how close they are;
  // two that have nothing together are as far apart as the way over the groups between them.
  const room = (close) => NEAR + (FAR - NEAR) * Math.pow(1 - Math.min(1, close), 1.4);
  function sea(groups, bonds, wide) {
    const n = groups.length, reach = groups.map((g) => (g.w + g.h) / 4);
    const want = groups.map((_, i) => groups.map((__, j) => (i === j ? 0 : Infinity)));
    const direct = (b) => reach[b.a] + reach[b.b] + room(b.close);
    for (const b of bonds) want[b.a][b.b] = want[b.b][b.a] = direct(b);
    for (let k = 0; k < n; k++) for (let i = 0; i < n; i++) for (let j = 0; j < n; j++) if (want[i][k] + want[k][j] < want[i][j]) want[i][j] = want[i][k] + want[k][j];
    // a line that says something new: the closest way between the two, or a relationship
    bonds.forEach((b) => { b.shown = !!b.kind || direct(b) <= want[b.a][b.b] * 1.02; });
    const linked = groups.map((_, i) => i).filter((i) => bonds.some((b) => b.a === i || b.b === i));
    const loose = groups.map((_, i) => i).filter((i) => !linked.includes(i));
    const m = linked.length;
    const longest = Math.max(0, ...linked.flatMap((i) => linked.map((j) => want[i][j])).filter(isFinite));
    const goal = linked.map((i) => linked.map((j) => (isFinite(want[i][j]) ? want[i][j] : longest * 1.1)));

    let best = null;
    for (let start = 0; start < 6 && m > 1; start++) {
      const x = [], y = [];
      for (let i = 0; i < m; i++) { const t = i * (2.4 + start * 0.37) + start, r = 60 * Math.sqrt(i + 1); x.push(Math.cos(t) * r); y.push(Math.sin(t) * r); }
      let off = 0;
      for (let step = 0; step < 220; step++) {  // stress majorization, one group after the other
        off = 0;
        for (let i = 0; i < m; i++) {
          let sx = 0, sy = 0, sw = 0;
          for (let j = 0; j < m; j++) {
            if (j === i) continue;
            const dx = x[i] - x[j], dy = y[i] - y[j], d = Math.hypot(dx, dy) || 0.01, w = 1 / (goal[i][j] * goal[i][j]);
            sx += w * (x[j] + dx / d * goal[i][j]); sy += w * (y[j] + dy / d * goal[i][j]); sw += w;
            off += w * (d - goal[i][j]) ** 2;
          }
          x[i] = sx / sw; y[i] = sy / sw;
        }
      }
      if (!best || off < best.off - 1e-6) best = { off, x, y };
    }
    if (!best) best = { x: linked.map(() => 0), y: linked.map(() => 0) };

    // turned and mirrored so that it fills the window best, with the older generations on top
    let pose = null;
    for (let k = 0; k < 48; k++) {
      const t = (k % 24) * Math.PI / 12, flip = k < 24 ? 1 : -1, c = Math.cos(t), s = Math.sin(t);
      const put = linked.map((g, i) => ({ g, x: flip * best.x[i] * c - best.y[i] * s, y: flip * best.x[i] * s + best.y[i] * c, w: groups[g].w, h: groups[g].h }));
      const w = Math.max(...put.map((p) => p.x + p.w / 2)) - Math.min(...put.map((p) => p.x - p.w / 2)), h = Math.max(...put.map((p) => p.y + p.h / 2)) - Math.min(...put.map((p) => p.y - p.h / 2));
      let right = 0, all = 0;
      for (const p of put) for (const q of put) {
        const a = groups[p.g].g, b = groups[q.g].g;
        if (a.kind === 'family' && b.kind === 'family' && a.tree === b.tree && a.up > b.up) { all++; right += Math.min(0.8, (q.y - p.y) / (Math.hypot(p.x - q.x, p.y - q.y) || 1)); }
      }
      const score = Math.min(wide / w, 1 / h) * 1000 * (1 + (all ? 1.1 * Math.max(-0.5, right / all) : 0));
      if (!pose || score > pose.score + 1e-9) pose = { score, put };
    }
    const put = pose && m ? pose.put : [];
    const lean = Math.sqrt(Math.max(1, Math.min(1.8, wide)));  // a wide window: a little more room sideways, a little less up and down
    put.forEach((p) => { p.x *= lean; p.y /= lean; });
    apart(put, NEAR);
    put.forEach((p) => { groups[p.g].x = p.x; groups[p.g].y = p.y; });

    // the ones close to nobody are at the edge: beside everybody else when the window has room there, or else below
    if (!loose.length) return;
    const edge = (list) => list.reduce((e, g) => ({ x0: Math.min(e.x0, g.x - g.w / 2), x1: Math.max(e.x1, g.x + g.w / 2), y0: Math.min(e.y0, g.y - g.h / 2), y1: Math.max(e.y1, g.y + g.h / 2) }), { x0: Infinity, x1: -Infinity, y0: Infinity, y1: -Infinity });
    const main = m ? edge(linked.map((i) => groups[i])) : { x0: 0, x1: 0, y0: 0, y1: 0 }, away = m ? FAR * 0.5 : 0;
    const rows = (across) => {
      const out = [];
      for (const i of loose) {
        const g = groups[i], last = out[out.length - 1];
        if (last && last.w + 120 + g.w <= across) { last.list.push(g); last.w += 120 + g.w; last.h = Math.max(last.h, g.h); } else out.push({ list: [g], w: g.w, h: g.h });
      }
      return { out, w: Math.max(...out.map((q) => q.w)), h: out.reduce((q, x) => q + x.h + 80, -80) };
    };
    const mw = main.x1 - main.x0, mh = main.y1 - main.y0, size = (w, h) => Math.min(wide / w, 1 / h);
    let spot = null;
    for (const across of [0, 700, 1200, 1800, mw]) {
      const q = rows(across);
      for (const side of [true, false]) {
        const s = side ? size(mw + away + q.w, Math.max(mh, q.h)) : size(Math.max(mw, q.w), mh + away + q.h);
        if (!spot || s > spot.s + 1e-9) spot = { s, q, side };
      }
    }
    const mid = spot.side ? main.x1 + away + spot.q.w / 2 : (main.x0 + main.x1) / 2;
    let y = spot.side ? (main.y0 + main.y1 - spot.q.h) / 2 : main.y1 + away;
    for (const row of spot.q.out) {
      let x = mid - row.w / 2;
      for (const g of row.list) { g.x = x + g.w / 2; g.y = y + row.h / 2; x += g.w + 120; }
      y += row.h + 80;
    }
  }

  // The outline around some boxes (convex hull of their corners); a thick round line makes an island of it.
  function outline(boxes) {
    const pts = boxes.flatMap((b) => [[-1, -1], [1, -1], [1, 1], [-1, 1]].map(([i, j]) => [b.x + i * b.w / 2, b.y + j * b.h / 2])).sort((a, b) => a[0] - b[0] || a[1] - b[1]);
    const side = (list) => {
      const out = [];
      for (const p of list) {
        while (out.length > 1) {
          const [a, b] = out.slice(-2);
          if ((b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0]) > 0) break;
          out.pop();
        }
        out.push(p);
      }
      return out.slice(0, -1);
    };
    return `M${[...side(pts), ...side(pts.slice().reverse())].map((p) => p.map((n) => n.toFixed(1)).join(' ')).join('L')}Z`;
  }

  // ------------------------------------------------ the page
  window.viewPeopleMap = async function (v, sub) {
    const r = await guard(() => api('/api/people/graph'));
    if (!r) return;
    const find = h('input', { type: 'search', placeholder: 'Find someone', 'aria-label': 'Find someone on the map' });
    const map = h('div', { class: 'people-map' });
    put(v, h('main', { class: 'content' }, sub,
      h('div', { class: 'row kin-bar' }, h('h2', {}, 'Family map ', infoTip('Groups that are close together share family or many photos. A thicker line means closer. Partners, parents and children you add in someone\'s Details always stay together. A bigger picture means more photos.')), find, h('span', { class: 'small muted' }, 'The closer two groups stand, the more they have together. Drag to move, scroll to zoom.')),
      map));
    if (!r.groups.length) {
      put(map, h('div', { class: 'empty' }, 'Nobody has a name yet. Add a name on the Family and friends page, and they show up here.'));
      return;
    }
    map.style.setProperty('--map-top', `${Math.round(map.getBoundingClientRect().top + window.scrollY)}px`);

    const node = new Map(r.nodes.map((n) => [key(n.name), n]));
    // what everybody is to one person: the relationship somebody entered, else the photos they share
    const ties = new Map();
    const tie = (a, b, text, kind, photos) => { if (!ties.has(a)) ties.set(a, new Map()); const at = ties.get(a), old = at.get(b); if (kind || !old) at.set(b, { text, kind, photos: photos || (old ? old.photos : 0) }); };
    r.together.forEach((t) => { const a = key(t.a), b = key(t.b), s = `${t.photos.toLocaleString()} together`; tie(a, b, s, null, t.photos); tie(b, a, s, null, t.photos); });
    r.links.forEach((l) => { const a = key(l.a), b = key(l.b), k = LINK_BACK[l.kind] || l.kind; tie(b, a, KIND_WORDS[l.kind] || l.kind, l.kind); tie(a, b, KIND_WORDS[k] || k, k); });

    // more photos, a bigger picture; by the square root, so somebody in 50 photos can still be seen beside one in 5,000
    const most = r.nodes.reduce((m, n) => Math.max(m, n.photos || 0), 1);
    const faceSize = (n) => Math.round(62 + 62 * Math.sqrt((n.photos || 0) / most));
    const people = new Map();
    const box = (name) => {
      const n = node.get(key(name)) || { name, photos: 0 }, size = faceSize(n), w = Math.max(108, size + 8);
      const lines = Math.min(3, Math.ceil(n.name.length * 9 / w));
      const b = { n, size, w, h: size + 6 + lines * 20 + 17, x: 0, y: 0 };
      people.set(key(name), b);
      return b;
    };
    const groups = r.groups.map((g, i) => {
      const list = inside(g, box);
      const x0 = Math.min(...list.map((b) => b.x - b.w / 2)) - SHORE, x1 = Math.max(...list.map((b) => b.x + b.w / 2)) + SHORE;
      const y0 = Math.min(...list.map((b) => b.y - b.h / 2)) - SHORE, y1 = Math.max(...list.map((b) => b.y + b.h / 2)) + SHORE;
      const from = g.people.map((p) => ((node.get(key(p)) || {}).known_from || '').trim());
      const known = from[0] && from.every((x) => key(x) === key(from[0])) ? from[0][0].toUpperCase() + from[0].slice(1) : '';
      const title = g.kind === 'family' ? coupleName(g.heads.length ? g.heads : g.people)
        : g.kind === 'relatives' ? (g.near ? `More of ${g.near}'s family` : 'More family')
          : g.kind === 'around' ? (g.near ? `Often with ${g.near}` : 'Others') : known || titleNames(g.people);
      const sign = BACK * 21 * Math.ceil(title.length * 9.4 / 270) + 6;  // the name above it, as big as it gets
      const w = Math.max(x1 - x0, Math.min(270, title.length * 9.4) * BACK);
      list.forEach((b) => { b.group = i; b.x -= (x0 + x1) / 2; b.y -= (y0 - sign + y1) / 2; });
      return { g, list, title, w, h: y1 - y0 + sign, land: { w: x1 - x0, h: y1 - y0, y: sign / 2 }, x: 0, y: 0 };
    });
    const view = () => ({ w: map.clientWidth || 1000, h: map.clientHeight || 600 });
    sea(groups, r.bonds, view().w / view().h);
    const pad = 40, minX = Math.min(...groups.map((g) => g.x - g.w / 2)) - pad, minY = Math.min(...groups.map((g) => g.y - g.h / 2)) - pad;
    groups.forEach((g) => { g.x -= minX; g.y -= minY; g.list.forEach((b) => { b.x += g.x; b.y += g.y; }); });
    const W = Math.max(...groups.map((g) => g.x + g.w / 2)) + pad, H = Math.max(...groups.map((g) => g.y + g.h / 2)) + pad;

    // a color of its own, another one than the groups around it
    groups.forEach((g, i) => {
      if (!r.bonds.some((b) => b.a === i || b.b === i) && ['around', 'relatives'].includes(g.g.kind)) { g.hue = '#8a7d6e'; return; }  // no group of its own: gray
      const cost = HUES.map((hue, k) => groups.slice(0, i).reduce((n, o) => n + (o.hue === hue ? 1e6 / ((o.x - g.x) ** 2 + (o.y - g.y) ** 2 + 1) : 0), k * 1e-6));
      g.hue = HUES[cost.indexOf(Math.min(...cost))];
    });

    const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
    svg.setAttribute('class', 'kin-lines'); svg.setAttribute('width', W); svg.setAttribute('height', H); svg.setAttribute('aria-hidden', 'true');
    const draw = (tag, attrs, hue) => {
      const x = document.createElementNS(svg.namespaceURI, tag);
      for (const [k, val] of Object.entries(attrs)) x.setAttribute(k, val);
      if (hue) x.style.setProperty('--hue', hue);
      svg.append(x);
      return x;
    };
    const face = (b) => ({ x: b.x, y: b.y - b.h / 2 + b.size / 2 });
    const between = (p, q, width, cls, hue) => draw('line', { x1: p.x, y1: p.y, x2: q.x, y2: q.y, class: cls, 'stroke-width': width.toFixed(1) }, hue);
    const why = (b) => b.kind ? `${b.x} is ${b.y}'s ${KIND_WORDS[b.kind] || b.kind}` : `${b.x} and ${b.y}: ${plural(b.photos, 'photo')} together`;

    // one line between two groups, left out when it would run behind a third one and say something wrong about that
    const crosses = (p, q) => groups.some((g) => {
      if (g === p || g === q) return false;
      for (let t = 0.02; t < 1; t += 0.02) {
        if (Math.abs(p.x + (q.x - p.x) * t - g.x) < g.land.w / 2 - 6 && Math.abs(p.y + p.land.y + (q.y + q.land.y - p.y - p.land.y) * t - g.y - g.land.y) < g.land.h / 2 - 6) return true;
      }
      return false;
    });
    const drawn = new Map();
    r.bonds.forEach((b) => {
      const p = groups[b.a], q = groups[b.b], first = !drawn.has(b.a) || !drawn.has(b.b);  // closest first: everybody has one
      if (!b.shown || (!first && (!b.kind && b.close < 0.45 && drawn.get(b.a) > 2 && drawn.get(b.b) > 2 || crosses(p, q)))) return;
      [b.a, b.b].forEach((i) => drawn.set(i, (drawn.get(i) || 0) + 1));
      b.line = between({ x: p.x, y: p.y + p.land.y }, { x: q.x, y: q.y + q.land.y }, 3 + 15 * Math.min(1, b.close) ** 2, `bond${b.close < 0.45 ? ' weak' : ''}`);
      const t = document.createElementNS(svg.namespaceURI, 'title');
      t.textContent = why(b);
      b.line.append(t);
    });
    groups.forEach((g, i) => {
      const d = outline(g.list);
      g.parts = [draw('path', { d, class: 'shore', 'stroke-width': 2 * SHORE + 4 }, g.hue), draw('path', { d, class: 'land', 'stroke-width': 2 * SHORE, 'data-group': i }, g.hue)];
    });
    groups.forEach((g) => {
      const at = (name) => people.get(key(name));
      const line = (p, q, width) => g.parts.push(between(p, q, width, 'tie', g.hue));
      if (g.g.kind === 'family' && g.g.heads.length) {
        const heads = g.g.heads.map(at), kids = g.list.slice(heads.length);
        heads.slice(1).forEach((b, i) => line(face(heads[i]), face(b), 5));
        const from = { x: heads.reduce((n, b) => n + b.x, 0) / heads.length, y: Math.max(...heads.map((b) => b.y + b.h / 2)) + 4 };
        if (heads.length > 1 && kids.length) line({ x: from.x, y: face(heads[0]).y }, from, 3);
        kids.forEach((b) => line(from, face(b), 3));
        return;
      }
      // the photos (or the relationship) that hold a circle together: everybody's two strongest, and every strong one
      const pairs = new Map();
      const strength = (t) => (t.kind ? 1e9 : t.photos);
      g.list.forEach((b) => {
        const mine = g.list.filter((o) => o !== b && (ties.get(key(b.n.name)) || new Map()).has(key(o.n.name))).map((o) => ({ o, t: ties.get(key(b.n.name)).get(key(o.n.name)) }));
        mine.sort((p, q) => strength(q.t) - strength(p.t)).forEach(({ o, t }, i) => {
          const id = [key(b.n.name), key(o.n.name)].sort().join('\n');
          if (!pairs.has(id)) pairs.set(id, { b, o, t, keep: false });
          if (i < 2) pairs.get(id).keep = true;
        });
      });
      const top = Math.max(1, ...[...pairs.values()].map((p) => p.t.photos));
      pairs.forEach((p) => { if (p.keep || p.t.photos > top * 0.6) line(face(p.b), face(p.o), p.t.kind ? 5 : 1.5 + 4.5 * Math.sqrt(p.t.photos / top)); });
    });

    const sheet = h('div', { class: 'kin-sheet', style: { width: `${W}px`, height: `${H}px` } }, svg);
    let slid = false;  // the map was dragged, so letting go is no click
    const press = (fn) => () => { if (!slid) fn(); };
    groups.forEach((g, i) => {
      g.said = h('span', {});
      g.sign = h('h3', { class: 'kin-title', style: { left: `${g.x}px`, top: `${g.y - g.h / 2 + (g.h - g.land.h) - 5}px` }, 'data-group': i }, g.said, h('b', {}, g.title));
      add(sheet, h('section', { 'aria-label': g.title, class: `kin-group ${g.g.kind}` }, g.sign, g.list.map((b) => {
        const n = b.n, size = { width: `${b.size}px`, height: `${b.size}px` };
        b.said = h('span', { class: 'kin-said' });
        b.el = h('div', { class: 'kin', 'data-who': n.name, style: { left: `${b.x - b.w / 2}px`, top: `${b.y - b.h / 2}px`, width: `${b.w}px`, '--land': `color-mix(in srgb, ${g.hue} 20%, var(--panel))` } },
          h('button', { class: 'kin-open', title: [n.relation, n.location, n.work_school].filter(Boolean).join('\n') || null, onclick: press(() => { kept = { who: key(n.name), k: at.k }; personDetailsDialog(n.name, () => keepScroll(renderView)); }) },
            n.face_id ? h('img', { src: `/face/${n.face_id}`, alt: '', loading: 'lazy', draggable: 'false', style: size }) : h('span', { class: 'kin-none', style: size, 'aria-hidden': 'true' }, n.name.slice(0, 1).toUpperCase()),
            h('span', { class: 'kin-name' }, n.name)),
          h('div', { class: 'kin-line' }, n.photos ? h('button', { class: 'link', title: `Show ${n.name}'s photos`, onclick: press(() => { resetFilterOnly(); S.q = ''; S.f.person = n.name; S.view = 'photos'; S.sub = null; showLibrary(); }) }, plural(n.photos, 'photo')) : h('span', {}, 'No photos yet'), b.said));
        return b.el;
      })));
    });

    // ------------------------------------------------ moving and zooming
    const at = { x: 0, y: 0, k: 1 };
    const whole = () => Math.min(1, view().w / W, view().h / H);
    let fitted = true;
    const show = (glide) => {
      const { w, h: high } = view(), hold = (n, size, all) => (size <= all ? (all - size) / 2 : Math.min(all * 0.4, Math.max(all * 0.6 - size, n)));
      at.x = hold(at.x, W * at.k, w); at.y = hold(at.y, H * at.k, high);
      sheet.classList.toggle('glide', !!glide);
      sheet.style.transform = `translate(${at.x}px, ${at.y}px) scale(${at.k})`;
      sheet.style.setProperty('--back', Math.min(BACK, Math.max(1, 0.9 / at.k)).toFixed(3));
      map.classList.toggle('small', at.k < 0.68);
      sheet.style.setProperty('--small', Math.min(1.45, Math.max(1, 0.85 / at.k)).toFixed(3));
    };
    const zoomTo = (k, x, y, glide) => {
      k = Math.max(whole(), Math.min(1.6, k));
      at.x = x - (x - at.x) * k / at.k; at.y = y - (y - at.y) * k / at.k; at.k = k;
      fitted = k <= whole() + 1e-6;
      show(glide);
    };
    const goTo = (b, k, glide) => { at.k = Math.max(whole(), k); fitted = false; at.x = view().w / 2 - b.x * at.k; at.y = view().h / 2 - b.y * at.k; show(glide); };
    const fit = (glide) => { at.k = whole(); fitted = true; show(glide); };
    map.addEventListener('wheel', (e) => {
      e.preventDefault();
      const o = map.getBoundingClientRect(), px = e.deltaMode === 1 ? e.deltaY * 33 : e.deltaY;
      zoomTo(at.k * Math.exp(-Math.max(-100, Math.min(100, px)) * (e.ctrlKey ? 0.01 : 0.00223)), e.clientX - o.left, e.clientY - o.top);
    }, { passive: false });
    const down = new Map();
    map.addEventListener('pointerdown', (e) => {
      if (e.button || e.target.closest('.kin-zoom')) return;
      if (!down.size) slid = false;
      down.set(e.pointerId, { x: e.clientX, y: e.clientY, x0: e.clientX, y0: e.clientY });
    });
    map.addEventListener('pointermove', (e) => {
      const p = down.get(e.pointerId);
      if (!p) return;
      if (!slid && down.size < 2 && Math.hypot(e.clientX - p.x0, e.clientY - p.y0) < 5) return;
      if (!slid) { slid = true; map.classList.add('moving'); }
      if (!map.hasPointerCapture(e.pointerId)) map.setPointerCapture(e.pointerId);
      const other = [...down.entries()].find(([id]) => id !== e.pointerId);
      if (other) {  // two fingers
        const q = other[1], o = map.getBoundingClientRect(), was = Math.hypot(p.x - q.x, p.y - q.y) || 1;
        zoomTo(at.k * Math.hypot(e.clientX - q.x, e.clientY - q.y) / was, (e.clientX + q.x) / 2 - o.left, (e.clientY + q.y) / 2 - o.top);
      } else { at.x += e.clientX - p.x; at.y += e.clientY - p.y; show(); }
      p.x = e.clientX; p.y = e.clientY;
    });
    const up = (e) => { down.delete(e.pointerId); if (!down.size) { map.classList.remove('moving'); setTimeout(() => { slid = false; }); } };
    map.addEventListener('pointerup', up);
    map.addEventListener('pointercancel', up);
    const step = (f) => zoomTo(at.k * f, view().w / 2, view().h / 2, true);
    put(map, sheet, h('div', { class: 'kin-zoom' },
      h('button', { title: 'Zoom in', 'aria-label': 'Zoom in', onclick: () => step(1.35) }, icon('plus')),
      h('button', { title: 'Zoom out', 'aria-label': 'Zoom out', onclick: () => step(1 / 1.35) }, icon('minus')),
      h('button', { onclick: () => fit(true) }, 'Show everyone')));

    // ------------------------------------------------ who belongs with whom, while somebody points at them
    let spokes = [];
    const light = (on, lands, bonds) => {
      spokes.forEach((x) => x.remove()); spokes = [];
      map.classList.toggle('looking', !!on);
      people.forEach((b, k) => { b.el.classList.toggle('on', !!on && on.has(k)); b.said.textContent = ''; });
      groups.forEach((g, i) => { const yes = !!lands && lands.has(i); g.said.textContent = ''; g.sign.classList.toggle('on', yes); g.parts.forEach((p) => p.classList.toggle('on', yes)); });
      r.bonds.forEach((b) => b.line && b.line.classList.toggle('on', !!bonds && bonds.includes(b)));
    };
    const lightPerson = (who) => {
      const near = ties.get(who) || new Map(), me = people.get(who);
      light(new Set([who, ...near.keys()]), new Set([me.group]));
      const far = [...near].filter(([k]) => people.has(k)).sort((p, q) => !!q[1].kind - !!p[1].kind || q[1].photos - p[1].photos);
      const top = Math.max(1, ...far.map(([, t]) => t.photos));
      far.forEach(([k, t], i) => {
        const b = people.get(k);
        b.said.textContent = t.kind === 'partner' ? 'partner' : t.text;
        if (i < 14 && b.group !== me.group) spokes.push(between(face(me), face(b), t.kind ? 4 : 1.5 + 3.5 * Math.sqrt(t.photos / top), 'spoke'));
      });
    };
    const lightGroup = (i) => {
      const mine = r.bonds.filter((b) => b.line && (b.a === i || b.b === i)), near = new Set([i, ...mine.map((b) => (b.a === i ? b.b : b.a))]);
      light(new Set([...people].filter(([, b]) => near.has(b.group)).map(([k]) => k)), near, mine);
      mine.forEach((b) => { groups[b.a === i ? b.b : b.a].said.textContent = why(b); });
    };
    const search = () => {
      const q = key(find.value);
      if (!q) { light(null); return null; }
      const found = new Set([...people.keys()].filter((k) => k.split(/\s+/).some((w) => w.startsWith(q)) || k.startsWith(q)));
      light(found, new Set([...found].map((k) => people.get(k).group)));
      return found.size ? people.get([...found][0]) : null;
    };
    for (const [k, b] of people) {
      b.el.addEventListener('pointerenter', (e) => { if (e.pointerType === 'mouse' && !slid) lightPerson(k); });
      b.el.addEventListener('pointerleave', search);
      b.el.addEventListener('focusin', (e) => {
        if (!e.target.matches(':focus-visible')) return;
        map.scrollLeft = map.scrollTop = 0;  // the browser scrolls to it in its own way
        const x = at.x + b.x * at.k, y = at.y + b.y * at.k;
        if (x < 60 || y < 60 || x > view().w - 60 || y > view().h - 60) goTo(b, at.k, true);
        lightPerson(k);
      });
      b.el.addEventListener('focusout', search);
    }
    groups.forEach((g, i) => [g.sign, g.parts[1]].forEach((el) => {
      el.addEventListener('pointerenter', (e) => { if (e.pointerType === 'mouse' && !slid) lightGroup(i); });
      el.addEventListener('pointerleave', search);
    }));
    find.oninput = () => { const b = search(); if (b) goTo(b, Math.max(at.k, 0.85), true); else if (!find.value) fit(true); };

    const back = kept && people.get(kept.who);
    if (back && kept.k > whole() * 1.05) goTo(back, kept.k); else fit();
    kept = null;
    const watch = new ResizeObserver(() => { if (!map.isConnected) watch.disconnect(); else if (fitted) fit(); else show(); });
    watch.observe(map);
  };
})();
