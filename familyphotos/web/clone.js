'use strict';
/* Manage › Hand down a copy (clone.py): the last step of Manage. A full copy of this drive on another drive,
   for a family member: every photo, video, name, tag and story, plus the app. This drive is only read,
   nothing on the other drive is overwritten, hidden photos never go, and a stopped copy picks up where it
   left off. */

const CLONE = { info: null, pick: null, archive: false };
const CLONE_ACTIVE = ['working', 'paused', 'waiting', 'stopping'];

window.cloneCardStatus = () => {
  const j = CLONE.info && CLONE.info.job;
  if (j && CLONE_ACTIVE.includes(j.state)) return `${j.phase === 'check' ? 'Checking' : 'Copying'} · ${j.total ? Math.round((100 * j.done) / j.total) : 0}%`;
  if (j && j.state === 'done' && j.bad.length) return `Look at the copy on ${j.label || j.target}`;
  if (j && j.state === 'done') return `Copy ready on ${j.label || j.target}`;
  return 'For a parent, a child, a cousin';
};

window.openClone = () => { S.view = 'manage'; S.tool = 'clone'; renderView(); };

function cloneFits(t, est) {
  return t.free == null || t.free > est.bytes + 256e6;
}

window.clonePanel = async function clonePanel(box) {
  put(box, h('div', { class: 'muted small' }, 'Looking for drives…'));
  const info = await guard(() => api(`/api/clone?archive=${CLONE.archive ? 1 : 0}`));
  if (!info) { couldntLoad(box, () => window.clonePanel(box)); return; }
  CLONE.info = info;
  const reload = () => window.clonePanel(box);
  const est = info.estimate;
  const job = info.job;
  if (job && CLONE_ACTIVE.includes(job.state)) { put(box, cloneIntro(), cloneProgress(job, reload)); return; }

  const usable = info.targets.filter((t) => !t.cant);
  if (CLONE.pick && !usable.some((t) => t.volume_id === CLONE.pick)) CLONE.pick = null;
  if (!CLONE.pick) {
    const first = usable.find((t) => t.resume) || usable.find((t) => cloneFits(t, est));
    CLONE.pick = first ? first.volume_id : null;
  }
  const archive = h('input', { type: 'checkbox', checked: CLONE.archive, onchange: () => { CLONE.archive = archive.checked; reload(); } });
  const driveCards = info.targets.map((t) => {
    const fits = cloneFits(t, est);
    const off = !!t.cant || !fits;
    return h('label', { class: 'clone-drive' + (off ? ' off' : ''), 'data-volume': t.volume_id },
      h('input', { type: 'radio', name: 'clone-drive', value: t.volume_id, disabled: off, checked: !off && CLONE.pick === t.volume_id,
        onchange: () => { CLONE.pick = t.volume_id; } }),
      h('span', { class: 'clone-drive-text' },
        h('b', {}, `${t.label || 'Drive'} (${t.letter})`),
        h('span', { class: 'small muted' }, t.free != null ? `${fmtBytes(t.free)} free of ${fmtBytes(t.total)}` : t.type),
        t.cant ? h('span', { class: 'small warn' }, t.cant)
          : !fits ? h('span', { class: 'small warn' }, `Not enough room: the copy needs about ${fmtBytes(est.bytes)}.`)
            : t.resume ? h('span', { class: 'small ok' }, 'A copy stopped part way here. It picks up where it left off.') : null));
  });
  const out = h('div', { class: 'small' });
  const lastJob = job && ['done', 'stopped', 'failed'].includes(job.state) ? cloneResult(job) : null;
  const shop = info.shop_url ? h('a', { href: info.shop_url, target: '_blank', rel: 'noopener' }, 'Get a drive set up and shipped') : null;

  put(box, cloneIntro(), lastJob,
    h('div', { class: 'panel clone-what' },
      h('div', { class: 'clone-size' },
        h('b', {}, `About ${fmtBytes(est.bytes)}`), h('span', { class: 'muted' }, ` · ${plural(est.files, 'photo and video', 'photos and videos')}, with every tag, name and story`)),
      est.archived ? h('label', { class: 'clone-opt' }, archive,
        h('span', {}, `Include archived photos (${plural(est.archived, 'photo')}, ${fmtBytes(est.archived_bytes)})`)) : null,
      h('p', { class: 'small muted' }, 'Hidden photos never go into a copy. Backups stay on this drive too.')),
    h('h3', {}, 'Copy to', infoTip('Plug in the drive you\'re giving away. An empty drive is best: files already on it stay, and nothing on it is ever overwritten. A drive with its own Hand-Down Drive library can\'t be picked.')),
    info.targets.length ? h('div', { class: 'clone-drives' }, driveCards)
      : h('div', { class: 'empty clone-none' },
        h('p', {}, 'No other drive is plugged in.'),
        h('p', { class: 'small muted' }, 'Plug in the drive for your family member (USB is fine), then look again.'),
        shop ? h('p', { class: 'small' }, 'No spare drive? ', shop, ', ready to plug in.') : null),
    h('div', { class: 'row clone-actions' },
      h('button', { class: 'primary', disabled: !CLONE.pick, onclick: () => cloneConfirm(info, reload) }, 'Make the copy…'),
      h('button', { onclick: reload }, 'Look again'),
      info.targets.length && shop ? h('span', { class: 'small muted' }, 'Need another drive? ', shop) : null),
    info.busy ? h('p', { class: 'small warn' }, info.busy) : null,
    out);
};

