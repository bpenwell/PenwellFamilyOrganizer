// Manage, as one guided list (2.x): families spend hours here, so the page always says what to do next.
//
// * "Next up" at the top: the one step to do now, with a big Start button. If you were in the middle of a
//   step that still has work, it offers to pick that up instead ("Pick up where you left off").
// * The checklist: every review step in a fixed order, each with what's left, a ✓ when it's done and an ⓘ
//   that explains it. A bar shows how much has been cleared since the work arrived, and how much today.
// * Inside a step, a guide bar replaces the plain "‹ Manage" link: Step 3 of 6, what's left, and a Next
//   button to the next step that has work, so nobody has to come back to the list to find it.
// * Everything else (Events, People, Archive, Hidden photos, Scan, Import...) is one compact "Library and
//   tools" grid, with the rarely used tools folded under More tools.
// Progress is kept on this computer only (localStorage), per library.

let manageSummary = {};
let manageFetched = 0;
const manageSkipped = new Set();  // "Skip for now" lasts until the app is reloaded

// A small ⓘ that explains something on hover, on focus (keyboard) and on tap.
function infoTip(text, label = 'What is this?') {
  const tip = h('span', { class: 'info-tip', tabindex: '0', role: 'note', 'aria-label': `${label} ${text}`, 'data-tip': text }, 'i');
  // the bubble stays inside the window: moved sideways near an edge, and under the ⓘ near the top
  const place = () => {
    const r = tip.getBoundingClientRect(), w = Math.min(304, window.innerWidth - 16);
    const x = Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2));
    tip.style.setProperty('--tip-x', `${Math.round(x - r.left)}px`);
    tip.classList.toggle('below', r.top < 190);
  };
  tip.addEventListener('pointerenter', place);
  tip.addEventListener('focus', place);
  tip.addEventListener('click', (e) => { e.stopPropagation(); e.preventDefault(); place(); tip.classList.toggle('show'); });
  tip.addEventListener('blur', () => tip.classList.remove('show'));
  tip.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.stopPropagation(); e.preventDefault(); } });
  return tip;
}

const toolByKey = (k) => TOOLS.find((t) => t.key === k);
const openToolStep = (k) => () => { S.view = 'manage'; S.tool = k; renderView(); watchJobs(); };

