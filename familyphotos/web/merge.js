'use strict';
/* Manage › Bring in names and tags (merge.py): what a family member did on their drive, added to the library that is open.
   Pick the drive, answer about the people who may not be the same, bring it in, undo it if it isn't right. The other
   drive is only read, and nothing anybody set by hand here is replaced. */

const MERGE = { pick: null, answers: {}, timer: null };
const MERGE_FLOW = ['Pick the drive', 'Check the people', 'Bring them in', 'Done'];
const MERGE_ACTIVE = ['working', 'paused', 'waiting', 'stopping'];

window.mergeCardStatus = () => 'From another drive in the family';
window.openMerge = (volume_id) => { MERGE.pick = volume_id || MERGE.pick; MERGE.go = !!volume_id; S.view = 'manage'; S.tool = 'merge'; renderView(); };

// after an import from a drive: is there more to bring from it than the photos?
window.mergeOffer = (volume_id) => {
  const el = h('div', { class: 'merge-offer', hidden: true });
  api('/api/merge').then((r) => {
    if (!r.drives.some((d) => d.volume_id === volume_id)) return;
    put(el, h('b', {}, 'Bring in the names too?'), h('p', {}, 'Hand-Down Drive was used on that drive. Its names, faces, tags and stories can go on these photos.'),
      h('button', { class: 'primary merge-offer-go', onclick: () => window.openMerge(volume_id) }, 'Bring in names and tags'));
    el.hidden = false;
  }).catch(() => {});
  return el;
};

const mergeDrive = (d) => (d ? `${d.label || d.name || 'Drive'}${d.letter ? ` (${d.letter})` : ''}` : '');

window.mergePanel = async function mergePanel(box) {
  clearTimeout(MERGE.timer);
  const token = MERGE.token = {};
  if (!box.firstChild) put(box, h('div', { class: 'muted small' }, 'Looking for drives…'));
  const info = await guard(() => api('/api/merge'));
  if (MERGE.token !== token) return;
  if (!info) { couldntLoad(box, () => window.mergePanel(box)); return; }
  const reload = () => window.mergePanel(box);
  const later = (ms) => { MERGE.timer = setTimeout(() => { if (box.isConnected && MERGE.token === token) reload(); }, ms); };
  const { look, job } = info;
  if (job && MERGE_ACTIVE.includes(job.state)) { mergeProgress(box, job); later(700); return; }
  if (job) { mergeResult(box, job, info, reload); return; }
  if (MERGE.go && !info.busy && info.drives.some((d) => d.volume_id === MERGE.pick)) {
    MERGE.go = false;
    await mergeLook(MERGE.pick);  // afresh: photos came in since the last look
    reload();
    return;
  }
  if (look && look.state === 'looking') {
    put(box, mergeIntro(1), h('div', { class: 'panel' }, h('b', { role: 'status' }, `Reading the names on ${look.label || 'the other drive'}…`), h('div', { class: 'bar big ph-glisten-bar ph-unknown' }, h('i', {})),
      h('p', { class: 'small muted' }, 'Matching the photos and comparing the faces. A big library can take a few minutes.')));
    later(700);
    return;
  }
  if (look && look.state === 'ready') { mergePeople(box, look, info, reload); return; }
  mergePick(box, info, look, reload);
};

function mergeIntro(step) {
  return h('div', { class: 'merge-intro' },
    h('h2', {}, 'Bring in names and tags', infoTip('Photos are matched by what is in the files, so it doesn\'t matter that the folders are different. It brings names, faces, tags, event names, fixed dates, favorites, stories and the text of home videos. Hidden photos never come along.')),
    h('p', { class: 'muted' }, 'Someone in the family already named everyone? Plug in their drive and add their work to yours. No photos are copied. Anything you set yourself stays the way you have it, and their drive isn\'t changed.'),
    h('ol', { class: 'ph-flow', 'aria-label': 'Steps' }, MERGE_FLOW.map((s, i) => h('li', { class: i < step ? 'done' : i === step ? 'now' : '', 'aria-current': i === step ? 'step' : null },
      h('span', { class: 'ph-flow-dot', 'aria-hidden': 'true' }, i < step ? '✓' : String(i + 1)), h('span', {}, s)))));
}

async function mergeLook(volume_id) {
  MERGE.answers = {};
  return guard(() => api('/api/merge/look', { volume_id }));
}