function cloneIntro() {
  return h('div', { class: 'clone-intro' },
    h('h2', {}, 'Hand down a copy', infoTip('The copy holds this drive\'s photos, videos and folders, every tag, person, event and story, the previews, and the app. Your drive is only read. Pause or stop any time; starting again with the same drive picks up where it left off.')),
    h('p', { class: 'muted' }, 'Make a full copy of this drive for someone in the family. They plug it in, double-click Hand-Down Drive, and see everything you\'ve named and tagged. Looking, searching and playing need no key or account.'));
}

function cloneConfirm(info, reload) {
  const t = info.targets.find((x) => x.volume_id === CLONE.pick);
  if (!t) return;
  const est = info.estimate;
  modal(t.resume ? 'Finish the copy?' : 'Make the copy?', h('div', {},
    h('p', {}, `Copy about ${fmtBytes(est.bytes)} to ${t.label || 'the drive'} (${t.letter})${CLONE.archive ? ', archived photos included' : ''}.`),
    h('p', { class: 'small muted' }, 'Nothing on this drive changes, and nothing already on the other drive is overwritten. At the end, every file on the copy is checked. It can take a few hours for a big library; you can keep using Hand-Down Drive meanwhile.')),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/clone/start', { volume_id: t.volume_id, include_archive: CLONE.archive, confirm: true })));
      if (!st) return;
      close();
      reload();
      if (typeof jobsPill === 'function') jobsPill();
    } }, t.resume ? 'Pick up the copy' : 'Start copying')]);
}

function cloneProgress(job, reload) {
  const bar = h('i', { style: { width: '0%' } });
  const line = h('div', { class: 'small muted' });
  const file = h('div', { class: 'small muted clone-file' });
  const head = h('b', {});
  const pause = h('button', { onclick: async () => { await api(`/api/jobs/clone/${pause.dataset.paused ? 'resume' : 'pause'}`, {}).catch(() => {}); } }, 'Pause');
  const stop = h('button', { onclick: async () => { stop.disabled = true; await api('/api/jobs/clone/stop', {}).catch(() => {}); } }, 'Stop');
  const panel = h('div', { class: 'panel clone-progress' },
    head, h('div', { class: 'bar big' }, bar), line, file, h('div', { class: 'row' }, pause, stop));
  const show = (st) => {
    const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
    const checking = st.phase === 'check';
    head.textContent = checking ? `Checking the copy on ${st.label || st.target}` : `Copying to ${st.label || st.target}`;
    bar.style.width = pct + '%';
    line.textContent = st.total ? [checking ? `${st.done.toLocaleString()} of ${plural(st.total, 'file')}` : `${fmtBytes(st.done)} of ${fmtBytes(st.total)}`, `${pct}%`,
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
    if (typeof jobsPill === 'function') jobsPill();
    if (st) toast(st.state === 'done' && !st.bad.length ? `The copy on ${st.label || st.target} is ready to hand down.` : st.detail || 'The copy stopped.', st.error_id ? { errorId: st.error_id } : undefined);
    reload();
  };
  setTimeout(tick, 600);
  return panel;
}

function cloneResult(j) {
  const errs = [...(j.errors || []), ...(j.skipped || [])];
  if (j.state === 'done' && j.bad.length) {
    return h('div', { class: 'panel clone-stopped clone-bad' },
      h('b', {}, `${plural(j.bad_count, 'file')} didn't copy correctly to ${j.label || j.target}`),
      h('p', { class: 'small' }, 'Every file on the copy was compared with the one here. These didn\'t match, even after a second try, so they were left out. That drive may be wearing out: make the copy on another drive. Your own drive hasn\'t changed.'),
      h('details', { open: j.bad.length <= 10 }, h('summary', { class: 'small warn' }, 'Files that didn\'t copy'),
        h('ul', { class: 'small' }, j.bad.slice(0, 50).map((e) => h('li', {}, e.path)),
          j.bad_count > 50 ? h('li', {}, `and ${(j.bad_count - 50).toLocaleString()} more`) : null)),
      errs.length ? h('p', { class: 'small warn' }, `${plural(errs.length, 'other file')} left out: ${errs[0].path}: ${errs[0].error}`) : null);
  }
  if (j.state === 'done') {
    return h('div', { class: 'panel clone-done' },
      h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, '✓'),
        h('b', {}, `The copy on ${j.label || j.target} is ready to hand down.`)),
      h('p', { class: 'small' }, `${plural(j.copied, 'file')} copied${j.already ? `, ${plural(j.already, 'file')} already there` : ''}.`,
        j.app_copied ? ' The app is on it too.' : ''),
      j.checked ? h('p', { class: 'small clone-checked' }, `Checked: ${plural(j.checked, 'file')} compared with this drive${j.recopied ? `, and ${plural(j.recopied, 'file')} copied again to put right` : ''}.`) : null,
      h('p', { class: 'small muted' }, 'Eject the drive before unplugging it. Tell them to double-click HandDownDrive.exe at the top of the drive.'),
      errs.length ? h('details', {}, h('summary', { class: 'small warn' }, `${plural(errs.length, 'file')} left out`),
        h('ul', { class: 'small' }, errs.slice(0, 50).map((e) => h('li', {}, `${e.path}: ${e.error}`)))) : null);
  }
  return h('div', { class: 'panel clone-stopped' },
    h('p', {}, j.detail || 'The copy didn\'t finish.'),
    errs.length ? h('p', { class: 'small warn' }, errs[0].error) : null);
}
