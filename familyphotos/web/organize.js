'use strict';
/* Manage › Folders › Sort photos (reorganize.py; the internal key stays `organize`): pick how the folders should look,
   fine-tune, preview every move with the photos in front, then move the files as a job with a progress bar.
   Nothing is copied or deleted, names never overwrite each other, and each run can be undone from this page. */

const ORG = { info: null, preview: null };

window.organizeCardStatus = (m) => {
  if (toMove(m)) return `${plural(toMove(m), 'photo')} to move`;
  if (m.organize == null) return 'Select how folders look';
  return m.organize ? `${plural(m.organize, 'photo')} not sorted yet` : 'All sorted';
};

const ORG_SAFETY = 'Photos you import later are sorted the same way. Archived and hidden photos, documents and Hand-Down Drive\'s own folder are never moved. '
  + 'Names, tags and stories stay with each photo.';

// one plain line per layout; the longer rules (person, place) sit in a hover
const ORG_LINES = {
  year_month: 'A folder for each year, with the months inside.',
  year_event: 'A folder for each day out or trip, named like in Events.',
  year_folder: 'Into years, keeping the folder names you have.',
  year: 'Just one folder for each year.',
  person: 'A folder for each named person.',
  place: 'A folder for each place tagged.',
  custom: 'Such as place, then year, then month.',
};
const ORG_TIPS = { person: true, place: true };
const ORG_MONTHS = [['name', 'July'], ['number', '07'], ['legacy', '2009-07 July']];
const ORG_MONTH_LAYOUTS = ['year_month', 'year_event'];
const ORG_LEVELS = [['place', 'Place'], ['year', 'Year'], ['month', 'Month'], ['event', 'Event'], ['person', 'Person'], ['people', 'With or without people'], ['folder', 'Folder it was in']];

// The example folders of a layout, as a list of folder names (the file name is added when drawn). Worked out
// here so the cards follow the month style and decades options as they change.
function orgExample(layout, months, decades, levels) {
  const year = '2009';
  const month = { name: 'July', number: '07', legacy: '2009-07 July' }[months] || 'July';
  const day = { name: 'July 4 Lake trip', number: '07-04 Lake trip', legacy: '2009-07-04 Lake trip' }[months] || 'July 4 Lake trip';
  const fromServer = () => {
    const l = ((ORG.info && ORG.info.layouts) || []).find((x) => x.key === layout);
    const parts = l && l.example ? l.example.split('/') : [];
    return parts.length > 1 ? parts.slice(0, -1) : null;
  };
  let parts = layout === 'custom' ? levels.flatMap((l) => ({ place: ['USA', 'Maine'], year: [year], month: [month], event: [day], person: ['Alex'], people: ['With people'], folder: ['Lake trip'] }[l])) : {
    year_month: [year, month],
    year_event: [year, day],
    year_folder: [year, 'Lake trip'],
    year: [year],
    person: fromServer() || ['Alex', year],
    place: fromServer() || ['USA', 'Maine', year],
  }[layout] || [year];
  if (decades) {
    const i = parts.indexOf(year);
    if (i >= 0) parts = [...parts.slice(0, i), `${year.slice(0, 3)}0s`, ...parts.slice(i)];
  }
  return parts;
}

// a little folder tree: one line per level, indented, the photo at the bottom
function orgMiniTree(parts) {
  const path = [...parts, 'IMG_1234.jpg'].join('/');
  return h('div', { class: 'org-example', 'data-path': path, title: path, 'aria-label': `For example ${path.replace(/\//g, ' › ')}` },
    parts.map((p, i) => h('div', { class: 'org-tl', style: { '--lvl': i } }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('span', { class: 'org-tn' }, p))),
    h('div', { class: 'org-tl org-tl-file', style: { '--lvl': parts.length } }, h('span', { class: 'org-pic', 'aria-hidden': 'true' }), h('span', { class: 'org-tn' }, 'IMG_1234.jpg')));
}

function orgRadio(name, value, checked, label, extra) {
  const id = `org-${name}-${value}`;
  return h('label', { class: 'org-choice', for: id },
    h('input', { type: 'radio', name, value, id, checked }),
    h('span', {}, label, extra || null));
}

function orgCheck(cls, checked, label, tip) {
  return h('label', { class: 'org-opt check-line' }, h('input', { type: 'checkbox', class: cls, checked }), h('span', {}, label), tip ? infoTip(tip) : null);
}

