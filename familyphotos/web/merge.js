'use strict';
/* Manage › Names and tags (merge.py): what a family member did on their drive, added to the library that is open.
   Pick the drive, answer about the people who may not be the same, bring it in, undo it if it isn't right. The other
   drive is only read, and nothing anybody set by hand here is replaced. */

const MERGE = { pick: null, photos: false, answers: {}, keep: new Set(), timer: null }; // keep: 'speech' and 'pets' that aren't wanted
const MERGE_FLOW = ['Select the drive', 'Check the people', 'Add the names', 'Done'];
const MERGE_ACTIVE = ['working', 'paused', 'waiting', 'stopping'];

window.mergeCardStatus = () => 'From another drive in the family';
window.openMerge = (volume_id) => { MERGE.pick = volume_id || MERGE.pick; MERGE.go = !!volume_id; S.view = 'manage'; S.tool = 'merge'; renderView(); };

// after an import from a drive: is there more to bring from it than the photos?
window.mergeOffer = (volume_id) => {
  const el = h('div', { class: 'merge-offer', hidden: true });
  api('/api/merge').then((r) => {
    if (!r.drives.some((d) => d.volume_id === volume_id)) return;
    put(el, h('b', {}, 'Bring in the names too?'), h('p', {}, 'That drive has names, tags and stories for these photos.'),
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
  if (MERGE.differs && !(info.job && MERGE_ACTIVE.includes(info.job.state))) { mergeDiffers(box, reload); return; }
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
    if (!box.querySelector('.merge-looking')) put(box, mergeIntro(1, look.shared && look.label), h('div', { class: 'panel merge-looking' }, h('b', { role: 'status' }, look.shared ? `Reading the names from ${look.label}…` : `Reading the names on ${look.label || 'the other drive'}…`), h('div', { class: 'bar big ph-glisten-bar ph-unknown' }, h('i', {})),
      h('p', { class: 'small muted' }, 'This can take a few minutes.')));
    later(700);
    return;
  }
  if (look && look.state === 'ready') { mergePeople(box, look, info, reload); return; }
  mergePick(box, info, look, reload);
};

// `shared`: whose file it is, when the names come from a file and not from a drive (only names are in one)
function mergeIntro(step, shared) {
  return h('div', { class: 'merge-intro' },
    h('h2', {}, 'Names and tags', shared ? infoTip('The app knows a photo you both have by what is in it. The file name and folder don\'t matter.')
      : infoTip('Also adds tags, event names, dates, favorites and stories. Folders and file names don\'t matter. Hidden photos never come along, and the other drive isn\'t changed.')),
    h('p', { class: 'muted' }, shared ? `Add the names ${shared} gave to people in your photos.` : 'Add the names someone in the family already gave to the photos you both have.'),
    h('ol', { class: 'ph-flow', 'aria-label': 'Steps' }, [shared ? 'Open the file' : MERGE_FLOW[0], ...MERGE_FLOW.slice(1)].map((s, i) => h('li', { class: i < step ? 'done' : i === step ? 'now' : '', 'aria-current': i === step ? 'step' : null },
      h('span', { class: 'ph-flow-dot', 'aria-hidden': 'true' }, i < step ? icon('check') : String(i + 1)), h('span', {}, s)))));
}

async function mergeLook(volume_id) {
  MERGE.answers = {};
  MERGE.keep = new Set();
  return guard(() => api('/api/merge/look', { volume_id }));
}

const mergeImport = (volume_id) => { Object.assign(PH, { dismissed: true, pickNext: true, pickDrive: volume_id }); S.tool = 'phones'; renderView(); };

function mergePick(box, info, look, reload) {
  if (!info.drives.some((d) => d.volume_id === MERGE.pick)) MERGE.pick = info.drives.length === 1 ? info.drives[0].volume_id : null;
  const go = h('button', { class: 'primary merge-look', disabled: !MERGE.pick || !!info.busy, onclick: async (e) => { if (MERGE.photos) { mergeImport(MERGE.pick); return; } await busy(e.currentTarget, 'Starting…', () => mergeLook(MERGE.pick)); reload(); } });
  const says = () => { go.textContent = MERGE.photos ? 'Select folders to copy' : 'Check the people'; };
  says();
  const what = (photos, title, text) => h('label', { class: 'clone-drive merge-what', 'data-photos': String(photos) }, h('input', { type: 'radio', name: 'merge-what', checked: MERGE.photos === photos, onchange: () => { MERGE.photos = photos; says(); } }),
    h('span', { class: 'clone-drive-text' }, h('b', {}, title), h('span', { class: 'small muted' }, text)));
  put(box, mergeIntro(0),
    look && look.state === 'error' ? h('div', { class: 'panel merge-bad' }, h('p', { class: 'warn' }, look.error), look.error_id ? copyDetailsButton(look.error_id) : null) : null,
    h('h3', {}, 'Whose drive?'),
    info.drives.length ? h('div', { class: 'clone-drives' }, info.drives.map((d) => h('label', { class: 'clone-drive merge-drive', 'data-volume': d.volume_id },
      h('input', { type: 'radio', name: 'merge-drive', value: d.volume_id, checked: MERGE.pick === d.volume_id, onchange: () => { MERGE.pick = d.volume_id; go.disabled = !!info.busy; } }),
      h('span', { class: 'clone-drive-text' }, h('b', {}, mergeDrive(d)), d.name && d.name !== d.label ? h('span', { class: 'small muted' }, d.name) : null))))
      : h('div', { class: 'empty merge-none' }, h('p', {}, 'No other drive with Hand-Down Drive on it is plugged in.'), h('p', { class: 'small muted' }, 'Plug in the drive the names are on, then look again.')),
    info.drives.length ? [h('h3', {}, 'What do you want from it?'), h('div', { class: 'clone-drives' },
      what(false, 'Names and tags only', 'For the photos you already have.'),
      what(true, 'Photos too', 'You select the folders first.'))] : null,
    h('div', { class: 'row' }, go, h('button', { onclick: reload }, 'Look again')),
    info.busy ? h('p', { class: 'small warn' }, info.busy) : null,
    h('div', { class: 'merge-file' }, h('h3', {}, 'Did someone email you a file?'), h('p', { class: 'small muted' }, 'You don\'t need their drive.'),
      h('button', { class: 'share-open-btn', onclick: () => window.openShared() }, 'Open shared people')),
    mergeDiffersLine(info, reload),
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

function mergeAsk(e, label, changed, shared) {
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
      h('figure', {}, mergeFace(e.face ? `/merge-face/${e.face}` : null, e.name), h('figcaption', {}, h('b', {}, e.name), h('span', { class: 'small muted' }, shared ? `from ${label}` : `on ${label}`))),
      h('span', { class: 'merge-q', 'aria-hidden': 'true' }, '?'),
      h('figure', {}, mergeFace(e.here_face ? `/face/${e.here_face}` : null, e.here), h('figcaption', {}, h('b', {}, e.here), h('span', { class: 'small muted' }, shared ? 'in your library' : 'on this drive')))),
    h('div', { class: 'merge-say' }, h('p', {}, h('b', {}, 'Is this the same person?'), ' ', h('span', { class: 'muted' }, e.why)), h('div', { class: 'row' }, btns), nameBox));
}

function mergePeople(box, look, info, reload) {
  const ask = look.people.filter((e) => e.kind === 'ask');
  const same = look.people.filter((e) => e.kind === 'same');
  const fresh = look.people.filter((e) => e.kind === 'new');
  const none = !(look.both + look.resized);  // not one photo on both
  const useless = none && !(look.shared && look.people.length);
  const open = () => ask.filter((e) => !(MERGE.answers[e.name] || e.answer)).length;
  const left = h('span', { class: 'small muted', role: 'status' });
  const go = h('button', { class: 'primary big merge-go', onclick: async (ev) => {
    const ok = await busy(ev.currentTarget, 'Starting…', () => guard(() => api('/api/merge/start', { answers: MERGE.answers, kept_back: [...MERGE.keep] })));
    if (ok) { watchJobs(); reload(); }
  } }, look.shared ? 'Add the names' : 'Add names and tags');
  const changed = () => { const n = open(); go.disabled = !!n || useless || !!info.busy; left.textContent = n ? `${plural(n, 'question')} left to answer` : info.busy || ''; };
  changed();
  const chips = (list, tip) => h('div', { class: 'merge-chips' }, list.map((e) => h('span', { class: 'pill' }, e.name, e.here && e.here !== e.name ? ` (${e.here} here)` : '', e.photos ? h('span', { class: 'muted' }, ` · ${plural(e.photos, 'photo')}`) : null)), tip || null);
  const gets = h('div', { class: 'merge-toadd merge-both' });
  const count = () => {
    const speech = !MERGE.keep.has('speech'), pets = !MERGE.keep.has('pets');
    const n = speech && pets ? look.to_add : speech ? look.to_add_speech : pets ? look.to_add_pets : look.to_add_rest;
    put(gets, h('b', {}, n.toLocaleString()), h('span', {}, `of the ${plural(look.both + look.resized, 'photo')} ${look.shared ? 'you both have' : 'on both drives'} ${n === 1 ? 'gets' : 'get'} ${look.shared ? 'a new name' : 'something new'}`),
      look.resized ? infoTip(`${plural(look.resized, 'of them is a smaller or re-saved copy', 'of them are smaller or re-saved copies')}, such as a photo someone texted. When the app isn't sure it's the same photo, it leaves the names off.`) : null);
  };
  count();
  put(box, mergeIntro(1, look.shared && look.label),
    look.pictures_wait ? sharedWait(look, reload, none) : null,
    useless && look.shared ? null : h('div', { class: 'panel merge-counts' },
      look.shared && none ? h('div', { class: 'small' }, `None of the photos ${look.label} named are in your library. The app will look for these people in your photos.`) : null,
      none ? null : gets,
      none ? null : mergeKeep(look, count),
      look.only_there && !look.shared ? h('div', { class: 'small muted merge-only' }, h('span', {}, `${plural(look.only_there, 'photo')} ${look.only_there === 1 ? 'is' : 'are'} only on ${look.label}.`),
        h('button', { class: 'link merge-import', onclick: () => mergeImport(look.volume_id) }, 'Copy some of them too')) : null),
    useless && !look.pictures_wait ? h('p', { class: 'warn' }, look.shared ? `None of the photos ${look.label} named are in this library, so the names have nowhere to go. ${look.pictures ? 'Import the photos first, then open the file again.' : `Ask ${look.label} for a file with face pictures: with those, the app can look for the people in your own photos.`}` : `None of the photos on ${look.label} are in this library yet. Import them first, so the names have photos to go on.`) : null,
    ask.length ? h('section', {}, h('h3', {}, plural(ask.length, 'person', 'people'), ' to check', infoTip(`“Dad” ${look.shared ? 'in their file' : 'on their drive'} may be someone else on yours. “Leave out” brings in nothing about that person, and you can do this again later.`)), ask.map((e) => mergeAsk(e, look.label, changed, look.shared))) : null,
    fresh.length ? h('section', {}, h('h3', {}, `New here: ${plural(fresh.length, 'person', 'people')}`), chips(fresh)) : null,
    same.length ? h('section', {}, h('h3', {}, `${look.shared ? 'You know them already' : 'Known on both'}: ${plural(same.length, 'person', 'people')}`, infoTip(look.shared ? 'Their faces look alike, or the same face has this name in your library too.' : 'Their faces look alike, or the same face has this name on both drives.')), chips(same),
      h('details', { class: 'small merge-fix' }, h('summary', {}, 'One of these isn\'t the same person'), same.map((e) => mergeAsk({ ...e, why: '', answer: e.answer || { as: 'same' } }, look.label, changed, look.shared)))) : null,
    h('div', { class: 'row merge-actions' }, useless ? null : go, look.shared ? h('button', { onclick: () => window.openShared() }, 'Open another file') : h('button', { onclick: async () => { await mergeLook(look.volume_id); reload(); } }, 'Look again'), left),
    useless ? null : mergeKeyLine(),
    useless ? null : h('p', { class: 'small muted' }, look.shared ? 'Names you gave yourself stay. You can undo all of it afterwards.' : 'No photos are copied. Names and tags you set yourself stay. You can undo all of it afterwards.'));
}

// what somebody may not want from that drive. Nothing new of it there, no line
function mergeKeep(look, changed) {
  const list = [['speech', look.speech, 'What was said in their videos', 'video'], ['pets', look.pets, 'Pets\' names', 'photo']].filter(([, n]) => n);
  if (!list.length || look.shared) return null;
  return h('div', { class: 'merge-keep' }, list.map(([k, n, what, one]) => h('label', { class: 'clone-opt', 'data-keep': k },
    h('input', { type: 'checkbox', checked: !MERGE.keep.has(k), onchange: (e) => { if (e.currentTarget.checked) MERGE.keep.delete(k); else MERGE.keep.add(k); changed(); } }),
    h('span', {}, what, h('span', { class: 'small muted' }, ` · ${plural(n, one)}`)))));
}

// without a key, looking is free and adding isn't: said before they answer a page of questions, not after
function mergeKeyLine() {
  const el = h('p', { class: 'small warn merge-key', hidden: true }, 'Looking is free. Adding the names needs a product key. ', h('button', { class: 'link', onclick: openUnlock }, 'See what a key does'));
  licenceStatus().then((st) => { el.hidden = !st || st.unlocked; });
  return el;
}

// a shared file has pictures of people, and nobody here said yes to looking for faces yet
function sharedWait(look, reload, none) {
  return h('div', { class: 'panel merge-wait' }, h('b', {}, none ? 'Look for these people in your photos?' : 'Look for these people in your other photos too?'),
    h('p', { class: 'small' }, `${look.label} sent face pictures. The app can use them once you say yes to looking for faces. ${none ? 'You have none of the same photos, so the names can only be added that way.' : 'Without that, names go only on photos you both have.'}`),
    h('button', { class: 'merge-yes-faces', onclick: () => askForFaces(async () => { await guard(() => api('/api/share/open', { again: true })); reload(); }) }, 'Look for faces…'));
}

// ---------------------------------------------------------------- the job and what came of it
function mergeProgress(box, job) {
  const paused = job.state === 'paused';
  const key = `${job.run} ${paused}`;
  let ui = box.querySelector('.merge-progress');
  if (!ui || ui.dataset.key !== key) {
    const act = (what) => async () => { await api(`/api/jobs/merge/${what}`, {}).catch(() => {}); window.mergePanel(box); };
    ui = h('div', { class: 'panel merge-progress', 'data-key': key }, h('b', { role: 'status' }, paused ? 'Paused' : job.undo ? 'Taking the names and tags out again…' : `Adding ${job.shared ? 'the names' : 'names and tags'} from ${job.from}…`),
      h('div', { class: 'bar big', role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': 100 }, h('i', {})),
      h('div', { class: 'small muted merge-far' }),
      job.undo || job.shared ? null : h('p', { class: 'merge-nocopy' }, h('b', {}, 'No photos are copied.')),
      h('div', { class: 'row' }, h('button', { onclick: act(paused ? 'resume' : 'pause') }, paused ? 'Resume' : 'Pause'), h('button', { onclick: act('stop') }, 'Stop')),
      h('p', { class: 'small muted' }, job.undo || job.shared ? '' : 'Leave the other drive plugged in.'));
    put(box, job.undo ? h('h2', {}, 'Names and tags') : mergeIntro(2, job.shared && job.from), ui);
  }
  // only the numbers change from here on: drawing the page again would play the check marks again every time
  const pct = job.total ? Math.min(100, Math.round((100 * job.done) / job.total)) : 0;
  ui.querySelector('.bar').setAttribute('aria-valuenow', pct);
  ui.querySelector('.bar i').style.width = `${pct}%`;
  ui.querySelector('.merge-far').textContent = job.total && job.done >= job.total ? 'Checking the other faces against the new names…'
    : job.total ? [`${pct}%`, jobCounts(job), job.state === 'working' ? fmtEta(job.eta_seconds) : ''].filter(Boolean).join(' · ') : 'Getting ready…';
}

function mergeResult(box, job, info, reload) {
  const r = job.result || {};
  const leave = async (then) => { await api('/api/merge/done', {}).catch(() => {}); then(); };
  S.tagsCache = null;
  refreshLib().catch(() => {});
  if (job.state === 'failed') {
    put(box, h('h2', {}, 'Names and tags'), h('div', { class: 'panel merge-bad' }, h('b', {}, 'Something went wrong'), h('p', {}, job.error || ''),
      h('p', { class: 'small muted' }, 'What was done is safe and can be undone. Starting again does only the rest.'), h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => leave(reload) }, 'Back'), copyDetailsButton(job.error_id || null)), mergeUndoLine(info, reload)));
    return;
  }
  if (job.undo) {
    put(box, h('h2', {}, 'Names and tags'), h('div', { class: 'panel' }, h('b', {}, r.whole ? withIcon('check', 'Your library is as it was before') : 'Stopped before all of it was taken out'),
      r.kept ? h('p', { class: 'small' }, `${plural(r.kept, 'thing')} you changed since then stayed the way you made ${r.kept === 1 ? 'it' : 'them'}.`) : null,
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => leave(reload) }, 'OK')), mergeUndoLine(info, reload)));
    return;
  }
  const whole = job.state === 'done';
  const none = !r.photos && !r.pictures && !r.people && !r.stories && !r.event_names;
  const tally = [[r.people_named, 'person', 'people'], [r.faces, 'face', 'faces'], [r.tags, 'tag', 'tags'], [r.event_names, 'event name', 'event names'], [r.dates, 'fixed date', 'fixed dates'],
    [r.stories, 'story', 'stories'], [r.favorites, 'favorite', 'favorites'], [r.transcripts, 'video with its text', 'videos with their text']].filter(([n]) => n);
  put(box, mergeIntro(whole ? 4 : 2, job.shared && job.from), h('div', { class: 'panel clone-done merge-done' },
    h('div', { class: 'clone-done-head' }, h('span', { class: 'clone-check', 'aria-hidden': 'true' }, whole ? icon('check') : '!'), h('b', {}, !whole ? 'Stopped. What was added so far is kept.' : none ? (info.differs ? `There's nothing new to add from ${job.from}` : (job.kept_back || []).length ? `There's nothing else new from ${job.from}` : `You already have everything from ${job.from}`) : !job.shared ? `The names from ${job.from} are on your photos. No photos were copied`
      : r.photos ? `The names from ${job.from} are on your photos` : `The app now knows the people ${job.from} shared`)),
    none ? null : h('div', { class: 'clone-tally' }, tally.map(([n, one, many]) => h('div', {}, h('b', {}, n.toLocaleString()), h('span', {}, n === 1 ? one : many)))),
    r.kept && !info.differs ? h('p', { class: 'small' }, `In ${plural(r.kept, 'place')} you had set something else yourself. Yours stayed.`) : null,
    mergeDiffersLine(info, reload),
    r.pictures ? h('p', { class: 'small' }, r.photos ? 'The app is looking for these people in your other photos too.' : 'It is looking for them in your photos.') : null,
    r.only_there && !job.shared ? h('p', { class: 'small muted' }, `${plural(r.only_there, 'photo')} on ${job.from} ${r.only_there === 1 ? 'isn\'t' : 'aren\'t'} here. To add ${r.only_there === 1 ? 'its' : 'their'} names, import ${r.only_there === 1 ? 'it' : 'them'} and do this again.`) : null,
    h('div', { class: 'row' }, whole ? h('button', { class: 'primary merge-see', onclick: () => leave(() => { S.sub = null; openTab('people'); }) }, 'See the people') : h('button', { class: 'primary', onclick: () => leave(reload) }, 'Carry on'),
      whole ? h('button', { onclick: () => leave(reload) }, job.shared ? 'Another file or drive' : 'Another drive') : null),
    mergeUndoLine(info, reload)));
}

