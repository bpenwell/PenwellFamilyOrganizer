'use strict';
/* Manage › Family, work and private (labels.py): what each folder on the drive is, at any depth. Only family folders are in the
   library, so work and private ones are in no album, search, AI tag or copy. The files are never touched. */

const LABELS = [
  ['family', 'Family', 'In the album'],
  ['work', 'Work', 'Stays out, and can be added later'],
  ['private', 'Private', 'Stays out, and is never offered for a scan or a copy'],
];
const LABEL_SAID = { family: 'family', work: 'work', private: 'private', none: 'not decided' };

window.labelsPanel = async function labelsPanel(box) {
  const first = await guard(() => api('/api/folder-labels'));
  if (!first) return;
  const wait = h('input', { type: 'checkbox', checked: first.wait, onchange: async () => {
    const r = await guard(() => api('/api/folder-labels', { wait: wait.checked }));
    if (r) toast(r.wait ? 'New folders wait until you say they\'re family.' : 'New folders join the album by themselves.'); else wait.checked = !wait.checked;
    again();
  } });
  const tree = h('ul', { class: 'lab-tree' });
  const rows = new Map();  // path -> how to show it again
  const open = new Set();

  const again = async () => {  // what was said of one folder changes the ones inside and around it
    for (const path of ['', ...open]) {
      const r = await api('/api/folder-labels?path=' + encodeURIComponent(path)).catch(() => null);
      if (r) r.folders.forEach((f) => { const show = rows.get(f.path); if (show) show(f); });
    }
  };

  const say = async (f, label) => {
    if (f.label === label && f.own) return;
    if (f.label === 'family' && !await labelSure(f, label)) return again();
    const r = await guard(() => api('/api/folder-labels', { path: f.path, label }));
    await again();
    if (!r) return;
    if (r.scan) { showScan(S.drive, S.lib.name); return; }
    toast(`${f.name} is ${LABEL_SAID[label]} now.${r.left ? ` ${plural(r.left, 'file')} left the album. Nothing on the drive moved.` : ''}`);
    refreshLib();
  };

  const row = (f0) => {
    let f = f0;
    const line = h('div', { class: 'lab-row' });
    const kids = h('ul', { hidden: true });
    const turn = f.more ? h('button', { type: 'button', class: 'tree-turn', 'aria-expanded': 'false', 'aria-label': `Folders in ${f.name}`, onclick: async () => {
      if (!kids.children.length) {
        const r = await busy(turn, '…', () => guard(() => api('/api/folder-labels?path=' + encodeURIComponent(f.path))));
        if (!r) return;
        add(kids, ...r.folders.map(row));
      }
      kids.hidden = !kids.hidden;
      if (kids.hidden) open.delete(f.path); else open.add(f.path);
      turn.textContent = kids.hidden ? '▸' : '▾';
      turn.setAttribute('aria-expanded', String(!kids.hidden));
    } }, '▸') : h('span', { class: 'tree-turn' });
    const show = (now) => {
      f = now;
      const holds = [f.media ? plural(f.media, 'photo or video', 'photos and videos') : '', f.docs ? plural(f.docs, 'document') : ''].filter(Boolean).join(', ');
      const inside = (f.inside || []).filter((x) => x !== 'none');
      put(line, turn,
        h('span', { class: 'lab-name' }, h('b', {}, f.name),
          h('span', { class: 'small muted' }, f.closed ? 'won\'t open' : holds, inside.length ? `${holds ? ' · ' : ''}some inside are ${inside.join(' and ')}` : null)),
        f.to_check && !f.closed ? h('button', { type: 'button', class: 'lab-go small', onclick: () => goThrough(f, () => window.labelsPanel(box)) }, `Check the ${plural(f.to_check, 'folder')} inside`) : null,
        h('span', { class: 'lab-pick', role: 'radiogroup', 'aria-label': `What is ${f.name}?` },
          LABELS.map(([key, name, tip]) => h('button', { type: 'button', role: 'radio', class: `lab-${key}${f.label === key ? ' on' : ''}${f.own ? '' : ' same'}`,
            'aria-checked': String(f.label === key), title: tip, onclick: () => say(f, key) }, name))));
    };
    rows.set(f.path, show);
    show(f);
    return h('li', { 'data-path': f.path }, line, kids);
  };

  put(box,
    h('p', { class: 'org-lead' }, 'Only family folders are in the album, in AI tags and in copies you hand down. Work and private folders stay on the drive exactly as they are.'),
    first.busy ? h('p', { class: 'small warn' }, first.busy) : null,
    h('div', { class: 'panel' },
      h('ul', { class: 'lab-key small' },
        h('li', {}, h('b', {}, 'Family: '), 'in the album.'),
        h('li', {}, h('b', {}, 'Work: '), 'stays out. You can add it, or folders inside it, whenever you like.'),
        h('li', {}, h('b', {}, 'Private: '), 'stays out, and is never offered for a scan or a copy. It\'s not a lock: anyone with this drive can still open the folder.')),
      first.folders.length ? put(tree, first.folders.map(row)) : h('p', { class: 'muted' }, 'There are no folders on this drive yet.'),
      h('label', { class: 'check-line lab-wait' }, wait, h('span', {}, 'New folders at the top of the drive wait until I say they\'re family'))));
};

