'use strict';
/* Family Photos: single-page app. No build step, no outside libraries. */

// ---------------------------------------------------------------- helpers
const $ = (sel, el = document) => el.querySelector(sel);

function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') Object.assign(el.style, v);
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    add(el, kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function norm(kids) {
  return kids.flat(Infinity).filter((k) => k != null && k !== false).map((k) => (k instanceof Node ? k : document.createTextNode(String(k))));
}
function put(el, ...kids) { el.replaceChildren(...norm(kids)); return el; }
function add(el, ...kids) { el.append(...norm(kids)); return el; }

async function api(path, body) {
  const opts = body === undefined ? {} : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-Family-Photos': '1' },
  };
  const r = await fetch(path, opts);
  const data = await r.json().catch(() => ({}));
  if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
  return data;
}

let toastTimer;
function toast(msg) {
  const t = $('#toast');
  t.textContent = msg;
  t.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('on'), 3500);
}
async function guard(fn) {
  try { return await fn(); } catch (e) { toast(e.message); console.error(e); }
}

function fmtBytes(n) {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1024 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)} ${u[i]}`;
}
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
function fmtDate(iso, withTime) {
  if (!iso) return 'Unknown date';
  const [d, t] = iso.split('T');
  const [y, m, day] = d.split('-').map(Number);
  let s = `${MONTHS[m - 1]} ${day}, ${y}`;
  if (withTime && t && t !== '12:00:00' && t !== '00:00:00') s += ` ${t.slice(0, 5)}`;
  return s;
}
const SOURCE_LABEL = {
  exif: 'camera', xmp: 'photo metadata', video: 'video metadata', filename: 'file name',
  claude: 'estimated by Claude', user: 'set by family', folder: 'folder name (approximate)', suspect: 'camera, but it looks wrong (clock reset or scan date)',
  file: 'file date (approximate, often the download date)',
};
const GROUPS = ['People', 'Places', 'Events', 'Occasions', 'Activities', 'Things', 'Setting', 'Keywords'];
const UNCERTAIN = new Set(['folder', 'suspect', 'file']);
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// ---------------------------------------------------------------- state
const S = {
  lib: null, drive: null, view: 'photos', q: '',
  f: { tag: [], year: null, kind: null, camera: null, uncertain: false, untagged: false, gps: false, dupes: false, event: null, folder: null },
  order: 'desc', items: [], total: 0, selected: new Set(), lastClicked: null, tagsCache: null, facetsOpen: {},
};
const app = () => $('#app');

function queryString(extra = {}) {
  const p = new URLSearchParams();
  if (S.q) p.set('q', S.q);
  for (const t of S.f.tag) p.append('tag', t);
  for (const k of ['year', 'kind', 'camera', 'event', 'folder']) if (S.f[k] != null) p.set(k, S.f[k]);
  for (const k of ['uncertain', 'untagged', 'gps', 'dupes']) if (S.f[k]) p.set(k, '1');
  p.set('order', S.order);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p.toString();
}
const organizeOn = () => S.lib && S.lib.organize;

// ---------------------------------------------------------------- boot
async function boot() {
  const st = await api('/api/status');
  if (st.scan && ['starting', 'finding', 'reading', 'grouping'].includes(st.scan.state)) return showScan(st.drive, st.library && st.library.name);
  if (st.library) { S.lib = st.library; S.drive = st.drive; return showLibrary(); }
  showPicker();
}

// ---------------------------------------------------------------- drive picker
async function showPicker() {
  S.lib = null;
  const root = h('div', { class: 'picker' },
    h('h1', {}, 'Family Photos'),
    h('div', { class: 'muted' }, 'Choose a drive to open. Plug in a drive any time and press Refresh.'),
    h('div', { class: 'row', style: { marginTop: '12px' } }, h('button', { onclick: showPicker }, 'Refresh')),
    h('div', { class: 'drives', id: 'drives' }, h('div', { class: 'muted' }, 'Looking for drives…')));
  put(app(), root);
  const data = await guard(() => api('/api/drives'));
  if (!data) return;
  const list = data.drives.slice().sort((a, b) =>
    (b.volume_id === data.last_volume_id) - (a.volume_id === data.last_volume_id) || (b.has_library - a.has_library));
  const box = $('#drives');
  put(box);
  if (!list.length) add(box, h('div', { class: 'muted' }, 'No drives found.'));
  for (const d of list) {
    const used = d.total ? (d.total - d.free) / d.total : 0;
    const libName = d.library_info && d.library_info.name;
    add(box, h('div', { class: 'drive' + (d.volume_id === data.last_volume_id ? ' last' : '') },
      h('div', { class: 'name' }, `${d.label || 'Drive'} `, h('span', { class: 'muted' }, `(${d.letter})`)),
      h('div', { class: 'small muted' }, `${d.type}${d.read_only ? ' · read-only' : ''} · ${fmtBytes(d.total - d.free)} of ${fmtBytes(d.total)} used`),
      h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round(used * 100)}%` } })),
      d.has_library
        ? h('div', {}, h('span', { class: 'badge' }, `Photo library: ${libName || 'Family Photos'}`),
            d.library_on === 'computer' ? h('span', { class: 'small muted' }, ' (catalog kept on this computer)') : null)
        : h('div', {}, h('span', { class: 'badge grey' }, 'Not scanned yet')),
      d.volume_id === data.last_volume_id ? h('div', { class: 'small muted' }, 'Last opened') : null,
      h('div', { class: 'row' },
        d.has_library
          ? h('button', { class: 'primary', onclick: () => openDrive(d) }, 'Open')
          : h('button', { class: 'primary', onclick: () => scanDialog(d) }, 'Scan this drive'))));
  }
}

async function openDrive(d) {
  const r = await guard(() => api('/api/open', { volume_id: d.volume_id }));
  if (!r) return;
  if (r.needs_scan) return scanDialog(d);
  S.lib = r.library; S.drive = r.drive;
  resetFilters();
  showLibrary();
}

function resetFilters() {
  S.q = ''; S.f = { tag: [], year: null, kind: null, camera: null, uncertain: false, untagged: false, gps: false, dupes: false, event: null, folder: null };
  S.selected.clear(); S.view = 'photos'; S.tagsCache = null;
}

function modal(title, body, actions, cls) {
  const bg = h('div', { class: 'modal-bg', onclick: (e) => { if (e.target === bg) close(); } });
  const close = () => bg.remove();
  const box = h('div', { class: 'modal' + (cls ? ' ' + cls : ''), role: 'dialog', 'aria-label': title }, h('h2', { style: { marginTop: 0 } }, title), body,
    h('div', { class: 'actions' }, actions(close)));
  add(bg, box);
  add(document.body, bg);
  const first = box.querySelector('input,select,textarea');
  if (first) first.focus();
  bg.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
  return close;
}

async function scanDialog(d, rescan = false) {
  const folders = await guard(() => api('/api/folders?volume_id=' + encodeURIComponent(d.volume_id)));
  if (!folders) return;
  const nameIn = h('input', { type: 'text', value: (d.library_info && d.library_info.name) || d.label || 'Family Photos' });
  const onDrive = h('input', { type: 'radio', name: 'store', value: 'drive', checked: !d.read_only, disabled: d.read_only });
  const onPc = h('input', { type: 'radio', name: 'store', value: 'computer', checked: d.read_only });
  const docs = h('input', { type: 'checkbox', checked: true });
  const all = h('input', { type: 'checkbox', checked: true });
  const boxes = folders.folders.map((f) => h('input', { type: 'checkbox', value: f.name, checked: true }));
  all.addEventListener('change', () => boxes.forEach((b) => { b.checked = all.checked; }));
  const body = h('div', {},
    rescan ? null : h('p', {}, 'The first time the app sees a drive, it reads each photo once to make a small preview and a searchable catalog. That is what makes browsing and search fast afterwards, and it only happens once per drive; later scans just pick up new files.'),
    h('p', { class: 'muted' }, 'The scan only reads your photos and videos. It never moves, renames or changes them.'),
    rescan ? null : [
      h('label', {}, 'Library name'), nameIn,
      h('label', {}, 'Where should the catalog (tags and previews) live?'),
      h('label', { style: { fontWeight: 400 } }, onDrive, ' On this drive, in a _PhotoLibrary folder (recommended: it travels with the drive)'),
      h('label', { style: { fontWeight: 400 } }, onPc, ' On this computer only (the drive is not written to at all; best for an original you never want touched)'),
    ],
    h('label', {}, 'Folders to scan'),
    h('div', { class: 'folders' },
      h('label', {}, all, h('b', {}, 'Everything on the drive')),
      folders.folders.map((f, i) => h('label', {}, boxes[i], f.name))),
    h('label', { style: { fontWeight: 400 } }, docs, ' Include documents (PDF, Word, text files)'),
    h('p', { class: 'small muted' }, 'A big drive can take a while the first time. Later scans only look at new or changed files.'));
  modal(rescan ? `Rescan ${d.label || d.letter}` : `Scan ${d.label || d.letter}`, body, (close) => [
    h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async () => {
      const chosen = all.checked ? [] : boxes.filter((b) => b.checked).map((b) => b.value);
      if (!all.checked && !chosen.length) return toast('Pick at least one folder.');
      const r = await guard(() => api('/api/scan', { volume_id: d.volume_id, name: nameIn.value, store: onPc.checked ? 'computer' : 'drive', folders: chosen, include_documents: docs.checked }));
      if (r) { close(); showScan(d, rescan ? null : nameIn.value); }
    } }, 'Start scan')]);
}