window.organizePanel = async function organizePanel(box) {
  put(box, h('div', { class: 'muted small' }, 'Loading…'));
  const info = await guard(() => api('/api/reorganize'));
  if (!info) { couldntLoad(box, () => window.organizePanel(box)); return; }
  ORG.info = info;
  const within = window.ORG_PRESET || '';  // only inside one folder, asked for on the Folders page
  window.ORG_PRESET = null;
  ORG.preview = null;
  const o = { months: 'name', decades: false, undated: 'folder', videos: 'together', names: 'keep', ...info.options };
  if (!ORG_MONTHS.some(([k]) => k === o.months)) o.months = 'name';
  // -- step 1: the layouts, each as a small folder tree
  const trees = {};
  const layoutCards = h('div', { class: 'org-layouts', role: 'radiogroup', 'aria-label': 'How the folders look' }, info.layouts.map((l) => {
    trees[l.key] = h('div', { class: 'org-tree-box' });
    return h('label', { class: 'org-layout', 'data-layout': l.key },
      h('span', { class: 'org-layout-head' },
        h('input', { type: 'radio', name: 'org-layout', value: l.key, checked: o.layout === l.key }),
        h('b', {}, l.title),
        ORG_TIPS[l.key] && l.blurb ? infoTip(l.blurb) : null),
      h('span', { class: 'small muted org-line' }, ORG_LINES[l.key] || l.blurb),
      trees[l.key]);
  }));

  // -- "Your own order": what the folders are named after, from the outside in
  let levels = (o.levels || ['place', 'year', 'month']).slice();
  const levelRow = h('div', { class: 'org-levels', role: 'group', 'aria-label': 'Your own order' });
  const drawLevels = () => {
    const free = ORG_LEVELS.filter(([k]) => !levels.includes(k));
    const change = (next) => { levels = next; drawLevels(); drawExamples(); stale(); };
    put(levelRow, levels.map((l, i) => [i ? h('span', { class: 'muted', 'aria-hidden': 'true' }, '›') : null, h('span', { class: 'org-level' },
      i ? h('button', { type: 'button', title: `Put ${ORG_LEVELS.find(([k]) => k === l)[1]} before ${ORG_LEVELS.find(([k]) => k === levels[i - 1])[1]}`, 'aria-label': `Put ${ORG_LEVELS.find(([k]) => k === l)[1]} before ${ORG_LEVELS.find(([k]) => k === levels[i - 1])[1]}`, onclick: () => { const n = levels.slice(); [n[i - 1], n[i]] = [n[i], n[i - 1]]; change(n); } }, '‹') : null,
      h('b', {}, ORG_LEVELS.find(([k]) => k === l)[1]),
      levels.length > 1 ? h('button', { type: 'button', 'aria-label': `Leave out ${ORG_LEVELS.find(([k]) => k === l)[1]}`, onclick: () => change(levels.filter((x) => x !== l)) }, '×') : null)]),
    free.length ? h('select', { 'aria-label': 'Add a folder inside', onchange: (e) => { e.stopPropagation(); change([...levels, e.target.value]); } }, h('option', { value: '' }, '+ Add a folder inside'), free.map(([k, label]) => h('option', { value: k }, label))) : null);
  };

  // -- step 2: fine-tune
  const monthSeg = h('div', { class: 'org-seg', role: 'radiogroup', 'aria-label': 'Month folder names' },
    ORG_MONTHS.map(([k, label]) => h('label', { class: 'org-seg-opt' },
      h('input', { type: 'radio', name: 'org-months', value: k, checked: o.months === k }), h('span', {}, label))));
  const monthRow = h('div', { class: 'org-opt org-months-row' },
    h('span', { class: 'org-opt-label' }, 'Month folders'), monthSeg,
    infoTip('Numbers keep the months in order.'));
  const decades = orgCheck('org-decades', !!o.decades, 'Group years into decades (1990s › 1994)',
    'Handy when you have many years.');
  const together = orgCheck('org-together', o.videos !== 'separate', 'Keep photos and videos together',
    'Untick this to give videos a folder of their own.');
  const undated = h('div', { class: 'org-opt org-undated' },
    h('span', { class: 'org-opt-label' }, 'Photos without a sure date', infoTip('Inside "Date unknown", they stay in a folder with the name they came from.')),
    h('div', { class: 'org-inline' },
      orgRadio('org-undated', 'folder', o.undated !== 'stay', 'Put them in "Date unknown"'),
      orgRadio('org-undated', 'stay', o.undated === 'stay', 'Leave them where they are')));
  const work = orgCheck('org-work', o.work !== 'move', 'Leave work and project folders alone',
    'These are photos next to documents or programs. Untick this to sort them too.');
  // folders that are never touched, at any depth: a tick counts at once, also for photos that are sorted by themselves
  let marks = { keep: info.never_move || [], loose: o.loose || [] };
  const keepBox = h('div', { class: 'org-keeps' });
  const keepNote = h('p', { class: 'small muted', role: 'status' });
  const drawKeep = async () => {
    if (keepBox.children.length) return;
    put(keepBox, h('p', { class: 'small muted' }, 'Opening your folders…'));
    const r = S.drive ? await guard(() => api('/api/folders/quick?volume_id=' + encodeURIComponent(S.drive.volume_id))) : null;
    if (!r) { put(keepBox); keep.open = false; return; }
    const tree = folderTree(S.drive.volume_id, { first: r.folders, picked: { take: marks.keep, skip: marks.loose.filter((f) => f.includes('/')) }, all: false });
    tree.onchange = () => {
      const p = tree.picked();
      const has = new Set(p.take.map((f) => f.toLowerCase()));
      marks = { keep: p.take, loose: [...r.folders.map((f) => f.path).filter((f) => !has.has(f.toLowerCase())), ...p.skip] };
      stale();
      const mine = marks;
      saveInTurn('Saving the folders that are never touched', async () => {
        await api('/api/reorganize/never', mine);
        put(keepNote, 'Saved. Photos you import later follow it too.');
        return true;
      });
    };
    put(keepBox, tree.el);
  };
  const keep = info.folders.length ? h('details', { class: 'org-opt org-keep-row', ontoggle: () => { if (keep.open) drawKeep(); } },
    h('summary', {}, 'Folders that are never touched', infoTip('Nothing moves in or out of these. You can still see and search the photos.')),
    keepBox, keepNote) : null;
  if (keep && marks.keep.length) keep.open = true;
  const names = orgCheck('org-names', o.names === 'date', 'Start file names with the date',
    'For example 2009-07-04 IMG_1234.jpg.');
  const dest = h('input', { type: 'text', class: 'org-dest', value: o.dest, spellcheck: 'false', 'aria-label': 'Folder to put them in' });
  const folderPick = h('select', { class: 'org-folder', 'aria-label': 'Folder' },
    info.folders.map((f) => h('option', { value: f, selected: f === o.folder }, f)));
  const scope = h('div', { class: 'org-scope', role: 'radiogroup', 'aria-label': 'Which photos' },
    orgRadio('org-scope', 'all', true, 'Every photo, so all your folders match'),
    info.folders.length ? orgRadio('org-scope', 'folder', false, 'Only the photos in ', folderPick) : null);
  const more = h('details', { class: 'org-more' },
    h('summary', {}, 'More options'),
    h('label', { class: 'org-opt org-dest-row' }, h('span', { class: 'org-opt-label' }, 'Main folder'), dest,
      infoTip('At the top of the drive. The app makes it if it isn\'t there.')),
    h('div', { class: 'org-opt org-scope-row' }, h('span', { class: 'org-opt-label' }, 'Which photos'), scope),
    names);

  const out = h('div', { class: 'org-preview', 'aria-live': 'polite' });
  const runsBox = h('div', { class: 'org-runs' });

  const val = (name, dflt) => (box.querySelector(`input[name=${name}]:checked`) || {}).value || dflt;
  const options = () => ({
    levels,
    within,
    layout: val('org-layout', 'year_month'),
    dest: dest.value,
    scope: val('org-scope', 'all'),
    folder: folderPick.value || '',
    videos: box.querySelector('.org-together').checked ? 'together' : 'separate',
    names: box.querySelector('.org-names').checked ? 'date' : 'keep',
    months: val('org-months', 'name'),
    decades: box.querySelector('.org-decades').checked,
    undated: val('org-undated', 'folder'),
    keep: marks.keep,
    loose: marks.loose,
    work: box.querySelector('.org-work').checked ? 'stay' : 'move',
  });
  const drawExamples = () => {
    const op = options();
    for (const [k, el] of Object.entries(trees)) put(el, orgMiniTree(orgExample(k, op.months, op.decades, levels)));
    monthRow.hidden = !(op.layout === 'custom' ? levels.some((l) => l === 'month' || l === 'event') : ORG_MONTH_LAYOUTS.includes(op.layout));
    levelRow.hidden = op.layout !== 'custom';
  };
  // a changed option makes the preview out of date
  const stale = () => { if (ORG.preview) { ORG.preview = null; put(out, h('p', { class: 'small muted org-stale' }, 'Options changed. Preview again to see the moves.')); } };
  box.addEventListener('change', (e) => { if (e.target.closest('.org-runs, .org-keeps')) return; drawExamples(); stale(); });
  dest.addEventListener('input', () => { if (ORG.preview) { ORG.preview = null; put(out); } });

  const previewBtn = h('button', { class: 'primary org-go', onclick: async (e) => {
    const p = await busy(e.currentTarget, 'Working it out…', () => guard(() => api('/api/reorganize/preview', { options: options() })));
    if (!p) return;
    ORG.preview = p;
    showPreview(out, p, () => window.organizePanel(box));
    out.scrollIntoView({ block: 'start', behavior: 'smooth' });
  } }, 'Preview the moves');
  enterPresses(previewBtn, dest);

  // folders left from another way of sorting (or a sort that was stopped): counted a moment later, it looks at every photo
  const old = h('p', { class: 'org-waiting org-old', hidden: true });
  if (!info.first_time && !info.cant) {
    api('/api/reorganize/check').then((r) => {
      if (!r.out_of_place) return;
      put(old, h('b', {}, `${plural(r.out_of_place, 'photo')}`), ` ${r.out_of_place === 1 ? 'isn\'t' : 'aren\'t'} in the folders you selected last. Preview to make them all match.`);
      old.hidden = false;
    }).catch(() => {});
  }
  const step = (n, title, ...kids) => h('section', { class: 'org-step' }, h('h3', { class: 'org-step-h' }, h('span', { class: 'org-num', 'aria-hidden': 'true' }, n), title), ...kids);
  put(box,
    h('p', { class: 'org-lead' }, within ? `Only the photos in “${within.split('/').join(' › ')}” move, and they stay inside it.` : 'Put your photos and videos into tidy folders. You see every move first.', infoTip(ORG_SAFETY)),
    within ? h('p', {}, h('button', { class: 'link', onclick: () => window.organizePanel(box) }, 'Sort all your photos instead')) : null,
    info.cant ? h('p', { class: 'org-cant' }, info.cant, ' You can still preview.') : null,
    info.busy ? h('p', { class: 'org-cant' }, info.busy) : null,
    waitingMoves(info.held, () => window.organizePanel(box)),
    old,
    step(1, within ? `How should the folders inside “${within.split('/').pop()}” look?` : 'How should your folders look?', layoutCards, levelRow),
    step(2, 'Fine-tune', h('div', { class: 'org-opts' }, monthRow, decades, together, keep, work, undated, more)),
    step(3, 'Check the moves', h('div', { class: 'row' }, previewBtn), out),
    runsBox);
  drawLevels();
  if (within) { more.hidden = true; if (keep) keep.hidden = true; old.remove(); }
  drawExamples();
  drawRuns(runsBox, info.runs, () => window.organizePanel(box));
  if (info.job && ['working', 'paused', 'waiting', 'stopping'].includes(info.job.state)) orgProgress(info.job.undo, () => window.organizePanel(box));
};