// Go through the folders inside one, one at a time: what's in it, and is it for the family? Each answer is saved at once, so it can be
// stopped at any point; the folders without an answer wait. The ones that are family now are read together at the end.
async function goThrough(parent, done) {
  const r = await guard(() => api('/api/folder-labels/check?path=' + encodeURIComponent(parent.path)));
  if (!r || !r.folders.length) return;
  if (parent.label === 'family') {
    const how = await askHold(parent, r.folders.length);
    if (!how || (how === 'out' && !await guard(() => api('/api/folder-labels', { path: parent.path, hold_back: true })))) return;
  }
  const list = r.folders, answers = new Map();
  let at = 0, shown = 0;
  const bg = h('div', { class: 'lab-check', role: 'dialog', 'aria-modal': 'true', 'aria-label': `Check the folders in ${parent.name}`, tabindex: '-1' });
  const looks = new Map();  // the next folder is looked at while this one is on screen
  const look = (p) => { if (p && !looks.has(p)) looks.set(p, api('/api/folder-labels/look?path=' + encodeURIComponent(p)).catch(() => null)); return looks.get(p); };
  const finish = async () => {
    document.removeEventListener('keydown', keys, true);
    bg.remove();
    const yes = [...answers].filter(([, a]) => a === 'family').map(([p]) => p);
    refreshLib();
    if (yes.length) { const s = await guard(() => api('/api/folder-labels', { scan: yes })); if (s && s.scan.length) { showScan(S.drive, S.lib.name); return; } }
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
    }
    at += 1;
    draw();
  };
  const back = () => { if (at > 0 && !saving) { at -= 1; draw(); } };
  const keys = (e) => {
    if (!bg.isConnected || document.querySelector('.modal-bg')) return;
    const k = e.key.toLowerCase();
    const act = { f: () => answer('family'), w: () => answer('work'), p: () => answer('private'), arrowright: () => answer(null), arrowleft: back, escape: finish }[k];
    if (!act || e.ctrlKey || e.metaKey || e.altKey) return;
    e.preventDefault(); e.stopPropagation(); act();
  };
  const draw = async () => {
    const path = list[at], turn = ++shown;
    const head = h('div', { class: 'lab-check-head' },
      h('span', { class: 'muted' }, path ? `${parent.name} · folder ${at + 1} of ${list.length}` : `${parent.name} · all gone through`),
      h('button', { type: 'button', onclick: finish }, path ? 'Stop for now' : 'Done'));
    const bar = h('div', { class: 'bar progress' }, h('i', { style: { width: `${Math.round(100 * at / list.length)}%` } }));
    if (!path) {
      const n = (k) => [...answers.values()].filter((a) => a === k).length;
      const left = list.length - answers.size;
      put(bg, h('div', { class: 'lab-check-in' }, head, bar, h('div', { class: 'lab-check-end' }, h('h2', {}, 'That was the last one'),
        h('p', {}, `${n('family')} family, ${n('work')} work, ${n('private')} private${left ? `, and ${left} without an answer` : ''}.`),
        n('family') ? h('p', { class: 'muted' }, 'Next, the family folders are read, so their photos show up in the album.') : null,
        h('div', { class: 'row' }, h('button', { onclick: back }, 'Back'), h('button', { class: 'primary', onclick: finish }, n('family') ? 'Add them to the album' : 'Done')))));
      bg.focus();
      return;
    }
    const name = path.split('/').pop(), was = answers.get(path);
    const body = h('div', { class: 'lab-check-body' }, h('p', { class: 'muted' }, 'Looking inside…'));
    put(bg, h('div', { class: 'lab-check-in' }, head, bar, h('h2', {}, name), body,
      h('div', { class: 'lab-check-ask' }, h('b', {}, 'Is this for the family?'),
        h('div', { class: 'row' }, LABELS.map(([key, label, tip]) => h('button', { class: `lab-a-${key}${was === key ? ' on' : ''}`, title: tip, onclick: () => answer(key) },
          key === 'family' ? 'Yes, family' : `No, ${label.toLowerCase()}`, h('kbd', {}, label[0])))),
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
      h('p', {}, `${plural(n, 'folder')} in here ${n === 1 ? 'is' : 'are'} in the album already. Should ${n === 1 ? 'it' : 'they'} leave until you've answered?`),
      h('p', { class: 'muted' }, 'Leaving them out is safer when there may be private papers among them. No file moves.')),
    (close) => [h('button', { onclick: () => { said = 'in'; close(); } }, 'Keep them in for now'),
      h('button', { class: 'primary', onclick: () => { said = 'out'; close(); } }, 'Leave them out until I answer')], '', () => done(said));
  });
}

function labelSure(f, label) {
  return new Promise((done) => {
    let said = false;
    const finish = (v) => { if (!said) { said = true; done(v); } };
    modal(`Take “${f.name}” out of the album?`, h('div', {},
      h('p', {}, 'Its photos leave the album, search and AI tags, and won\'t go into copies.'),
      h('p', { class: 'muted' }, 'The files stay where they are. Names, tags and stories you added are kept, and come back if you make it family again.')),
    (close) => [h('button', { onclick: () => { finish(false); close(); } }, 'Cancel'),
      h('button', { class: 'primary', onclick: () => { finish(true); close(); } }, label === 'private' ? 'Mark as private' : 'Mark as work')], '', () => finish(false));
  });
}