function showScan(d, libName) {
  const label = h('div', { class: 'muted' }, 'Starting…');
  const bar = h('i', { style: { width: '0%' } });
  const cur = h('div', { class: 'small muted', style: { wordBreak: 'break-all' } });
  const stop = h('button', { onclick: () => api('/api/scan/cancel', {}) }, 'Stop');
  put(app(), h('div', { class: 'picker' },
    h('h1', {}, `Scanning ${libName || (d && d.library_info && d.library_info.name) || (d ? (d.label || d.letter) : 'drive')}`),
    d ? h('div', { class: 'muted' }, `Drive ${d.letter}${d.label ? ' (' + d.label + ')' : ''}`) : null,
    h('p', { class: 'muted' }, 'You can leave this open. It is safe to stop and continue later.'),
    h('div', { class: 'panel' }, label, h('div', { class: 'bar progress' }, bar), cur, h('div', { class: 'row', style: { marginTop: '10px' } }, stop))));
  const tick = async () => {
    const s = await api('/api/scan').catch(() => null);
    if (!s) return setTimeout(tick, 1500);
    if (s.state === 'finding') label.textContent = `Finding photos and videos… ${s.found.toLocaleString()} so far`;
    else if (s.state === 'reading') label.textContent = `Reading ${s.done.toLocaleString()} of ${s.found.toLocaleString()} (${s.new.toLocaleString()} new)`;
    else if (s.state === 'grouping') label.textContent = 'Grouping photos into events…';
    bar.style.width = s.found ? `${Math.round((s.done / s.found) * 100)}%` : '3%';
    cur.textContent = s.current || '';
    if (['done', 'cancelled', 'error'].includes(s.state)) {
      toast(s.message || 'Scan finished.');
      const st = await api('/api/status');
      if (st.library) { S.lib = st.library; S.drive = st.drive; resetFilters(); return showLibrary(); }
      return showPicker();
    }
    setTimeout(tick, 1000);
  };
  tick();
}

function inventoryPanel() {
  const p = h('input', { type: 'text', style: { flex: 1, minWidth: '300px' }, placeholder: 'e.g. C:\\Users\\you\\Documents\\PhotoCatalog\\survey-output\\inventory.csv' });
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  return h('div', { class: 'panel' },
    h('p', { class: 'muted' }, 'If a drive survey produced an inventory.csv with SHA1 hashes, import them so copies on other drives are matched exactly.'),
    h('div', { class: 'row' }, p, h('button', { onclick: async () => {
      if (!organizeOn()) return toast('Turn on Organize (top right) first.');
      const r = await guard(() => api('/api/inventory', { path: p.value }));
      if (r) out.textContent = `${r.rows.toLocaleString()} rows, ${r.with_sha1.toLocaleString()} with a hash: ${r.matched.toLocaleString()} matched, ${r.not_in_catalog.toLocaleString()} not in this catalog, ${r.size_mismatch} changed since the survey.`;
    } }, 'Import')), out);
}

function mergePanel() {
  const sel = h('select', {}, h('option', { value: '' }, 'Looking for drives…'));
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  api('/api/drives').then((r) => {
    const others = r.drives.filter((d) => d.has_library && (!S.drive || d.volume_id !== S.drive.volume_id));
    put(sel, others.length ? others.map((d) => h('option', { value: d.volume_id }, `${d.label || d.letter} (${d.letter}) · ${(d.library_info && d.library_info.name) || 'library'}`))
      : h('option', { value: '' }, 'No other drive with a photo library is plugged in'));
  });
  const describe = (r) => `${r.matched.toLocaleString()} photos found on both drives (${r.unmatched.toLocaleString()} only on the other drive). `
    + `${r.dry_run ? 'Would copy' : 'Copied'} ${r.tags.toLocaleString()} tags, ${r.stories} stories, ${r.dates} fixed dates, ${r.event_names} event names, ${r.people} people, ${r.places} known places.`;
  const run = async (dry) => {
    if (!sel.value) return toast('Plug in the other drive first.');
    if (!dry && !organizeOn()) return toast('Turn on Organize (top right) to copy.');
    out.textContent = dry ? 'Checking…' : 'Copying…';
    const r = await guard(() => api('/api/merge', { from_volume_id: sel.value, dry_run: dry }));
    out.textContent = r ? describe(r) : '';
    if (r && !dry) { S.tagsCache = null; await refreshLib(); }
  };
  return h('div', { class: 'panel' },
    h('p', { class: 'muted' }, 'Moving to a bigger or master drive? Plug in both drives, open the one you want to keep, scan it, then copy the tags, stories, people, places and fixed dates over from the other one. Photos are matched by their contents, so different folder names don\'t matter. Nothing on the other drive changes, and anything already set by hand on this drive is kept.'),
    h('div', { class: 'row' }, h('span', {}, 'Copy from'), sel, h('button', { onclick: () => run(true) }, 'Preview'), h('button', { class: 'primary', onclick: () => run(false) }, 'Copy')),
    out);
}

// ---------------------------------------------------------------- library shell
const TABS = [['photos', 'Photos'], ['events', 'Events'], ['people', 'People'], ['review', 'Review'], ['places', 'Places'], ['library', 'Library']];

async function refreshLib() {
  const st = await api('/api/status');
  if (st.library) S.lib = st.library;
}

function showLibrary() {
  const search = h('input', { type: 'search', placeholder: 'Search: "Alex baseball", "bonfire in Maine", "Sam when she was 10", "1990s Christmas"', value: S.q, 'aria-label': 'Search photos' });
  search.addEventListener('input', debounce(() => { S.q = search.value.trim(); if (S.view !== 'photos') S.view = 'photos'; renderView(); }, 350));
  const org = h('input', { type: 'checkbox', checked: organizeOn(), id: 'orgmode' });
  org.addEventListener('change', async () => {
    const r = await guard(() => api('/api/settings', { organize: org.checked }));
    if (r) { S.lib = r; toast(org.checked ? 'Organize mode on: you can tag and fix things on this drive.' : 'Browse mode: nothing can be changed.'); renderView(); } else org.checked = !org.checked;
  });
  const reviewCount = S.lib.stats.review;
  put(app(), 
    h('header', { class: 'top' },
      h('div', { class: 'title' }, S.lib.name || 'Family Photos'),
      h('div', { class: 'search' }, search),
      h('nav', { class: 'tabs', id: 'tabs' }, TABS.map(([k, label]) =>
        h('button', { class: S.view === k ? 'on' : '', onclick: () => { S.view = k; renderView(); } },
          label, k === 'review' && reviewCount ? ` (${reviewCount})` : ''))),
      h('label', { class: 'mode', title: 'Browse mode can\'t change anything. Organize mode lets you tag, name people and confirm Claude\'s suggestions.' },
        org, 'Organize'),
      h('button', { onclick: async () => { await api('/api/close', {}); showPicker(); } }, 'Drives')),
    h('div', { id: 'view' }));
  renderView();
}

function renderView() {
  document.querySelectorAll('#tabs button').forEach((b, i) => b.classList.toggle('on', TABS[i][0] === S.view));
  const v = $('#view');
  if (!v) return;
  ({ photos: viewPhotos, events: viewEvents, people: viewPeople, review: viewReview, places: viewPlaces, library: viewLibrary })[S.view](v);
}

