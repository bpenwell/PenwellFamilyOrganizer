'use strict';
/* Manage › Folders (ownfolders.py, labels.py): the drive's folders like in File Explorer. Names come first and at once (read ahead by
   foldertree.py), how many photos and what a folder is for a moment later. Also "Move to folder…", wherever photos are picked. */

const LEFT_OUT = { work: 'Left out', private: 'Private' };
const upOf = (p) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
const leafOf = (p) => p.slice(p.lastIndexOf('/') + 1);
const quickFolders = (path, again) => api(`/api/folders/quick?volume_id=${encodeURIComponent(S.drive.volume_id)}&path=${encodeURIComponent(path)}${again ? '&again=1' : ''}`);
const FOLD = { kids: new Map(), read: new Map(), labels: null, drag: null };  // `kids`: the folders inside each one, as last seen. `read`: when the drive was last asked for them
const folderName = (path) => (path ? leafOf(path) : (S.drive && (S.drive.label || S.drive.letter)) || 'Your drive');
const folderClass = (tag) => `fo-tag${tag === 'Family' ? '' : ' other'}`;

// The folders in one, from memory when they're known, else what the app read ahead. A fresh look at the drive follows (`fresh`), and never holds anything up
async function foldersIn(path, fresh) {
  const key = `${S.drive.volume_id}|${path}`;
  if (!FOLD.kids.has(key)) {
    const r = await quickFolders(path);
    if (path === '') FOLD.read.set(key, Date.now());
    FOLD.kids.set(key, r.folders);
  }
  const was = FOLD.kids.get(key);
  if (fresh && Date.now() - (FOLD.read.get(key) || 0) > 5000) {
    FOLD.read.set(key, Date.now());
    quickFolders(path, true).then((r) => { FOLD.kids.set(key, r.folders); if (JSON.stringify(was) !== JSON.stringify(r.folders)) fresh(r.folders); }).catch(() => {});
  }
  return was;
}
const forgetFolders = () => FOLD.kids.clear();

// A small menu under a button: [label, what it does, { on, danger, note }], a string for a heading, or something ready-made
function popMenu(btn, items) {
  document.querySelectorAll('.pop-menu').forEach((m) => m.remove());
  btn.setAttribute('aria-expanded', 'true');
  const shut = () => { btn.setAttribute('aria-expanded', 'false'); menu.remove(); removeEventListener('scroll', gone, true); removeEventListener('resize', shut); document.removeEventListener('pointerdown', away, true); document.removeEventListener('keydown', keys, true); };
  const away = (e) => { if (!menu.contains(e.target)) shut(); };
  const gone = (e) => { if (!menu.contains(e.target)) shut(); };
  const keys = (e) => {
    if (e.key === 'Tab') { shut(); btn.focus(); return; }
    const all = [...menu.querySelectorAll('button')], at = all.indexOf(document.activeElement);
    if (e.key === 'Escape') { e.stopPropagation(); shut(); btn.focus(); }
    else if (e.key === 'ArrowDown' || e.key === 'ArrowUp') { e.preventDefault(); all[(at + (e.key === 'ArrowDown' ? 1 : -1) + all.length) % all.length].focus(); }
  };
  const menu = h('div', { class: 'pop-menu', role: 'menu' }, items.filter(Boolean).map((x) => (typeof x === 'string' ? h('div', { class: 'pop-head small muted' }, x) : x instanceof Node ? x
    : h('button', { type: 'button', role: 'menuitem', class: (x[2] && x[2].on ? 'on' : ''), onclick: () => { shut(); btn.focus(); x[1](); } }, x[0], x[2] && x[2].note ? h('span', { class: 'small muted' }, x[2].note) : null))));
  document.body.append(menu);
  const b = btn.getBoundingClientRect(), m = menu.getBoundingClientRect();
  menu.style.left = `${Math.max(8, Math.min(b.left, innerWidth - m.width - 8))}px`;
  menu.style.top = `${b.bottom + m.height + 8 > innerHeight ? Math.max(8, b.top - m.height - 4) : b.bottom + 4}px`;
  document.addEventListener('pointerdown', away, true);
  document.addEventListener('keydown', keys, true);
  const first = menu.querySelector('button.on') || menu.querySelector('button');
  if (first) first.focus({ preventScroll: true });
  addEventListener('scroll', gone, true);
  addEventListener('resize', shut);
}

