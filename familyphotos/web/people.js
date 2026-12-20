/* people.js: the People page (under Manage). Faces are found by a background job, grouped by look, and
 * named here; naming faces confirms them and finds the same person in every other photo, which tags them so
 * search finds them. Also: the face sorter (pick faces, put them under any name), the Faces list in the photo
 * viewer, People details (relationships, known from, where they live, work or school) and the People map.
 * Loaded after app.js and uses its helpers ($, h, put, add, api, apiRaw, guard, busy, toast, modal, S, plural,
 * fmtDate, organizeOn, openViewerList, renderViewer, viewPlaces, resetFilterOnly, showLibrary, renderView). */
let facePoll = null;

// ---------------------------------------------------------------- shared bits
// One list of names for every "who is this?" box, on whichever page or dialog is open.
let peopleNames = [];
let peopleNamesAt = 0;
function setPeopleList(names) {
  peopleNames = names.slice();
  peopleNamesAt = Date.now();
  let dl = document.getElementById('peoplelist');
  if (!dl) { dl = h('datalist', { id: 'peoplelist' }); document.body.append(dl); }
  put(dl, names.map((n) => h('option', { value: n })));
}
async function ensurePeopleList() {
  if (Date.now() - peopleNamesAt < 30000 && document.getElementById('peoplelist')) return;
  const r = await api('/api/people').catch(() => null);
  if (r) setPeopleList(r.people.map((p) => p.name));
}
const faceDate = (f) => f.taken_at ? fmtDate(f.taken_at) : 'Unknown date';
const pct = (x) => `${Math.round(x * 100)}%`;
const SOURCE_WORD = { user: 'Confirmed', auto: 'Recognized', suggested: 'A guess' };

// Open the photo a face is in. From a dialog, the photo opens on top of it (Esc or ✕ comes back to the dialog,
// with everything you picked still picked), and the face is outlined.
let viewerFaceFocus = null;
async function openFacePhoto(pid, faceId) {
  const d = await guard(() => api(`/api/photo/${pid}`));
  if (!d) return;
  viewerFaceFocus = faceId || null;
  const overDialog = !!$('.modal-bg');
  openViewerList([{ id: d.id, kind: d.kind, thumb: d.thumb, filename: d.filename, taken_at: d.taken_at, width: d.width, height: d.height }], 0);
  const v = $('.viewer');
  if (v) v.classList.toggle('over', overDialog);
}
const openPhotoById = (pid) => openFacePhoto(pid);

// A face on a group card: click marks it as not belonging (it stays visible, with a red ring).
function faceTile(f, marked) {
  const tip = [faceDate(f), f.path, f.match != null ? `${pct(f.match)} alike` : null].filter(Boolean).join('\n');
  const el = h('button', { class: 'face' + (marked.has(f.id) ? ' off' : ''), title: tip + '\nClick to mark as not belonging. Double-click to open the photo.' },
    h('img', { src: `/face/${f.id}`, alt: '', loading: 'lazy' }));
  el.addEventListener('click', () => { if (marked.has(f.id)) marked.delete(f.id); else marked.add(f.id); el.classList.toggle('off', marked.has(f.id)); });
  el.addEventListener('dblclick', () => openFacePhoto(f.photo_id, f.id));
  return el;
}
function faceGrid(list, marked) { return h('div', { class: 'faces' }, list.map((f) => faceTile(f, marked))); }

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
  if (r) { toast(`Named ${plural(r.named, 'face')} ${r.name}. ${r.name} is now in ${plural(r.photos, 'photo')}.`); S.tagsCache = null; peopleNamesAt = 0; }
  if (after) after();
}

// ---------------------------------------------------------------- the face sorter
// One place to sort faces by hand: a group of look-alikes, everyone named after a person, or the unsorted pile.
// Click faces to pick them (Shift-click picks a run), then put the picked ones under any name, take them out,
// or set them aside. Picks are remembered per list, also when you close it or open a photo, and listed on the
// right. Faces can be shown bigger, and pointing at one shows it large on the right.
const FACE_PICKS = new Map();
function picksFor(key) { if (!FACE_PICKS.has(key)) FACE_PICKS.set(key, new Set()); return FACE_PICKS.get(key); }
const SORTS = {
  fit: ['Most alike first', (a, b) => (b.fit ?? 0) - (a.fit ?? 0)],
  unfit: ['Least alike first', (a, b) => (a.fit ?? 0) - (b.fit ?? 0)],
  alike: ['Most look-alikes first', (a, b) => (b.alike ?? 0) - (a.alike ?? 0)],
  old: ['Oldest first', (a, b) => (a.taken_at || '9').localeCompare(b.taken_at || '9')],
  new: ['Newest first', (a, b) => (b.taken_at || '').localeCompare(a.taken_at || '')],
};
function faceSize() { return Math.min(200, Math.max(56, +(localStorage.getItem('fp.faceSize') || 84))); }

