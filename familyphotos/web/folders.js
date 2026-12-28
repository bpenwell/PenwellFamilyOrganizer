'use strict';
/* Manage › Folders (ownfolders.py, labels.py): the drive's folders like in File Explorer. Names come first and at once (read ahead by
   foldertree.py), how many photos and what a folder is for a moment later. Also "Move to folder…", wherever photos are picked. */

const LEFT_OUT = { work: 'Left out', private: 'Private' };
const upOf = (p) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
const leafOf = (p) => p.slice(p.lastIndexOf('/') + 1);
const quickFolders = (path, again) => api(`/api/folders/quick?volume_id=${encodeURIComponent(S.drive.volume_id)}&path=${encodeURIComponent(path)}${again ? '&again=1' : ''}`);
const FOLD = { kids: new Map(), drag: null };  // the folders inside each one, as last seen: opening one again doesn't wait
const folderName = (path) => (path ? leafOf(path) : (S.drive && (S.drive.label || S.drive.letter)) || 'Your drive');
const folderClass = (tag) => `fo-tag${tag === 'Family' ? '' : ' other'}`;

// The folders in one, from memory when they're known (a fresh look follows), else from the app
async function foldersIn(path, fresh) {
  const key = `${S.drive.volume_id}|${path}`;
  if (FOLD.kids.has(key)) {
    if (fresh) quickFolders(path, true).then((r) => { const was = FOLD.kids.get(key); FOLD.kids.set(key, r.folders); if (JSON.stringify(was) !== JSON.stringify(r.folders)) fresh(r.folders); }).catch(() => {});
    return FOLD.kids.get(key);
  }
  if (path === '') await quickFolders('');  // starts the reading ahead
  const r = await quickFolders(path, path !== '');
  FOLD.kids.set(key, r.folders);
  return r.folders;
}
const forgetFolders = () => FOLD.kids.clear();

