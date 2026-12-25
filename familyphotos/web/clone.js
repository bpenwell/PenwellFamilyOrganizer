'use strict';
/* Manage › Hand down a copy (clone.py): the last step of Manage. The library on another drive, for a family
   member: every photo, video, name, tag and story, plus the app. Anything else on this drive (tax papers, an old
   backup) is listed unticked with its size and only goes when it's picked. This drive is only read, nothing on
   the other drive is overwritten, hidden photos never go, and a stopped copy picks up where it left off.
   A copy made earlier can be brought up to date: only what's new goes onto it (clone_update.py). */

const CLONE = { info: null, pick: null, archive: false, extras: new Set(), resumed: null, news: {} };
const CLONE_ACTIVE = ['working', 'paused', 'waiting', 'stopping'];

window.cloneCardStatus = () => {
  const j = CLONE.info && CLONE.info.job;
  if (j && CLONE_ACTIVE.includes(j.state)) return `${{ check: 'Checking', add: 'Adding' }[j.phase] || 'Copying'} · ${j.total ? Math.round((100 * j.done) / j.total) : 0}%`;
  if (j && j.state === 'done' && j.missing) return `${plural(j.missing, 'file')} missing on ${j.label || j.target}`;
  if (j && j.state === 'done') return `Copy ${j.update ? 'up to date' : 'ready'} on ${j.label || j.target}`;
  return 'For a parent, a child, a cousin';
};

window.openClone = () => { S.view = 'manage'; S.tool = 'clone'; renderView(); };

// what's ticked: the library, archived photos, other folders
function clonePicked(est) {
  const others = est.others.filter((o) => CLONE.extras.has(o.name));
  const archived = CLONE.archive && est.archived;
  return { others, bytes: est.bytes + (archived ? est.archived_bytes : 0) + others.reduce((n, o) => n + o.bytes, 0),
    big: est.big + (archived ? est.archived_big : 0) + others.reduce((n, o) => n + o.big, 0) };
}
function cloneFits(t, bytes) {
  return t.free == null || t.free > bytes + 256e6;
}
const cloneFolder = (o) => (o.name === '.' ? 'Files at the top of the drive, in no folder' : o.in_library ? `Other files in ${o.name}` : o.name);
const cloneWhere = (t) => `${t.label || 'the drive'} (${t.letter})`;

// again: measure the drive afresh
window.clonePanel = async function clonePanel(box, { again } = {}) {
  put(box, h('div', { class: 'muted small' }, 'Looking for drives…'));
  const token = CLONE.token = {}; // only the newest drawing keeps asking
  const info = await guard(() => api(`/api/clone${again ? '?again=1' : ''}`));
  if (!info) { couldntLoad(box, () => window.clonePanel(box)); return; }
  CLONE.info = info;
  CLONE.news = {};
  const reload = (o) => window.clonePanel(box, o);
  const job = info.job;
  if (job && CLONE_ACTIVE.includes(job.state)) { put(box, cloneIntro(), cloneProgress(job, () => reload())); return; }
  if (!info.estimate) { setTimeout(() => { if (box.isConnected && CLONE.token === token) reload(); }, 500); return; } // the copy is just ending
  const draw = () => cloneDraw(box, CLONE.info, draw, reload);
  draw();
  // the drive is measured in the background: the sizes and the other folders come in when they're ready
  const poll = async () => {
    if (CLONE.token !== token || !box.isConnected || S.tool !== 'clone' || !CLONE.info.estimate.measuring) return;
    const r = await api('/api/clone').catch(() => null);
    if (CLONE.token !== token || !box.isConnected) return;
    if (r && r.estimate && !r.estimate.measuring && !document.querySelector('.modal')) { CLONE.info = r; draw(); return; }
    setTimeout(poll, 1000);
  };
  if (info.estimate.measuring) setTimeout(poll, 500);
};

