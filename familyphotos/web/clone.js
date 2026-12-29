'use strict';
/* Manage › Copy drive (clone.py): the last step of Manage. The library on another drive, for a family
   member: every photo, video, name, tag and story, plus the app. Anything else on this drive (tax papers, an old
   backup) is listed unticked with its size, folded, and only goes when it's picked. It can go into a folder on the other drive. This drive is only read, nothing on
   the other drive is overwritten, hidden photos never go, and a stopped copy picks up where it left off.
   When folders have labels (Your folders), only the ticked ones go: Family, until somebody ticks another.
   A copy made earlier can be brought up to date: only what's new goes onto it (clone_update.py). */

const CLONE = { info: null, pick: null, archive: false, extras: new Set(), resumed: null, news: {}, into: {}, others: false,
  labels: new Set(['Family']), upd: {}, keep: new Set(), updKeep: {} }; // labels that go along: for a new copy, and for each copy made earlier. `keep`: 'speech' and 'pets' that don't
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
// the same numbers with only the ticked labels. `rest` is the app and the previews
function cloneEst(est) {
  if (!(est.labels || []).length) return est;
  const on = est.groups.filter((g) => g.labels.some((l) => CLONE.labels.has(l)));  // a folder with two labels goes along once
  const sum = (list, k) => list.reduce((n, x) => n + x[k], 0);
  const out = { ...est };
  for (const k of ['files', 'documents', 'bytes', 'big', 'archived', 'archived_bytes', 'archived_big']) out[k] = sum(on, k);
  out.bytes += est.rest;
  out.others = est.others.map((o) => {
    const its = Object.entries(o.labels || {}).filter(([l]) => l.split('\n').some((x) => CLONE.labels.has(x))).map(([, x]) => x);
    return { ...o, files: sum(its, 'files'), bytes: sum(its, 'bytes'), media: sum(its, 'media'), big: sum(its, 'big') };
  }).filter((o) => o.files);
  return out;
}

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
const cloneWhere = (t) => (!t.label || t.label === t.letter ? t.letter || 'the drive' : `${t.label} (${t.letter})`);
const cloneTo = (t) => { const f = cloneFolderName(t); return f ? `the folder “${f}” on ${cloneWhere(t)}` : cloneWhere(t); };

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
  if (job && CLONE_ACTIVE.includes(job.state)) { put(box, h('h2', {}, 'Copy drive'), cloneProgress(job, () => reload())); return; }
  if (!info.estimate) { setTimeout(() => { if (box.isConnected && CLONE.token === token) reload(); }, 500); return; } // the copy is just ending
  const draw = () => cloneDraw(box, CLONE.info, draw, reload);
  draw();
  // the drive is measured in the background: exact sizes and the other folders come in when they're ready, and nothing waits for them
  const poll = async () => {
    if (CLONE.token !== token || !box.isConnected || S.tool !== 'clone' || !CLONE.info.estimate.measuring) return;
    const r = await api('/api/clone').catch(() => null);
    if (CLONE.token !== token || !box.isConnected) return;
    if (r && r.estimate && !r.estimate.measuring && !document.querySelector('.modal')) { CLONE.info = r; draw(); return; }
    setTimeout(poll, 2000);
  };
  if (info.estimate.measuring) setTimeout(poll, 500);
};

