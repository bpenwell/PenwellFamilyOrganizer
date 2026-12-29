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
const SOURCE_WORD = { user: 'Named by you', auto: 'Recognized', suggested: 'A guess' };
// one change to who is who, saved in turn (saveInTurn): it gives up rather than hold up the ones behind it
const saveFaces = (path, body) => api(path, body, SAVE_WAIT);
// After the last name or correction every other face is matched against them (matchFaces in app.js): say what
// that changed, so it's plain that the app learns from it.
function learnedNote(r) {
  if (!r) return '';
  let out = '';
  if (r.new_auto) out += ` The app then found ${plural(r.new_auto, 'more face')}${r.new_suggested ? ` and ${plural(r.new_suggested, 'new guess', 'new guesses')} to check` : ''}.`;
  else if (r.new_suggested) out += ` The app now has ${plural(r.new_suggested, 'new guess', 'new guesses')} to check.`;
  if (r.new_strangers) out += ` ${plural(r.new_strangers, 'more face')} of the same stranger ${r.new_strangers === 1 ? 'is' : 'are'} set aside too.`;
  if (r.dropped) out += ` ${plural(r.dropped, 'face')} lost a name that no longer fit.`;
  return out;
}
// Somebody nobody needs to name, such as a face in the crowd: no name, no count, and never asked about again. Every way in offers Undo.
const STRANGER_TIP = 'For somebody you don\'t need to name, such as a face in the crowd. The app won\'t ask about them again, here or in other photos. You\'ll find them under Strangers on the People page.';
async function setStrangers(ids, refresh, rest) {
  const r = await saveFaces('/api/faces/stranger', { face_ids: ids, rest: rest || [] });
  const undo = () => saveInTurn('Bringing back strangers', async () => {
    const b = await saveFaces('/api/faces/stranger', { face_ids: r.ids, undo: true });
    toast(`${plural(b.back, 'face')} back with the faces without a name.`);
  }, refresh);
  return { msg: `${r.strangers === 1 ? 'Stranger set aside' : `${plural(r.strangers, 'face')} set aside as strangers`}.${r.left ? ` ${plural(r.left, 'face')} didn\'t clearly fit and ${r.left === 1 ? 'stays' : 'stay'} in the list.` : ''}`, undo };
}
const sayDone = (x) => (x && x.undo ? toastAction(x.msg, 'Undo', x.undo) : toast(x));
const namedMessage = (r) => `Named ${plural(r.named, 'face')} ${r.name}, now in ${plural(r.photos, 'photo')}.`;
// The People page keeps its place when it redraws after a change: how many groups were shown, which lists were open.
// `saving`: groups already named or set aside, waiting for their turn to be saved.
const GROUPS_AT_ONCE = 8;  // the biggest ones: naming those is what helps most
const PEOPLE_UI = { shown: 0, piles: new Map(), saving: new Set(), everyone: false, options: false, drafts: new Map() };
// `drafts`: a name typed on a group card but not saved yet, with the faces clicked away and the ones seen, so a redraw keeps it.
// The draft of a group: the same faces, or most of them (a face can join or leave after a change), or it isn't that group.
function draftOf(g) {
  const ids = g.sample.map((f) => f.id), lib = S.lib && S.lib.id;
  const key = `${lib}:${ids.join()}`;
  let draft = PEOPLE_UI.drafts.get(key);
  if (!draft) {
    for (const [k, d] of PEOPLE_UI.drafts) {
      if (d.lib !== lib || ids.filter((i) => d.ids.has(i)).length * 2 <= Math.max(ids.length, d.ids.size)) continue;
      PEOPLE_UI.drafts.delete(k);
      if (PEOPLE_UI.typing === k) PEOPLE_UI.typing = key;
      draft = d;
      break;
    }
    draft = draft || { name: '', marked: new Set(), seen: new Set(), page: 0 };
    PEOPLE_UI.drafts.set(key, draft);
  }
  if (draft.n !== g.faces) draft.faces = null;  // its other faces are asked for again
  Object.assign(draft, { lib, ids: new Set(ids), n: g.faces });
  return [key, draft];
}
const refreshPeople = (v) => keepScroll(async () => {
  const r = await viewPeople(v);
  const d = PEOPLE_UI.drafts.get(PEOPLE_UI.typing);
  if (d && d.box.isConnected && document.activeElement === document.body) { d.box.focus(); d.box.setSelectionRange(d.box.value.length, d.box.value.length); }
  return r;
}).then((r) => { if (window.refreshGuide) window.refreshGuide(); return r; });  // and the "to name" count above

// Open the photo a face is in. From a dialog, the photo opens on top of it (Esc or ✕ comes back to the dialog,
// with everything you picked still picked), and the face is outlined.
// `faces` is the list of faces it was opened from, in the order on screen: next and previous go through their photos.
async function openFacePhoto(pid, faceId, faces) {
  const d = await guard(() => api(`/api/photo/${pid}`));
  if (!d) return;
  const overDialog = !!$('.modal-bg');
  const seen = new Map();
  for (const f of faces || []) if (!seen.has(f.photo_id)) seen.set(f.photo_id, { id: f.photo_id, face_id: f.id, lookup: true });
  const it = { id: d.id, face_id: faceId || null, kind: d.kind, thumb: d.thumb, filename: d.filename, taken_at: d.taken_at, width: d.width, height: d.height, view_turns: d.view_turns };
  seen.set(d.id, it);
  const list = [...seen.values()];
  openViewerList(list, list.indexOf(it));
  const v = $('.viewer');
  if (v) v.classList.toggle('over', overDialog);
}
const openPhotoById = (pid) => openFacePhoto(pid);

// A face on a group card: one click leaves it out (it stays visible, with a red ring), another takes it back.
function faceTile(f, marked, list, changed) {
  const el = h('button', { class: 'face pick-out' + (marked.has(f.id) ? ' off' : ''), 'aria-pressed': String(marked.has(f.id)), 'aria-label': `Face from ${faceDate(f)}: leave it out`,
    title: `${faceDate(f)}\n${f.path}\nSomeone else? Click to leave this face out. Double-click to open the photo.` },
    h('img', { src: `/face/${f.id}`, alt: '', loading: 'lazy' }));
  el.addEventListener('click', () => {
    if (marked.has(f.id)) marked.delete(f.id); else marked.add(f.id);
    el.classList.toggle('off', marked.has(f.id));
    el.setAttribute('aria-pressed', String(marked.has(f.id)));
    changed();
  });
  el.addEventListener('dblclick', () => openFacePhoto(f.photo_id, f.id, list));
  return el;
}

// "These are <name>": the faces that were on screen, the rest of the group, and the ones clicked away. The app names
// the rest too, apart from faces that don't clearly belong: those stay to be checked (faces.name_group).
async function nameGroup(ids, draft, name) {
  const inGroup = new Set(ids);
  const seen = [...draft.seen].filter((i) => inGroup.has(i) && !draft.marked.has(i));
  const r = await saveFaces('/api/faces/name', { face_ids: seen, name, out: [...draft.marked],
    rest: ids.filter((i) => !draft.seen.has(i) && !draft.marked.has(i)) });
  toast(namedMessage(r) + (r.left ? ` ${plural(r.left, 'face')} didn\'t clearly fit and ${r.left === 1 ? 'is' : 'are'} left out for now.` : ''));
  S.tagsCache = null; peopleNamesAt = 0;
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

// opts: { key, mode: 'group' | 'person' | 'pile' | 'unknown' | 'strangers', name, guess, load: async () => faces[], sorts, onChange }
function sorterBody(opts) {
  const picked = picksFor(opts.key);
  // faces a button was already pressed for: dimmed and out of the selection, so the next ones can be picked
  // straight away. `saved` ones are done and leave `saving` when the list is loaded again.
  const saving = new Set(), saved = new Set();
  let list = [];
  let last = null;
  let sort = opts.sorts[0];
  const grid = h('div', { class: 'faces sorter-grid' });
  grid.style.setProperty('--face', faceSize() + 'px');
  const count = h('span', { class: 'small muted' });
  const big = h('div', { class: 'sorter-preview' }, h('div', { class: 'small muted' }, 'Point at a face to see it bigger. Double-click for the whole photo.'));
  const pickedBox = h('div', { class: 'sorter-picked' });
  const nameBox = h('input', { type: 'text', list: 'peoplelist', placeholder: opts.mode === 'person' ? 'Move them to… (any name)' : 'Who is this?', 'aria-label': 'Name for the selected faces' });
  const body = h('div', { class: 'sorter' });
  const side = h('aside', { class: 'sorter-side' });
  const tiles = new Map();

  const preview = (f) => put(big,
    h('img', { src: `/face/${f.id}`, alt: '' }),
    h('div', { class: 'small' }, faceDate(f)),
    f.person && f.source ? h('div', { class: 'small' }, `${f.person} · ${SOURCE_WORD[f.source] || ''}${f.match != null && f.source !== 'user' ? ` (${pct(f.match)} alike)` : ''}`) : null,
    f.fit != null ? h('div', { class: 'small muted' }, `${pct(Math.max(0, f.fit))} like the rest of this list`) : null,
    f.tagged && f.tagged.length ? h('div', { class: 'small' }, `This photo is tagged ${f.tagged.join(', ')}`) : null,
    h('div', { class: 'small muted path' }, f.path),
    h('button', { class: 'link', onclick: () => openFacePhoto(f.photo_id, f.id, list) }, 'Open the photo'),
    f.alike ? [' · ', h('button', { class: 'link', onclick: () => openAlike(f) }, `See all ${(f.alike + 1).toLocaleString()} faces like this one`)] : null);
  // the ×96 on a face: every unnamed face that looks like it, in a sorter of its own, to check and name them
  const openAlike = (f) => faceSorter(`Faces that look like this one (${(f.alike + 1).toLocaleString()})`,
    'The most alike come first. Select the ones that are the same person, then type the name.',
    { key: `alike:${f.id}`, mode: 'pile', sorts: ['fit', 'old', 'new'],
      load: async () => ((await guard(() => api(`/api/faces/alike?full=1&id=${f.id}`))) || { faces: [] }).faces,
      onChange: () => { if (opts.onChange) opts.onChange(); load(); } });
  const refreshPicked = () => {
    const shown = list.filter((f) => picked.has(f.id));
    count.textContent = plural(list.length, 'face');
    put(pickedBox, h('div', { class: 'small' }, h('b', {}, `Selected (${shown.length.toLocaleString()})`),
      shown.length ? [' ', h('button', { class: 'link', onclick: () => { picked.clear(); redraw(); } }, 'Clear')] : null),
    shown.length ? h('div', { class: 'picked-strip' }, shown.slice(0, 120).map((f) => h('button', { class: 'mini', title: 'Click to unselect', onclick: () => toggle(f) }, h('img', { src: `/face/${f.id}`, alt: '' }))))
      : h('div', { class: 'small muted' }, 'Click a face to select it.'));
    // buttons that work on the selection are greyed out until something is selected, and say how many
    for (const b of pickBtns) {
      b.disabled = !shown.length;
    }
    if (restBtn) restBtn.textContent = shown.length ? `Name all except selected (${restIds().length.toLocaleString()})` : `Name all ${restIds().length.toLocaleString()}`;
    if (alikeBtn) alikeBtn.disabled = last == null;
  };
  const toggle = (f, on) => {
    if (saving.has(f.id)) return;
    const want = on === undefined ? !picked.has(f.id) : on;
    if (want) picked.add(f.id); else picked.delete(f.id);
    const t = tiles.get(f.id);
    if (t) t.classList.toggle('picked', want);
    refreshPicked();
  };
  const tile = (f) => {
    const el = h('button', { class: 'face sorter-face' + (picked.has(f.id) ? ' picked' : '') + (saving.has(f.id) ? ' saving' : ''), title: `${faceDate(f)}\n${f.path}\nClick to select, hold Shift to select a row of them, double-click to open the photo.` },
      h('img', { src: `/face/${f.id}`, alt: '', loading: 'lazy' }),
      opts.mode === 'person' && f.source ? h('span', { class: `src src-${f.source}` }, f.source === 'user' ? icon('check') : f.source === 'auto' ? 'auto' : '?')
        : f.auto ? h('span', { class: 'src src-auto', title: 'The app set this one aside, because it looks like a stranger' }, 'auto') : null,
      f.fit != null ? h('span', { class: 'fit' }, pct(Math.max(0, f.fit))) : f.alike ? h('span', { class: 'fit fit-open', title: `${f.alike} other faces without a name look like this one. Click to see them all.` }, `×${f.alike + 1}`) : null,
      f.tagged && f.tagged.length ? h('span', { class: 'tagged', title: `This photo is tagged ${f.tagged.join(', ')}` }, icon('tag')) : null);
    el.addEventListener('click', (e) => {
      if (e.target.closest('.fit-open')) { e.stopPropagation(); openAlike(f); return; }
      if (e.shiftKey && last != null) {
        const a = list.findIndex((x) => x.id === last), b = list.findIndex((x) => x.id === f.id);
        if (a >= 0 && b >= 0) { for (let i = Math.min(a, b); i <= Math.max(a, b); i++) toggle(list[i], true); last = f.id; return; }
      }
      last = f.id; toggle(f);
      if (alikeBtn) alikeBtn.disabled = false;
    });
    el.addEventListener('dblclick', () => openFacePhoto(f.photo_id, f.id, list));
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
    if (!list.length) put(grid, h('div', { class: 'muted small' }, 'Loading…'));
    const settled = [...saved];
    saved.clear();
    list = (await opts.load()) || [];
    settled.forEach((i) => saving.delete(i));
    const ids = new Set(list.map((f) => f.id));
    for (const id of [...picked]) if (!ids.has(id)) picked.delete(id);
    redraw();
  };
  const pickedIds = () => list.filter((f) => picked.has(f.id)).map((f) => f.id);
  const restIds = () => list.filter((f) => !picked.has(f.id) && !saving.has(f.id)).map((f) => f.id);
  // every action: check, take its faces out of the selection, save (in turn, counted in the bottom bar), say what
  // happened, and load the list again once nothing more is waiting. `plan` gives { ids, say, run }, or null to stop.
  const pickBtns = [];
  let restBtn = null, alikeBtn = null;
  const refresh = { key: `sorter:${opts.key}`, run: () => Promise.all([opts.onChange && opts.onChange(), load()]) };
  const act = (label, plan, needPick = true, cls = '', title = '', spins = false) => {
    const b = h('button', { class: cls, title, onclick: async () => {
      if (!organizeOn()) return toast('Open your photo library first.');
      if (needPick && !pickedIds().length) return toast('Select some faces first.');
      const p = plan();
      if (!p) return;
      const wasPicked = p.ids.filter((i) => picked.has(i));
      p.ids.forEach((i) => { picked.delete(i); saving.add(i); const t = tiles.get(i); if (t) { t.classList.remove('picked'); t.classList.add('saving'); } });
      refreshPicked();
      const save = () => saveInTurn(p.say, async () => {
        try {
          sayDone(await p.run());
          wasPicked.forEach((i) => picked.delete(i));
          S.tagsCache = null; peopleNamesAt = 0;
        } catch (e) {
          wasPicked.forEach((i) => picked.add(i));  // not saved: still selected
          throw e;
        } finally { p.ids.forEach((i) => saved.add(i)); }
      }, refresh);
      await (spins ? spinning(b, save) : save());
    } }, label);
    if (needPick) { b.dataset.label = label; b.disabled = true; pickBtns.push(b); }
    return b;
  };
  const typed = () => {
    const n = nameBox.value.trim();
    if (!n) { toast('Type a name first.'); nameBox.focus(); }
    return n;
  };
  const nameIds = (ids, name) => ({ ids, say: `Naming ${plural(ids.length, 'face')} ${name}`,
    run: async () => namedMessage(await saveFaces('/api/faces/name', { face_ids: ids, name })) });
  const nameTyped = () => { const n = typed(); return n ? nameIds(pickedIds(), n) : null; };
  const simple = (url, extra, say, word) => () => {
    const ids = pickedIds();
    return { ids, say: say(plural(ids.length, 'face')),
      run: async () => { await saveFaces(url, Object.assign({ face_ids: ids }, extra || {})); return word(ids.length); } };
  };
  const nameSelected = act('Name selected', nameTyped, true, 'primary');
  const notFace = act('Not a face', () => {
    if (!confirm(`Remove ${plural(pickedIds().length, 'selected face')}? This is for things that aren't faces at all, like a pattern or a statue. For people you don't know yet, press "Don't know them" instead.`)) return null;
    return simple('/api/faces/ignore', {}, (x) => `Removing ${x}`, (n) => `Removed ${plural(n, 'face')}.`)();
  }, true, 'link', 'For things that aren\'t faces at all, like a pattern or a statue');
  const dontKnow = act('Don\'t know them', simple('/api/faces/unknown', {}, (x) => `Setting ${x} aside`, (n) => `${plural(n, 'face')} set aside under "Don't know yet".`),
    true, '', 'Sets them aside under "Don\'t know yet", so someone in the family can name them later.');
  const strangers = act('Strangers', () => {
    const ids = pickedIds();
    return { ids, say: `Setting ${plural(ids.length, 'face')} aside as strangers`, run: () => setStrangers(ids, refresh) };
  }, true, '', STRANGER_TIP);
  const buttons = [];
  if (opts.mode === 'strangers') {
    buttons.push(h('div', { class: 'row' }, nameSelected,
      act('Not strangers', simple('/api/faces/stranger', { undo: true }, (x) => `Bringing back ${x}`, (n) => `${plural(n, 'face')} back with the faces without a name.`),
        true, '', 'Puts them back with the faces without a name')));
  } else if (opts.mode === 'group') {
    restBtn = act('Name all', () => {
      const n = typed();
      if (!n) return null;
      const out = pickedIds(), keep = restIds();
      if (!keep.length) { toast('Every face is selected. Press "Name selected" instead.'); return null; }
      const p = nameIds(keep, n);
      return { ids: [...keep, ...out], say: p.say, run: async () => {
        if (out.length) await saveFaces('/api/faces/not', { face_ids: out, name: n });
        return p.run();
      } };
    }, false, '', 'Names every face here except the selected ones, which leave the group');
    buttons.push(
      h('div', { class: 'row' }, nameSelected, restBtn),
      h('div', { class: 'row' },
        act('Remove from group', simple('/api/faces/not', {}, (x) => `Moving ${x} out of the group`, (n) => `${plural(n, 'face')} moved to Faces without a name.`), true, '',
          'For faces that don\'t belong with the others. They go to Faces without a name.'),
        dontKnow, strangers, notFace));
  } else if (opts.mode === 'person') {
    buttons.push(
      h('div', { class: 'row' }, act('Move selected', nameTyped, true, 'primary',
        'Puts the selected faces under the name you typed above')),
      h('div', { class: 'row' },
        act(`Yes, ${opts.name}`, simple('/api/faces/confirm', {}, (x) => `Saving ${x} as ${opts.name}`, (n) => `${plural(n, 'face')} saved as ${opts.name}.`), true, '', '', true),
        act(`Not ${opts.name}`, simple('/api/faces/not', { name: opts.name }, (x) => `Taking ${x} off ${opts.name}`, (n) => `The name ${opts.name} came off ${plural(n, 'face')} and their photos.`))));
  } else {
    alikeBtn = h('button', { disabled: true, title: 'Selects every face that looks like the last one you clicked', onclick: async () => {
      if (last == null) return toast('Click a face first. Then this selects the ones that look like it.');
      const r = await guard(() => api('/api/faces/alike?id=' + last));
      if (!r) return;
      const here = new Set(list.map((f) => f.id));
      let n = 0;
      for (const id of r.ids) if (here.has(id) && !picked.has(id) && !saving.has(id)) { picked.add(id); n++; }
      redraw();
      toast(n ? `Selected ${plural(n, 'more face')} that look alike.` : 'No other faces here look like that one.');
    } }, 'Select faces like it');
    buttons.push(h('div', { class: 'row' }, nameSelected, alikeBtn),
      h('div', { class: 'row' }, opts.mode !== 'unknown' ? dontKnow : null, strangers, notFace));
  }
  const sortSel = h('select', { 'aria-label': 'Sort faces' }, opts.sorts.map((k) => h('option', { value: k }, SORTS[k][0])));
  sortSel.addEventListener('change', () => { sort = sortSel.value; redraw(); });
  const size = h('input', { type: 'range', min: 56, max: 200, step: 4, value: faceSize(), 'aria-label': 'Face size' });
  size.addEventListener('input', () => { grid.style.setProperty('--face', size.value + 'px'); localStorage.setItem('fp.faceSize', size.value); });
  const guess = opts.guess ? h('div', { class: 'small muted' }, `Might be ${opts.guess.name} (${pct(opts.guess.match)} alike). `,
    h('button', { class: 'link', onclick: () => { nameBox.value = opts.guess.name; nameBox.focus(); } }, 'Use that name')) : null;
  put(side, big, pickedBox, h('label', { class: 'small' }, opts.mode === 'person' ? 'Move the selected faces to' : 'Who is this?'), nameBox, guess, buttons);
  nameBox.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); const b = side.querySelector('.row button:not([disabled])'); if (b) b.click(); } });
  put(body,
    h('div', { class: 'sorter-main' },
      h('div', { class: 'row sorter-bar' }, sortSel, h('label', { class: 'small muted sizer' }, 'Size ', size),
        h('button', { onclick: () => { list.forEach((f) => { if (!saving.has(f.id)) picked.add(f.id); }); redraw(); } }, 'Select all'),
        h('button', { onclick: () => { list.forEach((f) => picked.delete(f.id)); redraw(); } }, 'Unselect all'),
        h('button', { onclick: () => { list.forEach((f) => { if (picked.has(f.id)) picked.delete(f.id); else if (!saving.has(f.id)) picked.add(f.id); }); redraw(); } }, 'Select the others instead'),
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
  // closed before the last change was saved: the page behind redraws when it is
  opts.onChange = () => { changed = true; return body.isConnected || !onChange ? null : onChange(); };
  const body = sorterBody(opts);
  // closing is an ✕ in the corner, not a button at the bottom: a "Done" there read as "save what I selected"
  const close = modal(title, h('div', {}, help ? h('p', { class: 'small muted' }, help) : null, body),
    () => [], 'wide sorter-modal sticky', () => { if (changed && onChange) onChange(); });
  body.closest('.modal').prepend(h('button', { class: 'sorter-close', onclick: close, 'aria-label': 'Close', title: 'Close (Esc)' }, icon('close')));
}

async function groupDialog(g, v) {
  faceSorter(`${plural(g.faces, 'face')} that look alike`,
    'Faces that don\'t belong are near the end. Select those, type the name, then press "Name all except selected".',
    { key: `group:${g.id}`, mode: 'group', guess: g.guess, sorts: ['fit', 'unfit', 'old', 'new'],
      load: async () => ((await guard(() => api(`/api/faces/group/${g.id}`))) || { faces: [] }).faces, onChange: () => refreshPeople(v) });
}

async function personDialog(p, v) {
  faceSorter(`${p.name}'s faces`,
    `The least alike come first. Select the wrong ones, then type who they are or press "Not ${p.name}".`,
    { key: `person:${p.name}`, mode: 'person', name: p.name, sorts: ['unfit', 'fit', 'old', 'new'],
      load: async () => {
        const r = await guard(() => api('/api/faces/person?name=' + encodeURIComponent(p.name)));
        return r ? [...r.suggested, ...r.auto, ...r.user] : [];
      }, onChange: () => refreshPeople(v) });
}

// ---------------------------------------------------------------- face finding
// Three separate things, said plainly: finding faces (once for the whole library, then only new photos, also
// by itself after each scan), re-matching (uses everything you've named and corrected; no photo is opened
// again) and starting over. One panel at the top of the People page: how far it is, the buttons, and Options (people in
// the background, look again in every photo). It updates itself in place while a job runs, so nothing around it redraws,
// and it stays the same panel when the page around it is drawn again.
// Without a key (licensing.py, FREE_NAMES): how many people can still be named
const freeNamesLine = (free) => (!free ? null : h('div', { class: 'small free-names' }, free.left
  ? `You can name ${free.left < free.limit ? `${free.left} more ${free.left === 1 ? 'person' : 'people'}` : plural(free.limit, 'person', 'people')} without a key. A key lets you name everyone.`
  : 'You\'ve named three people. A key lets you name everyone else, add their stories and bring in your phone photos.'));

// Nobody's face is measured before somebody said yes (faces.agreed). Asked on the home page once there are photos, and
// when "Look for faces" is pressed. `now`: they pressed the button, so it starts without waiting for the other checks.
const FACE_ASK = 'Look for faces in your photos?';
const FACE_WHY = 'Then you can name someone once, and the app looks for them in your other photos.';
const FACE_HOW = 'For each face, the app saves numbers that describe it, called a face code. That is how it tells people apart. Face codes stay in your library on the drive, and go along when you copy it. Nothing is uploaded. You can delete them at any time on the People page, under Options.';
const answerFaces = (yes, now) => guard(() => api('/api/faces/answer', { yes, now: !!now }));
function askForFaces(after) {
  modal(FACE_ASK, h('div', { class: 'face-ask' }, h('p', {}, FACE_WHY), h('p', { class: 'muted' }, FACE_HOW)), (close) => [
    h('button', { onclick: close }, 'Not now'),
    h('button', { class: 'primary face-yes', onclick: async (e) => {
      if (!await busy(e.currentTarget, 'Starting…', () => answerFaces(true, true))) return;
      close(); after();
    } }, 'Yes, look for faces')], 'click-only');
}
window.faceQuestion = function faceQuestion(box) {
  api('/api/faces/question').then((r) => {
    if (!r.ask || !box.isConnected) return;
    const say = async (btn, yes) => {
      if (!await busy(btn, yes ? 'Starting…' : 'Saving…', () => answerFaces(yes))) return;
      put(card, h('p', { role: 'status' }, yes ? 'The app looks for faces next. You can keep using it.' : 'The app won\'t look for faces. You can start it later on the People page.'));
    };
    const card = h('section', { class: 'home-hello face-ask', 'aria-label': FACE_ASK }, h('h2', {}, FACE_ASK), h('p', {}, FACE_WHY),
      h('p', { class: 'small muted' }, FACE_HOW),
      h('div', { class: 'row' }, h('button', { class: 'primary face-yes', onclick: (e) => say(e.currentTarget, true) }, 'Yes, look for faces'),
        h('button', { class: 'face-no', onclick: (e) => say(e.currentTarget, false) }, 'No')));
    add(box, card);
  }).catch(() => {});
};
function deleteFacesDialog(sm, after) {
  const ok = h('input', { type: 'checkbox', class: 'face-sure' });
  modal('Delete all face data?', h('div', { class: 'face-delete' },
    h('p', {}, `This deletes every face code, face picture and group${sm.faces ? ` (${plural(sm.faces, 'face')})` : ''} from this library. This can't be undone.`),
    h('ul', {}, h('li', {}, 'Your photos aren\'t touched.'),
      h('li', {}, 'Names you gave stay on their photos.'),
      sm.auto || sm.suggested ? h('li', {}, `Names the app added by itself come off (${plural(sm.auto, 'face')}).`) : null,
      sm.damaged_files ? h('li', {}, 'The damaged library file that was kept after a repair goes too, because it can hold face data.') : null,
      h('li', {}, 'Copies of your library on other drives keep their own face data. Delete it there too if you want it gone.')),
    h('label', { class: 'row' }, ok, 'I want to delete all face data')), (close) => {
    const go = h('button', { class: 'danger face-delete-go', disabled: true, onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Deleting…', () => guard(() => api('/api/faces/delete', { confirm: true })));
      if (!r) return;
      S.tagsCache = null;
      close(); toast('All face data is deleted. The app won\'t look for faces unless you ask it to.'); after();
    } }, 'Delete all face data');
    ok.addEventListener('change', () => { go.disabled = !ok.checked; });
    return [h('button', { onclick: close }, 'Cancel'), go];
  });
}

const FACE_RUNNING = ['starting', 'downloading', 'finding', 'matching', 'grouping'];
const FACE_TIP = 'This happens on this computer. Nothing is uploaded. The first time, it may download a free face finder (about 39 MB). You can delete all face data under Options.';
function facePanel(v, st) {
  const box = v.querySelector('.face-status') || h('div', { class: 'panel face-status' });
  if (st) drawFacePanel(box, v, st);
  return box;
}
function drawFacePanel(box, v, st) {
  clearTimeout(facePoll);
  if (!st.support.ok) return put(box, h('div', { class: 'muted' }, st.support.reason));
  const sm = st.summary, job = st.job;
  const running = !!(job && FACE_RUNNING.includes(job.state));
  const poll = async () => {
    if (!box.isConnected) return;
    const s2 = await api('/api/faces/status').catch(() => null);
    if (!s2 || !box.isConnected) return;
    const stillRunning = !!(s2.job && FACE_RUNNING.includes(s2.job.state));
    drawFacePanel(box, v, s2);
    // the groups and names below changed: show them once, keeping the place on the page
    if (running && !stillRunning) refreshPeople(v);
  };
  const start = (body, label, cls, title) => h('button', { class: cls || '', title: title || '', onclick: async (e) => {
    if (!organizeOn() && body.refresh_only) return toast('Open your photo library first.');
    if (!body.refresh_only && !sm.agreed) return askForFaces(poll);
    const r = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/faces/scan', body)));
    if (!r) return;
    poll();
    loadManageSummary().then(() => { if (window.redrawGuide) window.redrawGuide(); }).catch(() => {});  // the bar above says so too
  } }, label);
  const edits = sm.edits_since_rematch || 0;
  const lastResult = job && job.message && ['done', 'error', 'cancelled'].includes(job.state)
    ? h('div', { class: 'small ' + (job.state === 'error' ? 'bad' : job.refresh_only && job.state === 'done' ? 'ok' : 'muted') }, job.message,
      job.state === 'error' ? [' ', copyDetailsButton(job.error_id || null)] : null) : null;

  if (running) {
    const done = job.total ? Math.round((job.done / job.total) * 100) : 0;
    put(box, h('div', {},
      h('div', {}, job.state === 'downloading' ? job.message : job.state === 'finding'
        ? `Finding faces: ${job.done.toLocaleString()} of ${job.total.toLocaleString()} photos, ${plural(job.faces, 'face')} so far${job.paused ? ' · paused' : job.eta_seconds != null ? ' · ' + fmtEta(job.eta_seconds) : ''}`
        : job.state === 'matching' ? (job.refresh_only ? 'Checking the other faces against the ones you named…' : 'Looking for the people you\'ve named…')
          : job.state === 'grouping' ? 'Putting faces that look alike together…' : 'Starting…'),
      job.state === 'finding' ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: done + '%' } })) : null,
      job.memory_note ? h('div', { class: 'small warn memory-note' }, job.memory_note) : null,
      h('div', { class: 'small muted', style: { wordBreak: 'break-all' } }, job.current || ''),
      h('div', { class: 'row' },
        job.state === 'finding' ? h('button', { onclick: async () => { await api(`/api/jobs/faces/${job.paused ? 'resume' : 'pause'}`, {}).catch(() => null); poll(); } }, job.paused ? 'Resume' : 'Pause') : null,
        h('button', { onclick: async () => { await api('/api/faces/cancel', {}); poll(); } }, 'Stop'))));
    facePoll = setTimeout(poll, 1500);
    return box;
  }

  const counts = sm.faces ? `${plural(sm.faces, 'face')}: ${sm.confirmed.toLocaleString()} named by you, ${sm.auto.toLocaleString()} recognized by the app` : '';
  const findBtn = sm.photos_to_check || !sm.photos_checked
    ? start({}, sm.photos_checked ? `Check ${plural(sm.photos_to_check, 'more photo')}` : 'Look for faces', 'primary') : null;
  const rematchBtn = sm.faces ? start({ refresh_only: true }, 'Check the other faces again', edits ? 'primary' : '',
    'Looks for the people you\'ve named in the other faces. Takes about a minute.') : null;
  const editsLine = sm.faces && edits ? h('div', { class: 'small muted' }, `${plural(edits, 'face')} named or corrected since the last check`) : null;

  const part = (title, text, ...rest) => h('div', { class: 'face-step' }, h('h3', {}, title), h('p', { class: 'small muted' }, text), ...rest);
  const options = !sm.photos_checked && !sm.faces && !sm.has_data ? null : h('details', { class: 'face-options small', open: PEOPLE_UI.options, ontoggle: (e) => { PEOPLE_UI.options = e.currentTarget.open; } },
    h('summary', {}, 'Options'),
    findBtn || !sm.photos_checked ? null : h('p', {}, withIcon('check', `Every photo has been checked (${sm.photos_checked.toLocaleString()})`)),
    sm.faces ? part('People in the background',
      ['The app leaves out people who are only in the background of a photo. ', infoTip('You can still name them, under In the background.')],
      h('label', { class: 'row small' }, h('input', { type: 'checkbox', class: 'show-background', checked: sm.show_background, onchange: async (e) => {
        const box = e.currentTarget, on = box.checked;
        box.disabled = true;
        if (await guard(() => api('/api/faces/background', { show: on }))) return poll();
        box.checked = !on; box.disabled = false;
      } }), 'Suggest names for them too')) : null,
    sm.photos_checked ? part('Start over', 'Only needed when an update gets better at finding faces.',
      h('button', { onclick: async (e) => {
        if (!sm.agreed) return askForFaces(poll);
        if (!confirm('Look for faces again in every photo? The names you gave are kept. This takes as long as the first time.')) return;
        if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/faces/scan', { redo_all: true })))) poll();
      } }, 'Look again in every photo')) : null,
    sm.has_data ? part('Delete all face data', 'For when you no longer want the app to know faces. Names you gave stay on their photos.',
      h('button', { class: 'bad face-delete-all', onclick: () => deleteFacesDialog(sm, () => refreshPeople(v)) }, 'Delete all face data…')) : null);
  return put(box, h('div', {},
    h('div', {}, counts || 'Put a name to a face, and the app looks for that person in your other photos.', ' ', infoTip(FACE_TIP)),
    editsLine, lastResult, freeNamesLine(st.free_names),
    h('div', { class: 'row', style: { marginTop: '8px' } }, findBtn, rematchBtn),
    options));
}
// Re-match from anywhere on the People page: start it, wait, say what changed, redraw the page in place.
async function rematchNow(btn, v) {
  if (!organizeOn()) return toast('Open your photo library first.');
  await busy(btn, 'Checking…', async () => {
    if (!await guard(() => api('/api/faces/scan', { refresh_only: true }))) return;
    for (;;) {
      await new Promise((r) => setTimeout(r, 1000));
      const st = await api('/api/faces/status').catch(() => null);
      if (!st || !st.job || !FACE_RUNNING.includes(st.job.state)) {
        if (st && st.job && st.job.message) toast(st.job.message, st.job.state === 'error' ? { errorId: st.job.error_id } : undefined);
        break;
      }
    }
  });
  if (v) refreshPeople(v);
}
// One group of look-alikes. Naming all of it is the one big button; the faces are there to look through (a page at a
// time), and a click on a wrong one leaves it out.
function groupCard(g, v) {
  const [key, draft] = draftOf(g);
  const { marked, seen } = draft;
  const doubts = g.doubts || [];
  const name = h('input', { type: 'text', list: 'peoplelist', placeholder: g.guess ? 'Someone else? Type a name' : 'Who is this?', 'aria-label': 'Name for these faces', value: draft.name });
  draft.box = name;
  name.addEventListener('input', () => { draft.name = name.value; say(); });
  name.addEventListener('focus', () => { PEOPLE_UI.typing = key; });
  // left by hand, not because the page is being drawn again (then the box is gone a moment later)
  name.addEventListener('blur', () => setTimeout(() => { if (name.isConnected && document.activeElement !== name && PEOPLE_UI.typing === key) PEOPLE_UI.typing = null; }));
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); nameBtn.click(); } });
  // the card dims and its change waits its turn, so the next group can be named straight away
  const send = async (what, run) => {
    PEOPLE_UI.saving.add(g.id);
    card.classList.add('saving');
    await saveInTurn(what, () => run().finally(() => PEOPLE_UI.saving.delete(g.id)), { key: 'people', run: () => refreshPeople(v) });
  };
  const allIds = async () => (await api(`/api/faces/group/${g.id}?ids=1`)).ids;
  const dates = g.first ? (g.first.slice(0, 4) === (g.last || '').slice(0, 4) ? g.first.slice(0, 4) : `${g.first.slice(0, 4)}–${(g.last || '').slice(0, 4)}`) : '';
  const nameBtn = h('button', { class: 'primary', onclick: () => {
    if (!organizeOn()) return toast('Open your photo library to name people.');
    const who = name.value.trim() || (g.guess ? g.guess.name : '');
    if (!who) { toast('Type a name first.'); name.focus(); return; }
    if (![...seen].some((i) => !marked.has(i))) return toast('You left out every face you\'ve seen here. Look at more faces first, or press "Don\'t know them".');
    const ids = allIds();  // the group as it is now, before the changes ahead of this one are matched
    ids.catch(() => {});  // said when its turn comes
    send(`Naming ${plural(Math.max(0, g.faces - marked.size), 'face')} ${who}`, async () => {
      // tried again after a failure: the first question may be what failed
      await nameGroup(await ids.catch(allIds), draft, who);
      PEOPLE_UI.drafts.delete(key);
    });
  } });
  const out = h('span', { class: 'small muted', 'aria-live': 'polite' });
  const say = () => {
    const n = Math.max(0, g.faces - marked.size).toLocaleString();
    const all = marked.size ? `the other ${n}` : `all ${n}`;
    nameBtn.textContent = g.guess && !name.value.trim() ? `Yes, name ${all} ${g.guess.name}` : `Name ${all}`;
    out.textContent = marked.size ? `${marked.size.toLocaleString()} left out` : '';
  };
  // the faces: the ones that came with the card, then the rest of the group a page at a time
  const strip = h('div', { class: 'faces', 'aria-live': 'polite' });
  const where = h('span', { class: 'small muted' });
  const size = g.sample.length || 1;
  const pages = Math.ceil((g.faces - doubts.length) / size);
  const turn = async (to) => {
    let list = g.sample;
    if (to > 0) {
      if (!draft.faces) {
        const r = await guard(() => api(`/api/faces/group/${g.id}`));
        if (!r) return;
        const here = new Set([...g.sample, ...doubts].map((f) => f.id));
        draft.faces = r.faces.filter((f) => !here.has(f.id));
      }
      list = draft.faces.slice((to - 1) * size, to * size);
      if (!list.length) { next.disabled = true; return; }
    }
    draft.page = to;
    list.forEach((f) => seen.add(f.id));
    put(strip, list.map((f) => faceTile(f, marked, list, say)));
    where.textContent = `Faces ${(to * size + 1).toLocaleString()} to ${(to * size + list.length).toLocaleString()} of ${g.faces.toLocaleString()}`;
    back.disabled = !to;
    next.disabled = to + 1 >= pages || to > 0 && to * size >= draft.faces.length;
  };
  const flip = openOnce((step) => turn(Math.max(0, draft.page + step)));
  const back = h('button', { 'aria-label': 'Faces before these', title: 'Faces before these', onclick: () => flip(-1) }, icon('left'));
  const next = h('button', { 'aria-label': 'More faces', title: 'More faces', onclick: () => flip(1) }, icon('right'));
  doubts.forEach((f) => seen.add(f.id));
  const card = h('div', { class: 'panel facegroup' + (PEOPLE_UI.saving.has(g.id) ? ' saving' : '') },
    h('div', { class: 'row' }, h('b', {}, g.guess ? `Is this ${g.guess.name}?` : plural(g.faces, 'face')),
      h('span', { class: 'muted small' }, `${g.guess ? `${plural(g.faces, 'face')} ` : ''}in ${plural(g.photos, 'photo')}${dates ? ' · ' + dates : ''}`)),
    strip,
    pages > 1 ? h('div', { class: 'row group-pages' }, back, next, where) : null,
    doubts.length ? h('div', { class: 'group-doubts' }, h('div', { class: 'small muted' }, 'These look the least like the others. Is one of them someone else?'),
      h('div', { class: 'faces' }, doubts.map((f) => faceTile(f, marked, doubts, say)))) : null,
    h('div', { class: 'row group-name' }, name, nameBtn),
    h('div', { class: 'row small' }, out, h('span', { class: 'spacer' }),
      h('button', { class: 'link', title: 'Sets these faces aside under "Don\'t know yet", so someone in the family can name them later.', onclick: () => {
        if (!organizeOn()) return toast('Open your photo library first.');
        const wait = allIds();
        wait.catch(() => {});
        send(`Setting ${plural(g.faces, 'face')} aside`, async () => {
          const ids = await wait.catch(allIds);
          await api('/api/faces/unknown', { face_ids: ids });
          toast(`${plural(ids.length, 'face')} set aside under "Don't know yet", near the bottom of this page.`);
        });
      } }, 'Don\'t know them'),
      h('button', { class: 'link', title: STRANGER_TIP, onclick: () => {
        if (!organizeOn()) return toast('Open your photo library first.');
        const shown = [...seen].filter((i) => !marked.has(i));
        if (!shown.length) return toast('You left out every face you\'ve seen here. Look at more faces first.');
        const wait = allIds();
        wait.catch(() => {});
        send(`Setting ${plural(Math.max(0, g.faces - marked.size), 'face')} aside as strangers`, async () => {
          const ids = await wait.catch(allIds), here = new Set(ids);
          sayDone(await setStrangers(shown.filter((i) => here.has(i)), { key: 'people', run: () => refreshPeople(v) }, ids.filter((i) => !seen.has(i) && !marked.has(i))));
          PEOPLE_UI.drafts.delete(key);
        });
      } }, 'Strangers'),
      h('button', { class: 'link', title: 'Every face in this group, to select from by hand', onclick: () => groupDialog(g, v) }, 'Sort faces…')));
  const page = draft.page;
  say();
  turn(0);
  if (page) turn(page);
  return card;
}