function cloneDraw(box, info, draw, reload) {
  const est = info.estimate;
  const job = info.job;
  const usable = info.targets.filter((t) => !t.cant);
  if (CLONE.pick && !usable.some((t) => t.volume_id === CLONE.pick)) CLONE.pick = null;
  if (!CLONE.pick) {
    // a drive with files of its own is somebody's: it's only used when it's picked on purpose
    const first = usable.find((t) => t.resume) || usable.find((t) => !t.update && !(t.holds || []).length && cloneFits(t, clonePicked(est).bytes)) || usable.find((t) => t.update);
    CLONE.pick = first ? first.volume_id : null;
  }
  // picking up a copy starts with what was ticked for it
  const on = usable.find((t) => t.volume_id === CLONE.pick);
  if (on && on.resume && CLONE.resumed !== on.volume_id) {
    CLONE.resumed = on.volume_id;
    CLONE.archive = on.resume_with.archive;
    CLONE.extras = new Set(on.resume_with.extras);
  }
  if (!est.measuring && !est.failed) CLONE.extras = new Set(est.others.filter((o) => CLONE.extras.has(o.name)).map((o) => o.name));
  const sum = clonePicked(est);
  const upd = on && on.update ? on : null;
  if (upd) cloneNews(upd, draw);
  const tick = (id, on_, change, ...text) => {
    const box_ = h('input', { type: 'checkbox', id, checked: on_, onchange: () => { change(box_.checked); draw(); const again = document.getElementById(id); if (again) again.focus(); } });
    return h('label', { class: 'clone-opt' }, box_, h('span', {}, text));
  };
  const driveCards = info.targets.map((t) => {
    const fits = t.resume || t.update || cloneFits(t, sum.bytes);
    const off = !!t.cant || !fits;
    return h('label', { class: 'clone-drive' + (off ? ' off' : ''), 'data-volume': t.volume_id },
      h('input', { type: 'radio', name: 'clone-drive', value: t.volume_id, disabled: off, checked: !off && CLONE.pick === t.volume_id,
        onchange: () => { CLONE.pick = t.volume_id; draw(); } }),
      h('span', { class: 'clone-drive-text' },
        h('b', {}, `${t.label || 'Drive'} (${t.letter})`),
        h('span', { class: 'small muted' }, t.free != null ? `${fmtBytes(t.free)} free of ${fmtBytes(t.total)}` : t.type),
        t.cant ? h('span', { class: 'small warn' }, t.cant)
          : !fits ? h('span', { class: 'small warn' }, `Not enough room: the copy needs about ${fmtBytes(sum.bytes)}.`)
            : t.resume ? h('span', { class: 'small ok' }, 'A copy here isn\'t finished. It picks up where it left off.')
              : t.update ? h('span', { class: 'small ok' }, `A copy of this library, ${cloneAge(t.update)}. You can bring it up to date.`) : null,
        !t.cant && (t.holds || []).length ? h('span', { class: 'small warn clone-holds' }, `Not empty: it has ${cloneNames(t.holds)} on it. An empty drive is better.`) : null,
        !off && !t.update && t.small_files && sum.big ? h('span', { class: 'small warn clone-fat' }, cloneFat(sum.big)) : null));
  });
  const lastJob = job && ['done', 'stopped', 'failed'].includes(job.state) ? cloneResult(job, info, reload) : null;
  const shop = info.shop_url ? h('a', { href: info.shop_url, target: '_blank', rel: 'noopener' }, 'Get a drive set up and shipped') : null;

  put(box, cloneIntro(), lastJob,
    upd ? cloneNewsPanel(upd) : h('div', { class: 'panel clone-what' },
      h('div', { class: 'clone-size' },
        h('b', {}, `About ${fmtBytes(sum.bytes)}`),
        h('span', { class: 'muted' }, ` · ${plural(est.files, 'photo or video', 'photos and videos')}${est.documents ? ` and ${plural(est.documents, 'document')}` : ''} from your library, with every tag, name and story`)),
      est.gone ? h('p', { class: 'small warn' }, `${plural(est.gone, 'file')} in your library ${est.gone === 1 ? 'isn\'t' : 'aren\'t'} on this drive any more, so the copy won't have ${est.gone === 1 ? 'it' : 'them'}. If you moved ${est.gone === 1 ? 'it' : 'them'}, look for new photos first.`) : null,
      est.archived ? tick('clone-archive', CLONE.archive, (v) => { CLONE.archive = v; },
        `Include archived photos (${plural(est.archived, 'photo')}, ${fmtBytes(est.archived_bytes)})`) : null,
      est.measuring ? h('p', { class: 'small muted clone-measuring' }, 'Checking what else is on this drive…') : null,
      est.failed ? h('p', { class: 'small warn' }, 'The rest of the drive couldn\'t be checked, so only your library goes. Look again to try once more.') : null,
      est.others.length ? h('div', { class: 'clone-others', role: 'group', 'aria-label': 'Also on this drive' },
        h('b', {}, 'Also on this drive'),
        h('p', { class: 'small muted' }, 'These aren\'t in your library, so they stay here unless you tick them.'),
        est.others.length > 1 ? tick('clone-all', est.others.every((o) => o.work || CLONE.extras.has(o.name)), (v) => { CLONE.extras = new Set(v ? est.others.filter((o) => !o.work).map((o) => o.name) : []); },
          h('b', {}, est.others.some((o) => o.work) ? 'All but the work folders' : 'All of it'), h('span', { class: 'small muted' }, ` · ${fmtBytes(est.others.reduce((n, o) => n + (o.work ? 0 : o.bytes), 0))}`)) : null,
        est.others.map((o, i) => tick(`clone-x${i}`, CLONE.extras.has(o.name), (v) => { if (v) CLONE.extras.add(o.name); else CLONE.extras.delete(o.name); },
          cloneFolder(o), h('span', { class: 'small muted' }, `${o.work ? ' · work' : ''} · ${plural(o.files, 'file')}, ${fmtBytes(o.bytes)}`),
          o.media ? h('span', { class: 'small warn' }, ` · ${plural(o.media, 'photo or video', 'photos and videos')} not in your library yet`) : null))) : null,
      (est.private || []).length ? h('p', { class: 'small muted clone-private' }, `🔒 Marked private or work, so ${est.private.length === 1 ? 'this folder stays' : 'these folders stay'} on this drive: ${cloneNames(est.private.map((p) => p.replace(/\//g, ' › ')))}.`) : null,
      cloneCantGo(est),
      h('p', { class: 'small muted' }, 'Hidden photos never go into a copy. Backups and Windows\' own files stay on this drive too.')),
    h('h3', {}, 'Copy to', infoTip('Plug in the drive you\'re giving away. An empty drive is best: files already on it stay, and nothing on it is ever overwritten. A copy you made earlier can be brought up to date. A drive with another Hand-Down Drive library can\'t be picked.')),
    info.targets.length ? h('div', { class: 'clone-drives' }, driveCards)
      : h('div', { class: 'empty clone-none' },
        h('p', {}, 'No other drive is plugged in.'),
        h('p', { class: 'small muted' }, 'Plug in the drive for your family member (USB is fine), then look again.'),
        shop ? h('p', { class: 'small' }, 'No spare drive? ', shop, ', ready to plug in.') : null),
    h('div', { class: 'row clone-actions' },
      h('button', { class: 'primary', disabled: !CLONE.pick || (upd ? !(CLONE.news[upd.volume_id] || {}).data : est.measuring), onclick: () => (upd ? cloneConfirmUpdate(upd, reload) : cloneConfirm(info, reload)) },
        upd ? 'Update the copy…' : est.measuring ? 'Checking this drive first…' : 'Make the copy…'),
      h('button', { onclick: () => reload({ again: true }) }, 'Look again'),
      info.targets.length && shop ? h('span', { class: 'small muted' }, 'Need another drive? ', shop) : null),
    info.busy ? h('p', { class: 'small warn' }, info.busy) : null);
}

