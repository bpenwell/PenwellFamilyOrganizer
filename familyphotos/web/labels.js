'use strict';
/* Manage › Folders: going through the folders inside one, one at a time, and the question before one leaves the library (labels.py).
   Work here means left out of the library, which is what the page calls it; the files are never touched. */

const LABELS = [
  ['family', 'Add', 'In your library'],
  ['work', 'Leave out', 'Stays out, and can be added later'],
  ['private', 'Private', 'Stays out, and is never offered again or copied. Not a lock.'],
];

// Go through the folders inside one, one at a time: what's in it, and is it for the family? Each answer is saved at once, so it can be
// stopped at any point; the folders without an answer wait. The ones that are family now are read together at the end.
async function goThrough(parent, done) {
  const r = await guard(() => api('/api/folder-labels/check?path=' + encodeURIComponent(parent.path)));
  if (!r) return;
  if (!r.folders.length) { toast('Every folder in there has an answer already.'); return; }
  if (parent.label === 'family') {
    const how = await askHold(parent, r.folders.length);
    if (!how || (how === 'out' && !await guard(() => api('/api/folder-labels', { path: parent.path, hold_back: true })))) return;
  }
  const list = r.folders, answers = new Map(), joined = new Set();  // `joined`: weren't in the library yet, so their photos have to be read
  let at = 0, shown = 0;
  const bg = h('div', { class: 'lab-check', role: 'dialog', 'aria-modal': 'true', 'aria-label': `Check the folders in ${parent.name}`, tabindex: '-1' });
  const looks = new Map();  // the next folder is looked at while this one is on screen
  const look = (p) => { if (p && !looks.has(p)) looks.set(p, api('/api/folder-labels/look?path=' + encodeURIComponent(p)).catch(() => null)); return looks.get(p); };
  const finish = async () => {
    document.removeEventListener('keydown', keys, true);
    bg.remove();
    const yes = [...answers].filter(([p, a]) => a === 'family' && joined.has(p)).map(([p]) => p);
    refreshLib();
    if (yes.length) { const s = await guard(() => api('/api/folder-labels', { scan: yes })); if (s && s.scan.length) { toast(`${plural(s.scan.length, 'folder')} ${s.scan.length === 1 ? 'is' : 'are'} being added in the background.`); window.followScan(); } }
    done();
  };
  let saving = false;
  const answer = async (label) => {
    if (saving || at >= list.length) return;
    if (label) {
      saving = true;
      const ok = await guard(() => api('/api/folder-labels', { path: list[at], label, later: true }));
      saving = false;
      if (!ok) return;
      answers.set(list[at], label);
      if (ok.scan) joined.add(list[at]);
    }
    at += 1;
    draw();
  };
  const back = () => { if (at > 0 && !saving) { at -= 1; draw(); } };
  const keys = (e) => {
    if (!bg.isConnected || document.querySelector('.modal-bg')) return;
    const k = e.key.toLowerCase();
    const act = { a: () => answer('family'), l: () => answer('work'), p: () => answer('private'), arrowright: () => answer(null), arrowleft: back, escape: finish }[k];
    if (!act || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault(); e.stopPropagation(); act();
  };
  const draw = async () => {
    const path = list[at], turn = ++shown;
    const head = h('div', { class: 'lab-check-head' },
      h('span', { class: 'muted' }, path ? `${parent.name} · folder ${at + 1} of ${list.length}` : parent.name),
      h('button', { type: 'button', onclick: finish }, path ? 'Stop for now' : 'Done'));
    const bar = h('div', { class: 'bar progress' }, h('i', { style: { width: `${Math.round(100 * at / list.length)}%` } }));
    if (!path) {
      const n = (k) => [...answers.values()].filter((a) => a === k).length;
      const left = list.length - answers.size;
      put(bg, h('div', { class: 'lab-check-in' }, head, bar, h('div', { class: 'lab-check-end' }, h('h2', {}, 'That was the last one'),
        h('p', {}, `${n('family')} added, ${n('work')} left out, ${n('private')} private${left ? `, and ${left} without an answer` : ''}.`),
        h('div', { class: 'row' }, h('button', { onclick: back }, 'Back'), h('button', { class: 'primary', onclick: finish }, n('family') ? 'Add them to your library' : 'Done')))));
      bg.focus();
      return;
    }
    const name = path.split('/').pop(), was = answers.get(path);
    const body = h('div', { class: 'lab-check-body' }, h('p', { class: 'muted' }, 'Looking inside…'));
    put(bg, h('div', { class: 'lab-check-in' }, head, bar, h('h2', {}, name), body,
      h('div', { class: 'lab-check-ask' }, h('b', {}, 'Should these photos be in your library?'),
        h('div', { class: 'row' }, LABELS.map(([key, label, tip]) => h('button', { class: `lab-a-${key}${was === key ? ' on' : ''}`, title: tip, onclick: () => answer(key) },
          key === 'family' ? 'Yes, add them' : key === 'work' ? 'No, leave them out' : 'No, they\'re private', h('kbd', {}, label[0])))),
        h('div', { class: 'row lab-check-move' }, h('button', { class: 'link', disabled: !at, onclick: back }, '‹ Back'), h('button', { class: 'link', onclick: () => answer(null) }, 'Not sure, ask me later ›')))));
    bg.focus();
    const x = await look(path);
    if (turn !== shown) return;
    look(list[at + 1]);
    if (!x) { put(body, h('p', { class: 'warn' }, 'This folder couldn\'t be opened.')); return; }
    const c = x.counts, some = [c.photo && plural(c.photo, 'photo'), c.video && plural(c.video, 'video'), c.document && plural(c.document, 'document'), c.other && plural(c.other, 'other file')].filter(Boolean);
    put(body,
      h('p', {}, some.length ? `${x.more ? 'More than ' : ''}${some.join(', ')} · ${fmtBytes(x.size)}` : 'This folder is empty.',
        x.years.length ? h('span', { class: 'muted' }, ` · files from ${x.years[0]}${x.years[1] !== x.years[0] ? ` to ${x.years[1]}` : ''}`) : null),
      x.pictures.length ? h('div', { class: 'lab-shots' }, x.pictures.map((p) => h('img', { src: '/api/folder-labels/picture?path=' + encodeURIComponent(p), alt: '', title: p.slice(path.length + 1).replace(/\//g, ' › '), onerror: (e) => e.target.remove() }))) : null,
      x.names.length ? h('div', { class: 'lab-names small' }, h('span', { class: 'muted' }, 'Also in here: '), x.names.join(' · ')) : null);
  };
  add(document.body, bg);
  document.addEventListener('keydown', keys, true);
  draw();
}

function askHold(parent, n) {
  return new Promise((done) => {
    let said = null;
    modal(`Check the folders in “${parent.name}”`, h('div', {},
      h('p', {}, `${plural(n, 'folder')} in here ${n === 1 ? 'is' : 'are'} in your library already. Should ${n === 1 ? 'it' : 'they'} leave until you've answered?`),
      h('p', { class: 'muted' }, 'Leaving them out is safer when there may be private papers among them. No file moves.')),
    (close) => [h('button', { onclick: () => { said = 'in'; close(); } }, 'Keep them in for now'),
      h('button', { class: 'primary', onclick: () => { said = 'out'; close(); } }, 'Leave them out until I answer')], 'click-only', () => done(said));
  });
}

function labelSure(f, label) {
  return new Promise((done) => {
    let said = false;
    const finish = (v) => { if (!said) { said = true; done(v); } };
    modal(`Take “${f.name}” out of your library?`, h('div', {},
      h('p', {}, 'Its photos leave your library, search and AI tags, and won\'t go into copies.'),
      h('p', { class: 'muted' }, 'The files stay where they are. Names, tags and stories you added are kept, and come back if you add it again.'),
      label === 'private' ? h('p', { class: 'muted' }, 'This isn\'t a lock. Anyone with this drive can still open the folder.') : null),
    (close) => [h('button', { onclick: () => { finish(false); close(); } }, 'Cancel'),
      h('button', { class: 'primary', onclick: () => { finish(true); close(); } }, label === 'private' ? 'Mark as private' : 'Leave it out')], 'click-only', () => finish(false));
  });
}