// ---------------------------------------------------------------- photos view
function viewPhotos(v) {
  put(v, h('div', { class: 'layout' },
    h('aside', { class: 'side', id: 'side' }, h('div', { class: 'muted small' }, 'Loading…')),
    h('main', { class: 'content' },
      h('div', { class: 'chips', id: 'chips' }),
      h('div', { id: 'grid' }),
      h('div', { id: 'sentinel', style: { height: '1px' } }))));
  S.items = []; S.total = 0;
  loadFacets();
  loadPhotos(true);
}

let facetSeq = 0;
async function loadFacets() {
  const seq = ++facetSeq;
  const f = await guard(() => api('/api/facets?' + queryString()));
  if (seq !== facetSeq) return;
  const side = $('#side');
  if (!f || !side) return;
  put(side);
  const facet = (label, n, on, onclick, title) => h('div', { class: 'facet' + (on ? ' on' : ''), onclick, title },
    h('span', {}, label), h('span', { class: 'n' }, n != null ? n.toLocaleString() : ''));
  const section = (title, rows, key, max = 8) => {
    if (!rows.length) return;
    add(side, h('h3', {}, title));
    const open = S.facetsOpen[key];
    rows.slice(0, open ? rows.length : max).forEach((r) => add(side, r));
    if (rows.length > max) add(side, h('button', { class: 'link more', onclick: () => { S.facetsOpen[key] = !open; loadFacets(); } }, open ? 'Show less' : `Show all ${rows.length}`));
  };
  const toggle = (k, val) => { S.f[k] = S.f[k] === val ? null : val; refreshPhotos(); };
  section('Years', f.years.map((y) => facet(y.y + (y.unsure === y.n ? ' ~' : ''), y.n, S.f.year === y.y, () => toggle('year', y.y),
    y.unsure ? `${y.unsure} of these have approximate dates` : null)), 'years', 12);
  const kinds = Object.fromEntries(f.kinds.map((k) => [k.kind, k.n]));
  section('Type', [
    facet('Photos', kinds.photo || 0, S.f.kind === 'photo', () => toggle('kind', 'photo')),
    facet('Videos', kinds.video || 0, S.f.kind === 'video', () => toggle('kind', 'video')),
    kinds.document ? facet('Documents', kinds.document, S.f.kind === 'document', () => toggle('kind', 'document')) : null].filter(Boolean), 'kind');
  for (const g of GROUPS) {
    const rows = (f.tags[g] || []).map((t) => facet(t.name.split('/').join(' › '), t.n, S.f.tag.includes(String(t.id)), () => {
      const id = String(t.id);
      S.f.tag = S.f.tag.includes(id) ? S.f.tag.filter((x) => x !== id) : [...S.f.tag, id];
      refreshPhotos();
    }));
    section(g, rows, g);
  }
  section('Camera', f.cameras.filter((c) => c.cam).map((c) => facet(c.cam, c.n, S.f.camera === c.cam, () => toggle('camera', c.cam))), 'cam', 6);
  const flag = (k, label, title) => facet(label, null, S.f[k], () => { S.f[k] = !S.f[k]; refreshPhotos(); }, title);
  section('Check', [
    flag('uncertain', 'Approximate dates', 'Dates that came from a folder name or the file\'s download date'),
    flag('untagged', 'No tags yet'),
    flag('gps', 'Has GPS location'),
    flag('dupes', 'Possible duplicates', 'Files that look byte-for-byte the same')], 'check');
}

function refreshPhotos() { S.selected.clear(); loadFacets(); loadPhotos(true); }

function renderChips(chips) {
  const box = $('#chips');
  if (!box) return;
  put(box);
  for (const c of chips) {
    const kind = c.type === 'tag' ? c.group : c.type === 'years' ? 'when' : c.type === 'age' ? 'age' : 'words';
    add(box, h('span', { class: 'chip' + (c.missing_birth_date ? ' warn' : ''), title: c.missing_birth_date ? 'Add a birth date on the People tab to search by age' : null },
      h('b', {}, kind), c.label));
  }
  const filterChip = (label, clear) => add(box, h('span', { class: 'chip' }, h('b', {}, 'filter'), label, h('button', { onclick: clear, 'aria-label': 'Remove filter' }, '×')));
  if (S.f.event != null) filterChip('One event', () => { S.f.event = null; refreshPhotos(); });
  if (S.f.folder != null) filterChip(`Folder: ${S.f.folder}`, () => { S.f.folder = null; refreshPhotos(); });
  const total = h('span', { class: 'muted small total' }, `${S.total.toLocaleString()} ${S.total === 1 ? 'item' : 'items'}`);
  const order = h('select', { 'aria-label': 'Sort order' }, h('option', { value: 'desc', selected: S.order === 'desc' }, 'Newest first'), h('option', { value: 'asc', selected: S.order === 'asc' }, 'Oldest first'));
  order.addEventListener('change', () => { S.order = order.value; loadPhotos(true); });
  const any = S.q || S.f.tag.length || Object.entries(S.f).some(([k, v]) => k !== 'tag' && v);
  add(box, h('span', { class: 'spacer' }), total, order,
    any ? h('button', { class: 'link', onclick: () => { const q = $('header.top input[type=search]'); if (q) q.value = ''; S.q = ''; resetFilterOnly(); refreshPhotos(); } }, 'Clear all') : null);
}
function resetFilterOnly() { S.f = { tag: [], year: null, kind: null, camera: null, uncertain: false, untagged: false, gps: false, dupes: false, event: null, folder: null }; }

let loading = false;
let observer;
let photoSeq = 0;
async function loadPhotos(reset) {
  if (loading && !reset) return;
  loading = true;
  const seq = ++photoSeq;
  const offset = reset ? 0 : S.items.length;
  // a small first page paints quickly; later pages are bigger
  const r = await guard(() => api('/api/photos?' + queryString({ offset, limit: reset ? 120 : 300 })));
  if (seq !== photoSeq) return; // a newer click already replaced this request
  loading = false;
  if (!r) return;
  if (reset) S.items = [];
  const from = S.items.length;
  S.items.push(...r.items);
  S.total = r.total;
  if (reset) renderChips(r.chips);
  else { const t = $('#chips .total'); if (t) t.textContent = `${S.total.toLocaleString()} ${S.total === 1 ? 'item' : 'items'}`; }
  renderGrid(from);
  if (observer) observer.disconnect();
  const sent = $('#sentinel');
  if (sent && S.items.length < S.total) {
    observer = new IntersectionObserver((ents) => { if (ents[0].isIntersecting) loadPhotos(false); }, { rootMargin: '1200px' });
    observer.observe(sent);
  }
}

// Only new pages are added to the page; earlier cells are left alone.
const G = { key: null, grid: null, note: null, unsure: 0 };
function renderGrid(from = 0) {
  const box = $('#grid');
  if (!box) return;
  if (from === 0) {
    put(box);
    G.key = null; G.grid = null; G.note = null; G.unsure = 0;
  }
  box.classList.toggle('selecting', S.selected.size > 0);
  if (!S.items.length) {
    add(box, h('div', { class: 'empty' }, S.q ? 'Nothing matches that search yet. Try fewer words, or check the chips above to see how it was understood.' : 'No photos here.'));
    renderActionBar();
    return;
  }
  const frag = document.createDocumentFragment();
  for (let idx = from; idx < S.items.length; idx++) {
    const it = S.items[idx];
    const k = S.f.dupes ? 'dupes' : it.taken_at ? it.taken_at.slice(0, 7) : 'none';
    if (k !== G.key) {
      G.key = k; G.unsure = 0;
      const label = k === 'dupes' ? 'Possible duplicates (same-looking files are next to each other)' : k === 'none' ? 'Unknown date' : `${MONTHS[Number(k.slice(5, 7)) - 1]} ${k.slice(0, 4)}`;
      G.note = h('span', { class: 'muted small' });
      frag.append(h('div', { class: 'month' }, label, G.note));
      G.grid = h('div', { class: 'grid' });
      frag.append(G.grid);
    }
    if (UNCERTAIN.has(it.date_source)) { G.unsure++; G.note.textContent = `  ${G.unsure} with approximate dates`; }
    G.grid.append(cell(it, idx));
  }
  box.append(frag);
  renderActionBar();
}

function refreshSelection() {
  const box = $('#grid');
  if (!box) return;
  box.classList.toggle('selecting', S.selected.size > 0);
  box.querySelectorAll('.cell').forEach((c) => c.classList.toggle('selected', S.selected.has(S.items[Number(c.dataset.idx)].id)));
  renderActionBar();
}

