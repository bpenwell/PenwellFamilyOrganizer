'use strict';
/* Archive or delete all the extras on one tab of Duplicates at once (`dupes.still_so`, POST /api/duplicates/all). That can be
   thousands of photos after one click, so it asks twice: first what goes and what stays, with a few of the sets as a sample, then
   once more, with DELETE typed for deleting for good. The question about a second copy (copycheck.js) comes on top of that.
   Only the sets the page is showing count: this tab, this "Show" choice, and none that were put off for later. */

const ALL_WORDS = {
  exact: (n) => `${n.toLocaleString()} exact ${n === 1 ? 'copy' : 'copies'}`,
  same: (n) => `${n.toLocaleString()} nearly identical ${n === 1 ? 'photo' : 'photos'}`,
  similar: (n) => `${n.toLocaleString()} look-alike${n === 1 ? '' : 's'}`,
};

// What goes: every extra of these sets, apart from photos in folders the app leaves alone, and (unless `documents`) ones beside documents.
function allPlan(groups, keep, documents) {
  const p = { sets: [], groups: [], n: 0, bytes: 0, never: 0, documents: 0, people: 0, maybe: 0 };
  for (const g of groups) {
    const picked = g.items.find((x) => x.id === keep[g.key] && !x.archived);  // the one that stays is never one in the Archive
    const keepId = picked ? picked.id : g.keep;
    const goes = g.items.filter((x) => {
      if (x.id === keepId || x.archived) return false;
      if (x.held === 'never' || x.part_of) { p.never += 1; return false; }
      if (x.held === 'documents') { p.documents += 1; return !!documents; }
      return true;
    });
    if (!goes.length) continue;
    p.sets.push({ ids: goes.map((x) => x.id), keep_id: keepId });
    p.groups.push({ stays: g.items.find((x) => x.id === keepId), goes });
    p.n += goes.length;
    p.bytes += goes.reduce((a, x) => a + (x.size || 0), 0);
    if (g.people) p.people += 1; else if (g.maybe) p.maybe += 1;
  }
  return p;
}

// The button on the tab. Without the ones beside documents there may be nothing left: then the dialog still offers those.
function allButton(tier, groups, keep, after) {
  const p = allPlan(groups, keep, false);
  if (!p.n && !p.documents) return null;
  return h('button', { class: 'danger dup-all', onclick: () => allFlow(tier, groups, keep, after) },
    p.n ? `Archive or delete all ${p.n.toLocaleString()}…` : 'Archive or delete all…');
}

function allSample(p) {
  const at = [...new Set([0, Math.floor(p.groups.length / 2), p.groups.length - 1])].filter((i) => p.groups[i]);
  const pic = (x, stays) => h('figure', { class: stays ? 'stays' : '' },
    x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, title: x.path }) : h('div', { class: 'fd-noimg' }),
    h('figcaption', { class: 'small' }, stays ? 'Stays' : 'Goes'));
  return h('div', { class: 'dup-all-sample' }, at.map((i) => {
    const { stays, goes } = p.groups[i];
    return h('div', { class: 'dup-all-set' }, pic(stays, true), goes.slice(0, 2).map((x) => pic(x)),
      goes.length > 2 ? h('span', { class: 'small muted' }, `+${goes.length - 2}`) : null);
  }));
}