function cloneDraw(box, info, draw, reload) {
  const all = info.estimate;
  const job = info.job;
  const usableLabels = (all.labels || []).map((l) => l.name);
  if (CLONE.labels.size && !usableLabels.some((l) => CLONE.labels.has(l))) CLONE.labels = new Set(['Family']);
  let est = cloneEst(all);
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
    CLONE.labels = new Set(on.resume_with.labels || usableLabels);
    CLONE.keep = new Set(on.resume_with.kept_back);
    est = cloneEst(all);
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
        h('b', {}, cloneWhere(t)),
        h('span', { class: 'small muted' }, t.free != null ? `${fmtBytes(t.free)} free of ${fmtBytes(t.total)}` : t.type),
        t.cant ? h('span', { class: 'small warn' }, t.cant)
          : !fits ? h('span', { class: 'small warn' }, `Not enough room: the copy needs about ${fmtBytes(sum.bytes)}.`)
            : t.resume ? h('span', { class: 'small ok' }, 'A copy here isn\'t finished. It picks up where it left off.')
              : t.update ? h('span', { class: 'small ok' }, `A copy of this library, ${cloneAge(t.update)}. You can bring it up to date.`)
                : (t.holds || []).length ? h('span', { class: 'small muted clone-holds' }, `On it now: ${cloneNames(t.holds)}`) : null,
        !off && !t.update && t.small_files && sum.big ? h('span', { class: 'small warn clone-fat' }, cloneFat(sum.big)) : null));
  });
  const lastJob = job && ['done', 'stopped', 'failed'].includes(job.state) ? cloneResult(job, info, reload) : null;
  const shop = info.shop_url ? h('a', { class: 'clone-drive clone-shop', href: info.shop_url, target: '_blank', rel: 'noopener' },
    h('span', { class: 'clone-drive-text' }, h('b', {}, 'Need another drive?'),
      h('span', { class: 'small muted' }, 'We\'ll mail you a new one with Hand-Down Drive already on it. US only.'),
      h('span', { class: 'clone-shop-go' }, 'Order a drive'))) : null;

  put(box, cloneIntro(est), lastJob,
    h('h3', {}, 'Copy from'),
    h('div', { class: 'panel clone-what' + (upd ? ' clone-news' : '') }, cloneFrom(),
      upd ? cloneNewsLines(upd, tick, info.can_keep) : [
        cloneLabels(all.labels || [], CLONE.labels, tick),
        h('div', { class: 'clone-size' },
          h('b', {}, `About ${fmtBytes(sum.bytes)}`),
          h('span', { class: 'muted' }, ` · ${plural(est.files, 'photo')}${est.documents ? ` and ${plural(est.documents, 'document')}` : ''}`)),
        est.gone ? h('p', { class: 'small warn' }, `${plural(est.gone, 'file')} in your library ${est.gone === 1 ? 'isn\'t' : 'aren\'t'} on this drive any more, so the copy won't have ${est.gone === 1 ? 'it' : 'them'}. If you moved ${est.gone === 1 ? 'it' : 'them'}, look for new photos first.`) : null,
        est.archived ? tick('clone-archive', CLONE.archive, (v) => { CLONE.archive = v; },
          'Include archive', h('span', { class: 'small muted' }, ` · ${plural(est.archived, 'photo')}, ${fmtBytes(est.archived_bytes)}`)) : null,
        cloneKeep(info.can_keep, CLONE.keep, tick),
        est.failed ? h('p', { class: 'small warn' }, 'The rest of the drive couldn\'t be checked, so only your library goes. Look again to try once more.') : null,
        cloneOthers(est, tick),
        cloneCantGo(est)]),
    h('h3', {}, 'Copy to'),
    info.targets.length ? null : h('p', { class: 'clone-none' }, 'Plug in another drive, then press Look again.'),
    info.targets.length || shop ? h('div', { class: 'clone-drives' }, driveCards, shop) : null,
    on && on.can_folder ? cloneFolderPick(on, draw) : null,
    h('div', { class: 'row clone-actions' },
      h('button', { class: 'primary', disabled: !CLONE.pick || !!(upd && (CLONE.news[upd.volume_id] || {}).error) || (usableLabels.length > 0 && !(upd ? cloneUpd(upd) : CLONE.labels).size), onclick: () => (upd ? cloneConfirmUpdate(upd, reload) : cloneConfirm(CLONE.info, reload)) },
        upd ? 'Update the copy…' : 'Make the copy…'),
      h('button', { onclick: () => reload({ again: true }) }, 'Look again')),
    info.busy ? h('p', { class: 'small warn' }, info.busy) : null);
}

// the drive that's open, said out loud: it's the one that is copied
function cloneFrom() {
  return h('div', { class: 'clone-from' }, h('b', {}, S.drive ? cloneWhere(S.drive) : S.lib.name), h('span', { class: 'badge ok' }, 'The drive you\'re on'));
}

