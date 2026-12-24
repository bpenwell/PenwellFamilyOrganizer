// Manage, as one guided list (2.x): families spend hours here, so the page always says what to do next.
//
// * "Next up" at the top: the one step to do now, with a big Start button. If you were in the middle of a
//   step that still has work, it offers to pick that up instead ("Pick up where you left off").
// * The checklist, folded until someone opens it: every step, always in the same order with the same number, each
//   with what's left, one ✓ when it's done ("Nothing yet" when nothing ever came up for it) and an ⓘ.
//   A bar shows how much has been cleared since the work arrived, and how much today.
// * Inside a step, a guide bar replaces the plain "‹ Manage" link: Step 3 of 6, what's left, and a Next
//   button to the next step that has work, so nobody has to come back to the list to find it.
// * Everything else (Events, People, Archive, Hidden photos, Scan, Import...) is one compact "Library and
//   tools" grid, with the rarely used tools folded under More tools.
// Progress is kept on this computer only (localStorage), per library.

let manageSummary = {};
let manageFetched = 0;
let manageOf = null;      // the library manageSummary is about: another drive starts from nothing
let manageError = null;   // the counts couldn't be asked for
const manageSkipped = new Set();  // "Skip for now" lasts until the app is reloaded

// A small ⓘ that explains something on hover, on focus (keyboard) and on tap.
function infoTip(text, label = 'What is this?') {
  const tip = h('span', { class: 'info-tip', tabindex: '0', role: 'note', 'aria-label': `${label} ${text}`, 'data-tip': text }, 'i');
  // the bubble stays inside the window: moved sideways near an edge, and under the ⓘ near the top
  const place = () => {
    const r = tip.getBoundingClientRect(), w = Math.min(304, window.innerWidth - 16);
    const x = Math.max(8, Math.min(window.innerWidth - w - 8, r.left + r.width / 2 - w / 2));
    tip.style.setProperty('--tip-x', `${Math.round(x - r.left)}px`);
    tip.classList.toggle('below', r.top < Math.max(190, 60 + 19 * Math.ceil(text.length / 38)));  // a long one needs more room above
  };
  tip.addEventListener('pointerenter', place);
  tip.addEventListener('focus', place);
  tip.addEventListener('click', (e) => { e.stopPropagation(); e.preventDefault(); place(); tip.classList.toggle('show'); });
  tip.addEventListener('blur', () => tip.classList.remove('show'));
  tip.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.stopPropagation(); e.preventDefault(); } });
  return tip;
}

// The steps' own pictures: drawn alike, so they stay clear at any size (letters and signs looked thin, and a ✓ as the
// picture of a step read as "done")
const STEP_ART = {
  dupes: '<rect x="3" y="7" width="13" height="13" rx="2"/><path d="M8 4h11a2 2 0 0 1 2 2v11"/><path d="m3.5 17 3.5-3.5 3 3 2-2 3.5 3.5"/>',
  blurry: '<path d="M12 3.5s6 6.4 6 11a6 6 0 0 1-12 0c0-4.6 6-11 6-11Z"/><path d="M9.5 15a2.7 2.7 0 0 0 2.5 2.6"/>',
  faces: '<circle cx="12" cy="12" r="8.5"/><path d="M8.5 14.2a4.3 4.3 0 0 0 7 0"/><path d="M9 9.6v.01M15 9.6v.01"/>',
  naming: '<circle cx="9.5" cy="8.5" r="3.7"/><path d="M3 20a6.5 6.5 0 0 1 9.5-5.8"/><path d="m14 20 .5-2.6 5-5 2.1 2.1-5 5L14 20Z"/>',
  events: '<rect x="3.5" y="5" width="17" height="15.5" rx="2"/><path d="M3.5 10h17M8 3v4M16 3v4"/><path d="m12 12.3.9 1.7 1.9.3-1.4 1.3.4 1.9-1.8-.9-1.8.9.4-1.9-1.4-1.3 1.9-.3Z"/>',
  review: '<path d="M20.5 12a8 8 0 0 1-11.7 7.1L4 20.5l1.4-4.3A8 8 0 1 1 20.5 12Z"/><path d="M10.2 9.9a2.3 2.3 0 1 1 3.3 2.1c-.8.4-1.1.8-1.1 1.6M12.4 16v.01"/>',
  dates: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7v5l3.4 2"/>',
  deleted: '<path d="M4 7h16M9 7V4.5h6V7M6 7l1 13h10l1-13M10 11v5.5M14 11v5.5"/>',
  clone: '<rect x="3" y="9.5" width="18" height="11" rx="1.5"/><path d="M12 9.5v11M3 14h18M12 9.5C9 9.5 7 8 7 6.2S9.800 3.500 12 9.500C14.200 3.500 17 4.400 17 6.200S15 9.500 12 9.500Z"/>',
};
function stepArt(key) {
  const s = h('span', { class: 'step-art', 'aria-hidden': 'true' });
  s.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round">${STEP_ART[key]}</svg>`;
  return s;
}