// The review steps, in the order a family usually goes through them: answer the AI's questions and name
// people first (they make search better), then clear what's not worth keeping, then the file chores.
// left(m): what's still to do (null while counting, undefined when the step doesn't apply to this library).
const STEPS = [
  { key: 'review', place: 'review', page: 'review', icon: '✓', title: 'Check AI suggestions',
    tip: 'AI tagging adds places, occasions and things to your photos. When it isn\'t sure, the tag waits here: keep it, remove it or rename it, one photo or many at a time. Nothing changes until you answer.',
    left: () => S.lib.stats.review || 0,
    line: (n) => `${plural(n, 'tag')} the AI wasn't sure about`,
    open: () => openTab('review') },
  // only until faces are turned on in this library; naming them is the step after it
  { key: 'faces', tool: true, optional: true, icon: '☺', title: 'Find the faces', done: '✓ Turned on',
    tip: 'Looks at your photos on this computer. Nothing is uploaded. The first time, it may download a small face finder.',
    left: (m) => (m.faces_off ? 1 : 0) },
  { key: 'naming', page: 'people', icon: '☺', title: 'Name faces',
    tip: 'Faces that look alike are grouped together. Type a name once and Hand-Down Drive finds that person in the rest of your photos. Guesses are faces it thinks it knows, waiting for a yes or no.',
    left: (m) => (m.faces_groups == null ? undefined : m.faces_groups + (m.faces_guesses || 0)),
    line: (n, m) => [m.faces_groups ? plural(m.faces_groups, 'group') + ' to name' : '', m.faces_guesses ? plural(m.faces_guesses, 'guess', 'guesses') + ' to check' : ''].filter(Boolean).join(' · '),
    open: () => { S.sub = null; openTab('people'); } },
  { key: 'events', page: 'events', icon: '❖', title: 'Check event names',
    tip: 'AI tagging names groups of photos taken on the same day in the same place. When it isn\'t sure of a name or a place, the event waits for you to confirm or fix it.',
    left: (m) => (m.events_review == null ? undefined : m.events_review),
    line: (n) => `${plural(n, 'event')} to confirm`,
    open: () => { S.eventsStatus = 'review'; openTab('events'); } },
  { key: 'dupes', tool: true, icon: '⧉', title: 'Clear duplicates',
    tip: 'Exact copies of the same photo, and look-alikes taken a moment apart. Pick which to keep; the rest can be archived (easy to put back) or deleted for good. Nothing goes without asking.',
    left: (m) => m.dupes },
  { key: 'blurry', tool: true, icon: '◌', title: 'Sort blurry photos',
    tip: 'Photos that look out of focus. Keep the ones that matter (or make a sharpened copy), and archive the rest. Marking one "it\'s fine" takes it off the list.',
    left: (m) => m.blurry },
  { key: 'dates', tool: true, icon: '◷', title: 'Write fixed dates into files',
    tip: 'Dates you fixed already sort the photos in Hand-Down Drive. Writing them into the files lets other apps see them too. A backup of every file is kept, and it can be undone.',
    left: (m) => m.dates },
  // these two only show up when they have something waiting
  { key: 'organize', tool: true, optional: true, icon: '▦', title: 'Sort new photos into folders',
    tip: 'New photos arrived outside the folders you sorted into. Moving them in is previewed first, and can be undone.',
    left: (m) => m.organize, available: () => typeof window.organizePanel === 'function' },
  { key: 'deleted', tool: true, optional: true, icon: '⌫', title: 'Old Deleted folder',
    tip: 'Older versions of the app set files aside in a Deleted folder. Move them to the Archive, where they can be put back or deleted for good.',
    left: (m) => m.deleted },
];
// the last step, after the checklist: hand a copy of the drive to the family. It's never "done" (there's
// always someone else to give one to), so it isn't counted and only becomes Next up once everything is clear.
const FINAL_STEP = { key: 'clone', icon: '⎘', title: 'Hand down a copy',
  tip: 'Copy the whole drive: every photo and video, the names, tags and stories, and the app. For someone in the family, or a second copy for you. They plug it in and look, with no key or account. Your drive is only read.' };
const finalAvailable = () => typeof window.clonePanel === 'function';
const stepLeft = (st, m = manageSummary) => st.left(m || {});
// the steps shown in the checklist: optional ones only while they have something waiting, and the ones
// with work left first (in their usual order), so the done ones sink to the bottom with their ✓
const shownSteps = (m = manageSummary) => {
  const steps = STEPS.filter((st) => (!st.available || st.available())
    && stepLeft(st, m) !== undefined && (!st.optional || stepLeft(st, m) > 0));
  return [...steps.filter((st) => stepLeft(st, m) !== 0), ...steps.filter((st) => stepLeft(st, m) === 0)];
};
const stepLine = (st, m) => {
  const n = stepLeft(st, m);
  if (n == null) return 'Counting…';
  if (st.tool) { const t = toolByKey(st.key); const s = t && t.status(m); if (s && n) return s; }
  return n ? st.line(n, m) : 'All done';
};
// the step whose page this is: a tool under Manage, or a page that opens from Manage (Review, People, Events)
const stepOf = (key) => STEPS.find((st) => (st.tool ? S.view === 'manage' && st.key === key : st.page === key));

// how much has been cleared: each step's count is remembered at its highest since the last all-clear
function manageProgress(m) {
  const id = (S.lib && S.lib.id) || 'lib';
  const base = PREF.get(`manageBase.${id}`, {});
  const steps = shownSteps(m);
  let total = 0, left = 0;
  for (const st of steps) {
    const n = stepLeft(st, m);
    if (n == null) continue;
    if (!(base[st.key] >= n)) base[st.key] = n;
    total += base[st.key]; left += n;
  }
  const counted = steps.every((st) => stepLeft(st, m) != null);
  if (counted && !left) { for (const k of Object.keys(base)) base[k] = 0; total = 0; }
  PREF.set(`manageBase.${id}`, base);
  const done = total - left;
  const day = new Date().toISOString().slice(0, 10);
  let today = PREF.get(`manageToday.${id}`, null);
  if (!today || today.day !== day || today.start > done) today = { day, start: done };
  PREF.set(`manageToday.${id}`, today);
  return { total, left, done, today: done - today.start, counted };
}