// The folders of the drive to go through, one opening into the next. `onpick(path, folder)` when one is pressed.
function folderNav({ at = '', onpick, ondrop, target }) {  // `target`: photos go into the one that's picked, so folders outside the library can't be
  const rows = new Map();
  let now = null;
  const mark = (path) => { now = path; rows.forEach((r, p) => { r.line.classList.toggle('on', p === path); r.name.setAttribute('aria-current', String(p === path)); }); };
  const reveal = (path) => {  // into view in its own box; the page stays where it is
    const r = rows.get(path), box = el.parentElement;
    if (!r || !box || box.scrollHeight <= box.clientHeight) return;
    const a = r.line.getBoundingClientRect(), b = box.getBoundingClientRect();
    if (a.top < b.top || a.bottom > b.bottom) box.scrollTop += a.top - b.top - box.clientHeight / 3;
  };
  const row = (path, f) => {
    const kids = h('ul', { hidden: true });
    const turn = h('button', { type: 'button', class: 'tree-turn' + (f && !f.more && !f.reading ? ' none' : ''), 'aria-expanded': 'false', 'aria-label': `Folders in ${folderName(path)}`, onclick: () => (kids.hidden ? open() : shut()) }, icon('right'));
    const shut = () => { kids.hidden = true; put(turn, icon('right')); turn.setAttribute('aria-expanded', 'false'); };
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
      put(turn, icon(kids.hidden ? 'right' : 'down'));
      turn.setAttribute('aria-expanded', String(!kids.hidden));
      if (now != null) mark(now);
      if (target && list.length === 1 && !path) rows.get(list[0].path).open();  // only one folder on the drive: what's in it
    };
    const name = h('button', { type: 'button', class: 'fo-nav-name', disabled: !!(f && (f.closed || (target && LEFT_OUT[f.label]))), onclick: () => { mark(path); onpick(path, f); }, ondblclick: open }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('span', {}, folderName(path)),
      target && f && (LEFT_OUT[f.label] || (f.tag && f.tag !== 'Family')) ? h('span', { class: 'small muted fo-nav-tag' }, LEFT_OUT[f.label] || f.tag) : null);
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
    if (now === path) { mark(path); reveal(path); }
  };
  show(at);
  return { el, show, again: () => Promise.all([...rows].filter(([, r]) => !r.kids.hidden).map(([p, r]) => foldersIn(p, r.fill).then(r.fill).catch(() => {}))) };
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
  if (!r.run) { toast(`Already in ${name}.`); return true; }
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
  FOLD.read.clear();  // a folder made in File Explorer a moment ago is there too
  const n = what.ids ? what.ids.length : 0;
  const chosen = h('p', { class: 'fo-chosen', role: 'status' }, 'Select a folder.');
  const pick = (path) => {
    to = path || null;
    go.disabled = !to;
    make.disabled = false;
    put(chosen, to ? ['Into ', h('b', {}, to.split('/').join(' › '))] : 'Select a folder, or make a new one here.');
  };
  const nav = folderNav({ onpick: pick, target: true });
  const used = PREF.get('foldersUsed', []).filter((p) => p !== what.folder);
  const usedRow = h('div', { class: 'fo-used' + (used.length ? '' : ' none') });
  Promise.all(used.map(async (p) => ((await foldersIn(upOf(p)).catch(() => [])).some((f) => f.path === p) ? p : null))).then((there) => {  // only ones that still exist
    const ok = there.filter(Boolean);
    if (ok.length) put(usedRow, h('span', { class: 'small muted' }, 'Used before'), ok.map((p) => h('button', { type: 'button', title: p, onclick: () => { pick(p); nav.show(p); } }, leafOf(p))));
  });
  const make = h('button', { type: 'button', onclick: () => newFolder(to || '', async (path) => { await nav.again(); await nav.show(path); pick(path); }) }, '+ New folder');
  let go;
  modal(what.folder ? `Move “${leafOf(what.folder)}”` : `Move ${plural(n, 'photo')} to a folder`, h('div', { class: 'fo-move' }, usedRow, h('div', { class: 'fo-move-nav' }, nav.el), h('div', { class: 'row' }, make, chosen),
    h('p', { class: 'small muted' }, what.folder ? 'Its photos and videos move, with the folders they\'re in. Documents and other files stay where they are.' : 'The files move on your drive. Tags, names and stories stay with them, and you can undo it.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), go = h('button', { class: 'primary', disabled: true, onclick: (e) => busy(e.currentTarget, 'Moving…', async () => {
    if (!await sendTo(what, to, { after })) return;
    close();
    if (sent) sent();
  }) }, 'Move here')], 'wide');
};