// thumbnails for each new folder: from the server when it sends them, otherwise from the first moves
function orgThumbs(p) {
  const dest = p.options.dest.toLowerCase() + '/';
  const top = new Map();
  for (const m of p.moves) {
    if (!m.thumb) continue;
    const rel = m.to.toLowerCase().startsWith(dest) ? m.to.slice(dest.length) : m.to;
    const parts = rel.split('/').slice(0, -1);
    const k1 = parts[0] || '(top)';
    const t = top.get(k1) || { thumbs: [], kids: new Map() };
    top.set(k1, t);
    if (m.thumb && t.thumbs.length < 4) t.thumbs.push({ id: m.id, thumb: m.thumb });
    if (parts[1]) {
      const c = t.kids.get(parts[1]) || [];
      t.kids.set(parts[1], c);
      if (c.length < 3) c.push({ id: m.id, thumb: m.thumb });
    }
  }
  return top;
}

const orgImg = (t) => h('img', { src: thumbSrc(t.id, t.thumb), alt: '', loading: 'lazy', onerror: (e) => e.currentTarget.remove() });

function orgFolders(p, reload) {
  const known = orgThumbs(p);
  const MAX = 120;
  const cards = p.tree.slice(0, MAX).map((t) => {
    const k = known.get(t.name) || { thumbs: [], kids: new Map() };
    const thumbs = (t.thumbs && t.thumbs.length ? t.thumbs : k.thumbs).filter((x) => x.thumb).slice(0, 4);
    const kids = t.children || [];
    const kidRow = (c) => {
      const ct = (c.thumbs && c.thumbs.length ? c.thumbs : k.kids.get(c.name) || []).filter((x) => x.thumb).slice(0, 3);
      return h('li', { class: 'org-sub' }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('span', { class: 'org-sub-name', title: c.name }, c.name),
        h('span', { class: 'muted small org-n' }, c.count.toLocaleString()), h('span', { class: 'org-sub-thumbs' }, ct.map(orgImg)));
    };
    return h('div', { class: 'org-fcard' },
      h('div', { class: `org-fthumbs n${thumbs.length}` }, thumbs.length ? thumbs.map(orgImg) : h('span', { class: 'org-fic big', 'aria-hidden': 'true' })),
      h('div', { class: 'org-fhead' }, h('span', { class: 'org-fic', 'aria-hidden': 'true' }), h('b', { class: 'org-fname', title: t.name }, t.name),
        h('span', { class: 'muted small org-n' }, plural(t.count, 'file'))),
      kids.length ? h('ul', { class: 'org-subs' }, kids.slice(0, 6).map(kidRow),
        kids.length > 6 ? h('li', {}, h('details', {}, h('summary', { class: 'small' }, `${kids.length - 6} more folders`), h('ul', { class: 'org-subs' }, kids.slice(6, 300).map(kidRow)))) : null) : null,
      p.cant ? null : h('button', { class: 'link org-elsewhere', onclick: async (e) => {  // "No people" › the house folder, instead of where the preview puts them
        const r = await busy(e.currentTarget, 'Selecting…', () => guard(() => api(`/api/reorganize/group?run=${encodeURIComponent(p.run)}&top=${encodeURIComponent(t.name)}`)));
        if (r) window.moveToFolder({ ids: r.ids }, { after: reload });
      } }, 'Move these to another folder…'));
  });
  return h('div', { class: 'org-folders' }, cards,
    p.tree.length > MAX ? h('p', { class: 'small muted' }, `…and ${(p.tree.length - MAX).toLocaleString()} more folders.`) : null);
}