function cell(it, idx) {
  const sel = S.selected.has(it.id);
  const c = h('div', { class: 'cell' + (sel ? ' selected' : ''), tabindex: 0, 'data-idx': idx, title: `${it.filename}\n${fmtDate(it.taken_at, true)}` },
    it.thumb ? h('img', { src: `/thumb/${it.id}`, loading: 'lazy', decoding: 'async', alt: it.filename }) : h('div', { class: 'noimg' }, it.kind === 'video' ? '▶ ' + it.filename : it.kind === 'document' ? ['📄', h('br'), it.filename] : it.filename),
    it.kind === 'video' ? h('span', { class: 'vid' }, '▶ video') : null,
    h('span', { class: 'sel', onclick: (e) => { e.stopPropagation(); toggleSelect(it.id, idx, e.shiftKey); } }));
  c.addEventListener('click', (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || S.selected.size) toggleSelect(it.id, idx, e.shiftKey);
    else openViewer(idx);
  });
  c.addEventListener('keydown', (e) => { if (e.key === 'Enter') openViewer(idx); if (e.key === ' ') { e.preventDefault(); toggleSelect(it.id, idx); } });
  return c;
}

function toggleSelect(id, idx, range) {
  if (range && S.lastClicked != null) {
    const [a, b] = [Math.min(S.lastClicked, idx), Math.max(S.lastClicked, idx)];
    for (let i = a; i <= b; i++) S.selected.add(S.items[i].id);
  } else if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  S.lastClicked = idx;
  refreshSelection();
}

function renderActionBar() {
  const old = $('.actionbar');
  if (old) old.remove();
  if (!S.selected.size) return;
  const ids = [...S.selected];
  const needOrg = (fn) => () => organizeOn() ? fn() : toast('Turn on Organize (top right) to tag photos.');
  add(document.body, h('div', { class: 'actionbar' },
    h('b', {}, `${ids.length} selected`),
    h('button', { onclick: needOrg(() => thisIsDialog(ids)) }, 'This is…'),
    h('button', { onclick: needOrg(() => addTagDialog(ids)) }, 'Add tag'),
    h('button', { onclick: needOrg(() => setDateDialog(ids)) }, 'Set date'),
    h('button', { onclick: () => { S.items.forEach((i) => S.selected.add(i.id)); refreshSelection(); } }, 'Select all loaded'),
    h('button', { class: 'link', onclick: () => { S.selected.clear(); refreshSelection(); } }, 'Clear')));
}

async function tagOptions() {
  if (!S.tagsCache) S.tagsCache = (await api('/api/tags')).tags;
  return S.tagsCache;
}
function groupSelect(value = 'People') {
  return h('select', {}, GROUPS.map((g) => h('option', { value: g, selected: g === value }, g)));
}

async function addTagDialog(ids, after) {
  const tags = await tagOptions();
  const grp = groupSelect('People');
  const dl = h('datalist', { id: 'taglist' });
  const fill = () => put(dl, ...tags.filter((t) => t.grp === grp.value).map((t) => h('option', { value: t.name })));
  grp.addEventListener('change', fill); fill();
  const name = h('input', { type: 'text', list: 'taglist', placeholder: 'e.g. Grandma Jo, baseball, Christmas, USA/Maine/Bar Harbor' });
  modal(`Add a tag to ${ids.length} ${ids.length === 1 ? 'photo' : 'photos'}`,
    h('div', {}, h('label', {}, 'Kind of tag'), grp, h('label', {}, 'Tag'), name, dl,
      h('p', { class: 'small muted' }, 'Places can have levels separated by / so "Maine" also finds USA/Maine/Bar Harbor.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
      if (!name.value.trim()) return toast('Type a tag.');
      const r = await guard(() => api('/api/tags', { ids, add: [{ group: grp.value, name: name.value.trim() }] }));
      if (r) { close(); S.tagsCache = null; toast('Tag added.'); await refreshLib(); if (after) after(); else refreshPhotos(); }
    } }, 'Add')]);
}

function thisIsDialog(ids, after) {
  const name = h('input', { type: 'text', placeholder: 'e.g. Nevada House, Grandma\'s lake cabin' });
  const loc = h('input', { type: 'text', placeholder: 'e.g. USA/California/Lake Tahoe (optional)' });
  const cues = h('textarea', { rows: 2, placeholder: 'What makes it recognizable? e.g. blue siding, stone fireplace, dock with a red canoe (optional)' });
  const kind = h('select', {}, h('option', { value: 'place' }, 'A place'), h('option', { value: 'event' }, 'An event'));
  modal(`These ${ids.length} ${ids.length === 1 ? 'photo is' : 'photos are'}…`,
    h('div', {}, h('label', {}, 'This is'), kind, h('label', {}, 'Name'), name, h('label', {}, 'Where is it (country/state/town)?'), loc,
      h('label', {}, 'How to recognize it'), cues,
      h('p', { class: 'small muted' }, 'Places are saved to known-places.json on this drive. Claude uses them on its next tagging run to find other photos of the same place.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
      const r = await guard(() => api('/api/this-is', { ids, name: name.value, location: loc.value, cues: cues.value, kind: kind.value }));
      if (r) { close(); S.tagsCache = null; toast(`Tagged ${r.tagged} as ${r.tag}.`); if (after) after(); else refreshPhotos(); }
    } }, 'Save')]);
}

function setDateDialog(ids, after) {
  const d = h('input', { type: 'text', placeholder: '1987, 1987-07 or 1987-07-04' });
  modal(`Set the date for ${ids.length} ${ids.length === 1 ? 'photo' : 'photos'}`,
    h('div', {}, h('label', {}, 'When was it taken?'), d, h('p', { class: 'small muted' }, 'Use just a year if that is all you know.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
      const r = await guard(() => api('/api/tags', { ids, date: d.value.trim() }));
      if (r) { close(); toast('Date saved.'); if (after) after(); else refreshPhotos(); }
    } }, 'Save')]);
}

// ---------------------------------------------------------------- viewer
let viewerIdx = 0;
function openViewer(idx) {
  viewerIdx = idx;
  let v = $('.viewer');
  if (!v) {
    v = h('div', { class: 'viewer', tabindex: -1 });
    add(document.body, v);
  }
  renderViewer();
  v.focus();
}
document.addEventListener('keydown', (e) => {
  if (!$('.viewer') || $('.modal-bg')) return;
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (e.key === 'Escape') closeViewer();
  if (e.key === 'ArrowRight') step(1);
  if (e.key === 'ArrowLeft') step(-1);
});
function closeViewer() { const v = $('.viewer'); if (v) v.remove(); }
async function step(d) {
  const n = viewerIdx + d;
  if (n < 0) return;
  if (n >= S.items.length) { if (S.items.length < S.total) await loadPhotos(false); else return; }
  if (n < S.items.length) { viewerIdx = n; renderViewer(); }
}