// which folders go along, by what they're for. What stays leaves nothing on the copy (clone.py)
function cloneLabels(list, on, tick, made) {  // `made`: for a copy that was made earlier
  const folders = h('button', { class: 'link', type: 'button', onclick: () => { S.tool = 'labels'; renderView(); } }, 'Your folders');
  if (!list.length) return made ? null : h('p', { class: 'small muted clone-labels-none' }, 'Every photo goes along. To keep some here, such as house or work photos, label their folder in ', folders, '.');
  const there = list.filter((l) => l.there && !on.has(l.name));
  const stay = list.filter((l) => !on.has(l.name)).map((l) => l.name);
  return h('fieldset', { class: 'clone-labels' }, h('legend', {}, 'Which photos go along'),
    list.map((l, i) => tick(`clone-l${i}`, on.has(l.name), (v) => { if (v) on.add(l.name); else on.delete(l.name); },
      h('b', {}, l.name), h('span', { class: 'small muted' }, ` · ${plural(l.files, 'photo')}${l.documents ? ` and ${plural(l.documents, 'document')}` : ''}, ${fmtBytes(l.bytes)}`))),
    h('p', { class: 'small muted clone-labels-stay' }, !on.size ? 'Select at least one.' : stay.length ? `${cloneNames(stay)} ${stay.length === 1 ? 'stays' : 'stay'} on this drive.${made ? '' : ` The copy won't show that ${stay.length === 1 ? 'it exists' : 'they exist'}.`} ` : 'Everything goes along. ', folders),
    there.length ? h('p', { class: 'small warn clone-there' }, `${there.map((l) => `${plural(l.there, `${l.name} photo`)}`).join(' and ')} ${there.length === 1 && there[0].there === 1 ? 'is' : 'are'} on this copy already, and will stay there.`) : null);
}

// what somebody may not want to hand over although the photos go. Nothing to leave out, no line
const cloneKeepable = (can) => [['speech', can && can.speech], ['pets', can && (can.pets || can.pets_found)]].filter(([, n]) => n).map(([k]) => k);
const CLONE_KEEP = { speech: 'what was said in your videos', pets: 'your pets' };
function cloneKeep(can, keep, tick, made) {  // `made`: for a copy that was made earlier
  const line = { speech: ['What was said in your videos', can.speech ? ` · ${plural(can.speech, 'video')}` : '', 'The words the app wrote down, so they can search for them. The videos go along with their sound either way.'],
    pets: ['Your pets', can.pets ? ` · ${plural(can.pets, 'name')}` : '', 'Their names, and which photos they\'re in. The photos go along either way.'] };
  const list = cloneKeepable(can);
  if (!list.length) return null;
  const off = list.filter((k) => keep.has(k));
  return h('fieldset', { class: 'clone-labels clone-keep' }, h('legend', {}, 'What goes with them'),
    list.map((k) => h('div', { class: 'clone-keep-line' }, tick(`clone-k-${k}`, !keep.has(k), (v) => { if (v) keep.delete(k); else keep.add(k); }, line[k][0], h('span', { class: 'small muted' }, line[k][1])), infoTip(line[k][2]))),
    made && off.length ? h('p', { class: 'small muted clone-labels-stay' }, 'If some of it is on the copy already, it stays there.') : null);
}
// "Not on the copy: your pets."
const cloneKept = (list) => (list && list.length ? h('p', { class: 'small clone-kept' }, h('b', {}, 'Not on the copy: '), `${cloneNames(['pets', 'speech'].filter((k) => list.includes(k)).map((k) => CLONE_KEEP[k]))}.`) : null);

// folders that aren't in the library: folded, with what they come to in the line that opens them
function cloneOthers(est, tick) {
  const all = est.others;
  if (!all.length) return null;
  const picked = all.filter((o) => CLONE.extras.has(o.name));
  const media = all.reduce((n, o) => n + (o.media || 0), 0);
  const size = (list) => fmtBytes(list.reduce((n, o) => n + o.bytes, 0));
  return h('details', { class: 'clone-others', open: CLONE.others, ontoggle: (e) => { CLONE.others = e.currentTarget.open; } },
    h('summary', {}, 'Add folders that aren\'t in your library',
      h('span', { class: 'small muted' }, picked.length ? ` · ${picked.length} of ${all.length} selected, ${size(picked)}` : ` · ${all.length}, ${size(all)}`),
      media ? h('span', { class: 'small warn' }, ` · ${plural(media, 'photo')} in them`) : null),
    all.length > 1 ? tick('clone-all', all.every((o) => o.work || CLONE.extras.has(o.name)), (v) => { CLONE.extras = new Set(v ? all.filter((o) => !o.work).map((o) => o.name) : []); },
      h('b', {}, all.some((o) => o.work) ? 'All but the ones you left out' : 'All of it'), h('span', { class: 'small muted' }, ` · ${size(all.filter((o) => !o.work))}`)) : null,
    all.map((o, i) => tick(`clone-x${i}`, CLONE.extras.has(o.name), (v) => { if (v) CLONE.extras.add(o.name); else CLONE.extras.delete(o.name); },
      cloneFolder(o), h('span', { class: 'small muted' }, `${o.work ? ' · left out' : ''} · ${plural(o.files, 'file')}, ${fmtBytes(o.bytes)}`),
      o.media ? h('span', { class: 'small warn' }, ` · ${plural(o.media, 'photo')} not in your library yet`) : null)));
}

// where on that drive: a folder of its own when there is something on it already, else straight on the drive
const cloneSame = (a, b) => a.trim().toLowerCase() === b.trim().toLowerCase();
function cloneInto(t) {
  if (!t.can_folder) return { how: 'top' };
  const was = CLONE.into[t.volume_id];
  if (was && (was.how !== 'old' || t.folders.includes(was.name))) return was;
  const plain = (S.lib.name || '').replace(/[<>:"/\\|?*]/g, ' ').replace(/\s+/g, ' ').replace(/^[\s.$]+|[\s.]+$/g, '').slice(0, 60) || 'Family Photos';
  let name = plain;
  for (let i = 2; (t.holds || []).some((f) => cloneSame(f, name)); i++) name = `${plain} ${i}`;
  return CLONE.into[t.volume_id] = { how: (t.holds || []).length ? 'new' : 'top', name };
}
const cloneFolderName = (t) => { const at = cloneInto(t); return at.how === 'top' ? '' : (at.how === 'old' ? at.name : at.name.trim()); };
function cloneFolderPick(t, draw) {
  const at = cloneInto(t);
  const go = document.activeElement && document.activeElement.id;
  const pick = h('select', { id: 'clone-into', onchange: () => {
    const [how, name] = [pick.value.slice(0, 3), pick.value.slice(4)];
    if (how === 'new') delete CLONE.into[t.volume_id];
    CLONE.into[t.volume_id] = how === 'new' ? { how, name: cloneInto(t).name } : { how, name };
    draw();
    const again = document.getElementById('clone-into');
    if (again) again.focus();
  } },
  h('option', { value: 'new', selected: at.how === 'new' }, 'A new folder'),
  h('option', { value: 'top', selected: at.how === 'top' }, 'No folder'),
  t.folders.length ? h('optgroup', { label: 'Folders on this drive' }, t.folders.map((f) => h('option', { value: `old:${f}`, selected: at.how === 'old' && at.name === f }, f))) : null);
  const name = at.how === 'new' ? h('input', { type: 'text', id: 'clone-folder', maxlength: 80, value: at.name, 'aria-label': 'Name of the new folder', oninput: () => { at.name = name.value; } }) : null;
  if (name && go === 'clone-folder') setTimeout(() => name.isConnected && name.focus());
  return h('div', { class: 'clone-into' }, h('label', { for: 'clone-into' }, `Folder on ${cloneWhere(t)}`), h('div', { class: 'row' }, pick, name));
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
  api(`/api/clone/news?volume_id=${encodeURIComponent(t.volume_id)}`).then((d) => { n.data = d; if (!CLONE.updKeep[t.volume_id]) CLONE.updKeep[t.volume_id] = new Set(d.kept_back); if (!CLONE.upd[t.volume_id]) CLONE.upd[t.volume_id] = new Set(d.going); }, (e) => { n.error = e.message; })
    .then(() => { if (CLONE.news === mine && CLONE.pick === t.volume_id && !document.querySelector('.modal')) draw(); });
}

const cloneNewsCount = (d) => [d.files || !d.documents ? plural(d.files, 'new photo') : null,
  d.documents ? plural(d.documents, 'new document') : null].filter(Boolean).join(' and ');

const cloneUpdKeep = (t) => CLONE.updKeep[t.volume_id] || new Set();
const cloneUpd = (t) => CLONE.upd[t.volume_id] || new Set();
// what's new with only the ticked labels
function cloneNewsPicked(t, d) {
  if (!d || !d.labels.length) return d;
  const on = d.groups.filter((g) => g.labels.some((l) => cloneUpd(t).has(l)));
  return { ...d, ...Object.fromEntries(['files', 'documents', 'bytes', 'big'].map((k) => [k, on.reduce((n, l) => n + l[k], 0)])) };
}

function cloneNewsLines(t, tick, can) {
  const { data, error } = CLONE.news[t.volume_id] || {};
  if (error) return h('p', { class: 'small warn' }, error);
  const d = cloneNewsPicked(t, data);
  if (!d) return h('p', { class: 'small muted' }, 'Looking for what\'s new since this copy…');
  const some = d.files + d.documents;
  return [
    cloneLabels(data.labels, cloneUpd(t), tick, true),
    h('div', { class: 'clone-size' }, h('b', {}, some ? cloneNewsCount(d) : 'No new photos'),
      h('span', { class: 'muted' }, some ? ` · ${fmtBytes(d.bytes)}, since the copy was ${cloneAge(t.update)}` : ` since the copy was ${cloneAge(t.update)}`)),
    cloneKeep(can, cloneUpdKeep(t), tick, true),
    h('p', { class: 'small' }, 'Names, tags, dates and stories you added or changed here since then go along too.'),
    h('p', { class: 'small muted' }, 'What they changed on the copy stays. Photos you\'ve since hidden, deleted or cropped here are still on it as they were.'),
    d.older ? h('p', { class: 'small muted' }, `${plural(d.older, 'older photo')} here ${d.older === 1 ? 'isn\'t' : 'aren\'t'} on the copy, because ${d.older === 1 ? 'it was' : 'they were'} left out or taken off. ${d.older === 1 ? 'It stays' : 'They stay'} off.`) : null,
    t.small_files && d.big ? h('p', { class: 'small warn clone-fat' }, cloneFat(d.big)) : null,
    t.free != null && some && !cloneFits(t, d.bytes) ? h('p', { class: 'small warn' }, 'There isn\'t enough room on that drive for all of them. Make some room on it first.') : null];
}

function cloneConfirmUpdate(t, reload) {
  const all = (CLONE.news[t.volume_id] || {}).data;
  if (!all && (CLONE.info.estimate.labels || []).length) { toast('Still looking for what\'s new. Try again in a moment.'); return; }
  const d = cloneNewsPicked(t, all);  // still being looked for: the update finds it by itself
  modal('Update the copy?', h('div', {},
    h('p', {}, !d ? `Add what's new here to ${cloneWhere(t)}: photos, names, tags, dates and stories.`
      : d.files + d.documents ? `Add ${cloneNewsCount(d)} (${fmtBytes(d.bytes)}) to ${cloneWhere(t)}, with the names, tags, dates and stories you've changed here.`
      : `Bring the names, tags, dates and stories on ${cloneWhere(t)} up to date.`),
    h('p', { class: 'small muted' }, 'Nothing on this drive changes, and no file on the copy is changed or removed. If the copy is open in Hand-Down Drive, close it first.')),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      if (!await cloneStart(e.currentTarget, t.volume_id, false, [], { labels: all && all.labels.length ? [...cloneUpd(t)] : null, kept_back: all ? [...cloneUpdKeep(t)] : null })) return;
      close();
      reload();
    } }, 'Update the copy')]);
}