// opts: { key, mode: 'group' | 'person' | 'pile' | 'unknown', name, guess, load: async () => faces[], sorts, onChange }
function sorterBody(opts) {
  const picked = picksFor(opts.key);
  let list = [];
  let last = null;
  let sort = opts.sorts[0];
  const grid = h('div', { class: 'faces sorter-grid' });
  grid.style.setProperty('--face', faceSize() + 'px');
  const count = h('span', { class: 'small muted' });
  const big = h('div', { class: 'sorter-preview' }, h('div', { class: 'small muted' }, 'Point at a face to see it bigger here. Double-click to see the whole photo.'));
  const pickedBox = h('div', { class: 'sorter-picked' });
  const nameBox = h('input', { type: 'text', list: 'peoplelist', placeholder: opts.mode === 'person' ? 'Move them to… (any name)' : 'Who is this?', 'aria-label': 'Name for the picked faces' });
  const body = h('div', { class: 'sorter' });
  const side = h('aside', { class: 'sorter-side' });
  const tiles = new Map();

  const preview = (f) => put(big,
    h('img', { src: `/face/${f.id}`, alt: '' }),
    h('div', { class: 'small' }, faceDate(f)),
    f.person && f.source ? h('div', { class: 'small' }, `${SOURCE_WORD[f.source] || ''} ${f.person}${f.match != null && f.source !== 'user' ? ` (${pct(f.match)})` : ''}`) : null,
    f.fit != null ? h('div', { class: 'small muted' }, `${pct(Math.max(0, f.fit))} like the rest of this list`) : null,
    f.tagged && f.tagged.length ? h('div', { class: 'small' }, `This photo is tagged ${f.tagged.join(', ')}`) : null,
    h('div', { class: 'small muted path' }, f.path),
    h('button', { class: 'link', onclick: () => openFacePhoto(f.photo_id, f.id) }, 'Open the photo'));
  const refreshPicked = () => {
    const shown = list.filter((f) => picked.has(f.id));
    count.textContent = `${plural(list.length, 'face')}${picked.size ? ` · ${picked.size.toLocaleString()} picked` : ''}`;
    put(pickedBox, h('div', { class: 'small' }, h('b', {}, `Picked (${shown.length.toLocaleString()})`),
      shown.length ? [' ', h('button', { class: 'link', onclick: () => { picked.clear(); redraw(); } }, 'Clear')] : null),
    shown.length ? h('div', { class: 'picked-strip' }, shown.slice(0, 120).map((f) => h('button', { class: 'mini', title: 'Click to unpick', onclick: () => toggle(f) }, h('img', { src: `/face/${f.id}`, alt: '' }))))
      : h('div', { class: 'small muted' }, opts.mode === 'group' ? 'Click the faces that are the person (or the ones that aren\'t) and use a button below.' : 'Click faces to pick them.'));
  };
  const toggle = (f, on) => {
    const want = on === undefined ? !picked.has(f.id) : on;
    if (want) picked.add(f.id); else picked.delete(f.id);
    const t = tiles.get(f.id);
    if (t) t.classList.toggle('picked', want);
    refreshPicked();
  };
  const tile = (f) => {
    const el = h('button', { class: 'face sorter-face' + (picked.has(f.id) ? ' picked' : ''), title: `${faceDate(f)}\n${f.path}\nClick to pick, Shift-click to pick a run, double-click to open the photo.` },
      h('img', { src: `/face/${f.id}`, alt: '', loading: 'lazy' }),
      opts.mode === 'person' && f.source ? h('span', { class: `src src-${f.source}` }, f.source === 'user' ? '✓' : f.source === 'auto' ? 'auto' : '?') : null,
      f.fit != null ? h('span', { class: 'fit' }, pct(Math.max(0, f.fit))) : f.alike ? h('span', { class: 'fit', title: `${f.alike} other unsorted faces look like this one` }, `×${f.alike + 1}`) : null,
      f.tagged && f.tagged.length ? h('span', { class: 'tagged', title: `This photo is tagged ${f.tagged.join(', ')}` }, '🏷') : null);
    el.addEventListener('click', (e) => {
      if (e.shiftKey && last != null) {
        const a = list.findIndex((x) => x.id === last), b = list.findIndex((x) => x.id === f.id);
        if (a >= 0 && b >= 0) { for (let i = Math.min(a, b); i <= Math.max(a, b); i++) toggle(list[i], true); last = f.id; return; }
      }
      last = f.id; toggle(f);
    });
    el.addEventListener('dblclick', () => openFacePhoto(f.photo_id, f.id));
    el.addEventListener('mouseenter', () => preview(f));
    el.addEventListener('focus', () => preview(f));
    tiles.set(f.id, el);
    return el;
  };
  const redraw = () => {
    tiles.clear();
    const sorted = list.slice().sort(SORTS[sort][1]);
    list = sorted;
    put(grid, sorted.length ? sorted.map(tile) : h('div', { class: 'muted small' }, 'No faces here now.'));
    refreshPicked();
  };
  const load = async () => {
    put(grid, h('div', { class: 'muted small' }, 'Loading…'));
    list = (await opts.load()) || [];
    const ids = new Set(list.map((f) => f.id));
    for (const id of [...picked]) if (!ids.has(id)) picked.delete(id);
    redraw();
  };
  const pickedIds = () => list.filter((f) => picked.has(f.id)).map((f) => f.id);
  const restIds = () => list.filter((f) => !picked.has(f.id)).map((f) => f.id);
  // every action: check, run, say what happened, forget the picks it used, load the list again
  const act = (label, fn, needPick = true) => h('button', { onclick: async (e) => {
    if (!organizeOn()) return toast('Turn on Organize (top right) first.');
    if (needPick && !pickedIds().length) return toast('Click some faces first.');
    const msg = await busy(e.currentTarget, 'Saving…', fn);
    if (!msg) return;
    toast(msg); S.tagsCache = null; peopleNamesAt = 0;
    if (opts.onChange) opts.onChange();
    await load();
  } }, label);
  const typed = () => {
    const n = nameBox.value.trim();
    if (!n) { toast('Type a name first.'); nameBox.focus(); }
    return n;
  };
  const nameIds = async (ids, name) => {
    const r = await guard(() => api('/api/faces/name', { face_ids: ids, name }));
    if (!r) return null;
    ids.forEach((i) => picked.delete(i));
    return `Named ${plural(r.named, 'face')} ${r.name}. ${r.name} is now in ${plural(r.photos, 'photo')}.`;
  };
  const simple = (url, extra, word) => async () => {
    const ids = pickedIds();
    const r = await guard(() => api(url, Object.assign({ face_ids: ids }, extra || {})));
    if (!r) return null;
    ids.forEach((i) => picked.delete(i));
    return word(ids.length);
  };
  const buttons = [];
  if (opts.mode === 'group') {
    buttons.push(
      h('div', { class: 'row' }, act('Name the picked faces', async () => { const n = typed(); return n ? nameIds(pickedIds(), n) : null; }),
        act('Name all but the picked', async () => {
          const n = typed();
          if (!n) return null;
          const out = pickedIds(), keep = restIds();
          if (!keep.length) { toast('Every face is picked.'); return null; }
          if (out.length && !await guard(() => api('/api/faces/not', { face_ids: out, name: n }))) return null;
          out.forEach((i) => picked.delete(i));
          return nameIds(keep, n);
        }, false)),
      h('div', { class: 'row' }, act('Take the picked out of this group', simple('/api/faces/not', {}, (n) => `${plural(n, 'face')} went back to the unsorted faces.`))));
  } else if (opts.mode === 'person') {
    buttons.push(
      h('div', { class: 'row' }, act('Move the picked here', async () => { const n = typed(); return n ? nameIds(pickedIds(), n) : null; })),
      h('div', { class: 'row' },
        act(`Not ${opts.name}`, simple('/api/faces/not', { name: opts.name }, (n) => `${plural(n, 'face')} taken off ${opts.name}, with their photos' ${opts.name} tags.`)),
        act(`Yes, ${opts.name}`, simple('/api/faces/confirm', {}, (n) => `Confirmed ${plural(n, 'face')} as ${opts.name}.`))));
  } else {
    buttons.push(h('div', { class: 'row' }, act('Name the picked faces', async () => { const n = typed(); return n ? nameIds(pickedIds(), n) : null; }),
      h('button', { title: 'Pick every unsorted face that looks like the last one you clicked', onclick: async () => {
        if (last == null) return toast('Click a face first, then this picks the ones that look like it.');
        const r = await guard(() => api('/api/faces/alike?id=' + last));
        if (!r) return;
        const here = new Set(list.map((f) => f.id));
        let n = 0;
        for (const id of r.ids) if (here.has(id) && !picked.has(id)) { picked.add(id); n++; }
        redraw();
        toast(n ? `Picked ${plural(n, 'more face')} that look alike.` : 'No other faces here look like that one.');
      } }, 'Pick look-alikes')));
  }
  if (opts.mode !== 'person') {
    buttons.push(h('div', { class: 'row' },
      opts.mode !== 'unknown' ? act('Don\'t know them', simple('/api/faces/unknown', {}, (n) => `${plural(n, 'face')} set aside under "Don't know yet". Anyone can still name them there.`)) : null,
      h('button', { class: 'link', title: 'For things that aren\'t faces at all (a pattern, a statue)', onclick: async (e) => {
        if (!organizeOn()) return toast('Turn on Organize (top right) first.');
        const ids = pickedIds();
        if (!ids.length) return toast('Click some faces first.');
        if (!confirm(`Remove ${plural(ids.length, 'picked face')} because they aren't faces at all? People you don't know yet belong under "Don't know them" instead.`)) return;
        const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/faces/ignore', { face_ids: ids })));
        if (r) { ids.forEach((i) => picked.delete(i)); toast(`Removed ${plural(ids.length, 'face')}.`); if (opts.onChange) opts.onChange(); load(); }
      } }, 'Not faces')));
  }
  const sortSel = h('select', { 'aria-label': 'Sort faces' }, opts.sorts.map((k) => h('option', { value: k }, SORTS[k][0])));
  sortSel.addEventListener('change', () => { sort = sortSel.value; redraw(); });
  const size = h('input', { type: 'range', min: 56, max: 200, step: 4, value: faceSize(), 'aria-label': 'Face size' });
  size.addEventListener('input', () => { grid.style.setProperty('--face', size.value + 'px'); localStorage.setItem('fp.faceSize', size.value); });
  const guess = opts.guess ? h('div', { class: 'small muted' }, `Might be ${opts.guess.name} (${pct(opts.guess.match)} alike). `,
    h('button', { class: 'link', onclick: () => { nameBox.value = opts.guess.name; nameBox.focus(); } }, 'Use that name')) : null;
  put(side, big, pickedBox, h('label', { class: 'small' }, opts.mode === 'person' ? 'Put the picked faces under' : 'Name'), nameBox, guess, buttons);
  nameBox.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); const b = side.querySelector('.row button'); if (b) b.click(); } });
  put(body,
    h('div', { class: 'sorter-main' },
      h('div', { class: 'row sorter-bar' }, sortSel, h('label', { class: 'small muted sizer' }, 'Size ', size),
        h('button', { onclick: () => { list.forEach((f) => picked.add(f.id)); redraw(); } }, 'Pick all'),
        h('button', { onclick: () => { list.forEach((f) => picked.delete(f.id)); redraw(); } }, 'Pick none'),
        h('button', { onclick: () => { list.forEach((f) => (picked.has(f.id) ? picked.delete(f.id) : picked.add(f.id))); redraw(); } }, 'Swap picks'),
        h('span', { class: 'spacer' }), count),
      grid),
    side);
  ensurePeopleList();
  load();
  body.reload = load;
  return body;
}
function faceSorter(title, help, opts) {
  let changed = false;
  const onChange = opts.onChange;
  opts.onChange = () => { changed = true; };
  const body = sorterBody(opts);
  modal(title, h('div', {}, help ? h('p', { class: 'small muted' }, help) : null, body),
    (close) => [h('button', { onclick: () => { close(); if (changed && onChange) onChange(); } }, 'Done')], 'wide sorter-modal sticky');
}