function showPreview(out, p, reload) {
  if (!p.count) {
    put(out, h('p', { class: 'org-none' }, p.left_work
      ? `Nothing to move. ${plural(p.left_work, 'photo stays', 'photos stay')} with the documents or programs in the same folder.`
      : p.left_own && p.left_own === p.considered ? `Nothing to move. ${plural(p.left_own, 'photo stays', 'photos stay')} where you put ${p.left_own === 1 ? 'it' : 'them'}.`
      : p.left_kept ? `Nothing to move. ${plural(p.left_kept, 'file stays', 'files stay')} in the folders that are never touched.`
      : p.considered
      ? `Nothing to move. ${p.considered === 1 ? 'Your photo is' : `All ${plural(p.considered, 'photo')} are`} in the right place already.`
      : 'No photos to move with these options.'));
    return;
  }
  const dest = p.options.dest;
  const list = h('div', { class: 'org-moves' }, p.moves.map((m) => h('div', { class: 'org-move' },
    m.thumb ? h('img', { src: thumbSrc(m.id, m.thumb), alt: '', loading: 'lazy' }) : h('span', { class: 'fd-noimg' }),
    h('div', { class: 'org-move-text' },
      h('div', { class: 'small muted org-from', title: m.from }, m.from),
      h('div', { class: 'org-to', title: m.to }, withIcon('arrowright', m.to))))));
  const one = (n, a, b) => (n === 1 ? a : b);
  const from = p.sources || [];
  const joins = p.joins || [];
  const notes = [
    from.length ? h('li', { class: 'org-sources' }, `The files come from ${from.slice(0, 4).map((s) => `${s.folder || 'the top of the drive'} (${s.count.toLocaleString()})`).join(', ')}${from.length > 4 ? '. ' : '.'}`,
      from.length > 4 ? h('details', {}, h('summary', {}, `See all ${from.length} folders`), h('ul', {}, from.map((s) => h('li', {}, `${s.folder || 'Top of the drive'}: ${plural(s.count, 'file')}`)))) : null) : null,
    joins.map((j) => h('li', { class: 'org-joins' }, orgJoins(j))),
    p.left_outside ? h('li', { class: 'org-left-outside' }, `${plural(p.left_outside, 'file')} stay${one(p.left_outside, 's', '')} in folders that aren't part of your library.`) : null,
    p.left_undated ? h('li', {}, `${plural(p.left_undated, 'photo')} without a sure date stay${one(p.left_undated, 's', '')} where ${one(p.left_undated, 'it is', 'they are')}.`) : null,
    p.left_own ? h('li', { class: 'org-left-own' }, `${plural(p.left_own, 'photo')} stay${one(p.left_own, 's', '')} where you put ${one(p.left_own, 'it', 'them')}: ${p.own_folders.slice(0, 5).join(', ')}${p.own_folders.length > 5 ? ' and more' : ''}.`) : null,
    p.not_looked ? h('li', { class: 'org-not-looked' }, `${plural(p.not_looked, 'photo')} ${one(p.not_looked, 'hasn\'t', 'haven\'t')} been checked for people yet, so ${one(p.not_looked, 'it goes', 'they go')} into the folders above that. To check ${one(p.not_looked, 'it', 'them')} first, filter Photos by “No people”.`) : null,
    p.left_kept ? h('li', { class: 'org-left-kept' }, `${plural(p.left_kept, 'file')} stay${one(p.left_kept, 's', '')} in the folders that are never touched: ${p.kept.slice(0, 5).join(', ')}${p.kept.length > 5 ? ' and more' : ''}.`) : null,
    p.left_work ? h('li', { class: 'org-left-work' }, `${plural(p.left_work, 'photo')} stay${one(p.left_work, 's', '')} with the documents or programs in the same folder. `,
      p.work_folders.length ? h('details', {}, h('summary', {}, 'See the folders'), h('ul', {}, p.work_folders.map((f) => h('li', {}, f || 'Top of the drive')))) : null) : null,
    p.renamed ? h('li', {}, `${plural(p.renamed, 'file gets', 'files get')} " (2)" added, because another file has that name. Nothing is ever overwritten.`) : null,
    p.sidecars ? h('li', {}, `${plural(p.sidecars, 'editing file')} move${one(p.sidecars, 's', '')} along with ${one(p.sidecars, 'its photo', 'their photos')}.`) : null,
    p.skipped_count ? h('li', {}, `${plural(p.skipped_count, 'file')} stay${one(p.skipped_count, 's', '')} where ${one(p.skipped_count, 'it is', 'they are')}: ${p.skipped[0].why}`) : null,
  ].flat().filter(Boolean);
  const action = p.cant ? h('p', { class: 'org-cant' }, p.cant) : h('div', { class: 'row org-actions' },
    h('button', { class: 'primary org-apply', onclick: () => confirmMoves(p, reload) }, `Move ${plural(p.count, 'file')}…`));
  put(out,
    h('p', { class: 'org-sum' }, h('b', {}, `${plural(p.count, 'file')} move into ${plural(p.folders, 'folder')}`), ` inside ${dest}`,
      p.unchanged ? `; ${p.unchanged.toLocaleString()} ${one(p.unchanged, 'is', 'are')} in the right place already` : '', '.',
      infoTip('Folders left empty are removed.')),
    notes.length ? h('ul', { class: 'small org-notes' }, notes) : null,
    action,
    orgFolders(p, reload),
    h('details', { class: 'org-all' },
      h('summary', {}, p.count > p.moves.length ? `See the first ${p.moves.length.toLocaleString()} moves` : 'See every move'), list),
    p.count > 12 && !p.cant ? h('div', { class: 'row org-actions' },
      h('button', { class: 'primary', onclick: () => confirmMoves(p, reload) }, `Move ${plural(p.count, 'file')}…`)) : null);
}