async function renderViewer() {
  const v = $('.viewer');
  const it = S.items[viewerIdx];
  if (!v || !it) return;
  const media = it.kind === 'document'
    ? (/\.(pdf|txt|md)$/i.test(it.filename)
      ? h('iframe', { src: `/media/${it.id}`, title: it.filename, style: { width: '100%', height: '100vh', border: 'none', background: '#fff' } })
      : h('div', { style: { textAlign: 'center' } }, h('div', { style: { fontSize: '64px' } }, '📄'), h('p', {}, it.filename),
        h('a', { href: `/media/${it.id}`, style: { color: '#8fd3bd' } }, 'Open with this computer\'s app')))
    : it.kind === 'video'
    ? h('video', { src: `/media/${it.id}`, controls: true, autoplay: true, poster: it.thumb ? `/thumb/${it.id}?s=l` : null })
    : h('img', { src: it.thumb ? `/thumb/${it.id}?s=l` : '', alt: it.filename });
  if (it.kind === 'photo') { const full = new Image(); full.onload = () => { media.src = full.src; }; full.src = `/media/${it.id}`; }
  const info = h('div', { class: 'info' }, h('div', { class: 'muted' }, 'Loading…'));
  put(v, 
    h('div', { class: 'stage' }, media,
      h('button', { class: 'nav prev', onclick: () => step(-1), 'aria-label': 'Previous' }, '‹'),
      h('button', { class: 'nav next', onclick: () => step(1), 'aria-label': 'Next' }, '›'),
      h('button', { class: 'close', onclick: closeViewer }, 'Close (Esc)')),
    info);
  const d = await guard(() => api(`/api/photo/${it.id}`));
  if (!d || S.items[viewerIdx] !== it) return;
  const byGroup = {};
  for (const t of d.tags) (byGroup[t.grp] = byGroup[t.grp] || []).push(t);
  const org = organizeOn();
  const tagEl = (t) => h('span', { class: `tag ${t.status}`, title: `${t.source === 'claude' ? 'Suggested by Claude' : t.source === 'file' ? 'From the file' : t.source === 'user' ? 'Added by family' : t.source === 'face' ? (t.confidence < 1 ? 'Recognized face' : 'Face named by family') : t.source}${t.confidence < 1 ? `, ${Math.round(t.confidence * 100)}% sure` : ''}${t.status === 'review' ? ' (needs a check)' : ''}` },
    t.name.split('/').join(' › '), t.status === 'review' ? ' ?' : '',
    org && t.status !== 'rejected' ? h('button', { class: 'link', style: { color: '#ccc', padding: 0 }, 'aria-label': 'Remove tag', onclick: async () => {
      if (await guard(() => api('/api/tags', { ids: [it.id], remove: [t.id] }))) renderViewer();
    } }, '×') : null);
  const ageLine = d.ages.length ? d.ages.map((a) => `${a.name} ${a.age}`).join(', ') : null;
  put(info, 
    h('h2', { style: { marginTop: 0 } }, fmtDate(d.taken_at, true)),
    h('div', { class: UNCERTAIN.has(d.date_source) ? 'warn small' : 'muted small' }, 'Date from ', SOURCE_LABEL[d.date_source] || 'unknown'),
    ageLine ? h('div', { class: 'small', style: { marginTop: '4px' } }, 'Ages: ', ageLine) : null,
    h('dl', {},
      h('dt', {}, 'File'), h('dd', {}, d.filename),
      h('dt', {}, 'Folder'), h('dd', {}, h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0, textAlign: 'left' }, onclick: () => { closeViewer(); resetFilterOnly(); S.f.folder = d.folder; S.q = ''; showLibrary(); } }, d.folder || '(top of drive)')),
      d.event && (d.event.name || d.event.place) ? [h('dt', {}, 'Event'), h('dd', {}, [d.event.name, d.event.place].filter(Boolean).join(' · '))] : null,
      d.camera_model ? [h('dt', {}, 'Camera'), h('dd', {}, [d.camera_make, d.camera_model].filter(Boolean).join(' '))] : null,
      d.width ? [h('dt', {}, 'Size'), h('dd', {}, `${d.width} × ${d.height} · ${fmtBytes(d.size)}`)] : [h('dt', {}, 'Size'), h('dd', {}, fmtBytes(d.size))],
      d.lat != null ? [h('dt', {}, 'GPS'), h('dd', {}, `${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}`)] : null,
      d.status !== 'ok' ? [h('dt', {}, 'Problem'), h('dd', { class: 'bad' }, d.error || d.status)] : null),
    GROUPS.filter((g) => byGroup[g]).map((g) => h('div', { style: { margin: '8px 0' } }, h('div', { class: 'small muted' }, g), byGroup[g].map(tagEl))),
    !d.tags.length ? h('div', { class: 'muted small' }, 'No tags yet.') : null,
    org ? h('div', { class: 'row', style: { marginTop: '12px' } },
      h('button', { onclick: () => addTagDialog([it.id], renderViewer) }, 'Add tag'),
      h('button', { onclick: () => thisIsDialog([it.id], renderViewer) }, 'This is…'),
      h('button', { onclick: () => setDateDialog([it.id], renderViewer) }, 'Set date'))
      : h('p', { class: 'small muted' }, 'Turn on Organize to add or fix tags.'),
    h('div', { style: { marginTop: '16px' } },
      h('div', { class: 'small muted' }, 'Stories'),
      d.stories.length ? d.stories.map((s) => h('div', { style: { background: '#262624', borderRadius: '8px', padding: '8px 10px', margin: '6px 0' } },
        h('div', { class: 'small muted' }, storyAbout(s, d), s.author ? ` · ${s.author}` : ''),
        s.title ? h('b', {}, s.title) : null,
        h('div', { style: { whiteSpace: 'pre-wrap' } }, s.body),
        org ? h('div', { class: 'row' },
          h('button', { class: 'link', style: { color: '#8fd3bd' }, onclick: () => storyDialog(d, renderViewer, s) }, 'Edit'),
          h('button', { class: 'link', style: { color: '#8fd3bd' }, onclick: async () => {
            if (confirm('Delete this story?') && await guard(() => api('/api/stories/delete', { id: s.id }))) renderViewer();
          } }, 'Delete')) : null))
        : h('div', { class: 'small muted' }, 'No stories yet.'),
      org ? h('button', { style: { marginTop: '6px' }, onclick: () => storyDialog(d, renderViewer) }, 'Add a story') : null),
    d.dupes.length ? h('div', { style: { marginTop: '14px' } }, h('div', { class: 'small muted' }, 'Same file also at'), d.dupes.map((x) => h('div', { class: 'small' }, x.path))) : null,
    h('div', { class: 'small muted', style: { marginTop: '14px', wordBreak: 'break-all' } }, d.path),
    !d.browser_can_show && d.kind === 'video' ? h('p', { class: 'small warn' }, 'This video format may not play in the browser. Open it from the folder instead.') : null);
}

function storyAbout(s, d) {
  if (s.target === 'photo') return 'This photo';
  if (s.target === 'event') return d && d.event && d.event.name ? `Event: ${d.event.name}` : 'This event';
  if (s.target === 'person') return `About ${s.target_key}`;
  return `About ${s.target_key}`;
}

function storyDialog(d, after, existing) {
  // d: photo detail, or {event: {...}} for an event card
  const opts = [];
  if (d.id) opts.push(['photo', d.path, 'Just this photo']);
  if (d.event) opts.push(['event', String(d.event.id), `The whole event${d.event.name ? ': ' + d.event.name : ''} (${d.event.photo_count} items)`]);
  for (const t of (d.tags || [])) {
    if (t.status === 'rejected') continue;
    if (t.grp === 'People') opts.push(['person', t.name, `${t.name} (shows on every photo of them)`]);
    if (t.grp === 'Places') { const n = t.name.split('/').pop(); opts.push(['place', n, `${n} (shows on every photo there)`]); }
  }
  const target = h('select', {}, opts.map(([t, k, l], i) => h('option', { value: i, selected: existing && existing.target === t && existing.target_key === k }, l)));
  if (existing) target.disabled = true;
  const title = h('input', { type: 'text', value: existing ? existing.title || '' : '', placeholder: 'Optional title, e.g. Visiting Grandma, summer 1994' });
  const body = h('textarea', { rows: 6, placeholder: 'e.g. We flew out to see Grandma and stayed for a week. She taught us to make pie.' });
  body.value = existing ? existing.body : '';
  const author = h('input', { type: 'text', value: existing ? existing.author || '' : (localStorage.getItem('fp-author') || ''), placeholder: 'Your name' });
  modal(existing ? 'Edit story' : 'Add a story', h('div', {},
    h('label', {}, 'This story is about'), target, h('label', {}, 'Title'), title, h('label', {}, 'Story'), body, h('label', {}, 'Written by'), author,
    h('p', { class: 'small muted' }, 'Stories are saved on this drive with the photos, and searching for any word in them finds these photos.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
    const [t, k] = existing ? [existing.target, existing.target_key] : opts[Number(target.value)];
    localStorage.setItem('fp-author', author.value);
    const r = await guard(() => api('/api/stories', { id: existing ? existing.id : null, target: t, key: k, title: title.value, body: body.value, author: author.value }));
    if (r) { close(); toast('Story saved.'); if (after) after(); }
  } }, 'Save')]);
}