async function groupDialog(g, v) {
  faceSorter(`${plural(g.faces, 'face')} that look alike`,
    'The most alike faces come first, so the ones that don\'t belong collect at the end. Click the faces that are the person and press "Name the picked faces", or click the ones that aren\'t and press "Name all but the picked". You can name some, take some out, and carry on.',
    { key: `group:${g.id}`, mode: 'group', guess: g.guess, sorts: ['fit', 'unfit', 'old', 'new'],
      load: async () => ((await guard(() => api(`/api/faces/group/${g.id}`))) || { faces: [] }).faces, onChange: () => viewPeople(v) });
}

async function personDialog(p, v) {
  faceSorter(`${p.name}'s faces`,
    `Every face named ${p.name}. The least alike come first, so mistakes are easy to spot: pick them and move them to the right person (type any name, for example a younger you goes under your own name), or press "Not ${p.name}". Their photos' tags follow.`,
    { key: `person:${p.name}`, mode: 'person', name: p.name, sorts: ['unfit', 'fit', 'old', 'new'],
      load: async () => {
        const r = await guard(() => api('/api/faces/person?name=' + encodeURIComponent(p.name)));
        return r ? [...r.suggested, ...r.auto, ...r.user] : [];
      }, onChange: () => viewPeople(v) });
}