// a folder photos go into that was there already, and isn't one of the library's folders
const orgJoins = (j) => `${j.folder} already holds ${plural(j.files, 'file')} that ${j.files === 1 ? 'isn\'t' : 'aren\'t'} in your library. ${j.files === 1 ? 'It stays' : 'They stay'} as ${j.files === 1 ? 'it is' : 'they are'}, and out of your library.`;

function confirmMoves(p, reload) {
  const joins = p.joins || [];
  modal(`Move ${plural(p.count, 'file')}?`, h('div', {},
    h('p', {}, `They go into ${p.options.dest}, as the preview shows. Nothing is deleted, and Undo on this page puts each file back.`),
    joins.map((j) => h('p', { class: 'org-joins' }, orgJoins(j))),
    joins.length ? h('p', { class: 'small' }, 'To use another folder, press Cancel and change Main folder under More options.') : null),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/reorganize/apply', { run: p.run, confirm: true, into_unticked: joins.length > 0 })));
    if (!st) return;
    close();
    ORG.preview = null;
    orgProgress(false, reload);
  } }, 'Move the files')]);
}

function drawRuns(el, runs, reload) {
  const live = runs.filter((r) => r.moved);
  if (!live.length) { put(el); return; }
  put(el, h('h3', {}, 'Earlier sorting'), live.map((r) => h('div', { class: 'org-run' },
    h('b', {}, fmtDate(r.made, true)),
    h('span', { class: 'muted small' }, ` ${r.by_hand ? `${plural(r.moved, 'photo')} moved to ${r.dest.split('/').join(' › ')}` : `${r.layout} into ${r.dest} · ${plural(r.moved, 'file')} moved`}`),
    h('span', { class: 'spacer' }),
    r.undone ? h('span', { class: 'muted small' }, 'Undone') : h('button', { onclick: () => {
      modal('Put these files back?', h('p', {}, `Move the ${plural(r.moved, 'file')} from ${fmtDate(r.made, true)} back to the folders they were in before? Files moved again since then stay where they are.`),
        (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
          const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/reorganize/undo', { run: r.run, confirm: true })));
          if (!st) return;
          close();
          orgProgress(true, reload);
        } }, 'Put them back')]);
    } }, 'Undo'))));
}