// `labels`: the ones there are, for the folder's label. Typing "Property" picks that one by itself
function newFolder(parent, done) {
  const name = h('input', { type: 'text', placeholder: 'Such as House projects', maxlength: 60, 'aria-label': 'Name' });
  const like = parent ? 'The same as the folder around it' : 'Family';
  const what = h('select', { 'aria-label': 'What is it for?' }, h('option', { value: '' }, like));
  let chose = false;
  what.addEventListener('change', () => { chose = true; });
  const guess = () => {
    if (chose) return;
    const said = name.value.toLowerCase(), hit = [...what.options].find((o) => o.value && new RegExp(`\\b${o.value.toLowerCase().replace(/[^\p{L}\p{N} ]/gu, '.')}`, 'u').test(said));
    what.value = hit ? hit.value : '';
  };
  name.addEventListener('input', guess);
  const fill = () => { (FOLD.labels || ['Family', 'Property', 'Work']).filter((l) => parent || l !== 'Family').forEach((l) => what.append(h('option', { value: l }, l))); guess(); };
  if (FOLD.labels) fill(); else api('/api/folders/page').then((r) => { FOLD.labels = r.labels.map((l) => l.name); }).catch(() => {}).then(fill);
  modal('New folder', h('div', { class: 'fo-new' }, h('label', {}, h('span', {}, 'Name'), name), h('label', {}, h('span', {}, 'What is it for?'), what),
    h('p', { class: 'small muted' }, `It goes into ${parent ? parent.split('/').join(' › ') : folderName('')}. Copy drive takes only the labels you tick.`)),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: (e) => busy(e.currentTarget, 'Making it…', async () => {
    const r = await guard(() => api('/api/folders/new', { parent, name: name.value, tag: what.value }));
    if (!r) { name.focus(); return; }
    close();
    forgetFolders();
    done(r.path);
  }) }, 'Make folder')]);
  name.focus();
}