// ---------------------------------------------------------------- face finding
function facePanel(v, st, compact) {
  const box = h('div', { class: 'panel face-status' });
  if (!st) return box;
  const sm = st.summary, job = st.job;
  const running = job && ['starting', 'downloading', 'finding', 'matching', 'grouping'].includes(job.state);
  clearTimeout(facePoll);
  if (!st.support.ok) return put(box, h('div', { class: 'muted' }, st.support.reason));
  const again = () => (compact ? viewPeople(v) : renderView());
  const start = (body, label, primary) => h('button', { class: primary ? 'primary' : '', onclick: async () => {
    if (await guard(() => api('/api/faces/scan', body))) again();
  } }, label);
  let line;
  if (running) {
    const done = job.total ? Math.round((job.done / job.total) * 100) : 0;
    line = h('div', {},
      h('div', {}, job.state === 'downloading' ? job.message : job.state === 'finding'
        ? `Looking for faces: ${job.done.toLocaleString()} of ${job.total.toLocaleString()} photos, ${plural(job.faces, 'face')} so far${job.paused ? ' · paused' : job.eta_seconds != null ? ' · ' + fmtEta(job.eta_seconds) : ''}`
        : job.state === 'matching' ? 'Matching faces to the people you\'ve named…' : job.state === 'grouping' ? 'Grouping look-alike faces…' : 'Starting…'),
      job.state === 'finding' ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: done + '%' } })) : null,
      job.memory_note ? h('div', { class: 'small warn memory-note' }, job.memory_note) : null,
      h('div', { class: 'small muted', style: { wordBreak: 'break-all' } }, job.current || ''),
      h('div', { class: 'row' },
        job.state === 'finding' ? h('button', { onclick: async () => { await api(`/api/jobs/faces/${job.paused ? 'resume' : 'pause'}`, {}).catch(() => null); again(); } }, job.paused ? 'Resume' : 'Pause') : null,
        h('button', { onclick: async () => { await api('/api/faces/cancel', {}); again(); } }, 'Stop')));
    facePoll = setTimeout(() => { if (box.isConnected) again(); }, 1500);
  } else {
    line = h('div', {},
      sm.faces ? h('div', {}, `${plural(sm.faces, 'face')} found in ${plural(sm.photos_checked, 'photo')} checked. `,
        `${sm.confirmed.toLocaleString()} confirmed, ${sm.auto.toLocaleString()} recognized automatically, ${plural(sm.groups, 'group')} to name, ${sm.unsorted.toLocaleString()} unsorted, ${(sm.unknown || 0).toLocaleString()} you don't know yet.`)
        : h('div', {}, 'Find the faces in every photo, then name each group of look-alikes once. Everyone you name is found in the rest of your photos too, and becomes searchable.'),
      sm.photos_to_check ? h('div', { class: 'small muted' }, `${plural(sm.photos_to_check, 'photo')} not checked yet. Nothing in your photos is changed; faces are kept in the library folder. The first run gets the face models (about 39 MB) if this copy of the app doesn't have them.`) : null,
      job && job.message && ['done', 'error', 'cancelled'].includes(job.state) ? h('div', { class: 'small ' + (job.state === 'error' ? 'bad' : 'muted') }, job.message,
        job.state === 'error' ? [' ', copyDetailsButton(job.error_id || null)] : null) : null,
      h('div', { class: 'row', style: { marginTop: '8px' } },
        sm.photos_to_check || !sm.photos_checked ? start({}, sm.photos_checked ? 'Check new photos for faces' : 'Find faces', !sm.photos_checked) : null,
        sm.faces ? h('span', { title: 'Matches every face to the people you\'ve named and regroups the rest, without opening any photo again. Takes seconds to a minute.' },
          start({ refresh_only: true }, 'Bring names and groups up to date')) : null,
        !compact && sm.photos_checked ? h('button', { class: 'link', onclick: async () => {
          if (!confirm('Look for faces again in every photo? Names you gave stay with their faces. This takes as long as the first run.')) return;
          if (await guard(() => api('/api/faces/scan', { redo_all: true }))) again();
        } }, 'Look again in every photo') : null,
        compact ? null : h('button', { class: 'link', onclick: () => { S.view = 'people'; S.sub = null; S.tool = null; showLibrary(); } }, 'Go to People')));
  }
  return put(box, line);
}
// Manage › Find faces: the face job on its own (the People page has the same line at the top).
function facesToolPanel(el) {
  const box = h('div', {}, h('div', { class: 'muted small' }, 'Loading…'));
  put(el, box);
  api('/api/faces/status').then((st) => { if (box.isConnected) put(box, facePanel(null, st, false)); }).catch((e) => put(box, h('div', { class: 'bad' }, e.message)));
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
    h('div', { class: 'row', style: { marginTop: '6px' } }, name,
      h('button', { class: 'primary', title: g.faces > g.sample.length ? `Names all ${g.faces} faces except the ones you clicked. Use "Sort faces" to check them all first.` : '', onclick: async () => nameFaces(await allIds(), marked, name.value, reload) }, 'Name'),
      h('button', { onclick: () => groupDialog(g, v) }, g.faces > g.sample.length ? `Sort all ${g.faces}…` : 'Sort faces…'),
      h('button', { class: 'link', title: 'Set these faces aside under "Don\'t know yet". Nothing is hidden: anyone can still name them later.', onclick: async () => {
        if (!organizeOn()) return toast('Turn on Organize (top right) first.');
        const ids = await allIds();
        if (await guard(() => api('/api/faces/unknown', { face_ids: ids }))) { toast(`${plural(ids.length, 'face')} set aside under "Don't know yet", near the bottom of this page.`); reload(); }
      } }, 'Don\'t know them')));
}

