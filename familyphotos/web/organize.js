'use strict';
/* Manage › Organize folders (reorganize.py): pick a folder layout, preview every move, then move the files
   as a job with a progress bar. Nothing is copied or deleted, names never overwrite each other, and each
   run can be undone from this page. */

const ORG = { info: null, preview: null };

window.organizeCardStatus = (m) => {
  if (m.organize == null) return 'Pick a folder layout';
  return m.organize ? `${plural(m.organize, 'new photo')} to file` : 'All filed';
};

function orgRadio(name, value, checked, label, extra) {
  const id = `org-${name}-${value}`;
  return h('label', { class: 'org-choice', for: id },
    h('input', { type: 'radio', name, value, id, checked }),
    h('span', {}, label, extra || null));
}

window.organizePanel = async function organizePanel(box) {
  put(box, h('div', { class: 'muted small' }, 'Loading…'));
  const info = await guard(() => api('/api/reorganize'));
  if (!info) return;
  ORG.info = info;
  const o = { ...info.options };
  // "Organize these into folders" after an import from a phone: just the photos in that folder
  const preset = window.ORG_PRESET;
  window.ORG_PRESET = null;
  if (preset && preset.folder) {
    o.scope = 'folder';
    o.folder = preset.folder;
    if (!info.folders.includes(preset.folder)) info.folders = [preset.folder, ...info.folders];
  }
  const layoutCards = h('div', { class: 'org-layouts' }, info.layouts.map((l) => h('label', { class: 'org-layout', 'data-layout': l.key },
    h('input', { type: 'radio', name: 'org-layout', value: l.key, checked: o.layout === l.key }),
    h('span', { class: 'org-layout-text' },
      h('b', {}, l.title), h('span', { class: 'small muted' }, l.blurb), h('code', { class: 'org-example small' }, l.example)))));
  const dest = h('input', { type: 'text', class: 'org-dest', value: o.dest, spellcheck: 'false', 'aria-label': 'Folder to put them in' });
  const folderPick = h('select', { class: 'org-folder', 'aria-label': 'Folder' },
    info.folders.map((f) => h('option', { value: f, selected: f === o.folder }, f)));
  const scope = h('div', { class: 'org-scope' },
    orgRadio('org-scope', 'outside', o.scope === 'outside', 'Only photos that aren\'t in that folder yet',
      h('span', { class: 'small muted' }, ' (new photos; what\'s already filed stays put)')),
    orgRadio('org-scope', 'all', o.scope === 'all', 'Every photo and video, including ones already filed'),
    info.folders.length ? orgRadio('org-scope', 'folder', o.scope === 'folder', 'Only the photos in ', folderPick) : null);
  const videos = h('input', { type: 'checkbox', checked: o.videos === 'separate' });
  const names = h('input', { type: 'checkbox', checked: o.names === 'date' });
  const out = h('div', { class: 'org-preview' });
  const runsBox = h('div', { class: 'org-runs' });

  const options = () => ({
    layout: (box.querySelector('input[name=org-layout]:checked') || {}).value || 'year_month',
    dest: dest.value,
    scope: (box.querySelector('input[name=org-scope]:checked') || {}).value || 'outside',
    folder: folderPick.value || '',
    videos: videos.checked ? 'separate' : 'together',
    names: names.checked ? 'date' : 'keep',
  });
  // a changed option makes the preview out of date
  box.addEventListener('change', () => { if (ORG.preview) { ORG.preview = null; put(out, h('p', { class: 'small muted' }, 'Options changed. Preview again to see the moves.')); } });
  dest.addEventListener('input', () => { if (ORG.preview) { ORG.preview = null; put(out); } });

  const previewBtn = h('button', { class: 'primary org-go', onclick: async (e) => {
    const p = await busy(e.currentTarget, 'Working it out…', () => guard(() => api('/api/reorganize/preview', { options: options() })));
    if (!p) return;
    ORG.preview = p;
    showPreview(out, p, () => window.organizePanel(box));
  } }, 'Preview the moves');

  put(box,
    h('p', {}, 'Move your photos and videos into one tidy folder layout, now and whenever you add new ones. ',
      'You see every move before anything changes. Files are only moved on this drive, never copied or deleted, and you can undo it here.'),
    info.cant ? h('p', { class: 'org-cant' }, info.cant, ' You can still preview a layout.') : null,
    info.busy ? h('p', { class: 'org-cant' }, info.busy) : null,
    preset && preset.folder ? h('p', { class: 'org-waiting org-preset' }, `Only the photos you just imported (in ${preset.folder}) are picked. Pick a layout and press Preview the moves.`) : null,
    !info.first_time && info.waiting ? h('p', { class: 'org-waiting' },
      `${plural(info.waiting, 'photo or video', 'photos and videos')} ${info.waiting === 1 ? 'is' : 'are'} outside ${info.options.dest} since you last organized. Preview to file ${info.waiting === 1 ? 'it' : 'them'} the same way.`) : null,
    h('h3', {}, '1. Pick a layout'),
    layoutCards,
    h('h3', {}, '2. Where and which'),
    h('label', { class: 'org-dest-row' }, h('span', {}, 'Put them in the folder '), dest, h('span', { class: 'small muted' }, ' at the top of this drive')),
    scope,
    h('label', { class: 'check-line' }, videos, ' Put videos in their own Videos folder'),
    h('label', { class: 'check-line' }, names, ' Start file names with the date they were taken (2009-07-04 IMG_1234.jpg)'),
    h('p', { class: 'small muted' }, 'Photos without a sure date go to "Date unknown", inside a folder named like the one they came from. ',
      'Archived and hidden photos, documents and the _PhotoLibrary folder are never moved. Editing files next to a photo (.xmp, .aae, RAW) move with it.'),
    h('div', { class: 'row' }, previewBtn),
    out,
    runsBox);
  drawRuns(runsBox, info.runs, () => window.organizePanel(box));
  if (info.job && ['working', 'paused', 'waiting', 'stopping'].includes(info.job.state)) orgProgress(info.job.undo, () => window.organizePanel(box));
};