async function loadManageSummary(maxAge = 0) {
  if (Date.now() - manageFetched < maxAge) return manageSummary;
  manageFetched = Date.now();
  await refreshLib();
  manageSummary = (await api('/api/manage')) || {};
  return manageSummary;
}

function goStep(st) {
  PREF.set(`manageLast.${(S.lib && S.lib.id) || 'lib'}`, st.key);
  if (st.tool) openToolStep(st.key)(); else st.open();
}

// the one thing to do now
function nextStep(m, skip = manageSkipped) {
  const steps = shownSteps(m);
  const last = steps.find((st) => st.key === PREF.get(`manageLast.${(S.lib && S.lib.id) || 'lib'}`, null));
  if (last && stepLeft(last, m) > 0 && !skip.has(last.key)) return { st: last, resume: true };
  const st = steps.find((s) => stepLeft(s, m) > 0 && !skip.has(s.key)) || steps.find((s) => stepLeft(s, m) > 0);
  return st ? { st, resume: false } : null;
}

function nextUpCard(m, prog, redraw) {
  const nx = nextStep(m);
  const counting = !prog.counted && !nx;
  const bar = prog.total ? h('div', { class: 'next-progress' },
    h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round(100 * prog.done / prog.total)}%` } })),
    h('span', { class: 'small' }, `${prog.done.toLocaleString()} of ${prog.total.toLocaleString()} cleared`,
      prog.today > 0 ? h('b', { class: 'next-today' }, ` · ${prog.today.toLocaleString()} today`) : null,
      infoTip('Counts every tag checked, face named, duplicate cleared and so on since this work showed up. It\'s kept on this computer.'))) : null;
  if (!nx) {
    return h('section', { class: 'next-up done' + (counting ? ' counting' : '') },
      h('div', { class: 'next-kicker' }, counting ? 'Counting what\'s waiting…' : 'All caught up'),
      h('div', { class: 'next-main' },
        h('span', { class: 'next-icon', 'aria-hidden': 'true' }, counting ? '…' : '✓'),
        h('div', { class: 'next-text' },
          h('h3', {}, counting ? 'One moment' : 'Nothing waiting. Time to enjoy the photos!'),
          h('p', { class: 'muted' }, counting ? 'Looking for duplicates and blurry photos.'
            : finalAvailable() ? 'Your library is tidy: a good moment to hand a copy to the family. New photos from a scan or a phone will bring new steps here.'
              : 'New photos from a scan or a phone will bring new steps here.'))),
      counting ? null : h('div', { class: 'next-actions' },
        finalAvailable() ? h('button', { class: 'primary next-final', onclick: openToolStep('clone') }, `${FINAL_STEP.title} ›`) : null,
        h('button', { class: finalAvailable() ? '' : 'primary', onclick: () => { S.mode = 'gallery'; openTab('photos'); } }, 'Browse photos'),
        h('button', { onclick: openToolStep('scan') }, 'Scan for new photos'),
        typeof window.openPhones === 'function' ? h('button', { onclick: () => window.openPhones() }, 'Import from phone') : null),
      bar);
  }
  const { st, resume } = nx;
  const n = stepLeft(st, m);
  const others = shownSteps(m).filter((s) => s !== st && stepLeft(s, m) > 0).length;
  return h('section', { class: 'next-up' },
    h('div', { class: 'next-kicker' }, resume ? 'Pick up where you left off' : 'Next up',
      others ? h('span', { class: 'muted' }, ` · then ${plural(others, 'more step')}`) : null),
    h('div', { class: 'next-main' },
      h('span', { class: 'next-icon', 'aria-hidden': 'true' }, st.icon),
      h('div', { class: 'next-text' },
        h('h3', {}, st.title, infoTip(st.tip)),
        h('p', { class: 'next-left' }, stepLine(st, m)))),
    h('div', { class: 'next-actions' },
      h('button', { class: 'primary next-go', onclick: () => goStep(st) }, resume ? 'Keep going ›' : `Start ›`),
      others ? h('button', { class: 'link', onclick: () => { manageSkipped.add(st.key); PREF.set(`manageLast.${(S.lib && S.lib.id) || 'lib'}`, null); redraw(); } }, 'Skip for now') : null),
    bar);
}

function stepRow(st, m, i) {
  const n = stepLeft(st, m);
  const done = n === 0;
  const attrs = st.tool ? { class: 'tool-card step', 'data-tool': st.key } : st.place ? { class: 'place-card step', 'data-place': st.place } : { class: 'step', 'data-step': st.key };
  attrs.class += done ? ' done' : n ? ' waiting' : '';
  attrs.onclick = () => goStep(st);
  return h('button', attrs,
    h('span', { class: 'step-num', 'aria-hidden': 'true' }, done ? '✓' : String(i + 1)),
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, st.icon),
    h('span', { class: 'tool-text' }, h('b', {}, st.title),
      h('span', { class: 'tool-status small' + (n ? ' todo' : '') }, stepLine(st, m))),
    infoTip(st.tip),
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, done ? '' : '›'));
}

function finalRow(n) {
  const t = toolByKey(FINAL_STEP.key);
  return h('button', { class: 'tool-card step final', 'data-tool': FINAL_STEP.key, onclick: openToolStep(FINAL_STEP.key) },
    h('span', { class: 'step-num', 'aria-hidden': 'true' }, String(n)),
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, FINAL_STEP.icon),
    h('span', { class: 'tool-text' }, h('b', {}, FINAL_STEP.title, h('span', { class: 'final-tag small' }, 'Last step')),
      h('span', { class: 'tool-status small' }, (t && t.status({})) || '')),
    infoTip(FINAL_STEP.tip),
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, '›'));
}

// Events, People, Archive and Hidden photos, then the jobs you run when you need to, all in one grid
const LIBRARY_PLACES = ['events', 'people', 'archive', 'vault'];
function placeTile(k) {
  const p = PLACES.find((x) => x[0] === k);
  if (!p) return null;
  const [, icon, title, blurb, status] = p;
  return h('button', { class: 'place-card tile', 'data-place': k, onclick: () => openTab(k) },
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, icon),
    h('span', { class: 'tool-text' }, h('b', {}, title), h('span', { class: 'tool-status small' }, status())),
    infoTip(blurb));
}
function toolTile(t, m) {
  const card = toolCard(t, m, {});
  card.classList.add('tile');
  const blurb = card.querySelector('.tool-text > .muted');
  if (blurb) blurb.remove();
  card.append(infoTip(t.blurb));
  return card;
}

function manageHub(v) {
  S.tool = null;
  const box = h('div', { class: 'manage-sections' });
  put(v, h('main', { class: 'content manage' },
    h('div', { class: 'manage-head' },
      h('h2', { class: 'manage-title' }, 'Manage'),
      h('p', { class: 'muted manage-sub' }, emptyLibrary() ? 'Put some photos on the drive first. The steps to tidy them show up here.'
        : 'One step at a time. Your place is kept, so you can stop whenever you like.')),
    box));
  const draw = (m) => {
    const empty = emptyLibrary() && typeof window.firstPhotos === 'function';  // no photos: nothing is "tidy" or "done" yet
    const prog = manageProgress(m);
    const steps = shownSteps(m);
    const shown = TOOLS.filter((t) => !t.available || t.available());
    const stepKeys = new Set(steps.filter((st) => st.tool).map((st) => st.key));  // tools shown as steps
    if (finalAvailable()) stepKeys.add(FINAL_STEP.key);
    const updatesWaiting = shown.find((t) => t.key === 'updates' && toolWaiting(t, m));
    const tools = shown.filter((t) => !stepKeys.has(t.key) && (t.group === 'run' || t.key === 'organize' || t === updatesWaiting));
    const more = shown.filter((t) => !stepKeys.has(t.key) && !tools.includes(t) && !(t.group === 'act' && STEPS.some((st) => st.tool && st.key === t.key && !st.optional)));
    const was = box.querySelector('.more-tools');  // opened a moment ago, before the counts came in: it stays open
    const moreBox = h('details', { class: 'more-tools', open: was ? was.open : PREF.get('moreTools', false) },
      h('summary', {}, h('span', {}, 'More tools'), h('span', { class: 'muted small' }, ` ${more.length} · settings, updates and rarely used jobs`)),
      h('div', { class: 'tool-cards' }, more.map((t) => toolTile(t, m))));
    moreBox.addEventListener('toggle', () => PREF.set('moreTools', moreBox.open));
    const doneCount = steps.filter((st) => stepLeft(st, m) === 0).length;
    put(box,
      typeof window.viewerNote === 'function' ? window.viewerNote() : null,
      empty ? h('section', { class: 'next-up first-up' }, h('div', { class: 'next-kicker' }, 'Start here'),
        h('h3', {}, 'No photos on this drive yet'), window.firstPhotos()) : nextUpCard(m, prog, () => draw(manageSummary)),
      empty ? null : h('h3', { class: 'manage-group' }, 'Your checklist',
        h('span', { class: 'muted small manage-count' }, `${doneCount} of ${steps.length} done`),
        infoTip('The steps that keep a library tidy, in a good order. Do them in any order you like; each one says what\'s left, and a ✓ means it\'s done.')),
      empty ? null : h('div', { class: 'tool-cards steps' }, steps.map((st, i) => stepRow(st, m, i)), finalAvailable() ? finalRow(steps.length + 1) : null),
      h('h3', { class: 'manage-group' }, 'Library and tools'),
      h('div', { class: 'tool-cards tiles' }, LIBRARY_PLACES.map(placeTile), tools.map((t) => toolTile(t, m))),
      moreBox);
  };
  draw(manageSummary);
  Promise.all([loadManageSummary(), typeof licenceStatus === 'function' ? licenceStatus() : null]).then(([m]) => {
    if (S.view !== 'manage' || S.tool || !box.isConnected) return;
    draw(m);
  }).catch(() => {});
}

// the next step with something left, going round from this one
function stepAfter(st, m) {
  const steps = shownSteps(m);
  const i = steps.indexOf(st);
  return [...steps.slice(i + 1), ...steps.slice(0, Math.max(0, i))].find((s) => s !== st && stepLeft(s, m) > 0);
}

// The bar above a step's page: where you are in the checklist, what's left, and the next step.
// Returns null when the page isn't one of the steps (then the caller shows its plain "‹ Manage").
function manageGuide(key) {
  const st = stepOf(key);
  // until the counts are in, any step's page gets the bar; after that only the steps in the checklist
  if (!st || (Object.keys(manageSummary).length && !shownSteps().includes(st))) return null;
  PREF.set(`manageLast.${(S.lib && S.lib.id) || 'lib'}`, st.key);
  const pos = h('span', { class: 'guide-pos small' });
  const left = h('span', { class: 'guide-left small' });
  const next = h('span', { class: 'guide-next' });
  const bar = h('nav', { class: 'manage-guide crumb', 'aria-label': 'Manage steps' },
    h('button', { class: 'link back', onclick: () => openTab('manage') }, '‹ Manage'),
    pos, h('b', { class: 'guide-title' }, st.title), left, infoTip(st.tip),
    h('span', { class: 'spacer' }), next);
  const fill = (m) => {
    const steps = shownSteps(m);
    const i = steps.indexOf(st);
    put(pos, i >= 0 ? `Step ${i + 1} of ${steps.length}` : '');
    const n = stepLeft(st, m);
    put(left, n == null ? '' : n ? `· ${stepLine(st, m)}` : `· ${st.done || '✓ All done here'}`);
    left.classList.toggle('done', n === 0);
    const after = stepAfter(st, m);
    put(next, after
      ? h('button', { class: n === 0 ? 'primary guide-go' : 'guide-go', onclick: () => goStep(after), title: stepLine(after, m) }, `Next: ${after.title} ›`)
      : n === 0 ? h('button', { class: 'primary guide-go', onclick: () => openTab('manage') }, 'All caught up ›') : null);
  };
  fill(manageSummary);
  const refresh = () => loadManageSummary(4000).then((m) => { if (bar.isConnected) fill(m); }).catch(() => {});
  refresh();
  window.redrawGuide = () => { if (bar.isConnected) fill(manageSummary); };  // the count changed here: nothing to ask the app
  let drawn = false;  // the page's own first load isn't news
  window.refreshGuide = () => { if (drawn && bar.isConnected) loadManageSummary().then((m) => { if (bar.isConnected) fill(m); }).catch(() => {}); drawn = true; };
  const timer = setInterval(() => { if (!bar.isConnected) clearInterval(timer); else if (!document.hidden) refresh(); }, 15000);
  return bar;
}