function pileSection(v, title, help, opts, openNow) {
  const det = h('details', { class: 'panel pile' }, h('summary', {}, title));
  let body = null;
  const show = () => {
    if (body) { body.reload(); return; }
    body = sorterBody(opts);
    add(det, h('p', { class: 'small muted' }, help), body);
  };
  det.addEventListener('toggle', () => { if (det.open) show(); });
  if (openNow) { det.open = true; }
  return det;
}
function subTabs(items, cur, pick) {
  return h('div', { class: 'seg sub', role: 'tablist' }, items.map(([k, label]) =>
    h('button', { class: cur === k ? 'on' : '', role: 'tab', onclick: () => pick(k) }, label)));
}
// ------------------------------------------------------------ people: one name per person
const SEVERAL = /\s*(?:,|;|&|\+|\/|\band\b)\s*/i;
function severalPeople(name) {
  const parts = (name || '').split(SEVERAL).map((x) => x.trim()).filter(Boolean);
  return new Set(parts.map((x) => x.toLowerCase())).size > 1 ? parts : [];
}
// The People list saves by itself: a change is saved when you tab or click away from the box (or press Enter).
// A new name redraws the list; a birth date or nickname is saved in place, so tabbing on keeps your place.
async function savePerson(row, p, fields, v, merge = false) {
  const name = fields.rn.value.trim().replace(/\s+/g, ' ');
  const birth = fields.bd.value.trim(), aliases = fields.al.value.trim();
  if (name === p.name && birth === (p.birth_date || '') && aliases === (p.aliases || '')) return;
  const undo = () => { fields.rn.value = p.name; };
  if (!name) { undo(); return toast('A person needs a name, so the old one was kept.'); }
  const parts = severalPeople(name);
  if (parts.length) { undo(); return toast(`"${name}" looks like ${parts.length} people. Use one name per person (add the others with Add a person).`); }
  const status = row.querySelector('.save-state');
  if (status) { status.textContent = 'Saving…'; status.className = 'save-state small muted'; }
  try {
    await apiRaw('/api/people', { name: p.name, rename_to: name, birth_date: birth, aliases, merge });
  } catch (e) {
    if (status) status.textContent = '';
    if (/already exists\. Merge/.test(e.message)) {
      const target = e.message.split(' already exists')[0];
      undo();
      return confirmMerge(p.name, target, v, { birth, aliases });
    }
    return toast(`That didn't save: ${e.message}`, e);
  }
  S.tagsCache = null;
  if (name !== p.name) {
    const col = [fields.rn, fields.bd, fields.al].indexOf(document.activeElement);
    toast(`Saved. ${p.name} is now ${name}.`);
    await viewPeople(v);
    const nrow = v.querySelector(`tr[data-person="${CSS.escape(name)}"]`);
    if (nrow && col >= 0) { const box = nrow.querySelectorAll('input')[col]; if (box) box.focus(); }
    return;
  }
  p.birth_date = birth; p.aliases = aliases;
  if (status) { status.textContent = '✓ Saved'; status.className = 'save-state small ok'; setTimeout(() => { if (status.textContent === '✓ Saved') status.textContent = ''; }, 2500); }
}
function confirmMerge(from, into, v, extra) {
  modal(`Merge ${from} into ${into}?`,
    h('div', {}, h('p', {}, `${from} and ${into} become one person, called ${into}. All their photos, faces, birth date and nicknames come together, and "${from}" is kept as a nickname so searches for it still work.`),
      h('p', { class: 'small muted' }, 'If they are different people, cancel and give one of them a different name.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Merging…', () => guard(() => api('/api/people/merge', { from, into })));
      if (!r) return;
      close(); S.tagsCache = null;
      toast(`Merged. ${from} is now part of ${r.name}.`);
      await viewPeople(v);
      const row = v.querySelector(`tr[data-person="${CSS.escape(r.name)}"]`);
      if (row) { row.scrollIntoView({ block: 'center', behavior: 'smooth' }); row.classList.add('just-added'); }
    } }, `Merge into ${into}`)]);
}
function mergePersonDialog(p, everyone, v) {
  const others = everyone.filter((x) => x.name !== p.name);
  if (!others.length) return toast('There is nobody else to merge with yet.');
  const sel = h('select', { 'aria-label': 'Merge into' }, others.map((x) => h('option', { value: x.name }, `${x.name} (${plural(x.n, 'photo')})`)));
  modal(`Merge ${p.name} into…`, h('div', {}, h('label', {}, `${p.name} is the same person as`), sel,
    h('p', { class: 'small muted' }, 'You\'ll see what happens before anything changes.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: () => { close(); confirmMerge(p.name, sel.value, v); } }, 'Next')]);
}
function deletePersonDialog(p, v) {
  modal(`Delete ${p.name}?`,
    h('div', {}, h('p', {}, `${p.name} is taken off ${plural(p.n, 'photo')}. The photos themselves stay, and any faces named ${p.name} go back to "unnamed" so you can name them again.`)),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Deleting…', () => guard(() => api('/api/people/delete', { name: p.name })));
      if (!r) return;
      close(); S.tagsCache = null;
      toast(`Deleted ${r.name}. ${plural(r.photos, 'photo')} no longer have that name.`);
      viewPeople(v);
    } }, `Delete ${p.name}`)]);
}
async function tidyPeople(v) {
  const r = await api('/api/people/check').catch(() => null);
  if (!r || !r.suggestions.length) return null;
  const splits = r.suggestions.filter((x) => x.kind === 'split');
  const card = (x) => {
    const el = h('div', { class: 'tidy-item' });
    const done = (msg) => { toast(msg); S.tagsCache = null; viewPeople(v); };
    if (x.kind === 'split') {
      put(el, h('div', {}, h('b', {}, `"${x.name}"`), ` is ${x.parts.length} people in one name (${plural(x.photos, 'photo')}).`),
        h('div', { class: 'row' },
          h('button', { class: 'primary', onclick: async (e) => {
            const out = await busy(e.currentTarget, 'Splitting…', () => guard(() => api('/api/people/split', { name: x.name })));
            if (out) done(`Split into ${out.names.join(', ')}. Each is now tagged on those ${plural(out.photos, 'photo')}.`);
          } }, `Split into ${x.parts.join(', ')}`)));
    } else {
      put(el, h('div', {}, h('b', {}, x.from), ` (${plural(x.from_photos, 'photo')}) and `, h('b', {}, x.into), ` (${plural(x.into_photos, 'photo')}) look like the same person: ${x.why}.`),
        h('div', { class: 'row' },
          h('button', { class: 'primary', onclick: () => confirmMerge(x.from, x.into, v) }, `Merge into ${x.into}`),
          h('button', { onclick: () => confirmMerge(x.into, x.from, v) }, `Merge into ${x.from}`),
          h('button', { class: 'link', onclick: async () => {
            if (await guard(() => api('/api/people/not-same', { a: x.from, b: x.into }))) { el.remove(); toast(`Got it: ${x.from} and ${x.into} are different people.`); }
          } }, 'Different people')));
    }
    return el;
  };
  return h('div', { class: 'panel tidy' },
    h('h3', { style: { marginTop: 0 } }, `Tidy up names (${r.suggestions.length})`),
    h('p', { class: 'small muted' }, 'One name per person keeps search, faces and birthdays working. Nothing changes until you press a button.'),
    splits.length > 1 ? h('div', { class: 'row' }, h('button', { onclick: async (e) => {
      let n = 0;
      await busy(e.currentTarget, 'Splitting…', async () => { for (const x of splits) { if (await guard(() => api('/api/people/split', { name: x.name }))) n++; } });
      toast(`Split ${plural(n, 'combined name')} into separate people.`); S.tagsCache = null; viewPeople(v);
    } }, `Split all ${splits.length} combined names`)) : null,
    r.suggestions.map(card));
}


// ---------------------------------------------------------------- People details
const KIND_WORDS = { parent: 'parent', child: 'child', grandparent: 'grandparent', grandchild: 'grandchild', 'aunt/uncle': 'aunt or uncle',
  'niece/nephew': 'niece or nephew', sibling: 'brother or sister', partner: 'partner or spouse', cousin: 'cousin', friend: 'friend',
  'in-law': 'in-law', coworker: 'coworker', classmate: 'classmate', other: 'other' };
async function personDetailsDialog(name, after) {
  const d = await guard(() => api('/api/people/details?name=' + encodeURIComponent(name)));
  if (!d) return;
  ensurePeopleList();
  const org = organizeOn();
  const field = (key, label, ph, area) => {
    const el = h(area ? 'textarea' : 'input', { type: 'text', value: d[key] || '', placeholder: ph, disabled: !org, rows: area ? 3 : null, 'data-field': key });
    if (area) el.value = d[key] || '';
    return [h('label', {}, label), el];
  };
  const links = h('div', { class: 'links' });
  const linkRow = (ln = { other: '', kind: 'friend' }) => {
    const other = h('input', { type: 'text', list: 'peoplelist', value: ln.other, placeholder: 'Name', disabled: !org, 'aria-label': 'Other person' });
    const kind = h('select', { disabled: !org, 'aria-label': 'Relationship' }, d.kinds.map((k) => h('option', { value: k, selected: k === ln.kind }, KIND_WORDS[k] || k)));
    const row = h('div', { class: 'row link-row' }, other, h('span', { class: 'small muted' }, `is ${d.name}'s`), kind,
      org ? h('button', { class: 'link bad', 'aria-label': 'Remove', onclick: () => row.remove() }, '×') : null);
    row._val = () => ({ other: other.value.trim(), kind: kind.value });
    add(links, row);
    return row;
  };
  d.links.forEach((ln) => linkRow(ln));
  const body = h('div', { class: 'person-details' },
    field('relation', 'How they fit in', 'e.g. Ben\'s sister, family friend, Grandma on Dad\'s side'),
    field('known_from', 'Known from', 'e.g. church, college roommate, the lake cabin'),
    field('location', 'Lives in', 'e.g. Seattle, Washington'),
    field('work_school', 'Work or school', 'e.g. Boeing; Lakeside High 2010'),
    field('description', 'About them', 'Anything worth remembering', true),
    h('label', {}, 'Family and friends'),
    h('p', { class: 'small muted' }, 'Parents, brothers and sisters, partners, friends… They show on the People map. A name that isn\'t in the list yet is added.'),
    links,
    org ? h('button', { onclick: () => { const r = linkRow(); r.querySelector('input').focus(); } }, '+ Add someone') : null);
  modal(d.name, body, (close) => [
    h('button', { onclick: close }, org ? 'Cancel' : 'Close'),
    org ? h('button', { class: 'primary', onclick: async (e) => {
      const fields = {};
      body.querySelectorAll('[data-field]').forEach((el) => { fields[el.dataset.field] = el.value; });
      const lns = [...links.querySelectorAll('.link-row')].map((r) => r._val()).filter((x) => x.other);
      const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/people/details', { name: d.name, fields, links: lns })));
      if (!r) return;
      close(); toast(`Saved ${d.name}.`); peopleNamesAt = 0; S.tagsCache = null;
      if (after) after();
    } }, 'Save') : null]);
}