// ---------------------------------------------------------------- the page
window.labelsPanel = async function foldersPanel(box) {
  let info = null, at = S.folderAt, turn = 0, counting = null;
  const picked = new Set();
  let photos = [], total = null, last = null, moved = at != null;  // `moved`: somebody opened a folder, so the page doesn't pick one

  const crumbs = h('nav', { class: 'fo-crumbs', 'aria-label': 'Where you are' });
  const here = h('span', { class: 'fo-here' });
  const labelsBar = h('div', { class: 'fo-labels' });
  const list = h('div', { class: 'fo-list' });
  const shots = h('section', { class: 'fo-photos' });
  const note = h('div', {});
  const bar = h('div', { class: 'fo-bar', hidden: true });
  const drop = async (d, path) => { if (await sendTo(d.folder ? { folder: d.folder } : { ids: d.ids }, path) && !d.folder) clear(); };
  const nav = folderNav({ at: at || '', onpick: (p) => { moved = true; open(p); }, ondrop: drop });

  const count = (f) => (info && f.path ? info.counts[f.path.toLowerCase()] || 0 : null);
  // a folder outside the library can have a label too, which doesn't bring its photos in
  const tagOf = (f) => (f.label === 'family' ? f.tag || 'Family' : [f.tag_said ? f.tag : null, LEFT_OUT[f.label] || (f.tag_said ? null : 'Not added yet')].filter(Boolean).join(' · '));

  const labelMenu = (btn, f) => {
    const mine = f.label === 'family' || f.tag_said, has = f.tags || [f.tag || 'Family'];
    // pressed before the page knows its labels: the ones known from before, or the ready ones, and what this folder has
    const labels = info ? info.labels : [...new Set([...(FOLD.labels || ['Family', 'Property', 'Work']), ...has])].map((name) => ({ name }));
    popMenu(btn, ['What are these photos for?',
      ...labels.map((l) => [l.name, () => setTag(f, [l.name]), { on: mine && has.includes(l.name) }]),
      ['New label…', () => newLabel((name) => setTag(f, [name]))],
      mine ? ['More than one…', () => pickLabels(f, labels.map((l) => l.name), has, (tags) => setTag(f, tags))] : null,
      ...labels.filter((l) => l.spare).map((l) => [`Remove “${l.name}”`, async () => { if (await guard(() => api('/api/folders/forget-label', { name: l.name }))) { FOLD.labels = null; toast(`${l.name} is off the list.`); redraw(); } }]),
      f.label === 'family' ? null : ['Add its photos to your library', () => addPhotos(f)],
      'Keep out of your library',
      ['Leave out', () => setKind(f, 'work'), { on: f.label === 'work', note: 'You can add it later' }],
      ['Private', () => setKind(f, 'private'), { on: f.label === 'private', note: 'Not a lock' }]]);
  };
  const setKind = async (f, label) => {
    if (f.label === label) return false;
    if (f.label === 'family' && !await labelSure(f, label)) return false;
    const r = await guard(() => api('/api/folder-labels', { path: f.path, label }));
    if (!r) return false;
    forgetFolders();
    toast(`${f.name} is ${label === 'private' ? 'private' : 'left out'} now.${r.left ? ` ${plural(r.left, 'file')} left your library.` : ''} No file moved.`);
    refreshLib(); redraw();
    return true;
  };
  // Its photos join the library. The app reads them in the background: the page stays as it is
  const addPhotos = async (f, words) => {
    const r = await guard(() => api('/api/folder-labels', { path: f.path, label: 'family' }));
    if (!r) { redraw(); return; }
    forgetFolders();
    if (r.scan) {
      toast(`${words || ''}${words ? 'Its photos are' : `The photos in ${f.name} are`} being added in the background.`);
      window.followScan();
    } else toast(words ? words.trim() : `${f.name} is in your library already.`);
    redraw();
  };
  const setTag = async (f, tags) => {
    let inside = false;
    if ((f.tags_inside || []).length) {  // somebody said something else about folders in here
      inside = await insideToo(f, tags);
      if (inside == null) return;
    }
    const r = await guard(() => api('/api/folders/label', { path: f.path, tags, inside }));
    if (!r) return;
    forgetFolders(); FOLD.labels = null;
    const words = `${f.name} is labeled ${r.tag} now.`;
    if (!f.label) { await addPhotos(f, `${words} `); return; }  // nobody said yet that its photos should stay out
    toast(f.label === 'family' ? words : `${words} It's still ${f.label === 'private' ? 'private' : 'left out of your library'}.`);
    redraw();
  };

  const putTag = (tag, f) => {
    const more = f.tags_inside || [];
    put(tag, h('span', { class: 'fo-tag-name' }, tagOf(f)), more.length ? h('span', { class: 'small' }, ` + ${more.length === 1 ? more[0] : `${more.length} more`}`) : null, icon('down'));
    tag.title = more.length ? `Folders inside have other labels: ${more.join(', ')}` : '';
    tag.setAttribute('aria-label', `Label of ${f.name}: ${tagOf(f)}${more.length ? `, and inside ${more.join(', ')}` : ''}`);
  };
  const folderRow = (f) => {
    const n = h('span', { class: 'fo-n small muted' }), tag = h('button', { type: 'button', class: 'fo-tag', 'aria-haspopup': 'menu', onclick: () => labelMenu(tag, f) });
    const menu = h('button', { type: 'button', class: 'fo-more', 'aria-haspopup': 'menu', 'aria-expanded': 'false', 'aria-label': `More for ${f.name}`, onclick: () => popMenu(menu, [
      ['Open', () => open(f.path)],
      f.label === 'family' ? ['See all its photos', () => seeAll(f.path)] : null,
      f.label === 'family' ? ['Move to another folder…', () => window.moveToFolder({ folder: f.path })] : null,
      f.label === 'family' ? ['Sort its photos into folders…', () => { window.ORG_PRESET = f.path; openTool('organize'); }] : null,
      (f.more || f.reading) && f.label !== 'private' ? ['Go through its folders one by one', () => goThrough(f, () => { forgetFolders(); redraw(); })] : null]) }, '⋯');
    const name = h('button', { type: 'button', class: 'fo-name', disabled: !!f.closed, onclick: () => open(f.path) }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('b', {}, f.name));
    const row = h('div', { class: 'fo-row', 'data-path': f.path, draggable: f.label === 'family' ? 'true' : 'false' }, name, n, tag, menu);
    row.addEventListener('contextmenu', (e) => { e.preventDefault(); menu.click(); });
    row.addEventListener('dragstart', (e) => { FOLD.drag = { folder: f.path, from: upOf(f.path) }; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', f.name); });
    row.addEventListener('dragend', () => { FOLD.drag = null; });
    if (f.label === 'family') dropsOn(row, f.path, drop);
    row._show = (more) => {
      Object.assign(f, more || {});
      const inLib = count(f);
      n.textContent = f.closed ? 'won\'t open' : f.label === 'family' && inLib != null ? (inLib ? plural(inLib, 'photo') : !f.seen || f.counting ? '' : f.media ? (window.stillArriving() ? 'Adding photos…' : 'Photos not added yet') : 'No photos')
        : f.seen ? (f.media || !f.counting ? `${f.media ? plural(f.media, 'photo') : 'No photos'}${f.counting ? ' so far…' : ''}` : '') : '';
      tag.className = `fo-tag${f.label === 'family' ? (tagOf(f) === 'Family' ? '' : ' other') : ' out'}`;
      putTag(tag, f);
    };
    row._f = f;
    row._show();
    return row;
  };

  // ---- how many photos the drive has in the folders on screen: asked for until all are counted
  const countAhead = async (mine) => {
    clearTimeout(counting);
    const seen = (r) => { const b = r.getBoundingClientRect(); return b.bottom > 0 && b.top < innerHeight; };
    const todo = [...list.querySelectorAll('.fo-row')].filter((r) => !r._f.seen || r._f.counting);
    const rows = [...todo.filter(seen), ...todo.filter((r) => !seen(r))].slice(0, 60);  // the ones on screen first
    if (mine !== turn || !rows.length || !box.isConnected) return;
    const a = await apiRaw(`/api/folders/ahead?volume_id=${encodeURIComponent(S.drive.volume_id)}${rows.map((r) => `&count=${encodeURIComponent(r._f.path)}`).join('')}`).catch(() => null);
    if (mine !== turn) return;
    if (a) a.folders.forEach((f) => { const r = rows.find((x) => x._f.path === f.path); if (r) r._show({ media: f.media, counting: !!f.counting, seen: !f.reading }); });
    counting = setTimeout(() => countAhead(mine), a ? 700 : 3000);
  };

  // ---- the photos right in this folder
  const drawBar = () => {
    bar.hidden = !picked.size;
    shots.classList.toggle('selecting', picked.size > 0);
    put(bar, h('b', {}, `${picked.size.toLocaleString()} selected`),
      h('button', { class: 'primary', onclick: () => window.moveToFolder({ ids: [...picked] }, { sent: clear }) }, 'Move to folder…'),
      picked.size < total ? h('button', { onclick: pickAll }, `Select all ${total.toLocaleString()}`) : null,
      h('button', { class: 'link', onclick: clear }, 'Clear'));
  };
  const clear = () => { picked.clear(); shots.querySelectorAll('.fo-shot').forEach((c) => c.classList.remove('selected')); drawBar(); };
  const pickAll = async () => {
    const mine = turn, r = await guard(() => api(`/api/photos?ids=1&nodocs=1&infolder=${encodeURIComponent(at || '/')}`));
    if (r && mine === turn) {  // (another folder was opened meanwhile)
      r.ids.forEach((i) => picked.add(i)); shots.querySelectorAll('.fo-shot').forEach((c) => c.classList.add('selected')); drawBar(); }
  };
  const toggle = (i, range) => {
    const [a, b] = range && last != null ? [Math.min(last, i), Math.max(last, i)] : [i, i];
    const on = !picked.has(photos[i].id);
    for (let k = a; k <= b; k++) { if (on) picked.add(photos[k].id); else picked.delete(photos[k].id); shots.querySelector(`[data-i="${k}"]`).classList.toggle('selected', on); }
    last = i;
    drawBar();
  };
  const tile = (it, i) => {
    const c = h('div', { class: 'cell fo-shot' + (picked.has(it.id) ? ' selected' : ''), 'data-i': i, tabindex: 0, role: 'button', 'aria-label': `${it.filename}. Enter opens it, Space selects it.`, title: `${it.filename}\n${fmtDate(it.taken_at, true)}`, style: { '--r': String(cellRatio(it)) }, draggable: 'true' },
      it.thumb ? h('img', { src: thumbSrc(it.id, it.thumb), loading: 'lazy', decoding: 'async', alt: it.filename, draggable: 'false' }) : h('div', { class: 'noimg' }, it.filename),
      it.kind === 'video' ? h('span', { class: 'vid' }, withIcon('play', 'video')) : null, h('span', { class: 'sel', 'aria-hidden': 'true', onclick: (e) => { e.stopPropagation(); toggle(i, e.shiftKey); } }));
    c.addEventListener('click', (e) => { if (e.ctrlKey || e.metaKey || e.shiftKey || picked.size) toggle(i, e.shiftKey); else openViewerList(photos, i, redraw); });
    c.addEventListener('keydown', (e) => { if (e.key === 'Enter') openViewerList(photos, i, redraw); if (e.key === ' ') { e.preventDefault(); toggle(i); } });
    c.addEventListener('dragstart', (e) => { FOLD.drag = { ids: picked.has(it.id) ? [...picked] : [it.id], from: at }; e.dataTransfer.effectAllowed = 'move'; e.dataTransfer.setData('text/plain', it.filename); });
    c.addEventListener('dragend', () => { FOLD.drag = null; });
    return c;
  };
  const loadShots = async (mine, more, keep) => {
    const r = await api(`/api/photos?nodocs=1&limit=${more ? 300 : Math.min(1000, Math.max(120, keep ? photos.length : 0))}&offset=${more ? photos.length : 0}&infolder=${encodeURIComponent(at || '/')}`).catch(() => null);
    if (mine !== turn || !r) return;
    const from = more ? photos.length : 0;
    photos = more ? [...photos, ...r.items] : r.items;
    total = r.total;
    let grid = shots.querySelector('.grid');
    if (!more || !grid) {
      put(shots, total ? [h('h3', {}, plural(total, 'photo'), h('span', { class: 'small muted' }, ` in ${folderName(at)} itself`)), h('div', { class: 'row fo-shots-tools' },
        h('button', { onclick: pickAll }, 'Select all')), grid = h('div', { class: 'grid' })] : null);
      if (!total) { drawNone(); return drawBar(); }
    }
    photos.slice(from).forEach((it, i) => grid.append(tile(it, from + i)));
    const old = shots.querySelector('.fo-rest');
    if (old) old.remove();
    if (photos.length < total) add(shots, h('button', { class: 'fo-rest', onclick: (e) => busy(e.currentTarget, 'Loading…', () => loadShots(turn, true)) }, `Show more of the ${total.toLocaleString()}`));
    drawNone();
    drawBar();
  };

  const seeAll = (path) => { resetFilterOnly(); S.q = ''; S.f.folder = path; S.view = 'photos'; showLibrary(); };
  const drawInfo = () => {
    if (!info) return;
    list.querySelectorAll('.fo-row').forEach((r) => r._show());
    const used = info.labels.filter((l) => l.n);
    put(labelsBar, used.length > 1 ? [h('span', { class: 'small muted' }, 'Labels'), used.map((l) => h('button', { type: 'button', class: 'fo-tag' + (l.name === 'Family' ? '' : ' other'), title: `See every photo with the label ${l.name}`, onclick: () => { resetFilterOnly(); S.q = ''; S.f.label = l.name; S.view = 'photos'; showLibrary(); } }, l.name, h('span', { class: 'small' }, ` ${l.n.toLocaleString()}`)))] : null);
    const wait = h('input', { type: 'checkbox', checked: info.wait, onchange: async () => { const r = await guard(() => api('/api/folder-labels', { wait: wait.checked })); if (!r) wait.checked = !wait.checked; else { forgetFolders(); redraw(); } } });
    put(note, info.cant ? h('p', { class: 'small warn' }, info.cant) : info.busy ? h('p', { class: 'small muted' }, `${info.busy} You can move photos already. The files follow after that.`) : null,
      at ? null : h('label', { class: 'check-line lab-wait' }, wait, h('span', {}, 'Ask me before folders I put on the drive join my library')));
  };
  // nothing in it at all: how photos get here. With only photos in it, the list of folders is left out
  const drawNone = () => {
    if (list.querySelector('.fo-row')) return;
    list.hidden = total > 0;
    if (total !== 0 || !at) return;
    put(list, h('div', { class: 'fo-none' }, h('p', {}, h('b', {}, 'No photos in here yet.')),
      h('p', { class: 'muted' }, 'Select some in Photos, or in another folder, then press “Move to folder…”.'),
      h('button', { onclick: () => { resetFilterOnly(); S.q = ''; S.view = 'photos'; showLibrary(); } }, 'Select photos')));
  };
  const drawList = (folders) => {
    const inside = list.contains(document.activeElement);
    const was = new Map([...list.querySelectorAll('.fo-row')].map((r) => [r._f.path, r._f]));
    list.hidden = false;
    put(list, folders.length ? folders.map((f) => { const o = was.get(f.path); return folderRow({ ...(o && o.seen ? { media: o.media, seen: true, counting: o.counting } : {}), ...f, ...(o && o.seen ? { media: o.media, seen: true } : {}) }); }) : h('p', { class: 'muted fo-none' }, 'No folders in here.'));
    if (inside) { const to = list.querySelector('.fo-name:not([disabled])'); if (to) to.focus({ preventScroll: true }); }
    if (!folders.length && total != null) drawNone();
  };

  // what the open folder is for, beside its name
  const drawHere = () => {
    if (!at || !info || !info.here.label) { put(here); return; }
    const f = { path: at, name: leafOf(at), ...info.here };
    const tag = h('button', { type: 'button', class: `fo-tag${f.label === 'family' ? (tagOf(f) === 'Family' ? '' : ' other') : ' out'}`, 'aria-haspopup': 'menu', 'aria-expanded': 'false', onclick: () => labelMenu(tag, f) });
    putTag(tag, f);
    put(here, tag);
  };

  // Shows a folder. Its folders are on screen first; labels, counts and photos follow.
  async function open(path, keep) {
    const mine = ++turn;
    if (path) moved = true;
    if (at !== path) picked.clear();
    last = null;
    at = path;
    S.folderAt = path;
    syncRoute(); shownKey = routeKey(location.hash);
    const parts = path ? path.split('/') : [];
    put(crumbs, parts.length ? h('button', { type: 'button', class: 'fo-up', title: 'Up one folder', 'aria-label': 'Up one folder', onclick: () => open(upOf(path)) }, icon('arrowup')) : null,
      ['', ...parts].map((p, i) => [i ? h('span', { class: 'muted', 'aria-hidden': 'true' }, '›') : null, i === parts.length ? h('b', {}, i ? p : folderName('')) : h('button', { type: 'button', class: 'link', onclick: () => open(parts.slice(0, i).join('/')) }, i ? p : folderName(''))]));
    nav.show(path);
    if (!keep) { put(shots); photos = []; total = null; drawBar(); }
    put(here);
    const slow = keep ? 0 : setTimeout(() => { if (mine === turn) { list.hidden = false; put(list, h('p', { class: 'muted fo-none' }, 'Opening…')); } }, 200);
    const known = await foldersIn(path, (now) => { if (mine === turn) { drawList(now); drawInfo(); countAhead(mine); } }).catch((e) => { if (!path || e.status !== 404) toast(e.message, e); return null; });
    clearTimeout(slow);
    if (mine !== turn) return;
    if (!known) { if (path) open(upOf(path)); else couldntLoad(box, () => window.labelsPanel(box)); return; }  // it was moved or taken away: the folder it was in
    drawList(known);
    api('/api/folders/page?path=' + encodeURIComponent(path)).then((r) => {
      if (mine !== turn) return;
      info = r; FOLD.labels = r.labels.map((l) => l.name);
      drawInfo(); drawHere();
      if (!moved && !path) {  // everything in one folder ("Archive")? Then that's where to begin
        const all = known.reduce((n, f) => n + (r.counts[f.path.toLowerCase()] || 0), 0);
        const big = known.find((f) => f.more && all && (r.counts[f.path.toLowerCase()] || 0) >= 0.95 * all);
        moved = true;
        if (big) open(big.path);
      }
    }).catch(() => {});
    countAhead(mine);
    loadShots(mine, false, keep);
  }
  const redraw = () => { if (box.isConnected) { nav.again(); open(at, true); } };
  window.foldersChanged = redraw;

  put(box,
    h('p', { class: 'org-lead' }, 'Your drive\'s folders. Open one, move photos between them, and say what each folder is for.',
      infoTip('A label says what a folder\'s photos are for, such as Family or Property. The folders inside follow it. Copy drive lets you choose which labels go along.')),
    h('div', { class: 'fo-head' }, crumbs, here, h('span', { class: 'spacer' }),
      h('button', { onclick: () => newFolder(at || '', () => redraw()) }, '+ New folder'), h('button', { onclick: () => openTool('organize') }, 'Sort photos…')),
    labelsBar,
    h('div', { class: 'fo-main' }, h('aside', { class: 'fo-side' }, nav.el), h('div', { class: 'fo-content' }, list, shots, note)),
    bar);
  // Ctrl+A picks every photo in the folder, Escape lets go of them
  const keys = (e) => {
    if (!box.isConnected) { document.removeEventListener('keydown', keys); return; }
    if (document.querySelector('.modal-bg, .viewer, .pop-menu, .lab-check') || e.target.closest('input, textarea, select')) return;
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a' && total) { e.preventDefault(); pickAll(); }
    if (e.key === 'Escape' && picked.size) { e.preventDefault(); clear(); }
  };
  document.addEventListener('keydown', keys);
  open(at || '');
};

// More than one label for a folder: Copy drive takes it along with either
function pickLabels(f, names, has, done) {
  const ticks = names.map((n) => [n, h('input', { type: 'checkbox', checked: has.includes(n) })]);
  modal(`What is “${f.name}” for?`, h('div', { class: 'fo-ticks' }, ticks.map(([n, t]) => h('label', { class: 'check-line' }, t, h('span', {}, n))),
    h('p', { class: 'small muted' }, 'With two labels, its photos go on a copy when either one is ticked.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: () => {
    const on = ticks.filter(([, t]) => t.checked).map(([n]) => n);
    if (!on.length) { toast('Tick at least one.'); return; }
    close(); done(on);
  } }, 'Save')]);
}
function insideToo(f, tags) {
  return new Promise((done) => {
    let said = null;
    modal(`Change the folders inside too?`, h('div', {}, h('p', {}, `Some folders in “${f.name}” have a label of their own: ${f.tags_inside.join(', ')}.`)),
      (close) => [h('button', { onclick: () => { said = true; close(); } }, `Make them ${tags.join(' and ')} too`), h('button', { class: 'primary', onclick: () => { said = false; close(); } }, 'Keep theirs')], 'click-only', () => done(said));
  });
}

function newLabel(done) {
  const name = h('input', { type: 'text', maxlength: 30, placeholder: 'Such as Cabin, Business or School', 'aria-label': 'Label' });
  modal('New label', h('div', {}, name), (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: () => { if (!name.value.trim()) { name.focus(); return; } close(); done(name.value.trim()); } }, 'Add label')]);
  name.focus();
}