const toolByKey = (k) => TOOLS.find((t) => t.key === k);
const openToolStep = (k) => () => { S.view = 'manage'; S.tool = k; renderView(); watchJobs(); };

// The steps, in the order that saves the most work on a new drive (the family asked for this order): clear the
// copies and blurry photos first, so there is less to name and check after, then the people, the AI's questions, and
// the file chores. left(m): what's still to do (null while it isn't known, undefined when the step doesn't apply to
// this library). A step whose count is still being worked out is never done, and says what the app is doing.
const STEPS = [
  { key: 'dupes', tool: true, first: true, title: 'Clear duplicates',
    why: 'The best first step: every copy you clear is one less photo to name, tag and back up. Start with the exact copies, where nothing is lost.',
    tip: 'Extra photos are the ones beyond the one you keep of each. Every extra is in one pile only, so the piles add up. Exact copies: the very same file in more than one place. Nearly identical: the same picture, but the file differs a little, such as a new date or a copy saved by another program. Look-alikes: smaller or edited versions, and shots taken moments apart. You pick what to keep, and nothing goes without asking.',
    left: (m) => m.dupes ?? null },
  { key: 'blurry', tool: true, first: true, title: 'Sort blurry photos',
    why: 'A quick pass, blurriest first. Keep the ones that matter and set the rest aside.',
    tip: 'Photos that look out of focus. Keep the ones that matter (or make a sharpened copy), and archive the rest. Marking one "it\'s fine" takes it off the list.',
    left: (m) => m.blurry ?? null },
  // only until faces are turned on in this library; naming them is the step after it
  { key: 'faces', tool: true, optional: true, title: 'Find the faces', done: '✓ Turned on',
    why: 'It runs by itself, so start it and carry on with something else.',
    tip: 'Looks at your photos on this computer. Nothing is uploaded. The first time, it may download a small face finder.',
    left: (m) => (m.faces_off ? 1 : 0) },
  { key: 'naming', page: 'people', title: 'Name faces',
    why: 'Type a name once, and that person is found in the rest of your photos.',
    tip: 'Faces that look alike are grouped together. Type a name once and Hand-Down Drive finds that person in the rest of your photos. Guesses are faces it thinks it knows, waiting for a yes or no.',
    left: (m) => (!('dupes' in m) ? null : m.faces_groups == null ? undefined : m.faces_groups + (m.faces_guesses || 0)),
    line: (n, m) => [m.faces_groups ? plural(m.faces_groups, 'group') + ' to name' : '', m.faces_guesses ? plural(m.faces_guesses, 'guess', 'guesses') + ' to check' : ''].filter(Boolean).join(' · '),
    open: () => { S.sub = null; openTab('people'); } },
  { key: 'events', page: 'events', title: 'Check event names',
    idle: 'Nothing yet. AI tags find these.',
    why: 'A good name makes the day easy to find again.',
    tip: 'AI tagging names groups of photos taken on the same day in the same place. When it isn\'t sure of a name or a place, the event waits for you to confirm or fix it.',
    left: (m) => m.events_review ?? null,
    line: (n) => `${plural(n, 'event')} to confirm`,
    open: () => { S.eventsStatus = 'review'; openTab('events'); } },
  { key: 'review', place: 'review', page: 'review', title: 'Check AI suggestions',
    idle: 'Nothing yet. AI tags find these.',
    why: 'A yes or no for each tag, one at a time or many at once.',
    tip: 'AI tagging adds places, occasions and things to your photos. When it isn\'t sure, the tag waits here: keep it, remove it or rename it, one photo or many at a time. Nothing changes until you answer.',
    left: () => S.lib.stats.review || 0,
    line: (n) => `${plural(n, 'tag')} the AI wasn't sure about`,
    open: () => openTab('review') },
  { key: 'dates', tool: true, title: 'Write fixed dates into files',
    idle: 'Nothing yet. Dates you fix wait here.',
    why: 'So other apps sort these photos right too.',
    tip: 'Dates you fixed already sort the photos in Hand-Down Drive. Writing them into the files lets other apps see them too. A backup of every file is kept, and it can be undone.',
    left: (m) => m.dates ?? null },
  // only when it has something waiting
  { key: 'deleted', tool: true, optional: true, title: 'Old Deleted folder',
    why: 'Move them to the Archive, where they can be put back.',
    tip: 'Older versions of the app set files aside in a Deleted folder. Move them to the Archive, where they can be put back or deleted for good.',
    left: (m) => m.deleted },
];
// the last step, after the checklist: hand a copy of the drive to the family. It's never "done" (there's
// always someone else to give one to), so it isn't counted and only becomes Next up once everything is clear.
const FINAL_STEP = { key: 'clone', title: 'Hand down a copy',
  tip: 'Copy the whole drive: every photo and video, the names, tags and stories, and the app. For someone in the family, or a second copy for you. They plug it in and look, with no key or account. Your drive is only read.' };