const CLONE_ONLY_ON = {  // the drive's format decides (platforms.only_on)
  'not-mac': 'This drive opens on Windows and Linux, but not on a Mac. For somebody with a Mac, use a drive formatted as exFAT.',
  mac: 'This drive opens only on a Mac. For somebody with another computer, use a drive formatted as exFAT.',
  linux: 'This drive opens only on Linux. For somebody with another computer, use a drive formatted as exFAT.',
};
const cloneFat = (n) => `This drive can't hold files over 4 GB, so ${plural(n, 'big file')} would be left out. Use another drive, or have this one formatted as exFAT first (that erases it).`;

function cloneIntro(est) {
  const stay = est.private || [];
  return h('div', { class: 'clone-intro' },
    h('h2', {}, 'Copy drive'),
    h('ul', { class: 'clone-how muted' },
      h('li', {}, 'Copies your photos, names, tags and stories, and the app ', infoTip('What the app learned about faces goes along, so it knows them there too. So does what you wrote about people, such as birthdays, where they live and notes.')),
      h('li', {}, 'Hidden photos never go'),
      stay.length ? h('li', { class: 'clone-private' }, `Private and left-out folders stay here: ${cloneNames(stay.map((p) => p.replace(/\//g, ' › ')))}`) : null));
}

function cloneConfirm(info, reload) {
  const t = info.targets.find((x) => x.volume_id === CLONE.pick);
  if (!t) return;
  const est = cloneEst(info.estimate);
  const labels = (info.estimate.labels || []).map((l) => l.name);
  const apart = labels.filter((l) => !CLONE.labels.has(l));
  const sum = clonePicked(est);
  const with_ = [CLONE.archive && est.archived ? 'archived photos' : null, ...sum.others.map(cloneFolder)].filter(Boolean);
  const stay = est.others.filter((o) => !CLONE.extras.has(o.name));
  const folder = cloneFolderName(t);
  if (cloneInto(t).how === 'new' && !folder) { toast('Give the new folder a name first.'); return; }
  const name = h('input', { type: 'text', id: 'clone-name', maxlength: 80, value: CLONE.name != null ? CLONE.name : S.lib.name || '', oninput: () => { CLONE.name = name.value; } });
  const note = h('textarea', { id: 'clone-note', rows: 2, maxlength: 600, placeholder: 'Merry Christmas, Dad. It\'s all here.', oninput: () => { CLONE.note = note.value; } }, CLONE.note || '');
  modal(t.resume ? 'Finish the copy?' : 'Make the copy?', h('div', {},
    h('p', {}, `Copy about ${fmtBytes(sum.bytes)} to ${cloneTo(t)}: ${apart.length ? `your ${cloneNames(labels.filter((l) => CLONE.labels.has(l)))} photos` : 'your library'}${with_.length ? ', and also:' : '.'}`),
    with_.length ? h('ul', { class: 'clone-with' }, with_.map((x) => h('li', {}, x))) : null,
    apart.length ? h('p', { class: 'small warn clone-apart' }, `Not on the copy: ${cloneNames(info.estimate.labels.filter((l) => apart.includes(l.name)).map((l) => `${l.name} (${plural(l.files, 'photo')})`))}.`) : null,
    cloneKept(cloneKeepable(info.can_keep).filter((k) => CLONE.keep.has(k))),
    info.estimate.measuring ? h('p', { class: 'small muted clone-stay' }, 'Folders on this drive that aren\'t in your library stay here.') : null,
    stay.length ? h('p', { class: 'small warn clone-stay' }, `Staying here, not on the copy: ${cloneNames(stay.map(cloneFolder))}.`) : null,
    t.small_files && sum.big ? h('p', { class: 'small warn' }, cloneFat(sum.big)) : null,
    t.only_on ? h('p', { class: 'small muted' }, CLONE_ONLY_ON[t.only_on]) : null,
    h('label', { class: 'clone-field' }, h('span', {}, 'What the copy is called'), name),
    h('label', { class: 'clone-field' }, h('span', {}, 'A note for them, shown when they first open it (optional)'), note),
    t.resume ? h('p', { class: 'small muted' }, 'What\'s there already is kept, and what doesn\'t belong to the copy any more is taken off that drive again. Names and tags on the copy become the same as here.') : null,
    h('p', { class: 'small muted' }, `Nothing on this drive changes, and none of ${t.resume ? 'the other files' : 'the files'} already on the other drive are overwritten.`),
    h('p', { class: 'small muted' }, `Time to copy and check: ${cloneHours(sum.bytes)}. Keep the app open and the computer plugged in.`)),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      if (!await cloneStart(e.currentTarget, t.volume_id, CLONE.archive, [...CLONE.extras], { name: name.value, note: note.value, folder, labels: labels.length ? labels.filter((l) => CLONE.labels.has(l)) : null, kept_back: [...CLONE.keep] })) return;
      CLONE.labels = new Set(['Family']);  // the next copy starts with only Family again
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
  if (st) { CLONE.pick = st.volume_id; CLONE.into = {}; }  // a folder it went into is on the list by itself from now on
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
    line.textContent = st.total ? [at === 2 ? `${st.done.toLocaleString()} of ${plural(st.total, 'photo')}` : at ? `${(st.checked || 0).toLocaleString()} of ${plural(st.to_check || 0, 'file')}` : `${fmtBytes(st.done)} of ${fmtBytes(st.total)}`, `${pct}%`,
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
    if (st && st.error_id) toast(st.detail || 'The copy stopped.', { errorId: st.error_id });
    reload();
  };
  setTimeout(tick, 600);
  return panel;
}

function cloneResult(j, info, reload) {
  const errs = [...(j.bad || []), ...(j.errors || []), ...(j.skipped || [])];
  const again = (label) => h('button', { class: 'primary clone-again', onclick: async (e) => {
    if (await cloneStart(e.currentTarget, j.volume_id, j.include_archive, j.extras, { labels: j.labels, kept_back: j.kept_back })) reload();
  } }, label);
  const left = j.left || {};
  const apart = left.apart ? h('p', { class: 'small clone-apart' }, h('b', {}, 'Not on the copy: '), `${cloneNames(left.labels)} (${plural(left.apart, 'photo')}).`) : null;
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
      h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, icon('check')),
        h('b', {}, `The copy on ${j.label || j.target} is up to date.`)),
      h('p', { class: 'small' }, [j.copied ? `${plural(j.copied, 'file')} added and checked` : 'No new files to add',
        j.names ? `${plural(j.names, 'name, tag, date or story', 'names, tags, dates and stories')} brought over` : null].filter(Boolean).join(', '), '.'),
      j.missing ? h('p', { class: 'small warn' }, `Finished without ${plural(j.missing, 'file')}: ${cloneNames(errs.map((e) => e.path))}.`) : null,
      h('p', { class: 'small muted' }, 'Eject the drive before unplugging it.'));
  }
  const place = j.in_folder ? `in the folder “${j.in_folder}”` : 'at the top of the drive';
  if (j.state === 'done') {
    return h('div', { class: 'panel clone-done' },
      h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, icon('check')),
        h('b', {}, `The copy on ${j.label || j.target} is ready to hand down.`)),
      h('div', { class: 'clone-tally' }, [[j.photos, j.photos === 1 ? 'photo' : 'photos'], [j.people, j.people === 1 ? 'person named' : 'people named']].filter(([n]) => n)
        .map(([n, what]) => h('div', {}, h('b', {}, n.toLocaleString()), h('span', {}, what)))),
      h('p', { class: 'small clone-checked' }, j.checked ? `${plural(j.checked, 'file')} copied and checked${j.recopied ? `, ${j.recopied.toLocaleString()} of them copied twice to get right` : ''}.` : `${plural(j.copied, 'file')} copied.`,
        j.app ? ' The app is on it too.' : ''),
      j.missing ? h('p', { class: 'small warn' }, `Finished without ${plural(j.missing, 'file')}: ${cloneNames(errs.map((e) => e.path))}.`) : null,
      apart, cloneKept(j.kept_back), stayed, cloneCantGo(left),
      j.gone ? h('p', { class: 'small warn' }, `${plural(j.gone, 'file')} in your library ${j.gone === 1 ? 'wasn\'t' : 'weren\'t'} on this drive any more, so the copy doesn't have ${j.gone === 1 ? 'it' : 'them'}.`) : null,
      h('p', { class: 'small muted' }, `Eject the drive before unplugging it. ${j.app ? `Tell them to double-click ${j.app} ${place}, or to open START HERE there.` : `Tell them to open START HERE ${place}.`}`),
      h('div', { class: 'row' }, h('button', { class: 'primary clone-open', onclick: async (e) => {
        const d = info.targets.find((t) => t.volume_id === j.volume_id);
        if (d) openDrive(d, e.currentTarget); else toast('That drive isn\'t plugged in any more.');
      } }, 'Open the copy'), h('span', { class: 'small muted' }, 'See it the way they will.')));
  }
  return h('div', { class: 'panel clone-stopped' },
    h('p', {}, j.detail || 'The copy didn\'t finish.'),
    errs.length ? h('p', { class: 'small warn' }, errs[0].error) : null);
}
