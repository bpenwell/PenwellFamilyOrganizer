'use strict';
/* Manage › Check copy (secondcheck.py): pick the drive (or the folder on it) with the copy, every file is read on both drives,
   then either "it has everything" or lists of what is missing, different or couldn't be read. Missing files can be copied over. */

const SC = { job: null, pick: null, folders: {} };
const SC_ACTIVE = ['working', 'paused', 'waiting', 'stopping'];
const scPath = (p) => p.replace(/\//g, ' › ');
const scName = (x) => x.label || x.letter || x.name;
const scBad = (r) => r.missing + r.differ + r.unread + r.changed;

window.secondCheckStatus = (m) => {
  const j = SC.job;
  return j && SC_ACTIVE.includes(j.state) ? (j.total ? `Checking · ${Math.round((100 * j.done) / j.total)}%` : 'Checking') : lastCopy(m && m.second_copy);
};
// nothing without a copy: the row itself says what the page is for
const lastCopy = (c) => (!c || !c.copy ? '' : c.uncovered ? `${plural(c.uncovered, 'photo')} not on ${c.copy.name}` : `Everything is on ${c.copy.name}`);

// It ends hours later, when somebody is on another page: say so there
window.secondCheckWatch = (all) => {
  const j = all.find((x) => x.key === 'secondcheck'), on = !!j && ['working', 'paused', 'waiting'].includes(j.state);
  if (SC.going && !on && !(j && ['stopping', 'stopped'].includes(j.state)) && !(S.view === 'manage' && S.tool === 'secondcheck')) {
    toastAction(j ? j.detail : 'The check of your second copy ended early.', 'Open', () => openTool('secondcheck'));
  }
  SC.going = on;
};

window.secondCheckPanel = async function secondCheckPanel(box) {
  const here = () => box.isConnected && S.tool === 'secondcheck';
  const intro = () => h('div', {}, h('h2', {}, 'Check copy', infoTip('A file that was renamed or moved on the copy counts as there. Checking is free.')),
    h('p', { class: 'muted' }, 'Does your copy have everything? Both drives are only read.'));

  const load = async () => {
    put(box, intro(), h('div', { class: 'muted small' }, 'Looking for drives…'));
    const info = await guard(() => api('/api/second-copy'));
    if (!here()) return;
    if (!info) { couldntLoad(box, () => window.secondCheckPanel(box)); return; }
    SC.job = info.job;
    if (info.job && SC_ACTIVE.includes(info.job.state)) follow(info.job); else draw(info);
  };

  const start = async (btn, body) => {
    const j = await busy(btn, 'Starting…', () => guard(() => api('/api/second-copy/check', body)));
    if (!j) return;
    if (typeof watchJobs === 'function') watchJobs();
    if (here()) follow(j);
  };

  // ---- while it runs
  const follow = (job) => {
    const head = h('b', {}), bar = h('i', { style: { width: '0%' } }), track = h('div', { class: 'bar big' }, bar), line = h('div', { class: 'small muted' }), file = h('div', { class: 'small muted clone-file' });
    const pause = h('button', { onclick: () => api(`/api/jobs/secondcheck/${pause.dataset.paused ? 'resume' : 'pause'}`, {}).catch(() => {}) }, 'Pause');
    const stop = h('button', { onclick: async () => {
      if (!await busy(stop, 'Stopping…', () => guard(() => api('/api/jobs/secondcheck/stop', {})))) return;
      SC.going = false;
      SC.job = null;
      if (here()) openTool(boxKey(boxOf('secondcheck').key));  // the page this one opens from
      toast('The check is stopped. What was checked stays checked.');
    } }, 'Stop');
    put(box, intro(), h('div', { class: 'panel sc-progress' }, head, track, line, file, h('div', { class: 'row' }, pause, stop),
      h('p', { class: 'small muted' }, 'You can stop and go on later.')));
    const show = (j) => {
      const pct = j.total ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0;
      head.textContent = j.phase === 'fill' ? `Copying the missing files to ${j.name}` : `Checking your second copy on ${j.name}`;
      track.classList.toggle('moving', !j.total && j.state === 'working');
      bar.style.width = `${pct}%`;
      line.textContent = j.note || !j.total ? [j.note, j.state === 'working' ? '' : jobState(j)].filter(Boolean).join(' · ')
        : [`${j.files.toLocaleString()} of ${plural(j.of, 'file')}`, jobCounts(j), `${pct}%`, j.state === 'working' ? fmtEta(j.eta_seconds) : jobState(j)].filter(Boolean).join(' · ');
      file.textContent = j.phase === 'list' ? '' : scPath(j.detail || '');
      if (j.state === 'paused') { pause.textContent = 'Resume'; pause.dataset.paused = '1'; } else { pause.textContent = 'Pause'; delete pause.dataset.paused; }
    };
    show(job);
    const tick = async () => {
      if (!here() || !bar.isConnected) return;
      const r = await api('/api/second-copy').catch(() => null);
      if (!here() || !bar.isConnected) return;
      if (!r) { setTimeout(tick, 1500); return; }
      SC.job = r.job;
      if (r.job && SC_ACTIVE.includes(r.job.state)) { show(r.job); setTimeout(tick, 700); return; }
      if (typeof watchJobs === 'function') watchJobs();
      draw(r);
    };
    setTimeout(tick, 500);
  };

  // ---- what came out
  const list = (kind, n, words, open) => {
    if (!n) return null;
    const ul = h('ul', { class: 'small' });
    const more = h('button', { class: 'link small', onclick: () => fill() }, 'Show more');
    const fill = async () => {
      const r = await busy(more, 'Loading…', () => guard(() => api(`/api/second-copy/files?kind=${kind}&start=${ul.children.length}`)));
      if (!r) return;
      add(ul, ...r.files.map((f) => h('li', {}, scPath(f.path), f.why ? h('div', { class: 'muted' }, f.why) : null)));
      more.hidden = ul.children.length >= r.total;
    };
    const d = h('details', { class: 'sc-list', 'data-kind': kind }, h('summary', {}, words), ul, more);
    d.addEventListener('toggle', () => { if (d.open && !ul.children.length) fill(); });
    if (open) d.open = true;
    return d;
  };

  const result = (last, info) => {
    const r = last.result, on = info.targets.find((t) => t.volume_id === last.other && !t.cant);
    const where = last.name + (last.other_folder ? ` › ${scPath(last.other_folder)}` : '');
    const body = (how) => ({ volume_id: last.other, root: on.root, folder: last.other_folder, how });
    const go = (label, how, cls) => h('button', { class: cls || '', disabled: !on || !!info.busy, onclick: (e) => start(e.currentTarget, body(how)) }, label);
    const plug = on ? null : h('p', { class: 'small warn' }, `Plug in ${last.name} to go on.`);
    if (!r) {
      const why = info.job && info.job.state === 'failed' ? info.job.detail : null;
      return h('div', { class: 'panel sc-result sc-open' }, h('b', {}, `The check of ${where} isn't finished`), why ? h('p', { class: 'small warn' }, why) : null,
        h('p', { class: 'small' }, 'What was checked stays checked.'), plug, h('div', { class: 'row' }, go('Go on with the check', 'again', 'primary')));
    }
    const kept = (g, words) => {
      const x = r[g], n = Object.values(x).reduce((a, b) => a + b, 0);
      return n ? h('p', { class: 'small warn' }, `${plural(n, 'of these files is', 'of these files are')} ${words}, so ${n === 1 ? 'its name isn\'t' : 'their names aren\'t'} shown.`) : null;
    };
    const notes = [
      list('dates', r.dates, `${plural(r.dates, 'photo has', 'photos have')} another date saved in the file. The picture is the same`),
      list('extra', r.extra, `${plural(r.extra, 'file is', 'files are')} only on the copy. That's fine`),
      r.same_disk_unknown ? h('p', { class: 'small muted' }, 'The app couldn\'t tell if the copy is on another disk. A second copy only helps when it is.') : null];
    // a copy made for family with only some labels (clone.py): the rest isn't missing, it stayed here on purpose
    if (r.apart) notes.unshift(h('p', { class: 'small sc-apart' }, `This copy was made with only some of your folders, so ${plural(r.apart, 'other file stays', 'other files stay')} here${r.apart_labels.length ? ` (${r.apart_labels.join(', ')})` : ''}. ${r.apart === 1 ? 'It has' : 'They have'} no second copy on that drive.`));
    if (r.passed) {
      return h('div', { class: 'panel sc-result sc-passed' },
        h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, '✓'), h('b', {}, r.apart ? 'This copy has everything that was picked for it' : 'Your second copy has everything')),
        h('p', {}, `All ${plural(r.files, 'file')} (${fmtBytes(r.bytes)}) ${r.apart ? 'that were picked' : 'on this drive'} are on ${where} too. Checked ${fmtDate(r.at)}.`),
        h('p', { class: 'small muted' }, 'Photos you add from now on aren\'t on it until you copy them too.'),
        h('div', { class: 'sc-lists' }, notes), plug, h('div', { class: 'row' }, go('Check again', 'again'), go('Read every file again', 'new', 'link')));
    }
    const failed = info.job && info.job.failed && info.job.failed.length ? h('p', { class: 'small warn' }, `${plural(info.job.failed.length, 'file')} couldn't be copied: ${info.job.failed[0].error}`) : null;
    const fill = r.missing ? h('button', { class: 'primary sc-fill', disabled: !on || on.read_only || !!info.busy, onclick: () => modal(`Copy ${plural(r.missing, 'missing file')} over?`, h('div', {},
      h('p', {}, `${fmtBytes(r.missing_bytes)} goes to ${where}, into the same folders as here. Nothing that's there is changed or overwritten.`),
      r.hidden.missing ? h('p', { class: 'small muted' }, 'Hidden photos stay locked on the copy too. They open with the same passcode.') : null),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: (e) => { const b = e.currentTarget; start(b, { ...body('fill'), confirm: true }).then(close); } }, 'Copy them over')]) }, 'Copy the missing files over') : null;
    return h('div', { class: 'panel sc-result sc-problems' }, h('b', {}, `${plural(scBad(r), 'file needs', 'files need')} a look on your second copy`),
      h('p', {}, `${(r.ok + r.dates).toLocaleString()} of ${plural(r.files, 'file')} on this drive ${r.ok + r.dates === 1 ? 'is' : 'are'} on ${where} too. Checked ${fmtDate(r.at)}.`),
      h('div', { class: 'sc-lists' },
        list('missing', r.missing, `${plural(r.missing, 'file isn\'t', 'files aren\'t')} on the copy`, r.missing && r.missing <= 10),
        list('differ', r.differ, `${plural(r.differ, 'file is', 'files are')} different on the copy`),
        r.differ ? h('p', { class: 'small muted' }, 'Open both and keep the good one. The app doesn\'t change them, because either one can be the damaged one.') : null,
        list('unread', r.unread, `${plural(r.unread, 'file', 'files')} couldn't be read`),
        list('changed', r.changed, `${plural(r.changed, 'file', 'files')} changed during the check`),
        kept('private', 'in private folders'), kept('hidden', 'hidden photos'),
        r.shut ? h('p', { class: 'small warn' }, `${plural(r.shut, 'folder or file', 'folders or files')} on the copy wouldn't open.`) : null, notes),
      failed, plug, info.busy ? h('p', { class: 'small warn' }, info.busy) : null,
      h('div', { class: 'row' }, fill, go('Check those files again', 'again', r.missing ? '' : 'primary'), go('Read every file again', 'new', 'link')));
  };

  // ---- which drive, and where on it
  const tree = (t, picked) => {
    const row = (f) => {
      const kids = h('ul', { hidden: true });
      const turn = f.more ? h('button', { type: 'button', class: 'tree-turn', 'aria-expanded': 'false', 'aria-label': `Folders in ${f.name}`, onclick: async () => {
        if (!kids.children.length) {
          const r = await busy(turn, '…', () => guard(() => api(`/api/folders?volume_id=${encodeURIComponent(t.volume_id)}&path=${encodeURIComponent(f.path)}`)));
          if (!r) return;
          add(kids, ...r.folders.map(row));
        }
        kids.hidden = !kids.hidden;
        turn.textContent = kids.hidden ? '▸' : '▾';
        turn.setAttribute('aria-expanded', String(!kids.hidden));
      } }, '▸') : h('span', { class: 'tree-turn' });
      return h('li', {}, h('div', { class: 'sc-row' }, turn, h('label', {}, h('input', { type: 'radio', name: 'sc-folder', value: f.path, checked: SC.folders[t.root] === f.path, onchange: () => picked(f.path) }), f.name)), kids);
    };
    return async (into) => {
      const r = await guard(() => api(`/api/folders?volume_id=${encodeURIComponent(t.volume_id)}&path=`));
      if (r) put(into, h('ul', {}, row({ name: 'The whole drive', path: '' }), r.folders.map(row)));
    };
  };

  const picker = (info) => {
    const usable = info.targets.filter((t) => !t.cant);
    if (!usable.some((t) => t.root === SC.pick)) SC.pick = ((usable.find((t) => t.guess !== null) || (usable.length === 1 && usable[0])) || {}).root || null;
    const go = h('button', { class: 'primary sc-go', disabled: !SC.pick || !!info.busy, onclick: (e) => {
      const t = usable.find((x) => x.root === SC.pick);
      start(e.currentTarget, { volume_id: t.volume_id, root: t.root, folder: SC.folders[t.root], how: 'new' });
    } }, 'Check the copy');
    const cards = info.targets.map((t) => {
      if (SC.folders[t.root] == null) SC.folders[t.root] = t.guess || '';
      const at = h('span', {}), say = () => { at.textContent = SC.folders[t.root] ? `In the folder ${scPath(SC.folders[t.root])}` : 'The whole drive'; };
      const into = h('div', { class: 'sc-tree', hidden: true });
      const radio = h('input', { type: 'radio', name: 'sc-drive', id: `sc-${t.volume_id}`, disabled: !!t.cant, checked: SC.pick === t.root, onchange: () => { SC.pick = t.root; go.disabled = !!info.busy; } });
      say();
      return h('div', { class: 'sc-drive' + (t.cant ? ' off' : '') }, radio, h('div', { class: 'sc-text' },
        h('label', { for: `sc-${t.volume_id}` }, h('b', {}, `${t.label || 'Drive'} (${t.letter})`)),
        t.cant ? h('span', { class: 'small warn' }, t.cant) : t.guess !== null ? h('span', { class: 'small ok' }, 'This looks like a copy of your drive.') : null,
        t.cant ? null : h('div', { class: 'sc-where small' }, at, h('button', { class: 'link', onclick: async () => {
          into.hidden = !into.hidden;
          if (!into.children.length) await tree(t, (p) => { SC.folders[t.root] = p; SC.pick = t.root; radio.checked = true; go.disabled = !!info.busy; say(); })(into);
        } }, 'Pick a folder')), into));
    });
    return h('div', { class: 'sc-pick' }, h('h3', {}, 'Which drive has the copy?'),
      info.targets.length ? h('div', { class: 'sc-drives' }, cards) : h('div', { class: 'empty' }, h('p', {}, 'No other drive is plugged in.'), h('p', { class: 'small muted' }, 'Plug in the drive with your second copy, then look again.')),
      h('div', { class: 'row' }, info.targets.length ? go : null, h('button', { onclick: load }, 'Look again')),
      info.targets.length ? h('p', { class: 'small muted' }, 'A big drive takes several hours.') : null,
      info.busy ? h('p', { class: 'small warn' }, info.busy) : null);
  };

  const draw = (info) => {
    const last = info.last;
    const error = !last && info.job && info.job.state === 'failed' ? h('p', { class: 'warn' }, info.job.detail) : null;
    put(box, intro(), error, last ? result(last, info) : null, last ? h('details', { class: 'sc-other' }, h('summary', {}, 'Check another copy'), picker(info)) : picker(info), askAgainLine(info.went_on, load));
  };

  await load();
};