const cloneNames = (list) => (list.length > 3 ? `${list.slice(0, 3).join(', ')} and ${list.length - 3} more` : list.length > 1 ? `${list.slice(0, -1).join(', ')} and ${list[list.length - 1]}` : list[0]);

// folders nothing can be copied from: ones that won't open, and ones the app never looks in although they hold photos
function cloneCantGo(x) {
  if (!x.closed_count && !(x.loud || []).length) return null;
  return h('div', { class: 'clone-cantgo small' },
    x.closed_count ? h('p', { class: 'warn' }, `${plural(x.closed_count, 'folder')} on this drive wouldn't open, so ${x.closed_count === 1 ? 'it' : 'they'} can't be copied: ${cloneNames(x.closed)}.`) : null,
    (x.loud || []).length ? h('p', { class: 'warn' }, `The app doesn't look in folders with these names, but there are photos or videos in them: ${cloneNames(x.loud.map((l) => `${l.path} (${l.media.toLocaleString()})`))}. To bring them along, rename the folder in File Explorer, then look for new photos.`) : null);
}

// a copy made earlier: when, and what it doesn't have yet
const cloneAge = (u) => (u.updated ? `updated ${fmtDate(u.updated)}` : `made ${fmtDate(u.made)}`);

function cloneNews(t, draw) {
  if (CLONE.news[t.volume_id]) return;
  const mine = CLONE.news;
  const n = mine[t.volume_id] = {};
  api(`/api/clone/news?volume_id=${encodeURIComponent(t.volume_id)}`).then((d) => { n.data = d; }, (e) => { n.error = e.message; })
    .then(() => { if (CLONE.news === mine && CLONE.pick === t.volume_id && !document.querySelector('.modal')) draw(); });
}