const finalAvailable = () => typeof window.clonePanel === 'function';
const stepLeft = (st, m = manageSummary) => st.left(m || {});
// what the app is doing that this step's count waits for (server.manage_summary: `still`), if anything
const stepStill = (st, m = manageSummary) => ((m && m.still) || []).find((x) => x.steps.includes(st.key)) || null;
const stepFailed = (st, m = manageSummary) => ((m && m.failed) || {})[st.key] || null;
const stepDone = (st, m = manageSummary) => stepLeft(st, m) === 0 && !stepStill(st, m) && !stepFailed(st, m);
// nothing has ever come up for this step (AI tags were never used, no date was fixed): that isn't work somebody finished
const seenKey = () => `manageSeen.${(S.lib && S.lib.id) || 'lib'}`;
const stepIdle = (st, m = manageSummary) => !!st.idle && stepDone(st, m) && !PREF.get(seenKey(), []).includes(st.key);
// remembered on the Manage page and inside a step, so finishing the last one there counts as done
function noteSeen(m) {
  const seen = PREF.get(seenKey(), []);
  const now = STEPS.filter((st) => st.idle && stepLeft(st, m) > 0 && !seen.includes(st.key)).map((st) => st.key);
  if (now.length) PREF.set(seenKey(), [...seen, ...now]);
}
const STILL_WORDS = {
  scan: ['Reading your photos', 'New photos are still coming in. The steps fill in when they are all read.'],
  compare: ['Comparing your photos to find copies', 'Every photo is compared with the others, to find copies and look-alikes.'],
  looks: ['Getting your photos ready to compare', 'A quick look at each photo, so copies and look-alikes can be found.'],
  sharp: ['Checking how sharp each photo is', 'Photos that look out of focus are added here as they are found.'],
  faces: ['Looking for faces', 'Groups of faces to name are added here as they are found.'],
};
const stillWhat = (x) => (STILL_WORDS[x.what] || ['Counting'])[0];
// "45,000 of 140,000 · 32% · about 2 min left"
function stillHow(x) {
  if (x.paused) return 'paused';
  if (!x.total) return x.what === 'scan' ? 'finding them first' : 'just started';
  const pct = Math.min(99, Math.round(100 * x.done / x.total));
  return [`${x.done.toLocaleString()} of ${plural(x.total, 'photo')}`, `${pct}%`, fmtEta(x.eta_seconds) || (pct < 90 ? 'working out how long' : 'almost done')].join(' · ');
}
// The steps in the checklist, always in the same order, so a step keeps its place and number whatever gets done or found
// (they used to be shuffled: work first, done last). Find the faces and Name faces are two halves of one step and take
// turns; the old Deleted folder comes last, only while it has something in it.
const shownSteps = (m = manageSummary) => STEPS.filter((st) => (!st.available || st.available())
  && stepLeft(st, m) !== undefined && (!st.optional || stepLeft(st, m) > 0));