function allFlow(tier, groups, keep, after) {
  let documents = false;
  const show = DUP_SHOW.find(([k]) => k === DUP.show);
  const body = h('div', { class: 'dup-all-ask' });
  const title = () => modalBox().querySelector('h2');
  const modalBox = () => body.closest('.modal');
  let p, archive, forGood;
  const draw = () => {
    p = allPlan(groups, keep, documents);
    put(body,
      !p.n ? null : h('p', {}, h('b', {}, p.sets.length === 1 ? 'The photo marked Keep stays.' : `In each of the ${plural(p.sets.length, 'set')}, the photo marked Keep stays.`),
        ` ${p.n === 1 ? 'The other one goes' : 'The others go'} (${fmtBytes(p.bytes)}).`),
      tier === 'similar' ? h('p', { class: 'warn' }, 'Look-alikes can be different photos, taken moments apart. Look through the sets first if you aren\'t sure.') : null,
      tier === 'same' ? h('p', { class: 'warn' }, 'A few of these may be two photos taken a moment apart.') : null,
      allSample(p),
      DUP.show !== 'all' ? h('p', {}, `Only the sets under “${show[1]}” are part of this.`) : null,
      (p.people || p.maybe) && DUP.show === 'all' ? h('p', { class: 'small muted' }, p.people ? `${plural(p.people, 'set')} ${p.people === 1 ? 'has' : 'have'} people in the photos. ` : '',
        p.maybe ? `${plural(p.maybe, 'set')} may have people in the photos.` : '',
        infoTip('To leave those out, close this and pick “No people” under Show. Then only the sets without people are part of it.')) : null,
      p.never ? h('p', { class: 'small muted' }, `${plural(p.never, 'more photo')} ${p.never === 1 ? 'stays, because it is in a folder' : 'stay, because they are in folders'} the app leaves alone.`) : null,
      p.documents ? h('label', { class: 'dup-all-docs' }, h('input', { type: 'checkbox', checked: documents, onchange: (e) => { documents = e.target.checked; draw(); body.querySelector('.dup-all-docs input').focus(); } }),
        ` Also ${p.documents === 1 ? '1 photo that sits' : `${p.documents.toLocaleString()} photos that sit`} beside documents`,
        infoTip('Somebody may have put them there on purpose, for example for school or work. They stay unless you tick this.')) : null,
      h('p', {}, h('b', {}, 'Archive'), ' sets them aside on this drive. You can put them all back. ', h('b', {}, 'Delete for good'), ' removes them from the drive. That can\'t be undone.',
        infoTip('Either way, their tags, stories and best date go to the photo you keep. Archiving doesn\'t free up space, because the files stay on this drive.')),
      p.n ? copyLine(p.sets.flatMap((s) => s.ids)) : null);
    if (!modalBox()) return;
    title().textContent = `Archive or delete all ${ALL_WORDS[tier](p.n)}?`;
    archive.disabled = forGood.disabled = !p.n;
  };
  draw();
  modal(`Archive or delete all ${ALL_WORDS[tier](p.n)}?`, body, (close) => [h('button', { onclick: close }, 'Cancel'),
    forGood = h('button', { class: 'danger', disabled: !p.n, onclick: () => { close(); allSure('delete', tier, p, after); } }, 'Delete for good…'),
    archive = h('button', { class: 'primary', disabled: !p.n, onclick: () => { close(); allSure('archive', tier, p, after); } }, 'Archive…')], 'wide');
}

// The second question. Nothing has happened yet.
function allSure(action, tier, p, after) {
  const del = action === 'delete';
  const photos = plural(p.n, 'photo');
  const word = del ? h('input', { type: 'text', autocomplete: 'off', autocapitalize: 'characters', spellcheck: 'false', 'aria-label': 'Type DELETE' }) : null;
  const typed = () => !del || word.value.trim().toUpperCase() === 'DELETE';
  let go;
  const start = async (close) => {
    if (!typed() || go.disabled) return;
    const started = await archiveJob(action, p.sets, p.n, after, go, false, { tier });
    go.disabled = !typed();
    if (started) close();
  };
  modal(del ? `Delete ${photos} for good?` : `Archive ${photos}?`, h('div', { class: 'dup-all-sure' },
    h('p', {}, del ? 'They\'re removed from the drive and won\'t be in the Recycle Bin or Trash. ' : 'They leave your library and wait in Manage › Clean up › Archive. ',
      h('b', {}, del ? 'This can\'t be undone.' : 'You can put them all back.')),
    h('p', {}, p.sets.length === 1 ? 'One photo stays.' : `One photo stays in each of the ${plural(p.sets.length, 'set')}.`),
    del ? h('label', {}, h('span', {}, 'Type DELETE to go on'), word) : null),
  (close) => {
    go = h('button', { class: del ? 'danger' : 'primary', disabled: del, onclick: () => start(close) }, `${del ? 'Delete' : 'Archive'} ${photos}`);
    if (word) {
      word.addEventListener('input', () => { go.disabled = !typed(); });
      word.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); start(close); } });
    }
    return [h('button', { onclick: close }, 'Cancel'), go];
  });
}