const cloneNewsCount = (d) => [d.files || !d.documents ? plural(d.files, 'new photo or video', 'new photos and videos') : null,
  d.documents ? plural(d.documents, 'new document') : null].filter(Boolean).join(' and ');

function cloneNewsPanel(t) {
  const { data: d, error } = CLONE.news[t.volume_id] || {};
  if (error) return h('div', { class: 'panel clone-what clone-news' }, h('p', { class: 'small warn' }, error));
  if (!d) return h('div', { class: 'panel clone-what clone-news' }, h('p', { class: 'small muted' }, 'Looking for what\'s new since this copy…'));
  const some = d.files + d.documents;
  return h('div', { class: 'panel clone-what clone-news' },
    h('div', { class: 'clone-size' }, h('b', {}, some ? cloneNewsCount(d) : 'No new photos'),
      h('span', { class: 'muted' }, some ? ` · ${fmtBytes(d.bytes)}, since the copy was ${cloneAge(t.update)}` : ` since the copy was ${cloneAge(t.update)}`)),
    h('p', { class: 'small' }, 'Names, tags, dates and stories you added or changed here since then go along too.'),
    h('p', { class: 'small muted' }, 'What they did on their copy stays: photos they added, names and stories they wrote, photos they put away. No file on it is changed or removed, so photos you\'ve hidden, deleted or cropped here since then stay on it as they were.'),
    d.older ? h('p', { class: 'small muted' }, `${plural(d.older, 'older photo')} here ${d.older === 1 ? 'isn\'t' : 'aren\'t'} on the copy, because ${d.older === 1 ? 'it was' : 'they were'} left out or taken off. ${d.older === 1 ? 'It stays' : 'They stay'} off.`) : null,
    t.small_files && d.big ? h('p', { class: 'small warn clone-fat' }, cloneFat(d.big)) : null,
    t.free != null && some && !cloneFits(t, d.bytes) ? h('p', { class: 'small warn' }, 'There isn\'t enough room on that drive for all of them. Make some room on it first.') : null);
}

function cloneConfirmUpdate(t, reload) {
  const d = CLONE.news[t.volume_id].data;
  modal('Update the copy?', h('div', {},
    h('p', {}, d.files + d.documents ? `Add ${cloneNewsCount(d)} (${fmtBytes(d.bytes)}) to ${cloneWhere(t)}, with the names, tags, dates and stories you've changed here.`
      : `Bring the names, tags, dates and stories on ${cloneWhere(t)} up to date.`),
    h('p', { class: 'small muted' }, 'Nothing on this drive changes, and no file on the copy is changed or removed. Close Hand-Down Drive on the copy first if it\'s open. You can keep using this one meanwhile.')),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      if (!await cloneStart(e.currentTarget, t.volume_id, false, [])) return;
      close();
      reload();
    } }, 'Update the copy')]);
}