const stepLine = (st, m) => {
  const n = stepLeft(st, m), still = stepStill(st, m);
  if (!n && still) return `${stillWhat(still)}: ${stillHow(still)}`;
  if (!n && stepFailed(st, m)) return 'Couldn\'t be checked. Open it to try again.';
  if (stepIdle(st, m)) return st.idle;
  if (n == null) return manageError ? 'Not counted' : 'Counting…';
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
  noteSeen(m);
  let total = 0, left = 0;
  for (const st of steps) {
    const n = stepLeft(st, m);
    if (n == null) continue;
    if (!(base[st.key] >= n)) base[st.key] = n;
    total += base[st.key]; left += n;
  }
  const counted = steps.every((st) => stepLeft(st, m) > 0 || stepDone(st, m));
  if (counted && !left) { for (const k of Object.keys(base)) base[k] = 0; total = 0; }
  PREF.set(`manageBase.${id}`, base);
  const done = total - left;
  const day = new Date().toISOString().slice(0, 10);
  let today = PREF.get(`manageToday.${id}`, null);
  if (!today || today.day !== day || today.start > done) today = { day, start: done };
  PREF.set(`manageToday.${id}`, today);
  return { total, left, done, today: done - today.start, counted };
}

function sameLibrary() {
  const id = (S.lib && S.lib.id) || null;
  if (id !== manageOf) { manageSummary = {}; manageFetched = 0; manageError = null; manageSkipped.clear(); manageOf = id; }
}
async function loadManageSummary(maxAge = 0, again = false) {
  sameLibrary();
  if (Date.now() - manageFetched < maxAge && !manageError) return manageSummary;
  manageFetched = Date.now();
  await refreshLib();
  return askCounts(api, again);
}
// The app was closed since: the copies found last time show at once, while they're counted again
function lastKnown(m) {
  const key = `manageDupes.${manageOf || 'lib'}`;
  if (m.dupes != null) PREF.set(key, { dupes: m.dupes, dupes_tiers: m.dupes_tiers });
  else if (PREF.get(key, null)) return { ...m, ...PREF.get(key, null) };
  return m;
}
async function askCounts(ask, again) {
  const of = manageOf;
  try {
    const m = (await ask('/api/manage' + (again ? '?again=1' : ''))) || {};
    if (of === manageOf) { manageSummary = lastKnown(m); manageError = null; }
  } catch (e) { if (of === manageOf) manageError = e; throw e; }
  return manageSummary;
}
// while something is still being worked out, ask again every moment and draw what's new
let followTimer = null;
function followCounts(alive, draw) {
  clearTimeout(followTimer);
  const still = manageSummary.still || [];
  if (!still.length) return;
  watchJobs();  // the bottom bar says the same thing
  const quick = still.some((x) => x.what === 'compare');
  followTimer = setTimeout(async () => {
    if (!alive()) return;
    if (!document.hidden) {
      await askCounts(apiRaw).catch(() => {});  // no answer: what's shown stays, and it's asked again
      if (!alive()) return;
      if (!(manageSummary.still || []).length) await refreshLib().catch(() => {});
      if (!alive()) return;
      draw(manageSummary);
    }
    followCounts(alive, draw);
  }, quick ? 1000 : 3000);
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
  // copies and blurry photos come first even while they're still being looked for; faces take hours, so they don't hold up the rest
  const waits = (s) => stepLeft(s, m) > 0 || (s.first && !!stepStill(s, m));
  const st = steps.find((s) => waits(s) && !skip.has(s.key)) || steps.find((s) => stepLeft(s, m) > 0) || steps.find((s) => stepStill(s, m));
  return st ? { st, resume: false } : null;
}