// How it goes and how it went, at the top of Duplicates. Archiving can be taken back from here.
const ALL = { job: null, sets: new Map(), hidden: new Set(), box: null };  // hidden: ones somebody closed, or from before this page
const allRunning = (st) => JOB_ON.includes(st.state) && (st.batches || []).some((b) => b.tier && ['waiting', 'working'].includes(b.state));
function allPanel() {
  ALL.box = h('div', { class: 'dup-all-now', 'aria-live': 'off' });
  drawAll(ALL.job);
  return ALL.box;
}
// Opened again (or in a new window) while one is going on: follow it here too.
async function followAll() {
  const st = await apiRaw('/api/delete').catch(() => null);
  if (!st || !st.batches) return;
  for (const b of st.batches) if (!ALL.sets.has(b.id) && !['waiting', 'working'].includes(b.state)) ALL.hidden.add(b.id);
  drawAll(st);
  if (allRunning(st)) followGoing();
}
function drawAll(st) {
  if (!st) return;
  ALL.job = st;
  if (!ALL.box || !ALL.box.isConnected && ALL.box.childNodes.length) return;
  put(ALL.box, (st.batches || []).filter((b) => b.tier && !ALL.hidden.has(b.id)).map((b) => (['waiting', 'working'].includes(b.state) ? allGoing(st, b) : allWent(b))));
}
function allGoing(st, b) {
  const pct = b.files ? Math.min(100, Math.round((b.done / b.files) * 100)) : 0;
  const how = b.state === 'waiting' ? 'Starts when the one before is done' : st.state !== 'working' ? JOB_STATE[st.state]
    : st.note ? `${st.note}…` : `${b.done.toLocaleString()} of ${b.files.toLocaleString()} · ${pct}%${st.eta_seconds ? ` · ${fmtEta(st.eta_seconds)}` : ''}`;
  return h('section', { class: 'panel dup-all-panel' },
    h('div', { class: 'row' }, h('b', {}, `${JOB_WORDS[b.action][0]} ${ALL_WORDS[b.tier](b.files)}`), h('span', { class: 'small muted' }, how), h('span', { class: 'spacer' }),
      st.can_pause && b.state === 'working' && ['working', 'paused'].includes(st.state) ? h('button', { onclick: () => guard(() => api(`/api/jobs/delete/${st.state === 'paused' ? 'resume' : 'pause'}`, {})) }, st.state === 'paused' ? 'Go on' : 'Pause') : null,
      h('button', { disabled: st.state === 'stopping', title: 'What is done stays done. The rest stays where it is.', onclick: () => guard(() => api('/api/jobs/delete/stop', {})) }, 'Stop')),
    h('div', { class: 'bar big' }, h('i', { style: { width: `${pct}%` } })));
}
function allWent(b) {
  const n = b.action === 'delete' ? b.deleted : b.archived;
  const sets = ALL.sets.get(b.id);
  const shut = () => { ALL.hidden.add(b.id); ALL.sets.delete(b.id); drawAll(ALL.job); };
  return h('section', { class: 'panel dup-all-panel' },
    h('div', { class: 'row' }, h('b', {}, `${b.state === 'stopped' ? 'Stopped. ' : ''}${JOB_WORDS[b.action][1]} ${plural(n, 'photo')}`),
      h('span', { class: 'small muted' }, b.action === 'delete' ? (b.freed ? `Your drive has ${fmtBytes(b.freed)} more room.` : '') : n ? 'They\'re in Manage › Clean up › Archive.' : ''), h('span', { class: 'spacer' }),
      b.action === 'archive' && n && sets ? h('button', { class: 'dup-all-undo', onclick: async (e) => { DUP.tier = b.tier; if (await archiveJob('restore', sets, n, null, e.currentTarget)) shut(); } }, `Undo: put ${n === 1 ? 'it' : `all ${n.toLocaleString()}`} back`) : null,
      h('button', { class: 'primary', onclick: shut }, 'OK')),
    b.state === 'failed' ? h('p', { class: 'warn' }, 'Something went wrong before the end, so the rest stayed where it was.') : null,
    b.failed ? [h('p', {}, `${plural(b.failed, 'photo')} stayed where ${b.failed === 1 ? 'it was' : 'they were'}:`),
      h('ul', { class: 'small' }, b.reasons.map(([k, why]) => h('li', {}, `${k.toLocaleString()}: ${why}`)))] : null);
}