const cloneFat = (n) => `This drive can't hold files over 4 GB, so ${plural(n, 'big file')} would be left out. Use another drive, or have this one formatted as exFAT first (that erases it).`;

function cloneIntro() {
  return h('div', { class: 'clone-intro' },
    h('h2', {}, 'Hand down a copy', infoTip('The copy holds the photos, videos and documents in your library, in the same folders, every tag, person, event and story, the thumbnails, and the app. Your drive is only read. Pause or stop any time; starting again with the same drive picks up where it left off.')),
    h('p', { class: 'muted' }, 'Make a copy of your library for someone in the family, with everything you\'ve named and tagged. They don\'t need a key to look, search and play. Plug the drive in here again later to add what\'s new.'));
}

function cloneConfirm(info, reload) {
  const t = info.targets.find((x) => x.volume_id === CLONE.pick);
  if (!t) return;
  const sum = clonePicked(info.estimate);
  const with_ = [CLONE.archive && info.estimate.archived ? 'archived photos' : null, ...sum.others.map(cloneFolder)].filter(Boolean);
  const stay = info.estimate.others.filter((o) => !CLONE.extras.has(o.name));
  const name = h('input', { type: 'text', id: 'clone-name', maxlength: 80, value: CLONE.name != null ? CLONE.name : S.lib.name || '', oninput: () => { CLONE.name = name.value; } });
  const note = h('textarea', { id: 'clone-note', rows: 2, maxlength: 600, placeholder: 'Merry Christmas, Dad. It\'s all here.', oninput: () => { CLONE.note = note.value; } }, CLONE.note || '');
  modal(t.resume ? 'Finish the copy?' : 'Make the copy?', h('div', {},
    h('p', {}, `Copy about ${fmtBytes(sum.bytes)} to ${cloneWhere(t)}: your library${with_.length ? ', and also:' : '.'}`),
    with_.length ? h('ul', { class: 'clone-with' }, with_.map((x) => h('li', {}, x))) : null,
    stay.length ? h('p', { class: 'small warn clone-stay' }, `Staying here, not on the copy: ${cloneNames(stay.map(cloneFolder))}.`) : null,
    (t.holds || []).length ? h('p', { class: 'small warn' }, `That drive isn't empty. Your folders will sit next to ${cloneNames(t.holds)}, and the photos already there won't show in the app until you open that drive and look for photos on it.`) : null,
    t.small_files && sum.big ? h('p', { class: 'small warn' }, cloneFat(sum.big)) : null,
    h('label', { class: 'clone-field' }, h('span', {}, 'What the copy is called'), name),
    h('label', { class: 'clone-field' }, h('span', {}, 'A note for them, shown when they first open it (optional)'), note),
    t.resume ? h('p', { class: 'small muted' }, 'What\'s there already is kept, and what doesn\'t belong to the copy any more is taken off that drive again. Names and tags on the copy become the same as here.') : null,
    h('p', { class: 'small muted' }, `Nothing on this drive changes, and none of ${t.resume ? 'the other files' : 'the files'} already on the other drive are overwritten. Then every file on the copy is checked.`),
    h('p', { class: 'small muted' }, `Allow about ${cloneHours(sum.bytes)}. Keep the computer plugged in and Hand-Down Drive open; you can use it meanwhile.`)),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      if (!await cloneStart(e.currentTarget, t.volume_id, CLONE.archive, [...CLONE.extras], { name: name.value, note: note.value })) return;
      close();
      reload();
    } }, t.resume ? 'Pick up the copy' : 'Start copying')]);
}

// copying and then reading it all back, at the 60 to 140 MB a second of most USB drives
function cloneHours(bytes) {
  const lo = (2 * bytes) / 140e6 / 3600, hi = (2 * bytes) / 60e6 / 3600;
  if (hi < 0.3) return '15 minutes or less';
  if (hi < 1.2) return 'an hour or less';
  return `${Math.max(1, Math.round(lo))} to ${Math.max(2, Math.ceil(hi))} hours`;
}

async function cloneStart(btn, volume_id, include_archive, extras, more = {}) {
  const st = await busy(btn, 'Starting…', () => guard(() => api('/api/clone/start', { volume_id, include_archive, extras, ...more, confirm: true })));
  if (st && typeof watchJobs === 'function') watchJobs();
  return st;
}