function orgTree(tree) {
  return h('ul', { class: 'org-tree' }, tree.slice(0, 200).map((t) => t.children.length
    ? h('li', {}, h('details', {}, h('summary', {}, h('b', {}, t.name), h('span', { class: 'muted small' }, ` ${t.count.toLocaleString()}`)),
      h('ul', {}, t.children.slice(0, 200).map((c) => h('li', {}, c.name, h('span', { class: 'muted small' }, ` ${c.count.toLocaleString()}`))))))
    : h('li', {}, h('b', {}, t.name), h('span', { class: 'muted small' }, ` ${t.count.toLocaleString()}`))));
}

function showPreview(out, p, reload) {
  if (!p.count) {
    put(out, h('p', { class: 'org-none' }, p.considered
      ? `All ${plural(p.considered, 'photo')} are where this layout puts them already. Nothing to move.`
      : 'No photos to move with these options.'));
    return;
  }
  const dest = p.options.dest;
  const list = h('div', { class: 'org-moves' }, p.moves.map((m) => h('div', { class: 'org-move' },
    m.thumb ? h('img', { src: thumbSrc(m.id, m.thumb), alt: '', loading: 'lazy' }) : h('span', { class: 'fd-noimg' }),
    h('div', { class: 'org-move-text' },
      h('div', { class: 'small muted org-from', title: m.from }, m.from),
      h('div', { class: 'org-to', title: m.to }, '→ ', m.to)))));
  put(out,
    h('h3', {}, '3. Check the moves'),
    h('p', { class: 'org-sum' }, `${plural(p.count, 'file')} move into ${plural(p.folders, 'folder')} inside ${dest}`,
      p.unchanged ? `; ${p.unchanged.toLocaleString()} ${p.unchanged === 1 ? 'is' : 'are'} in the right place already` : '', '.'),
    h('ul', { class: 'small' },
      p.renamed ? h('li', {}, `${plural(p.renamed, 'file')} would land on a name that's taken, so ${p.renamed === 1 ? 'it gets' : 'they get'} " (2)" added. Nothing is ever overwritten.`) : null,
      p.sidecars ? h('li', {}, `${plural(p.sidecars, 'editing file')} (.xmp, .aae, RAW) move${p.sidecars === 1 ? 's' : ''} along with ${p.sidecars === 1 ? 'its photo' : 'their photos'}.`) : null,
      p.skipped_count ? h('li', {}, `${plural(p.skipped_count, 'file')} stay${p.skipped_count === 1 ? 's' : ''} where ${p.skipped_count === 1 ? 'it is' : 'they are'}: ${p.skipped[0].why}`) : null,
      h('li', {}, 'Tags, people, events, stories and duplicates stay linked. Folders left empty are removed.')),
    h('div', { class: 'org-cols' },
      h('div', {}, h('h4', {}, `New folders in ${dest}`), orgTree(p.tree)),
      h('div', {}, h('h4', {}, p.count > p.moves.length ? `The first ${p.moves.length.toLocaleString()} moves` : 'Every move'), list)),
    p.cant ? h('p', { class: 'org-cant' }, p.cant) : h('div', { class: 'row' },
      h('button', { class: 'primary org-apply', onclick: () => confirmMoves(p, reload) }, `Move ${plural(p.count, 'file')}…`)));
}

function confirmMoves(p, reload) {
  modal(`Move ${plural(p.count, 'file')}?`, h('div', {},
    h('p', {}, `The files move into ${p.options.dest} on this drive, as shown in the preview. Nothing is copied or deleted.`),
    h('p', { class: 'small muted' }, 'A list of every move is kept in _PhotoLibrary\\plans, and Undo on this page puts each file back where it was. You can pause or stop it while it runs.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/reorganize/apply', { run: p.run, confirm: true })));
    if (!st) return;
    close();
    ORG.preview = null;
    orgProgress(false, reload);
  } }, 'Move the files')]);
}

function drawRuns(el, runs, reload) {
  const live = runs.filter((r) => r.moved);
  if (!live.length) { put(el); return; }
  put(el, h('h3', {}, 'Earlier reorganizing'), live.map((r) => h('div', { class: 'org-run' },
    h('b', {}, fmtDate(r.made, true)),
    h('span', { class: 'muted small' }, ` ${r.layout} into ${r.dest} · ${plural(r.moved, 'file')} moved`),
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
    toast(`${undo ? 'Put back' : 'Moved'} ${plural(st.moved, 'file')}.`
      + (st.errors.length ? ` ${plural(st.errors.length, 'file')} stayed where ${st.errors.length === 1 ? 'it was' : 'they were'}: ${st.errors[0].error}` : '')
      + (st.state === 'stopped' ? ' Stopped before the end; Undo still puts back what was moved.' : ''), st.error_id ? { errorId: st.error_id } : undefined);
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    if (after) after(st);
  };
  tick();
}