// A list of faces that opens below its title. It stays open, with its faces and what you selected, while you
// work in it: when the page redraws after a change, the same list is carried over and only its count changes.
function pileSection(v, title, help, opts) {
  const old = PEOPLE_UI.piles.get(opts.key);
  if (old && old.isConnected) {
    old.querySelector('summary').textContent = title;
    return old;
  }
  const det = h('details', { class: 'panel pile' }, h('summary', {}, title));
  let body = null;
  const show = () => {
    if (body) { body.reload(); return; }
    body = sorterBody(opts);
    add(det, opts.tip || null, h('p', { class: 'small muted' }, help), body);
  };
  det.addEventListener('toggle', () => { if (det.open) show(); });
  PEOPLE_UI.piles.set(opts.key, det);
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
  if (!name) { undo(); return toast('The name was empty, so the old one was kept.'); }
  const parts = severalPeople(name);
  if (parts.length) { undo(); return toast(`"${name}" looks like ${parts.length} people. Use one name per person (add the others with Add a person).`); }
  const status = row.querySelector('.save-state');
  delete row.dataset.unsaved;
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
    row.dataset.unsaved = '1';
    if (status) { status.textContent = 'Not saved. Press Enter to try again.'; status.className = 'save-state small warn'; }
    return toast(`That didn't save: ${e.message}`, e);
  }
  S.tagsCache = null;
  if (name !== p.name) {
    const col = [fields.rn, fields.bd, fields.al].indexOf(document.activeElement);
    PEOPLE_KEEP.add(name.toLowerCase());
    toast(`Saved. ${p.name} is now ${name}.`);
    await viewPeople(v);
    const nrow = v.querySelector(`tr[data-person="${CSS.escape(name)}"]`);
    if (nrow && col >= 0) { const box = nrow.querySelectorAll('input')[col]; if (box) box.focus(); }
    return;
  }
  p.birth_date = birth; p.aliases = aliases;
  if (status) { put(status, withIcon('check', 'Saved')); status.className = 'save-state small ok'; setTimeout(() => { if (status.textContent.trim() === 'Saved') status.textContent = ''; }, 2500); }
}
function confirmMerge(from, into, v, extra) {
  modal(`Merge ${from} into ${into}?`,
    h('div', {}, h('p', {}, `Their photos, faces and details come together under ${into}. "${from}" is kept as a nickname, so you can still search for it.`),
      h('p', { class: 'small muted' }, 'Different people? Cancel, and give one of them another name.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Merging…', () => guard(() => api('/api/people/merge', { from, into })));
      if (!r) return;
      close(); S.tagsCache = null; PEOPLE_KEEP.add(r.name.toLowerCase());
      toast(`Merged. ${from} is now part of ${r.name}.`);
      await viewPeople(v);
      const row = v.querySelector(`tr[data-person="${CSS.escape(r.name)}"]`);
      if (row) { row.scrollIntoView({ block: 'center', behavior: 'smooth' }); row.classList.add('just-added'); }
    } }, `Merge into ${into}`)], 'click-only');
}
function mergePersonDialog(p, everyone, v) {
  const others = everyone.filter((x) => x.name !== p.name);
  if (!others.length) return toast('There is nobody else in the list yet.');
  const sel = h('select', { 'aria-label': 'Merge into' }, others.map((x) => h('option', { value: x.name }, `${x.name} (${plural(x.n, 'photo')})`)));
  modal(`Merge ${p.name} into…`, h('div', {}, h('label', {}, `${p.name} is the same person as`), sel,
    h('p', { class: 'small muted' }, 'You\'ll see what happens before anything changes.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: () => { close(); confirmMerge(p.name, sel.value, v); } }, 'Next')]);
}
function deletePersonDialog(p, v) {
  modal(`Delete ${p.name}?`,
    h('div', {}, h('p', {}, `The name comes off ${plural(p.n, 'photo')} and their faces. The photos stay, and you can name the faces again.`)),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Deleting…', () => guard(() => api('/api/people/delete', { name: p.name })));
      if (!r) return;
      close(); S.tagsCache = null;
      toast(`Deleted ${r.name}. The name came off ${plural(r.photos, 'photo')}.`);
      refreshPeople(v);
    } }, `Delete ${p.name}`)]);
}
async function tidyPeople(v) {
  const r = await api('/api/people/check').catch(() => null);
  if (!r || !r.suggestions.length) return null;
  const splits = r.suggestions.filter((x) => x.kind === 'split');
  const card = (x) => {
    const el = h('div', { class: 'tidy-item' });
    const done = (msg) => { toast(msg); S.tagsCache = null; refreshPeople(v); };
    if (x.kind === 'split') {
      put(el, h('div', {}, h('b', {}, `"${x.name}"`), ` is ${x.parts.length} people in one name (${plural(x.photos, 'photo')}).`),
        h('div', { class: 'row' },
          h('button', { class: 'primary', onclick: async (e) => {
            const out = await busy(e.currentTarget, 'Splitting…', () => guard(() => api('/api/people/split', { name: x.name })));
            if (out) done(`Split into ${out.names.join(', ')}. Each name is now on ${plural(out.photos, 'photo')}.`);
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
    h('p', { class: 'small muted' }, 'These may be two people in one name, or one person twice.'),
    splits.length > 1 ? h('div', { class: 'row' }, h('button', { onclick: async (e) => {
      let n = 0;
      await busy(e.currentTarget, 'Splitting…', async () => { for (const x of splits) { if (await guard(() => api('/api/people/split', { name: x.name }))) n++; } });
      toast(`Split ${plural(n, 'combined name')} into separate people.`); S.tagsCache = null; refreshPeople(v);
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
    field('relation', 'How they fit in', 'Such as Sam\'s sister, family friend, Grandma on Dad\'s side'),
    field('known_from', 'Known from', 'Such as church, college roommate, the lake cabin'),
    field('location', 'Lives in', 'Such as Seattle, Washington'),
    field('work_school', 'Work or school', 'Such as Boeing; Lakeside High 2010'),
    field('description', 'About them', 'Anything worth remembering', true),
    h('label', {}, 'Family and friends'),
    h('p', { class: 'small muted' }, 'They show on the People map.'),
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
// Everybody in the group they belong to (circles.py): homes of a family stand like a family tree, each generation in a
// row with lines from parents to their children, and circles of friends have a card of their own. Point at somebody and
// the ones who belong with them stay bright, each with what they are to that person. A click opens their details.
const joinNames = (names) => names.length < 2 ? names.join('') : `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]}`;
function coupleName(names) {  // "Sam and Alex Sample" when they share a last name
  const parts = names.map((n) => n.trim().split(/\s+/));
  const last = parts[0] && parts[0][parts[0].length - 1];
  return names.length > 1 && parts.every((p) => p.length > 1 && p[p.length - 1] === last) ? `${joinNames(parts.map((p) => p.slice(0, -1).join(' ')))} ${last}` : joinNames(names);
}
const titleNames = (names) => names.length > 4 ? `${names.slice(0, 3).join(', ')} and ${names.length - 3} others` : joinNames(names);
const LINK_BACK = { parent: 'child', child: 'parent', grandparent: 'grandchild', grandchild: 'grandparent', 'aunt/uncle': 'niece/nephew', 'niece/nephew': 'aunt/uncle' };

async function viewPeopleMap(v, sub) {
  const find = h('input', { type: 'search', placeholder: 'Find someone', 'aria-label': 'Find someone on the map' });
  const holder = h('div', { class: 'people-map' });
  const r = await guard(() => api('/api/people/graph'));
  if (!r) return;
  let lit = () => {};
  const draw = () => {
    const key = (n) => n.trim().toLowerCase();
    const node = new Map(r.nodes.map((n) => [key(n.name), n]));
    if (!r.groups.length) {
      put(holder, h('div', { class: 'empty' }, 'Nobody has a name yet. Name a face on the People page, and they show up here.'));
      return;
    }
    // what everybody is to one person: the relationship somebody entered, else the photos they share
    const ties = new Map();
    const tie = (a, b, text, kind) => { if (!ties.has(a)) ties.set(a, new Map()); if (kind || !ties.get(a).has(b)) ties.get(a).set(b, { text, kind }); };
    r.together.forEach((t) => { const a = key(t.a), b = key(t.b), s = `${t.photos.toLocaleString()} together`; tie(a, b, s); tie(b, a, s); });
    r.links.forEach((l) => { const a = key(l.a), b = key(l.b), k = LINK_BACK[l.kind] || l.kind; tie(b, a, KIND_WORDS[l.kind] || l.kind, l.kind); tie(a, b, KIND_WORDS[k] || k, k); });

    // more photos, a bigger picture; by the square root, so somebody in 50 photos can still be seen beside one in 5,000
    const most = r.nodes.reduce((m, n) => Math.max(m, n.photos || 0), 1);
    const faceSize = (n) => Math.round(46 + 66 * Math.sqrt((n.photos || 0) / most));
    const people = new Map();
    const person = (name) => {
      const n = node.get(key(name)) || { name, photos: 0 };
      const count = n.photos ? h('button', { class: 'link', title: `Show ${n.name}'s photos`, onclick: () => { resetFilterOnly(); S.q = ''; S.f.person = n.name; S.view = 'photos'; S.sub = null; showLibrary(); } }, plural(n.photos, 'photo')) : h('span', {}, 'No photos yet');
      const said = h('span', { class: 'kin-said' });
      const size = { width: `${faceSize(n)}px`, height: `${faceSize(n)}px` };
      const el = h('div', { class: 'kin', 'data-who': n.name, style: { width: `${Math.max(94, faceSize(n) + 8)}px` } },
        h('button', { class: 'kin-open', title: [n.relation, n.location, n.work_school].filter(Boolean).join('\n') || null, onclick: () => personDetailsDialog(n.name, () => keepScroll(renderView)) },
          n.face_id ? h('img', { src: `/face/${n.face_id}`, alt: '', loading: 'lazy', style: size }) : h('span', { class: 'kin-none', style: size, 'aria-hidden': 'true' }, n.name.slice(0, 1).toUpperCase()),
          h('span', { class: 'kin-name' }, n.name)),
        h('div', { class: 'kin-line' }, count, said));
      people.set(key(name), { el, said, name: n.name });
      return el;
    };
    const cards = [];
    const card = (g) => {
      const heads = new Set(g.heads), kids = g.people.filter((p) => !heads.has(p));
      const from = g.people.map((p) => (node.get(key(p)) || {}).known_from).map((x) => (x || '').trim());
      const known = from[0] && from.every((x) => key(x) === key(from[0])) ? from[0][0].toUpperCase() + from[0].slice(1) : '';
      const title = g.kind === 'family' ? coupleName(g.heads.length ? g.heads : g.people)
        : g.kind === 'relatives' ? (g.near ? `More of ${g.near}'s family` : 'More family')
          : g.kind === 'around' ? (g.near ? `Often with ${g.near}` : 'More people') : known || titleNames(g.people);
      const note = !g.tie || ['parent', 'child', 'sibling'].includes(g.tie.kind) ? ''  // the lines say it
        : g.tie.kind ? `${g.tie.a} is ${g.tie.b}'s ${KIND_WORDS[g.tie.kind] || g.tie.kind}` : `Often with ${g.tie.b}`;
      const el = h('section', { class: `kin-card ${g.kind}${g.people.length > 15 ? ' many' : ''}`, 'aria-label': title },
        h('h3', {}, title), note ? h('p', { class: 'small muted' }, note) : null,
        g.heads.length ? h('div', { class: 'kin-heads' + (g.heads.length > 1 ? ' couple' : '') }, g.heads.map(person)) : null,
        kids.length ? h('div', { class: 'kin-kids' + (g.heads.length ? ' under' : '') }, kids.map(person)) : null);
      cards.push({ g, el });
      return el;
    };

    const trees = [];
    const family = new Map();
    r.groups.filter((g) => g.tree != null).forEach((g) => { if (!family.has(g.tree)) family.set(g.tree, []); family.get(g.tree).push(g); });
    for (const gs of family.values()) {
      const rows = new Map();
      gs.forEach((g) => { const k = g.kind === 'family' ? g.up : 'more'; if (!rows.has(k)) rows.set(k, []); rows.get(k).push(g); });
      const svg = document.createElementNS('http://www.w3.org/2000/svg', 'svg');
      svg.setAttribute('class', 'kin-lines'); svg.setAttribute('aria-hidden', 'true');
      const el = h('div', { class: 'kin-tree' }, svg, [...rows.values()].map((row) => h('div', { class: 'kin-row' }, row.map(card))));
      trees.push({ el, svg });
    }
    const rest = r.groups.filter((g) => g.tree == null);
    put(holder, trees.length ? h('h3', { class: 'kin-part' }, 'Family') : null, trees.map((t) => t.el),
      rest.length ? h('h3', { class: 'kin-part' }, trees.length ? 'Friends and others' : 'Often in the same photos') : null,
      rest.length ? h('div', { class: 'kin-rest' }, rest.map(card)) : null);

    // the lines of the tree, from the parents' card to each child who has a home of their own
    const home = new Map();
    cards.forEach((c) => c.g.people.forEach((p) => home.set(key(p), c)));
    const drop = new Map();
    r.links.forEach((l) => {
      const up = l.kind === 'parent' ? l.a : l.kind === 'child' ? l.b : null;
      if (!up) return;
      const child = key(up === l.a ? l.b : l.a), a = home.get(key(up)), b = home.get(child);
      if (a && b && a !== b && a.g.kind === 'family' && b.g.kind === 'family') drop.set(`${cards.indexOf(a)} ${child}`, { a, b, child });
    });
    const hasParents = new Set([...drop.values()].map((d) => d.child));
    const beside = r.links.filter((l) => l.kind === 'sibling').map((l) => ({ x: key(l.a), y: key(l.b) }))
      .filter(({ x, y }) => { const a = home.get(x), b = home.get(y); return a && b && a !== b && a.g.kind === 'family' && b.g.kind === 'family' && !(hasParents.has(x) && hasParents.has(y)); });
    const lines = () => trees.forEach(({ el, svg }) => {
      const o = el.getBoundingClientRect();
      if (!o.width) return;
      const at = (x) => { const q = x.getBoundingClientRect(); return { x: q.left + q.width / 2 - o.left, top: q.top - o.top, bottom: q.bottom - o.top }; };
      const paths = [];
      const path = (d, who) => { const p = document.createElementNS(svg.namespaceURI, 'path'); p.setAttribute('d', d); p._who = who; paths.push(p); };
      const lanes = new Map();
      for (const { a, b, child } of drop.values()) {
        if (!el.contains(a.el)) continue;
        if (!lanes.has(a)) lanes.set(a, lanes.size % 4);
        const p = at(a.el), c = at(b.el), x = at(people.get(child).el).x, turn = c.top - 12 - lanes.get(a) * 6;
        path(`M${p.x} ${p.bottom}V${turn}H${x}V${c.top}`, [child, ...a.g.heads.map(key)]);
      }
      for (const { x, y } of beside) {
        const a = home.get(x), b = home.get(y);
        if (!el.contains(a.el)) continue;
        const p = at(a.el), q = at(b.el), turn = Math.min(p.top, q.top) - 14;
        path(`M${at(people.get(x).el).x} ${p.top}V${turn}H${at(people.get(y).el).x}V${q.top}`, [x, y]);
      }
      svg.replaceChildren(...paths);
    });
    lines();
    const watch = new ResizeObserver(() => { if (holder.isConnected) lines(); else watch.disconnect(); });
    trees.forEach((t) => watch.observe(t.el));

    lit = (who, found) => {  // `who` in the middle, or everybody the search found
      const near = who ? ties.get(who) || new Map() : null;
      holder.classList.toggle('looking', !!(who || found));
      for (const [k, p] of people) {
        const t = near && near.get(k);
        p.el.classList.toggle('on', found ? found.has(k) : k === who || !!t);
        p.said.textContent = t ? (t.kind === 'partner' ? 'partner' : t.text) : '';
      }
      trees.forEach((t) => t.svg.querySelectorAll('path').forEach((p) => p.classList.toggle('on', !!who && p._who.includes(who))));
    };
    for (const [k, p] of people) {
      p.el.addEventListener('pointerenter', (e) => { if (e.pointerType === 'mouse') lit(k); });
      p.el.addEventListener('pointerleave', () => search());
      p.el.addEventListener('focusin', (e) => { if (e.target.matches(':focus-visible')) lit(k); });
      p.el.addEventListener('focusout', () => search());
    }
    const search = () => {
      const q = key(find.value);
      const found = q ? new Set([...people.keys()].filter((k) => k.split(/\s+/).some((w) => w.startsWith(q)) || k.startsWith(q))) : null;
      lit(null, found);
      return found && found.size ? people.get([...found][0]).el : null;
    };
    find.oninput = () => { const el = search(); if (el) el.scrollIntoView({ block: 'center' }); };
    search();
  };
  put(v, h('main', { class: 'content' }, sub,
    h('h2', {}, 'People map ', infoTip('Partners, parents and children you add in someone\'s Details always stay close together. Everyone else is grouped by the photos they share. A bigger picture means more photos.')),
    h('div', { class: 'row kin-bar' }, find),
    holder));
  draw();
}

// ---------------------------------------------------------------- the People page
// People with only a few photos are left out of the Everyone list, so it stays short in a big library. They're
// never lost: the page says how many are hidden, with a button to show them, and search and every name box still
// know them. Always listed: anyone the family described (relation, birth date, nicknames) or just added or
// renamed, anyone with guesses to check, and everyone while the whole list is short.
const SHORT_PEOPLE_LIST = 20;
// A fixed number, not a share of the library: nobody should drop off the list because more photos came in.
const FEW_PHOTOS = 10;
const FEW_CHOICES = [5, 10, 20, 50];
const PEOPLE_KEEP = new Set();
function fewPhotos(r) {
  const pick = PREF.get('peopleMin', 'auto');
  return pick === 'auto' ? (r.people.length > SHORT_PEOPLE_LIST ? FEW_PHOTOS : 0) : +pick || 0;
}
function fewHidden(r) {
  const min = fewPhotos(r);
  return r.people.filter((p) => p.n < min && !p.relation && !p.birth_date && !p.aliases
    && !(p.faces && p.faces.suggested) && !PEOPLE_KEEP.has(p.name.toLowerCase()));
}
async function viewPeople(v) {
  const sub = subTabs([['', 'People'], ['pets', 'Pets'], ['map', 'People map'], ['places', 'Places']], S.sub || '', (k) => { S.sub = k || null; renderView(); });
  if (S.sub === 'places') return viewPlaces(v, sub);
  if (S.sub === 'map') return viewPeopleMap(v, sub);
  if (S.sub === 'pets') return window.viewPets(v, sub);
  const r = await guard(() => api('/api/people'));
  if (!r) return;
  setPeopleList(r.people.map((p) => p.name));
  const org = organizeOn();
  const st = await api('/api/faces/status').catch(() => null);
  const panel = facePanel(v, st);
  const groups = await api(`/api/faces/groups?limit=${GROUPS_AT_ONCE}`).catch(() => ({ total: 0, groups: [] }));
  if (S.view !== 'people' || S.sub || !v.isConnected) return;
  const sm = st ? st.summary : {};
  const rows = r.people.map((p) => {
    const bd = h('input', { type: 'text', value: p.birth_date || '', placeholder: 'July 4 1950', 'aria-label': `Birth date of ${p.name}`, disabled: !org, style: { width: '120px' } });
    const al = h('input', { type: 'text', value: p.aliases || '', placeholder: 'Nana, Grandma Jo', disabled: !org });
    const rn = h('input', { type: 'text', value: p.name, disabled: !org, 'aria-label': `Name of ${p.name}` });
    const f = p.faces;
    const fields = { rn, bd, al };
    const tr = h('tr', { 'data-person': p.name },
      h('td', { class: 'avatar' }, f && f.face_id ? h('img', { src: `/face/${f.face_id}`, alt: '' }) : h('span', { class: 'noface' }, p.name.slice(0, 1).toUpperCase())),
      h('td', {}, rn, p.relation ? h('div', { class: 'small muted' }, p.relation) : null),
      h('td', {}, h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = ''; S.f.person = p.name; S.view = 'photos'; window.scrollTo(0, 0); showLibrary(); } }, plural(p.n, 'photo'))),
      h('td', {}, f ? h('button', { class: f.suggested ? '' : 'link', title: `See, check and move ${p.name}'s faces`, onclick: () => personDialog(p, v) },
        f.suggested ? `Check ${plural(f.suggested, 'guess', 'guesses')}` : plural(f.confirmed + f.auto, 'face')) : h('span', { class: 'muted small' }, '—')),
      h('td', {}, bd), h('td', {}, al),
      h('td', { class: 'row-actions' },
        h('span', { class: 'save-state small muted', 'aria-live': 'polite' }),
        typeof window.openGrowing === 'function' ? h('button', { title: `${p.name} at every age, oldest photos first`, onclick: () => window.openGrowing(p.name) }, 'Growing up') : null,
        h('button', { title: `Relationships, where you know ${p.name} from, where they live…`, onclick: () => personDetailsDialog(p.name, () => refreshPeople(v)) }, 'Details'),
        org ? [
          h('button', { title: `Combine ${p.name} with someone else`, onclick: () => mergePersonDialog(p, r.people, v) }, 'Merge…'),
          h('button', { class: 'link bad', title: `Take ${p.name} off every photo`, onclick: () => deletePersonDialog(p, v) }, 'Delete'),
        ] : null));
    for (const box of [rn, bd, al]) {
      box.addEventListener('change', () => savePerson(tr, p, fields, v));
      box.addEventListener('keydown', (e) => {
        if (e.key !== 'Enter') return;
        e.preventDefault();
        const again = tr.dataset.unsaved;  // didn't save before, and the box may not have changed since
        box.blur();
        if (again && tr.dataset.unsaved) savePerson(tr, p, fields, v);
      });
    }
    return tr;
  });
  const few = fewHidden(r);
  const fewNames = new Set(few.map((p) => p.name));
  const fewRows = rows.filter((tr) => fewNames.has(tr.dataset.person));
  const fewBtn = h('button', { onclick: () => { PEOPLE_UI.everyone = !PEOPLE_UI.everyone; drawFew(); } });
  const fewNote = h('span', { class: 'muted', 'aria-live': 'polite' });
  const drawFew = () => {
    const all = PEOPLE_UI.everyone;
    fewRows.forEach((tr) => { tr.hidden = !all; });
    fewNote.textContent = all ? '' : `${plural(few.length, 'person', 'people')} not listed`;
    fewBtn.textContent = all ? 'Show fewer' : 'Show everyone';
  };
  if (few.length) drawFew();
  const fewPick = h('select', { 'aria-label': 'Who to list' },
    h('option', { value: 'auto' }, r.people.length > SHORT_PEOPLE_LIST ? `Automatic (${FEW_PHOTOS} or more photos)` : 'Automatic (everyone)'),
    FEW_CHOICES.map((n) => h('option', { value: n }, `${n} or more photos`)), h('option', { value: 0 }, 'Everyone'));
  fewPick.value = String(PREF.get('peopleMin', 'auto'));
  fewPick.addEventListener('change', () => {
    PREF.set('peopleMin', fewPick.value === 'auto' ? 'auto' : +fewPick.value);
    PEOPLE_UI.everyone = false;
    refreshPeople(v);
  });
  const newName = h('input', { type: 'text', placeholder: 'Name', 'aria-label': 'Name of the person to add' });
  const newBd = h('input', { type: 'text', placeholder: 'Birth date, like July 4 1950', 'aria-label': 'Birth date of the person to add' });
  const addPerson = async () => {
    const name = newName.value.trim();
    if (!name) { toast('Type a name first.'); newName.focus(); return; }
    // already here but hidden: show the list whole, so "already in the list below" is true
    if (few.some((p) => p.name.toLowerCase() === name.toLowerCase())) { PEOPLE_UI.everyone = true; drawFew(); }
    const res = await busy(addBtn, 'Adding…', () => guard(() => api('/api/people', { name, birth_date: newBd.value.trim(), add: true })));
    if (!res) return;
    S.tagsCache = null;
    (res.added || res.names || []).concat(res.name || []).forEach((n) => PEOPLE_KEEP.add(n.toLowerCase()));
    await viewPeople(v);
    if (res.split) toast(res.added.length ? `"${name}" is ${res.names.length} people, so they were added separately: ${res.names.join(', ')}.` : `${res.names.join(' and ')} are already in the list.`);
    else toast(`Added ${res.name}. Name their faces above, or select photos and press Add tag.`);
    const rowsNew = [...v.querySelectorAll('tr[data-person]')].filter((x) => (res.added || []).includes(x.dataset.person));
    if (rowsNew[0]) rowsNew[0].scrollIntoView({ block: 'center', behavior: 'smooth' });
    rowsNew.forEach((row) => row.classList.add('just-added'));
  };
  const addBtn = h('button', { class: 'primary', onclick: addPerson }, 'Add');
  [newName, newBd].forEach((el) => el.addEventListener('keydown', (e) => { if (e.key === 'Enter') addPerson(); }));
  // as many groups as were shown before the page redrew ("Show more groups" isn't undone by a change)
  while (groups.groups.length < Math.min(PEOPLE_UI.shown, groups.total)) {
    const g2 = await api(`/api/faces/groups?limit=${Math.min(40, PEOPLE_UI.shown - groups.groups.length)}&offset=${groups.groups.length}`).catch(() => null);
    if (!g2 || !g2.groups.length) break;
    groups.groups.push(...g2.groups);
  }
  if (S.view !== 'people' || S.sub || !v.isConnected) return;
  let shown = groups.groups.length;
  PEOPLE_UI.shown = shown;
  const groupBox = h('div', { class: 'facegroups' }, groups.groups.map((g) => groupCard(g, v)));
  const more = groups.total > shown ? h('button', { onclick: async () => {
    const g2 = await guard(() => api(`/api/faces/groups?limit=${GROUPS_AT_ONCE}&offset=${shown}`));
    if (!g2) return;
    g2.groups.forEach((g) => groupBox.append(groupCard(g, v)));
    shown += g2.groups.length;
    PEOPLE_UI.shown = shown;
    if (shown >= g2.total) more.remove();
  } }, 'Show more groups') : null;
  put(v, h('main', { class: 'content' },
    sub,
    h('h2', {}, 'People'),
    org || r.people.length ? window.shareButtons() : null,
    !org ? h('p', { class: 'warn' }, 'Open your photo library to name faces and edit people.') : null,
    panel,
    groups.total ? [
      h('h2', {}, `Who are they? (${plural(groups.total, 'group')}) `,
        infoTip('A few wrong faces are fine. One person can have several groups, such as baby and grown-up. Give them all the same name.')),
      h('p', { class: 'muted small' }, 'One name covers the whole group. Click a face that\'s someone else to leave it out.'),
      groupBox, more] : null,
    org ? await tidyPeople(v) : null,
    h('h2', {}, 'Everyone ', infoTip('Is a name on the wrong face? Click the number of faces, select the wrong ones and move them to the right person.')),
    r.people.length ? h('div', { class: 'row small people-few', style: { marginBottom: '10px' } },
      h('label', {}, 'Who to list ', fewPick),
      infoTip('Nothing is deleted, and search still finds everyone. Anyone with a birth date, a nickname, details or faces to check is always listed.'),
      few.length ? [fewNote, fewBtn] : null) : null,
    h('div', { class: 'panel people-list' }, r.people.length ? h('table', { class: 'list' },
      h('tr', {}, ['', 'Name', 'Photos', 'Faces', 'Birth date', 'Nicknames', ''].map((x) => h('th', {}, x))), rows)
      : h('div', { class: 'muted' }, 'Nobody has a name yet. Look for faces above, or select some photos and press Add tag.')),
    org ? h('div', { class: 'panel row add-person' }, h('b', {}, 'Add a person'), newName, newBd, addBtn) : null,
    sm.unsorted ? pileSection(v, `Faces without a name (${sm.unsorted.toLocaleString()})`,
      'Select some faces and type a name. ×3 means three faces look alike: click it to see them. A small tag on a face means the photo has a name, but this face doesn\'t yet.',
      { key: 'unsorted', mode: 'pile', tip: h('div', { class: 'face-tip' },
        h('b', {}, 'Name the groups above first. '),
        'Then check again, and the app takes out the faces it now recognizes.',
        h('div', { class: 'row', style: { marginTop: '6px' } }, h('button', { class: 'primary', onclick: (e) => rematchNow(e.currentTarget, v) }, 'Check the other faces again'))),
      sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted'))) || { faces: [] }).faces, onChange: () => refreshPeople(v) }) : null,
    sm.background ? pileSection(v, `In the background (${sm.background.toLocaleString()})`,
      'These faces are small or near the edge of the photo. Is one of them family? Select it and type a name.',
      { key: 'background', mode: 'pile', sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted?background=1'))) || { faces: [] }).faces, onChange: () => refreshPeople(v) }) : null,
    sm.unknown ? pileSection(v, `Don't know yet (${sm.unknown.toLocaleString()})`,
      'You set these faces aside. Anyone in the family who knows them can name them here.',
      { key: 'unknown', mode: 'unknown', sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted?unknown=1'))) || { faces: [] }).faces, onChange: () => refreshPeople(v) }) : null,
    sm.strangers ? pileSection(v, `Strangers (${sm.strangers.toLocaleString()})`,
      'Nobody needs to name these faces. Is one of them somebody you know? Select it and type a name.',
      { key: 'strangers', mode: 'strangers', sorts: ['alike', 'old', 'new'], load: async () => ((await guard(() => api('/api/faces/unsorted?strangers=1'))) || { faces: [] }).faces, onChange: () => refreshPeople(v) }) : null));
}

// ---------------------------------------------------------------- faces in the photo viewer
// The viewer lists the faces found in the photo with who they are. Point at one to outline it on the photo; type a
// name to name it, answer Yes or No to a guess, "Not them" to take a name off, "Someone else" to change it. A recognized face has
// its name on the photo already, so it isn't asked about.
// People in the background without a name are folded away below the others, and so are strangers.
let bgFacesOpen = null;  // the photo whose folded faces were opened: still open when the panel redraws
let strangersOpen = null;
const faceDrafts = new Map();  // names typed on a face that couldn't be saved: still there when the panel redraws
// The name box somebody is in while the panel is filled again, and what they typed so far. The old box must not save
// that half name when it goes, so it is switched off.
function faceTyping(info) {
  const box = document.activeElement;
  if (!box || !info.contains(box) || !box.matches('.vface input') || box.disabled) return null;
  const id = box.closest('.vface').dataset.face;
  const at = { face: Number(id) || id, text: box.value, from: box.selectionStart, to: box.selectionEnd };
  box.disabled = true;
  return at;
}
function faceTypingOn(info, at) {
  const box = info.querySelector(`.vface[data-face="${at.face}"] input`);
  if (!box || box.disabled) return;
  box.value = at.text;
  box.focus({ preventScroll: true });
  box.setSelectionRange(at.from, at.to);
}
// Where the picture itself is on the stage, in pixels (it is centered in its box, and may be zoomed)
function photoSpot(stage, media, d) {
  const sr = stage.getBoundingClientRect(), mr = media.getBoundingClientRect();
  const nw = media.naturalWidth || d.width || 1, nh = media.naturalHeight || d.height || 1;
  const k = Math.min(mr.width / nw, mr.height / nh), w = nw * k, hh = nh * k;
  return { x: mr.left - sr.left + (mr.width - w) / 2, y: mr.top - sr.top + (mr.height - hh) / 2, w, h: hh };
}
// "Find face": somebody is tagged on the photo, but the app found no face for them. It looks again more closely and asks about
// what it finds; a box drawn on the photo always works too.
async function findFace(it, name, stage, media, d, redraw, btn) {
  if (media.style.transform) return toast('You just turned this photo. Open it again, then press Find face.');
  const first = name.split(' ')[0];
  if (stage._findDone) stage._findDone();
  const r = await busy(btn, 'Looking…', () => guard(() => api(`/api/faces/look?photo=${it.id}&name=${encodeURIComponent(name)}`)));
  if (!r || !stage.isConnected) return;
  if (stage._findDone) stage._findDone();
  let boxes = r.likely ? r.boxes.slice(0, 1) : r.boxes, picked = boxes.length === 1 ? boxes[0] : null, drawn = false, drag = null;
  const layer = h('div', { class: 'face-pick' }), bar = h('div', { class: 'face-ask', role: 'group', 'aria-label': `Find ${name}'s face` });
  const viewer = stage.closest('.viewer');
  let over = false;
  const done = () => {
    if (over) return;
    over = true;
    layer.remove(); bar.remove();
    if (!viewer.querySelector('.face-pick')) viewer.classList.remove('picking');
    removeEventListener('keydown', keys, true);
    stage._findDone = null;
  };
  const save = () => {
    const box = picked;
    if (!box) return;
    done();
    saveInTurn(`Adding ${name}'s face`, async () => {
      const a = await saveFaces('/api/faces/add', { photo_id: it.id, name, box });
      const said = `Added ${a.name}'s face to this photo.`;
      if (!a.added) toast(said);
      else toastAction(said, 'Undo', () => saveInTurn(`Taking ${name}'s face off again`, () => saveFaces('/api/faces/remove', { face_id: a.face_id }), redraw));
    }, redraw);
  };
  const draw = () => {
    const at = (b) => ({ left: `${b.x * 100}%`, top: `${b.y * 100}%`, width: `${b.w * 100}%`, height: `${b.h * 100}%` });
    put(layer, boxes.map((b, i) => h('button', { class: 'face-maybe' + (b === picked ? ' on' : ''), style: at(b), 'aria-label': `Face ${i + 1}`, onclick: () => { picked = b; if (boxes.length > 1) save(); } })),
      drawn && picked ? h('div', { class: 'face-maybe on', style: at(picked) }) : null);
    const cancel = h('button', { onclick: done }, 'Cancel');
    if (drawn && picked) put(bar, h('span', {}, `Is this ${first}'s face?`), h('button', { class: 'primary', onclick: save }, 'Save'), cancel, h('span', { class: 'small' }, 'Or draw the box again.'));
    else if (picked) put(bar, h('span', {}, `Is this ${name}?`), h('button', { class: 'primary', onclick: save }, 'Yes'), h('button', { onclick: () => {
      const no = picked;
      picked = null;
      boxes = r.boxes.filter((b) => b !== no);
      draw();
    } }, 'No'), cancel);
    else if (boxes.length) put(bar, h('span', {}, `Click ${first}'s face, or draw a box around it.`), cancel);
    else put(bar, h('span', {}, r.boxes.length ? `Then draw a box around ${first}'s face.` : `The app can't find it. Draw a box around ${first}'s face.`), cancel);
    if (!drag) (bar.querySelector('.primary') || cancel).focus({ preventScroll: true });
  };
  const keys = (e) => {
    if (!stage.isConnected) return done();
    if (e.target.closest && e.target.closest('input, textarea, .modal')) return;
    if (e.key === 'Escape') done(); else if (e.key === 'Enter' && picked && !(e.target.closest && e.target.closest('button'))) save(); else return;
    e.preventDefault(); e.stopImmediatePropagation();
  };
  const point = (e) => { const b = layer.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - b.left) / b.width)), Math.min(1, Math.max(0, (e.clientY - b.top) / b.height))]; };
  layer.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    e.preventDefault();
    drag = { from: point(e), x: e.clientX, y: e.clientY, on: false };
  });
  const move = (e) => {
    if (!drag) return;
    if (!drag.on && Math.hypot(e.clientX - drag.x, e.clientY - drag.y) < 6) return;  // a click on a face, not a box
    if (!drag.on) { drag.on = true; layer.setPointerCapture(e.pointerId); }
    const [ax, ay] = drag.from, [bx, by] = point(e);
    boxes = []; drawn = true;
    picked = { x: Math.min(ax, bx), y: Math.min(ay, by), w: Math.abs(ax - bx), h: Math.abs(ay - by) };
    draw();
  };
  layer.addEventListener('pointermove', move);
  layer.addEventListener('pointerup', () => { const drew = drag && drag.on; drag = null; if (drew) draw(); });
  layer.addEventListener('pointercancel', () => { drag = null; });
  layer.addEventListener('touchstart', (e) => e.stopPropagation(), { passive: true });  // not a swipe to the next photo
  layer.addEventListener('dblclick', (e) => e.stopPropagation());
  // stays on the picture while the window changes size or the wheel zooms in on a small face
  const follow = () => {
    if (!layer.isConnected || media.style.transform) return done();  // another photo, or this one is being turned
    const p = photoSpot(stage, media, d), key = `${p.x}|${p.y}|${p.w}|${p.h}`;
    if (key !== layer.dataset.at) { layer.dataset.at = key; Object.assign(layer.style, { left: `${p.x}px`, top: `${p.y}px`, width: `${p.w}px`, height: `${p.h}px` }); }
    requestAnimationFrame(follow);
  };
  stage._findDone = done;
  addEventListener('keydown', keys, true);
  viewer.classList.add('picking');
  draw();
  stage.append(layer, bar);
  follow();
}
// Point at a face or a pet in the list, and it is outlined on the photo
function photoOutline(media, d) {
  const stage = media.closest('.stage');
  const box = h('div', { class: 'face-box' });
  return (f, on) => {
    if (!stage) return;
    if (!on) { box.remove(); return; }
    const p = photoSpot(stage, media, d);
    Object.assign(box.style, { left: `${p.x + f.x * p.w}px`, top: `${p.y + f.y * p.h}px`, width: `${f.w * p.w}px`, height: `${f.h * p.h}px` });
    if (!box.isConnected && !media.classList.contains('turned') && !media.style.transform) stage.append(box);
  };
}
function viewerFaces(it, d, info, media, typing = null) {
  const list = d.faces || [], missing = organizeOn() ? d.without_face || [] : [], stage = media.closest('.stage');
  if (!list.length && !missing.length) return;
  ensurePeopleList();
  const org = organizeOn();
  const showBox = photoOutline(media, d);
  // only this photo: if they've moved on to the next one, a name half typed there stays
  const typingFace = () => { const a = document.activeElement; return !!a && a.matches('.vface input') && !a.disabled && !!a.value.trim(); };  // saving that name draws it again
  const redraw = { key: `viewer:${it.id}`, run: () => { S.tagsCache = null; peopleNamesAt = 0; return $('.viewer') && !typingFace() && (vItems()[viewerIdx] || {}).id === it.id ? renderViewer() : null; } };
  const row = (f, asked) => {
    const named = f.person && f.person_source !== 'suggested', guess = f.person && !named;
    const input = h('input', { type: 'text', list: 'peoplelist', placeholder: f.person ? 'Who is it then?' : 'Who is this?', 'aria-label': 'Name for this face', disabled: !org, value: faceDrafts.get(f.id) || '' });
    const save = async () => {
      const n = input.value.trim();
      if (!n || input.disabled) return;
      faceDrafts.delete(f.id);
      input.disabled = true;  // Enter and leaving the box both save: only once
      await saveInTurn(`Naming a face ${n}`, async () => {
        try {
          const r = await saveFaces('/api/faces/name', { face_ids: [f.id], name: n });
          faceDrafts.delete(f.id);
          toast(f.person && named ? `Moved from ${f.person} to ${r.name}. The name on the photo changed too.` : `Named ${r.name}.`);
        } catch (e) { input.disabled = false; faceDrafts.set(f.id, n); throw e; }
      }, redraw);
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save(); } });
    input.addEventListener('change', save);
    // a face with a name, or a guess at one, shows that alone: the box to type another name opens when asked for
    const asks = !f.person || asked || faceDrafts.has(f.id);
    const rename = () => { const next = row(f, true); el.replaceWith(next); next.querySelector('input').focus(); };
    const not = (label) => h('button', { class: guess ? '' : 'link', title: `This isn't ${f.person}: take the name off this face and the photo`, onclick: (e) => spinning(e.currentTarget, () => saveInTurn(`Taking ${f.person} off a face`, async () => {
      await saveFaces('/api/faces/not', { face_ids: [f.id], name: f.person });
      toast(guess ? `Noted: that isn't ${f.person}.` : `Took ${f.person} off this face.`);
      swap({ person: null, person_source: null, match: null });
    }, redraw)) }, label);
    const aside = (undo) => async () => {
      if (undo) { await saveFaces('/api/faces/stranger', { face_ids: [f.id], undo: true }); toast('Back with the faces without a name.'); } else sayDone(await setStrangers([f.id], redraw));
      faceDrafts.delete(f.id);
      input.disabled = true;  // a name half typed there isn't saved when the row goes
      el.remove();
    };
    const strangerBtn = () => h('button', { class: 'link vface-stranger', title: STRANGER_TIP, onclick: (e) => spinning(e.currentTarget, () => saveInTurn('Setting a stranger aside', aside(false), redraw)) }, 'Stranger');
    // no face at all: it leaves the list and takes a name it gave the photo along
    const notFace = () => h('button', { class: 'link vface-notface', title: 'The app took something else for a face, such as a hand or a pattern. It goes from this list, and its name goes from the photo.', onclick: (e) => spinning(e.currentTarget, () => saveInTurn('Removing what isn\'t a face', async () => {
      await saveFaces('/api/faces/ignore', { face_ids: [f.id] });
      faceDrafts.delete(f.id);
      input.disabled = true;
      showBox(f, false);
      el.remove();
      toastAction('Removed. That wasn\'t a face.', 'Undo', () => saveInTurn('Bringing back a face', async () => {
        await saveFaces('/api/faces/ignore', { face_ids: [f.id], undo: true });
        if (f.person_source === 'user') await saveFaces('/api/faces/name', { face_ids: [f.id], name: f.person });
        toast('The face is back.');
      }, redraw));
    }, redraw)) }, 'Not a face');
    const el = h('div', { class: 'vface' + (it.face_id === f.id ? ' focus' : ''), 'data-face': f.id },
      h('img', { src: `/face/${f.id}`, alt: '' }),
      h('div', { class: 'vface-who' },
        h('div', {}, guess ? ['Is this ', h('b', {}, f.person), '?'] : named ? h('b', { title: f.person_source === 'user' ? 'Named by you' : 'Recognized by the app' }, f.person)
          : h('span', { class: 'muted' }, f.stranger ? 'Stranger' : f.unknown ? 'Don\'t know yet' : 'Not named'),
        f.stranger ? [h('span', { class: 'small muted' }, f.match != null ? ' · set aside by the app ' : ' '), org ? h('button', { class: 'link vface-known', title: 'Puts this face back with the faces without a name', onclick: (e) => spinning(e.currentTarget, () => saveInTurn('Bringing back a face', aside(true), redraw)) }, 'Not a stranger') : null]
          : org && !f.person ? [' ', strangerBtn(), ' ', notFace()] : null,
        f.person_source === 'user' ? h('span', { class: 'small muted' }, ' · named by you') : null),
        org && f.person ? h('div', { class: 'row vface-acts' },
          guess ? h('button', { title: `Yes, this is ${f.person}`, onclick: (e) => spinning(e.currentTarget, () => saveInTurn(`Confirming ${f.person}`, async () => {
            await saveFaces('/api/faces/confirm', { face_ids: [f.id] });
            swap({ person_source: 'user', match: null });
          }, redraw)) }, 'Yes') : null,
          not(guess ? 'No' : `Not ${f.person.split(' ')[0]}`),
          asks ? null : h('button', { class: 'link', title: 'Type who this is instead', onclick: rename }, 'Someone else…'),
          guess ? strangerBtn() : null, notFace()) : null,
        org && asks ? h('div', { class: 'row' }, input) : null));
    // saved: this row says so at once, the rest of the panel follows
    const swap = (changes) => {
      const next = row({ ...f, ...changes }), typed = next.querySelector('input');
      if (typed && !typed.value) typed.value = input.value;
      el.replaceWith(next);
    };
    el.addEventListener('mouseenter', () => showBox(f, true));
    el.addEventListener('mouseleave', () => showBox(f, false));
    return el;
  };
  const inBack = (f) => !!f.background && (!f.person || f.person_source === 'suggested');
  const strange = list.filter((f) => f.stranger), known = list.filter((f) => !f.stranger);
  const front = known.filter((f) => !inBack(f)), back = known.filter(inBack);
  const sec = h('div', { class: 'viewer-faces' }, known.length ? h('div', { class: 'small muted' }, `Faces (${known.length})`) : null, front.map((f) => row(f, !!typing && typing.face === f.id)),
    missing.map((name) => h('div', { class: 'vface-missing' }, h('div', {}, h('b', {}, name), h('span', { class: 'small muted' }, ' · no face found')),
      h('div', { class: 'row' }, h('button', { onclick: (e) => findFace(it, name, stage, media, d, redraw, e.currentTarget) }, 'Find face'),
        infoTip(`${name} is tagged on this photo, but the app didn't find their face in it. It can look again more closely, or you show it where the face is.`)))),
    back.length ? h('details', { class: 'vface-back', open: bgFacesOpen === it.id || back.some((f) => f.id === it.face_id || faceDrafts.has(f.id)),
      ontoggle: (e) => { if (e.currentTarget.open) bgFacesOpen = it.id; else if (bgFacesOpen === it.id) bgFacesOpen = null; } },
    h('summary', { class: 'small muted' }, `${back.length === 1 ? '1 person' : `${back.length} people`} in the background`), back.map((f) => row(f, !!typing && typing.face === f.id))) : null,
    strange.length ? h('details', { class: 'vface-back vface-strangers', open: strangersOpen === it.id || strange.some((f) => f.id === it.face_id || faceDrafts.has(f.id)),
      ontoggle: (e) => { if (e.currentTarget.open) strangersOpen = it.id; else if (strangersOpen === it.id) strangersOpen = null; } },
    h('summary', { class: 'small muted' }, plural(strange.length, 'stranger')), strange.map((f) => row(f, !!typing && typing.face === f.id))) : null);
  const stories = info.querySelector('.vstories');
  if (stories) info.insertBefore(sec, stories); else add(info, sec);
  const focus = list.find((f) => f.id === it.face_id);
  if (focus) {
    const outline = () => showBox(focus, true);
    if (media.complete) setTimeout(outline, 50); else media.addEventListener('load', outline, { once: true });
  }
}

// these load something before they show: pressing again meanwhile doesn't open a second one
groupDialog = openOnce(groupDialog);
personDialog = openOnce(personDialog);
personDetailsDialog = openOnce(personDetailsDialog);
openFacePhoto = openOnce(openFacePhoto);