function mergePick(box, info, look, reload) {
  if (!info.drives.some((d) => d.volume_id === MERGE.pick)) MERGE.pick = info.drives.length === 1 ? info.drives[0].volume_id : null;
  const go = h('button', { class: 'primary merge-look', disabled: !MERGE.pick || !!info.busy, onclick: async (e) => { await busy(e.currentTarget, 'Starting…', () => mergeLook(MERGE.pick)); reload(); } }, 'See who\'s on it');
  put(box, mergeIntro(0),
    look && look.state === 'error' ? h('div', { class: 'panel merge-bad' }, h('p', { class: 'warn' }, look.error), look.error_id ? copyDetailsButton(look.error_id) : null) : null,
    h('h3', {}, 'Whose drive?'),
    info.drives.length ? h('div', { class: 'clone-drives' }, info.drives.map((d) => h('label', { class: 'clone-drive merge-drive', 'data-volume': d.volume_id },
      h('input', { type: 'radio', name: 'merge-drive', value: d.volume_id, checked: MERGE.pick === d.volume_id, onchange: () => { MERGE.pick = d.volume_id; go.disabled = !!info.busy; } }),
      h('span', { class: 'clone-drive-text' }, h('b', {}, mergeDrive(d)), d.name && d.name !== d.label ? h('span', { class: 'small muted' }, d.name) : null))))
      : h('div', { class: 'empty merge-none' }, h('p', {}, 'No other drive with Hand-Down Drive on it is plugged in.'), h('p', { class: 'small muted' }, 'Plug in the drive the names are on, then look again.')),
    h('div', { class: 'row' }, go, h('button', { onclick: reload }, 'Look again')),
    info.busy ? h('p', { class: 'small warn' }, info.busy) : null,
    mergeUndoLine(info, reload));
}

function mergeUndoLine(info, reload) {
  const r = info.runs[0];
  if (!r) return null;
  return h('p', { class: 'small muted merge-last' }, `Last brought in from ${r.name}, ${fmtDate(r.at)}${r.state === 'done' ? '' : ' (not finished)'}. `,
    h('button', { class: 'link merge-undo', disabled: !!info.busy, onclick: () => mergeUndo(r, reload) }, 'Undo it'));
}