function cloneProgress(job, reload) {
  const bar = h('i', { style: { width: '0%' } });
  const line = h('div', { class: 'small muted' });
  const file = h('div', { class: 'small muted clone-file' });
  const head = h('b', {});
  const steps = h('ol', { class: 'clone-steps', 'aria-label': 'Steps' }, ['Copy', 'Check every file', job.update ? 'Add to the copy' : 'Ready'].map((s, i) => h('li', {}, h('span', { 'aria-hidden': 'true' }, String(i + 1)), s)));
  const pause = h('button', { onclick: async () => { await api(`/api/jobs/clone/${pause.dataset.paused ? 'resume' : 'pause'}`, {}).catch(() => {}); } }, 'Pause');
  const stop = h('button', { onclick: async () => { stop.disabled = true; await api('/api/jobs/clone/stop', {}).catch(() => {}); } }, 'Stop');
  const panel = h('div', { class: 'panel clone-progress' },
    steps, head, h('div', { class: 'bar big' }, bar), line, file, h('div', { class: 'row' }, pause, stop));
  const show = (st) => {
    const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
    const at = { check: 1, add: 2 }[st.phase] || 0;
    [...steps.children].forEach((li, i) => { li.className = i < at ? 'done' : i === at ? 'now' : ''; });
    head.textContent = `${['Copying to', 'Checking every file on', 'Adding the new photos to the copy on'][at]} ${st.label || st.target}`;
    bar.style.width = pct + '%';
    line.textContent = st.total ? [at === 2 ? `${st.done.toLocaleString()} of ${plural(st.total, 'photo or video', 'photos and videos')}` : at ? `${(st.checked || 0).toLocaleString()} of ${plural(st.to_check || 0, 'file')}` : `${fmtBytes(st.done)} of ${fmtBytes(st.total)}`, `${pct}%`,
      st.state === 'working' ? fmtEta(st.eta_seconds) : JOB_STATE[st.state]].filter(Boolean).join(' · ') : (st.detail || 'Starting…');
    file.textContent = st.total ? st.detail || '' : '';
    if (st.state === 'paused') { pause.textContent = 'Resume'; pause.dataset.paused = '1'; } else { pause.textContent = 'Pause'; delete pause.dataset.paused; }
  };
  show(job);
  const tick = async () => {
    if (!panel.isConnected) return;
    const r = await api('/api/clone').catch(() => null);
    const st = r && r.job;
    if (st && CLONE_ACTIVE.includes(st.state)) { show(st); setTimeout(tick, 800); return; }
    if (typeof watchJobs === 'function') watchJobs();
    if (st) toast(st.state === 'done' && !st.missing ? `The copy on ${st.label || st.target} is ${st.update ? 'up to date' : 'ready to hand down'}.` : st.detail || 'The copy stopped.', st.error_id ? { errorId: st.error_id } : undefined);
    reload();
  };
  setTimeout(tick, 600);
  return panel;
}