// ---------------------------------------------------------------- People map
// Everyone with a relationship, and (if wanted) who is often photographed together. A simple spring layout,
// worked out once; drag a person to move them, click to see their details, double-click for their photos.
const LINK_COLOR = { parent: 'var(--accent)', child: 'var(--accent)', grandparent: 'var(--accent)', grandchild: 'var(--accent)', sibling: '#5b8c5a',
  partner: '#b5527a', cousin: '#7a6bb0', 'aunt/uncle': '#7a6bb0', 'niece/nephew': '#7a6bb0', 'in-law': '#7a6bb0', friend: '#3f7fb0',
  coworker: '#8a7a50', classmate: '#8a7a50', other: '#888' };
async function viewPeopleMap(v, sub) {
  const r = await guard(() => api('/api/people/graph'));
  if (!r) return;
  const together = h('input', { type: 'checkbox', checked: localStorage.getItem('fp.mapTogether') !== '0' });
  const holder = h('div', { class: 'people-map' });
  const draw = () => {
    const withT = together.checked;
    localStorage.setItem('fp.mapTogether', withT ? '1' : '0');
    const key = (n) => n.toLowerCase();
    const linked = new Set();
    r.links.forEach((l) => { linked.add(key(l.a)); linked.add(key(l.b)); });
    const pairs = withT ? r.together.slice(0, 160) : [];
    pairs.forEach((l) => { linked.add(key(l.a)); linked.add(key(l.b)); });
    const byPhotos = r.nodes.slice().sort((a, b) => b.photos - a.photos);
    const nodes = byPhotos.filter((n) => linked.has(key(n.name))).slice(0, 150);
    if (!nodes.length) {
      put(holder, h('div', { class: 'empty' }, 'Nobody is linked yet. Open someone\'s Details on the People list and add their family and friends, or turn on "photographed together".'));
      return;
    }
    const idx = new Map(nodes.map((n, i) => [key(n.name), i]));
    const edges = [...r.links.map((l) => ({ a: idx.get(key(l.a)), b: idx.get(key(l.b)), kind: l.kind })),
      ...pairs.map((l) => ({ a: idx.get(key(l.a)), b: idx.get(key(l.b)), together: l.photos }))].filter((e) => e.a != null && e.b != null);
    const W = 1100, H = 720;
    const maxT = Math.max(1, ...pairs.map((p) => p.photos));
    const P = nodes.map((n, i) => ({ x: W / 2 + Math.cos(i * 2.4) * (40 + i * 3), y: H / 2 + Math.sin(i * 2.4) * (40 + i * 3), vx: 0, vy: 0 }));
    for (let it = 0; it < 400; it++) {
      const t = 1 - it / 400;
      for (let i = 0; i < P.length; i++) for (let j = i + 1; j < P.length; j++) {
        let dx = P[i].x - P[j].x, dy = P[i].y - P[j].y; const d2 = dx * dx + dy * dy + 0.01; const f = 2600 / d2;
        const d = Math.sqrt(d2); dx /= d; dy /= d;
        P[i].vx += dx * f; P[i].vy += dy * f; P[j].vx -= dx * f; P[j].vy -= dy * f;
      }
      for (const e of edges) {
        const a = P[e.a], b = P[e.b];
        const want = e.kind ? 110 : 170 - 60 * (e.together / maxT);
        const dx = b.x - a.x, dy = b.y - a.y, d = Math.sqrt(dx * dx + dy * dy) || 1;
        const f = (d - want) * (e.kind ? 0.05 : 0.02);
        a.vx += dx / d * f; a.vy += dy / d * f; b.vx -= dx / d * f; b.vy -= dy / d * f;
      }
      for (const p of P) {
        p.vx += (W / 2 - p.x) * 0.002; p.vy += (H / 2 - p.y) * 0.002;
        p.x = Math.min(W - 40, Math.max(40, p.x + Math.max(-30, Math.min(30, p.vx)) * t));
        p.y = Math.min(H - 40, Math.max(40, p.y + Math.max(-30, Math.min(30, p.vy)) * t));
        p.vx *= 0.5; p.vy *= 0.5;
      }
    }
    const NS = 'http://www.w3.org/2000/svg';
    const el = (tag, attrs, ...kids) => { const x = document.createElementNS(NS, tag); for (const [k, val] of Object.entries(attrs)) if (val != null) x.setAttribute(k, val); kids.forEach((c) => c && x.append(c)); return x; };
    const svg = el('svg', { viewBox: `0 0 ${W} ${H}`, class: 'map-svg', role: 'img', 'aria-label': 'People map' });
    const lines = edges.map((e) => {
      const ln = el('line', { stroke: e.kind ? (LINK_COLOR[e.kind] || '#888') : 'var(--muted)', 'stroke-width': e.kind ? 2.5 : 1 + 4 * (e.together / maxT),
        'stroke-dasharray': e.kind ? null : '4 4', opacity: e.kind ? 0.9 : 0.45 },
      el('title', {}, document.createTextNode(e.kind ? `${nodes[e.a].name} is ${nodes[e.b].name}'s ${KIND_WORDS[e.kind] || e.kind}` : `${nodes[e.a].name} and ${nodes[e.b].name}: ${e.together} photos together`)));
      svg.append(ln);
      return ln;
    });
    const R = (n) => 16 + Math.min(14, Math.sqrt(n.photos || 0));
    const groups = nodes.map((n, i) => {
      const r0 = R(n);
      const g = el('g', { class: 'map-node', tabindex: 0 });
      const clip = el('clipPath', { id: `mc${i}` }, el('circle', { r: r0 }));
      g.append(clip, el('circle', { r: r0 + 2, class: 'ring' }));
      if (n.face_id) g.append(el('image', { href: `/face/${n.face_id}`, x: -r0, y: -r0, width: r0 * 2, height: r0 * 2, 'clip-path': `url(#mc${i})`, preserveAspectRatio: 'xMidYMid slice' }));
      else g.append(el('text', { 'text-anchor': 'middle', dy: '0.35em', class: 'initial' }, document.createTextNode(n.name.slice(0, 1).toUpperCase())));
      g.append(el('text', { 'text-anchor': 'middle', y: r0 + 14, class: 'label' }, document.createTextNode(n.name)),
        el('title', {}, document.createTextNode([n.name, n.relation, n.location, n.work_school, `${n.photos} photos`].filter(Boolean).join('\n'))));
      svg.append(g);
      return g;
    });
    const place = () => {
      edges.forEach((e, k) => { lines[k].setAttribute('x1', P[e.a].x); lines[k].setAttribute('y1', P[e.a].y); lines[k].setAttribute('x2', P[e.b].x); lines[k].setAttribute('y2', P[e.b].y); });
      groups.forEach((g, i) => g.setAttribute('transform', `translate(${P[i].x},${P[i].y})`));
    };
    place();
    let drag = null, moved = false;
    groups.forEach((g, i) => {
      g.addEventListener('pointerdown', (e) => { drag = i; moved = false; g.setPointerCapture(e.pointerId); });
      g.addEventListener('pointermove', (e) => {
        if (drag !== i) return;
        const pt = svg.createSVGPoint(); pt.x = e.clientX; pt.y = e.clientY;
        const q = pt.matrixTransform(svg.getScreenCTM().inverse());
        P[i].x = q.x; P[i].y = q.y; moved = true; place();
      });
      g.addEventListener('pointerup', () => { drag = null; });
      g.addEventListener('click', () => { if (!moved) personDetailsDialog(nodes[i].name, () => keepScroll(renderView)); });
      g.addEventListener('dblclick', () => { resetFilterOnly(); S.q = nodes[i].name; S.view = 'photos'; S.sub = null; showLibrary(); });
      g.addEventListener('keydown', (e) => { if (e.key === 'Enter') personDetailsDialog(nodes[i].name, () => keepScroll(renderView)); });
    });
    put(holder, svg);
  };
  together.addEventListener('change', draw);
  put(v, h('main', { class: 'content', style: { maxWidth: '1200px' } }, sub,
    h('h2', {}, 'People map'),
    h('p', { class: 'muted small' }, 'Family and friends as you\'ve described them (open someone\'s Details on the People list to add them). Solid lines are relationships; dotted lines join people who are often in the same photos, thicker for more. Drag people around, click someone for their details, double-click for their photos.'),
    h('label', { class: 'row small' }, together, 'Show who is photographed together'),
    holder));
  draw();
}