function mergeUndo(r, reload) {
  modal('Take these names and tags out again?', h('p', {}, `Everything that came from ${r.name} goes, and your library is as it was. What you changed or added yourself since then stays. Your photo files aren't touched.`), (close) => [
    h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => { const ok = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/merge/undo', { run: r.run }))); if (!ok) return; close(); watchJobs(); reload(); } }, 'Undo it')]);
}

// ---------------------------------------------------------------- who is who
const mergeFace = (src, name) => {
  const none = () => h('span', { class: 'merge-face noface', 'aria-hidden': 'true' }, name.slice(0, 1).toUpperCase());
  if (!src) return none();
  const img = h('img', { class: 'merge-face', src, alt: '' });
  img.onerror = () => img.replaceWith(none());
  return img;
};

function mergeAsk(e, label, changed) {
  const now = () => MERGE.answers[e.name] || e.answer || {};
  const other = h('input', { type: 'text', 'aria-label': `Name for ${e.name} from ${label}`, value: now().name || e.new_name, oninput: () => { MERGE.answers[e.name] = { as: 'new', name: other.value }; } });
  const nameBox = h('label', { class: 'merge-newname small' }, 'Call them ', other);
  const btns = [['same', 'Same person'], ['new', e.here && e.here.toLowerCase() === e.name.toLowerCase() ? 'Two different people' : 'Different people'], ['skip', 'Leave out']].map(([as, text]) =>
    h('button', { 'data-as': as, onclick: () => { MERGE.answers[e.name] = as === 'new' ? { as, name: other.value } : { as }; draw(); changed(); } }, text));
  const draw = () => {
    btns.forEach((b) => { const on = now().as === b.dataset.as; b.classList.toggle('primary', on); b.setAttribute('aria-pressed', on); });
    nameBox.hidden = now().as !== 'new';
  };
  draw();
  return h('div', { class: 'merge-ask', 'data-name': e.name },
    h('div', { class: 'merge-pair' },
      h('figure', {}, mergeFace(e.face ? `/merge-face/${e.face}` : null, e.name), h('figcaption', {}, h('b', {}, e.name), h('span', { class: 'small muted' }, `on ${label}`))),
      h('span', { class: 'merge-q', 'aria-hidden': 'true' }, '?'),
      h('figure', {}, mergeFace(e.here_face ? `/face/${e.here_face}` : null, e.here), h('figcaption', {}, h('b', {}, e.here), h('span', { class: 'small muted' }, 'on this drive')))),
    h('div', { class: 'merge-say' }, h('p', {}, h('b', {}, 'Is this the same person?'), ' ', h('span', { class: 'muted' }, e.why)), h('div', { class: 'row' }, btns), nameBox));
}

function mergePeople(box, look, info, reload) {
  const ask = look.people.filter((e) => e.kind === 'ask');
  const same = look.people.filter((e) => e.kind === 'same');
  const fresh = look.people.filter((e) => e.kind === 'new');
  const open = () => ask.filter((e) => !(MERGE.answers[e.name] || e.answer)).length;
  const left = h('span', { class: 'small muted', role: 'status' });
  const go = h('button', { class: 'primary big merge-go', onclick: async (ev) => {
    const ok = await busy(ev.currentTarget, 'Starting…', () => guard(() => api('/api/merge/start', { answers: MERGE.answers })));
    if (ok) { watchJobs(); reload(); }
  } }, 'Bring in names and tags');
  const changed = () => { const n = open(); go.disabled = !!n || !(look.both + look.resized) || !!info.busy; left.textContent = n ? `${plural(n, 'question')} left to answer` : info.busy || ''; };
  changed();
  const chips = (list, tip) => h('div', { class: 'merge-chips' }, list.map((e) => h('span', { class: 'pill' }, e.name, e.here && e.here !== e.name ? ` (${e.here} here)` : '', h('span', { class: 'muted' }, ` ${e.photos.toLocaleString()}`))), tip || null);
  put(box, mergeIntro(1),
    h('div', { class: 'panel merge-counts' },
      h('div', {}, h('b', {}, look.both.toLocaleString()), h('span', {}, `${look.both === 1 ? 'photo is' : 'photos are'} on both drives, so the names can go on ${look.both === 1 ? 'it' : 'them'}`)),
      look.resized ? h('div', { class: 'merge-resized' }, h('b', {}, look.resized.toLocaleString()), h('span', {}, `more ${look.resized === 1 ? 'is a smaller or re-saved copy of a photo' : 'are smaller or re-saved copies of photos'} you have. The names go on ${look.resized === 1 ? 'that one' : 'those'} too`), infoTip('Such as a photo someone texted or put on Facebook. Shots taken right after each other can look the same with other people in them, so when it isn\'t sure which photo it is, it leaves the names off.')) : null,
      look.only_there ? h('div', { class: 'merge-only' }, h('b', {}, look.only_there.toLocaleString()), h('span', {}, `${look.only_there === 1 ? 'is' : 'are'} only on ${look.label}. Want ${look.only_there === 1 ? 'it' : 'some of them'} here too? Import first, and the names come with the photos.`),
        h('button', { class: 'merge-import', onclick: () => { Object.assign(PH, { dismissed: true, pickNext: true, pickDrive: look.volume_id }); S.tool = 'phones'; renderView(); } }, 'Pick photos to import')) : null),
    !(look.both + look.resized) ? h('p', { class: 'warn' }, 'None of its photos are in this library yet, so there is nothing to put the names on. Import the photos first.') : null,
    ask.length ? h('section', {}, h('h3', {}, 'Is this the same person?', infoTip('“Dad” on their drive may be someone else on yours. When the names and the faces don\'t settle it, you decide. Leave out brings nothing about that person; you can do this again later.')), ask.map((e) => mergeAsk(e, look.label, changed))) : null,
    fresh.length ? h('section', {}, h('h3', {}, `New here: ${plural(fresh.length, 'person', 'people')}`), chips(fresh)) : null,
    same.length ? h('section', {}, h('h3', {}, `Known on both: ${plural(same.length, 'person', 'people')}`, infoTip('Their faces look alike, or the same face has this name on both drives.')), chips(same),
      h('details', { class: 'small merge-fix' }, h('summary', {}, 'One of these isn\'t the same person'), same.map((e) => mergeAsk({ ...e, why: '', answer: e.answer || { as: 'same' } }, look.label, changed)))) : null,
    h('div', { class: 'row merge-actions' }, go, h('button', { onclick: async () => { await mergeLook(look.volume_id); reload(); } }, 'Look again'), left),
    h('p', { class: 'small muted' }, 'This copies no photos, only what they know about them. Tags or names you set yourself are kept. You can undo all of it afterwards.'));
}

// ---------------------------------------------------------------- the job and what came of it
function mergeProgress(box, job) {
  const pct = job.total ? Math.min(100, Math.round((100 * job.done) / job.total)) : 0;
  const paused = job.state === 'paused';
  const act = (what) => async () => { await api(`/api/jobs/merge/${what}`, {}).catch(() => {}); window.mergePanel(box); };
  put(box, job.undo ? h('h2', {}, 'Bring in names and tags') : mergeIntro(2),
    h('div', { class: 'panel merge-progress' }, h('b', { role: 'status' }, paused ? 'Paused' : job.undo ? 'Taking the names and tags out again…' : `Adding the names from ${job.from}…`),
      h('div', { class: 'bar big', role: 'progressbar', 'aria-valuenow': pct, 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('i', { style: { width: pct + '%' } })),
      h('div', { class: 'small muted' }, job.total && job.done >= job.total ? 'Checking the other faces against the new names…' : [`${pct}%`, jobCounts(job), job.state === 'working' ? fmtEta(job.eta_seconds) : ''].filter(Boolean).join(' · ')),
      job.undo ? null : h('p', { class: 'merge-nocopy' }, h('b', {}, 'No photos are copied.'), ` It goes through the photos you both have and adds the names, faces, tags, dates and stories from ${job.from}.`),
      h('div', { class: 'row' }, h('button', { onclick: act(paused ? 'resume' : 'pause') }, paused ? 'Resume' : 'Pause'), h('button', { onclick: act('stop') }, 'Stop')),
      h('p', { class: 'small muted' }, `${job.undo ? '' : 'Leave the other drive plugged in. '}You can use Hand-Down Drive meanwhile.`)));
}

function mergeResult(box, job, info, reload) {
  const r = job.result || {};
  const leave = async (then) => { await api('/api/merge/done', {}).catch(() => {}); then(); };
  S.tagsCache = null;
  refreshLib().catch(() => {});
  if (job.state === 'failed') {
    put(box, h('h2', {}, 'Bring in names and tags'), h('div', { class: 'panel merge-bad' }, h('b', {}, 'It stopped with a problem'), h('p', {}, job.error || ''),
      h('p', { class: 'small muted' }, 'What was done is safe and can be undone. Starting again does only the rest.'), h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => leave(reload) }, 'Back'), copyDetailsButton(job.error_id || null)), mergeUndoLine(info, reload)));
    return;
  }
  if (job.undo) {
    put(box, h('h2', {}, 'Bring in names and tags'), h('div', { class: 'panel' }, h('b', {}, r.whole ? '✓ Your library is as it was before' : 'Stopped before all of it was taken out'),
      r.kept ? h('p', { class: 'small' }, `${plural(r.kept, 'thing')} you changed since then stayed the way you made ${r.kept === 1 ? 'it' : 'them'}.`) : null,
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => leave(reload) }, 'OK')), mergeUndoLine(info, reload)));
    return;
  }
  const whole = job.state === 'done';
  const none = !r.photos && !r.people && !r.stories && !r.event_names;
  const tally = [[r.people_named, 'person', 'people'], [r.faces, 'face', 'faces'], [r.tags, 'tag', 'tags'], [r.event_names, 'event name', 'event names'], [r.dates, 'fixed date', 'fixed dates'],
    [r.stories, 'story', 'stories'], [r.favorites, 'favorite', 'favorites'], [r.transcripts, 'video with its text', 'videos with their text']].filter(([n]) => n);
  put(box, mergeIntro(whole ? 4 : 2), h('div', { class: 'panel clone-done merge-done' },
    h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, whole ? '✓' : '!'), h('b', {}, !whole ? 'Stopped. What was added so far is kept.' : none ? `You already have everything from ${job.from}` : `The names from ${job.from} are on your photos`)),
    none ? null : h('div', { class: 'clone-tally' }, tally.map(([n, one, many]) => h('div', {}, h('b', {}, n.toLocaleString()), h('span', {}, n === 1 ? one : many)))),
    r.kept ? h('p', { class: 'small' }, `In ${plural(r.kept, 'place')} you had set something else yourself. Yours stayed.`) : null,
    r.only_there ? h('p', { class: 'small muted' }, `${plural(r.only_there, 'photo')} on ${job.from} ${r.only_there === 1 ? 'isn\'t' : 'aren\'t'} here. Import ${r.only_there === 1 ? 'it' : 'them'} any time, then do this again: it only adds what's missing.`) : null,
    h('div', { class: 'row' }, whole ? h('button', { class: 'primary merge-see', onclick: () => leave(() => { S.sub = null; openTab('people'); }) }, 'See the people') : h('button', { class: 'primary', onclick: () => leave(reload) }, 'Carry on'),
      whole ? h('button', { onclick: () => leave(reload) }, 'Another drive') : null),
    mergeUndoLine(info, reload)));
}