function cloneResult(j, info, reload) {
  const errs = [...(j.bad || []), ...(j.errors || []), ...(j.skipped || [])];
  const again = (label) => h('button', { class: 'primary clone-again', onclick: async (e) => {
    if (await cloneStart(e.currentTarget, j.volume_id, j.include_archive, j.extras)) reload();
  } }, label);
  const left = j.left || {};
  const stayed = (left.others || []).length ? h('p', { class: 'small clone-stayed' }, h('b', {}, 'On this drive only, not on the copy: '), `${cloneNames(left.others.map(cloneFolder))}.`) : null;
  if (j.state === 'done' && j.missing && !j.without) {
    return h('div', { class: 'panel clone-stopped clone-bad' },
      h('b', {}, `The copy on ${j.label || j.target} isn't finished: ${plural(j.missing, 'file')} ${j.missing === 1 ? 'is' : 'are'} missing`),
      h('p', { class: 'small' }, 'Everything else is on it and checked. Your own drive hasn\'t changed. Try again copies only what\'s missing. If the drive can\'t read a file any more, finish without it.'),
      j.bad_count ? h('p', { class: 'small warn' }, `${plural(j.bad_count, 'file')} didn't copy correctly, even after a second try, so ${j.bad_count === 1 ? 'it was' : 'they were'} left out. That drive may be wearing out: if it happens again, make the copy on another drive.`) : null,
      h('div', { class: 'row' }, again('Try again'),
        h('button', { class: 'clone-without', onclick: async (e) => { if (await busy(e.currentTarget, 'Finishing…', () => guard(() => api('/api/clone/finish', {})))) reload(); } }, `Finish without ${j.missing === 1 ? 'it' : 'them'}`)),
      h('details', { open: errs.length <= 10 }, h('summary', { class: 'small warn' }, 'Missing files'),
        h('ul', { class: 'small clone-missing' }, errs.slice(0, 50).map((e) => h('li', {}, h('b', {}, e.path), h('div', { class: 'muted' }, e.error))),
          j.missing > Math.min(50, errs.length) ? h('li', {}, `and ${(j.missing - Math.min(50, errs.length)).toLocaleString()} more`) : null)));
  }
  if (j.state === 'done' && j.update) {
    return h('div', { class: 'panel clone-done' },
      h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, '✓'),
        h('b', {}, `The copy on ${j.label || j.target} is up to date.`)),
      h('p', { class: 'small' }, [j.copied ? `${plural(j.copied, 'file')} added and checked` : 'No new files to add',
        j.names ? `${plural(j.names, 'name, tag, date or story', 'names, tags, dates and stories')} brought over` : null].filter(Boolean).join(', '), '.'),
      j.missing ? h('p', { class: 'small warn' }, `Finished without ${plural(j.missing, 'file')}: ${cloneNames(errs.map((e) => e.path))}.`) : null,
      h('p', { class: 'small muted' }, 'Eject the drive before unplugging it.'));
  }
  if (j.state === 'done') {
    return h('div', { class: 'panel clone-done' },
      h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, '✓'),
        h('b', {}, `The copy on ${j.label || j.target} is ready to hand down.`)),
      h('div', { class: 'clone-tally' }, [[j.photos, 'photos and videos'], [j.people, j.people === 1 ? 'person named' : 'people named'], [j.checked, 'files checked']].filter(([n]) => n)
        .map(([n, what]) => h('div', {}, h('b', {}, n.toLocaleString()), h('span', {}, what)))),
      h('p', { class: 'small' }, `${plural(j.copied, 'file')} copied${j.already ? `, ${plural(j.already, 'file')} already there` : ''}.`,
        j.app ? ' The app is on it too.' : ''),
      j.checked ? h('p', { class: 'small clone-checked' }, `Every file on the copy was checked${j.recopied ? `, and ${plural(j.recopied, 'file')} copied again to put right` : ''}.`) : null,
      j.missing ? h('p', { class: 'small warn' }, `Finished without ${plural(j.missing, 'file')}: ${cloneNames(errs.map((e) => e.path))}.`) : null,
      stayed, cloneCantGo(left),
      j.gone ? h('p', { class: 'small warn' }, `${plural(j.gone, 'file')} in your library ${j.gone === 1 ? 'wasn\'t' : 'weren\'t'} on this drive any more, so the copy doesn't have ${j.gone === 1 ? 'it' : 'them'}.`) : null,
      h('p', { class: 'small muted' }, `Eject the drive before unplugging it. ${j.app ? `Tell them to double-click ${j.app} at the top of the drive, or to open START HERE there.` : 'Tell them to open START HERE at the top of the drive.'}`),
      h('div', { class: 'row' }, h('button', { class: 'primary clone-open', onclick: async (e) => {
        const d = info.targets.find((t) => t.volume_id === j.volume_id);
        if (d) openDrive(d, e.currentTarget); else toast('That drive isn\'t plugged in any more.');
      } }, 'Open the copy'), h('span', { class: 'small muted' }, 'See it the way they will.')));
  }
  return h('div', { class: 'panel clone-stopped' },
    h('p', {}, j.detail || 'The copy didn\'t finish.'),
    errs.length ? h('p', { class: 'small warn' }, errs[0].error) : null);
}