function orgProgress(undo, after) {
  const bar = h('i', { style: { width: '0%' } });
  const line = h('div', { class: 'small muted' }, 'Starting…');
  let stop;
  const close = modal(undo ? 'Putting files back' : 'Moving files', h('div', { class: 'del-progress' }, h('div', { class: 'bar big' }, bar), line),
    () => [stop = h('button', { onclick: async () => { stop.disabled = true; await api('/api/jobs/reorganize/stop', {}).catch(() => {}); } }, 'Stop')], 'sticky');
  const tick = async () => {
    const st = await api('/api/reorganize/job').catch(() => null);
    if (!st || st.state === 'none') { setTimeout(tick, 700); return; }
    const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
    bar.style.width = pct + '%';
    if (['working', 'paused', 'waiting', 'stopping'].includes(st.state)) {
      line.textContent = [`${Math.round(st.done).toLocaleString()} of ${Math.round(st.total).toLocaleString()}`, `${pct}%`,
        st.state === 'working' ? fmtEta(st.eta_seconds) : JOB_STATE[st.state]].filter(Boolean).join(' · ');
      setTimeout(tick, 400);
      return;
    }
    close();
    if (st.lost && st.lost.length) {
      modal('Some files need a look', h('div', {},
        h('p', {}, `${plural(st.lost.length, 'file')} that ${st.lost.length === 1 ? 'was' : 'were'} on the drive before can't be found where expected. ${undo ? 'Somebody may have moved or changed files meanwhile.' : 'If nobody else moved or changed files meanwhile, use Undo on this page.'}`),
        h('ul', { class: 'small org-lost' }, st.lost.slice(0, 50).map((f) => h('li', {}, f)))), (x) => [h('button', { onclick: x }, 'Close')]);
      if (after) after(st);
      return;
    }
    toast(`${undo ? 'Put back' : 'Moved'} ${plural(st.moved, 'file')}.`
      + (st.errors.length ? ` ${plural(st.errors.length, 'file')} stayed where ${st.errors.length === 1 ? 'it was' : 'they were'}: ${st.errors[0].error}` : '')
      + (st.checked && st.state === 'done' ? ` All ${plural(st.checked, 'file')} on the drive checked: nothing is missing.` : '')
      + (st.state === 'stopped' ? ' Stopped before the end; Undo still puts back what was moved.' : ''), st.error_id ? { errorId: st.error_id } : undefined);
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    if (after) after(st);
  };
  tick();
}