// ---------------------------------------------------------------- events
async function viewEvents(v) {
  const status = h('select', {}, [['', 'All events'], ['untagged', 'Not tagged yet'], ['review', 'Needs a check'], ['tagged', 'Tagged by Claude'], ['confirmed', 'Confirmed']].map(([k, l]) => h('option', { value: k }, l)));
  const box = h('div', { class: 'events' }, h('div', { class: 'muted' }, 'Loading…'));
  put(v, h('main', { class: 'content' },
    h('div', { class: 'row' }, h('h2', { style: { margin: 0 } }, 'Events'), status, h('span', { class: 'muted small' }, 'Groups of photos from the same folder taken close together. Claude names them with the specific place and occasion; you can confirm or fix them.')),
    h('div', { style: { height: '12px' } }), box));
  const load = async () => {
    const r = await guard(() => api('/api/events' + (status.value ? `?status=${status.value}` : '')));
    if (!r) return;
    put(box);
    if (!r.events.length) add(box, h('div', { class: 'empty' }, 'No events here.'));
    for (const e of r.events.slice(0, 600)) {
      const name = h('input', { type: 'text', value: e.name || '', placeholder: 'Event name, e.g. 2005 Lake Tahoe Trip', disabled: !organizeOn() });
      const place = h('input', { type: 'text', value: e.place || '', placeholder: 'Place, e.g. USA/California/Lake Tahoe', disabled: !organizeOn() });
      const open = () => { resetFilterOnly(); S.f.event = e.id; S.q = ''; S.view = 'photos'; showLibrary(); };
      add(box, h('div', { class: 'event' },
        e.cover_id ? h('img', { src: `/thumb/${e.cover_id}?s=l`, alt: '', onclick: open, loading: 'lazy' }) : h('div', { style: { height: '40px' } }),
        h('div', { class: 'body' },
          h('div', { class: 'row' }, h('b', {}, e.name || (e.folder || '(top of drive)').split('/').pop()), h('span', { class: 'spacer' }), h('span', { class: 'badge' + (e.status === 'untagged' ? ' grey' : '') }, e.status)),
          h('div', { class: 'small muted' }, `${e.start_at ? fmtDate(e.start_at) : 'Unknown date'}${e.end_at && e.end_at.slice(0, 10) !== (e.start_at || '').slice(0, 10) ? ' – ' + fmtDate(e.end_at) : ''} · ${e.photo_count} ${e.photo_count === 1 ? 'item' : 'items'}`),
          h('div', { class: 'small muted', style: { wordBreak: 'break-all' } }, e.folder),
          name, place,
          h('div', { class: 'row' }, h('button', { onclick: open }, 'View photos'),
            organizeOn() ? h('button', { onclick: () => storyDialog({ event: e }, load) }, 'Add story') : null,
            organizeOn() ? h('button', { class: 'primary', onclick: async () => {
              if (await guard(() => api('/api/events', { id: e.id, name: name.value, place: place.value }))) { toast('Event confirmed.'); S.tagsCache = null; }
            } }, 'Confirm') : null))));
    }
  };
  status.addEventListener('change', load);
  load();
}

// ---------------------------------------------------------------- people
// Faces are found by a background job, grouped by look, and named here. Naming a group (after
// clicking away the faces that don't belong) confirms those faces and finds the same person in
// every other photo, which tags them so search finds them.
let facePoll = null;
const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : (many || one + 's')}`;

function faceTile(f, marked) {
  const tip = [f.taken_at ? fmtDate(f.taken_at) : 'Unknown date', f.path, f.match != null ? `${Math.round(f.match * 100)}% alike` : null].filter(Boolean).join('\n');
  const el = h('button', { class: 'face' + (marked.has(f.id) ? ' off' : ''), title: tip + '\nClick to mark as not belonging. Double-click to open the photo.' },
    h('img', { src: `/face/${f.id}`, alt: '', loading: 'lazy' }));
  el.addEventListener('click', () => { if (marked.has(f.id)) marked.delete(f.id); else marked.add(f.id); el.classList.toggle('off', marked.has(f.id)); });
  el.addEventListener('dblclick', () => openPhotoById(f.photo_id));
  return el;
}
function faceGrid(list, marked) { return h('div', { class: 'faces' }, list.map((f) => faceTile(f, marked))); }

async function openPhotoById(pid) {
  const d = await guard(() => api(`/api/photo/${pid}`));
  if (!d) return;
  S.items = [{ id: d.id, kind: d.kind, thumb: d.thumb, filename: d.filename, taken_at: d.taken_at }];
  openViewer(0);
}

function peopleList(people) {
  return h('datalist', { id: 'peoplelist' }, people.map((p) => h('option', { value: p.name })));
}

// "These are <name>": name every face in the list except the marked ones; marked ones leave the group.
async function nameFaces(ids, marked, name, after) {
  if (!organizeOn()) return toast('Turn on Organize (top right) to name people.');
  name = (name || '').trim();
  if (!name) return toast('Type a name first.');
  const keep = ids.filter((i) => !marked.has(i));
  const out = [...marked].filter((i) => ids.includes(i));
  // the clicked-away faces aren't this person: remember that so matching never puts them back
  if (out.length) await guard(() => api('/api/faces/not', { face_ids: out, name }));
  if (!keep.length) { toast('Every face was marked as not belonging.'); return after && after(); }
  const r = await guard(() => api('/api/faces/name', { face_ids: keep, name }));
  if (r) { toast(`Named ${plural(r.named, 'face')} ${r.name}. ${r.name} is now in ${plural(r.photos, 'photo')}.`); S.tagsCache = null; }
  if (after) after();
}

async function facePanel(v, people) {
  const st = await guard(() => api('/api/faces/status'));
  const box = h('div', { class: 'panel' });
  if (!st) return box;
  const sm = st.summary, job = st.job;
  const running = job && ['starting', 'downloading', 'finding', 'matching', 'grouping'].includes(job.state);
  clearTimeout(facePoll);
  if (!st.support.ok) return put(box, h('div', { class: 'muted' }, st.support.reason));
  const start = h('button', { class: sm.photos_checked ? '' : 'primary', onclick: async () => {
    if (await guard(() => api('/api/faces/scan', {}))) viewPeople(v);
  } }, sm.photos_checked ? 'Check new photos for faces' : 'Find faces');
  let line;
  if (running) {
    const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
    line = h('div', {},
      h('div', {}, job.state === 'downloading' ? job.message : job.state === 'finding'
        ? `Looking for faces: ${job.done.toLocaleString()} of ${job.total.toLocaleString()} photos, ${plural(job.faces, 'face')} so far`
        : job.state === 'matching' ? 'Matching faces to the people you\'ve named…' : job.state === 'grouping' ? 'Grouping look-alike faces…' : 'Starting…'),
      job.state === 'finding' ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: pct + '%' } })) : null,
      h('div', { class: 'small muted', style: { wordBreak: 'break-all' } }, job.current || ''),
      h('button', { onclick: async () => { await api('/api/faces/cancel', {}); viewPeople(v); } }, 'Stop'));
    facePoll = setTimeout(() => { if (S.view === 'people' && $('#view') === v) viewPeople(v); }, 1500);
  } else {
    line = h('div', {},
      sm.faces ? h('div', {}, `${plural(sm.faces, 'face')} found in ${plural(sm.photos_checked, 'photo')} checked. `,
        `${sm.confirmed.toLocaleString()} confirmed, ${sm.auto.toLocaleString()} recognized automatically, ${plural(sm.groups, 'group')} to name.`)
        : h('div', {}, 'Find the faces in every photo, then name each group of look-alikes once. Everyone you name is found in the rest of your photos too, and becomes searchable.'),
      sm.photos_to_check ? h('div', { class: 'small muted' }, `${plural(sm.photos_to_check, 'photo')} not checked yet. Nothing in your photos is changed; faces are kept in the library folder. The first run gets the face models (about 39 MB) if this copy of the app doesn't have them.`) : null,
      job && job.message && ['done', 'error', 'cancelled'].includes(job.state) ? h('div', { class: 'small ' + (job.state === 'error' ? 'bad' : 'muted') }, job.message) : null,
      h('div', { class: 'row', style: { marginTop: '8px' } }, sm.photos_to_check || !sm.photos_checked ? start : null));
  }
  return put(box, line);
}

function groupCard(g, v) {
  const marked = new Set();
  const name = h('input', { type: 'text', list: 'peoplelist', placeholder: 'Who is this?' });
  const reload = () => viewPeople(v);
  const allIds = async () => ((await guard(() => api(`/api/faces/group/${g.id}`))) || { faces: [] }).faces.map((f) => f.id);
  const dates = g.first ? (g.first.slice(0, 4) === (g.last || '').slice(0, 4) ? g.first.slice(0, 4) : `${g.first.slice(0, 4)}–${(g.last || '').slice(0, 4)}`) : '';
  return h('div', { class: 'panel facegroup' },
    h('div', { class: 'row' }, h('b', {}, plural(g.faces, 'face')), h('span', { class: 'muted small' }, `in ${plural(g.photos, 'photo')}${dates ? ' · ' + dates : ''}`)),
    faceGrid(g.sample, marked),
    g.faces > g.sample.length ? h('div', { class: 'small muted' }, `+ ${(g.faces - g.sample.length).toLocaleString()} more`) : null,
    g.guess ? h('div', { class: 'row small', style: { marginTop: '6px' } }, `Looks like ${g.guess.name}?`,
      h('button', { onclick: async () => nameFaces(await allIds(), marked, g.guess.name, reload) }, `Yes, ${g.guess.name}`)) : null,
    h('div', { class: 'row', style: { marginTop: '6px' } }, name,
      h('button', { class: 'primary', onclick: async () => nameFaces(await allIds(), marked, name.value, reload) }, 'Name'),
      h('button', { onclick: () => groupDialog(g, v) }, g.faces > g.sample.length ? `See all ${g.faces}` : 'Check'),
      h('button', { class: 'link', title: 'Strangers, crowds, or things that aren\'t faces. They won\'t be shown again.', onclick: async () => {
        if (!organizeOn()) return toast('Turn on Organize (top right) first.');
        if (!confirm('Hide these faces? Use this for strangers or things that aren\'t faces.')) return;
        const ids = await allIds();
        if (await guard(() => api('/api/faces/ignore', { face_ids: ids }))) reload();
      } }, 'Don\'t know them')));
}