// The step to do now is still being worked out: what the app is doing, how far it is and how long it takes
function stillCard(st, still, m, redraw) {
  const pct = still.total ? Math.min(99, Math.round(100 * still.done / still.total)) : 0;
  const other = shownSteps(m).find((s) => s !== st && stepLeft(s, m) > 0);
  return h('section', { class: 'next-up counting', 'aria-live': 'off' },
    h('div', { class: 'next-kicker' }, `Next up: ${st.title}`, h('span', { class: 'muted next-pos' }, ` · step ${shownSteps(m).indexOf(st) + 1} of ${shownSteps(m).length}`)),
    h('div', { class: 'next-main' },
      h('span', { class: 'next-icon', 'aria-hidden': 'true' }, stepArt(st.key)),
      h('div', { class: 'next-text' },
        h('h3', {}, `${stillWhat(still)}…`, infoTip(st.tip)),
        h('p', { class: 'next-left' }, stillHow(still)),
        h('p', { class: 'muted' }, STILL_WORDS[still.what] ? STILL_WORDS[still.what][1] : ''))),
    h('div', { class: 'next-progress' }, h('div', { class: 'bar' }, h('i', { style: { width: `${Math.max(3, pct)}%` } }))),
    h('div', { class: 'next-actions' },
      other ? h('button', { class: 'primary next-meanwhile', onclick: () => goStep(other) }, `Meanwhile: ${other.title} ›`)
        : h('button', { onclick: () => { S.mode = 'gallery'; openTab('photos'); } }, 'Browse photos meanwhile'),
      other ? h('span', { class: 'muted small' }, stepLine(other, m)) : null));
}