// ---------------------------------------------------------------- the People page
async function viewPeople(v) {
  const sub = subTabs([['', 'People'], ['map', 'People map'], ['places', 'Places']], S.sub || '', (k) => { S.sub = k || null; renderView(); });
  if (S.sub === 'places') return viewPlaces(v, sub);
  if (S.sub === 'map') return viewPeopleMap(v, sub);
  const r = await guard(() => api('/api/people'));
  if (!r) return;
  setPeopleList(r.people.map((p) => p.name));
  const org = organizeOn();
  const st = await api('/api/faces/status').catch(() => null);
  const panel = facePanel(v, st, true);
  const groups = await api('/api/faces/groups').catch(() => ({ total: 0, groups: [] }));
  if (S.view !== 'people' || S.sub || !v.isConnected) return;
  const sm = st ? st.summary : {};
  const rows = r.people.map((p) => {
    const bd = h('input', { type: 'text', value: p.birth_date || '', placeholder: 'YYYY-MM-DD', disabled: !org, style: { width: '120px' } });
    const al = h('input', { type: 'text', value: p.aliases || '', placeholder: 'nicknames, comma separated', disabled: !org });
    const rn = h('input', { type: 'text', value: p.name, disabled: !org, 'aria-label': `Name of ${p.name}` });
    const f = p.faces;
    const fields = { rn, bd, al };
    const tr = h('tr', { 'data-person': p.name },
      h('td', { class: 'avatar' }, f && f.face_id ? h('img', { src: `/face/${f.face_id}`, alt: '' }) : h('span', { class: 'noface' }, p.name.slice(0, 1).toUpperCase())),
      h('td', {}, rn, p.relation ? h('div', { class: 'small muted' }, p.relation) : null),
      h('td', {}, h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = p.name; S.view = 'photos'; showLibrary(); } }, plural(p.n, 'photo'))),
      h('td', {}, f ? h('button', { class: f.suggested ? '' : 'link', title: `See, check and move ${p.name}'s faces`, onclick: () => personDialog(p, v) },
        f.suggested ? `Check ${plural(f.suggested, 'face')}` : plural(f.confirmed + f.auto, 'face')) : h('span', { class: 'muted small' }, '—')),
      h('td', {}, bd), h('td', {}, al),
      h('td', { class: 'row-actions' },
        h('span', { class: 'save-state small muted', 'aria-live': 'polite' }),
        h('button', { title: `Relationships, where you know ${p.name} from, where they live…`, onclick: () => personDetailsDialog(p.name, () => viewPeople(v)) }, 'Details'),
        org ? [
          h('button', { title: `Combine ${p.name} with someone else`, onclick: () => mergePersonDialog(p, r.people, v) }, 'Merge…'),
          h('button', { class: 'link bad', title: `Take ${p.name} off every photo`, onclick: () => deletePersonDialog(p, v) }, 'Delete'),
        ] : null));
    for (const box of [rn, bd, al]) {
      box.addEventListener('change', () => savePerson(tr, p, fields, v));
      box.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); box.blur(); } });
    }
    return tr;
  });
  const newName = h('input', { type: 'text', placeholder: 'Name', 'aria-label': 'Name of the person to add' });
  const newBd = h('input', { type: 'text', placeholder: 'Birth date YYYY-MM-DD', 'aria-label': 'Birth date of the person to add' });
  const addPerson = async () => {
    const name = newName.value.trim();
    if (!name) { toast('Type a name first.'); newName.focus(); return; }
    const res = await busy(addBtn, 'Adding…', () => guard(() => api('/api/people', { name, birth_date: newBd.value.trim(), add: true })));
    if (!res) return;
    S.tagsCache = null;
    await viewPeople(v);
    if (res.split) toast(res.added.length ? `"${name}" is ${res.names.length} people, so they were added separately: ${res.names.join(', ')}.` : `${res.names.join(' and ')} are already in the list.`);
    else toast(`Added ${res.name}. To put ${res.name} in photos, name their faces above, or select photos and use Add tag › People.`);
    const rowsNew = [...v.querySelectorAll('tr[data-person]')].filter((x) => (res.added || []).includes(x.dataset.person));
    if (rowsNew[0]) rowsNew[0].scrollIntoView({ block: 'center', behavior: 'smooth' });
    rowsNew.forEach((row) => row.classList.add('just-added'));
  };
  const addBtn = h('button', { class: 'primary', onclick: addPerson }, 'Add');
  [newName, newBd].forEach((el) => el.addEventListener('keydown', (e) => { if (e.key === 'Enter') addPerson(); }));
  let shown = groups.groups.length;
  const groupBox = h('div', { class: 'facegroups' }, groups.groups.map((g) => groupCard(g, v)));
  const more = groups.total > shown ? h('button', { onclick: async () => {
    const g2 = await guard(() => api('/api/faces/groups?offset=' + shown));
    if (!g2) return;
    g2.groups.forEach((g) => groupBox.append(groupCard(g, v)));
    shown += g2.groups.length;
    if (shown >= g2.total) more.remove();
  } }, 'Show more groups') : null;
  const refreshList = () => keepScroll(() => viewPeople(v));
  put(v, h('main', { class: 'content', style: { maxWidth: '1200px' } },
    sub,
    h('h2', {}, 'People'),
    !org ? h('p', { class: 'warn' }, 'Turn on Organize (top right) to name faces and edit people.') : null,
    panel,
    groups.total ? [
      h('h2', {}, `Name these faces (${plural(groups.total, 'group')}, biggest first)`),
      h('p', { class: 'muted small' }, 'Each group is faces that look alike. Groups can have mistakes: click any face that doesn\'t belong (it gets a red ring) before you name the group, or use "Sort faces" to see every face, the least alike last, and pick the right ones. A person can have several groups (as a baby, as an adult); give them the same name.'),
      groupBox, more] : null,
    org ? await tidyPeople(v) : null,
    h('h2', {}, 'Everyone'),
    h('p', { class: 'muted small' }, 'Most photos first. Birth dates make searches like "Alex when he was 10" work. "Details" keeps relationships, where you know someone from, where they live and more, and fills the People map. A name on the wrong faces? Click their face count, pick the wrong ones and move them to the right person.'),
    h('div', { class: 'panel' }, r.people.length ? h('table', { class: 'list' },
      h('tr', {}, ['', 'Name', 'Photos', 'Faces', 'Birth date', 'Nicknames', ''].map((x) => h('th', {}, x))), rows)
      : h('div', { class: 'muted' }, 'No people yet. Find faces above and name a group, or select photos and use Add tag › People.')),
    org ? h('div', { class: 'panel row add-person' }, h('b', {}, 'Add a person'), newName, newBd, addBtn) : null,
    sm.unsorted ? pileSection(v, `Unsorted faces (${sm.unsorted.toLocaleString()})`,
      'Faces that didn\'t match anyone or any group yet. The ones that turn up most often come first (×3 means it and 2 others look alike); 🏷 means the photo is tagged with someone whose face isn\'t named there yet. Pick faces, then name them, or click one and "Pick look-alikes".',
      { key: 'unsorted', mode: 'pile', sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted'))) || { faces: [] }).faces, onChange: refreshList }) : null,
    sm.unknown ? pileSection(v, `Don't know yet (${sm.unknown.toLocaleString()})`,
      'Faces set aside with "Don\'t know them". They stay here so anyone in the family can name them later.',
      { key: 'unknown', mode: 'unknown', sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted?unknown=1'))) || { faces: [] }).faces, onChange: refreshList }) : null));
}

// ---------------------------------------------------------------- faces in the photo viewer
// The viewer lists the faces found in the photo with who they are. Point at one to outline it on the photo; type a
// name to name it (or move it to someone else), "Not them" to take the name off, ✓ to confirm a recognized face.
function viewerFaces(it, d, info, media) {
  const list = d.faces || [];
  if (!list.length) return;
  ensurePeopleList();
  const org = organizeOn();
  const stage = media.closest('.stage');
  const box = h('div', { class: 'face-box' });
  const showBox = (f, on) => {
    if (!stage) return;
    if (!on) { box.remove(); return; }
    const sr = stage.getBoundingClientRect(), mr = media.getBoundingClientRect();
    const nw = media.naturalWidth || d.width || 1, nh = media.naturalHeight || d.height || 1;
    let w = mr.width, hh = mr.height, ox = 0, oy = 0;
    if (w / hh > nw / nh) { w = hh * nw / nh; ox = (mr.width - w) / 2; } else { hh = w * nh / nw; oy = (mr.height - hh) / 2; }
    Object.assign(box.style, { left: `${mr.left - sr.left + ox + f.x * w}px`, top: `${mr.top - sr.top + oy + f.y * hh}px`, width: `${f.w * w}px`, height: `${f.h * hh}px` });
    if (!box.isConnected && !media.classList.contains('turned') && !media.style.transform) stage.append(box);
  };
  const after = () => { S.tagsCache = null; peopleNamesAt = 0; renderViewer(); };
  const row = (f) => {
    const named = f.person && f.person_source !== 'suggested';
    const input = h('input', { type: 'text', list: 'peoplelist', placeholder: named ? 'Someone else? Type a name' : 'Who is this?', 'aria-label': 'Name for this face', disabled: !org });
    const save = async () => {
      const n = input.value.trim();
      if (!n) return;
      const r = await guard(() => api('/api/faces/name', { face_ids: [f.id], name: n }));
      if (r) { toast(f.person && named ? `Moved from ${f.person} to ${r.name}. The photo's tags follow.` : `Named ${r.name}.`); after(); }
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save(); } });
    input.addEventListener('change', save);
    const el = h('div', { class: 'vface' + (viewerFaceFocus === f.id ? ' focus' : '') },
      h('img', { src: `/face/${f.id}`, alt: '' }),
      h('div', { class: 'vface-who' },
        h('div', {}, f.person ? h('b', {}, f.person) : h('span', { class: 'muted' }, f.unknown ? 'Don\'t know yet' : 'Not named'),
          f.person ? h('span', { class: 'small muted' }, ` · ${f.person_source === 'user' ? 'confirmed' : f.person_source === 'auto' ? `recognized${f.match != null ? ' ' + pct(f.match) : ''}` : 'a guess'}`) : null),
        org ? h('div', { class: 'row' }, input,
          f.person && f.person_source !== 'user' ? h('button', { class: 'link', title: `Yes, this is ${f.person}`, onclick: async () => { if (await guard(() => api('/api/faces/confirm', { face_ids: [f.id] }))) after(); } }, '✓') : null,
          f.person ? h('button', { class: 'link', title: `This isn't ${f.person}: take the name off this face and the photo`, onclick: async () => {
            if (await guard(() => api('/api/faces/not', { face_ids: [f.id], name: f.person }))) { toast(`Took ${f.person} off this face.`); after(); }
          } }, `Not ${f.person.split(' ')[0]}`) : null) : null));
    el.addEventListener('mouseenter', () => showBox(f, true));
    el.addEventListener('mouseleave', () => showBox(f, false));
    return el;
  };
  const sec = h('div', { class: 'viewer-faces' }, h('div', { class: 'small muted' }, `Faces (${list.length})`), list.map(row));
  const stories = info.querySelector('.vstories');
  if (stories) info.insertBefore(sec, stories); else add(info, sec);
  const focus = list.find((f) => f.id === viewerFaceFocus);
  if (focus) {
    const outline = () => showBox(focus, true);
    if (media.complete) setTimeout(outline, 50); else media.addEventListener('load', outline, { once: true });
  }
  viewerFaceFocus = null;
}