// ---------------------------------------------------------------- where the two drives disagree
function mergeDiffersLine(info, reload) {
  if (!info.differs) return null;
  return h('div', { class: 'merge-differs-line' }, h('span', {}, `In ${plural(info.differs, 'place')} the other person has a different answer. Yours stayed.`),
    h('button', { class: 'merge-compare', onclick: () => { MERGE.differs = true; reload(); } }, 'Compare them'));
}

async function mergeDiffers(box, reload) {
  const token = MERGE.token;
  const back = () => { MERGE.differs = false; reload(); };
  const r = await guard(() => api('/api/merge/differences'));
  if (MERGE.token !== token) return;
  if (!r) { couldntLoad(box, reload); return; }
  const say = (e, v) => (e.kind === 'date' ? fmtDate(v) : v);
  const settle = (ids, take) => {
    ids.forEach((i) => { const el = box.querySelector(`.merge-differ[data-id="${i}"]`); if (el) el.remove(); });
    if (box.querySelector('.merge-differ')) count(-ids.length);
    else put(box.querySelector('.merge-differ-list'), h('p', { class: 'muted' }, 'Saving…'));
    saveInTurn('Saving your choice', () => api('/api/merge/settle', { ids, take }), { key: 'merge-differs', run: () => { S.tagsCache = null; if (box.isConnected && MERGE.differs) return window.mergePanel(box); return null; } });
  };
  let total = r.total;
  const head = h('p', { class: 'muted', role: 'status' });
  const count = (by) => { total += by; head.textContent = total ? `${plural(total, 'place')} to compare. Yours stays unless you select the other one.` : ''; };
  count(0);
  put(box, h('h2', {}, 'Where you and they disagree'), head,
    h('div', { class: 'merge-differ-list' }, r.items.length ? r.items.map((e) => h('div', { class: 'merge-differ', 'data-id': e.id, 'data-kind': e.kind },
      h('button', { class: 'merge-differ-photo', 'aria-label': `See the whole photo ${e.filename}`, onclick: () => openViewerList(r.items.map((x) => ({ id: x.photo_id, thumb: x.thumb, kind: x.file_kind, filename: x.filename, taken_at: x.taken_at })), r.items.indexOf(e)) },
        h('img', { src: thumbSrc(e.photo_id, e.thumb), alt: '' })),
      e.face ? mergeFace(`/face/${e.face}`, e.mine) : null,
      h('div', { class: 'merge-differ-say' }, h('b', {}, e.kind === 'face' ? 'Who is this?' : e.kind === 'date' ? 'When was this?' : 'Is this tag right?'),
        h('div', { class: 'row' },
          h('button', { class: 'merge-mine', onclick: () => settle([e.id], false) }, `Keep “${say(e, e.mine)}”`),
          h('button', { class: 'merge-theirs', onclick: () => settle([e.id], true) }, `Use “${say(e, e.theirs)}” from ${e.from}`)))))
      : h('p', {}, withIcon('check', 'Nothing left to compare.'))),
    h('div', { class: 'row merge-actions' }, h('button', { class: r.items.length ? '' : 'primary', onclick: back }, r.items.length ? 'Back' : 'Done'),
      r.items.length > 1 ? h('button', { class: 'merge-keep-all', onclick: () => settle(r.items.map((e) => e.id), false) }, r.total > r.items.length ? `Keep mine for these ${r.items.length}` : 'Keep mine for all') : null));
}