function nextUpCard(m, prog, redraw) {
  const nx = nextStep(m);
  if (nx && !(stepLeft(nx.st, m) > 0)) return stillCard(nx.st, stepStill(nx.st, m), m, redraw);
  const failed = manageError || shownSteps(m).some((st) => stepFailed(st, m));
  if (!nx && failed) {
    return h('section', { class: 'next-up done failed' },
      h('div', { class: 'next-kicker' }, 'Not everything was checked'),
      h('div', { class: 'next-main' }, h('span', { class: 'next-icon', 'aria-hidden': 'true' }, '!'),
        h('div', { class: 'next-text' }, h('h3', {}, 'Some steps couldn\'t be counted'),
          h('p', { class: 'muted' }, 'So there may be more to do than you see here. Your photos are fine.'))),
      h('div', { class: 'next-actions' }, h('button', { class: 'primary next-again', onclick: (e) => busy(e.currentTarget, 'Checking…', () => redraw(true)) }, 'Check again')));
  }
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
          h('p', { class: 'muted' }, counting ? 'Asking the app what there is to tidy: copies, blurry photos, faces to name.'
            : finalAvailable() ? 'Your library is tidy: a good moment to hand a copy to the family. New photos from a scan or a phone will bring new steps here.'
              : 'New photos from a scan or a phone will bring new steps here.'))),
      counting ? null : h('div', { class: 'next-actions' },
        finalAvailable() ? h('button', { class: 'primary next-final', onclick: openToolStep('clone') }, `${FINAL_STEP.title} ›`) : null,
        h('button', { class: finalAvailable() ? '' : 'primary', onclick: () => { S.mode = 'gallery'; openTab('photos'); } }, 'Browse photos'),
        h('button', { onclick: openToolStep('scan') }, 'Scan for new photos'),
        typeof window.openPhones === 'function' ? h('button', { onclick: () => window.openPhones() }, 'Import photos') : null),
      bar);
  }
  const { st, resume } = nx;
  const n = stepLeft(st, m);
  const steps = shownSteps(m), rest = steps.filter((s) => s !== st && stepLeft(s, m) > 0), others = rest.length;
  // nothing done here yet: this is the start. Finding faces takes hours by itself, so it's offered beside the first steps
  const fresh = !resume && !prog.done;
  const faces = st.first && STEPS.find((s) => s.key === 'faces' && stepLeft(s, m) > 0 && (!s.available || s.available()));
  return h('section', { class: 'next-up' },
    h('div', { class: 'next-kicker' }, resume ? 'Pick up where you left off' : fresh ? 'Start here' : 'Next up',
      h('span', { class: 'muted next-pos' }, ` · step ${steps.indexOf(st) + 1} of ${steps.length}`)),
    h('div', { class: 'next-main' },
      h('span', { class: 'next-icon', 'aria-hidden': 'true' }, stepArt(st.key)),
      h('div', { class: 'next-text' },
        h('h3', {}, st.title, infoTip(st.tip)),
        h('p', { class: 'next-left' }, stepLine(st, m)),
        h('p', { class: 'muted next-why' }, st.why))),
    h('div', { class: 'next-actions' },
      h('button', { class: 'primary next-go', onclick: () => goStep(st) }, resume ? 'Keep going ›' : `Start ›`),
      others ? h('button', { class: 'link', onclick: () => { manageSkipped.add(st.key); PREF.set(`manageLast.${(S.lib && S.lib.id) || 'lib'}`, null); redraw(); } }, 'Skip for now') : null,
      faces ? h('button', { class: 'link next-faces', title: faces.tip, onclick: () => goStep(faces) }, 'Let it find faces while you do this') : null),
    bar,
    others ? h('div', { class: 'next-then small' }, h('span', { class: 'muted' }, 'Also waiting: '),
      rest.map((s) => h('button', { class: 'link', title: stepLine(s, m), onclick: () => goStep(s) }, `${steps.indexOf(s) + 1}. ${s.title}`))) : null);
}

function stepRow(st, m, i) {
  const n = stepLeft(st, m);
  const idle = stepIdle(st, m), done = stepDone(st, m) && !idle, still = stepStill(st, m);
  const attrs = st.tool ? { class: 'tool-card step', 'data-tool': st.key } : st.place ? { class: 'place-card step', 'data-place': st.place } : { class: 'step', 'data-step': st.key };
  attrs.class += done ? ' done' : n ? ' waiting' : still ? ' still' : idle ? ' idle' : '';
  attrs.onclick = () => goStep(st);
  return h('button', attrs,
    h('span', { class: 'step-num', role: done ? 'img' : null, 'aria-label': done ? 'Done' : null, 'aria-hidden': done ? null : 'true' }, done ? '✓' : String(i + 1)),
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, stepArt(st.key)),
    h('span', { class: 'tool-text' }, h('b', {}, st.title),
      h('span', { class: 'tool-status small' + (n ? ' todo' : '') }, stepLine(st, m))),
    infoTip(st.tip),
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, done ? '' : '›'));
}