async function groupDialog(g, v) {
  const r = await guard(() => api(`/api/faces/group/${g.id}`));
  if (!r) return;
  const marked = new Set();
  const name = h('input', { type: 'text', list: 'peoplelist', placeholder: 'Who is this?', value: g.guess ? g.guess.name : '' });
  modal(`${plural(r.faces.length, 'face')} that look alike`, h('div', {},
    h('p', { class: 'small muted' }, 'Click any face that isn\'t the same person (it turns red), then type the name. The faces you clicked go back to the unsorted pile. Double-click a face to see the whole photo.'),
    faceGrid(r.faces, marked), h('label', {}, 'Name'), name),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: () => nameFaces(r.faces.map((f) => f.id), marked, name.value, () => { close(); viewPeople(v); }) }, 'Save')], 'wide');
}

async function personDialog(p, v) {
  const r = await guard(() => api('/api/faces/person?name=' + encodeURIComponent(p.name)));
  if (!r) return;
  const mk = { suggested: new Set(), auto: new Set(), user: new Set() };
  const done = (close) => { close(); viewPeople(v); };
  const act = async (url, ids, extra = {}) => ids.length ? guard(() => api(url, Object.assign({ face_ids: ids }, extra))) : true;
  let closeFn;
  const section = (key, title, help, buttons) => r[key].length ? h('div', { style: { marginTop: '10px' } },
    h('div', { class: 'row' }, h('b', {}, `${title} (${r[key].length.toLocaleString()})`), h('span', { class: 'spacer' }), buttons),
    h('div', { class: 'small muted' }, help), faceGrid(r[key], mk[key])) : null;
  closeFn = modal(`${p.name}'s faces`, h('div', {},
    !r.suggested.length && !r.auto.length && !r.user.length ? h('p', { class: 'muted' }, 'No faces named yet. Name a group of faces above to start.') : null,
    section('suggested', 'Might be ' + p.name, 'Click the ones that aren\'t, then confirm the rest. Confirmed faces help find more photos.',
      h('button', { class: 'primary', onclick: async () => {
        const ids = r.suggested.map((f) => f.id);
        if (await act('/api/faces/not', ids.filter((i) => mk.suggested.has(i)), { name: p.name }) && await act('/api/faces/confirm', ids.filter((i) => !mk.suggested.has(i)))) done(closeFn);
      } }, 'Confirm the rest')),
    section('auto', 'Recognized automatically', 'Found by matching. Click any that aren\'t ' + p.name + ' and remove them.',
      h('button', { onclick: async () => { if (await act('/api/faces/not', [...mk.auto], { name: p.name })) done(closeFn); } }, 'Remove marked')),
    section('user', 'Confirmed', 'Named by your family.',
      h('button', { onclick: async () => { if (await act('/api/faces/not', [...mk.user], { name: p.name })) done(closeFn); } }, 'Remove marked'))),
  (close) => [h('button', { onclick: close }, 'Close')], 'wide');
}

async function unsortedSection(v) {
  const marked = new Set();
  const body = h('div', {}, h('div', { class: 'muted small' }, 'Loading…'));
  const load = async () => {
    const r = await guard(() => api('/api/faces/unsorted'));
    if (!r) return;
    const name = h('input', { type: 'text', list: 'peoplelist', placeholder: 'Name for the faces you clicked' });
    put(body, !r.total ? h('div', { class: 'muted small' }, 'No unsorted faces.') : [
      h('p', { class: 'small muted' }, `Faces that didn't match anyone else yet (${r.total.toLocaleString()}${r.total > r.faces.length ? `, showing the clearest ${r.faces.length}` : ''}). Click faces to pick them, then name them or hide them.`),
      faceGrid(r.faces, marked),
      h('div', { class: 'row', style: { marginTop: '8px' } }, name,
        h('button', { class: 'primary', onclick: () => {
          const ids = [...marked];
          if (!ids.length) return toast('Click some faces first.');
          nameFaces(ids, new Set(), name.value, () => viewPeople(v));
        } }, 'Name picked faces'),
        h('button', { onclick: async () => {
          if (!organizeOn()) return toast('Turn on Organize (top right) first.');
          if (marked.size && await guard(() => api('/api/faces/ignore', { face_ids: [...marked] }))) load();
        } }, 'Hide picked faces'))]);
  };
  const det = h('details', { class: 'panel' }, h('summary', {}, 'Unsorted faces'), body);
  det.addEventListener('toggle', () => { if (det.open) load(); }, { once: true });
  return det;
}

async function viewPeople(v) {
  const r = await guard(() => api('/api/people'));
  if (!r) return;
  const org = organizeOn();
  const panel = await facePanel(v, r.people);
  const groups = await api('/api/faces/groups').catch(() => ({ total: 0, groups: [] }));
  if (S.view !== 'people' || $('#view') !== v) return;
  const rows = r.people.map((p) => {
    const bd = h('input', { type: 'text', value: p.birth_date || '', placeholder: 'YYYY-MM-DD', disabled: !org, style: { width: '120px' } });
    const al = h('input', { type: 'text', value: p.aliases || '', placeholder: 'nicknames, comma separated', disabled: !org });
    const rn = h('input', { type: 'text', value: p.name, disabled: !org });
    const f = p.faces;
    return h('tr', {},
      h('td', { class: 'avatar' }, f && f.face_id ? h('img', { src: `/face/${f.face_id}`, alt: '' }) : h('span', { class: 'noface' }, p.name.slice(0, 1).toUpperCase())),
      h('td', {}, rn),
      h('td', {}, h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = p.name; S.view = 'photos'; showLibrary(); } }, plural(p.n, 'photo'))),
      h('td', {}, f ? h('button', { class: f.suggested ? '' : 'link', onclick: () => personDialog(p, v) },
        f.suggested ? `Check ${plural(f.suggested, 'face')}` : `${(f.confirmed + f.auto).toLocaleString()} faces`) : h('span', { class: 'muted small' }, '—')),
      h('td', {}, bd), h('td', {}, al),
      h('td', {}, org ? h('button', { onclick: async () => {
        const ok = await guard(() => api('/api/people', { name: p.name, rename_to: rn.value, birth_date: bd.value, aliases: al.value }));
        if (ok) { toast(rn.value !== p.name ? `Saved. ${p.name} is now ${rn.value}.` : 'Saved.'); S.tagsCache = null; viewPeople(v); }
      } }, 'Save') : null));
  });
  const newName = h('input', { type: 'text', placeholder: 'Name' });
  const newBd = h('input', { type: 'text', placeholder: 'Birth date YYYY-MM-DD' });
  let shown = groups.groups.length;
  const groupBox = h('div', { class: 'facegroups' }, groups.groups.map((g) => groupCard(g, v)));
  const more = groups.total > shown ? h('button', { onclick: async () => {
    const g2 = await guard(() => api('/api/faces/groups?offset=' + shown));
    if (!g2) return;
    g2.groups.forEach((g) => groupBox.append(groupCard(g, v)));
    shown += g2.groups.length;
    if (shown >= g2.total) more.remove();
  } }, 'Show more groups') : null;
  put(v, h('main', { class: 'content', style: { maxWidth: '1200px' } },
    peopleList(r.people),
    h('h2', {}, 'People'),
    !org ? h('p', { class: 'warn' }, 'Turn on Organize (top right) to name faces and edit people.') : null,
    panel,
    groups.total ? [
      h('h2', {}, `Name these faces (${plural(groups.total, 'group')})`),
      h('p', { class: 'muted small' }, 'Each group is faces that look alike. Groups can have mistakes: click any face that doesn\'t belong (it turns red) before you name the group. A person can have several groups (as a baby, as an adult); give them the same name.'),
      groupBox, more] : null,
    h('h2', {}, 'Everyone'),
    h('p', { class: 'muted small' }, 'Birth dates make searches like "Alex when he was 10" work. To merge two names (for example "Mom" and "Mary"), rename one to match the other.'),
    h('div', { class: 'panel' }, r.people.length ? h('table', { class: 'list' },
      h('tr', {}, ['', 'Name', 'Photos', 'Faces', 'Birth date', 'Nicknames', ''].map((x) => h('th', {}, x))), rows)
      : h('div', { class: 'muted' }, 'No people yet. Find faces above and name a group, or select photos and use Add tag › People.')),
    org ? h('div', { class: 'panel row' }, h('b', {}, 'Add a person'), newName, newBd, h('button', { onclick: async () => {
      if (await guard(() => api('/api/people', { name: newName.value, birth_date: newBd.value }))) viewPeople(v);
    } }, 'Add')) : null,
    await unsortedSection(v)));
}

