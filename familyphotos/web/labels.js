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