// not one of the numbered steps: it's never finished (there's always someone else to give a copy to)
function finalRow() {
  const t = toolByKey(FINAL_STEP.key);
  return h('div', { class: 'tool-cards final-row' }, h('button', { class: 'tool-card step final', 'data-tool': FINAL_STEP.key, onclick: openToolStep(FINAL_STEP.key) },
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, stepArt(FINAL_STEP.key)),
    h('span', { class: 'tool-text' }, h('b', {}, FINAL_STEP.title, h('span', { class: 'final-tag small' }, 'Whenever you like')),
      h('span', { class: 'tool-status small' }, (t && t.status({})) || '')),
    infoTip(FINAL_STEP.tip),
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, '›')));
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
  sameLibrary();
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
    // every box is in one of these, so the numbers add up to what's there
    const idle = steps.filter((st) => stepIdle(st, m)).length, done = steps.filter((st) => stepDone(st, m)).length - idle;
    const todo = steps.length - done - idle;
    const list = empty ? null : h('details', { class: 'checklist', open: box.querySelector('.checklist') ? box.querySelector('.checklist').open : PREF.get('stepsOpen', false) },
      h('summary', {}, h('span', {}, 'Your checklist'),
        h('span', { class: 'muted small manage-count' }, [`${done} done`, todo ? `${todo} to do` : '', idle ? `${idle} nothing yet` : ''].filter(Boolean).join(' · ')),
        infoTip('You don\'t need this list: the box above always has your next step, and picks up where you left off. Open it to see every step, or to do one out of turn. A ✓ means a step is finished. "Nothing yet" means nothing has come up for it so far.')),
      h('div', { class: 'tool-cards steps' }, steps.map((st, i) => stepRow(st, m, i))));
    if (list) list.addEventListener('toggle', () => PREF.set('stepsOpen', list.open));
    put(box,
      typeof window.viewerNote === 'function' ? window.viewerNote() : null,
      empty ? h('section', { class: 'next-up first-up' }, h('div', { class: 'next-kicker' }, 'Start here'),
        h('h3', {}, 'No photos on this drive yet'), window.firstPhotos()) : nextUpCard(m, prog, (again) => (again ? load(true) : draw(manageSummary))),
      list,
      !empty && finalAvailable() ? finalRow() : null,
      h('h3', { class: 'manage-group' }, 'Library and tools'),
      h('div', { class: 'tool-cards tiles' }, LIBRARY_PLACES.map(placeTile), tools.map((t) => toolTile(t, m))),
      moreBox);
  };
  draw(manageSummary);
  const here = () => S.view === 'manage' && !S.tool && box.isConnected;
  // drawn again while someone reads an ⓘ or is on a button with the keyboard: that stays as it is until the next time
  const follow = (m) => { if (!box.querySelector('.info-tip:hover, .info-tip.show, :focus-visible')) draw(m); };
  const load = (again) => Promise.all([loadManageSummary(0, again), typeof licenceStatus === 'function' ? licenceStatus() : null]).then(([m]) => {
    if (!here()) return;
    draw(m);
    followCounts(here, follow);
  }).catch(() => { if (here()) draw(manageSummary); });
  load();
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
  sameLibrary();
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
    noteSeen(m);
    const steps = shownSteps(m);
    const i = steps.indexOf(st);
    put(pos, i >= 0 ? `Step ${i + 1} of ${steps.length}` : '');
    const n = stepLeft(st, m);
    put(left, stepIdle(st, m) ? `· ${st.idle}` : stepDone(st, m) ? `· ${st.done || '✓ All done here'}` : n || stepStill(st, m) ? `· ${stepLine(st, m)}` : '');
    left.classList.toggle('done', stepDone(st, m) && !stepIdle(st, m));
    const after = stepAfter(st, m);
    put(next, after
      ? h('button', { class: n === 0 ? 'primary guide-go' : 'guide-go', onclick: () => goStep(after), title: stepLine(after, m) }, `Next: ${after.title} ›`)
      : stepDone(st, m) ? h('button', { class: 'primary guide-go', onclick: () => openTab('manage') }, steps.every((s) => stepDone(s, m)) ? 'All caught up ›' : 'Back to Manage ›') : null);
  };
  fill(manageSummary);
  const refresh = () => loadManageSummary(4000).then((m) => { if (bar.isConnected) { fill(m); followCounts(() => bar.isConnected, fill); } }).catch(() => {});
  refresh();
  window.redrawGuide = () => { if (bar.isConnected) fill(manageSummary); };  // the count changed here: nothing to ask the app
  let drawn = false;  // the page's own first load isn't news
  window.refreshGuide = () => { if (drawn && bar.isConnected) loadManageSummary().then((m) => { if (bar.isConnected) { fill(m); followCounts(() => bar.isConnected, fill); } }).catch(() => {}); drawn = true; };
  const timer = setInterval(() => { if (!bar.isConnected) clearInterval(timer); else if (!document.hidden) refresh(); }, 15000);
  return bar;
}