// ---------------------------------------------------------------- review
async function viewReview(v) {
  const r = await guard(() => api('/api/review'));
  if (!r) return;
  const org = organizeOn();
  const groups = {};
  for (const it of r.items) (groups[`${it.grp}|${it.name}`] = groups[`${it.grp}|${it.name}`] || []).push(it);
  const decide = async (decisions) => {
    if (!org) return toast('Turn on Organize (top right) to confirm tags.');
    if (await guard(() => api('/api/review', { decisions }))) { await refreshLib(); viewReview(v); }
  };
  put(v, h('main', { class: 'content', style: { maxWidth: '1100px' } },
    h('h2', {}, 'Review Claude\'s suggestions'),
    h('p', { class: 'muted' }, 'These are tags Claude wasn\'t sure about. Keep the right ones and drop the wrong ones. Specific places only get applied automatically when Claude has strong evidence.'),
    !Object.keys(groups).length ? h('div', { class: 'empty' }, 'Nothing to review right now.') : null,
    Object.entries(groups).map(([key, items]) => {
      const [grp, name] = key.split('|');
      return h('div', { class: 'panel reviewgroup' },
        h('div', { class: 'row' }, h('span', { class: 'badge' }, grp), h('b', {}, name.split('/').join(' › ')), h('span', { class: 'muted small' }, `${items.length} photos`),
          h('span', { class: 'spacer' }),
          h('button', { onclick: () => decide([{ tag_id: items[0].tag_id, accept: true, all: true }]) }, 'Keep all'),
          h('button', { onclick: () => decide([{ tag_id: items[0].tag_id, accept: false, all: true }]) }, 'Drop all')),
        items[0].note ? h('div', { class: 'small muted' }, items[0].note) : null,
        h('div', { class: 'thumbs', style: { marginTop: '8px' } }, items.map((it) => h('div', { class: 't' },
          h('img', { src: `/thumb/${it.photo_id}`, alt: '', loading: 'lazy' }),
          h('div', { class: 'row small' }, `${Math.round(it.confidence * 100)}%`, h('span', { class: 'spacer' }),
            h('button', { class: 'link', title: 'Keep', onclick: () => decide([{ photo_id: it.photo_id, tag_id: it.tag_id, accept: true }]) }, '✓'),
            h('button', { class: 'link', title: 'Drop', onclick: () => decide([{ photo_id: it.photo_id, tag_id: it.tag_id, accept: false }]) }, '✗'))))));
    })));
}

// ---------------------------------------------------------------- places
async function viewPlaces(v) {
  const r = await guard(() => api('/api/places'));
  if (!r) return;
  put(v, h('main', { class: 'content', style: { maxWidth: '900px' } },
    h('h2', {}, 'Known places'),
    h('p', { class: 'muted' }, 'Places your family has taught Claude. Select photos and choose "This is…" to add one. Claude uses these on every tagging run to recognize the same place in other photos, and the list travels with the drive.'),
    !r.places.length ? h('div', { class: 'empty' }, 'No places yet.') : null,
    r.places.map((p) => h('div', { class: 'panel' },
      h('div', { class: 'row' }, h('b', {}, p.name), p.location ? h('span', { class: 'muted' }, p.location.split('/').join(' › ')) : null, h('span', { class: 'spacer' }),
        h('span', { class: 'small muted' }, p.years && p.years.length ? p.years.join('–') : ''),
        h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = p.name; S.view = 'photos'; showLibrary(); } }, `${(p.confirmed_photos || []).length} confirmed photos`)),
      p.visual_cues ? h('div', { class: 'small' }, 'Looks like: ', p.visual_cues) : null))));
}

// ---------------------------------------------------------------- library
async function viewLibrary(v) {
  await refreshLib();
  const s = S.lib.stats;
  const stat = (label, val) => h('tr', {}, h('td', { class: 'muted' }, label), h('td', {}, val));
  const plans = await api('/api/plans').catch(() => ({ plans: [] }));
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  put(v, h('main', { class: 'content', style: { maxWidth: '900px' } },
    h('h2', {}, S.lib.name),
    h('div', { class: 'panel' }, h('table', { class: 'list' },
      stat('Drive', `${S.drive ? S.drive.label || '' : ''} ${S.drive ? '(' + S.drive.letter + ')' : ''}`),
      stat('Catalog kept', S.lib.stored_on === 'computer' ? 'On this computer (the drive itself is not written to)' : 'On the drive, in _PhotoLibrary'),
      stat('Photos', (s.photos || 0).toLocaleString()), stat('Videos', (s.videos || 0).toLocaleString()),
      s.documents ? stat('Documents', s.documents.toLocaleString()) : null, stat('Stories', (s.stories || 0).toLocaleString()),
      stat('Total size', fmtBytes(s.bytes)), stat('Years', s.first_year ? `${s.first_year} – ${s.last_year}` : '—'),
      stat('Approximate dates', (s.uncertain || 0).toLocaleString()), stat('With GPS', (s.gps || 0).toLocaleString()),
      stat('Tagged', (s.tagged || 0).toLocaleString()), stat('Events', `${s.events} (${s.events_untagged} not tagged yet)`),
      s.damaged ? stat('Damaged files', s.damaged) : null, s.missing ? stat('Missing since last scan', s.missing) : null,
      stat('Last scan', S.lib.last_scan ? fmtDate(S.lib.last_scan, true) : 'never')),
      h('div', { class: 'row', style: { marginTop: '10px' } },
        h('button', { onclick: () => S.drive && scanDialog(S.drive, true) }, 'Rescan for new photos'))),
    h('h2', {}, 'Claude tagging'),
    h('div', { class: 'panel' },
      h('p', { class: 'muted' }, 'Claude tags events in scheduled runs: specific places when it\'s sure, occasions, activities and things. It works through a list of untagged events in _PhotoLibrary/claude-work and keeps that list up to date itself. Its results are picked up automatically whenever the app is open; anything unsure goes to Review.'),
      h('div', { class: 'row' },
        h('button', { onclick: async () => {
          if (!confirm('Replace Claude\'s to-do list with every event that is still untagged? Claude\'s finished work is kept.')) return;
          out.textContent = 'Writing…';
          const r = await guard(() => api('/api/claude/worklist', {}));
          out.textContent = r ? `New to-do list for Claude: ${r.events.toLocaleString()} untagged events (${r.photos.toLocaleString()} photos and videos).` : '';
        } }, 'Generate full tagging list'),
        h('button', { onclick: async () => {
          const r = await guard(() => api('/api/claude/import', {}));
          if (r) { out.textContent = r.files ? `Imported ${r.files} file(s): ${r.applied} tags applied, ${r.review} to review, ${r.events} events named, ${r.dates} dates estimated.` : 'No new results from Claude yet.'; S.tagsCache = null; await refreshLib(); }
        } }, 'Import Claude\'s new tags')), out),
    h('h2', {}, 'Bring in tags and stories from another drive'),
    mergePanel(),
    h('h2', {}, 'Import file fingerprints from a survey'),
    inventoryPanel(),
    h('h2', {}, 'Plans'),
    h('div', { class: 'panel' },
      h('p', { class: 'muted' }, 'Proposed changes to files (moves, renames, duplicates set aside). Nothing here runs by itself; each plan is applied by a script that asks first and writes an undo file.'),
      !plans.plans.length ? h('div', { class: 'muted' }, 'No plans yet.') : plans.plans.map((p) => h('details', {}, h('summary', {}, `${p.name} (${fmtBytes(p.size)})`), h('pre', { class: 'plan' }, p.preview))))));
}

boot().catch((e) => { put(app(), h('div', { class: 'picker' }, h('h1', {}, 'Family Photos'), h('p', { class: 'bad' }, e.message))); });