// A small menu under a button: [label, what it does, { on, danger, note }], or a string for a heading
function popMenu(btn, items) {
  document.querySelectorAll('.pop-menu').forEach((m) => m.remove());
  const shut = () => { menu.remove(); document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', keys, true); };
  const away = (e) => { if (!menu.contains(e.target)) shut(); };
  const keys = (e) => {
    const all = [...menu.querySelectorAll('button')], at = all.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.stopPropagation(); shut(); btn.focus(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); all[(at + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length].focus(); }
  };
  const menu = h('div', { class: 'pop-menu', role: 'menu' }, items.filter(Boolean).map((x) => (typeof x === 'string' ? h('div', { class: 'pop-head small muted' }, x)
    : h('button', { type: 'button', role: 'menuitem', class: (x[2] && x[2].on ? 'on' : ''), onclick: () => { shut(); x[1](); } }, x[0], x[2] && x[2].note ? h('span', { class: 'small muted' }, x[2].note) : null))));
  document.body.append(menu);
  const b = btn.getBoundingClientRect(), m = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(b.left, innerWidth - m.width - 8))}px`;
  menu.style.top = `${b.bottom + m.height + 8 > innerHeight ? Math.max(8, b.top - m.height - 4) : b.bottom + 4}px`;
  document.addEventListener('pointerdown', away, true);
  document.addEventListener('keydown', keys, true);
  const first = menu.querySelector('button.on') || menu.querySelector('button');
  if (first) first.focus();
}

// The folders of the drive to go through, one opening into the next. `onpick(path, folder)` when one is pressed.
function folderNav({ at = '', onpick, ondrop, target }) {  // `target`: photos go into the one that's picked, so folders outside the library can't be
  const rows = new Map();
  let now = null;
  const mark = (path) => { now = path; rows.forEach((r, p) => { r.line.classList.toggle('on', p === path); r.name.setAttribute('aria-current', String(p === path)); }); };
  const row = (path, f) => {
    const kids = h('ul', { hidden: true });
    const turn = h('button', { type: 'button', class: 'tree-turn' + (f && !f.more && !f.reading ? ' none' : ''), 'aria-expanded': 'false', 'aria-label': `Folders in ${folderName(path)}`, onclick: () => (kids.hidden ? open() : shut()) }, '▸');
    const shut = () => { kids.hidden = true; turn.textContent = '▸'; turn.setAttribute('aria-expanded', 'false'); };
    const fill = (list) => {
      const have = new Map([...kids.children].map((li) => [li._path, li]));
      have.forEach((li, p) => { if (!list.some((x) => x.path === p)) { li.remove(); rows.delete(p); } });
      list.forEach((x, i) => { const li = have.get(x.path) || row(x.path, x); if (kids.children[i] !== li) kids.insertBefore(li, kids.children[i] || null); });
      turn.classList.toggle('none', !list.length);
    };
    const open = async () => {
      const list = await guard(() => foldersIn(path, fill));
      if (!list) return;
      fill(list);
      kids.hidden = !list.length;
      turn.textContent = kids.hidden ? '▸' : '▾';
      turn.setAttribute('aria-expanded', String(!kids.hidden));
      if (now != null) mark(now);
      if (target && list.length === 1 && !path) rows.get(list[0].path).open();  // only one folder on the drive: what's in it
    };
    const name = h('button', { type: 'button', class: 'fo-nav-name', disabled: !!(f && (f.closed || (target && LEFT_OUT[f.label]))), onclick: () => { mark(path); onpick(path, f); }, ondblclick: open }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('span', {}, folderName(path)),
      target && f && (LEFT_OUT[f.label] || (f.tag && f.tag !== 'Family')) ? h('span', { class: 'small muted' }, LEFT_OUT[f.label] || f.tag) : null);
    const line = h('div', { class: 'fo-nav-row' }, turn, name);
    if (ondrop && path) dropsOn(line, path, ondrop);
    const li = h('li', {}, line, kids);
    li._path = path;
    rows.set(path, { line, name, open, fill, kids });
    return li;
  };
  const el = h('ul', { class: 'fo-nav', role: 'group', 'aria-label': 'Folders' }, row('', null));
  // opens the way down to a folder and marks it
  const show = async (path) => {
    now = path;
    const parts = path ? path.split('/') : [];
    for (let i = 0; i <= parts.length; i++) {
      const r = rows.get(parts.slice(0, i).join('/'));
      if (!r) break;
      if (r.kids.hidden && (i < parts.length || i === 0)) await r.open();
    }
    if (now === path) mark(path);
  };
  show(at);
  return { el, show, again: () => { rows.forEach((r, p) => { if (!r.kids.hidden) foldersIn(p, r.fill).then(r.fill).catch(() => {}); }); } };
}

// ---------------------------------------------------------------- moving photos into a folder
// Photos (or a whole folder) dragged onto a folder
function dropsOn(el, path, ondrop) {
  const fits = () => FOLD.drag && FOLD.drag.from !== path && !(FOLD.drag.folder && (`${path}/`.startsWith(`${FOLD.drag.folder}/`)));
  el.addEventListener('dragover', (e) => { if (fits()) { e.preventDefault(); el.classList.add('drop'); } });
  el.addEventListener('dragleave', () => el.classList.remove('drop'));
  el.addEventListener('drop', (e) => { el.classList.remove('drop'); if (!fits()) return; e.preventDefault(); const d = FOLD.drag; FOLD.drag = null; ondrop(d, path); });
}

// Sends the photos on their way, says when they're there, and offers Undo. `what`: { ids } or { folder }.
async function sendTo(what, to, { after } = {}) {
  const r = await guard(() => api('/api/folders/move', { ...what, to }));
  if (!r) return false;
  const name = leafOf(to);
  PREF.set('foldersUsed', [to, ...PREF.get('foldersUsed', []).filter((p) => p !== to)].slice(0, 6));
  if (!r.run) { toast(`${what.ids && what.ids.length === 1 ? 'It\'s' : 'They\'re'} in ${name} already.`); return true; }
  toast(`Moving ${plural(r.n, 'photo')} to ${name}…`);
  watchMove(r, name, after);
  return true;
}
async function watchMove(r, name, after) {
  let said = false;
  for (;;) {
    await new Promise((ok) => setTimeout(ok, 350));
    const st = await apiRaw('/api/folders/move?run=' + r.run).catch((e) => (e.status ? { state: 'gone' } : null));
    if (!st) continue;
    if (st.state === 'gone') return;
    if (st.state === 'waiting' && st.why && !said) { said = true; toast(`${plural(r.n, 'photo')} will move to ${name} by ${r.n === 1 ? 'itself' : 'themselves'}. ${st.why}`); }
    if (st.state === 'waiting' || st.state === 'moving') continue;
    forgetFolders();
    if (S.lib) refreshLib();
    const left = r.n - st.moved;
    const words = st.moved ? `Moved ${plural(st.moved, 'photo')} to ${name}.` : 'Nothing was moved.';
    const why = left > 0 ? ` ${plural(left, 'photo')} stayed where ${left === 1 ? 'it was' : 'they were'}.${st.errors.length ? ` ${st.errors[0]}` : ''}` : '';
    if (st.moved) toastAction(words + why, 'Undo', () => undoMove(r.run, after)); else toast(words + why, st.error_id ? { errorId: st.error_id } : undefined);
    if (after) after(r);
    if (S.view === 'manage' && S.tool === 'labels' && window.foldersChanged) window.foldersChanged();
    return;
  }
}
async function undoMove(run, after) {
  if (!await guard(() => api('/api/reorganize/undo', { run, confirm: true }))) return;
  for (;;) {
    await new Promise((ok) => setTimeout(ok, 350));
    const st = await apiRaw('/api/reorganize/job').catch(() => null);
    if (!st || (st.run === run && ['working', 'paused', 'waiting', 'stopping'].includes(st.state))) continue;
    toast(`Put back ${plural(st.moved || 0, 'photo')}.${st.errors && st.errors.length ? ` ${st.errors[0].error}` : ''}`);
    break;
  }
  forgetFolders();
  if (after) after();
  if (S.view === 'manage' && S.tool === 'labels' && window.foldersChanged) window.foldersChanged();
}

// Asks where to. `what`: { ids } or { folder }; `sent()` as soon as they're on their way, `after()` when the files are there (and after Undo).
window.moveToFolder = function moveToFolder(what, { sent, after } = {}) {
  let to = null;
  const n = what.ids ? what.ids.length : 0;
  const chosen = h('p', { class: 'fo-chosen', role: 'status' }, 'Pick a folder.');
  const pick = (path) => {
    to = path || null;
    go.disabled = !to;
    make.disabled = false;
    put(chosen, to ? ['Into ', h('b', {}, to.split('/').join(' › '))] : 'Pick a folder, or make a new one here.');
  };
  const nav = folderNav({ onpick: pick, target: true });
  const used = PREF.get('foldersUsed', []).filter((p) => p !== what.folder);
  const usedRow = h('div', { class: 'fo-used', hidden: true });
  Promise.all(used.map(async (p) => ((await foldersIn(upOf(p)).catch(() => [])).some((f) => f.path === p) ? p : null))).then((there) => {  // only ones that still exist
    const ok = there.filter(Boolean);
    usedRow.hidden = !ok.length;
    put(usedRow, h('span', { class: 'small muted' }, 'Used before'), ok.map((p) => h('button', { type: 'button', title: p, onclick: () => { pick(p); nav.show(p); } }, leafOf(p))));
  });
  const make = h('button', { type: 'button', onclick: () => newFolder(to || '', async (path) => { forgetFolders(); nav.again(); await nav.show(path); pick(path); }) }, '+ New folder');
  let go;
  modal(what.folder ? `Move “${leafOf(what.folder)}”` : `Move ${plural(n, 'photo')} to a folder`, h('div', { class: 'fo-move' }, usedRow, h('div', { class: 'fo-move-nav' }, nav.el), h('div', { class: 'row' }, make, chosen),
    h('p', { class: 'small muted' }, what.folder ? 'Its photos and videos move, with the folders they\'re in. Documents and other files stay where they are.' : 'The files move on your drive. Tags, names and stories stay with them, and you can undo it.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), go = h('button', { class: 'primary', disabled: true, onclick: (e) => busy(e.currentTarget, 'Moving…', async () => {
    if (!await sendTo(what, to, { after })) return;
    close();
    if (sent) sent();
  }) }, 'Move here')], 'wide');
};

function newFolder(parent, done) {
  const name = h('input', { type: 'text', placeholder: 'Such as House projects', maxlength: 60, 'aria-label': 'Name' });
  modal('New folder', h('div', {}, h('label', {}, 'Name'), name, h('p', { class: 'small muted' }, `It goes into ${parent ? parent.split('/').join(' › ') : folderName('')}.`)),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: (e) => busy(e.currentTarget, 'Making it…', async () => {
      const r = await guard(() => api('/api/folders/new', { parent, name: name.value }));
      if (!r) { name.focus(); return; }
      close();
      forgetFolders();
      done(r.path);
    }) }, 'Make folder')]);
  name.focus();
}

// ---------------------------------------------------------------- the page
window.labelsPanel = async function foldersPanel(box) {
  put(box, h('p', { class: 'muted' }, 'Opening your folders…'));
  const top = await guard(() => foldersIn(''));
  if (!top) { couldntLoad(box, () => window.labelsPanel(box)); return; }
  let info = null, at = S.folderAt, turn = 0, counting = null;
  const picked = new Set();
  let photos = [], total = 0, last = null;

  const crumbs = h('nav', { class: 'fo-crumbs', 'aria-label': 'Where you are' });
  const labelsBar = h('div', { class: 'fo-labels' });
  const list = h('div', { class: 'fo-list' });
  const shots = h('section', { class: 'fo-photos' });
  const note = h('div', {});
  const bar = h('div', { class: 'fo-bar', hidden: true });
  const drop = (d, path) => sendTo(d.folder ? { folder: d.folder } : { ids: d.ids }, path);
  const nav = folderNav({ at: at || '', onpick: (p) => open(p), ondrop: drop });

  const count = (f) => (info && f.path ? info.counts[f.path.toLowerCase()] || 0 : null);
  const tagOf = (f) => LEFT_OUT[f.label] || (f.label === 'family' ? f.tag || 'Family' : 'Not decided');

  const labelMenu = (btn, f) => {
    const mine = f.label === 'family';
    popMenu(btn, ['What are these photos for?',
      ...(info ? info.labels : [{ name: 'Family' }]).map((l) => [l.name, () => setTag(f, l.name), { on: mine && f.tag === l.name }]),
      ['New label…', () => newLabel((name) => setTag(f, name))],
      'Not in your library',
      ['Leave it out', () => setKind(f, 'work'), { on: f.label === 'work', note: 'You can add it later' }],
      ['Private', () => setKind(f, 'private'), { on: f.label === 'private', note: 'Never offered or copied' }]]);
  };
  const setKind = async (f, label) => {
    if (f.label === label) return false;
    if (f.label === 'family' && !await labelSure(f, label)) return false;
    const r = await guard(() => api('/api/folder-labels', { path: f.path, label }));
    if (!r) return false;
    forgetFolders();
    if (r.scan) { showScan(S.drive, S.lib.name); return true; }
    toast(`${f.name} is out of your library.${r.left ? ` ${plural(r.left, 'file')} left it.` : ''} Nothing on the drive moved.`);
    refreshLib(); redraw();
    return true;
  };
  const setTag = async (f, tag) => {
    if (f.label !== 'family') {  // it joins the library, and gets its label on the way in
      const r = await guard(() => api('/api/folder-labels', { path: f.path, label: 'family', later: true }));
      if (!r) return;
      if (tag !== 'Family' && !await guard(() => api('/api/folders/label', { path: f.path, tag }))) return;
      forgetFolders();
      if (await guard(() => api('/api/folder-labels', { scan: [f.path] }))) showScan(S.drive, S.lib.name);
      return;
    }
    const r = await guard(() => api('/api/folders/label', { path: f.path, tag }));
    if (!r) return;
    forgetFolders();
    toast(`${f.name} has the label ${r.tag} now.`);
    redraw();
  };

  const folderRow = (f) => {
    const n = h('span', { class: 'fo-n small muted' }), tag = h('button', { type: 'button', class: 'fo-tag', 'aria-haspopup': 'menu', onclick: () => labelMenu(tag, f) });
    const menu = h('button', { type: 'button', class: 'fo-more', 'aria-haspopup': 'menu', 'aria-label': `More for ${f.name}`, onclick: () => popMenu(menu, [
      ['Open', () => open(f.path)],
      f.label === 'family' ? ['See all its photos', () => seeAll(f.path)] : null,
      f.label === 'family' ? ['Move to another folder…', () => window.moveToFolder({ folder: f.path })] : null,
      f.label === 'family' ? ['Sort its photos into folders…', () => { window.ORG_PRESET = f.path; openTool('organize'); }] : null,
      f.more && f.label !== 'private' ? ['Go through its folders one by one', () => goThrough(f, () => { forgetFolders(); redraw(); })] : null]) }, '⋯');
    const name = h('button', { type: 'button', class: 'fo-name', disabled: !!f.closed, onclick: () => open(f.path) }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('b', {}, f.name));
    const row = h('div', { class: 'fo-row', 'data-path': f.path, draggable: f.label === 'family' ? 'true' : 'false' }, name, n, tag, menu);
    row.addEventListener('dragstart', (e) => { FOLD.drag = { folder: f.path, from: upOf(f.path) }; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', f.name); });
    row.addEventListener('dragend', () => { FOLD.drag = null; });
    if (f.label === 'family') dropsOn(row, f.path, drop);
    row._show = (more) => {
      Object.assign(f, more || {});
      const inLib = count(f);
      n.textContent = f.closed ? 'won\'t open' : f.label === 'family' && inLib != null ? (inLib ? plural(inLib, 'photo') : f.seen && f.media ? 'New photos in it' : 'Empty')
        : f.seen ? `${f.media ? plural(f.media, 'photo') : 'No photos'}${f.counting ? ' so far…' : ''}` : '';
      tag.className = `fo-tag${f.label === 'family' ? (tagOf(f) === 'Family' ? '' : ' other') : ' out'}`;
      put(tag, tagOf(f), (f.tags_inside || []).length ? h('span', { class: 'small' }, ` + ${f.tags_inside.join(', ')}`) : null, h('span', { 'aria-hidden': 'true' }, ' ▾'));
    };
    row._f = f;
    row._show();
    return row;
  };

  // ---- how many photos the drive has in the folders on screen: asked for until all are counted
  const countAhead = async (mine) => {
    clearTimeout(counting);
    const rows = [...list.querySelectorAll('.fo-row')].filter((r) => !r._f.seen || r._f.counting).slice(0, 60);
    if (mine !== turn || !rows.length || !box.isConnected) return;
    const a = await apiRaw(`/api/folders/ahead?volume_id=${encodeURIComponent(S.drive.volume_id)}${rows.map((r) => `&count=${encodeURIComponent(r._f.path)}`).join('')}`).catch(() => null);
    if (mine !== turn) return;
    if (a) a.folders.forEach((f) => { const r = rows.find((x) => x._f.path === f.path); if (r) r._show({ media: f.media, counting: !!f.counting, seen: true }); });
    counting = setTimeout(() => countAhead(mine), a ? 700 : 3000);
  };

  // ---- the photos right in this folder
  const drawBar = () => {
    bar.hidden = !picked.size;
    put(bar, h('b', {}, `${picked.size.toLocaleString()} picked`),
      h('button', { class: 'primary', onclick: () => window.moveToFolder({ ids: [...picked] }, { sent: clear }) }, 'Move to folder…'),
      picked.size < total ? h('button', { onclick: pickAll }, `Pick all ${total.toLocaleString()}`) : null,
      h('button', { class: 'link', onclick: clear }, 'Clear'));
  };
  const clear = () => { picked.clear(); shots.querySelectorAll('.fo-shot').forEach((c) => c.classList.remove('selected')); drawBar(); };
  const pickAll = async () => {
    const r = await guard(() => api(`/api/photos?ids=1&nodocs=1&infolder=${encodeURIComponent(at || '/')}`));
    if (r) { r.ids.forEach((i) => picked.add(i)); shots.querySelectorAll('.fo-shot').forEach((c) => c.classList.add('selected')); drawBar(); }
  };
  const toggle = (i, range) => {
    const [a, b] = range && last != null ? [Math.min(last, i), Math.max(last, i)] : [i, i];
    const on = !picked.has(photos[i].id);
    for (let k = a; k <= b; k++) { if (on) picked.add(photos[k].id); else picked.delete(photos[k].id); shots.querySelector(`[data-i="${k}"]`).classList.toggle('selected', on); }
    last = i;
    drawBar();
  };
  const tile = (it, i) => {
    const c = h('div', { class: 'cell fo-shot' + (picked.has(it.id) ? ' selected' : ''), 'data-i': i, tabindex: 0, title: `${it.filename}\n${fmtDate(it.taken_at, true)}`, style: { '--r': String(cellRatio(it)) }, draggable: 'true' },
      it.thumb ? h('img', { src: thumbSrc(it.id, it.thumb), loading: 'lazy', decoding: 'async', alt: it.filename, draggable: 'false' }) : h('div', { class: 'noimg' }, it.filename),
      it.kind === 'video' ? h('span', { class: 'vid' }, '▶ video') : null, h('span', { class: 'sel', onclick: (e) => { e.stopPropagation(); toggle(i, e.shiftKey); } }));
    c.addEventListener('click', (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey || picked.size) toggle(i, e.shiftKey); else openViewerList(photos, i, redraw); });
    c.addEventListener('keydown', (e) => { if (e.key === 'Enter') openViewerList(photos, i, redraw); if (e.key === ' ') { e.preventDefault(); toggle(i); } });
    c.addEventListener('dragstart', (e) => { FOLD.drag = { ids: picked.has(it.id) ? [...picked] : [it.id], from: at }; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', it.filename); });
    c.addEventListener('dragend', () => { FOLD.drag = null; });
    return c;
  };
  const loadShots = async (mine, more) => {
    const r = await api(`/api/photos?nodocs=1&limit=${more ? 300 : 120}&offset=${more ? photos.length : 0}&infolder=${encodeURIComponent(at || '/')}`).catch(() => null);
    if (mine !== turn || !r) return;
    const from = more ? photos.length : 0;
    photos = more ? [...photos, ...r.items] : r.items;
    total = r.total;
    let grid = shots.querySelector('.grid');
    if (!more || !grid) {
      put(shots, total ? [h('h3', {}, plural(total, 'photo'), h('span', { class: 'small muted' }, ` in ${folderName(at)} itself`)), h('div', { class: 'row fo-shots-tools' },
        h('button', { onclick: pickAll }, 'Pick all')), grid = h('div', { class: 'grid' })] : null);
      if (!total) return drawBar();
    }
    photos.slice(from).forEach((it, i) => grid.append(tile(it, from + i)));
    const old = shots.querySelector('.fo-rest');
    if (old) old.remove();
    if (photos.length < total) add(shots, h('button', { class: 'fo-rest', onclick: (e) => busy(e.currentTarget, 'Loading…', () => loadShots(turn, true)) }, `Show more of the ${total.toLocaleString()}`));
    drawBar();
  };

  const seeAll = (path) => { resetFilterOnly(); S.q = ''; S.f.folder = path; S.view = 'photos'; showLibrary(); };
  const drawInfo = () => {
    if (!info) return;
    list.querySelectorAll('.fo-row').forEach((r) => r._show());
    const used = info.labels.filter((l) => l.n);
    put(labelsBar, used.length > 1 ? [h('span', { class: 'small muted' }, 'Labels'), used.map((l) => h('button', { type: 'button', class: 'fo-tag' + (l.name === 'Family' ? '' : ' other'), title: `See every photo with the label ${l.name}`, onclick: () => { resetFilterOnly(); S.q = ''; S.f.label = l.name; S.view = 'photos'; showLibrary(); } }, l.name, h('span', { class: 'small' }, ` ${l.n.toLocaleString()}`)))] : null);
    const wait = h('input', { type: 'checkbox', checked: info.wait, onchange: async () => { const r = await guard(() => api('/api/folder-labels', { wait: wait.checked })); if (!r) wait.checked = !wait.checked; else { forgetFolders(); redraw(); } } });
    put(note, info.cant ? h('p', { class: 'small warn' }, info.cant) : info.busy ? h('p', { class: 'small muted' }, `${info.busy} You can move photos already: the files follow after that.`) : null,
      at ? null : h('label', { class: 'check-line lab-wait' }, wait, h('span', {}, 'New folders at the top of the drive wait until I add them')));
  };
  const drawList = (folders) => put(list, folders.length ? folders.map((f) => folderRow({ ...f })) : h('p', { class: 'muted fo-none' }, 'There are no folders in here.'));

  // Shows a folder. Its folders are on screen first; labels, counts and photos follow.
  async function open(path, keep) {
    const mine = ++turn;
    if (at !== path) picked.clear();
    last = null;
    at = path;
    S.folderAt = path;
    syncRoute(); shownKey = routeKey(location.hash);
    const parts = path ? path.split('/') : [];
    put(crumbs, parts.length ? h('button', { type: 'button', class: 'fo-up', title: 'Up one folder', 'aria-label': 'Up one folder', onclick: () => open(upOf(path)) }, '↑') : null,
      ['', ...parts].map((p, i) => [i ? h('span', { class: 'muted', 'aria-hidden': 'true' }, '›') : null, i === parts.length ? h('b', {}, i ? p : folderName('')) : h('button', { type: 'button', class: 'link', onclick: () => open(parts.slice(0, i).join('/')) }, i ? p : folderName(''))]));
    nav.show(path);
    if (!keep) { put(shots); drawBar(); }
    const known = await foldersIn(path, (now) => { if (mine === turn) { drawList(now); drawInfo(); countAhead(mine); } }).catch((e) => { if (!path || e.status !== 404) toast(e.message, e); return null; });
    if (mine !== turn) return;
    if (!known) { if (path) open(upOf(path)); return; }  // it was moved or taken away: the folder it was in
    drawList(known);
    api('/api/folders/page?path=' + encodeURIComponent(path)).then((r) => { if (mine === turn) { info = r; drawInfo(); } }).catch(() => {});
    countAhead(mine);
    loadShots(mine);
  }
  const redraw = () => { if (box.isConnected) { nav.again(); open(at, true); } };
  window.foldersChanged = redraw;

  put(box,
    h('p', { class: 'org-lead' }, 'Your drive\'s folders. Open one, move photos between them, and say what each folder is for.',
      infoTip('A label says what a folder\'s photos are for, such as Family or Property. The folders inside follow it. Copy drive lets you choose which labels go along.')),
    h('div', { class: 'fo-head' }, crumbs, h('span', { class: 'spacer' }),
      h('button', { onclick: () => newFolder(at || '', () => redraw()) }, '+ New folder'), h('button', { onclick: () => openTool('organize') }, 'Sort photos…')),
    labelsBar,
    h('div', { class: 'fo-main' }, h('aside', { class: 'fo-side' }, nav.el), h('div', { class: 'fo-content' }, list, shots, note)),
    bar);
  // everything in one folder ("Archive")? Then that's where to begin
  if (at == null) {
    const r = await api('/api/folders/page').catch(() => null);
    const all = r ? Object.values(r.counts).reduce((a, b) => a + b, 0) : 0;
    const big = top.find((f) => f.more && all && (r.counts[f.path.toLowerCase()] || 0) >= 0.95 * all);
    at = big ? big.path : '';
  }
  open(at);
};

function newLabel(done) {
  const name = h('input', { type: 'text', maxlength: 30, placeholder: 'Such as Cabin, Business or School', 'aria-label': 'Label' });
  modal('New label', h('div', {}, name), (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: () => { if (!name.value.trim()) { name.focus(); return; } close(); done(name.value.trim()); } }, 'Add label')]);
  name.focus();
}
