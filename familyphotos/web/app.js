'use strict';
/* Hand-Down Drive (formerly Family Photos): single-page app. No build step, no outside libraries. */

// ---------------------------------------------------------------- helpers
const $ = (sel, el = document) => el.querySelector(sel);

// (the small ⓘ that explains something, infoTip, is in manage.js)
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2), v);
    else if (k === 'style' && typeof v === 'object') for (const [sk, sv] of Object.entries(v)) { if (sk.startsWith('--')) el.style.setProperty(sk, sv); else el.style[sk] = sv; }
    else if (v === true) el.setAttribute(k, '');
    else el.setAttribute(k, v);
  }
  for (const kid of kids.flat(Infinity)) {
    if (kid == null || kid === false) continue;
    add(el, kid instanceof Node ? kid : document.createTextNode(String(kid)));
  }
  return el;
}

function norm(kids) {
  return kids.flat(Infinity).filter((k) => k != null && k !== false).map((k) => (k instanceof Node ? k : document.createTextNode(String(k))));
}
function put(el, ...kids) { el.replaceChildren(...norm(kids)); return el; }
function add(el, ...kids) { el.append(...norm(kids)); return el; }

// The working strip: a fixed bar along the bottom of the window that says what the app is doing, with a
// glowing bar while something loads and a filling bar with time left while a background job runs. It floats
// over the page (nothing moves when it comes and goes) and only shows after a short moment.
const LOAD_WORDS = [[/^\/api\/photos/, 'Loading photos'], [/^\/api\/facets/, 'Loading filters'], [/^\/api\/duplicates/, 'Looking for duplicates'],
  [/^\/api\/screenshots/, 'Loading screenshots'], [/^\/api\/blurry/, 'Loading blurry photos'], [/^\/api\/events/, 'Loading events'], [/^\/api\/(people|faces)/, 'Loading family and friends'],
  [/^\/api\/review/, 'Loading things to review'], [/^\/api\/search|^\/api\/suggest/, 'Searching'], [/^\/api\/similar/, 'Finding similar photos'],
  [/^\/api\/photo\//, 'Loading photo details'], [/^\/api\/manage/, 'Counting what there is to tidy'],
  [/^\/api\/videos/, 'Loading videos'], [/^\/api\/archive/, 'Opening the Archive'], [/^\/api\/places/, 'Loading places'], [/^\/api\/map/, 'Loading the map'], [/^\/api\/progress/, 'Counting what was done'], [/^\/api\/(growing|lucky|onthisday)/, 'Selecting photos'],
  [/^\/api\/(folders|labels|reorganize)/, 'Reading the folders'], [/^\/api\/clone/, 'Measuring your library'], [/^\/api\/drives/, 'Looking for drives'], [/^\/api\/date/, 'Looking up dates'],
  [/^\/api\/transcript/, 'Loading what was said'], [/^\/api\/(licence|ai)/, 'Checking your settings'], [/^\/api\/(diagnostics|notices|changelog|plans)/, 'Opening the list'], [/^\/api\/second-copy/, 'Looking at your second copy']];
const QUIET = /^\/api\/(jobs|delete|sharpen|scan|status|transcribe|update|vault\/job|reorganize\/job|phones|phones\/preview|phones\/job|phones\/shown|phones\/wifi|second-copy)(\?|$)/; // polling: never flashes the strip
// `jobs`: the tasks under way, the most important one first (`job`)
const WORK = { pending: new Map(), seq: 0, jobs: [], last: null, lastAt: 0, timer: null, get job() { return this.jobs[0] || null; }, set job(j) { this.jobs = j ? [j] : []; } };
function loadWords(path, body) {
  if (path === '/api/open') return 'Opening your photos';
  if (body !== undefined) return 'Saving';
  const hit = LOAD_WORDS.find(([re]) => re.test(path));
  return hit ? hit[1] : 'Getting this page ready';
}
function loadStart(path, body) {
  if (QUIET.test(path) && body === undefined) return null;
  const id = ++WORK.seq;
  WORK.pending.set(id, loadWords(path, body));
  setTimeout(renderWorkbar, 300);
  return id;
}
function loadEnd(id) {
  WORK.pending.delete(id);
  renderWorkbar();
}
// Changes made one after another (naming faces, mostly) are saved in the order they were made, and the strip
// counts them: "Asking Grandma… 1/2 · Naming 12 faces Alex". Pages redraw once, after the last one, so a card isn't
// pulled away while the next is being picked. `refresh` ({ key, run }) is that redraw, run once per key.
const SAVE_VERBS = ['Asking Grandma', 'Untangling cousins', 'Saying cheese', 'Jogging memories', 'Matching smiles', 'Leafing through albums'];
const SAVES = { total: 0, done: 0, now: '', verb: '', timer: null, since: 0, last: Promise.resolve(), after: new Map(), redrawing: false,
  match: false, failed: [], stalled: null };
const SAVE_WAIT = 75000;  // a save that hasn't answered by now isn't going to: say so instead of holding up the rest
const savesWaiting = () => SAVES.done < SAVES.total;
const savesOn = () => SAVES.total > 0 || SAVES.redrawing;
function nextVerb() {
  const rest = SAVE_VERBS.filter((x) => x !== SAVES.verb);
  SAVES.verb = rest[Math.floor(Math.random() * rest.length)];
}
function savesNow(label) { SAVES.now = label; SAVES.since = Date.now(); }
function savesClock() {
  if (SAVES.timer) return;
  nextVerb();
  let n = 0;
  SAVES.timer = setInterval(() => { if (++n % 3 === 0) nextVerb(); renderWorkbar(); }, 1000);
  setTimeout(renderWorkbar, 300);
}
// `fn` throws when it didn't save. It then stays in the strip with "Try again" (unless the app said what's wrong
// with it, such as a missing name: trying again wouldn't help), and the ones behind it carry on.
function saveInTurn(label, fn, refresh) {
  if (!SAVES.total) savesNow(label);
  SAVES.total++;
  savesClock();
  if (SAVES.total > 1) renderWorkbar();
  const run = SAVES.last.then(async () => {
    savesNow(label);
    if (SAVES.total > 1) renderWorkbar();
    try {
      if (SAVES.stalled) throw SAVES.stalled;  // the one before never answered: don't wait as long for each of these
      return await fn();
    } catch (e) {
      if (e.timedOut) SAVES.stalled = e;
      if (!(e.status >= 400 && e.status < 500)) SAVES.failed.push({ label, fn, refresh, err: e });
      if (e.status !== 402) console.error(e);
      toast(e.message, e);
      return null;
    } finally {
      SAVES.done++;
      if (!savesWaiting()) SAVES.stalled = null;
      if (refresh) SAVES.after.set(refresh.key, refresh.run);
      savesRedraw();
    }
  });
  SAVES.last = run.catch(() => null);
  return run;
}
function retrySaves() {
  for (const f of SAVES.failed.splice(0)) saveInTurn(f.label, f.fn, f.refresh);
}
// After the last change: draw the page again, then check every other face against what was just said (seconds on a
// big library, so once for all of them) and draw it again if that changed anything. Changes made meanwhile don't
// wait for this: they are saved at once, and it starts over when they are in.
async function savesRedraw() {
  if (SAVES.redrawing && SAVES.wake) SAVES.wake();
  if (SAVES.redrawing || savesWaiting()) return;
  SAVES.redrawing = true;
  savesClock();
  const drawn = new Map();
  const draw = async (runs) => {
    savesNow('Updating the page');
    renderWorkbar();
    for (const r of runs) await guard(r);
  };
  while ((SAVES.after.size || SAVES.match) && !savesWaiting()) {
    if (SAVES.after.size) {
      const now = [...SAVES.after];
      SAVES.after.clear();
      now.forEach(([k, r]) => drawn.set(k, r));
      await draw(now.map(([, r]) => r));
    } else {
      await new Promise((r) => setTimeout(r, 400));  // more changes often follow
      if (savesWaiting() || SAVES.after.size) continue;
      // a change made while they are checked is drawn as soon as it is saved, not after the check
      let found = null;
      const check = matchFaces().then((r) => { found = { r }; if (SAVES.wake) SAVES.wake(); });
      while (!found) {
        await new Promise((r) => { SAVES.wake = r; });
        SAVES.wake = null;
        if (found || savesWaiting() || !SAVES.after.size) continue;
        const now = [...SAVES.after];
        SAVES.after.clear();
        now.forEach(([k, r]) => drawn.set(k, r));
        await draw(now.map(([, r]) => r));
        if (!found) savesNow('Checking everyone else');
      }
      await check;
      if (found.r) await draw(drawn.values());
    }
  }
  SAVES.redrawing = false;
  if (savesWaiting()) return;  // something new was picked meanwhile: its end comes back here
  clearInterval(SAVES.timer);
  SAVES.timer = null;
  SAVES.total = SAVES.done = 0;
  renderWorkbar();
}
// The app answers a change to who is who with `match_later`: the other faces still have to be checked against it.
function matchFacesSoon() {
  SAVES.match = true;
  setTimeout(savesRedraw);
}
async function matchFaces() {
  SAVES.match = false;
  savesNow('Checking everyone else');
  renderWorkbar();
  const t = $('#toast'), said = t.classList.contains('on') ? t.textContent : '';
  let r;
  try { r = await apiRaw('/api/faces/match', {}); } catch (e) {
    if (e.status !== 402) toast('Your changes are saved. Everyone else will be checked after your next change.', e);
    return false;
  }
  if (r.superseded) { SAVES.match = true; return false; }
  const note = learnedNote(r).trim();
  if (!note) return false;
  S.tagsCache = null;
  // beside what was just said about the change itself, if that is still showing
  if (!t.classList.contains('on')) toast(note);
  else if (t.textContent === said && t.classList.contains('has-action')) t.insertBefore(document.createTextNode(` ${note}`), t.lastChild);  // its button stays
  else if (t.textContent === said && !t.classList.contains('has-error') && !t.classList.contains('has-action')) toast(`${said} ${note}`);
  return true;
}
// changes still waiting their turn, or not saved, would be lost if the window closed now: the browser asks first
// (and while photos are being read or files saved, where the window doesn't ask by itself: desktop.py)
window.addEventListener('beforeunload', (e) => { if (savesWaiting() || SAVES.failed.length || S.asksItself && !S.reloading && WORK.stops) e.preventDefault(); });
// The window's close button while the app is still at work (desktop._closing). true: the question is on the screen.
window.askToClose = (what) => {
  if ($('.close-ask')) return true;
  modal('Close Hand-Down Drive?', h('div', { class: 'close-ask' },
    h('p', {}, h('b', {}, `${what.label} isn't done yet.`), what.goes_on ? ' It goes on the next time you open this drive.' : ' It stops here. What is done so far is kept.'),
    h('p', { class: 'muted' }, 'Keep the drive plugged in until the app is closed.')),
  (close) => [h('button', { onclick: async (e) => { await busy(e.currentTarget, 'Closing…', () => guard(() => api('/api/window/close', {}))); } }, 'Close anyway'),
    h('button', { class: 'primary', onclick: close }, 'Keep it open')], null, () => { apiRaw('/api/window/stay', {}).catch(() => {}); });
  return true;
};
const lower1 = (s) => s.charAt(0).toLowerCase() + s.slice(1);
// What the strip shows of a task: its name, how far it is, and the time left
function jobSegment(j) {
  const pct = j.total ? Math.min(100, (j.done / j.total) * 100) : null;
  const still = j.state === 'paused' || j.state === 'waiting';
  return { still, pct, text: j.state === 'paused' ? `Paused: ${j.label}` : j.state === 'waiting' ? `${j.label}: ${lower1(jobState(j))}` : [j.label, j.note].filter(Boolean).join(' · '),
    // an import from a phone says where it is in words too; at 100% it's still adding them to the library
    num: still || pct == null || (j.phone && pct >= 100) ? '' : `${Math.round(pct)}%`, eta: still ? '' : fmtEta(j.eta_seconds) };
}
// The strip is one bar, shared between what goes on at the same time: each task has its own piece with its name under it.
// How many fit goes by the window; "2 more" opens Activity with the rest.
const segmentsThatFit = () => (window.innerWidth >= 1100 ? 3 : window.innerWidth >= 720 ? 2 : 1);
const setText = (el, text) => { if (el.textContent !== text) el.textContent = text; };  // what stays the same isn't read out again
function renderWorkbar() {
  let bar = document.getElementById('workbar');
  if (!bar) {
    bar = h('div', { id: 'workbar', role: 'status', 'aria-live': 'polite' }, h('div', { class: 'wb-row' }, h('span', { class: 'wb-verb', 'aria-hidden': 'true', hidden: true }), h('div', { class: 'wb-segs' }), h('span', { class: 'wb-slow', 'aria-hidden': 'true', hidden: true }),
      h('span', { class: 'wb-failed', hidden: true }), h('button', { class: 'link wb-retry', hidden: true, onclick: retrySaves }, 'Try again'),
      h('button', { class: 'link wb-dismiss', hidden: true, title: 'Leave these as they were', onclick: () => { SAVES.failed = []; renderWorkbar(); } }, 'Dismiss'),
      h('span', { class: 'spin wb-loading', role: 'img' }), h('button', { class: 'link wb-new', hidden: true, onclick: () => window.showNewPhotos() }), h('button', { class: 'link wb-import', hidden: true, onclick: () => window.openPhones() }, 'Open import'), h('button', { class: 'link wb-more', onclick: () => openJobs() }, 'Details')));
    document.body.appendChild(bar);
  }
  const saves = SAVES.total, saving = savesOn(), left = savesWaiting(), failed = SAVES.failed;
  const loading = saving ? [] : [...WORK.pending.values()];  // the count already covers what they load and save
  // the import page shows how far the import is itself: one bar, not two
  const jobs = onPhonesPage() && WORK.jobs.some((j) => j.phone) ? [] : WORK.jobs;
  const segs = [];
  if (saving) segs.push({ text: saves > 1 ? (left ? `${SAVES.done + 1}/${saves} · ${SAVES.now}` : `${failed.length ? '' : `All ${saves} saved · `}${SAVES.now}`) : SAVES.now,
    pct: saves < 2 || !left ? null : Math.max(6, (SAVES.done / saves) * 100) });
  // beside a task a page that loads gets a small wheel: a piece of its own would make the others jump
  else if (loading.length && !jobs.length) segs.push({ text: `${loading[loading.length - 1]}…`, pct: null });
  const room = Math.max(saving ? 0 : 1, segmentsThatFit() - segs.length);
  segs.push(...jobs.slice(0, room).map(jobSegment));
  const fresh = window.newPhotos();  // photos that came in while somebody looks at a page of photos: shown when they ask
  if (fresh && !segs.length) segs.push({ text: fresh.done ? 'Your new photos are in.' : 'New photos are coming in.', pct: fresh.done ? 100 : null, still: fresh.done });
  const news = bar.querySelector('.wb-new');
  news.hidden = !fresh;
  setText(news, !fresh ? '' : fresh.done ? 'Show them' : `Show ${plural(fresh.n, 'new one')}`);
  const on = segs.length > 0 || failed.length > 0;
  bar.classList.toggle('on', on);
  savedLine(on);
  document.body.classList.toggle('working', on);
  const host = bar.querySelector('.wb-segs');
  while (host.children.length > Math.max(1, segs.length)) host.lastChild.remove();
  while (host.children.length < Math.max(1, segs.length)) host.append(h('div', { class: 'wb-seg' }, h('div', { class: 'wb-track' }, h('i')), h('div', { class: 'wb-line' }, h('span', { class: 'wb-text' }), h('span', { class: 'wb-num' }))));
  [...host.children].forEach((el, i) => {
    const s = segs[i] || { text: '', pct: 0 }, alone = segs.length < 2;
    el.classList.toggle('moving', s.pct == null && !s.still);
    el.classList.toggle('still', !!s.still);
    el.querySelector('.wb-track i').style.width = s.pct == null ? '' : `${s.pct}%`;
    const all = [s.text, s.num, s.eta].filter(Boolean).join(' · ');
    setText(el.querySelector('.wb-text'), alone ? all : s.text);  // side by side, the number keeps its place at the end
    setText(el.querySelector('.wb-num'), alone ? '' : s.num || '');
    el.title = alone ? '' : all;
  });
  const wheel = bar.querySelector('.wb-loading'), load = jobs.length && loading.length ? `${loading[loading.length - 1]}…` : '';
  wheel.hidden = !jobs.length;
  wheel.classList.toggle('off', !load);
  if (wheel.title !== load) { wheel.title = load; wheel.setAttribute('aria-label', load); }
  const verb = bar.querySelector('.wb-verb');
  const atWork = jobs.some((j) => j.state === 'working');
  verb.hidden = !saving && !atWork;
  setText(verb, saving ? `${SAVES.verb}…` : atWork ? 'Saving…' : '');
  const secs = saving ? Math.floor((Date.now() - SAVES.since) / 1000) : 0;
  const slow = bar.querySelector('.wb-slow');
  slow.hidden = secs < 5;
  slow.textContent = secs < 5 ? '' : `${secs} seconds${left && secs >= 20 ? ', longer than usual' : ''}`;
  const lost = bar.querySelector('.wb-failed');
  lost.hidden = !failed.length;
  lost.textContent = !failed.length ? '' : failed.length === 1 ? `Not saved: ${failed[0].label}` : `${failed.length} changes weren't saved`;
  lost.title = failed.map((f) => f.label).join('\n');
  bar.querySelector('.wb-retry').hidden = bar.querySelector('.wb-dismiss').hidden = !failed.length;
  const more = jobs.length - Math.min(room, jobs.length);
  bar.querySelector('.wb-more').hidden = !jobs.length;
  setText(bar.querySelector('.wb-more'), more ? `${more} more` : 'Details');
  bar.querySelector('.wb-import').hidden = !jobs.some((j) => j.phone);
}
// While nothing is going on: one small line where the bar would be, that says whether the drive could be unplugged (the family asked for this).
// The app answers it (server.drive_saved): no task at work, and everything written through to the drive.
function savedLine(busyNow) {
  let el = document.getElementById('saved-line');
  if (!el) {
    el = h('div', { id: 'saved-line', role: 'status', hidden: true });
    document.body.appendChild(el);
  }
  const d = S.drive;
  el.hidden = busyNow || WORK.saved == null || !d || !$('header.top');
  if (el.hidden) return;
  const own = d.label === 'Home folder' || /^C:$/i.test(d.letter || '');  // photos on the computer itself: nothing to unplug
  const words = !WORK.saved ? 'Saving…' : own ? 'All changes saved' : 'All changes saved. Safe to unplug';
  if (el.dataset.says === words) return;
  el.dataset.says = words;
  el.title = own || !WORK.saved ? '' : 'Everything you did is on the drive. Close the app, eject the drive on your computer, then unplug it.';
  put(el, WORK.saved ? icon('check') : null, words);
}
let savedTimer = null;
function savedSoon() { clearTimeout(savedTimer); savedTimer = setTimeout(watchJobs, 400); }  // after a change: ask at once, not at the next round
window.addEventListener('resize', () => { if (WORK.jobs.length > 1) renderWorkbar(); });
const PHONE_JOBS = ['phone_import', 'phone_wifi'];
const onPhonesPage = () => S.view === 'manage' && S.tool === 'phones';
// a button that shows it's working until the action finishes
async function busy(btn, label, fn) {
  const old = btn ? [...btn.childNodes] : [];  // its words and its icon
  if (btn) { btn.disabled = true; btn.classList.add('busy'); if (label) btn.textContent = label; }
  try { return await fn(); } finally { if (btn) { btn.disabled = false; btn.classList.remove('busy'); btn.replaceChildren(...old); } }
}

// a small button that saves something: a spinner stands in its place until `fn` is done
async function spinning(btn, fn) {
  const spin = h('span', { class: 'spin', role: 'status', 'aria-label': 'Saving' });
  spin.style.width = `${Math.max(16, btn.offsetWidth)}px`;
  btn.replaceWith(spin);
  try { return await fn(); } finally { if (spin.isConnected) spin.replaceWith(btn); }
}

// for small edits shown on screen at once: no loading bar, an error toast (and false) if it didn't save
async function apiQuiet(path, body) {
  try { return await apiRaw(path, body); } catch (e) { toast(`That didn't save: ${e.message || e}`, e); return null; }
}

async function api(path, body, wait, signal) {
  const tok = loadStart(path, body);
  let e;
  try { return await apiRaw(path, body, wait, signal); } catch (x) { e = x; } finally { if (tok) loadEnd(tok); }
  if (!e.secondCopy || body.without_copy) throw e;
  // no second copy of these files is known: somebody answers first (copycheck.js)
  const said = await askSecondCopy(e.secondCopy, path);
  if (!said) throw Object.assign(e, { quiet: true });
  return api(path, { ...body, ...said, without_copy: true }, wait, signal);
}
// The browser has six connections to the app. Pages waiting for a slow drive could take them all, and then nothing else got
// through: Activity stayed empty and Pause did nothing. So at most LANES questions for pages are on their way at once.
// What is running, a photo being opened and every change (a POST) don't wait here.
const LANES = 4, FIRST = /^\/api\/(jobs|scan|photos|photo\/\d+|phones\/(job|wifi|shown|preview))(\?|$)/;
const LANE = { on: 0, queue: [] };
function laneTaken(signal) {
  if (LANE.on < LANES) { LANE.on++; return Promise.resolve(); }
  return new Promise((go, no) => {
    const next = () => { if (signal) signal.removeEventListener('abort', gone); go(); };
    const gone = () => { LANE.queue.splice(LANE.queue.indexOf(next), 1); no(signal.reason); };
    if (signal && signal.aborted) { no(signal.reason); return; }
    if (signal) signal.addEventListener('abort', gone, { once: true });
    LANE.queue.push(next);
  });
}
function laneFree() {
  const next = LANE.queue.shift();
  if (next) next(); else LANE.on--;  // the next one takes over this place
}
// `wait`: give up after this many milliseconds (e.timedOut), for a change that holds up others behind it
async function apiRaw(path, body, wait, signal) {
  if (body !== undefined || FIRST.test(path)) return apiSend(path, body, wait, signal);
  await laneTaken(signal);
  try { return await apiSend(path, body, wait, signal); } finally { laneFree(); }
}
async function apiSend(path, body, wait, signal) {
  const opts = body === undefined ? {} : {
    method: 'POST', body: JSON.stringify(body),
    headers: { 'Content-Type': 'application/json', 'X-Family-Photos': '1' },
  };
  if (wait) opts.signal = AbortSignal.timeout(wait);
  if (signal) opts.signal = signal;
  let r, data;
  try {
    r = await fetch(path, opts);
    data = await r.json().catch((e) => { if (e.name === 'TimeoutError') throw e; return {}; });
  } catch (e) {
    if (wait && e instanceof TypeError) throw new Error('Hand-Down Drive didn\'t answer. Check that it\'s still open, then try again.');
    if (e.name !== 'TimeoutError') throw e;
    throw Object.assign(new Error('Your photo drive didn\'t answer in time. Check that it\'s plugged in, then try again.'), { timedOut: true });
  }
  if (!r.ok) {
    const e = new Error(data.error || 'Hand-Down Drive didn\'t answer the way it should. Try again.');
    e.errorId = data.error_id || null;
    e.status = r.status;
    e.secondCopy = data.second_copy || null;
    throw e;
  }
  stillThere(path, data);
  if (body !== undefined && !/^\/api\/(jobs|folders|second-copy)\//.test(path)) savedSoon();
  if (data.match_later && path !== '/api/status') matchFacesSoon();
  return data;
}

// Previews are cached for a week, so their address carries the preview's name: a crop makes a new one.
const BUST = {};
function thumbSrc(id, thumb, large) {
  const v = (String(thumb || '').split('/').pop() || '').replace(/\.jpg$/, '').slice(0, 8) + (BUST[id] || '');
  return `/thumb/${id}?${large ? 's=l&' : ''}v=${v}`;
}
// a photo's preview changed (turned, rotated): every tile of it already on the page shows the new one
function swapThumbs(id, thumb) {
  document.querySelectorAll(`img[src*="/thumb/${id}?"]`).forEach((img) => {
    const u = new URL(img.src, location.href);
    if (u.pathname !== `/thumb/${id}`) return;
    img.src = thumbSrc(id, thumb, u.searchParams.get('s') === 'l');
  });
}
// the full photo: its address changes with its preview (a crop, a rotation or a turn for viewing makes a new one),
// so a picture the browser kept from before isn't shown again
const mediaSrc = (id, thumb) => {
  const v = (BUST[id] || '') + (String(thumb || '').split('/').pop() || '').replace(/\.jpg$/, '').slice(0, 8);
  return `/media/${id}${v ? `?v=${v}` : ''}`;
};

let toastTimer;
// toast(msg) for a note; toast(msg, error) for a problem: it stays longer and has a "Copy error details" button
function toast(msg, err) {
  if (err && err.status === 402) return;  // the product key dialog is already saying it (licence.js)
  const t = $('#toast');
  t.textContent = msg;
  t.classList.toggle('has-error', !!err);
  t.classList.remove('has-action');
  // the app's own answers ("Type a name.") are not something to report
  if (err && (err.errorId || !(err.status >= 400 && err.status < 500))) t.append(' ', copyDetailsButton(err.errorId || null, 'Copy error details'));
  if (err) t.append(h('button', { class: 'toast-close', 'aria-label': 'Close', title: 'Close', onclick: () => { clearTimeout(toastTimer); t.classList.remove('on'); } }, icon('close')));
  t.classList.add('on');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('on'), err ? 12000 : 3500);
}
const plural = (n, one, many) => `${n.toLocaleString()} ${n === 1 ? one : (many || one + 's')}`;
// a note with one button (Undo), kept on screen long enough to press it
function toastAction(msg, label, fn) {
  toast(msg);
  const t = $('#toast');
  t.classList.add('has-action');
  t.append(' ', h('button', { class: 'link toast-act', onclick: () => { t.classList.remove('on'); fn(); } }, label));
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('on'), 9000);
}
// a safety net: an action whose error nobody caught still says something instead of silently doing nothing
window.addEventListener('unhandledrejection', (e) => {
  const err = e.reason;
  if (!err || err.name === 'AbortError') return;
  console.error(err);
  toast(`Something didn't work: ${err.message || err}`, err instanceof Error ? err : null);
});
// a page whose first load failed (the message says why) offers to try again instead of saying "Loading…" for good
function couldntLoad(el, again) {
  put(el, h('div', { class: 'panel couldnt-load' }, h('p', {}, 'This page couldn\'t load.'), h('div', { class: 'row' }, h('button', { onclick: again }, 'Try again'))));
}
async function guard(fn) {
  try { return await fn(); } catch (e) { if (e.quiet) return; toast(e.message, e); if (e.status !== 402) console.error(e); }
}

// Everything needed to find a problem (stack trace, version, jobs, what held the catalog, the log), copied
// as text the family can paste into a message.
async function copyDiagnostics(errorId) {
  const r = await apiRaw('/api/diagnostics' + (errorId ? `?error=${encodeURIComponent(errorId)}` : ''));
  try {
    await navigator.clipboard.writeText(r.text);
  } catch (e) {  // no clipboard permission (or an old window): select it for Ctrl+C instead
    const ta = h('textarea', { class: 'diag-text', readonly: true }, r.text);
    const dlg = h('div', { class: 'modal-bg', onclick: (ev) => { if (ev.target === dlg) dlg.remove(); } },
      h('div', { class: 'modal' }, h('p', {}, 'Press Ctrl+C to copy these details, then paste them into your email.'), ta,
        h('div', { class: 'row' }, h('button', { onclick: () => dlg.remove() }, 'Close'))));
    document.body.append(dlg);
    ta.focus();
    ta.select();
    return false;
  }
  return true;
}
function copyDetailsButton(errorId, label) {
  return h('button', { class: 'link copy-details', onclick: async (ev) => {
    ev.stopPropagation();
    const b = ev.currentTarget;
    try {
      if (await copyDiagnostics(errorId)) { b.textContent = 'Copied. Paste it into your email.'; }
    } catch (e) { b.textContent = `Couldn't copy: ${e.message}`; }
  } }, label || 'Copy error details');
}

function fmtBytes(n) {
  if (n == null) return '';
  const u = ['B', 'KB', 'MB', 'GB', 'TB'];
  let i = 0;
  while (n >= 1023.5 && i < u.length - 1) { n /= 1024; i++; }
  return `${n.toFixed(n < 10 && i ? 1 : 0)} ${u[i]}`;
}
const MONTHS = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August', 'September', 'October', 'November', 'December'];
function fmtDate(iso, withTime) {
  if (!iso) return 'Unknown date';
  const [d, t] = iso.split('T');
  const [y, m, day] = d.split('-').map(Number);
  let s = `${MONTHS[m - 1]} ${day}, ${y}`;
  if (withTime && t && t !== '12:00:00' && t !== '00:00:00') s += `, ${new Date(2000, 0, 1, Number(t.slice(0, 2)), Number(t.slice(3, 5))).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}`;
  return s;
}
const SOURCE_LABEL = {
  exif: 'the camera', xmp: 'details saved in the photo', video: 'details saved in the video', filename: 'the file name',
  claude: 'estimated by AI', user: 'set by family', folder: 'the folder name (approximate)', suspect: 'the camera, but it looks wrong',
  phone: 'the phone', file: 'the file (approximate)',
};
const GROUPS = ['People', 'Pets', 'Places', 'Events', 'Activities', 'Things', 'Setting', 'Keywords'];
// the two kinds that are easy to mix up, wherever a kind of tag is shown or picked
// The group is still called People in the library; on the page it's Family and friends
const groupName = (g) => (g === 'People' ? 'Family and friends' : g);
const GROUP_HINTS = { Events: 'What was going on: a birthday, Christmas, a trip', Activities: 'What was being done: swimming, opening presents' };
const UNCERTAIN = new Set(['folder', 'suspect', 'file']);
const debounce = (fn, ms) => { let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); }; };

// ---------------------------------------------------------------- state
const S = {
  lib: null, drive: null, view: 'photos', q: '', mode: 'search', tool: null,
  f: { tag: [], year: null, kind: null, camera: null, uncertain: false, untagged: false, gps: false, dupes: false, blurry: false, shots: false, event: null, folder: null, since: null, priority: null, place: null, spot: null, person: null, label: null, somebody: null },
  order: 'desc', seed: 1, items: [], shifted: 0, total: 0, tagNames: {}, selected: new Set(), lastClicked: null, tagsCache: null, facetsOpen: {},
};
const app = () => $('#app');

function queryString(extra = {}) {
  const p = new URLSearchParams();
  if (S.q) p.set('q', S.q);
  for (const t of S.f.tag) p.append('tag', t);
  for (const k of ['year', 'kind', 'camera', 'event', 'folder', 'since', 'priority', 'place', 'spot', 'person', 'label', 'somebody']) if (S.f[k] != null) p.set(k, S.f[k]);
  for (const k of ['uncertain', 'untagged', 'gps', 'dupes', 'blurry', 'shots']) if (S.f[k]) p.set(k, '1');
  p.set('order', S.order);
  if (S.order === 'shuffle') p.set('seed', S.seed);
  if (S.q && S.peopleAny === S.q) p.set('people', 'any');
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p.toString();
}
const organizeOn = () => !!S.lib;
// Videos have their own tab, so browsing the Photos tab leaves them out unless "Show videos here too" is on.
// A search finds every photo and video that matches. Documents are only in their own tab; a search says how many match (documentNote).
const withVideos = () => PREF.get('withVideos', false);
const photoQuery = (extra = {}) => queryString({ nodocs: '1', ...(withVideos() || S.q || S.f.place || S.f.spot || S.f.person ? {} : { novideo: '1' }), ...extra });

// ---------------------------------------------------------------- boot
async function boot() {
  const st = await api('/api/status');
  S.support = st.support_email;
  S.os = st.os; S.inBrowser = st.in_browser; S.asksItself = st.asks_itself;
  if (typeof window.signInFirst === 'function' && await window.signInFirst()) return;  // account.js
  if (st.match_later) matchFacesSoon();  // the app was closed before that was done
  if (st.scan && (st.scan.waiting || ['starting', 'finding', 'reading', 'grouping'].includes(st.scan.state))) {
    // only somebody who has no photos to look at yet sees the page that waits for them
    if (!(st.library && (window.lookingAround() || st.scan.waiting || await window.enoughToSee(st.scan)))) return showScan(st.drive, st.library && st.library.name);
    window.followScan();  // they were looking around already
  }
  if (st.library) {
    S.lib = st.library; S.drive = st.drive; S.damaged = st.damaged;
    if (splitRoute(location.hash).view) return applyRoute();
    return showLibrary();
  }
  showPicker();
}

// ---------------------------------------------------------------- drive picker
const APP_NAME = 'Hand-Down Drive';
function brand() {
  return h('h1', { class: 'brand' }, h('img', { src: '/logo.svg', alt: '', width: 40, height: 40 }), APP_NAME);
}
let showOtherDrives = false;
async function showPicker(fromRoute) {
  S.lib = null;
  if (fromRoute !== true && location.hash && location.hash !== '#/') history.pushState(null, '', '#/');
  const root = h('div', { class: 'picker' },
    brand(),
    h('div', { id: 'drives' }, h('div', { class: 'muted' }, 'Looking for drives…')),
    desktopOffer(),
    typeof window.helpDialog === 'function' ? h('p', { class: 'picker-help' }, h('button', { class: 'link', onclick: () => window.helpDialog() }, 'Need help?'),
      S.inBrowser ? [' ', h('button', { class: 'link', onclick: quitApp }, 'Close the app')] : null) : null);
  put(app(), root);
  const data = await guard(() => api('/api/drives'));
  if (!data) return;
  const box = $('#drives');
  // the drive the app runs from comes first, then the one opened last time on this computer
  const rank = (d) => (d.volume_id === data.home_volume_id ? 2 : 0) + (d.volume_id === data.last_volume_id ? 1 : 0);
  const libs = data.drives.filter((d) => d.has_library).sort((a, b) => rank(b) - rank(a));
  // a new drive with the app on it has no library yet: it's the one they mean, so it stands with the libraries
  const fresh = data.drives.filter((d) => !d.has_library && d.volume_id === data.home_volume_id);
  const others = data.drives.filter((d) => !d.has_library && !fresh.includes(d));
  const refresh = h('button', { class: 'link', onclick: showPicker }, 'Refresh');
  const libCard = (d) => {
    const last = d.volume_id === data.last_volume_id;
    const home = d.volume_id === data.home_volume_id;
    const libName = (d.library_info && d.library_info.name) || 'Family Photos';
    return h('div', { class: 'drive lib' + (last || home ? ' last' : '') },
      home ? homeBadge()
        : last ? h('div', {}, h('span', { class: 'badge ok' }, withIcon('check', 'Opened last time'))) : null,
      d.library_info && d.library_info.cloned_from ? h('div', {}, h('span', { class: 'badge copy-badge' }, `A copy${d.library_info.cloned_at ? `, made ${fmtDate(d.library_info.cloned_at)}` : ''}`)) : null,
      h('div', { class: 'libname' }, libName),
      h('div', { class: 'small muted' }, `On ${d.label || 'drive'} (${d.letter})${d.library_on === 'computer' ? ' · tags kept on this computer' : ''}`),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: (e) => openDrive(d, e.currentTarget) }, 'Open')));
  };
  const homeBadge = () => h('div', {}, h('span', { class: 'badge ok', title: 'Hand-Down Drive was started from this drive.' }, withIcon('check', 'The app runs from this drive')));
  const freshCard = (d) => h('div', { class: 'drive lib last fresh' }, homeBadge(),
    h('div', { class: 'libname' }, d.new_name || 'Family Photos'),
    h('div', { class: 'small muted' }, `On ${d.label || 'drive'} (${d.letter}). Set it up once, then add your photos.`),
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: async (e) => {
        if (d.read_only) return scanDialog(d);
        const r = await busy(e.currentTarget, 'Setting up…', () => guard(() => api('/api/scan', { volume_id: d.volume_id, store: 'drive' })));
        if (r) showScan(d, d.new_name);
      } }, 'Set up this drive'),
      h('button', { class: 'link', onclick: () => scanDialog(d) }, 'More choices')));
  const driveCard = (d) => {
    const used = d.total ? (d.total - d.free) / d.total : 0;
    return h('div', { class: 'drive' },
      h('div', { class: 'name' }, `${d.label || 'Drive'} `, h('span', { class: 'muted' }, `(${d.letter})`)),
      h('div', { class: 'small muted' }, `${d.type}${d.read_only ? ' · can\'t be changed' : ''} · ${fmtBytes(d.total - d.free)} of ${fmtBytes(d.total)} used`),
      h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round(used * 100)}%` } })),
      h('div', { class: 'row' }, h('button', { onclick: () => scanDialog(d) }, 'Look for photos here')));
  };
  const otherBox = h('div', { class: 'drives' }, others.map(driveCard));
  const toggle = h('button', { onclick: () => { showOtherDrives = !showOtherDrives; draw(); } });
  const draw = () => {
    otherBox.hidden = !showOtherDrives && libs.length + fresh.length > 0;
    toggle.textContent = showOtherDrives ? 'Hide other drives' : `Show other drives (${others.length})`;
  };
  put(box,
    libs.length + fresh.length
      ? [h('div', { class: 'muted' }, !libs.length ? 'Your new drive. ' : libs.length === 1 ? 'Your photo library. ' : 'Your photo libraries. ', 'Plug in another drive any time and press ', refresh, '.'),
        h('div', { class: 'drives' }, fresh.map(freshCard), libs.map(libCard))]
      // a library was open here before: its drive is unplugged, and scanning another drive isn't what they want
      : data.last_volume_id && !data.drives.some((d) => d.volume_id === data.last_volume_id)
        ? h('div', {}, h('p', {}, h('b', {}, 'The drive with your photos isn\'t plugged in.'), ' Plug it in, wait a few seconds, then press ', refresh, '.'),
          others.length ? h('p', { class: 'muted small' }, 'Starting with a new drive? Select it below.') : null)
        : h('div', { class: 'muted' }, others.length ? 'Select the drive with your photos. '
          : 'No drives found. Plug in the drive with your photos, then press ', refresh, others.length ? null : '.'),
    others.length ? [
      libs.length + fresh.length ? h('div', { class: 'row', style: { marginTop: '22px' } }, toggle,
        h('span', { class: 'small muted' }, 'The app hasn\'t looked for photos on these drives yet.')) : null,
      otherBox] : null);
  draw();
}

// The icon on this computer's desktop (desktopicon.py): offered under the drives until it's there or somebody says no thanks
const desktopTip = (st) => infoTip((st.copies ? `This saves a copy of the app${st.size ? ` (${fmtBytes(st.size)})` : ''} on this computer and ${st.menu ? 'adds it to your list of apps' : 'puts an icon for it on your desktop'}. ` : st.menu ? 'This adds the app to your list of apps. ' : 'This puts an icon for the app on your desktop. ')
  + 'Your photos stay on the drive, so plug it in first. You can take the icon off again under Settings and help.');
const desktopIcon = (what, btn, wait) => busy(btn, wait, () => guard(() => api('/api/desktop-icon', { do: what })));
function desktopOffer() {
  const box = h('div', { class: 'desktop-offer', hidden: true });
  const show = (st) => {
    if (!st || !st.offer) return;
    box.hidden = false;
    put(box, h('span', {}, `Want to open Hand-Down Drive from your ${st.menu ? 'list of apps' : 'desktop'} next time? `, desktopTip(st)),
      h('span', { class: 'row' },
        h('button', { class: 'desktop-add', onclick: async (e) => {
          if (await desktopIcon('add', e.currentTarget, 'Adding…')) put(box, h('span', { role: 'status' }, withIcon('check', `Hand-Down Drive is ${st.menu ? 'in your list of apps' : 'on your desktop'}. Next time, plug in your drive and open the app there.`)));
        } }, st.menu ? 'Add it to my apps' : 'Put it on my desktop'),
        h('button', { class: 'link', onclick: async (e) => { if (await desktopIcon('no', e.currentTarget, 'No thanks')) box.remove(); } }, 'No thanks')));
  };
  api('/api/desktop-icon').then(show, () => {});  // only an offer: without an answer there is none
  return box;
}

async function openDrive(d, btn, anyway) {
  const r = await busy(btn, 'Opening…', () => guard(() => api('/api/open', { volume_id: d.volume_id, ...(anyway ? { anyway } : {}) })));
  if (r) opened(d, r);
}
// what opening a drive (or putting its library right) led to: the library, a scan, or a damaged file
function opened(d, r) {
  if (r.needs_scan) return scanDialog(d);
  if (r.damaged) return damagedDialog(d, r);
  S.damaged = false;
  if (r.scanning) return showScan(r.drive || d, r.library && r.library.name);
  S.lib = r.library; S.drive = r.drive;
  resetFilters();
  showLibrary();
  if (r.rescued) toast(`${plural(r.rescued, 'photo')} came back from your earlier library.`);
  if (r.carrying_on) {  // the bar at the bottom says how far it is
    window.followScan();
    if (!r.rescued) toast('The app is reading the rest of your photos.');
  }
}

// The file with the names, tags and stories is damaged (snapshots.py): use a spare copy of it, or scan again
function damagedDialog(d, r) {
  const copies = r.copies || [];
  let pick = copies.length ? copies[0].id : null;
  const when = (c) => fmtDate(c.at, true);
  const repair = (close, body, wait) => async (e) => {
    const x = await busy(e.currentTarget, wait, () => guard(() => api('/api/library/repair', { volume_id: d.volume_id, confirm: true, ...body() })));
    if (!x) return;
    close();
    if (x.rescued) toast(`${plural(x.rescued, 'photo')} came back. Looking for the rest…`);
    if (body().copy && x.opened && !x.scanning) {  // photos added since that copy was made: look for them now
      toast('Your library is back. Looking for photos added since that copy…');
      if (await guard(() => api('/api/scan', {}))) return showScan(x.drive, x.library.name);
    }
    opened(d, x);
  };
  modal('The file with your names and tags is damaged', h('div', { class: 'damaged' },
    h('p', {}, h('b', {}, 'Your photos are fine.'), ' Only the file that remembers names, tags, stories and dates is damaged. '
      + 'That can happen when a drive is unplugged while the app is saving.'),
    copies.length ? [
      h('p', {}, 'A spare copy brings back everything up to its date. What you changed after that needs doing again.'),
      copies.length > 1 ? h('div', { class: 'damaged-copies' }, copies.map((c, i) => h('label', {},
        h('input', { type: 'radio', name: 'copy', value: c.id, checked: i === 0, onchange: () => { pick = c.id; useBtn().textContent = `Use the copy from ${when(c)}`; } }),
        ` ${when(c)}`, i === 0 ? h('span', { class: 'muted small' }, ' · the newest') : null))) : null,
      h('p', { class: 'small muted' }, 'Repairing keeps every photo, name and tag that can still be read, then looks for the rest.'),
    ] : h('p', {}, 'The app can repair it. It keeps every photo, name and tag that can still be read, then looks for the rest.'),
    h('p', { class: 'small muted' }, 'The damaged file is set aside, not deleted. If names are missing after the repair, email us.'),
    h('div', { class: 'row' }, typeof window.emailUs === 'function' ? window.emailUs('Email us', 'link') : null, copyDetailsButton(null, 'Copy the details'))),
  (close) => [
    r.can_open ? h('button', { onclick: (e) => { const b = e.currentTarget; openDrive(d, b, true).then(close); } }, 'Open it anyway')
      : h('button', { onclick: close }, 'Not now'),
    h('button', { class: copies.length ? '' : 'primary', onclick: repair(close, () => ({}), 'Repairing…') }, 'Repair my library'),
    copies.length ? h('button', { class: 'primary use-copy', onclick: repair(close, () => ({ copy: pick }), 'Putting it back…') }, `Use the copy from ${when(copies[0])}`) : null,
  ].filter(Boolean), 'damaged-dialog click-only');
  const useBtn = () => $('.damaged-dialog .use-copy');
}

function resetFilters() {
  S.q = ''; resetFilterOnly();
  S.selected.clear(); S.view = 'photos'; S.tagsCache = null;
}

// Enter in one of these boxes does what this button does, wherever they are. In a box of several lines too, so not for one that takes text.
function enterPresses(btn, ...boxes) {
  boxes.forEach((b) => b.addEventListener('keydown', (e) => {
    if (e.key !== 'Enter' || e.isComposing || e.defaultPrevented) return;
    e.preventDefault(); e.stopPropagation();
    if (!e.repeat) btn.click();  // a button that is off does nothing
  }));
}
// Enter in a dialog presses its main button. Never a red one, and without a box to type in never in a dialog that also has a red button
// or is 'click-only' (it asks for a yes, or can't be undone). Boxes of several lines keep Enter for a new line: there it's Ctrl+Enter.
function enterInDialog(e, bg, acts, cls) {
  if (e.key !== 'Enter' || e.isComposing || e.defaultPrevented) return;
  const el = e.target, area = el.tagName === 'TEXTAREA';
  if (area && !e.ctrlKey && !e.metaKey) return;
  const types = area || (el.tagName === 'INPUT' && ['text', 'search', 'email', 'password'].includes(el.type));
  if (!types && el !== bg && !el.matches('select,input[type=checkbox],input[type=radio]')) return;  // buttons and links have their own Enter
  if (!types && ((cls || '').includes('click-only') || acts.querySelector('.danger'))) return;
  const main = acts.querySelector('button.primary:not(.danger)');
  if (!main) return;
  e.preventDefault(); e.stopPropagation();
  if (!e.repeat) main.click();
}
// In a box with a list of names under it, the arrow keys go through the list: Enter then only picks a name, and the next Enter is the button's.
let inNames = null;
document.addEventListener('keydown', (e) => {
  const el = e.target;
  if (e.key === 'Enter') {
    if (inNames === el) e.stopImmediatePropagation();
    inNames = null;
  } else if ((e.key === 'ArrowDown' || e.key === 'ArrowUp') && el.list) {
    const q = el.value.trim().toLowerCase();
    if ([...el.list.options].some((o) => o.value.toLowerCase().includes(q))) inNames = el;
  } else inNames = null;
}, true);
document.addEventListener('input', () => { inNames = null; }, true);

function modal(title, body, actions, cls, onClose) {
  // a click beside the box closes it, except for dialogs where you pick things (the face sorter): there a stray
  // click would lose the picks
  const bg = h('div', { class: 'modal-bg', onclick: (e) => { if (e.target === bg && !(cls || '').includes('sticky')) close(); } });
  const opener = document.activeElement;
  const close = () => {
    if (!bg.isConnected) return;
    const hadFocus = bg.contains(document.activeElement); // give focus back only if it was still in this dialog
    bg.remove();
    if (onClose) onClose();
    if (hadFocus && opener && opener.isConnected && opener.focus) opener.focus();
  };
  // a dialog opened from a full-screen photo view goes on top of it, not under it
  if ($('.viewer.over') || $('.ql-bg') || $('.sw-bg')) bg.style.zIndex = 70;
  const acts = h('div', { class: 'actions' }, actions(close));
  const box = h('div', { class: 'modal' + (cls ? ' ' + cls : ''), role: 'dialog', 'aria-label': title }, h('h2', { style: { marginTop: 0 } }, title), body, acts);
  add(bg, box);
  add(document.body, bg);
  dragByTitle(box);
  // focus goes into the dialog (its first box, or the dialog itself) so Escape and Tab work in it
  bg.tabIndex = -1;
  const first = box.querySelector('input,select,textarea');
  (first || bg).focus();
  bg.addEventListener('keydown', (e) => { if (e.key === 'Escape') { e.stopPropagation(); close(); } });
  bg.addEventListener('keydown', (e) => enterInDialog(e, bg, acts, cls));
  return close;
}

// Dialogs can be moved: drag them by their title.
function dragByTitle(box) {
  const title = box.querySelector('h2');
  if (!title) return;
  title.classList.add('drag-handle');
  title.title = 'Drag to move';
  title.addEventListener('pointerdown', (e) => {
    if (e.button !== 0) return;
    const r = box.getBoundingClientRect();
    const dx = e.clientX - r.left, dy = e.clientY - r.top;
    title.setPointerCapture(e.pointerId);
    const move = (ev) => {
      box.style.position = 'fixed'; box.style.margin = '0';
      box.style.left = `${Math.min(window.innerWidth - 80, Math.max(-r.width + 120, ev.clientX - dx))}px`;
      box.style.top = `${Math.min(window.innerHeight - 40, Math.max(0, ev.clientY - dy))}px`;
    };
    const up = () => { title.removeEventListener('pointermove', move); title.removeEventListener('pointerup', up); };
    title.addEventListener('pointermove', move);
    title.addEventListener('pointerup', up);
  });
}

// Folders of a drive to tick, each one opening to the folders inside. Those are read ahead by the app (foldertree.py): while the list
// is on the page it asks for the folders on screen, so opening one shows what's inside at once and the counts fill in by themselves.
// A folder follows the one it's in until it's ticked or unticked itself. picked(): { take: ['' for the whole drive, or folders],
// skip: folders inside those }. `keep` (looking for new photos): folders with photos in the library stay ticked, so nothing leaves it here.
const TREE_PAGE = 200;  // rows drawn at a time in one folder; more come while scrolling
function folderTree(volumeId, { first, picked, all, keep, here } = {}) {
  const own = new Map();  // path -> ticked, where that was said
  const p0 = picked || {};
  own.set('', all !== false && !(p0.take || []).length && picked !== null);  // all: false, there is no "everything" to tick
  (p0.take || []).filter((p) => p !== '?').forEach((p) => own.set(p, true));  // "?": nothing is picked
  (p0.skip || []).forEach((p) => own.set(p, false));
  const up = (p) => (p.includes('/') ? p.slice(0, p.lastIndexOf('/')) : '');
  const on = (p) => (own.has(p) ? own.get(p) : on(up(p)));
  const under = (p, q) => p === '' || q.startsWith(p + '/');
  const mixed = (p) => [...own].some(([q, v]) => q !== p && under(p, q) && v !== on(p));
  const top = first || [];
  const before = new Map(own);
  const was = (p) => (before.has(p) ? before.get(p) : was(up(p)));  // ticked when the list was opened
  const locked = (f) => !!keep && !!f.here && was(f.path);
  const rows = new Map();  // path -> its row
  const drawBox = (box, path) => { const m = mixed(path); box.checked = on(path) && !m; box.indeterminate = m; };
  const draw = () => { drawBox(root, ''); rows.forEach((r, path) => drawBox(r.box, path)); };
  const set = (path, v) => {
    [...own.keys()].forEach((q) => { if (q !== '' && under(path, q)) own.delete(q); });
    if (path !== '' && on(up(path)) === v) own.delete(path); else own.set(path, v);
    if (keep && !v && !was(path)) before.forEach((t, q) => { if (q !== path && under(path, q)) own.set(q, t); });  // what the library has inside it stays
    const tops = top.map((f) => f.path);
    if (v && all !== false && !own.get('') && tops.length && tops.every(on)) { own.set('', true); tops.forEach((q) => own.delete(q)); }  // every folder is the whole drive
    draw();
    if (api_.onchange) api_.onchange();
  };

  // ---- what's on screen, and asking for it
  const seen = new Set();
  let timer = null, asking = false, over = false, misses = 0, done = false;
  const watch = new IntersectionObserver((es) => {
    es.forEach((e) => {
      const r = e.target.treeRow;
      if (r.more) { if (e.isIntersecting) r.more(); return; }
      if (e.isIntersecting) seen.add(r); else seen.delete(r);
    });
    if (seen.size) ask(0);
  });
  const ask = (ms) => { if (asking || over) return; clearTimeout(timer); timer = setTimeout(look, ms); };
  const look = async () => {
    if (!api_.el.isConnected) { over = true; watch.disconnect(); return; }  // the list was closed: the app stops reading ahead
    let url = `/api/folders/ahead?volume_id=${encodeURIComponent(volumeId)}`;
    const whole = [], counts = [];
    for (const r of seen) {
      if (whole.length + counts.length >= 60 || url.length > 8000) break;
      if (r.known && !r.f.counting) continue;
      try { url += `&${r.known ? 'count' : 'path'}=${encodeURIComponent(r.f.path)}`; } catch (_) { r.known = true; r.f.counting = false; continue; }  // a name that can't be sent
      (r.known ? counts : whole).push(r);
    }
    if (done && !whole.length && !counts.length) return;
    asking = true;
    const a = await apiRaw(url).catch(() => null);
    asking = false;
    if (!a) { if (++misses < 5) ask(2000 * misses); return; }  // opening a folder still asks for it, and says what's wrong
    misses = 0;
    done = a.done;
    a.gone.forEach((p) => forget(p));
    let drawn = false;
    a.folders.forEach((f) => {
      const r = rows.get(f.path);
      if (!r) return;
      if (f.inside) {
        r.known = true;
        r.inside = f.inside;
        if (r.kids.children.length) { fill(r.kids, r.inside); drawn = true; }
      }
      r.show(f);
    });
    if (drawn) draw();
    const wait = [...seen];
    ask(wait.some((r) => !r.known) ? 30 : wait.some((r) => r.f.counting) ? 500 : 3000);
  };

  // ---- the rows
  const forget = (path) => [...rows].forEach(([p, r]) => {
    if (p !== path && !under(path, p)) return;
    watch.unobserve(r.line);
    seen.delete(r);
    rows.delete(p);
    r.li.remove();
  });
  const fill = (ul, folders, n = 0) => {  // only what changed: what's open and ticked stays as it is
    ul.shown = Math.max(ul.shown || TREE_PAGE, n);
    const want = folders.slice(0, ul.shown), paths = new Set(want.map((f) => f.path));
    if (ul.rest) { watch.unobserve(ul.rest); ul.rest.remove(); ul.rest = null; }
    [...ul.children].forEach((li) => { if (!paths.has(li.treePath)) forget(li.treePath); });
    want.forEach((f, i) => {
      const had = rows.get(f.path);
      if (had) had.show(f);
      const li = had ? had.li : row(f);
      if (ul.children[i] !== li) ul.insertBefore(li, ul.children[i] || null);
    });
    if (folders.length > want.length) {
      const more = () => { fill(ul, folders, ul.shown + TREE_PAGE); draw(); };
      ul.rest = h('li', {}, h('button', { type: 'button', class: 'link tree-rest', onclick: more }, `${plural(folders.length - want.length, 'more folder')}`));
      ul.rest.treeRow = { more };
      ul.append(ul.rest);
      watch.observe(ul.rest);
    }
  };
  const row = (f0) => {
    const r = { f: f0, known: false, inside: null };
    const path = f0.path;
    r.box = h('input', { type: 'checkbox', value: path, onchange: () => set(path, r.box.checked) });
    r.kids = h('ul', { hidden: true });
    const note = h('span', { class: 'small muted' });
    const turn = h('button', { type: 'button', class: 'tree-turn', 'aria-expanded': 'false', 'aria-label': `Folders in ${f0.name}`, onclick: () => open() }, icon('right'));
    const open = async () => {
      if (!r.inside) {
        const a = await busy(turn, '…', () => guard(() => api(`/api/folders/quick?volume_id=${encodeURIComponent(volumeId)}&path=${encodeURIComponent(path)}`)));
        if (!a) return;
        r.inside = r.inside || a.folders;
        r.show({ ...r.f, more: r.inside.length > 0, reading: false });
      }
      if (!r.kids.children.length) { fill(r.kids, r.inside); draw(); }
      r.kids.hidden = !r.kids.hidden || !r.inside.length;
      put(turn, icon(r.kids.hidden ? 'right' : 'down'));
      turn.setAttribute('aria-expanded', String(!r.kids.hidden));
    };
    r.show = (f) => {
      r.f = f;
      r.box.disabled = f.label === 'private' || locked(f);
      turn.classList.toggle('none', !f.more && !f.reading);
      turn.classList.toggle('soft', !!f.reading);  // not known yet if there's anything to open
      const words = f.label === 'private' ? withIcon('lock', 'private') : f.label === 'work' && !on(path) ? 'work' : locked(f) ? 'in your library' : '';
      const count = f.closed ? 'won\'t open' : f.media ? plural(f.media, 'photo') + (f.counting ? ' so far…' : '') : f.counting ? 'counting…' : '';
      note.className = 'small ' + (f.closed ? 'warn' : 'muted');
      put(note, words, words && count ? ' · ' : '', count);
    };
    r.line = h('div', { class: 'tree-row' }, turn, h('label', {}, r.box, h('span', {}, f0.name), note));
    r.line.treeRow = r;
    r.li = h('li', {}, r.line, r.kids);
    r.li.treePath = path;
    rows.set(path, r);
    r.show(f0);
    watch.observe(r.line);
    return r.li;
  };
  const root = h('input', { type: 'checkbox', value: '', disabled: locked({ path: '', here }), onchange: () => set('', root.checked) });
  const list = h('ul', {});
  const api_ = { onchange: null,
    el: h('div', { class: 'folders tree' }, all === false ? null : h('label', { class: 'tree-all' }, root, h('b', {}, all || 'The whole drive')), list),
    picked: () => ({ take: [...own].filter(([q, v]) => v && (q === '' || !on(up(q)))).map(([q]) => q).sort(),
      skip: [...own].filter(([q, v]) => !v && q !== '' && on(up(q))).map(([q]) => q).sort() }) };
  fill(list, top);
  draw();
  return api_;
}

async function scanDialog(d, rescan = false) {
  const folders = await guard(() => api('/api/folders/quick?volume_id=' + encodeURIComponent(d.volume_id)));
  if (!folders) return;
  const nameIn = h('input', { type: 'text', value: (d.library_info && d.library_info.name) || d.new_name || 'Family Photos' });
  const onDrive = h('input', { type: 'radio', name: 'store', value: 'drive', checked: !d.read_only, disabled: d.read_only });
  const onPc = h('input', { type: 'radio', name: 'store', value: 'computer', checked: d.read_only });
  const docs = h('input', { type: 'checkbox', checked: folders.documents });  // off until somebody ticks it (the family asked for this)
  const tree = folderTree(d.volume_id, { first: folders.folders, picked: folders.picked, all: 'Everything on the drive', keep: rescan, here: folders.here });
  const inside = rescan && folders.here;
  const body = h('div', {},
    h('p', { class: 'muted' }, 'Your photos are only read, never moved, renamed or changed.'),
    rescan ? null : [
      h('label', {}, 'Library name'), nameIn,
      h('label', {}, 'Where should names, tags and thumbnails be kept?'),
      h('label', { style: { fontWeight: 400 } }, onDrive, ' On this drive (best for most families, because they go where the drive goes)'),
      h('label', { style: { fontWeight: 400 } }, onPc, ' On this computer only (nothing is added to the drive)'),
    ],
    h('label', {}, 'Folders to look in'),
    tree.el,
    h('p', { class: 'small muted' }, inside ? 'Tick a folder to add it. The app also looks for new photos in the folders you already have.'
      : 'Untick a folder to leave it out, or open it to select the ones inside.'),
    inside ? h('p', { class: 'small muted' }, 'To take a folder out, go to ', h('button', { class: 'link', onclick: () => { shut(); openTool('labels'); } }, 'Your folders')) : null,
    h('label', { style: { fontWeight: 400 } }, docs, ' Include documents, such as PDF and Word files', rescan ? infoTip('Documents that are already in your library stay in it.') : null),
    rescan ? null : h('p', { class: 'small muted' }, 'A big drive can take a while the first time.'));
  const shut = modal(rescan ? `Refresh ${d.label || d.letter}` : `Look for photos on ${d.label || d.letter}`, body, (close) => [
    h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async () => {
      const p = tree.picked();
      if (!p.take.length) return toast('Select at least one folder.');
      const r = await guard(() => api('/api/scan', { volume_id: d.volume_id, name: nameIn.value, store: onPc.checked ? 'computer' : 'drive', folders: p.take.length === 1 && !p.take[0] ? [] : p.take, skip: p.skip, include_documents: docs.checked }));
      if (!r) return;
      close();
      if (rescan && S.lib && !emptyLibrary()) { toast('Looking for new photos in the background.'); window.followScan(); } else showScan(d, rescan ? null : nameIn.value);
    } }, 'Start looking')]);
}

// The scan ended: say what was found
async function scanEnded(s) {
  const st = await api('/api/status');
  if (st.library) { S.lib = st.library; S.drive = st.drive; }
  // a new, empty drive: the first screen says what to do next, so no "nothing was found" over it
  if (!(s.state === 'done' && st.library && emptyLibrary())) {
    // the next step isn't easy to find for someone who has just seen their photos for the first time
    if (s.state === 'done' && s.new) toastAction(s.message || 'Finished looking for photos.', 'Tidy up your photos', () => openTab('manage'));
    else toast(s.message || 'Finished looking for photos.');
  }
  return st;
}
function showScan(d, libName) {
  const label = h('div', { class: 'muted' }, 'Starting…');
  const bar = h('i', { style: { width: '0%' } });
  const go = h('button', { class: 'primary big', disabled: true, onclick: (e) => busy(e.currentTarget, 'Opening…', async () => { left = await window.lookAround(); }) });
  const around = h('div', { class: 'scan-around' }, go,
    h('p', { class: 'muted small' }, 'You can look at your first photos or import from your phone. The rest keep coming in meanwhile.'));
  // shown from the start, so nobody thinks they have to wait for the whole drive; ready after ten seconds, or sooner with enough to see
  let wait = 10;
  const ready = () => { wait = 0; go.disabled = false; go.textContent = 'Start looking around'; };
  const count = () => {
    if (!wait || !go.isConnected) return;
    go.textContent = `Start looking around in ${wait}`;
    setTimeout(() => { if (wait > 1) { wait--; count(); } else if (wait) ready(); }, 1000);
  };
  let left = false;  // they went to their photos: the note at the top follows the scan from there
  const prints = h('div', { class: 'scan-prints', 'aria-hidden': 'true', hidden: true });
  const stop = h('button', { onclick: async () => { if (await guard(() => api('/api/scan/cancel', {}))) { stop.disabled = true; stop.textContent = 'Stopping…'; } } }, 'Stop');
  const pause = h('button', { onclick: async () => { const s = await api('/api/scan').catch(() => null); if (s) await api(`/api/jobs/scan/${s.paused ? 'resume' : 'pause'}`, {}).catch(() => null); } }, 'Pause');
  put(app(), h('div', { class: 'picker' },
    h('h1', {}, `Looking through ${libName || (d && d.library_info && d.library_info.name) || (d ? (d.label || d.letter) : 'drive')}`),
    d ? h('div', { class: 'muted' }, `Drive ${d.letter}${d.label ? ' (' + d.label + ')' : ''}`) : null,
    h('p', { class: 'muted' }, 'Leave this window open. You can stop and carry on later.'),
    h('div', { class: 'panel' }, label, h('div', { class: 'bar progress' }, bar), h('div', { class: 'row', style: { marginTop: '10px' } }, pause, stop)),
    around,
    prints));
  // the photos themselves, as they're found: at most two new prints a second, so each one can be seen
  const laid = new Set();
  const lay = (recent) => (recent || []).filter((p) => !laid.has(p.id)).slice(-2).forEach((p) => {
    laid.add(p.id);
    const img = new Image();
    img.alt = '';
    img.onload = () => {
      prints.hidden = false;
      prints.prepend(h('figure', { class: 'scan-print' }, img, h('figcaption', {}, p.year || '\u00a0')));
      while (prints.children.length > 8) prints.lastChild.remove();
    };
    img.src = thumbSrc(p.id, p.thumb);
  });
  const tick = async () => {
    if (left) return;
    const s = await api('/api/scan').catch(() => null);
    if (left) return;
    if (!s) return setTimeout(tick, 1500);
    if (wait && await window.enoughToSee(s)) ready();
    if (s.state === 'finding') label.textContent = `Finding photos… ${s.found.toLocaleString()} so far`;
    else if (s.state === 'reading') label.textContent = `Reading ${s.done.toLocaleString()} of ${s.found.toLocaleString()}${s.new < s.done ? ` (${s.new.toLocaleString()} new)` : ''}${s.paused ? ' · paused' : s.eta_seconds != null ? ' · ' + fmtEta(s.eta_seconds) : ''}`;
    else if (s.state === 'grouping') label.textContent = 'Grouping photos into events…';
    pause.textContent = s.paused ? 'Resume' : 'Pause';
    pause.hidden = s.state !== 'reading' && s.state !== 'finding';
    bar.style.width = s.found ? `${Math.round((s.done / s.found) * 100)}%` : '3%';
    lay(s.recent);
    if (['done', 'cancelled', 'error'].includes(s.state)) {
      const st = await scanEnded(s);
      if (st.library) { resetFilters(); return showLibrary(); }
      return showPicker();
    }
    setTimeout(tick, 1000);
  };
  count();
  tick();
}

function inventoryPanel() {
  const p = h('input', { type: 'text', style: { flex: 1, minWidth: '300px' }, placeholder: 'The full path to inventory.csv' });
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  const go = h('button', { onclick: async () => {
    if (!organizeOn()) return toast('Open your photo library first.');
    const r = await busy(go, 'Reading…', () => guard(() => api('/api/inventory', { path: p.value })));
    if (r) out.textContent = `Read ${plural(r.rows, 'file')} from the list: ${r.matched.toLocaleString()} matched photos here, ${r.not_in_catalog.toLocaleString()} aren't in this library, ${r.size_mismatch} changed since the list was made.`;
  } }, 'Import');
  enterPresses(go, p);
  return h('div', { class: 'panel' },
    h('p', { class: 'muted' }, 'Most families never need this. If you once listed this drive\'s files with a survey tool, give its inventory.csv file here, and copies on other drives can be matched exactly.'),
    h('div', { class: 'row' }, p, go), out);
}

// ---------------------------------------------------------------- Activity: tasks, live usage, limits, time left
function fmtEta(s) {
  if (s == null) return '';
  if (s < 60) return 'less than a minute left';
  const m = Math.round(s / 60);
  if (m < 60) return `about ${m} min left`;
  const hr = Math.floor(m / 60), mm = m % 60;
  return mm ? `about ${hr} h ${mm} min left` : `about ${hr} h left`;
}
function fmtHours(sec) {
  const m = Math.round(sec / 60);
  return m < 60 ? `${m} min` : `${Math.floor(m / 60)} h ${String(m % 60).padStart(2, '0')} min`;
}
const JOB_STATE = { paused: 'Paused', waiting: 'Waiting for another task to finish', stopping: 'Stopping…', stopped: 'Stopped', done: 'Done', failed: 'Stopped with a problem' };
// how a task stands, in words; one that waits says for which other task
const jobState = (j) => (j.state === 'waiting' && j.waiting_for && j.waiting_for !== 'another task' ? `Waiting for: ${j.waiting_for}` : JOB_STATE[j.state]);
function jobCounts(j) {
  if (!j.total) return '';
  if (j.unit === 'seconds') return `${fmtHours(j.done)} of ${fmtHours(j.total)} of video`;
  if (j.unit === 'bytes') return `${fmtBytes(j.done)} of ${fmtBytes(j.total)}`;
  return `${Math.round(j.done).toLocaleString()} of ${Math.round(j.total).toLocaleString()} ${j.unit === 'items' ? '' : j.unit}`.trim();
}
// the ⓘ beside a task that starts by itself: what it is for, and that the photos stay as they are
const JOB_TIPS = {
  tiles: 'The small pictures you scroll through. Each is made once, so your photos show up quickly.',
  posters: 'A thumbnail is the small still picture you see for a video before you play it. Your videos don\'t change.',
  documents: 'A thumbnail is the small picture of the first page you see on the Documents tab. Your documents don\'t change, and nothing is uploaded.',
  looks: 'Looks for photos that are nearly the same. They show up in Manage › Clean up › Duplicates.',
  sharpness: 'They show up in Manage › Clean up › Blurry.',
  screenshots: 'Looks for pictures of a phone or computer screen. They show up in Manage › Clean up › Screenshots.',
  tones: 'Looks for pictures that are almost one color, such as a black frame. They show up in Manage › Clean up › Thumbnails.',
  bestshot: 'Works out which of several photos that look alike came out best.',
  faces: 'So you can put names to them. It happens on this computer.',
  filedates: 'Finds photos that are in the wrong year. You see the new dates before anything changes, in Manage › Clean up › Dates.',
  phonesums: 'Your phone has photos that are on your drive already. This looks at the ones it would send next, so it can skip them.',
  pets: 'Looks for dogs and cats, so you can name them. It happens on this computer.',
  transcribe: 'Writes down what was said, so you can search for it. It happens on this computer.',
};
function jobRow(j, after, noted) {  // noted: the page says already that memory is short
  const pct = j.total ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0;
  const live = ['working', 'paused', 'waiting'].includes(j.state);
  const act = (what) => async (e) => { await busy(e.currentTarget, '…', () => guard(() => api(`/api/jobs/${j.key}/${what}`, {}))); after && after(); };
  return h('div', { class: 'job' + (j.state === 'paused' ? ' paused' : '') },
    h('div', { class: 'job-top' }, h('b', {}, j.label, JOB_TIPS[j.key] ? ' ' : null, JOB_TIPS[j.key] ? infoTip(JOB_TIPS[j.key]) : null),
      h('span', { class: 'small muted' }, [jobState(j), jobCounts(j), j.state === 'working' ? fmtEta(j.eta_seconds) : ''].filter(Boolean).join(' · '))),
    j.total ? h('div', { class: 'bar' }, h('i', { style: { width: pct + '%' } })) : null,
    j.memory_note && live && !noted ? h('div', { class: 'small warn memory-note' }, j.memory_note) : null,
    j.note && live ? h('div', { class: 'small' }, j.note) : null,
    (j.detail || j.current) && j.detail !== j.memory_note ? h('div', { class: 'small muted', style: { wordBreak: 'break-all' } }, j.detail || j.current) : null,
    j.message && !live && j.message !== j.detail ? h('div', { class: 'small muted' }, j.message) : null,
    j.state === 'failed' ? copyDetailsButton(j.error_id || null) : null,
    live ? h('div', { class: 'row' },
      j.can_pause ? (j.state === 'paused' ? h('button', { onclick: act('resume') }, 'Resume') : h('button', { onclick: act('pause') }, 'Pause')) : null,
      h('button', { onclick: act('stop'), title: 'Stop now. What is finished is kept; starting again carries on from here.' }, 'Stop')) : null);
}
// presets for the two limits: processor % and memory % of this computer
const SPEED_PRESETS = [
  ['quiet', 'Quiet', 25, 25, 'Quiet fans. Tasks take longer.'],
  ['balanced', 'Balanced', 50, 40, 'Half speed. Other programs stay quick.'],
  ['fast', 'Fast', 100, 100, 'Full speed. The usual setting.'],
];
const gbText = (b) => `${(b / 1024 ** 3).toFixed(1)} GB`;
const USAGE_SPAN = 120, USAGE_GAP = 10;  // seconds: how far back the graph goes; readings further apart than the gap aren't joined
// the last two minutes, always drawn from 0 to 100% of this computer; a limit is a dashed line. ago: how old each value is, in seconds
function usageGraph(canvas, values, ago, limit) {
  const dpr = window.devicePixelRatio || 1, w = canvas.clientWidth || 200, hgt = canvas.clientHeight || 90;
  if (canvas.width !== Math.round(w * dpr) || canvas.height !== Math.round(hgt * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(hgt * dpr); }
  const g = canvas.getContext('2d');
  if (!g) return;
  const css = getComputedStyle(canvas), left = 34, right = w - 1, top = 7, bottom = hgt - 22;
  const muted = css.getPropertyValue('--muted') || '#888', accent = css.getPropertyValue('--accent') || '#2f6f5e';
  const y = (v) => bottom - (Math.max(0, Math.min(100, v)) / 100) * (bottom - top);
  const x = (s) => right - (s / USAGE_SPAN) * (right - left);
  g.setTransform(dpr, 0, 0, dpr, 0, 0);
  g.clearRect(0, 0, w, hgt);
  g.font = `11px ${css.fontFamily}`; g.textAlign = 'right'; g.textBaseline = 'middle'; g.lineWidth = 1;
  for (const v of [0, 50, 100]) {
    g.fillStyle = muted; g.fillText(`${v}%`, left - 5, y(v));
    g.strokeStyle = css.getPropertyValue('--line') || '#ddd'; g.beginPath(); g.moveTo(left, y(v)); g.lineTo(right, y(v)); g.stroke();
  }
  for (const [s, label, align] of [[USAGE_SPAN, '2 min ago', 'left'], [USAGE_SPAN / 2, '1 min ago', 'center'], [0, 'now', 'right']]) {
    g.beginPath(); g.moveTo(x(s), bottom); g.lineTo(x(s), bottom + 4); g.stroke();
    g.textAlign = align; g.fillText(label, x(s), bottom + 13);
  }
  if (limit < 100) {
    g.strokeStyle = muted; g.setLineDash([4, 3]);
    g.beginPath(); g.moveTo(left, y(limit)); g.lineTo(right, y(limit)); g.stroke(); g.setLineDash([]);
  }
  const runs = [];  // the window was closed for a while: nothing was read then, so the line stops and starts again
  let last = null;
  values.forEach((v, i) => {
    if (v == null || ago[i] > USAGE_SPAN) return;
    if (last == null || last - ago[i] > USAGE_GAP) runs.push([]);
    runs[runs.length - 1].push([x(ago[i]), y(v)]);
    last = ago[i];
  });
  for (const pts of runs) {
    if (pts.length < 2) continue;
    g.beginPath();
    pts.forEach(([px, py], i) => (i ? g.lineTo(px, py) : g.moveTo(px, py)));
    g.strokeStyle = accent; g.lineWidth = 1.5; g.stroke();
    g.lineTo(pts[pts.length - 1][0], bottom); g.lineTo(pts[0][0], bottom); g.closePath();
    g.globalAlpha = 0.15; g.fillStyle = accent; g.fill(); g.globalAlpha = 1;
  }
}
function usageMeter(name) {
  const now = h('b', { class: 'meter-now' }, '…');
  const canvas = h('canvas', { class: 'usage-graph', 'aria-hidden': 'true' });
  const el = h('div', { class: 'meter', role: 'group', 'aria-label': name },
    h('div', { class: 'meter-head' }, h('span', {}, name), now), canvas);
  // hist: recent readings (% of this computer that Hand-Down Drive uses), ago: how old each is; limit: % allowed (100: none)
  el.update = (hist, ago, limit, text) => {
    now.textContent = text;
    el.setAttribute('aria-label', `${name}: ${text}${limit < 100 ? `, limit ${limit}%` : ''}`);
    usageGraph(canvas, hist, ago, limit);
  };
  return el;
}
function limitSlider(label, value, fmt, url, done) {
  const out = h('span', { class: 'small limit-value' }, fmt(value));
  const range = h('input', { type: 'range', min: 10, max: 100, step: 5, value, 'aria-label': `${label} limit for Hand-Down Drive` });
  range.addEventListener('input', () => { out.textContent = fmt(Number(range.value)); });
  range.addEventListener('change', () => api(url, { limit: Number(range.value) }).then((r) => done(r.limit)));
  const el = h('div', { class: 'limit' }, h('div', {}, label), h('div', { class: 'row' }, range, out));
  el.set = (v) => { if (document.activeElement !== range) { range.value = v; out.textContent = fmt(v); } };
  return el;
}
function buildActivity(box) {
  const ui = { status: h('div', { class: 'activity-status' }), cpu: usageMeter('Processor'), mem: usageMeter('Memory'),
    presets: h('div', { class: 'presets', role: 'radiogroup', 'aria-label': 'How hard Hand-Down Drive may work' }),
    presetNote: h('div', { class: 'small muted' }), tasks: h('div', { class: 'tasks' }), st: null };
  const apply = async (cpu, mem) => {
    await Promise.all([api('/api/jobs/limit', { limit: cpu }), api('/api/jobs/mem-limit', { limit: mem })]);
    jobsPanel(box);
  };
  ui.presetButtons = SPEED_PRESETS.map(([key, name, cpu, mem, note]) => {
    const b = h('button', { class: 'preset', role: 'radio', 'data-preset': key, title: note, onclick: () => apply(cpu, mem) }, name);
    b.note = note;
    return b;
  });
  add(ui.presets, ui.presetButtons);
  const pctText = (v) => `${v}%`;
  ui.cpuSlider = limitSlider('Processor', 100, pctText, '/api/jobs/limit', () => jobsPanel(box));
  ui.memSlider = limitSlider('Memory', 100, (v) => (ui.st && ui.st.memory.total ? `${v}% (${gbText(ui.st.memory.total * v / 100)})` : `${v}%`),
    '/api/jobs/mem-limit', () => jobsPanel(box));
  ui.custom = h('details', { class: 'fine-tune' }, h('summary', {}, 'Set your own limits'), ui.cpuSlider, ui.memSlider);
  ui.allBtn = h('div', { class: 'row', style: { margin: '6px 0' } });
  put(box,
    ui.status,
    h('div', { class: 'meters' }, ui.cpu, ui.mem),
    h('h3', {}, 'How hard may Hand-Down Drive work?'), ui.presets, ui.presetNote, ui.custom,
    h('h3', {}, 'Tasks'), ui.allBtn, ui.tasks);
  box._ui = ui;
  return ui;
}
// Asks what is running and draws it, again and again while it's on the page. It opens with the last answer the bottom bar got,
// so every task is there at once. An answer that is late or doesn't come leaves what is there and is asked for again.
const JOBS_LATE = 4000, JOBS_GIVE_UP = 15000;
async function jobsPanel(box) {
  box = box || h('div', { class: 'panel jobs' });
  if (box._asking) { box._again = true; return box; }  // one request at a time; what changed meanwhile is asked for right after
  clearTimeout(box._t);
  box._asking = true;
  if (!box._ui) {
    if (WORK.last) drawJobs(box, jobsBefore());
    else put(box, h('p', { class: 'jobs-loading' }, 'Checking what\'s running…'));
  }
  box._late = box._late || h('p', { class: 'small muted jobs-late', role: 'status' }, 'Hand-Down Drive is busy. Still trying…');
  box._late.textContent = box._ui ? 'Hand-Down Drive is busy. This is how it was a moment ago. Still trying…' : 'Hand-Down Drive is busy. Still trying…';
  const late = setTimeout(() => box.prepend(box._late), JOBS_LATE);
  const st = await api('/api/jobs', undefined, JOBS_GIVE_UP).catch(() => null);
  clearTimeout(late);
  box._asking = false;
  if (st) box._late.remove(); else box.prepend(box._late);
  box._t = setTimeout(() => { if (box.isConnected) jobsPanel(box); }, box._again ? 0 : 2000);
  box._again = false;
  if (st) { jobsKeep(st); drawJobs(box, st); }
  return box;
}
function jobsKeep(st) { WORK.last = st; WORK.lastAt = Date.now(); }
// the last answer, with its graph moved back by how old it is by now
function jobsBefore() {
  const old = (Date.now() - WORK.lastAt) / 1000, st = WORK.last;
  return st.history ? { ...st, history: { ...st.history, ago: st.history.ago.map((s) => s + old) } } : st;
}
function drawJobs(box, st) {
  const ui = box._ui || buildActivity(box);
  ui.st = st;
  const refresh = () => jobsPanel(box);
  const live = st.jobs.filter((j) => ['working', 'paused', 'waiting', 'stopping'].includes(j.state));
  const mem = st.memory || {};
  // only said when something is going slower than it could; the tasks below say the rest
  ui.status.hidden = !st.slowdown;
  ui.status.className = 'activity-status warn';
  ui.status.textContent = st.slowdown || '';
  // another copy of the app saving to the same catalog (often one left behind by an update)
  const copies = st.other_copies || [];
  if (!box._copies) { box._copies = h('div'); box.prepend(box._copies); }
  put(box._copies, copies.length ? h('div', { class: 'other-copies warn-box' },
    h('b', {}, copies.length === 1 ? 'Another copy of Hand-Down Drive is running' : `${copies.length} other copies of Hand-Down Drive are running`),
    h('div', { class: 'small' }, 'One was probably left open after an update. Two copies get in each other\'s way, and your changes may not save.'),
    h('button', { class: 'primary', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Closing…', () => guard(() => api('/api/other-copies/close', {})));
      if (r) { toast(r.other_copies.length ? 'Some copies could not be closed. Restart the computer to be sure.' : 'Closed the other copy.'); refresh(); }
    } }, copies.length === 1 ? 'Close the other copy' : 'Close the other copies')) : null);
  // live usage against the limits
  const hist = st.history || { ago: [], cpu: [], memory: [] }, ago = hist.ago.concat(0);
  ui.cpu.update(hist.cpu.concat(st.cpu_pct), ago, st.limit, st.cpu_pct == null ? '…' : `${Math.round(st.cpu_pct)}%`);
  if (mem.total) ui.mem.update(hist.memory.concat(mem.app_pct), ago, mem.limit, `${gbText(mem.app_bytes)} of ${gbText(mem.total)}`);
  ui.mem.hidden = !mem.total || !mem.app_bytes;  // not known: no meter, rather than "0.0 GB"
  // presets and sliders
  const preset = SPEED_PRESETS.find(([, , c, m]) => c === st.limit && m === mem.limit);
  ui.presetButtons.forEach((b) => { const on = !!preset && b.dataset.preset === preset[0]; b.classList.toggle('on', on); b.setAttribute('aria-checked', String(on)); });
  ui.presetNote.textContent = preset ? preset[4] : '';  // own limits: "Set your own limits" shows them, when it's opened
  ui.cpuSlider.set(st.limit);
  if (mem.total) ui.memSlider.set(mem.limit);
  ui.memSlider.hidden = !mem.total;
  // the tasks
  const anyRunning = live.some((j) => j.state === 'working' || j.state === 'waiting');
  put(ui.allBtn, live.length > 1 ? (anyRunning ? h('button', { onclick: async () => { await api('/api/jobs/pause-all', {}); refresh(); } }, 'Pause everything')
    : h('button', { onclick: async () => { await api('/api/jobs/resume-all', {}); refresh(); } }, 'Resume everything')) : null);
  const finished = st.jobs.filter((j) => !live.includes(j));
  if (ui.doneList && ui.doneList.isConnected) ui.doneOpen = ui.doneList.open;
  ui.doneList = finished.length ? h('details', { class: 'done-tasks', open: !!ui.doneOpen },
    h('summary', { class: 'small muted' }, `Finished since Hand-Down Drive opened (${finished.length})`),
    finished.map((j) => h('div', { class: 'small done-task' }, h('span', {}, j.label),
      h('span', { class: 'muted' }, [JOB_STATE[j.state], jobCounts(j)].filter(Boolean).join(' · '))))) : null;
  // someone is reading an ⓘ: leave the list alone, or its bubble would close every two seconds
  if (!ui.tasks.querySelector('.info-tip:hover, .info-tip.show, .info-tip:focus-visible')) put(ui.tasks, live.length ? live.map((j) => jobRow(j, refresh, true)) : h('div', { class: 'muted small' }, 'Nothing is running right now.'),
    ui.doneList);
}

// keeps the bottom bar up to date with the running jobs
let jobsTimer = null;
async function watchJobs() {
  clearTimeout(jobsTimer);
  if (!$('header.top')) return;  // no library open
  const st = await api('/api/jobs').catch(() => null);
  if (!st) { WORK.saved = null; savedLine(savesOn() || WORK.jobs.length > 0); jobsTimer = setTimeout(watchJobs, 5000); return; }  // no answer: keep what's shown, ask again
  WORK.saved = st.saved;
  WORK.stops = st.stops;
  jobsKeep(st);
  const live = st.jobs.filter((j) => ['working', 'paused', 'waiting', 'stopping'].includes(j.state) && (j.total || j.note || j.state === 'paused'));  // one that was paused before a restart hasn't counted yet
  if (live.length) {
    // an import from a phone comes first: someone is holding that phone. Then a check of a second copy, which somebody started by hand
    const main = live.find((j) => PHONE_JOBS.includes(j.key)) || live.find((j) => j.key === 'secondcheck' && j.state === 'working') || live.find((j) => j.key === 'compare' && j.state === 'working') || live.find((j) => j.state === 'working') || live[0];
    // then what is getting somewhere; a task that waits for another comes last
    const order = (j) => (j === main ? 0 : j.state === 'working' ? 1 : j.state === 'waiting' ? 3 : 2);
    WORK.jobs = [...live].sort((a, b) => order(a) - order(b)).map((j) => ({ key: j.key, label: j.label, done: j.done, total: j.total, eta_seconds: j.state === 'working' ? j.eta_seconds : null,
      state: j.state, phone: PHONE_JOBS.includes(j.key), note: j.note, waiting_for: j.waiting_for }));
  } else WORK.jobs = [];
  if (typeof window.phonesWatch === 'function') window.phonesWatch(live);
  if (typeof window.secondCheckWatch === 'function') window.secondCheckWatch(st.jobs);
  renderWorkbar();
  jobsTimer = setTimeout(watchJobs, live.length || st.saved === false ? 1500 : 5000);
}
function openJobs() {
  const box = h('div', { class: 'jobs' });
  modal('Activity', box, (close) => [h('button', { onclick: close }, 'Close'), h('button', { onclick: () => { close(); closeViewerQuiet(); openTool('longtasks'); } }, 'See all tasks')]);
  jobsPanel(box);
}

// ---------------------------------------------------------------- speech to text for videos
async function transcribePanel(box) {
  box = box || h('div', { class: 'panel' });
  const st = await api('/api/transcribe').catch(() => null);
  if (!st) return box;
  const s = st.summary, setup = st.setup, job = st.job;
  const again = () => transcribePanel(box);
  const live = job && ['working', 'paused', 'waiting', 'stopping'].includes(job.state);
  const intro = h('p', { class: 'muted' }, 'Writes down what was said in your videos. Then you can search for "happy birthday" and go to that moment. ', infoTip('Nothing is uploaded. Old tapes can take many hours. You can stop, and what is finished is kept.'));
  const facts = h('div', { class: 'small', style: { margin: '6px 0' } },
    `${s.done.toLocaleString()} of ${plural(s.videos, 'video')} done`,
    s.partial ? `, ${s.partial} part way` : '', s.hours_done ? ` · ${s.hours_done} hours of video so far` : '',
    s.failed ? ` · ${s.failed} had no sound` : '');
  let action = null;
  if (!setup.supported) action = h('div', { class: 'muted small' }, 'This copy of the app came without speech to text. Get the app again at handdowndrive.com.');
  else if (!setup.installed) {
    action = setup.state === 'downloading'
      ? h('div', {}, h('div', { class: 'small' }, `Downloading ${setup.step}… ${Math.round(setup.progress * 100)}%`), h('div', { class: 'bar' }, h('i', { style: { width: Math.round(setup.progress * 100) + '%' } })))
      : h('div', {}, setup.error ? h('div', { class: 'bad small' }, setup.error) : null,
        h('button', { class: 'primary', onclick: async (e) => { if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/transcribe/setup', {})))) again(); } },
          `Set up speech to text (${setup.download_mb} MB download, once)`),
        setup.for_drive ? h('p', { class: 'small muted' }, 'It is saved on this drive, so every computer you plug the drive into can use it.') : null);
  } else if (!live) {
    const label = s.done || s.partial || s.script_done ? 'Continue' : 'Start';
    action = h('div', {},
      s.script_found && s.script_done && !s.done ? h('p', { class: 'small muted' }, `The older speech-to-text window already finished ${plural(s.script_done, 'tape')}. Close it if it's still open, then press ${label}, and those tapes are added here without doing them again.`) : null,
      job && job.message ? h('div', { class: job.state === 'failed' ? 'bad small' : 'small muted' }, job.message) : null,
      h('button', { class: 'primary', onclick: async (e) => {
        const r = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/transcribe/start', {})));
        if (r) { if (r.imported) toast(`Brought in ${plural(r.imported, 'finished tape')} from the older speech-to-text window.`); again(); watchJobs(); }
      } }, s.done >= s.videos && s.videos ? 'Check new videos' : label));
  } else action = jobRow(job, again);
  put(box, intro, facts, action);
  clearTimeout(box._t);
  if (live || setup.state === 'downloading') box._t = setTimeout(() => { if (box.isConnected) transcribePanel(box); }, 2000);
  return box;
}

function fmtClock(ms) {
  const s = Math.floor(ms / 1000), hr = Math.floor(s / 3600), m = Math.floor((s % 3600) / 60), sec = s % 60;
  return (hr ? hr + ':' + String(m).padStart(2, '0') : m) + ':' + String(sec).padStart(2, '0');
}
const phraseRx = (p) => new RegExp('(?<![\\p{L}\\p{N}])' + p.trim().replace(/[‘’ʼ]/g, "'").replace(/[.*+?^${}()|[\]\\/-]/g, (c) => (c === '-' ? c : '\\' + c)).replace(/\s+/g, '\\s+') + '(?![\\p{L}\\p{N}])', 'iu');
async function transcriptBox(it, video) {
  const box = h('div', { class: 'transcript' });
  const r = await api(`/api/transcript/${it.id}`).catch(() => null);
  if (!r || (!r.segments.length && !r.progress)) return null;
  const asked = ((S.view === 'videos' && typeof VID !== 'undefined' ? VID.q : S.q) || '').toLowerCase();
  const exact = []; // "quoted phrases" light up only where exactly that was said, like the search itself
  const words = asked.replace(/["“”„‟]([^"“”„‟]*)["“”„‟]/g, (_, p) => { if (p.trim()) exact.push(phraseRx(p)); return ' '; }).split(/\s+/).filter((w) => w.length > 2);
  const seek = viewerSeek && viewerSeek.id === it.id ? viewerSeek.ms : null;
  viewerSeek = null;
  const filter = h('input', { type: 'search', placeholder: 'Find in what was said', 'aria-label': 'Find in what was said' });
  const list = h('div', { class: 'tlines' });
  const lines = r.segments.map((s) => {
    const hit = words.some((w) => s.text.toLowerCase().includes(w)) || exact.some((rx) => rx.test(s.text.replace(/[‘’ʼ]/g, "'")));
    const el = h('button', { class: 'tline' + (hit ? ' hit' : ''), onclick: () => { if (video) { video.goTo(s.start_ms / 1000); video.play().catch(() => {}); } } },
      h('span', { class: 'tt' }, fmtClock(s.start_ms)), ' ', s.text);
    el._s = s;
    return el;
  });
  const show = () => {
    const q = filter.value.trim().toLowerCase();
    put(list, q ? lines.filter((l) => l._s.text.toLowerCase().includes(q)) : lines);
  };
  filter.addEventListener('input', show);
  show();
  const p = r.progress;
  put(box, h('div', { class: 'small muted' }, 'What was said',
    p && p.state !== 'done' && p.duration_ms ? ` (first ${fmtHours(p.done_ms / 1000)} of ${fmtHours(p.duration_ms / 1000)} so far)` : '',
    p && p.state === 'failed' ? ' (this video has no sound)' : ''),
  r.segments.length > 8 ? filter : null, list);
  if (video) {
    // follow along: mark the line being spoken
    let last = null;
    video.addEventListener('timeupdate', () => {
      const t = video.placeNow() * 1000;
      const cur = lines.find((l) => l._s.start_ms <= t && t < l._s.end_ms + 500);
      if (cur !== last) { if (last) last.classList.remove('now'); if (cur) { cur.classList.add('now'); if (!filter.value) cur.scrollIntoView({ block: 'nearest' }); } last = cur; }
    });
    const first = lines.find((l) => l.classList.contains('hit'));
    const at = seek != null ? seek : first ? first._s.start_ms : null;
    if (at != null) video.goTo(at / 1000);
  }
  return box;
}

// ---------------------------------------------------------------- library shell
// Photos, Videos and Documents (once there is one: documents.js) for looking; everything else lives under Manage.
const TABS = [['photos', 'Photos'], ['videos', 'Videos'], ['documents', 'Documents'], ['manage', 'Manage']];
const shownTabs = () => TABS.filter(([k]) => k !== 'videos' || typeof window.viewVideos === 'function');
// Events, People and Review were tabs before 2.1: they still have their own address, but open from Manage
const UNDER_MANAGE = { events: 'Events', people: 'Family and friends', review: 'AI suggestions', archive: 'Archive', vault: 'Hidden photos' };
const tabOf = (view) => (UNDER_MANAGE[view] ? 'manage' : view === 'growing' ? 'photos' : view);  // Growing up (growing.js) opens from Photos
// Older addresses (bookmarks, Back) for tabs that now live elsewhere
const OLD_TABS = { dupes: ['manage', 'dupes'], blurry: ['manage', 'blurry'], library: ['manage', 'library'], places: ['people', 'places'] };

// ---------------------------------------------------------------- look and feel (kept on this computer)
const PREF = {
  get(k, d) { try { const v = localStorage.getItem('fp.' + k); return v == null ? d : JSON.parse(v); } catch (e) { return d; } },
  set(k, v) { try { localStorage.setItem('fp.' + k, JSON.stringify(v)); } catch (e) { /* private mode */ } },
};
// The look: a three-way switch in the top bar, light on the left, Match this computer in the middle, dark on the right
const THEMES = [['light', 'Light'], ['auto', 'Match this computer'], ['dark', 'Dark']];
function themeSwitch() {
  return h('div', { id: 'theme-switch', class: 'theme-switch', role: 'radiogroup', 'aria-label': 'Light or dark look' },
    THEMES.map(([k, label]) => h('button', { 'data-theme': k, role: 'radio', title: label, 'aria-label': label, onclick: () => setTheme(k) }, icon(k))));
}
function applyTheme(t = PREF.get('theme', 'auto')) {
  document.documentElement.dataset.theme = t;
  document.querySelectorAll('#theme-switch button').forEach((b) => {
    const on = b.dataset.theme === t;
    b.classList.toggle('on', on);
    b.setAttribute('aria-checked', on ? 'true' : 'false');
  });
}
function setTheme(t) { PREF.set('theme', t); applyTheme(t); }
// key T steps through them
function cycleTheme() {
  const cur = PREF.get('theme', 'auto');
  const next = THEMES[(THEMES.findIndex((x) => x[0] === cur) + 1) % THEMES.length][0];
  setTheme(next);
  toast(`Look: ${THEMES.find((x) => x[0] === next)[1]}`);
}
applyTheme();

async function refreshLib() {
  const st = await api('/api/status');
  if (st.library) S.lib = st.library;
  S.damaged = st.damaged;
  S.posters = st.video_previews;
  markDocumentsTab();
}

// What an empty search box says: what it searches, then one thing to try at a time, each rolling up to make room for the
// next. Never all of them in a row, and no buttons under the box (the family asked for this).
const SEARCH_HINTS = {
  photos: ['Search your family photos', 'Alex baseball', 'Theo\'s birthday', 'bonfire in Maine', 'Sam when she was 10', '1990s Christmas'],
  videos: ['Search videos and what was said', 'happy birthday', 'Alex 1996', 'tape 12'],
  documents: ['Search documents by name or folder', 'recipe', 'letter from Grandma Jo', '1994'],
};
const HINT_MS = 4000, ROLL = { duration: 400, easing: 'ease-in-out' };
const calm = () => window.matchMedia('(prefers-reduced-motion: reduce)').matches;
// Goes right after its box, whose placeholder is a space: the words are on top of it, for the eye only (the box has a label).
function searchHint(hints) {
  const el = h('span', { class: 'try-hint', 'aria-hidden': 'true' });
  let list = null, at = 0;
  const line = () => h('span', {}, at ? `Try: ${list[at]}` : list[0]);
  el.say = (next) => { if (next !== list) { list = next; at = 0; put(el, line()); } };
  el.more = (ideas) => { list = [list[0], ...ideas]; };
  el.idea = () => (at ? list[at] : '');
  el.roll = () => {
    if (list.length < 2) return;
    const old = el.lastChild;
    at = (at + 1) % list.length;
    const now = line();
    put(el, old, now);
    if (calm()) { old.remove(); return; }
    now.animate([{ transform: 'translateY(100%)', opacity: 0 }, { transform: 'none', opacity: 1 }], ROLL);
    old.animate([{ transform: 'none', opacity: 1 }, { transform: 'translateY(-100%)', opacity: 0 }], ROLL).onfinish = () => old.remove();
  };
  el.say(hints);
  return el;
}
const hintTimer = setInterval(() => {
  if (!document.hidden) document.querySelectorAll('input:placeholder-shown ~ .try-hint').forEach((el) => el.roll());
}, HINT_MS);
const searchTip = () => infoTip('Type names, places, years or things, in any order. To find words exactly as you type them, put them in "double quotes", like "lake house" 1994. To narrow a search down, use Filters.', 'How search works.');
// One rule for searches and filters, the same on Photos and Videos: new words start a fresh search, so filters
// picked before them come off; filters picked afterwards narrow it. `takenOff` remembers what came off for "Put it back".
// Typing makes a search every few letters, so what the first one took off is kept while the typing goes on.
const TYPING_MS = 5000;
function takenOff(before, filters, saved) {
  if (filters.length) return { labels: filters.map(([label]) => label), saved, at: Date.now() };
  return before && Date.now() - before.at < TYPING_MS ? { ...before, at: Date.now() } : null;
}
function takenOffNote(t, putBack) {
  const one = t.labels.length === 1;
  return h('div', { class: 'taken-off small' }, `${one ? 'Filter' : 'Filters'} taken off: ${t.labels.join(', ')}. `,
    h('button', { class: 'link', onclick: putBack }, one ? 'Put it back' : 'Put them back'));
}
function setWords(text, fresh = false) {
  const q = text.trim();
  if (q === S.q && !fresh) return;
  const off = takenOff(S.takenOff, activeFilters(), S.f);
  resetFilterOnly();
  S.takenOff = off;
  S.selected.clear();  // photos ticked in the old results aren't on the page any more
  S.q = q;
}
// Typing in any search box: results show as you type, in the Photos tab
function runSearch(text) {
  if (S.view === 'videos' && typeof videoSearch === 'function') return videoSearch(text);
  if (S.view === 'documents') return documentSearch(text);
  setWords(text, S.view !== 'photos');
  if (S.view !== 'photos') S.view = 'photos';
  const top = $('header.top input[type=search]');
  const fromHero = document.activeElement && document.activeElement.classList.contains('hero-input');
  if (top && top.value.trim() !== S.q) top.value = text;
  renderView();
  if (fromHero && top && S.q) { top.focus(); top.setSelectionRange(top.value.length, top.value.length); }
}
// Which drive is open, under the library's name: "Seagate (H:)", or "Drive H:" for a drive without a name of its own
// or with the library's. Pressed, it says what that drive is, how much room is left and how to open another one.
const isLetter = (d) => /^[A-Z]:$/i.test(d.letter || '');
function driveName(d) {
  const label = (d.label || '').trim();
  if (!isLetter(d)) return [label || d.letter, ''];
  return label && label.toLowerCase() !== ((S.lib && S.lib.name) || '').trim().toLowerCase() ? [label, `(${d.letter})`] : ['Drive', d.letter];
}
function driveChip() {
  const d = S.drive;
  if (!d || !(d.letter || d.label)) return null;
  const [name, letter] = driveName(d);
  const b = h('button', { class: 'drive-chip', title: `Your photos are on ${name} ${letter}`.trim(), 'aria-haspopup': 'menu', 'aria-expanded': 'false', onclick: () => driveMenu(b) },
    icon('drive'), h('span', { class: 'drive-label' }, name), letter ? h('span', { class: 'drive-letter' }, `\u00a0${letter}`) : null, h('span', { class: 'drive-more', 'aria-hidden': 'true' }, icon('down')));
  return b;
}
function driveMenu(btn) {
  const d = S.drive;
  const room = h('div', { class: 'drive-room' });
  const show = ({ total, free }) => put(room, total ? [h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round((total - free) / total * 100)}%` } })),
    h('div', { class: 'small muted' }, `${fmtBytes(free)} free of ${fmtBytes(total)}`)] : null);
  show(d);
  api('/api/drive-room').then(show).catch(() => {});  // an import may have filled it since it was opened
  popMenu(btn, [
    h('div', { class: 'drive-card' }, h('div', { class: 'drive-card-name' }, icon('drive'), h('b', {}, driveName(d).join(' ').trim())),
      h('div', { class: 'small' }, d.label === 'Home folder' ? 'Your photos are in this folder on your computer.' : 'Your photos are on this drive. Keep it plugged in while you use the app.'), room),
    ['Switch drive', switchDrive]]);
}
async function switchDrive() { await api('/api/close', {}); showPicker(); }
function showLibrary() {
  const search = h('input', { type: 'search', placeholder: ' ', value: S.q, 'aria-label': 'Search photos' });
  search.addEventListener('input', debounce(() => runSearch(search.value), 350));
  const reviewCount = S.lib.stats.review;
  const goHome = () => { S.q = ''; S.mode = 'search'; resetFilterOnly(); S.view = 'photos'; search.value = ''; renderView(); };
  put(app(),
    h('header', { class: 'top' },
      h('div', { class: 'top-left' }, h('button', { class: 'logo-btn', title: 'Search home', 'aria-label': 'Search home', onclick: goHome },
        h('img', { class: 'logo', src: '/favicon.svg', alt: '', width: 24, height: 24 })),
      h('div', { class: 'lib-id' },
        h('button', { class: 'title', title: 'Search home', onclick: goHome }, S.lib.name || 'Family Photos'),
        driveChip())),
      h('div', { class: 'search' }, search, searchHint(SEARCH_HINTS.photos), searchTip()),
      h('nav', { class: 'tabs', id: 'tabs' }, shownTabs().map(([k, label]) =>
        h('button', { class: (tabOf(S.view) === k ? 'on' : '') + (k === 'manage' && updateReady() ? ' shine' : ''), 'data-tab': k, onclick: () => openTab(k) },
          label, k === 'manage' ? h('span', { id: 'review-count', class: 'tab-badge', title: 'AI suggestions to check', hidden: !reviewCount }, reviewCount ? reviewCount.toLocaleString() : '') : null))),
      h('span', { class: 'spacer' }),
      h('div', { class: 'top-right' }, typeof window.freeBadge === 'function' ? window.freeBadge() : null,
      h('button', { class: 'phones-btn', 'data-phones': '1', title: 'Bring in photos, names and tags from a phone or another drive', 'aria-label': 'Import', onclick: () => window.openImport() }, icon('import'), 'Import'),
      themeSwitch())),
    h('div', { id: 'view' }));
  applyTheme();
  renderWorkbar();
  renderView();
  watchJobs();  // the bottom bar follows running jobs from the start, not only after a tab is pressed
  if (typeof window.askForKey === 'function') window.askForKey();
}

function openTab(k) {
  if (k === 'manage') S.tool = null;
  if (k === 'photos' && S.view === 'photos' && S.mode !== 'gallery') {
    // Photos again from the results: back to the search page
    S.q = ''; resetFilterOnly();
    const q = $('header.top input[type=search]');
    if (q) q.value = '';
  }
  S.view = k;
  renderView();
  watchJobs();
}

// Which page is showing. Another one opens at its top; the same one drawn again stays where it was scrolled to.
let shownPage = null;
const pageNow = () => [S.view, (S.view === 'manage' && S.tool) || (S.view === 'people' && S.sub) || ''].join('/');
function renderView() {
  const drawn = drawView();
  const page = pageNow();
  // After drawing, so Back still finds the old place of the page before. Back and Forward (routing) put their own place back.
  if (shownPage !== null && page !== shownPage && !routing) window.scrollTo(0, 0);
  shownPage = page;
  return drawn;
}
// the tabs are in the middle on the search page, and slide over to make room for the search box on every other one
function placeTabs(top, home) {
  const tabs = $('#tabs');
  const from = top.dataset.placed && top.classList.contains('home') !== home && !calm() ? tabs.getBoundingClientRect().left : null;
  top.classList.toggle('home', home);
  top.dataset.placed = '1';
  if (from !== null) tabs.animate([{ transform: `translateX(${from - tabs.getBoundingClientRect().left}px)` }, { transform: 'none' }], { duration: 350, easing: 'ease' });
}
function drawView() {
  document.querySelectorAll('#tabs button').forEach((b) => b.classList.toggle('on', b.dataset.tab === tabOf(S.view)));
  markDocumentsTab();
  const v = $('#view');
  if (!v) return;
  document.body.dataset.view = S.view;
  renderWorkbar();  // the import page shows an import's progress itself
  const box = $('header.top input[type=search]');
  const boxQ = S.view === 'videos' && typeof VID !== 'undefined' ? VID.q : S.view === 'documents' ? DOC.q : S.q;
  if (box && ['photos', 'videos', 'documents'].includes(S.view) && box.value.trim() !== boxQ) box.value = boxQ;
  const hint = $('header.top .try-hint');
  if (hint) hint.say(SEARCH_HINTS[S.view] || SEARCH_HINTS.photos);
  const top = $('header.top');
  if (top) placeTabs(top, S.view === 'photos' && onSearchHome());
  shownKey = null;
  if (S.view !== 'photos') { syncRoute(); shownKey = routeKey(location.hash); }
  const views = { photos: viewPhotos, events: viewEvents, people: viewPeople, review: viewReview, manage: viewManage, archive: viewArchive };
  if (typeof window.viewVideos === 'function') views.videos = (el) => window.viewVideos(el);
  views.documents = (el) => window.viewDocuments(el);
  if (typeof window.viewVault === 'function') views.vault = (el) => window.viewVault(el);
  if (typeof window.viewGrowing === 'function') views.growing = (el) => window.viewGrowing(el);
  if (!views[S.view]) S.view = 'photos';
  if (UNDER_MANAGE[S.view]) {
    // a page that opens from Manage: a way back above it
    const inner = h('div', { class: 'under-manage' });
    const guide = typeof manageGuide === 'function' ? manageGuide(S.view) : null;  // manage.js: step, what's left, next
    put(v, guide || h('div', { class: 'crumb' }, window.boxBack(S.view)), inner);
    return views[S.view](inner);
  }
  views[S.view](v);
}

// ---------------------------------------------------------------- photos view
// Two ways in: a search page (one big box, like a search engine) and the gallery (every photo by month).
const anyFilter = () => S.f.tag.length > 0 || Object.entries(S.f).some(([k, v]) => k !== 'tag' && v);
const onSearchHome = () => S.mode !== 'gallery' && !S.q && !anyFilter();
const sideOpen = () => PREF.get('side', false);
function setSide(open) {
  PREF.set('side', open);
  const l = $('.layout');
  if (l) l.classList.toggle('side-closed', !open);
  const b = $('#filters-btn');
  if (b) b.classList.toggle('on', open);
}
const SOMEBODY = { no: 'No one in it', yes: 'Someone in it', maybe: 'Maybe someone' };
// every filter that is on, as [label, take it off]
function activeFilters() {
  const list = [];
  const one = (k, label) => { if (S.f[k] != null) list.push([label, () => { S.f[k] = null; }]); };
  one('year', S.f.year ? yearsChip(S.f.year) : '');
  one('kind', { photo: 'Photos', video: 'Videos', document: 'Documents' }[S.f.kind] || S.f.kind);
  one('camera', `Camera: ${S.f.camera}`);
  one('priority', PRIORITY_LABEL[S.f.priority] || S.f.priority);
  for (const id of S.f.tag) list.push([S.tagNames[id] || 'Tag', () => { S.f.tag = S.f.tag.filter((x) => x !== id); }]);
  for (const [k, label] of [['uncertain', 'Approximate dates'], ['untagged', 'No tags yet'], ['gps', 'Has a map location'], ['dupes', 'Possible duplicates'], ['blurry', 'Blurry'], ['shots', 'Screenshots']]) {
    if (S.f[k]) list.push([label, () => { S.f[k] = false; }]);
  }
  one('event', 'One event');
  one('since', 'Just imported');
  one('folder', `Folder: ${S.f.folder}`);
  one('place', `Place: ${S.f.place}`);
  one('spot', window.spotName(S.f.spot));
  one('person', `Photos of ${S.f.person}`);
  one('label', `Label: ${S.f.label}`);
  one('somebody', SOMEBODY[S.f.somebody] || 'Who\'s in it');
  return list;
}
function activeFilterCount() {
  return S.f.tag.length + ['year', 'kind', 'camera', 'event', 'folder', 'since', 'priority', 'place', 'spot', 'person', 'label', 'somebody', 'uncertain', 'untagged', 'gps', 'dupes', 'blurry', 'shots'].filter((k) => S.f[k]).length;
}

function rememberSearch(q) {
  if (!q) return;
  const list = PREF.get('recent', []).filter((x) => x.toLowerCase() !== q.toLowerCase());
  PREF.set('recent', [q, ...list].slice(0, 8));
}

// nothing in the library yet (photos set aside or missing still count as having had some)
const emptyLibrary = () => { const s = (S.lib && S.lib.stats) || {}; return !(s.photos || s.videos || s.archived || s.missing); };

async function searchHome(v) {
  syncRoute(); shownKey = routeKey(location.hash);
  if (emptyLibrary() && typeof window.firstPhotos === 'function') {
    return put(v, h('main', { class: 'hero first' },
      h('h1', { class: 'hero-title' }, S.lib.name || 'Family Photos'),
      h('div', { class: 'hero-sub muted' }, 'Nothing here yet. Let\'s start with last month\'s photos.'),
      typeof window.homeNotes === 'function' ? window.homeNotes() : null,
      window.firstPhotos(),
      h('p', { class: 'first-wrong muted' }, 'Not the drive you meant? ',
        h('button', { class: 'link', onclick: async () => { await api('/api/close', {}); showPicker(); } }, 'Choose another drive'))));
  }
  const s = S.lib.stats || {};
  const box = h('input', { type: 'search', class: 'hero-input', placeholder: ' ', 'aria-label': 'Search photos', autocomplete: 'off' });
  box.addEventListener('input', debounce(() => { if (box.value.trim()) runSearch(box.value); }, 350));
  box.addEventListener('keydown', (e) => { if (e.key === 'Enter' && box.value.trim()) runSearch(box.value); });
  const go = (q) => { rememberSearch(q); runSearch(q); };
  const hint = searchHint(SEARCH_HINTS.photos.slice(0, 1));
  const strip = h('div', { class: 'hero-strip' });
  // the page drawn again keeps the photos that are on it
  const car = $('.car', v) || ((s.photos || 0) ? window.photoCarousel() : null);
  box.addEventListener('keydown', (e) => { if (car && !box.value && (e.key === 'ArrowLeft' || e.key === 'ArrowRight')) { e.preventDefault(); car.go(e.key === 'ArrowRight' ? 1 : -1); } });
  put(v, h('main', { class: 'hero' }, car,
    h('h1', { class: 'hero-title' }, S.lib.name || 'Family Photos'),
    h('div', { class: 'hero-sub muted' }, (s.photos || 0) + (s.videos || 0)
      ? `${s.photos === 1 && !s.videos ? '1 photo' : s.videos === 1 && !s.photos ? '1 video' : `${((s.photos || 0) + (s.videos || 0)).toLocaleString()} ${s.videos && !s.photos ? 'videos' : 'photos'}`}${!s.first_year ? '' : s.first_year === s.last_year ? `, ${s.first_year}` : `, ${s.first_year} to ${s.last_year}`}`
      : ['Every photo here is archived or can\'t be found right now. Look in Manage, or ',
        h('button', { class: 'link', onclick: async () => { await api('/api/close', {}); showPicker(); } }, 'choose another drive'), '.']),
    typeof window.homeNotes === 'function' ? window.homeNotes() : null,
    h('div', { class: 'hero-box' }, h('span', { class: 'hero-icon', 'aria-hidden': 'true' }, icon('search')), box, hint, searchTip()),
    h('div', { class: 'hero-actions' },
      h('button', { class: 'primary', onclick: () => { const q = box.value.trim() || hint.idea(); if (q) go(q); } }, 'Search'),
      h('button', { onclick: () => { S.mode = 'gallery'; renderView(); } }, 'See every photo')),
    strip));
  if (typeof attachSuggest === 'function') attachSuggest(box, go, hint.idea);
  box.focus();
  // things to try, from the library itself: somebody, a place, an event, a decade, and around again. Search or Enter
  // in the empty box looks for the one that is showing.
  api('/api/facets?order=desc').then((f) => {
    const pick = (g, n) => (f.tags[g] || []).slice(0, n).map((t) => t.name.split('/').pop());
    const decades = [...new Set(f.years.map((y) => `${String(y.y).slice(0, 3)}0s`))].filter((d) => /^\d{4}s$/.test(d)).slice(0, 4);
    const kinds = [pick('People', 5), pick('Places', 3), pick('Events', 5), decades];
    hint.more([...new Set([0, 1, 2, 3, 4].flatMap((i) => kinds.map((k) => k[i])).filter(Boolean))]);
  }).catch(() => {});
  if (typeof heroExtras === 'function') heroExtras(strip);
}

function viewPhotos(v) {
  if (onSearchHome()) return searchHome(v);
  const fb = h('button', { id: 'filters-btn', class: 'filters-btn' + (sideOpen() ? ' on' : ''), 'aria-label': 'Show or hide filters', onclick: () => setSide(!sideOpen()) },
    withIcon('filter', 'Filters'), h('span', { id: 'filter-count', class: 'count' }, activeFilterCount() ? String(activeFilterCount()) : ''));
  put(v, h('div', { class: 'layout' + (sideOpen() ? '' : ' side-closed') },
    h('aside', { class: 'side', id: 'side' }, h('div', { class: 'muted small' }, 'Loading…')),
    h('main', { class: 'content' },
      h('div', { class: 'gtools', id: 'gtools' }, fb,
        h('div', { class: 'seg', role: 'group', 'aria-label': 'View' },
          h('button', { class: S.mode !== 'gallery' ? 'on' : '', title: 'Search: the best matches for what you typed come first', onclick: () => { if (S.mode === 'gallery') { S.mode = 'search'; renderView(); } } }, 'Search'),
          h('button', { class: S.mode === 'gallery' ? 'on' : '', title: 'Gallery: every photo, month by month', onclick: () => { if (S.mode !== 'gallery') { S.mode = 'gallery'; setWords(''); const q = $('header.top input[type=search]'); if (q) q.value = ''; renderView(); } } }, 'Gallery')),
        // search chips, the count and the sort order share the toolbar row, so the photos start higher up
        h('div', { class: 'chips', id: 'chips' })),
      h('div', { class: 'vidnote small muted', id: 'vidnote', hidden: true }),
      h('div', { class: 'docnote small muted', id: 'docnote', hidden: true }),
      h('div', { class: 'vidnote small', id: 'hiddennote', hidden: true }),
      h('div', { id: 'grid' }),
      h('div', { id: 'sentinel', style: { height: '1px' } }))));
  S.items = []; S.shifted = 0; S.total = 0;
  loadFacets();
  loadPhotos(true);
}

let facetSeq = 0;
async function loadFacets(attempt = 0) {
  const seq = ++facetSeq;
  const f = await api('/api/facets?' + photoQuery()).catch(() => null);
  if (seq !== facetSeq) return;
  if (!f && attempt < 2) return loadFacets(attempt + 1);
  const side = $('#side');
  if (!f || !side) return;
  put(side);
  // isOn is re-checked right after every click, so the sidebar never shows a stale selection while
  // the new results load (clicking a stale highlight used to switch the filter back on)
  const facet = (label, n, isOn, onclick, title) => {
    const el = h('div', { class: 'facet' + (isOn() ? ' on' : ''), onclick, title },
      h('span', {}, label), h('span', { class: 'n' }, n != null ? n.toLocaleString() : ''));
    el._isOn = isOn;
    return el;
  };
  const section = (title, rows, key, max = 8) => {
    if (!rows.length) return;
    add(side, h('h3', { title: GROUP_HINTS[key] }, title));
    const open = S.facetsOpen[key];
    rows.slice(0, open ? rows.length : max).forEach((r) => add(side, r));
    if (rows.length > max) add(side, h('button', { class: 'link more', onclick: () => { S.facetsOpen[key] = !open; loadFacets(); } }, open ? 'Show less' : `Show all ${rows.length}`));
  };
  const note = countsNote(S.q, activeFilters(), 'photos', () => { S.q = ''; resetFilterOnly(); S.mode = 'gallery'; S.selected.clear(); renderView(); });
  if (note) add(side, note);
  const toggle = (k, val) => { S.f[k] = String(S.f[k]) === String(val) ? null : val; refreshPhotos(); };
  if (f.unread) add(side, unreadNote());
  section('Year', [yearPicker(f.years, f.undated, S.f.year, (years) => { S.f.year = years; refreshPhotos(); })].filter(Boolean), 'years');
  const kinds = Object.fromEntries(f.kinds.map((k) => [k.kind, k.n]));
  section('Type', [
    facet('Photos', kinds.photo || 0, () => S.f.kind === 'photo', () => toggle('kind', 'photo')),
    facet('Videos', kinds.video || 0, () => S.f.kind === 'video', () => toggle('kind', 'video')),
    kinds.document ? facet('Documents', kinds.document, () => S.f.kind === 'document', () => openDocumentsFor(S.q, S.f.year), 'Documents have their own tab') : null,
    kinds.video && !S.q && !S.f.place && !S.f.spot && !S.f.person ? facet('Show videos here too', null, withVideos, () => { PREF.set('withVideos', !withVideos()); refreshPhotos(); },
      'Videos have their own tab. Turn this on to see them mixed in with the photos as well.') : null].filter(Boolean), 'kind');
  videoNote(kinds.video || 0, f.videos_hidden, !S.q || S.f.kind || !kinds.photo);
  documentNote(kinds.document || 0, f.documents_hidden);
  const hid = $('#hiddennote'), hidLine = window.hiddenNote(S.q);
  if (hid) { hid.hidden = !hidLine; put(hid, hidLine); }
  for (const g of GROUPS) {
    for (const t of f.tags[g] || []) S.tagNames[String(t.id)] = t.name.split('/').pop();
    const rows = (f.tags[g] || []).map((t) => facet(t.name.split('/').join(' › '), t.n, () => S.f.tag.includes(String(t.id)), () => {
      const id = String(t.id);
      S.f.tag = S.f.tag.includes(id) ? S.f.tag.filter((x) => x !== id) : [...S.f.tag, id];
      refreshPhotos();
    }));
    section(groupName(g), rows, g);
  }
  section('Is anyone in it?', Object.entries(SOMEBODY).map(([k, label]) => facet(label, null, () => S.f.somebody === k, () => toggle('somebody', k))), 'somebody');
  section('Folder label', (f.labels || []).map((x) => facet(x, null, () => S.f.label === x, () => toggle('label', x))), 'label');
  const pr = f.priority || {};
  section('Priority', [
    pr.favorite || S.f.priority === 'favorite' ? facet(withIcon('star', 'Favorites'), pr.favorite || 0, () => S.f.priority === 'favorite', () => toggle('priority', 'favorite'),
      'Photos you starred. Searches show them first.') : null,
    pr.low || S.f.priority === 'low' ? facet('Low priority', pr.low || 0, () => S.f.priority === 'low', () => toggle('priority', 'low'),
      'Photos you set to low priority. Searches show them last.') : null].filter(Boolean), 'priority');
  section('Hidden', [facet(withIcon('lock', 'Hidden photos'), null, () => false, () => window.openHidden(), 'Photos only you can open. See, filter and put them back on their own page.')], 'hidden');
  section('Camera', f.cameras.filter((c) => c.cam).map((c) => facet(c.cam, c.n, () => S.f.camera === c.cam, () => toggle('camera', c.cam))), 'cam', 6);
  const flag = (k, label, title) => facet(label, null, () => !!S.f[k], () => { S.f[k] = !S.f[k]; refreshPhotos(); }, title);
  section('Check', [
    flag('uncertain', 'Approximate dates', 'Dates that came from a folder name or the file\'s download date'),
    flag('untagged', 'No tags yet'),
    flag('gps', 'Has a map location'),
    flag('dupes', 'Possible duplicates', 'Photos that look the same'),
    flag('blurry', 'Blurry', 'Photos that look out of focus or shaken. See Manage › Clean up › Blurry to sort them out.'),
    flag('shots', 'Screenshots', 'Pictures of a phone or computer screen. See Manage › Clean up › Screenshots to go through them.')], 'check');
}

// Over the years: somebody stopped the app before it had read every photo, so years can be missing. (While it reads, the bar at the bottom says how far it is.)
function unreadNote() {
  return h('div', { class: 'counts-note small', id: 'unread-note' }, 'The app hasn\'t read all your photos yet, so some years may be missing. ',
    h('button', { class: 'link', onclick: (e) => busy(e.currentTarget, 'Starting…', async () => {
      if (!await guard(() => api('/api/scan/carry-on', {}))) return;
      window.followScan(); loadFacets();
    }) }, 'Read the rest'));
}

// Videos among a search's results, or left out while browsing: say how many, with a way to see them in the Videos tab
function videoNote(n, hidden, quiet) {
  const el = $('#vidnote');
  if (!el) return;
  el.hidden = !n || (!hidden && quiet);
  if (el.hidden) return put(el);
  if (!hidden) {
    return put(el, `${n.toLocaleString()} of these ${n === 1 ? 'is a video' : 'are videos'}. `,
      h('button', { class: 'link', onclick: () => { S.f.kind = 'video'; refreshPhotos(); } }, n === 1 ? 'Show just the video' : 'Show just the videos'));
  }
  put(el, `${n.toLocaleString()} ${n === 1 ? 'video matches' : 'videos match'} too. `,
    h('button', { class: 'link', onclick: () => { if (typeof openVideosFor === 'function') openVideosFor(S.q, S.f.year); } }, n === 1 ? 'See it in Videos' : 'See them in Videos'));
}

function markFacets() {
  document.querySelectorAll('#side .facet').forEach((el) => { if (el._isOn) el.classList.toggle('on', el._isOn()); });
}
function refreshPhotos() {
  S.selected.clear();
  S.takenOff = null;
  if (onSearchHome()) { renderView(); return; }
  markFacets();
  const fc = $('#filter-count');
  if (fc) fc.textContent = activeFilterCount() ? String(activeFilterCount()) : '';
  const grid = $('#grid');
  if (grid) grid.classList.add('stale'); // dim the old results until the new ones arrive
  loadFacets(); loadPhotos(true);
}

// a search for several people: say how many photos have all of them, and offer the ones with some of them
function peopleNote(pp) {
  if (!pp || !pp.total) return null;
  const n = pp.people;
  const all = n === 2 ? 'both' : `all ${n}`;
  const parts = Object.entries(pp.by_count).filter(([k]) => Number(k) < n)
    .map(([k, c]) => `${c.toLocaleString()} with ${k}`);
  const ignored = pp.ignored && pp.ignored.length
    ? h('div', { class: 'small' }, `"${pp.ignored.join(' ')}" didn't match anyone, so it was left out. Check the spelling on the Family and friends page.`) : null;
  if (pp.mode === 'some') {
    return h('div', { class: 'people-note' },
      h('div', {}, pp.all ? `Photos with any of these ${n} names: ${parts.join(', ')}.`
        : `No photo has ${all} of ${pp.names.join(', ')}. These have some of them: ${parts.join(', ')}.`),
      pp.all ? h('button', { class: 'link', onclick: () => { S.peopleAny = null; refreshPhotos(); } }, `Only photos with ${all} (${pp.all.toLocaleString()})`) : null,
      ignored);
  }
  const more = pp.total - pp.all;
  return h('div', { class: 'people-note' },
    h('div', {}, `${pp.all.toLocaleString()} ${pp.all === 1 ? 'photo has' : 'photos have'} ${all} of them.`),
    more > 0 ? h('button', { class: 'link', onclick: () => { S.peopleAny = S.q; refreshPhotos(); } }, `Also show the ${more.toLocaleString()} with some of them`) : null,
    ignored);
}

// The × on a word below the search box (Photos and Videos): takes that word out of the search. `c.without` is what is left.
function chipX(c, setQ) {
  const off = () => setQ(c.without || '');
  return h('button', { onclick: off, 'aria-label': `Remove ${c.label} from the search`, title: 'Remove from the search',
    onkeydown: (e) => { if (e.key === 'Backspace' || e.key === 'Delete') { e.preventDefault(); off(); } } }, '×');
}
// Above the sidebar's numbers while a search or filter is on, so a small number isn't taken for missing photos
function countsNote(q, filters, what, showAll) {
  if (!q && !filters.length) return null;
  const by = [q ? `“${q}”` : null, ...filters.map(([label]) => label)].filter(Boolean).join(', ');
  return h('div', { class: 'counts-note small' }, h('div', {}, 'These numbers only count ', what, ' that match ', h('b', {}, by), '.'),
    h('button', { onclick: showAll }, `Show all ${what}`));
}

// "Found in": where the word that was searched turned up. A search looks everywhere; this is how to narrow it down to one tag.
function foundNote(f) {
  if (!f) return null;
  const n = (k) => Number(k).toLocaleString();
  const parts = f.tags.map((t) => h('button', { class: 'link', title: 'Only show the photos with this tag', onclick: () => {
    const id = String(t.id);
    S.tagNames[id] = t.name;
    if (!S.f.tag.includes(id)) S.f.tag.push(id);
    refreshPhotos();
  } }, `${t.name.split('/').pop()} (${n(t.n)})`));
  for (const [k, label] of [['names', 'folder and file names'], ['events', 'events'], ['stories', 'stories'], ['said', 'what is said in videos'], ['camera', 'camera']]) {
    if (f[k]) parts.push(h('span', {}, `${label} (${n(f[k])})`));
  }
  return h('div', { class: 'found-note small muted' }, h('span', {}, 'Found in:'), parts);
}
function renderChips(chips, dym, people, found) {
  const box = $('#chips');
  if (!box) return;
  put(box);
  const pn = peopleNote(people);
  if (S.takenOff && !anyFilter()) add(box, takenOffNote(S.takenOff, () => { S.f = S.takenOff.saved; refreshPhotos(); }));
  if (pn) add(box, pn);
  if (dym && !pn) {
    // nothing matched as typed: offer a correction, never apply it on our own
    add(box, h('div', { class: 'dym' }, 'Did you mean ',
      h('button', { class: 'link', onclick: () => { const q = $('header.top input[type=search]'); if (q) q.value = dym.query; S.q = dym.query; refreshPhotos(); } }, dym.query),
      ` (${dym.total.toLocaleString()} ${dym.total === 1 ? 'item' : 'items'})?`));
  }
  for (const c of chips) {
    const kind = c.type === 'tag' ? 'words' : c.type === 'years' || c.type === 'date' || c.type === 'birthday' ? 'when' : c.type === 'age' ? 'age' : c.type === 'blurry' || c.type === 'shots' ? 'look' : c.type === 'kind' || c.type === 'live' ? 'type' : c.type === 'priority' ? 'level' : c.type === 'exact' ? 'exactly' : 'words';
    add(box, h('span', { class: 'chip word' + (c.missing_birth_date ? ' warn' : ''), title: !c.missing_birth_date ? null : c.type === 'birthday' ? 'Add the full birth date (month, day and year) on the Family and friends page to find birthdays' : 'Add a birth date on the Family and friends page to search by age' },
      h('b', {}, kind), c.label, chipX(c, (q) => { S.q = q; const b = $('header.top input[type=search]'); if (b) b.value = q; refreshPhotos(); })));
  }
  // one person's photos: their Growing up page is a click away
  const who = chips.filter((c) => c.type === 'tag' && c.group === 'person');
  const one = who.length === 1 && chips.length === 1 ? who[0].label : !chips.length ? S.f.person : null;
  if (one && typeof window.openGrowing === 'function') {
    add(box, h('button', { class: 'link grow-link', onclick: () => window.openGrowing(one) }, `${one} growing up ›`));
  }
  for (const [label, clear] of activeFilters()) {
    add(box, h('span', { class: 'chip' }, h('b', {}, 'filter'), label,
      h('button', { onclick: () => {
        const place = S.f.place || S.f.spot;
        clear();
        if (place && !S.f.place && !S.f.spot && !S.q && !anyFilter()) openPlaces(); else refreshPhotos();
      }, 'aria-label': 'Remove filter' }, '×')));
  }
  const total = h('span', { class: 'muted small total' }, `${S.total.toLocaleString()} ${S.total === 1 ? 'item' : 'items'}`);
  const order = h('select', { 'aria-label': 'Sort order', title: PHOTO_SORTS.find(([v]) => v === S.order)?.[2] },
    PHOTO_SORTS.map(([v, label]) => h('option', { value: v, selected: S.order === v }, label)));
  order.addEventListener('change', () => {
    S.order = order.value;
    if (S.order === 'shuffle') S.seed = newSeed();
    loadPhotos(true);
  });
  const again = S.order === 'shuffle' ? h('button', { class: 'link shuffle-again', title: 'Deal the photos out in a new random order',
    onclick: () => { S.seed = newSeed(); loadPhotos(true); } }, withIcon('shuffle', 'Shuffle again')) : null;
  if (S.q || anyFilter()) {
    add(box, h('button', { class: 'link', onclick: () => {
      if (S.f.place || S.f.spot) return openPlaces();  // a place's photos were opened from the list of places or the map: back to it
      const q = $('header.top input[type=search]'); if (q) q.value = '';
      S.q = ''; resetFilterOnly(); refreshPhotos();
    } }, 'Clear all'));
  }
  add(box, h('span', { class: 'spacer' }), total, order, again,
    infoTip('This time of year shows photos from around today\'s date, in any year.'));
  const where = foundNote(found);
  if (where) add(box, where);
}
// "No people" and the like: photos nobody looked at yet are looked at now, and join the list when that's done
const LOOK = { timer: 0, q: '', seen: 0 };  // `seen`: how many were looked at when the list was last filled
async function lookForPeople(start) {
  clearTimeout(LOOK.timer);
  const q = photoQuery(), r = await (start ? apiRaw('/api/people-look', Object.fromEntries(new URLSearchParams(q))) : apiRaw(`/api/people-look?${q}`)).catch(() => null);
  if (!r || S.view !== 'photos' || !S.f.somebody || q !== photoQuery()) return;
  if (LOOK.q !== q) { LOOK.q = q; LOOK.seen = r.done; }
  let el = $('#looknote');
  if (r.going) {
    if (!el) { el = h('div', { class: 'vidnote small', id: 'looknote', role: 'status' }); const g = $('#grid'); if (!g) return; g.before(el); }
    el.textContent = `Checking who\'s in ${plural(r.left, 'more photo')}. The list fills in as it goes.`;
    const none = $('#grid .empty');
    if (none && !S.items.length) none.textContent = 'Checking who\'s in them…';
    const fill = r.done - LOOK.seen >= (S.items.length ? 500 : 20) && !S.selected.size && !$('.viewer') && scrollY < 400;  // not while somebody is picking or reading on
    LOOK.timer = setTimeout(() => lookForPeople(false), 1500);
    if (fill) { LOOK.seen = r.done; loadPhotos(true); }
  } else if (el) { el.remove(); if (!S.selected.size) refreshPhotos(); }
}
// The Photos tab's sort menu: [value, label, what it does]. The server knows the same values (search.PHOTO_SORTS).
const PHOTO_SORTS = [
  ['desc', 'Newest first', 'By the date taken, newest first'],
  ['asc', 'Oldest first', 'By the date taken, oldest first'],
  ['shuffle', 'Shuffle', 'A random order, a new one each time you select it'],
  ['favorites', 'Favorites first', 'Your favorite photos first, then the rest, newest first'],
  ['season', 'This time of year', "Photos taken around today's date, from every year, closest days first"],
  ['people', 'Most names first', 'Photos with the most names on them first'],
  ['small', 'Smallest first', 'By width and height, so small pictures that slipped in come first'],
];
const SORT_HEAD = { shuffle: 'Shuffled', favorites: 'Favorites first', season: 'Around this time of year', people: 'Most names first', small: 'Smallest first' };
const newSeed = () => 1 + Math.floor(Math.random() * 2000000000);
function resetFilterOnly() { S.takenOff = null; S.f = { tag: [], year: null, kind: null, camera: null, uncertain: false, untagged: false, gps: false, dupes: false, blurry: false, shots: false, event: null, folder: null, since: null, priority: null, place: null, spot: null, person: null, label: null, somebody: null }; }

let loading = 0;      // the request number of the page load in flight, 0 when idle
let observer;
let photoSeq = 0;
let pageLoad = null;  // the page load in flight: asking for more while one is on its way waits for that one
function loadPhotos(reset, attempt = 0) {
  if (loading && !reset) return pageLoad;
  pageLoad = fetchPhotos(reset, attempt);
  return pageLoad;
}
async function fetchPhotos(reset, attempt) {
  const seq = ++photoSeq;
  loading = seq;
  if (reset) { syncRoute(); shownKey = routeKey(location.hash); }
  const offset = reset ? 0 : S.items.length + S.shifted;
  // a small first page paints quickly; later pages are bigger
  let r = null, err = null;
  try { r = await api('/api/photos?' + photoQuery({ offset, limit: reset ? 120 : 300 })); } catch (e) { err = e; }
  if (seq !== photoSeq) return; // a newer click already replaced this request (it clears `loading`)
  loading = 0;
  if (!r) {
    if (reset && attempt < 2) return loadPhotos(true, attempt + 1); // e.g. the drive was busy: try again
    const grid = $('#grid');
    if (reset && grid) put(grid, h('div', { class: 'panel' }, h('p', { class: 'bad' }, `Couldn't load the photos: ${err ? err.message : 'no answer'}`),
      h('button', { onclick: () => loadPhotos(true) }, 'Try again')));
    else toast(err ? err.message : 'Couldn\'t load more photos.');
    return;
  }
  if (reset) { S.items = []; S.shifted = 0; window.arrivedShown(); }
  const g0 = $('#grid');
  if (g0) g0.classList.remove('stale');
  const from = S.items.length;
  const came = r.items.length;
  if (from && (GOING.size || window.stillArriving())) {  // pages move up while photos go, and down while new ones come in
    const have = new Set(S.items.map((x) => x.id));
    r.items = r.items.filter((x) => !have.has(x.id));
    if (!GOING.size) S.shifted += came - r.items.length;  // the next page starts past these, or it could be all the same ones again
  }
  S.items.push(...r.items);
  S.total = r.total;
  S.someOf = !!(r.people && r.people.mode === 'some');  // a search for several people that shows photos with some of them
  if (reset) {
    if (S.f.somebody) lookForPeople(true);
    renderChips(r.chips, r.did_you_mean, r.people, r.found);
    const q = S.q;
    if (q && r.total) setTimeout(() => { if (S.q === q) rememberSearch(q); }, 2500);
  }
  else { const t = $('#chips .total'); if (t) t.textContent = `${S.total.toLocaleString()} ${S.total === 1 ? 'item' : 'items'}`; }
  renderGrid(from);
  if (observer) observer.disconnect();
  const sent = $('#sentinel');
  if (sent && S.items.length < S.total && came) {
    observer = new IntersectionObserver((ents) => { if (ents[0].isIntersecting) loadPhotos(false); }, { rootMargin: '1200px' });
    observer.observe(sent);
  }
}

// Only new pages are added to the page; earlier cells are left alone.
const G = { key: null, grid: null, note: null, unsure: 0 };
function renderGrid(from = 0) {
  const box = $('#grid');
  if (!box) return;
  if (from === 0) {
    put(box);
    G.key = null; G.grid = null; G.note = null; G.unsure = 0;
  }
  box.classList.toggle('selecting', S.selected.size > 0);
  if (!S.items.length) {
    add(box, h('div', { class: 'empty' }, S.f.place && !S.q && activeFilterCount() === 1 ? emptyPlace(S.f.place) : S.f.somebody && $('#looknote') ? 'Checking who\'s in them…' : S.q ? 'No photos match that search. Try fewer words, or a name, a place or a year.' : 'No photos here.',
      window.stillArriving() ? h('p', {}, 'The app is still reading your drive, so the ones you want may not be here yet.') : null));
    renderActionBar();
    return;
  }
  const frag = document.createDocumentFragment();
  for (let idx = from; idx < S.items.length; idx++) {
    const it = S.items[idx];
    // month headings only make sense in date order; the other sorts get one heading over the lot
    const k = S.f.dupes ? 'dupes' : SORT_HEAD[S.order] ? 'sort' : it.taken_at ? it.taken_at.slice(0, 7) : 'none';
    if (k !== G.key) {
      G.key = k; G.unsure = 0;
      const label = k === 'dupes' ? 'Possible duplicates, side by side' : k === 'sort' ? SORT_HEAD[S.order] : k === 'none' ? 'Unknown date' : `${MONTHS[Number(k.slice(5, 7)) - 1]} ${k.slice(0, 4)}`;
      G.note = h('span', { class: 'muted small' });
      frag.append(h('div', { class: 'month' }, label, G.note));
      G.grid = h('div', { class: 'grid' });
      frag.append(G.grid);
    }
    if (G.key !== 'sort' && UNCERTAIN.has(it.date_source)) { G.unsure++; G.note.textContent = `  ${G.unsure} with approximate dates`; }
    G.grid.append(cell(it, idx));
  }
  box.append(frag);
  renderActionBar();
}

function refreshSelection() {
  const box = $('#grid');
  if (!box) return;
  box.classList.toggle('selecting', S.selected.size > 0);
  box.querySelectorAll('.cell').forEach((c) => c.classList.toggle('selected', S.selected.has(S.items[Number(c.dataset.idx)].id)));
  renderActionBar();
}

// the shape a tile keeps in the gallery (width / height), so photos aren't cut to squares;
// very tall or very wide ones are held between 1:2 and 5:2 so a panorama doesn't fill a whole row
function cellRatio(it) {
  let w = Number(it.width) || 0, hh = Number(it.height) || 0;
  if (!w || !hh) return it.kind === 'video' ? 1.5 : 1;
  if ((it.view_turns || 0) % 2) [w, hh] = [hh, w];
  return Math.round(Math.max(0.5, Math.min(2.5, w / hh)) * 1000) / 1000;
}
function cell(it, idx) {
  const sel = S.selected.has(it.id);
  const c = h('div', { class: 'cell' + (sel ? ' selected' : ''), tabindex: 0, 'data-idx': idx, title: `${it.filename}\n${fmtDate(it.taken_at, true)}`,
    style: { '--r': String(cellRatio(it)) } },
    it.thumb ? h('img', { src: thumbSrc(it.id, it.thumb), loading: 'lazy', decoding: 'async', alt: it.filename }) : h('div', { class: 'noimg' }, it.kind === 'video' ? withIcon('play', it.filename) : it.kind === 'document' ? [icon('document'), it.filename] : it.filename),
    it.kind === 'video' ? h('span', { class: 'vid' }, withIcon('play', 'video')) : null,
    it.priority > 0 ? h('span', { class: 'fav-badge', title: 'Favorite' }, icon('star')) : null,
    it.live ? h('span', { class: 'live-badge', title: 'Live Photo: open it to play the moment' }, 'LIVE') : null,
    h('span', { class: 'sel', onclick: (e) => { e.stopPropagation(); toggleSelect(it.id, at(), e.shiftKey); } }));
  const at = () => Number(c.dataset.idx);  // photos before it may have gone since (gridDrop)
  c.addEventListener('click', (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || S.selected.size) toggleSelect(it.id, at(), e.shiftKey);
    else openViewer(at());
  });
  c.addEventListener('keydown', (e) => { if (e.key === 'Enter') openViewer(at()); if (e.key === ' ') { e.preventDefault(); toggleSelect(it.id, at()); } });
  return c;
}
// Photos that were archived, deleted or hidden leave the page where it is: nothing is loaded again and nobody is sent back to the top.
function gridDrop(ids) {
  const gone = new Set(ids), box = $('#grid');
  const n = S.items.filter((x) => gone.has(x.id)).length;
  S.selected.clear(); S.lastClicked = null;
  if (!box || onSearchHome() || n === S.items.length || n < gone.size || loading) { refreshPhotos(); return; }
  const cells = [...box.querySelectorAll('.cell')], touched = new Set();
  cells.forEach((c) => { if (gone.has(S.items[Number(c.dataset.idx)].id)) { touched.add(c.parentElement); c.remove(); } });
  const kept = S.items.filter((x) => !gone.has(x.id));
  S.items.splice(0, S.items.length, ...kept);  // the same list: an open photo steps through it
  S.total -= n;
  box.querySelectorAll('.cell').forEach((c, i) => { c.dataset.idx = i; });
  for (const g of touched) {
    const head = g.previousElementSibling, note = head && head.querySelector('.muted.small');
    const unsure = [...g.children].filter((c) => UNCERTAIN.has(S.items[Number(c.dataset.idx)].date_source)).length;
    if (g === G.grid) G.unsure = unsure;
    if (note) note.textContent = unsure && G.key !== 'sort' ? `  ${unsure} with approximate dates` : '';
    if (!g.children.length) { if (g === G.grid) { G.key = null; G.grid = null; } if (head) head.remove(); g.remove(); }
  }
  const t = $('#chips .total');
  if (t) t.textContent = `${S.total.toLocaleString()} ${S.total === 1 ? 'item' : 'items'}`;
  refreshSelection();
  loadFacets();
  const sent = $('#sentinel');  // the end of the page came nearer
  if (sent && S.items.length < S.total && sent.getBoundingClientRect().top < innerHeight + 1200) loadPhotos(false);
}
// for opts.done on the Photos tab: photos that couldn't go are still here
const gridBack = () => ifStayed(() => { if (S.view === 'photos' && !S.selected.size) refreshPhotos(); });

function toggleSelect(id, idx, range) {
  if (range && S.lastClicked != null) {
    const [a, b] = [Math.min(S.lastClicked, idx), Math.max(S.lastClicked, idx)];
    for (let i = a; i <= b; i++) S.selected.add(S.items[i].id);
  } else if (S.selected.has(id)) S.selected.delete(id);
  else S.selected.add(id);
  S.lastClicked = idx;
  refreshSelection();
}

// ---------------------------------------------------------------- priority: favorite, normal, low
// Where a photo comes in search results: favorites first, low priority last (browsing by date isn't changed).
const PRIORITY_LABEL = { favorite: 'Favorites', low: 'Low priority', normal: 'Normal' };
const PRIORITY_LEVELS = [['favorite', 'Favorite', 'Comes first in searches'], ['normal', 'Normal', 'As it was'], ['low', 'Low priority', 'Comes last in searches, but everyone still sees it']];
const levelWords = (k, label) => (k === 'favorite' ? withIcon('star', label) : label);
const levelOf = (p) => (p > 0 ? 'favorite' : p < 0 ? 'low' : 'normal');
async function setPriority(ids, level) {
  const r = await apiQuiet('/api/priority', { ids, level });
  if (!r) return false;
  const value = { favorite: 1, normal: 0, low: -1 }[level];
  for (const x of S.items) if (ids.includes(x.id)) x.priority = value;
  return true;
}
function priorityPicker(it, d) {
  const box = h('div', { class: 'priority-pick', role: 'group', 'aria-label': 'Priority' });
  const draw = (cur) => put(box, h('span', { class: 'small muted' }, 'Priority'),
    PRIORITY_LEVELS.map(([k, label, tip]) => h('button', { class: 'seg' + (cur === k ? ' on' : ''), 'aria-pressed': cur === k ? 'true' : 'false', title: tip,
      onclick: async () => {
        if (cur === k) return;
        if (await setPriority([it.id], k)) { d.priority = { favorite: 1, normal: 0, low: -1 }[k]; it.priority = d.priority; draw(k); toast(k === 'favorite' ? 'Favorite: it comes first in searches.' : k === 'low' ? 'Low priority: it comes last in searches.' : 'Back to normal.'); }
      } }, levelWords(k, label))));
  draw(levelOf(d.priority || 0));
  return box;
}
function priorityDialog(ids, after) {
  modal(`Priority of ${plural(ids.length, 'photo')}`, h('div', {},
    h('p', { class: 'small muted' }, 'Favorites come first in searches, and low priority photos last. To keep a photo to yourself, use Hide.')),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    ...PRIORITY_LEVELS.map(([k, label]) => h('button', { class: k === 'favorite' ? 'primary' : '', onclick: async (e) => {
      const ok = await busy(e.currentTarget, 'Saving…', () => setPriority(ids, k));
      if (!ok) return;
      close();
      toast(`${plural(ids.length, 'photo')} set to ${label.toLowerCase()}.`);
      if (after) after();
    } }, levelWords(k, label)))], 'click-only');
}

// Everything this search found, also the photos further down that aren't loaded yet
async function pickAllShown(btn) {
  if (!S.someOf && S.items.length < S.total) {
    const was = photoSeq, r = await busy(btn, 'Selecting…', () => guard(() => api('/api/photos?' + photoQuery({ ids: '1' }))));
    if (!r || was !== photoSeq) return;
    r.ids.forEach((i) => S.selected.add(i));
  }
  S.items.forEach((i) => S.selected.add(i.id));
  refreshSelection();
}
// photos went to another folder: a list that goes by folder changed
const movedPhotos = () => { if (S.view === 'photos' && !S.selected.size && !$('.viewer') && (S.f.folder || S.f.label)) refreshPhotos(); };

function renderActionBar() {
  const old = $('.actionbar');
  if (old) { bottomSizes.unobserve(old); old.remove(); }
  if (!S.selected.size) { stackBottom(); return; }
  const ids = [...S.selected];
  const needOrg = (fn) => () => organizeOn() ? fn() : toast('Open your photo library first.');
  add(document.body, h('div', { class: 'actionbar' },
    h('b', {}, `${ids.length} selected`),
    h('button', { onclick: needOrg(() => thisIsDialog(ids)) }, 'This is…'),
    h('button', { onclick: needOrg(() => addTagDialog(ids)) }, 'Add tag'),
    h('button', { onclick: needOrg(() => fixDateDialog(ids, () => refreshPhotos())) }, 'Fix date'),
    h('button', { title: 'Put the files into another folder on your drive', onclick: needOrg(() => window.moveToFolder({ ids }, { sent: () => { S.selected.clear(); refreshSelection(); }, after: movedPhotos })) }, 'Move to folder…'),
    h('button', { title: 'Favorite, normal or low priority: where they come in search results', onclick: () => priorityDialog(ids, () => {
      S.selected.clear(); refreshSelection(); refreshPhotos();
    }) }, withIcon('star', 'Priority…')),
    typeof window.hideFlow === 'function' ? h('button', { title: 'Lock these photos so only you can open them', onclick: () => window.hideFlow(ids, gridDrop, { done: gridBack() }) }, withIcon('lock', 'Hide…')) : null,
    h('button', { class: 'danger', title: 'Set the selected photos aside, or delete them for good', onclick: () => deleteFlow([{ ids, keep_id: null }], () => gridDrop(ids), { done: gridBack() }) }, 'Archive or delete…'),
    h('button', { onclick: (e) => pickAllShown(e.currentTarget) }, S.someOf || S.items.length >= S.total ? 'Select all shown' : `Select all ${S.total.toLocaleString()}`),
    h('button', { class: 'link', onclick: () => { S.selected.clear(); refreshSelection(); } }, 'Clear')));
  bottomSizes.observe($('.actionbar'));
  stackBottom();
}

let tagsAsked = null;
async function tagOptions() {
  if (S.tagsCache) return S.tagsCache;
  tagsAsked = tagsAsked || api('/api/tags').finally(() => { tagsAsked = null; });  // asked once, however many wait for it
  S.tagsCache = (await tagsAsked).tags;
  return S.tagsCache;
}
// A dialog that loads something first: more presses while it is on its way don't open it again.
const OPENING = new Set();
const openOnce = (fn) => async (...args) => {
  if (OPENING.has(fn)) return undefined;
  OPENING.add(fn);
  try { return await fn(...args); } finally { OPENING.delete(fn); }
};
scanDialog = openOnce(scanDialog);
fixDateDialog = openOnce(fixDateDialog);
sharpenFlow = openOnce(sharpenFlow);
function groupSelect(value = 'People') {
  return h('select', {}, GROUPS.map((g) => h('option', { value: g, selected: g === value, title: GROUP_HINTS[g] }, groupName(g))));
}

// One line under the picker while Events or Activities is picked: what belongs there.
function kindHint(grp) {
  const line = h('p', { class: 'small muted', style: { margin: '4px 0 0' } });
  const show = () => { const t = GROUP_HINTS[grp.value]; line.textContent = t ? `${t}.` : ''; line.hidden = !t; };
  grp.addEventListener('change', show); grp.addEventListener('kind', show);  // 'kind': set by the page, not picked
  show();
  return line;
}

// Opens at once: the tags to pick from arrive a moment later when they aren't known yet.
function addTagDialog(ids, after) {
  if ($('.add-tag-dialog')) return;
  let tags = S.tagsCache || [];
  const grp = groupSelect('People');
  const dl = h('datalist', { id: 'taglist' });
  const fill = () => put(dl, ...tags.filter((t) => t.grp === grp.value).map((t) => h('option', { value: t.name })));
  grp.addEventListener('change', fill); fill();
  const known = tagOptions().then((t) => { tags = t; fill(); }).catch(() => null);  // without the list a tag can still be typed
  const name = h('input', { type: 'text', list: 'taglist', placeholder: 'Such as Grandma Jo, baseball, Christmas, USA/Maine/Bar Harbor' });
  modal(`Add a tag to ${ids.length} ${ids.length === 1 ? 'photo' : 'photos'}`,
    h('div', {}, h('label', {}, 'Kind of tag'), grp, kindHint(grp), h('label', {}, 'Tag'), name, dl,
      h('p', { class: 'small muted' }, 'For a place, type country/state/town, such as USA/Maine/Bar Harbor.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: (e) => busy(e.currentTarget, 'Adding…', async () => {
      let typed = name.value.trim();
      if (!typed) { name.focus(); return toast('Type a tag.'); }
      await known;
      const same = tags.filter((t) => t.grp === grp.value);
      const exact = same.find((t) => t.name.toLowerCase() === typed.toLowerCase());
      if (exact) typed = exact.name; // same name in other capitals: reuse the existing spelling
      const r = await guard(() => api('/api/tags', { ids, add: [{ group: grp.value, name: typed }] }));
      if (r) {
        close(); S.tagsCache = null;
        toast(r.split_into && r.split_into.length ? `Added ${r.split_into.join(', ')} as separate names.` : 'Tag added.');
        await refreshLib(); if (after) after(); else refreshPhotos();
      }
    }) }, 'Add')], 'add-tag-dialog');
}

function thisIsDialog(ids, after) {
  const name = h('input', { type: 'text', placeholder: 'Such as Nevada House, Grandma\'s lake cabin' });
  const loc = h('input', { type: 'text', placeholder: 'Such as USA/California/Lake Tahoe (optional)' });
  const cues = h('textarea', { rows: 2, placeholder: 'Optional. Such as blue siding, a stone fireplace, a dock with a red canoe' });
  const kind = h('select', {}, h('option', { value: 'place' }, 'A place'), h('option', { value: 'event' }, 'An event'));
  modal(ids.length === 1 ? 'This photo is…' : `These ${ids.length.toLocaleString()} photos are…`,
    h('div', {}, h('label', {}, 'This is'), kind, h('label', {}, 'Name'), name, h('label', {}, 'Where is it (country/state/town)?'), loc,
      h('label', {}, 'How to recognize it'), cues,
      h('p', { class: 'small muted' }, 'If you use AI tags, this helps the AI spot the same place in other photos.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      if (!name.value.trim()) { toast('Type a name first.'); name.focus(); return; }
      const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/this-is', { ids, name: name.value, location: loc.value, cues: cues.value, kind: kind.value })));
      if (r) { close(); S.tagsCache = null; toast(`Tagged ${plural(r.tagged, 'photo')} as ${r.tag}.`); if (after) after(); else refreshPhotos(); }
    } }, 'Save')]);
}

// ---------------------------------------------------------------- viewer
let viewerIdx = 0;
let viewerSeek = null; // { id, ms }: open a video at this moment (a transcript line picked in the Videos tab)
// Next and previous go through the photos that were on the screen when one was opened, in the same order:
// the gallery or search results (viewerGrid, which grows as more of them load), or the list given to
// openViewerList (a day on the home page, someone's faces, a set of duplicates...).
let viewerList = null; // photos shown from somewhere other than the main grid (e.g. Review)
let viewerGrid = null; // the grid's photos as they were on opening: a search that runs meanwhile doesn't swap them
let viewerFrom = 0;    // where it was opened, to know on closing if they moved on
let viewerBack = null; // looking through Similar photos: the list and place to go back to
let viewerOnClose = null;
const vItems = () => viewerList || viewerGrid || S.items;
const vTotal = () => (vItems() === S.items ? Math.max(S.total, S.items.length) : vItems().length);
let viewerReview = null; // 'blurry' when stepping through the Blurry list: marked-fine photos drop out
function openViewerList(list, idx, onClose, review) {
  viewerList = list.slice(); viewerOnClose = onClose || null; viewerReview = review || null; viewerBack = null;
  openViewer(idx, true);
}
// A picture tile on a page made of rows (the home page, Growing up): the viewer goes through every tile on the
// page, row after row. Each tile carries its photo in _photo.
function openTile(el) {
  const list = [];
  ($('#view') || document).querySelectorAll('.home-tile').forEach((t) => { if (t._photo && !list.some((x) => x.id === t._photo.id)) list.push(t._photo); });
  openViewerList(list, Math.max(0, list.findIndex((x) => x.id === el._photo.id)));
}
// Similar photos are a side trip: the button by the count goes back to the photo they were opened from
function openSimilar(it, list, k) {
  const back = viewerBack || { list: viewerList, idx: viewerIdx, review: viewerReview };
  openViewerList([it, ...list], k + 1, viewerOnClose, null);
  viewerBack = back;
  viewerFrame();
}
function leaveSimilar() {
  if (!viewerBack) return;
  ({ list: viewerList, idx: viewerIdx, review: viewerReview } = viewerBack);
  viewerBack = null;
  renderViewer();
}
// A photo was dealt with (marked fine, deleted): take it out of the list being stepped through and show the
// next one, so arrowing through never lands on it again.
function viewerDrop(id) {
  if (!viewerList) return false;
  if (viewerBack && viewerBack.list) {
    const at = viewerBack.list.findIndex((x) => x.id === id);
    if (at >= 0) { viewerBack.list.splice(at, 1); if (viewerBack.idx > at || viewerBack.idx >= viewerBack.list.length) viewerBack.idx -= 1; }
    if (!viewerBack.list.length) viewerBack = null;
  }
  const i = viewerList.findIndex((x) => x.id === id);
  if (i < 0) return false;
  viewerList.splice(i, 1);
  if (!viewerList.length) { closeViewer(); toast('That was the last one in this list.'); return true; }
  viewerIdx = Math.min(i, viewerList.length - 1);
  renderViewer();
  return true;
}
// The open photo was archived, deleted, hidden or put back: on to the next one straight away, wherever it was opened from.
// The page behind follows, and nobody waits for the drive. `ids`: the copies that go with it too.
async function viewerGone(it, ids = [it.id]) {
  if (!$('.viewer')) return;
  if ($('.car')) $('.car').drop(ids);
  if (window.luckyDrop) window.luckyDrop(ids);  // the Slideshow it was opened from
  if (viewerList) {
    if (!viewerOnClose) viewerOnClose = () => { if (S.view === 'photos') refreshPhotos(); else keepScroll(renderView); };
    for (const x of ids) if (x !== it.id) { const i = viewerList.findIndex((y) => y.id === x); if (i >= 0) viewerList.splice(i, 1); }
    if (!viewerDrop(it.id)) closeViewer();
    return;
  }
  const list = vItems(), shown = list === S.items;
  if (shown && list.some((x) => !ids.includes(x.id)) && S.view === 'photos' && $('#grid') && !onSearchHome() && !loading) {
    const before = list.slice(0, viewerIdx).filter((x) => ids.includes(x.id)).length;
    gridDrop(ids);
    viewerIdx -= before;
    viewerFrom = -1;  // on closing, the page goes to the photo that was looked at last
    if (viewerIdx >= list.length && list.length < S.total) { await loadPhotos(false); if (!$('.viewer') || vItems() !== list) return; }
    viewerIdx = Math.min(viewerIdx, list.length - 1);
    renderViewer();
    return;
  }
  closeViewer();
  if (S.view === 'photos') refreshPhotos(); else keepScroll(renderView);
}
async function viewerMarkFine(it) {
  if (!await guard(() => api('/api/blurry/ok', { ids: [it.id] }))) return;
  toast('Marked as fine. It won\'t show in Blurry.');
  if (!(viewerReview === 'blurry' && viewerDrop(it.id))) renderViewer();
}
function viewerDelete(it, archived) {
  deleteFlow([{ ids: [it.id], keep_id: null }], () => viewerGone(it), { archived, done: gridBack() });
}
function viewerRestore(it) {
  archiveJob('restore', [{ ids: [it.id], keep_id: null }], 1, () => viewerGone(it));
}
function openViewer(idx, keepList) {
  if (!keepList) { viewerList = null; viewerOnClose = null; viewerReview = null; viewerBack = null; viewerGrid = S.items; viewerFrom = idx; }
  viewerIdx = idx;
  let v = $('.viewer');
  if (!v) {
    v = h('div', { class: 'viewer', tabindex: -1 });
    v._opener = document.activeElement;
    add(document.body, v);
  }
  renderViewer();
  v.focus();
  if (!routing && !viewerPushed && !/[?&]photo=/.test(location.hash)) { viewerPushed = true; syncRoute('push'); }
}
document.addEventListener('keydown', (e) => {
  if (!$('.viewer') || ($('.modal-bg') && !$('.viewer.over'))) return; // a photo opened from a dialog sits on top of it
  const lastModal = [...document.querySelectorAll('.modal-bg')].pop(); // ...unless a dialog was opened from that photo
  if (lastModal && ($('.viewer').compareDocumentPosition(lastModal) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
  if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName)) return;
  if (e.key === 'Escape') closeViewer();
  if ((e.key === 'ArrowRight' || e.key === 'ArrowLeft') && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); step(e.key === 'ArrowRight' ? 1 : -1); }
  const it = vItems()[viewerIdx];
  if (it && viewerReview === 'blurry' && (e.key === 'f' || e.key === 'F') && !e.ctrlKey && !e.metaKey) { e.preventDefault(); e.stopPropagation(); viewerMarkFine(it); }
  if (it && viewerReview && e.key === 'Delete') { e.preventDefault(); viewerDelete(it, viewerReview === 'archive'); }
  if ((e.key === 'i' || e.key === 'I') && !e.ctrlKey && !e.metaKey && !e.altKey) { e.preventDefault(); toggleViewerInfo(); }
  if ((e.key === 'l' || e.key === 'L') && !e.ctrlKey && !e.metaKey && $('.viewer').livePlay) { e.preventDefault(); $('.viewer').livePlay(); }
  const zst = $('.viewer .stage');
  if (zst && zst._zoomBy && !e.ctrlKey && !e.metaKey && !e.altKey) {
    if (e.key === '+' || e.key === '=') { e.preventDefault(); zst._zoomBy(1.25); }
    if (e.key === '-' || e.key === '_') { e.preventDefault(); zst._zoomBy(0.8); }
    if (e.key === '0') { e.preventDefault(); zst._zoomReset(); }
  }
  if ((e.key === 'r' || e.key === 'R') && !e.ctrlKey && !e.metaKey && $('.viewer')._turn) { e.preventDefault(); $('.viewer')._turn(e.shiftKey ? -1 : 1); }
});
// The I key hides the details beside the photo, until the photo is closed. Never remembered: no button brings them back.
function toggleViewerInfo() {
  const v = $('.viewer');
  if (!v) return;
  v.classList.toggle('info-off');
}
// Back in the gallery after moving through photos: land on the last one looked at, not the one first opened
function viewerLand() {
  const at = viewerBack && !viewerBack.list ? viewerBack.idx : viewerList ? -1 : viewerIdx;
  if (at < 0 || viewerGrid !== S.items || at === viewerFrom) return;
  const c = $(`#grid .cell[data-idx="${at}"]`);
  if (!c) return;
  const show = () => { if (c.isConnected && !$('.viewer')) { c.scrollIntoView({ block: 'nearest' }); c.focus({ preventScroll: true }); } };
  show();
  addEventListener('popstate', () => setTimeout(show, 0), { once: true }); // Back puts the old scroll place back
}
function viewerForget() {
  viewerList = null; viewerGrid = null; viewerBack = null; viewerOnClose = null; viewerReview = null;
  dropPictures([...viewerPrefetch.values(), viewerFull]);
  dropSimilar();
  viewerPrefetch = new Map(); viewerFull = null;
}
function closeViewer() {
  const v = $('.viewer');
  if (v) { v.remove(); if (v._opener && v._opener.isConnected && v._opener.focus) v._opener.focus({ preventScroll: true }); }
  viewerLand();
  const cb = viewerOnClose;
  viewerForget();
  if (viewerPushed) { viewerPushed = false; routing = true; history.back(); setTimeout(() => { routing = false; }, 0); }
  else syncRoute('replace');
  if (cb) cb();
}
let viewerStepped = 0;  // when the last step was made
async function step(d) {
  const n = viewerIdx + d;
  if (!$('.viewer') || n < 0 || n >= vTotal()) return;
  const list = vItems(), from = viewerIdx;
  if (n >= list.length) {  // the last photo loaded so far: the next ones are on their way
    await loadPhotos(false);
    if (!$('.viewer') || vItems() !== list || viewerIdx !== from || n >= list.length) return;
  }
  const quick = performance.now() - viewerStepped < 250;
  viewerStepped = performance.now();
  viewerIdx = n;
  renderViewer(quick);
}
// the parts of the viewer that stay put while the photos change: the arrows, and which photo this is
function viewerFrame() {
  const v = $('.viewer');
  if (!v || !v._count) return;
  const total = vTotal();
  v._prev.disabled = viewerIdx <= 0;
  v._next.disabled = viewerIdx >= total - 1;
  put(v._count, viewerBack ? h('button', { onclick: leaveSimilar, title: 'Back to the photo you came from' }, '‹ Back') : null,
    total > 1 ? h('span', {}, `${viewerBack ? 'Similar photos · ' : ''}${(viewerIdx + 1).toLocaleString()} of ${total.toLocaleString()}`) : null);
}
// One flick is one photo, on a touch screen (addSwipe) or sideways with two fingers on a touchpad.
const wheelSwipe = { at: 0, sum: 0, done: false };
const sideways = (e) => !e.ctrlKey && Math.abs(e.deltaX) > Math.abs(e.deltaY) * 1.5;
function swipeWheel(dx) {
  const now = performance.now();
  if (now - wheelSwipe.at > 180) { wheelSwipe.sum = 0; wheelSwipe.done = false; }
  wheelSwipe.at = now;
  if (wheelSwipe.done) return;  // the rest of the same flick, still gliding
  wheelSwipe.sum += dx;
  if (Math.abs(wheelSwipe.sum) >= 60) { wheelSwipe.done = true; step(wheelSwipe.sum > 0 ? 1 : -1); }
}
function addSwipe(stage) {
  let t0 = null;
  stage.addEventListener('touchstart', (e) => {
    const t = e.touches[0];
    const onControls = e.target.closest('button, .rotate-tools') || (e.target.tagName === 'VIDEO' && t.clientY > e.target.getBoundingClientRect().bottom - 80);
    t0 = e.touches.length === 1 && !onControls && !stage.classList.contains('zoomed') && !(window.visualViewport && visualViewport.scale > 1.05) ? { x: t.clientX, y: t.clientY } : null;
  }, { passive: true });
  stage.addEventListener('touchend', (e) => {
    if (!t0) return;
    const t = e.changedTouches[0], dx = t.clientX - t0.x, dy = t.clientY - t0.y;
    t0 = null;
    if (Math.abs(dx) >= 50 && Math.abs(dx) > Math.abs(dy) * 1.5) step(dx < 0 ? 1 : -1);
  });
  stage.addEventListener('touchcancel', () => { t0 = null; });
  stage.addEventListener('wheel', (e) => {
    if (stage.classList.contains('zoomed') || !sideways(e)) return;
    e.preventDefault();
    swipeWheel(e.deltaX);
  }, { passive: false });
}

// Warm the photos around this one so the next step shows at once (the browser keeps them cached). The previews
// come first, three each way; the full photos of the two neighbours only once they've stopped on a photo.
// Whatever isn't near any more stops loading, so flicking through quickly never waits behind big files.
let viewerPrefetch = new Map(); // address -> picture
let viewerFull = null;          // the full photo on its way for the one on screen
function dropPictures(list) {
  for (const im of list) if (im && !im.complete) { im.onload = null; im.onerror = null; im.src = ''; }
}
async function prefetchNeighbours(settled) {
  const list = vItems(), at = viewerIdx;
  const near = [1, -1, 2, -2, 3, -3].map((d) => list[at + d]).filter(Boolean);
  if (near.some((n) => n.lookup)) await Promise.all(near.map((n) => knowPhoto(n)));
  if (!$('.viewer') || vItems() !== list || viewerIdx !== at) return;
  const photos = near.filter((n) => n.kind === 'photo' && n.thumb);
  const want = photos.map((n) => thumbSrc(n.id, n.thumb, true));
  if (settled) for (const n of [list[at + 1], list[at - 1]]) if (photos.includes(n)) want.push(mediaSrc(n.id, n.thumb));
  dropPictures([...viewerPrefetch].filter(([src]) => !want.includes(src)).map(([, im]) => im));
  viewerPrefetch = new Map(want.map((src) => {
    let im = viewerPrefetch.get(src);
    if (!im) { im = new Image(); im.fetchPriority = 'low'; im.src = src; }
    return [src, im];
  }));
  if (list === S.items && list.length < S.total && at > list.length - 40) { await loadPhotos(false); viewerFrame(); }
}
// A list of faces only knows which photo each face is in: the rest is asked for when the photo is near.
async function knowPhoto(it) {
  if (!it.lookup) return true;
  it.asking = it.asking || api(`/api/photo/${it.id}`).then((d) => {
    for (const k of ['kind', 'thumb', 'filename', 'taken_at', 'width', 'height', 'view_turns']) it[k] = d[k];
    it.lookup = false;
  });
  try { await it.asking; return true; } catch (e) { it.asking = null; return false; }
}

// iPhone Live Photos: the short clip saved with the photo plays over it, then the photo shows again
function addLivePlay(v, it, still) {
  const stage = v.querySelector('.stage');
  if (!stage || stage.querySelector('.live-play')) return;
  let clip = null;
  const stop = () => { if (clip) { clip.remove(); clip = null; } btn.classList.remove('on'); still.style.visibility = ''; };
  const play = () => {
    if (clip) { stop(); return; }
    clip = h('video', { class: 'live-clip', src: `/media/${it.id}/live`, autoplay: true, playsinline: true });
    clip.addEventListener('ended', stop);
    clip.addEventListener('error', () => { stop(); toast('This Live Photo\'s clip can\'t be played here.'); });
    clip.addEventListener('playing', () => { still.style.visibility = 'hidden'; });
    btn.classList.add('on');
    still.after(clip);
  };
  const btn = h('button', { class: 'live-play', onclick: play, title: 'Play the Live Photo (L)', 'aria-label': 'Play the Live Photo' }, h('span', { class: 'live-ring' }), 'LIVE');
  stage.append(btn);
  v.livePlay = play;
}

async function renderViewer(quick) {
  const v = $('.viewer');
  const it = vItems()[viewerIdx];
  if (!v || !it) return;
  const still = () => v.isConnected && vItems()[viewerIdx] === it;
  v.livePlay = null; v._turn = null;
  // the arrows stay where they are while the photo between them changes
  if (!v._main) {
    v._prev = h('button', { class: 'nav prev', onclick: () => step(-1), 'aria-label': 'Previous', title: 'Previous (←)' }, icon('left'));
    v._next = h('button', { class: 'nav next', onclick: () => step(1), 'aria-label': 'Next', title: 'Next (→)' }, icon('right'));
    v._count = h('div', { class: 'vcount', 'aria-live': 'polite' });
    v._stage = h('div', { class: 'stage' });
    v._main = h('div', { class: 'vmain' }, v._stage, v._prev, v._next, v._count,
      h('button', { class: 'close m-only', onclick: closeViewer, 'aria-label': 'Close' }, icon('close')));
    v._info = h('div', { class: 'info' });
    put(v, v._main, v._info);
  }
  viewerFrame();
  if (it.lookup && !await knowPhoto(it) && still()) toast('This photo couldn\'t be opened.');
  if (!still()) return;
  if (/[?&]photo=/.test(location.hash)) syncRoute('replace'); // arrows change the photo without adding Back steps
  const media = it.kind === 'document'
    ? documentStage(it)  // documents.js
    : it.kind === 'video'
    ? h('video', { controls: true, autoplay: true, poster: it.thumb ? thumbSrc(it.id, it.thumb, true) : null })
    : h('img', { src: it.thumb ? thumbSrc(it.id, it.thumb, true) : '', alt: it.filename });
  if (it.kind === 'photo') media.decoding = 'sync';  // no empty moment between two photos
  // a file that can't be opened says so, instead of a broken picture or a player that never starts
  const cantShow = (msg) => { if (media.isConnected) media.replaceWith(h('p', { class: 'vcant' }, msg)); };
  if (it.kind === 'video') {
    playVideo(it, media, () => cantShow('This video can\'t play here. The file may be damaged. You can try opening it from its folder on the drive.'));  // videos.js
  }
  if (it.kind === 'photo') {
    // The 512 px preview shows at once, already at the size the full photo will have (the catalog knows its
    // width and height), so swapping in the full photo only sharpens it instead of making it jump bigger.
    // a photo turned for viewing comes from the server already turned: its width and height swap
    const [pw, ph] = (it.view_turns || 0) % 2 ? [it.height, it.width] : [it.width, it.height];
    if (pw && ph) { media.classList.add('sized'); media.style.setProperty('--w', `${pw}px`); media.style.setProperty('--h', `${ph}px`); }
    // until the preview is there, the small picture from the page behind stands in for it
    if (it.thumb && !media.complete) {
      media.style.background = `url("${thumbSrc(it.id, it.thumb)}") center / contain no-repeat`;
      media.addEventListener('load', () => { media.style.background = ''; }, { once: true });
    }
  }
  // The sharp photo. When it takes a while (a busy drive) the stage says so, and when it doesn't come it is asked for
  // again a few times: a photo never just stays blurry. Resolves once it shows, or once there's nothing more to wait for.
  const showFull = () => new Promise((done) => {
    const note = h('div', { class: 'vsharp', role: 'status' });
    const slow = setTimeout(() => { if (still() && media.isConnected && media.naturalWidth) { put(note, 'Loading the sharp photo…'); v._stage.append(note); } }, 900);
    const over = () => { clearTimeout(slow); note.remove(); done(); };
    const ask = (tries) => {
      const full = new Image();
      full.fetchPriority = 'high';
      viewerFull = full;
      let shown = false;
      const swap = () => { if (shown) return; shown = true; media.src = full.src; over(); };
      full.onload = () => (full.decode ? full.decode() : Promise.resolve()).then(swap, swap);
      full.onerror = () => {
        if (!still() || !media.isConnected || viewerFull !== full) return over();
        if (!it.thumb || (tries >= 3 && !media.naturalWidth)) { cantShow('This photo can\'t be shown. The file may be damaged, or the drive isn\'t connected.'); return over(); }
        if (tries < 3) { setTimeout(() => { if (still() && media.isConnected && viewerFull === full) ask(tries + 1); else over(); }, 500 * 3 ** tries); return; }
        over();
        put(note, 'This is the small copy. The full photo couldn\'t be loaded. ', h('button', { class: 'link', onclick: () => { note.remove(); showFull(); } }, 'Try again'));
        v._stage.append(note);
      };
      full.src = mediaSrc(it.id, it.thumb);
    };
    ask(0);
  });
  dropPictures([viewerFull]);
  dropSimilar();
  viewerFull = null;
  const closeX = () => h('button', { class: 'vclose', onclick: closeViewer, 'aria-label': 'Close', title: 'Close (Esc)' }, icon('close'));
  // the same photo drawn again (a name or tag changed): its details stay, and stay scrolled where they were, until the new ones are here
  const again = v._infoFor === it.id;
  const info = again ? v._info : h('div', { class: 'info' }, h('div', { class: 'vhead' }, h('div', { class: 'muted' }, 'Loading…'), closeX()));
  const stage = h('div', { class: 'stage' }, media);
  const left = v._stage.querySelector('video');
  if (left) { left.removeAttribute('src'); left.load(); }  // a video they left stops loading, and its file is let go
  v._stage.replaceWith(stage); v._stage = stage;
  if (it.kind === 'video') videoSlider(stage, media);
  if (!again) { v._info.replaceWith(info); v._info = info; v._infoFor = it.id; }
  if (it.kind === 'photo') addZoom(stage, media);
  addSwipe(stage);
  if (quick === true) {  // flicking through: the preview now, the rest once they stop on one
    prefetchNeighbours(false);
    await new Promise((r) => setTimeout(r, 160));
    if (!still() || !media.isConnected) return;
  }
  // this photo first: its details, then the sharp photo, and only then the ones around it (the browser asks for six
  // things at a time, so on a busy drive the neighbours used to stand in the way of the photo on screen)
  const asked = guard(() => api(`/api/photo/${it.id}`));
  const sharp = it.kind === 'photo' ? showFull() : Promise.resolve();
  let settled = false;
  const small = () => { if (!settled && still() && media.isConnected) prefetchNeighbours(false); };
  if (it.kind !== 'photo' || media.complete) small(); else media.addEventListener('load', small, { once: true });
  sharp.then(() => { settled = true; if (still() && v._stage === stage) prefetchNeighbours(true); });
  const d = await asked;
  if (!still() || v._stage !== stage) return;  // moved on, or drawn again since
  if (!d) {  // the drive is unplugged, or the photo is gone: don't stay on "Loading…"
    put(info, h('div', { class: 'vhead' }, h('div', {}, 'The details couldn\'t be loaded.'), closeX()),
      h('button', { onclick: () => renderViewer() }, 'Try again'));
    return;
  }
  if (d.live) addLivePlay(v, it, media);
  const byGroup = {};
  for (const t of d.tags) (byGroup[t.grp] = byGroup[t.grp] || []).push(t);
  const org = organizeOn();
  const tagEl = (t) => photoTagChip(it, t, renderViewer, org); // photoedit.js: click renames, ✓ keeps, × removes
  const ageLine = d.ages.length ? d.ages.map((a) => `${a.name} ${a.age}`).join(', ') : null;
  const backTo = again ? infoPlace(info) : null;
  const typing = again && typeof faceTyping === 'function' ? faceTyping(info) : null;  // a name box they're in stays open
  const slower = again ? [...info.querySelectorAll('.similar, .transcript')] : [];  // asked for again below: the old ones hold their place
  put(info, 
    h('div', { class: 'vhead' }, h('h2', { style: { margin: 0 } }, d.date_said ? d.date_said.when : fmtDate(d.taken_at, true)), closeX()),
    h('div', { class: UNCERTAIN.has(d.date_source) ? 'warn small' : 'muted small' }, d.date_said ? `From the folder “${d.date_said.folder}”` : ({ user: 'Date set by family', claude: 'Date estimated by AI' })[d.date_source] || (SOURCE_LABEL[d.date_source] ? `Date from ${SOURCE_LABEL[d.date_source]}` : ''), ' ',
      h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0 }, onclick: () => fixDateDialog([it.id], renderViewer) }, 'Wrong date?')),
    d.days && d.days.length ? h('div', { class: 'vdays' }, h('span', { class: 'small muted' }, 'Days in this video'), d.days.map((x) =>
      h('button', { class: 'tline', title: 'Play from here', onclick: () => { media.goTo(x.at); media.play().catch(() => {}); } }, h('span', { class: 'tt' }, fmtClock(x.at * 1000)), ' ', x.label)))
      : d.other_dates && d.other_dates.length ? h('div', { class: 'small', style: { marginTop: '4px' } }, 'Also from ', d.other_dates.join(' · ')) : null,
    earlyLine(d),
    ageLine ? h('div', { class: 'small', style: { marginTop: '4px' } }, 'Ages: ', ageLine) : null,
    d.last_crop ? h('div', { class: 'small muted', style: { marginTop: '4px' } }, `${d.last_crop.kind === 'rotate' ? 'Turned' : 'Cropped'} in the app ${fmtDate(d.last_crop.made, true)}. `,
      h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0 }, onclick: () => undoCropDialog(it) }, 'Put the original back')) : null,
    aiCopyBox(it, d),
    d.blurry ? h('div', { class: 'small warn', style: { marginTop: '4px' } }, 'Looks blurry. ',
      h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0 }, title: 'Take it off the Blurry list' + (viewerReview === 'blurry' ? ' (key F)' : ''),
        onclick: () => viewerMarkFine(it) }, 'It\'s fine'),
      viewerReview === 'blurry' ? h('span', { class: 'muted' }, ` · ${viewerList.length.toLocaleString()} left on this page`) : null) : null,
    h('dl', {},
      h('dt', {}, 'File'), h('dd', {}, d.filename),
      d.origin && d.origin.orig_path !== d.path ? [h('dt', {}, 'Original'), h('dd', { title: `First recorded ${d.origin.recorded_at}` },
        typeof window.openOriginal === 'function' ? h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0, textAlign: 'left' }, title: 'See the folder it was in', onclick: () => { closeViewer(); window.openOriginal(d.origin.orig_folder || ''); } }, d.origin.orig_path) : d.origin.orig_path)] : null,
      d.archived ? null : h('dt', {}, 'Folder'), d.archived ? null : h('dd', {}, h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0, textAlign: 'left' }, onclick: () => { if (it.kind === 'document') { closeViewerQuiet(); return openDocumentsFor('', null, d.folder); } closeViewer(); resetFilterOnly(); S.f.folder = d.folder; S.q = ''; showLibrary(); } }, d.folder || '(top of drive)')),
      d.event || (org && !d.archived) ? [h('dt', {}, 'Event'), h('dd', {}, d.event ? [d.event.name, d.event.place].filter(Boolean).join(' · ') || eventLabel(d.event) : h('span', { class: 'muted' }, 'None'),
        org && !d.archived ? [' ', h('button', { class: 'link', style: { color: '#8fd3bd', padding: 0 }, onclick: () => changeEventDialog([it.id], d, renderViewer) }, d.event ? 'Change…' : 'Add to an event…')] : null)] : null,
      d.camera_model ? [h('dt', {}, 'Camera'), h('dd', {}, [d.camera_make, d.camera_model].filter(Boolean).join(' '))] : null,
      d.width ? [h('dt', {}, 'Size'), h('dd', {}, `${d.width} × ${d.height} · ${fmtBytes(d.size)}`)] : [h('dt', {}, 'Size'), h('dd', {}, fmtBytes(d.size))],
      d.lat != null ? [h('dt', {}, 'Map location'), h('dd', {}, `${d.lat.toFixed(5)}, ${d.lon.toFixed(5)}`)] : null,
      d.status !== 'ok' && d.status !== 'archived' ? [h('dt', {}, 'Problem'), h('dd', { class: 'bad' }, d.status === 'damaged' ? 'The file is damaged, so it can\'t be shown.' : 'The file isn\'t where it was on the drive.')] : null),
    GROUPS.filter((g) => byGroup[g]).map((g) => h('div', { style: { margin: '8px 0' } }, h('div', { class: 'small muted', title: GROUP_HINTS[g] }, groupName(g)), byGroup[g].map(tagEl))),
    !d.tags.length ? h('div', { class: 'muted small' }, 'No tags yet.') : null,
    it.kind === 'document' && !d.archived ? documentButtons(it) : null,
    org ? h('div', { class: 'row', style: { marginTop: '12px' } },
      h('button', { onclick: () => addTagDialog([it.id], renderViewer) }, 'Add tag'),
      it.kind === 'document' ? null : h('button', { onclick: () => thisIsDialog([it.id], renderViewer) }, 'This is…'),
      it.kind === 'document' || d.archived ? null : h('button', { onclick: () => window.moveToFolder({ ids: [it.id] }, { after: () => { if (vItems()[viewerIdx] === it && $('.viewer')) renderViewer(); } }) }, 'Move to folder…'),
      d.can_sharpen && d.status !== 'damaged' && !d.sharper_copies.length ? h('button', { onclick: () => sharpenFlow([it.id], renderViewer) }, 'Make a sharper copy') : null,
      typeof window.hideFlow === 'function' ? h('button', { title: `Lock this ${it.kind === 'document' ? 'document' : 'photo'} so only you can open it`, onclick: () => window.hideFlow([it.id], (ids) => viewerGone(it, ids), { done: gridBack() }) }, withIcon('lock', 'Hide…')) : null,
      d.archived ? null : d.part_of ? h('span', { class: 'small muted' }, 'It can\'t be removed here. ', infoTip(`This is one file of ${d.part_of}, which stops working without it.${/DVD|disc/.test(d.part_of) ? ' When the whole DVD is on your drive twice, Duplicates offers to remove the extra one.' : ''}`))
        : h('button', { class: 'danger', onclick: () => viewerDelete(it) }, 'Archive or delete…'))
      : null,
    org && it.kind !== 'document' ? priorityPicker(it, d) : null,
    d.archived ? h('div', { class: 'archived-note' },
      h('div', {}, h('span', { class: 'badge grey' }, 'Archived'), ` ${fmtDate(d.archived_at, true)}`),
      h('div', { class: 'small muted' }, `It was in ${d.archived_from}. Archived photos don't show in searches or on the Photos tab.`),
      h('div', { class: 'row', style: { marginTop: '6px' } },
        h('button', { onclick: () => viewerRestore(it) }, 'Put back'),
        h('button', { class: 'danger', onclick: () => viewerDelete(it, true) }, 'Delete for good…'))) : null,
    h('div', { class: 'vstories', style: { marginTop: '16px' } },
      h('div', { class: 'small muted' }, 'Stories'),
      d.stories.length ? d.stories.map((s) => h('div', { style: { background: '#262624', borderRadius: '8px', padding: '8px 10px', margin: '6px 0' } },
        h('div', { class: 'small muted' }, storyAbout(s, d), s.author ? ` · ${s.author}` : ''),
        s.title ? h('b', {}, s.title) : null,
        h('div', { style: { whiteSpace: 'pre-wrap' } }, s.body),
        org ? h('div', { class: 'row' },
          h('button', { class: 'link', style: { color: '#8fd3bd' }, onclick: () => storyDialog(d, renderViewer, s) }, 'Edit'),
          h('button', { class: 'link', style: { color: '#8fd3bd' }, onclick: async () => {
            if (confirm('Delete this story?') && await guard(() => api('/api/stories/delete', { id: s.id }))) renderViewer();
          } }, 'Delete')) : null))
        : null,
      org ? h('button', { style: { marginTop: '6px' }, onclick: () => storyDialog(d, renderViewer) }, 'Add a story') : null),
    d.dupes.length ? h('div', { style: { marginTop: '14px' } }, h('div', { class: 'small muted' }, 'Exact copies'), d.dupes.map((x) => h('div', { class: 'small' }, x.path))) : null);
  if (it.kind === 'photo' && org && !d.archived && d.status !== 'damaged') addRotate(v, it, media, d);
  if (typeof viewerFaces === 'function' && it.kind === 'photo') viewerFaces(it, d, info, media, typing);
  if (typeof viewerPets === 'function' && it.kind === 'photo') viewerPets(it, d, info, media, typing);
  add(info, slower);
  if (backTo) backTo();
  if (typing) faceTypingOn(info, typing);
  if (it.kind === 'photo') sharp.then(() => { if (still() && v._stage === stage) similarPanel(it, info); });
  if (it.kind === 'video') {
    const tb = await transcriptBox(it, media);
    if (!still() || v._stage !== stage) return;
    const old = info.querySelector('.transcript');
    if (old && tb) old.replaceWith(tb); else if (old) old.remove(); else if (tb) add(info, tb);
  }
}
// Where the details are scrolled to. The answer puts them back there after they were filled again: the first face in view
// lands on the same spot, also when a new name above it made the list of tags a line longer.
function infoPlace(info) {
  const top = info.scrollTop, edge = info.getBoundingClientRect().top;
  const seen = [...info.querySelectorAll('.vface')].find((el) => el.getClientRects().length && el.getBoundingClientRect().top >= edge);
  const id = seen && seen.dataset.face, was = seen && seen.getBoundingClientRect().top;
  return () => {
    info.scrollTop = top;
    const now = top && id ? info.querySelector(`.vface[data-face="${id}"]`) : null;
    if (now && now.getClientRects().length) info.scrollTop += now.getBoundingClientRect().top - was;
  };
}

// Similar photos: the ones with the most in common (date, place, names, tags, event and look; similar.py), archived ones last.
const similarTitle = () => h('div', { class: 'small muted' }, 'Similar photos ', infoTip('These have the most in common with this photo: the date, place, names, tags and how they look. Archived photos come last.'));
const similarWhy = (x) => (x.why || []).join(' · ');
let similarAsk = null;  // only the photo on screen is asked about: the ones they already left would stand in its way
function dropSimilar() { if (similarAsk) similarAsk.abort(); similarAsk = null; }
async function similarPanel(it, info) {
  let box = info.querySelector('.similar');  // drawn again: the ones found before stay until the answer is here
  if (!box) add(info, box = h('div', { class: 'similar' }, similarTitle(), h('div', { class: 'small muted' }, 'Looking…')));
  const ask = similarAsk = new AbortController();
  const r = await api(`/api/similar/${it.id}?n=10`, undefined, undefined, ask.signal).catch(() => null);
  if (!box.isConnected || similarAsk !== ask || vItems()[viewerIdx] !== it) return;
  if (!r || !r.items.length) { put(box, similarTitle(), h('div', { class: 'small muted' }, 'No similar photos yet.')); return; }
  const list = r.items;
  put(box, similarTitle(),
    organizeOn() && list.some((x) => !x.archived) ? h('button', { class: 'similar-move', onclick: () => pickSimilar(it, list) }, 'Move these to a folder…') : null,
    h('div', { class: 'similar-grid' }, list.map((x, k) => h('button', {
      class: 'similar-tile', title: `${x.filename} · ${fmtDate(x.taken_at)}${similarWhy(x) ? ` · ${similarWhy(x)}` : ''}`,
      onclick: () => openSimilar(it, list, k),
    }, x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy' }) : h('span', {}, x.filename),
    x.archived ? h('span', { class: 'similar-archived', title: 'In the Archive' }, 'Archived') : null,
    h('span', { class: 'similar-pct' }, `${x.closeness}%`)))));
}

// Photos that go into one folder together: the same day, the same event and look-alikes are ticked to begin with
function pickSimilar(it, list) {
  const all = [it, ...list.filter((x) => !x.archived && x.kind !== 'document')], on = new Set(all.filter((x) => x === it || x.together).map((x) => x.id));
  let go;
  const say = () => { go.textContent = `Select a folder for ${on.size}…`; go.disabled = !on.size; };
  modal('Which of these belong together?', h('div', { class: 'similar-pick' }, all.map((x) => h('label', {}, h('input', { type: 'checkbox', checked: on.has(x.id), 'aria-label': x.filename, onchange: (e) => { if (e.target.checked) on.add(x.id); else on.delete(x.id); say(); } }),
    x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: '' }) : h('span', {}, x.filename),
    h('span', { class: 'small muted' }, x === it ? 'This photo' : similarWhy(x))))),
  (close) => [h('button', { onclick: close }, 'Cancel'), go = h('button', { class: 'primary', onclick: () => { close(); window.moveToFolder({ ids: [...on] }); } })], 'wide');
  say();
}

// Rotate: a turn is remembered straight away for viewing (2.3, the family asked for it): the catalog keeps it
// and the preview is made again turned, so the photo shows the right way up everywhere from then on. The
// file itself only changes when "Save rotation to the file" is pressed; the original is copied to
// _PhotoLibrary/backups and "Put the original back" undoes it, like a crop.
const JPG_NOTE = 'This iPhone photo becomes a high-quality JPG in the same folder, because the app can\'t save its format (HEIC). Its date, tags and stories stay with it.';
let viewerTurns = 0;   // turns shown on screen on top of the picture as it was loaded
function addRotate(v, it, media, d) {
  const stage = v.querySelector('.stage');
  if (!stage || stage.querySelector('.rotate-tools')) return;
  viewerTurns = 0;  // the picture just loaded already has every remembered turn
  let base = d.view_turns || 0;   // what the server has remembered
  const saved = base;             // what the picture on screen was loaded with
  const bar = h('div', { class: 'rotate-tools' });
  const total = () => (((saved + viewerTurns) % 4) + 4) % 4;
  const show = () => {
    const t = ((viewerTurns % 4) + 4) % 4;
    media.style.transform = t ? `rotate(${t * 90}deg)` : '';
    media.classList.toggle('turned', t % 2 === 1);
    const all = total();
    put(bar,
      h('div', { class: 'photo-tools' },
        h('button', { title: 'Turn left (Shift+R)', 'aria-label': 'Turn left', onclick: () => turn(-1) }, icon('turnleft')),
        h('button', { title: 'Turn right (R)', 'aria-label': 'Turn right', onclick: () => turn(1) }, icon('turnright')),
        d.can_crop ? h('button', { class: 'tool-crop', title: 'Crop this photo', 'aria-label': 'Crop…', onclick: () => {
          if (total()) { toast('You turned this photo. Press Save the turn first, then crop it.'); return; }
          cropDialog(it, d);
        } }, icon('crop'), h('span', {}, 'Crop…')) : null),
      all ? [h('span', { class: 'small rotate-note', title: 'The app remembers this turn. The photo\'s file hasn\'t changed.' }, 'Turned in this app'),
        d.can_crop ? h('button', { class: 'primary', title: 'Other apps then show the photo this way too', onclick: (e) => save(e.currentTarget, all) }, 'Save the turn') : null] : null);
  };
  let queue = Promise.resolve();   // one save at a time, in the order the turns were made
  const remember = () => { queue = queue.then(async () => {
    const want = total();
    if (want === base) return;
    const r = await apiQuiet('/api/view-turn', { id: it.id, turns: want });
    if (!r) return;
    base = r.view_turns;
    it.thumb = r.thumb; it.view_turns = r.view_turns;  // the grid and lists show the turned preview
    d.view_turns = r.view_turns;
    swapThumbs(it.id, r.thumb);  // tiles already on the page behind the viewer, too
  }); };
  const turn = (k) => { viewerTurns += k; show(); remember(); };
  const save = (btn, t) => {
    if (!d.crop_makes_jpg) { saveNow(btn, t); return; }
    modal('Save the turned photo as a JPG?', h('div', {}, h('p', {}, JPG_NOTE),
      h('p', { class: 'small muted' }, 'The original is kept, and you can put it back.'), copyLine([it.id])),
    (close) => [h('button', { onclick: close }, 'Cancel'),
      h('button', { class: 'primary', onclick: async (e) => { await saveNow(e.currentTarget, t); close(); } }, 'Save as a JPG')]);
  };
  const saveNow = async (btn, t) => {
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/rotate', { id: it.id, turns: t, confirm: true })));
    if (!r) return;
    viewerTurns = 0;
    if (r.thumb) it.thumb = r.thumb;
    it.view_turns = 0;
    if (r.width) { it.width = r.width; it.height = r.height; }
    if (r.filename) { it.filename = r.filename; it.path = r.path; }  // a HEIC became a JPG
    BUST[it.id] = Date.now().toString(36);
    swapThumbs(it.id, it.thumb);
    toast('The turn is saved.');
    renderViewer();
  };
  v._turn = turn;
  show();
  add(stage, bar);
}

// ---------------------------------------------------------------- zoom with the mouse wheel
// Wheel up zooms in towards the pointer, wheel down zooms back out; drag moves a zoomed photo around and a
// double-click (or key 0) fits it again. Uses the CSS scale/translate properties, so it stacks with a turn
// (which sets transform) instead of undoing it. A new photo starts fitted.
const ZOOM_MAX = 8;
function addZoom(stage, media) {
  if (!stage || !media) return;
  let s = 1, tx = 0, ty = 0;
  const show = () => {
    media.style.scale = s === 1 ? '' : String(s);
    media.style.translate = s === 1 ? '' : `${tx}px ${ty}px`;
    stage.classList.toggle('zoomed', s > 1);
  };
  // keep the photo covering its side of the screen: no dragging it off into the dark
  const clamp = () => {
    const sw = stage.clientWidth, sh = stage.clientHeight;
    const w = media.offsetWidth * s, hgt = media.offsetHeight * s;
    const mx = Math.max(0, (w - sw) / 2), my = Math.max(0, (hgt - sh) / 2);
    tx = Math.min(mx, Math.max(-mx, tx)); ty = Math.min(my, Math.max(-my, ty));
  };
  const zoomTo = (ns, cx, cy) => {
    ns = Math.min(ZOOM_MAX, Math.max(1, ns));
    if (ns === s) return;
    if (ns === 1) { s = 1; tx = 0; ty = 0; show(); return; }
    // the point of the photo under the pointer stays under the pointer
    const r = media.getBoundingClientRect();
    const mx = cx - (r.left + r.width / 2), my = cy - (r.top + r.height / 2);
    tx += mx * (1 - ns / s); ty += my * (1 - ns / s);
    s = ns; clamp(); show();
  };
  stage.addEventListener('wheel', (e) => {
    if (e.target.closest('button, .rotate-tools, .crop-box, video')) return;
    e.preventDefault();
    if (s === 1 && sideways(e)) return;  // a swipe to the next photo (addSwipe)
    const px = e.deltaY * (e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? 400 : 1);
    // a mouse notch (about 100) is a 25% step; a trackpad's small steps and pinch (Ctrl) zoom smoothly
    zoomTo(s * Math.exp(-Math.max(-100, Math.min(100, px)) * (e.ctrlKey ? 0.01 : 0.00223)), e.clientX, e.clientY);
  }, { passive: false });
  let drag = null;
  media.addEventListener('pointerdown', (e) => {
    if (s === 1 || e.button !== 0) return;
    e.preventDefault();
    drag = { x: e.clientX - tx, y: e.clientY - ty };
    media.setPointerCapture(e.pointerId);
    stage.classList.add('dragging');
  });
  media.addEventListener('pointermove', (e) => {
    if (!drag) return;
    tx = e.clientX - drag.x; ty = e.clientY - drag.y; clamp(); show();
  });
  const end = () => { drag = null; stage.classList.remove('dragging'); };
  media.addEventListener('pointerup', end);
  media.addEventListener('pointercancel', end);
  media.addEventListener('dragstart', (e) => { if (s > 1) e.preventDefault(); });
  media.addEventListener('dblclick', (e) => { if (s > 1) zoomTo(1); else zoomTo(2.5, e.clientX, e.clientY); });
  stage._zoomReset = () => zoomTo(1);
  stage._zoomBy = (f) => { const r = stage.getBoundingClientRect(); zoomTo(s * f, r.left + r.width / 2, r.top + r.height / 2); };
}

// ---------------------------------------------------------------- crop by hand
function cropDialog(it, d, start) {
  // the box is in fractions of the upright picture: [left, top, right, bottom]
  let box = start ? start.slice() : [0.05, 0.05, 0.95, 0.95];
  const img = h('img', { class: 'crop-img', alt: it.filename, draggable: 'false' });
  const rect = h('div', { class: 'crop-rect' }, ['nw', 'ne', 'sw', 'se', 'n', 's', 'e', 'w'].map((k) => h('span', { class: `crop-h ${k}`, 'data-h': k })));
  const stage = h('div', { class: 'crop-stage' }, img, rect);
  const sizeNote = h('div', { class: 'small muted crop-size' });
  const place = () => {
    const [l, t, r, b] = box;
    Object.assign(rect.style, { left: `${l * 100}%`, top: `${t * 100}%`, width: `${(r - l) * 100}%`, height: `${(b - t) * 100}%` });
    const W = img.naturalWidth || d.width || 0, H = img.naturalHeight || d.height || 0;
    if (W) sizeNote.textContent = `New size about ${Math.round((r - l) * W)} × ${Math.round((b - t) * H)} pixels (now ${W} × ${H}).`;
  };
  img.addEventListener('load', place);
  img.src = mediaSrc(it.id, it.thumb);
  let drag = null;
  let fresh = !start;  // nothing cut yet: a drag anywhere draws the box; afterwards a drag inside it moves it
  const at = (e) => { const r = stage.getBoundingClientRect(); return [Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), Math.min(1, Math.max(0, (e.clientY - r.top) / r.height))]; };
  stage.addEventListener('pointerdown', (e) => {
    e.preventDefault();
    const p = at(e);
    const hnd = e.target.dataset && e.target.dataset.h;
    const box0 = box.slice();
    if (hnd) drag = { mode: hnd };
    else if (e.target === rect && !fresh) drag = { mode: 'move', from: p, start: box.slice() };
    else { box = [p[0], p[1], p[0], p[1]]; drag = { mode: 'se', undo: box0 }; }
    stage.setPointerCapture(e.pointerId);
    stage.classList.add('cropping');  // the lines that help to line things up
  });
  stage.addEventListener('pointermove', (e) => {
    if (!drag) return;
    const [x, y] = at(e);
    const MIN = 0.02;
    let [l, t, r, b] = box;
    if (drag.mode === 'move') {
      const w = drag.start[2] - drag.start[0], hgt = drag.start[3] - drag.start[1];
      l = Math.min(1 - w, Math.max(0, drag.start[0] + x - drag.from[0])); t = Math.min(1 - hgt, Math.max(0, drag.start[1] + y - drag.from[1]));
      r = l + w; b = t + hgt;
    } else {
      if (drag.mode.includes('w')) l = Math.min(x, r - MIN);
      if (drag.mode.includes('e')) r = Math.max(x, l + MIN);
      if (drag.mode.includes('n')) t = Math.min(y, b - MIN);
      if (drag.mode.includes('s')) b = Math.max(y, t + MIN);
    }
    box = [l, t, r, b];
    place();
  });
  const end = () => {
    if (!drag) return;
    stage.classList.remove('cropping');
    // a click without a drag isn't a new box
    if (drag.undo && (box[2] - box[0] < 0.02 || box[3] - box[1] < 0.02)) { box = drag.undo; place(); } else fresh = false;
    drag = null;
  };
  stage.addEventListener('pointerup', end);
  stage.addEventListener('pointercancel', end);
  const close = modal('Crop this photo', h('div', { class: 'crop' },
    h('p', { class: 'small muted', style: { marginTop: 0 } }, 'Draw a box around the part to keep, or pull its corners. The dark part is cut off.'),
    h('div', { class: 'crop-mat' }, stage), sizeNote),
  (closeIt) => [h('button', { class: 'crop-reset', title: 'Back to the whole photo', onclick: () => { box = [0, 0, 1, 1]; fresh = true; place(); } }, icon('turnleft'), 'Reset'),
    h('button', { onclick: closeIt }, 'Cancel'),
    h('button', { class: 'primary', onclick: () => {
      if (box[2] - box[0] > 0.995 && box[3] - box[1] > 0.995) { toast('Move a corner or edge in first.'); return; }
      closeIt(); confirmCrop(it, d, img, box);
    } }, 'Next: check it')]);
  return close;
}

function confirmCrop(it, d, img, box) {
  const W = img.naturalWidth, H = img.naturalHeight;
  const sw = Math.max(1, Math.round((box[2] - box[0]) * W)), sh = Math.max(1, Math.round((box[3] - box[1]) * H));
  const after = h('canvas', { class: 'crop-after' });
  const scale = Math.min(1, 900 / Math.max(sw, sh));
  after.width = Math.round(sw * scale); after.height = Math.round(sh * scale);
  after.getContext('2d').drawImage(img, Math.round(box[0] * W), Math.round(box[1] * H), sw, sh, 0, 0, after.width, after.height);
  const before = h('div', { class: 'crop-stage small-stage' }, h('img', { class: 'crop-img', src: img.src, alt: '' }),
    h('div', { class: 'crop-rect still', style: { left: `${box[0] * 100}%`, top: `${box[1] * 100}%`, width: `${(box[2] - box[0]) * 100}%`, height: `${(box[3] - box[1]) * 100}%` } }));
  const sure = h('input', { type: 'checkbox' });
  let go;
  sure.addEventListener('change', () => { go.disabled = !sure.checked; });
  modal('Is this crop right?', h('div', { class: 'crop' },
    h('div', { class: 'crop-compare' },
      h('figure', {}, before, h('figcaption', { class: 'small muted' }, 'Before')),
      h('figure', {}, after, h('figcaption', { class: 'small muted' }, `After (${sw} × ${sh})`))),
    h('p', {}, 'This changes the photo on the drive. The original is kept, and you can put it back.'),
    d.crop_makes_jpg ? h('p', { class: 'crop-jpg' }, JPG_NOTE) : null,
    copyLine([it.id]),
    h('label', { class: 'crop-sure' }, sure, ' The new picture looks right')),
  (close) => [h('button', { onclick: () => { close(); cropDialog(it, d, box); } }, 'Back'),
    go = h('button', { class: 'primary', disabled: true, onclick: async () => {
      go.disabled = true;
      const r = await guard(() => api('/api/crop', { id: it.id, box, confirm: true }));
      if (!r) { go.disabled = false; return; }
      close();
      if (r.filename) { it.filename = r.filename; it.path = r.path; }
      BUST[it.id] = Date.now().toString(36);
      toast('Cropped. A backup of the original is kept.');
      renderViewer();
    } }, 'Crop the photo')]);
}

function undoCropDialog(it) {
  modal('Put the original back?', h('p', {}, 'The photo goes back to how it was before you cropped or turned it.'),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
      const r = await guard(() => api('/api/crop/undo', { id: it.id }));
      if (!r) return;
      close();
      if (r.filename) { it.filename = r.filename; it.path = r.path; }
      BUST[it.id] = Date.now().toString(36);
      toast('The original is back.');
      renderViewer();
    } }, 'Put it back')]);
}

function storyAbout(s, d) {
  if (s.target === 'photo') return 'This photo';
  if (s.target === 'event') return d && d.event && d.event.name ? `Event: ${d.event.name}` : 'This event';
  if (s.target === 'person') return `About ${s.target_key}`;
  return `About ${s.target_key}`;
}

function storyDialog(d, after, existing) {
  // d: photo detail, or {event: {...}} for an event card
  const opts = [];
  if (d.id) opts.push(['photo', d.path, 'Just this photo']);
  if (d.event) opts.push(['event', String(d.event.id), `The whole event${d.event.name ? ': ' + d.event.name : ''} (${plural(d.event.photo_count, 'item')})`]);
  for (const t of (d.tags || [])) {
    if (t.status === 'rejected') continue;
    if (t.grp === 'People') opts.push(['person', t.name, `${t.name} (shows on every photo of them)`]);
    if (t.grp === 'Places') { const n = t.name.split('/').pop(); opts.push(['place', n, `${n} (shows on every photo there)`]); }
  }
  const target = h('select', {}, opts.map(([t, k, l], i) => h('option', { value: i, selected: existing && existing.target === t && existing.target_key === k }, l)));
  if (existing) target.disabled = true;
  const title = h('input', { type: 'text', value: existing ? existing.title || '' : '', placeholder: 'Optional title, such as Visiting Grandma, summer 1994' });
  const body = h('textarea', { rows: 6, placeholder: 'Such as We flew out to see Grandma and stayed for a week. She taught us to make pie.' });
  body.value = existing ? existing.body : '';
  const author = h('input', { type: 'text', value: existing ? existing.author || '' : (localStorage.getItem('fp-author') || ''), placeholder: 'Your name' });
  modal(existing ? 'Edit story' : 'Add a story', h('div', {},
    h('label', {}, 'This story is about'), target, h('label', {}, 'Title'), title, h('label', {}, 'Story'), body, h('label', {}, 'Written by'), author,
    h('p', { class: 'small muted' }, 'Search for any word in the story to find these photos. Ctrl+Enter saves.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    const [t, k] = existing ? [existing.target, existing.target_key] : opts[Number(target.value)];
    localStorage.setItem('fp-author', author.value);
    const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/stories', { id: existing ? existing.id : null, target: t, key: k, title: title.value, body: body.value, author: author.value })));
    if (r) { close(); toast('Story saved.'); if (after) after(); }
  } }, 'Save')], 'sticky');  // a stray click beside the box must not lose the story
}

// ---------------------------------------------------------------- events
async function viewEvents(v) {
  const status = h('select', {}, [['', 'All events'], ['untagged', 'No name yet'], ['review', 'Needs a check'], ['tagged', 'Named by AI'], ['confirmed', 'Confirmed']].map(([k, l]) => h('option', { value: k }, l)));
  if (S.eventsStatus) { status.value = S.eventsStatus; S.eventsStatus = null; }  // Manage's "Events" step
  const box = h('div', { class: 'events' }, h('div', { class: 'muted' }, 'Loading…'));
  const split = splitEvents({ reload: () => load(), unnamed: () => { status.value = 'untagged'; load(); box.scrollIntoView({ block: 'center' }); } });
  put(v, h('main', { class: 'content' },
    h('div', { class: 'row' }, h('h2', { style: { margin: 0 } }, 'Events'), infoTip('An event is a group of photos from the same folder, taken close together. Name it yourself, or let AI tags suggest a name.'), status),
    h('div', { style: { height: '12px' } }), split.el, box));
  const load = async () => {
    const asked = status.value;
    const r = await guard(() => api('/api/events' + (asked ? `?status=${asked}` : '')));
    await Promise.race([split.ready, new Promise((ok) => { setTimeout(ok, 1000); })]);  // both come in at once, so nothing moves under the mouse
    if (!r || asked !== status.value) return;
    put(box);
    if (!r.events.length) add(box, h('div', { class: 'empty' }, 'No events here.'));
    for (const e of r.events.slice(0, 600)) add(box, eventCard(e, load));
  };
  status.addEventListener('change', load);
  load();
}

const EVENT_STATUS = { untagged: ['No name yet', ' grey'], review: ['Needs a check', ' warnb'], tagged: ['Named by AI', ''], confirmed: ['Confirmed', ' ok'] };

function eventCard(e, reload) {
  const open = () => { resetFilterOnly(); S.f.event = e.id; S.q = ''; S.view = 'photos'; showLibrary(); };
  const [statusText, statusCls] = EVENT_STATUS[e.status] || [e.status, ''];
  const body = h('div', { class: 'body' });
  const showView = () => put(body,
    h('div', { class: 'row' }, h('b', { class: 'ev-name' }, eventTitle(e)), h('span', { class: 'spacer' }), h('span', { class: 'badge' + statusCls }, statusText)),
    e.place ? h('div', { class: 'small' }, e.place.split('/').join(' › ')) : null,
    h('div', { class: 'small muted' }, `${e.start_at ? fmtDate(e.start_at) : 'Unknown date'}${e.end_at && e.end_at.slice(0, 10) !== (e.start_at || '').slice(0, 10) ? ' – ' + fmtDate(e.end_at) : ''} · ${e.photo_count} ${e.photo_count === 1 ? 'item' : 'items'}`),
    h('div', { class: 'small muted ev-folder', title: e.folder }, e.folder || '(top of drive)'),
    h('div', { class: 'row', style: { marginTop: '4px' } },
      h('button', { onclick: open }, 'View photos'),
      h('button', { onclick: showEdit }, e.status === 'confirmed' ? 'Edit' : 'Name it'),
      h('button', { class: 'link', onclick: () => storyDialog({ event: e }, reload) }, 'Add story')));
  function showEdit() {
    const name = h('input', { type: 'text', value: e.name || '', placeholder: 'Event name, such as 2005 Lake Tahoe Trip' });
    const place = h('input', { type: 'text', value: e.place || '', placeholder: 'Place, such as USA/California/Lake Tahoe' });
    const save = h('button', { class: 'primary', onclick: async () => {
      if (await busy(save, 'Saving…', () => guard(() => api('/api/events', { id: e.id, name: name.value, place: place.value })))) {
        Object.assign(e, { name: name.value.trim() || null, place: place.value.trim() || null, status: 'confirmed' });
        toast('Saved.'); S.tagsCache = null; showView();
      }
    } }, 'Save');
    enterPresses(save, name, place);
    put(body,
      h('label', { class: 'small muted' }, 'Event name'), name,
      h('label', { class: 'small muted' }, 'Place (country/state/town)'), place,
      h('div', { class: 'row' },
        h('button', { onclick: showView }, 'Cancel'), save));
    name.focus();
  }
  showView();
  return h('div', { class: 'event' },
    e.cover_id ? h('img', { src: `/thumb/${e.cover_id}?s=l`, alt: '', onclick: open, loading: 'lazy' }) : h('div', { class: 'ev-nocover', onclick: open }, icon('document')),
    body);
}

// ---------------------------------------------------------------- review
const GROUP_WORDS = { People: 'Name', Pets: 'Pet', Places: 'Place', Events: 'Event', Activities: 'Activity', Things: 'Thing', Setting: 'Setting', Keywords: 'Keyword' };
let reviewFilter = '';

function setReviewCount(n) {
  if (S.lib) S.lib.stats.review = n;
  const el = $('#review-count');
  if (el) { el.textContent = n ? n.toLocaleString() : ''; el.hidden = !n; }
  if (window.redrawGuide) window.redrawGuide();  // the bar above the page counts down with every answer
}

async function viewReview(v) {
  const r = await guard(() => api('/api/review' + (reviewFilter ? `?grp=${encodeURIComponent(reviewFilter)}` : '')));
  if (!r) return;
  setReviewCount(r.total);
  const filter = h('select', { 'aria-label': 'Show' },
    h('option', { value: '' }, `Everything (${r.total.toLocaleString()})`),
    GROUPS.filter((g) => r.by_group[g]).map((g) => h('option', { value: g, selected: reviewFilter === g }, `${groupName(g)} (${r.by_group[g].toLocaleString()})`)));
  filter.addEventListener('change', () => { reviewFilter = filter.value; syncRoute(); viewReview(v); });

  const decide = async (decisions) => {
    const res = await guard(() => api('/api/review', { decisions }));
    if (res) setReviewCount(res.remaining);
    return res;
  };

  // a card with nothing left goes away; after the last one the page is drawn again: the next cards, or what to do next
  const cards = h('div', {});
  const cardDone = (card) => {
    card.classList.add('rv-gone');
    setTimeout(() => {
      card.remove();
      if (cards.isConnected && S.view === 'review' && !cards.children.length) viewReview(v);
    }, 250);
  };

  const groupCard = (g) => {
    let left = g.count;
    const isEvent = g.grp === 'Events';
    const countEl = h('span', { class: 'muted' });
    const tiles = h('div', { class: 'rv-tiles' });
    const card = h('section', { class: 'panel rv-group' });
    // what the card shows right now: the bulk buttons only ever act on these photos
    const shownItems = () => g.items.filter((x) => { const el = tileOf.get(x); return el && el.parentNode === tiles && !el.classList.contains('rv-gone'); });
    const yesAll = h('button', { class: 'rv-yes' });
    const noAll = h('button', { class: 'rv-no' });
    const everyBtn = h('button', { class: 'link small' });
    const moreNote = h('div', { class: 'small muted rv-more' });
    // picking photos on the card: tick the wrong ones, Remove selected, then Keep the rest (two clicks)
    const selected = new Set();
    let lastPick = null;
    let followUp = null; // after a decision on the picked photos: {accept, n} offers the opposite for the rest
    const selBar = h('div', { class: 'rv-selbar', role: 'toolbar', 'aria-label': `Select photos on the "${g.name}" card` });
    const picked = () => shownItems().filter((x) => selected.has(x));
    const sync = () => {
      const n = shownItems().length;
      countEl.textContent = left > n && n ? `Showing ${n.toLocaleString()} of ${plural(left, 'photo')}` : plural(left, 'photo');
      const these = n === 1 ? 'this photo' : `these ${n.toLocaleString()}`;
      put(yesAll, withIcon('check', isEvent ? (n === 1 ? 'It belongs' : `All ${n.toLocaleString()} belong`) : `Keep on ${these}`));
      put(noAll, withIcon('close', isEvent ? (n === 1 ? 'It doesn\'t belong' : `None of these ${n.toLocaleString()}`) : `Remove from ${these}`));
      yesAll.title = isEvent ? `Keep the ${plural(n, 'photo')} shown here in "${g.name}". Photos not shown yet aren't changed.`
        : `Keep "${short}" on the ${plural(n, 'photo')} shown here. Photos not shown yet aren't changed.`;
      noAll.title = isEvent ? `Take the ${plural(n, 'photo')} shown here out of "${g.name}". Photos not shown yet aren't changed.`
        : `Remove "${short}" from the ${plural(n, 'photo')} shown here. Photos not shown yet aren't changed.`;
      yesAll.hidden = noAll.hidden = !n;
      // deciding for photos nobody has looked at is possible, but only on purpose, with the real number
      everyBtn.hidden = !(left > n);
      everyBtn.textContent = `Decide for all ${plural(left, 'photo')}…`;
      everyBtn.title = `Keep or remove it on every one of the ${plural(left, 'photo')}, including the ones not shown yet. Asks first.`;
      moreNote.textContent = left > n ? 'The next photos show up here once these are done.' : '';
      syncSel();
    };
    const syncSel = () => {
      const shown = shownItems();
      [...selected].forEach((x) => { if (!shown.includes(x)) selected.delete(x); });
      const k = selected.size;
      shown.forEach((x) => {
        const el = tileOf.get(x);
        if (!el) return;
        el.classList.toggle('rv-sel', selected.has(x));
        const box = el.querySelector('.rv-pick input');
        if (box) box.checked = selected.has(x);
      });
      card.classList.toggle('rv-picking', k > 0);
      const what = isEvent ? `"${g.name}"` : `"${short}"`;
      const sel = (label, fn, cls, title) => h('button', { class: cls || 'link small', title, onclick: (e) => fn(e.currentTarget) }, label);
      const renameBtn = sel(k ? `Rename for the ${k.toLocaleString()} selected…` : 'Rename…', () => renameDialog(), 'small',
        `Change the suggestion ${what} to another name or kind of tag, on ${k ? 'the selected photos' : 'every photo it\'s waiting on'}`);
      if (!shown.length) { put(selBar); return; }
      if (k) {
        followUp = null;
        put(selBar,
          h('b', { class: 'rv-selcount', 'aria-live': 'polite' }, `${k.toLocaleString()} of ${shown.length.toLocaleString()} selected`),
          sel(withIcon('check', isEvent ? 'Selected ones belong' : 'Keep selected'), (b) => batch(true, b, picked()), 'rv-yes small',
            isEvent ? `Keep the selected photos in "${g.name}"` : `Keep "${short}" on the selected photos`),
          sel(withIcon('close', isEvent ? 'Selected ones don\'t belong' : 'Remove selected'), (b) => batch(false, b, picked()), 'rv-no small',
            isEvent ? `Take the selected photos out of "${g.name}" (Delete key)` : `Remove "${short}" from the selected photos (Delete key)`),
          renameBtn,
          h('span', { class: 'spacer' }),
          sel('Select all', () => { shown.forEach((x) => selected.add(x)); syncSel(); }, null, 'Select every photo on this card (Ctrl+A)'),
          sel('Select the others instead', () => { shown.forEach((x) => (selected.has(x) ? selected.delete(x) : selected.add(x))); syncSel(); }, null,
            'Select the ones that aren\'t selected, and the other way round'),
          sel('Unselect all', () => { selected.clear(); syncSel(); }, null, 'Unselect them all (Esc)'));
        return;
      }
      if (followUp) {
        const m = shown.length;
        const fu = followUp;
        put(selBar,
          h('span', { class: 'rv-selcount' }, 'And the rest?'),
          sel(fu.accept ? withIcon('close', isEvent ? `The other ${m.toLocaleString()} don't belong` : `Remove from the other ${m.toLocaleString()} here`)
            : withIcon('check', isEvent ? `The other ${m.toLocaleString()} belong` : `Keep on the other ${m.toLocaleString()} here`),
          (b) => batch(!fu.accept, b, shownItems()), fu.accept ? 'rv-no small rv-rest' : 'rv-yes small rv-rest',
          `Decide the opposite for the ${plural(m, 'photo')} still on this card`),
          sel('Not now', () => { followUp = null; syncSel(); }));
        return;
      }
      put(selBar,
        h('span', { class: 'small muted' }, 'Some right, some wrong? Tick the wrong ones, then press Remove selected.'),
        h('span', { class: 'spacer' }),
        sel('Select all', () => { shown.forEach((x) => selected.add(x)); syncSel(); }, null, 'Select every photo on this card (Ctrl+A)'),
        renameBtn);
    };
    // Shift picks every photo between the last one picked and this one
    const pick = (it, on, range) => {
      const shown = shownItems();
      const a = range && lastPick ? shown.indexOf(lastPick) : -1;
      const b = shown.indexOf(it);
      if (a >= 0 && b >= 0) shown.slice(Math.min(a, b), Math.max(a, b) + 1).forEach((x) => (on ? selected.add(x) : selected.delete(x)));
      else if (on) selected.add(it); else selected.delete(it);
      lastPick = it;
      syncSel();
    };
    card.addEventListener('keydown', (e) => {
      if (e.target.closest('input[type=text],textarea,select')) return;
      if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === 'a') { e.preventDefault(); shownItems().forEach((x) => selected.add(x)); syncSel(); }
      else if (e.key === 'Escape' && selected.size) { e.stopPropagation(); selected.clear(); syncSel(); }
      else if ((e.key === 'Delete' || e.key === 'Backspace') && selected.size) { e.preventDefault(); batch(false, null, picked()); }
    });
    const shrink = (n = 1) => {
      left -= n;
      sync();
      if (left <= 0) { cardDone(card); return; }
      if (!shownItems().length) loadMore();
    };
    let loading = false;
    const loadMore = async () => {
      if (loading) return;
      loading = true;
      put(tiles, h('div', { class: 'muted small' }, 'Loading the next photos…'));
      const r2 = await guard(() => api(`/api/review?tag=${g.tag_id}`));
      loading = false;
      const fresh = r2 && r2.groups.find((x) => x.tag_id === g.tag_id);
      if (!fresh) { left = 0; cardDone(card); return; }
      left = fresh.count;
      g.items = fresh.items;
      tileOf.clear();
      selected.clear(); lastPick = null; followUp = null;
      put(tiles, g.items.map(tile));
      sync();
    };
    const short = g.name.split('/').pop();
    const asItem = (x) => ({ id: x.photo_id, filename: x.path.split('/').pop(), kind: x.kind || (/\.(mp4|m4v|mov|avi|mpg|mpeg|mpe|wmv|3gp|3g2|mts|m2ts|m2t|mkv|webm|vob|mod|tod|dv|flv)$/i.test(x.path) ? 'video' : /\.(pdf|txt|md|docx?|rtf|odt|xlsx?|pptx?)$/i.test(x.path) ? 'document' : 'photo'), thumb: x.thumb, taken_at: x.taken_at, date_source: x.date_source, view_turns: x.view_turns });
    const tileOf = new Map();
    // Keep / Remove are about the tag this card is for (its title), never the small tags under the photo
    const act = async (it, accept) => {
      const el = tileOf.get(it);
      if (el) el.classList.add('rv-gone');
      const res = await decide([{ photo_id: it.photo_id, tag_id: g.tag_id, accept }]);
      if (!res) { if (el) el.classList.remove('rv-gone'); return false; }
      if (el) setTimeout(() => el.remove(), 200);
      shrink();
      const undo = async () => {
        const u = await guard(() => api('/api/review/putback', { photo_id: it.photo_id, tag_id: g.tag_id }));
        if (!u) return;
        setReviewCount(u.remaining);
        if (!card.isConnected || !g.items.includes(it)) { toast(`Put "${short}" back to check.`); renderView(); return; }
        if (el) { el.classList.remove('rv-gone'); if (!el.isConnected) { const at = g.items.indexOf(it); const next = g.items.slice(at + 1).map((x) => tileOf.get(x)).find((x) => x && x.isConnected); tiles.insertBefore(el, next || null); } }
        shrink(-1); card.classList.remove('rv-gone');
        toast(`Put "${short}" back to check.`);
      };
      toastAction(accept ? `Kept "${short}".` : `Removed "${short}" from that photo.`, 'Undo', undo);
      return true;
    };
    const look = (it) => {
      const list = g.items.filter((x) => { const el = tileOf.get(x); return !el || el.isConnected; });
      quickLook(list, Math.max(0, list.indexOf(it)), {
        src: (x) => thumbSrc(x.photo_id, x.thumb, true),
        full: (x) => (asItem(x).kind === 'photo' ? mediaSrc(x.photo_id, x.thumb) : null),
        edit: (x) => asItem(x),  // tags, place, event and stories can be changed right here (photoedit.js)
        caption: (x) => h('div', {}, h('b', {}, isEvent ? `Does this belong to "${g.name}"?` : `Is "${short}" right for this photo?`),
          h('span', { class: 'muted' }, ` · ${Math.round(x.confidence * 100)}% sure · ${x.taken_at ? fmtDate(x.taken_at) : 'no date'}`)),
        actions: (x, done) => [
          h('button', { class: 'rv-yes', title: 'Key K', onclick: async () => { if (await act(x, true)) done(true); } }, withIcon('check', isEvent ? 'Belongs' : `Keep "${short}"`)),
          h('button', { class: 'rv-no', title: 'Key X', onclick: async () => { if (await act(x, false)) done(true); } }, withIcon('close', isEvent ? 'Doesn\'t belong' : `Not "${short}"`)),
          h('button', { title: 'Open the photo with all its tags', onclick: () => {
            const all = g.items.map(asItem);
            document.querySelector('.ql-bg') && document.querySelector('.ql-bg').remove();
            openViewerList(all, g.items.indexOf(x), () => { if (S.view === 'review') renderView(); });
          } }, 'All details')],
        keys: {
          k: async (x, done) => { if (await act(x, true)) done(true); },
          x: async (x, done) => { if (await act(x, false)) done(true); },
        },
      });
    };
    const tile = (it) => {
      const el = h('div', { class: 'rv-tile' });
      tileOf.set(it, el);
      const pct = Math.round(it.confidence * 100);
      const box = h('input', { type: 'checkbox', 'aria-label': `Select ${it.path.split('/').pop()}` });
      box.addEventListener('click', (e) => pick(it, box.checked, e.shiftKey));
      add(el,
        h('label', { class: 'rv-pick', title: 'Select this photo (hold Shift to select a row of them)' }, box),
        h('button', { class: 'rv-img', title: 'See it bigger (then K keeps, X removes, arrows move on). While photos are selected, a click selects more.',
          onclick: (e) => {
            // once picking has started, a click on a photo picks it (the ⤢ corner still shows it bigger)
            if (selected.size && !e.target.closest('.rv-zoom')) pick(it, !selected.has(it), e.shiftKey);
            else look(it);
          } },
          it.thumb ? h('img', { src: thumbSrc(it.photo_id, it.thumb), alt: '', loading: 'lazy', decoding: 'async' }) : h('div', { class: 'noimg' }, it.path.split('/').pop()),
          h('span', { class: 'rv-zoom', 'aria-hidden': 'true' }, icon('expand'))),
        h('div', { class: 'rv-meta' },
          h('div', { class: 'rv-conf', title: `The AI was ${pct}% sure this tag fits` }, h('i', { style: { width: `${pct}%` } })),
          h('span', { class: 'small muted' }, `${pct}% sure · ${it.taken_at ? it.taken_at.slice(0, 4) : 'no date'}`)),
        h('div', { class: 'rv-ask', title: isEvent ? `Does it belong to "${g.name}"?` : `Is it ${short}?` },
          isEvent ? 'Belongs to this event?' : h('span', {}, 'Is it ', h('b', {}, short), '?')),
        h('div', { class: 'rv-actions' },
          h('button', { class: 'rv-yes', title: isEvent ? `Keep it in "${g.name}"` : `Keep "${short}" on this photo`, onclick: () => act(it, true) }, withIcon('check', isEvent ? 'Belongs' : 'Keep')),
          h('button', { class: 'rv-no', title: isEvent ? `Take it out of "${g.name}"` : `Remove "${short}" from this photo`, onclick: () => act(it, false) }, withIcon('close', 'Remove'))));
      return el;
    };
    g.items.forEach((it) => add(tiles, tile(it)));
    // Keep / Remove for the photos on this card only, with one Undo for the batch
    // (or on the photos picked on the card: then the rest are offered the opposite, one click)
    const batch = async (accept, btn, list) => {
      const items = list || shownItems();
      if (!items.length) return;
      const ids = items.map((x) => x.photo_id);
      const res = await busy(btn, 'Saving…', () => decide([{ tag_id: g.tag_id, accept, photo_ids: ids }]));
      if (!res) return sync();
      items.forEach((x) => { selected.delete(x); const el = tileOf.get(x); if (el) { el.classList.add('rv-gone'); setTimeout(() => el.remove(), 200); } });
      const n = ids.length;
      const rest = shownItems().length;
      followUp = list && rest ? { accept, n } : null;
      syncSel();
      if (followUp) { const b = selBar.querySelector('.rv-rest'); if (b) b.focus(); }
      const undo = async () => {
        const u = await guard(() => api('/api/review/putback', { tag_id: g.tag_id, photo_ids: ids }));
        if (!u) return;
        setReviewCount(u.remaining);
        toast(`Put ${plural(n, 'photo')} back to check.`);
        renderView();
      };
      toastAction(isEvent ? (accept ? `${plural(n, 'photo')} kept in "${g.name}".` : `${plural(n, 'photo')} taken out of "${g.name}".`)
        : (accept ? `Kept "${short}" on ${plural(n, 'photo')}.` : `Removed "${short}" from ${plural(n, 'photo')}.`), 'Undo', undo);
      setTimeout(() => shrink(res.changed || n), 220);
    };
    // "It's not Beach, it's Lake Tahoe": a new name (or kind of tag) for the picked photos or every waiting one
    const renameDialog = async () => {
      const tags = await guard(tagOptions);
      if (!tags) return;
      const pickedNow = picked();
      const grp = groupSelect(g.grp);
      const dl = h('datalist', { id: 'rv-taglist' });
      const fill = () => put(dl, ...tags.filter((t) => t.grp === grp.value && t.id !== g.tag_id).map((t) => h('option', { value: t.name })));
      grp.addEventListener('change', fill); fill();
      const name = h('input', { type: 'text', list: 'rv-taglist', value: g.name, 'aria-label': 'New name' });
      const scopeName = `rv-scope-${g.tag_id}`;
      const onlyPicked = h('input', { type: 'radio', name: scopeName, value: 'picked', checked: !!pickedNow.length });
      const everyOne = h('input', { type: 'radio', name: scopeName, value: 'all', checked: !pickedNow.length });
      const scope = pickedNow.length
        ? h('div', { class: 'rv-scope' },
          h('label', {}, onlyPicked, ` Only the ${plural(pickedNow.length, 'selected photo')}`),
          h('label', {}, everyOne, ` All ${plural(left, 'photo')} waiting with "${short}"`))
        : h('p', { class: 'small' }, `This renames it on all ${plural(left, 'photo')} still waiting. To rename only some, select them on the card first.`);
      const go = async (btn, close) => {
        const typed = name.value.trim();
        if (!typed) { toast('Type the new name.'); name.focus(); return; }
        const all = !pickedNow.length || everyOne.checked;
        const ids = pickedNow.map((x) => x.photo_id);
        const res = await busy(btn, 'Saving…', () => guard(() => api('/api/review/rename',
          all ? { tag_id: g.tag_id, grp: grp.value, name: typed, all: true } : { tag_id: g.tag_id, grp: grp.value, name: typed, photo_ids: ids })));
        if (!res) return;
        close();
        S.tagsCache = null;
        setReviewCount(res.remaining);
        const label = `${res.grp === g.grp ? '' : `${GROUP_WORDS[res.grp] || res.grp} `}"${res.name.split('/').join(' › ')}"`;
        const msg = `Renamed to ${label} on ${plural(res.renamed, 'photo')}.`;
        if (res.run) {
          toastAction(msg, 'Undo', async () => {
            const u = await guard(() => api('/api/review/rename/undo', { run: res.run }));
            if (!u) return;
            setReviewCount(u.remaining); S.tagsCache = null;
            toast(`Put "${short}" back to check on ${plural(u.restored, 'photo')}.`);
            renderView();
          });
        } else toast('Nothing changed: those photos were already decided.');
        if (all) { left = 0; selected.clear(); sync(); cardDone(card); return; }
        followUp = null;
        pickedNow.forEach((x) => { selected.delete(x); const el = tileOf.get(x); if (el) { el.classList.add('rv-gone'); setTimeout(() => el.remove(), 200); } });
        setTimeout(() => shrink(res.renamed || pickedNow.length), 220);
      };
      name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); go(null, closeIt); } });
      const closeIt = modal(isEvent ? `Rename the event "${g.name}"` : `Rename "${short}"`,
        h('div', {},
          h('p', { class: 'small muted' }, `The AI won't change the new name, or suggest "${short}" again on those photos.`),
          h('label', {}, 'Kind of tag'), grp, kindHint(grp), h('label', {}, 'New name'), name, dl,
          h('p', { class: 'small muted' }, 'For a place, type country/state/town, such as USA/California/Lake Tahoe.'),
          scope),
        (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: (e) => go(e.currentTarget, close) }, 'Rename')]);
      name.select();
    };
    // every photo still waiting with this tag, shown or not: only after a confirmation that says how many
    const every = () => {
      const n = left;
      const what = isEvent ? `"${g.name}"` : `"${short}"`;
      const go = async (accept, btn, close) => {
        const res = await busy(btn, 'Saving…', () => decide([{ tag_id: g.tag_id, accept, all: true }]));
        if (!res) return;
        close();
        toast(isEvent ? (accept ? `All ${plural(res.changed, 'photo')} kept in ${what}.` : `All ${plural(res.changed, 'photo')} taken out of ${what}.`)
          : (accept ? `Kept ${what} on all ${plural(res.changed, 'photo')}.` : `Removed ${what} from all ${plural(res.changed, 'photo')}.`));
        left = 0; sync(); cardDone(card);
      };
      modal(`Decide for all ${plural(n, 'photo')}?`,
        h('p', {}, `This keeps or removes ${what} on every one, including the ${plural(Math.max(0, n - shownItems().length), 'photo')} you haven't seen yet.`),
        (close) => [
          h('button', { class: 'rv-yes', onclick: (e) => go(true, e.currentTarget, close) }, isEvent ? `All ${n.toLocaleString()} belong` : `Keep on all ${n.toLocaleString()}`),
          h('button', { class: 'rv-no', onclick: (e) => go(false, e.currentTarget, close) }, isEvent ? `None of the ${n.toLocaleString()} belong` : `Remove from all ${n.toLocaleString()}`),
          h('button', { onclick: close }, 'Cancel')]);
    };
    yesAll.addEventListener('click', (e) => batch(true, e.currentTarget));
    noAll.addEventListener('click', (e) => batch(false, e.currentTarget));
    everyBtn.addEventListener('click', every);
    add(card,
      h('div', { class: 'rv-head' },
        h('div', {},
          h('div', { class: 'small muted' }, isEvent ? 'The AI thinks these photos belong to the event' : `${GROUP_WORDS[g.grp] || g.grp} the AI suggested`),
          h('div', { class: 'rv-title' }, g.name.split('/').join(' › ')),
          countEl),
        h('div', { class: 'row' }, yesAll, noAll, everyBtn)),
      g.items[0] && g.items[0].note ? h('div', { class: 'small muted' }, `The AI's note: ${g.items[0].note}`) : null,
      selBar,
      tiles,
      moreNote);
    sync();
    return card;
  };

  put(v, h('main', { class: 'content' },
    h('div', { class: 'row' }, h('h2', { style: { margin: 0 } }, 'AI suggestions'),
      infoTip('Rename… is for a tag that is nearly right, like "Beach" for "Lake Tahoe".'),
      h('span', { class: 'spacer' }), h('span', { class: 'muted small' }, 'Show'), filter),
    r.groups.length ? add(cards, r.groups.map(groupCard)) : reviewDone(r, () => { reviewFilter = ''; syncRoute(); viewReview(v); })));
}

// Nothing left to check here: the other kinds of tags if only one was shown, else the next step with work left
function reviewDone(r, showAll) {
  const box = h('div', { class: 'empty rv-done' });
  if (r.total) {
    return add(box, h('h3', {}, withIcon('check', `${reviewFilter} is done`)),
      h('button', { class: 'primary', onclick: showAll }, `Check the other ${plural(r.total, 'tag')} ›`));
  }
  if (S.lib.stats.events_untagged && stepIdle(stepOf('review'))) {  // no AI has looked at this library yet: nothing somebody finished
    return add(box, h('h3', {}, 'No suggestions yet'), h('p', { class: 'muted' }, 'AI tags suggest places, events and things to search for.'),
      h('button', { class: 'primary', onclick: () => { S.view = 'manage'; S.tool = 'tagging'; renderView(); } }, 'Get AI tags ›'));
  }
  const next = h('span', {});
  add(box, h('h3', {}, withIcon('check', 'All caught up')), h('div', { class: 'rv-done-go' }, next));
  loadManageSummary(4000).then((m) => {
    const st = stepAfter(stepOf('review'), m);
    put(next, st ? h('button', { class: 'primary', title: stepLine(st, m), onclick: () => goStep(st) }, `Next: ${st.title} ›`)
      : h('button', { class: 'primary', onclick: () => { S.q = ''; resetFilterOnly(); S.mode = 'gallery'; openTab('photos'); } }, 'See your photos ›'));
  }).catch(() => {});
  return box;
}

// ---------------------------------------------------------------- places
function openPlaces() {
  S.q = ''; resetFilterOnly(); S.selected.clear();
  S.view = 'people'; S.sub = 'places';
  window.scrollTo(0, 0);
  renderView();
}
// a place that no photo here is tagged with, like one that came along from another drive
function emptyPlace(name) {
  return [h('p', {}, `No photos are tagged ${name} yet.`),
    h('button', { class: 'link', onclick: () => { setWords(name, true); S.takenOff = null; renderView(); } }, `Search all photos for “${name}”`)];
}
async function viewPlaces(v, sub) {
  const r = await guard(() => api('/api/places'));
  if (!r) return;
  const map = window.photoMap(r.places);
  put(v, h('main', { class: 'content', style: { maxWidth: '1500px' } },
    sub, map.el,
    h('h2', {}, 'Known places ', infoTip('AI tags use this list to look for the same place in your other photos. The list is kept on your drive.')),
    h('p', { class: 'muted' }, 'Places your family has named, like Grandma\'s lake cabin.'),
    !r.places.length ? h('div', { class: 'empty' }, 'No places yet. Select some photos and press "This is…" to name one.') : null,
    r.places.map((p) => h('div', { class: 'panel' },
      h('div', { class: 'row' }, h('b', {}, p.name), p.location ? h('span', { class: 'muted' }, p.location.split('/').join(' › ')) : null, h('span', { class: 'spacer' }),
        h('span', { class: 'small muted' }, p.years && p.years.length ? p.years.join('–') : ''),
        p.spot ? h('button', { class: 'small', onclick: () => map.show(p) }, withIcon('pin', 'Show on the map')) : null,
        h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = ''; S.f.place = p.name; S.view = 'photos'; window.scrollTo(0, 0); showLibrary(); } }, plural(p.photos, 'photo'))),
      p.visual_cues ? h('div', { class: 'small' }, 'Looks like: ', p.visual_cues) : null))));
  map.start();
}

function diagnosticsPanel() {
  const out = h('div', { class: 'small muted' });
  const pre = h('pre', { class: 'diag-text', hidden: true });
  return h('div', { class: 'panel' },
    h('p', {}, h('b', {}, 'Copy the details, then paste them into the email.'), ' They list the app version, recent problems and what the app was doing. '
      + 'They include file and folder names, but none of your photos and not your product key.'),
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: async (e) => {
        await busy(e.currentTarget, 'Copying…', async () => {
          try { out.textContent = (await copyDiagnostics()) ? 'Copied. Now press Email us and paste it in.' : ''; } catch (err) { out.textContent = `Couldn't copy: ${err.message}`; }
        });
      } }, 'Copy the details'),
      typeof window.emailUs === 'function' ? window.emailUs() : null,
      h('button', { onclick: async () => { const r = await guard(() => api('/api/diagnostics')); if (r) { pre.textContent = r.text; pre.hidden = false; } } }, 'Show them')),
    out, typeof window.supportLine === 'function' ? window.supportLine() : null, pre);
}

// the free software inside the app and its licences (THIRD-PARTY-NOTICES.txt, made when the app is built)
function openSourcePanel() {
  const out = h('div', { class: 'muted small' }, 'Loading…');
  api('/api/notices').then((r) => put(out, r.text
    ? h('details', {}, h('summary', {}, 'Show every part and its full license'), h('pre', { class: 'diag-text notices' }, r.text))
    : 'The full list comes with the finished app. This copy runs from its source.')).catch((e) => put(out, `The list couldn't be opened. ${e.message}`));
  return h('div', { class: 'panel' },
    h('p', {}, `${APP_NAME} is built with free software that others made and share. We're grateful to them. Some of it opens iPhone photos, `
      + 'some finds family and friends, some plays videos.'),
    h('p', {}, 'Each part has its own license, which says how it may be used and shared. The list below names every part, its version, '
      + 'its license and where its source code is. For the parts whose license asks for it, you can also have the source code by email; the list says how.'),
    out);
}

// ---------------------------------------------------------------- manage: every action on the photos in one place
// The hub shows one card per tool with a live status line; a card opens that tool on its own page.
function libraryPanel() {
  const s = S.lib.stats;
  const stat = (label, val) => h('tr', {}, h('td', { class: 'muted' }, label), h('td', {}, val));
  const plansBox = h('div', { class: 'panel' }, h('div', { class: 'muted small' }, 'Loading…'));
  api('/api/plans').catch(() => ({ plans: [] })).then((plans) => put(plansBox,
    h('p', { class: 'muted' }, 'Lists of files to move or rename, kept so changes can be checked and undone. Nothing here happens by itself.'),
    !plans.plans.length ? h('div', { class: 'muted' }, 'No plans yet.') : plans.plans.map((p) => h('details', {}, h('summary', {}, `${p.name} (${fmtBytes(p.size)})`), h('pre', { class: 'plan' }, p.preview)))));
  return h('div', {},
    h('div', { class: 'panel' }, h('table', { class: 'list' },
      stat('Drive', `${S.drive ? S.drive.label || '' : ''} ${S.drive ? '(' + S.drive.letter + ')' : ''}`),
      stat('Tags and thumbnails kept', S.lib.stored_on === 'computer' ? 'On this computer (nothing on the drive is changed)' : 'On the drive, with your photos'),
      stat('Photos', (s.photos || 0).toLocaleString()), stat('Videos', (s.videos || 0).toLocaleString()),
      s.documents ? stat('Documents', s.documents.toLocaleString()) : null, stat('Stories', (s.stories || 0).toLocaleString()),
      stat('Total size', fmtBytes(s.bytes)), stat('Years', s.first_year ? `${s.first_year} to ${s.last_year}` : 'None yet'),
      stat('Approximate dates', (s.uncertain || 0).toLocaleString()), stat('With a map location', (s.gps || 0).toLocaleString()),
      stat('Tagged', (s.tagged || 0).toLocaleString()), stat('Events', `${n0(s.events)}${s.events_untagged ? ` (${n0(s.events_untagged)} without a name)` : ''}`),
      s.damaged ? stat('Damaged files', s.damaged) : null, s.missing ? stat('Not found last time', s.missing) : null,
      stat('Last looked for new photos', S.lib.last_scan ? fmtDate(S.lib.last_scan, true) : 'never'))),
    h('h3', {}, 'Plans'), plansBox);
}

function scanPanel() {
  return h('div', { class: 'panel' },
    h('p', {}, `Last looked: ${S.lib.last_scan ? fmtDate(S.lib.last_scan, true) : 'never'}.`),
    h('p', { class: 'muted' }, 'Finds photos and videos you put on the drive yourself. Your names, tags and dates stay as they are.'),
    h('button', { class: 'primary', onclick: () => S.drive && scanDialog(S.drive, true) }, 'Refresh'));
}

function videoPanel() {
  const p = S.posters;
  const line = !p ? 'Video thumbnails are made when the app looks for new photos.'
    : p.state === 'no-ffmpeg' ? 'This copy of the app can\'t make video thumbnails.'
      : p.state === 'working' ? `Making video thumbnails: ${p.done.toLocaleString()} of ${p.total.toLocaleString()} done.`
        : `${plural(p.done || 0, 'thumbnail')} made${p.failed ? `, ${plural(p.failed, 'video')} couldn't be read` : ''}. New videos get one too.`;
  return h('div', { class: 'panel' }, h('p', {}, line),
    p && p.state === 'working' && p.total ? h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round(100 * p.done / p.total)}%` } })) : null,
    null);
}

const plain = (fn) => (el) => put(el, fn());
const panelOf = (name, cls = 'panel') => (el) => { const f = window[name]; if (typeof f === 'function') { const box = h('div', { class: cls }); put(el, box); f(box); } };
// The way back at the top of a page: where it leads, with an arrow that's easy to hit
const backButton = (label, onclick) => h('button', { class: 'back', onclick }, icon('left'), label);
// [group, key, icon (its name in icons.js), title, what it does, status line from the summary, render into element, available, tone, own heading]
// group isn't shown any more: which box a tool is in is said in boxes.js. tone 'warn' and a count: it can have something waiting
const n0 = (x) => (x || 0).toLocaleString();
const TOOLS = [
  ['act', 'screenshots', 'screenshots', 'Screenshots', 'Pictures of a phone or computer screen.',
    (m) => m.screenshots == null ? 'Finding screenshots…' : m.screenshots ? `${plural(m.screenshots, 'screenshot')} to check` : 'None found', panelOf('screenshotsPage', ''), null, 'warn', true],
  ['act', 'dupes', 'dupes', 'Duplicates', 'Extra copies, and photos that look alike. You choose which to keep.',
    (m) => m.dupes == null ? 'Comparing your photos…' : m.dupes ? dupesSummary(m) : 'None found', (el) => viewDuplicates(el), null, 'warn', true],
  ['act', 'blurry', 'blurry', 'Blurry', 'Photos that look out of focus.',
    (m) => m.blurry == null ? 'Finding blurry photos…' : m.blurry ? `${plural(m.blurry, 'looks', 'look')} blurry` : 'None found', (el) => viewBlurry(el), null, 'warn', true],
  ['act', 'thumbs', 'thumbs', 'Thumbnails', 'Small pictures that other programs left behind.',
    (m) => m.thumbs == null ? '' : m.thumbs ? `${plural(m.thumbs, 'thumbnail')} to check` : 'None found', (el) => window.viewThumbs(el), null, 'warn', true],
  ['act', 'dates', 'dates', 'Dates', 'Fix wrong dates, and read the ones printed on photos.',
    (m) => m.file_dates ? `${plural(m.file_dates, 'photo')} with another date in the file` : m.early ? `${plural(m.early, 'date')} can't be right` : m.printed ? `${plural(m.printed, 'printed date')} to check` : m.dates == null ? '' : m.dates ? `${plural(m.dates, 'date')} ready to save` : 'No dates waiting', plain(dateFixPanel), null, 'warn'],
  ['act', 'organize', 'organize', 'Sort photos', 'Into folders by year, event, name or place. You see every move first.',
    (m) => (typeof window.organizeCardStatus === 'function' ? window.organizeCardStatus(m) : ''), panelOf('organizePanel'),
    () => typeof window.organizePanel === 'function', 'warn'],
  ['act', 'deleted', 'deleted', 'Deleted folder', 'Photos that older versions of the app set aside.',
    (m) => m.deleted == null ? '' : m.deleted ? `${plural(m.deleted, 'file')} waiting` : 'Empty', plain(deletedPanel), null, 'warn'],
  ['run', 'phones', 'phone', 'Import', 'New photos from a phone, another drive or a memory card.',
    () => (typeof window.phonesCardStatus === 'function' ? window.phonesCardStatus() : ''), panelOf('phonesPanel', 'ph-page'),
    () => typeof window.phonesPanel === 'function', null, true],
  ['run', 'clone', 'clone', 'Copy drive', 'Your photos on another drive, for family or as your second copy.',
    () => (typeof window.cloneCardStatus === 'function' ? window.cloneCardStatus() : ''), panelOf('clonePanel'),
    () => typeof window.clonePanel === 'function', null, true],
  ['run', 'secondcheck', 'secondcheck', 'Check copy', 'Does your second copy have everything?',
    (m) => (typeof window.secondCheckStatus === 'function' ? window.secondCheckStatus(m) : ''), panelOf('secondCheckPanel'),
    () => typeof window.secondCheckPanel === 'function', null, true],
  ['run', 'merge', 'merge', 'Names and tags', 'Add the names a relative already gave to the photos you both have.',
    () => (typeof window.mergeCardStatus === 'function' ? window.mergeCardStatus() : ''), panelOf('mergePanel'),
    () => typeof window.mergePanel === 'function', null, true],
  ['run', 'scan', 'scan', 'Refresh', 'Finds photos and videos you put on the drive yourself.',
    () => S.lib.last_scan ? `Last looked ${fmtDate(S.lib.last_scan)}` : 'Not done yet', plain(scanPanel)],
  ['run', 'original', 'original', 'Original folders', 'Open a folder by the name it had before it was sorted.',
     () => '', panelOf('originalPanel'), () => typeof window.originalPanel === 'function'],
  ['run', 'samefolders', 'samefolders', 'Duplicate folders', 'Folders with the same photos in them.',
     () => '', panelOf('sameFoldersPanel'), () => typeof window.sameFoldersPanel === 'function'],
  ['run', 'labels', 'labels', 'Your folders', 'Open your drive\'s folders, move photos and say what each folder is for.',
    () => '', panelOf('labelsPanel'), () => typeof window.labelsPanel === 'function'],
  ['run', 'tagging', 'tagging', 'AI tags', 'AI suggests places, events and things to search for.',
    () => S.lib.stats.events_untagged ? `${plural(S.lib.stats.events_untagged, 'event')} without tags` : 'Every event has tags', panelOf('aiTagsPanel'),
    () => typeof window.aiTagsPanel === 'function'],
  ['run', 'transcribe', 'transcribe', 'Speech', 'Search what was said in your home videos.',
    (m) => (m.speech ? `${window.speechHours(m.speech.hours)} of long videos to do` : ''), panelOf('transcribePanel'), () => typeof window.transcribePanel === 'function'],
  ['run', 'longtasks', 'longtasks', 'Long tasks', 'Everything that takes a while, and how long. Start or resume it here.',
    () => window.taskCounts(), panelOf('longTasksPanel'), () => typeof window.longTasksPanel === 'function'],
  ['more', 'jobs', 'jobs', 'Activity', 'See what the app is working on, or pause it.',
    (m) => m.jobs || '', panelOf('jobsPanel', 'panel jobs'), () => typeof window.jobsPanel === 'function'],
  ['more', 'videos', 'videos', 'Video thumbnails', 'The small picture you see for each video.',
    () => !S.posters ? '' : S.posters.state === 'working' ? `${S.posters.done.toLocaleString()} of ${S.posters.total.toLocaleString()} made` : S.posters.state === 'no-ffmpeg' ? 'Not available' : 'Up to date', plain(videoPanel)],
  ['more', 'tidy', 'tidy', 'Old AI tags', 'Tidy tags that earlier versions of AI tags added.', () => '', plain(cleanupPanel)],
  ['more', 'library', 'info', 'Library details', 'How many photos you have, and how much room they take.', () => fmtBytes(S.lib.stats.bytes), plain(libraryPanel)],
  ['more', 'carry', 'carry', 'App on drive', 'Put the app on the drive, so it opens on another computer too.',
    () => '', plain(carryPanel)],
  ['more', 'progress', 'progress', 'Progress', 'How many photos you started with, what\'s done and what\'s left.',
    () => '', panelOf('progressPanel'), () => typeof window.progressPanel === 'function'],
  ['more', 'help', 'help', 'Help', 'Answers, keyboard shortcuts and how to reach us.', () => '', panelOf('helpPanel'),
    () => typeof window.helpPanel === 'function'],
  ['more', 'desktop', 'desktop', 'Desktop icon', 'Open the app from an icon on your desktop.',
    () => '', plain(desktopPanel)],
  ['more', 'quit', 'quit', 'Close app', 'Closing this browser tab doesn\'t end the app. Close it before you unplug your drive.',
    () => '', plain(quitPanel), () => S.inBrowser],
  ['more', 'updates', 'updates', 'Updates', 'Get the newest version, and see what changed.',
    () => (UPD.status && UPD.status.available ? 'A new version is ready' : UPD.status ? `Version ${UPD.status.current}` : ''), plain(updatesPanel)],
  ['more', 'licence', 'licence', 'Product key', 'Your key and what it unlocks.',
    () => (typeof window.licenceCardStatus === 'function' ? window.licenceCardStatus() : ''), panelOf('licencePanel'),
    () => typeof window.licencePanel === 'function', undefined, true],
  ['more', 'diagnostics', 'diagnostics', 'Report problem', 'Something went wrong? Tell us.', () => '', plain(diagnosticsPanel)],
  ['more', 'opensource', 'opensource', 'Open-source parts', 'The free software that Hand-Down Drive is built with, and its licenses.', () => '', plain(openSourcePanel)],
  ['more', 'fingerprints', 'document', 'File list', 'Only if you once made a list of your files with a survey tool (inventory.csv).', () => '', plain(inventoryPanel)],
  ['more', 'drives', 'drives', 'Switch drive', 'Close this drive\'s photos and open another drive.', () => (S.drive ? `${S.drive.label || 'Drive'} (${S.drive.letter})` : ''), null],
].map(([group, key, icon, title, blurb, status, render, available, tone, ownHead]) => ({ group, key, icon, title, blurb, status, render, available, tone, ownHead }));

// the pages that used to be tabs, as the first row of Manage
const PLACES = [
  ['events', 'events', 'Events', 'Photos taken around the same time, grouped together.',
    () => `${n0(S.lib.stats.events)} events${S.lib.stats.events_untagged ? ` · ${n0(S.lib.stats.events_untagged)} without a name` : ''}`, () => 0],
  ['people', 'people', 'Family and friends', 'Name family and friends. Add birth dates, nicknames and places.', () => 'Names, pictures and places', () => 0],
  ['review', 'review', 'AI suggestions', 'Tags the AI wasn\'t sure about. Say which are right.',
    () => S.lib.stats.review ? `${n0(S.lib.stats.review)} to check` : 'Nothing to check', () => S.lib.stats.review || 0],
  ['archive', 'archive', 'Archive', 'Photos you set aside. Put them back, or delete them for good.',
    () => S.lib.stats.archived ? `${n0(S.lib.stats.archived)} archived` : 'Nothing archived', () => 0],
  ['vault', 'lock', 'Hidden photos', 'Photos only you can open, with a passcode.',
    () => (typeof window.vaultCardStatus === 'function' ? window.vaultCardStatus() : ''), () => 0],
];

// a tool has something to do when its count is above zero (or its count isn't known yet)
const toolCount = (t, m) => ({ screenshots: m.screenshots, dupes: m.dupes, blurry: m.blurry, dates: m.dates, deleted: m.deleted, organize: m.organize }[t.key]);
const toolWaiting = (t, m) => (t.key === 'updates' && updateReady()) || t.tone === 'warn' && (toolCount(t, m) == null ? !('dupes' in m) && (t.key === 'dupes' || t.key === 'blurry') : toolCount(t, m) > 0);

async function viewManage(v) {
  const tool = TOOLS.find((t) => t.key === S.tool && t.render && (!t.available || t.available()));
  if (tool) {
    const body = h('div', { class: 'tool-body' });
    // a step of the Manage checklist gets the guide bar (step, what's left, next step); other tools a way back
    const guide = typeof manageGuide === 'function' ? manageGuide(tool.key) : null;
    put(v, h('main', { class: 'content manage-tool' },
      h('div', { class: 'tool-head' + (guide ? ' guided' : '') },
        guide || window.boxBack(tool.key),
        tool.ownHead ? null : h('h2', {}, tool.title)),
      body));
    tool.render(body);
    return;
  }
  const opened = boxByTool(S.tool);  // boxes.js: one of the boxes on Manage, opened
  if (opened) boxPage(v, opened);
  else manageHub(v);  // manage.js: Next up and the boxes
}

// ---------------------------------------------------------------- dates, duplicates, deleting
// The file follows its new date a moment later: the open photo then shows the folder it's in now
async function showMoved(id) {
  const open = () => $('.viewer') && (vItems()[viewerIdx] || {}).id === id;
  const was = await api(`/api/photo/${id}`).catch(() => null);
  for (let i = 0; was && i < 15 && open(); i++) {
    await new Promise((r) => setTimeout(r, 1000));
    const d = await api(`/api/photo/${id}`).catch(() => null);
    if (!d || d.folder === was.folder) continue;
    if (open() && !$('.modal')) renderViewer();
    return;
  }
}

async function fixDateDialog(ids, after) {
  const sug = await guard(() => api(`/api/date-suggestions/${ids[0]}`));
  if (!sug) return;
  const typed = h('input', { type: 'text', placeholder: 'July 1987, July 4 1987, 7/4/1987 or 1987', 'aria-label': 'Date', value: ids.length === 1 ? sug.photo.typed || '' : '' });
  const HINT = ['"Summer 1998" and "Christmas 1998" work too. ', infoTip('A page or a video with several days can have several dates: put a comma between them. The first one is its main date, and it shows up for the others too, in searches and on On this day.')];
  const saysAs = h('div', { class: 'small muted fd-says', 'aria-live': 'polite' }, HINT);
  let parsed = null;
  // a date it can't read is shown in red right under the box, and the box itself turns red (2.9.1: the note
  // at the bottom of the screen was easy to miss)
  const bad = (msg) => {
    put(saysAs, withIcon('warn', msg));
    saysAs.className = 'fd-says fd-bad';
    saysAs.setAttribute('role', 'alert');
    typed.classList.add('fd-bad-input');
    typed.setAttribute('aria-invalid', 'true');
  };
  const notBad = (cls) => {
    saysAs.className = cls;
    saysAs.removeAttribute('role');
    typed.classList.remove('fd-bad-input');
    typed.removeAttribute('aria-invalid');
  };
  const parse = async () => {
    const q = typed.value.trim();
    parsed = null;
    if (!q) { put(saysAs, HINT); notBad('small muted fd-says'); return null; }
    const r = await apiRaw(`/api/date-parse?q=${encodeURIComponent(q)}${ids.length === 1 ? `&id=${ids[0]}` : ''}`).catch(() => null);
    if (!r || typed.value.trim() !== q) return null;
    if (r.error) { bad(r.error); return null; }
    parsed = r.date;
    put(saysAs, 'Saves as ', h('b', {}, r.label), r.date.length < 10 ? ' (sorts as its first day)' : '',
      r.more.length ? [', and also shows up for ', h('b', {}, r.more.join(' · '))] : '', earlyLine(r));
    notBad('small fd-says ok');
    return parsed;
  };
  const check = debounce(parse, 200);
  typed.addEventListener('input', check);
  typed.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); saveTyped(); } });
  let closeIt;
  const save = async (payload) => {
    const r = await guard(() => api('/api/tags', { ids, ...payload }));
    if (!r) return;
    closeIt();
    if (after) after();
    if (r.moving && ids.length === 1) showMoved(ids[0]);
    toastAction((ids.length > 1 ? `Date fixed for ${plural(ids.length, 'photo')}.` : 'Date fixed.') + (r.moving ? ` ${ids.length > 1 ? 'They\'re' : 'It\'s'} moving to the right folder.` : '')
      + (r.waits ? ` ${ids.length > 1 ? 'The files stay' : 'The file stays'} where ${ids.length > 1 ? 'they are' : 'it is'} until you move ${ids.length > 1 ? 'them' : 'it'} in Manage › Folders › Sort photos.` : ''), 'Undo', async () => {
      const u = await guard(() => api('/api/datefix/forget', { ids }));
      if (u) { toast('Put the old date back.'); if (after) after(); }
    });
  };
  const saveTyped = async () => {
    const v = typed.value.trim();
    if (!v) { bad('Type a date here, or select a photo below to copy its date.'); typed.focus(); return; }
    const d = await parse();
    if (!d) { if (!typed.classList.contains('fd-bad-input')) bad('That date couldn\'t be read. Try "July 1987" or "7/4/1987".'); typed.focus(); return; }
    save({ date: v });
  };
  const rows = sug.suggestions.map((x) => h('div', { class: 'fd-row' },
    x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: '', loading: 'lazy' }) : h('div', { class: 'fd-noimg' }),
    h('div', { class: 'fd-text' },
      h('div', {}, h('b', {}, fmtDate(x.taken_at, true)), x.reliable ? null : h('span', { class: 'warn small' }, ' (approximate)')),
      h('div', { class: 'small muted' }, `${x.why} · ${x.filename}`)),
    h('button', { onclick: () => save({ date_from: x.id }) }, 'Use this date')));
  closeIt = modal(ids.length > 1 ? `Fix the date of ${plural(ids.length, 'photo')}` : 'Fix the date', h('div', { class: 'fd' },
    h('p', { class: 'small muted' }, ids.length > 1 ? 'All of them get the same date. ' : `Now: ${fmtDate(sug.photo.taken_at, true)}${SOURCE_LABEL[sug.photo.date_source] ? ` (${SOURCE_LABEL[sug.photo.date_source]})` : ''}. `,
      infoTip('You can undo this. To show the date in other apps too, go to Manage › Clean up › Dates.')),
    ids.length === 1 ? printedLine(ids[0], sug.photo.kind, (date) => save({ date }), (dates) => { typed.value = dates.join(', '); parse(); }) : null,
    h('label', { style: { marginTop: '4px', display: 'block' } }, 'Type the date'), typed, saysAs,
    rows.length ? [h('div', { class: 'small muted', style: { marginTop: '12px' } }, 'Or copy the date from a matching photo'), h('div', { class: 'fd-list' }, rows)] : null),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: saveTyped }, 'Save typed date')]);
  setTimeout(() => { typed.focus(); if (typed.value) parse(); }, 0);
}

// Every review offers two ways out (the family asked for this in 2.1): Archive moves the photos into
// _PhotoLibrary\Archive, out of searches and the Photos views but easy to put back; Delete removes them
// for good. That dialog is the only question for a few photos; a whole page (opts.page) or more than MANY_AT_ONCE gets a second one before
// they're deleted (the family asked for this). Both go on in the background (archiveJob), and the page stays where it was. opts.archived: they're archived already, so only
// deleting for good is offered. opts.archiveOnly: into the Archive and nothing else (Duplicates, dupRemove).
const MANY_AT_ONCE = 20;
function deleteFlow(sets, after, opts = {}) {
  sets = sets.filter((s) => s.ids.length);
  const n = sets.reduce((a, s) => a + s.ids.length, 0);
  if (!n) { toast('Select at least one file.'); return; }
  if (opts.archived) { deleteForGood(sets, n, after, opts); return; }
  const kept = sets.some((s) => s.keep_id);
  const files = plural(n, 'file');
  const many = !!opts.page || n > MANY_AT_ONCE;
  if (opts.archiveOnly) {
    const what = plural(n, opts.noun || 'photo');
    return modal(`Remove ${what}?`, h('div', { class: 'archive-choice' },
      opts.intro ? h('p', {}, opts.intro) : null,
      h('p', {}, `${n === 1 ? 'It goes' : 'They go'} to the Archive on this drive. You can put ${n === 1 ? 'it' : 'them'} back any time. `,
        infoTip((kept ? 'Tags, stories and the best date go to a photo you keep. ' : '') + 'To free up space, delete them for good in Manage › Clean up › Archive.')),
      opts.also || null),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      if (await archiveJob('archive', sets, n, after, e.currentTarget, false, { done: opts.done })) close();
    } }, `Remove ${what}`)]);
  }
  let shut;
  const del = h('button', { class: 'danger', onclick: async (e) => {
    if (many) { shut(); deleteForGood(sets, n, after, opts); return; }
    if (await archiveJob('delete', sets, n, after, e.currentTarget, last.lastOk(), { done: opts.done })) shut();
  } }, many ? 'Delete for good…' : 'Delete for good');
  const last = many ? null : lastCopyCheck(sets, del, false);
  return modal(`Archive or delete ${files}?`, h('div', { class: 'archive-choice' },
    opts.intro ? h('p', {}, opts.intro) : null,
    opts.also || null,
    h('p', {}, h('b', {}, 'Archive'), ` sets ${n === 1 ? 'it' : 'them'} aside on this drive. You can put ${n === 1 ? 'it' : 'them'} back any time. `,
        kept ? infoTip('Either way, their tags, stories and best date go to the photo you keep.') : null),
    h('p', {}, h('b', {}, 'Delete for good'), ` removes ${n === 1 ? 'it' : 'them'} from the drive. That can't be undone.`),
    last || copyLine(sets.flatMap((s) => s.ids)),
    n === 1 && !kept ? alikeStays(sets[0].ids[0]) : null),
  (close) => { shut = close; return [h('button', { onclick: close }, 'Cancel'), del, h('button', { class: 'primary', onclick: async (e) => {
      if (await archiveJob('archive', sets, n, after, e.currentTarget, false, { done: opts.done })) close();
    } }, n === 1 ? 'Archive it' : `Archive ${n.toLocaleString()} files`)]; });
}
// One photo goes while another that looks the same stays: said before, or the one that stays looks like a delete that didn't work.
function alikeStays(id) {
  const el = h('div', { class: 'alike-stays', hidden: true });
  const say = (text, x) => {
    put(el, x && x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: '' }) : null, h('p', {}, text));
    el.hidden = false;
  };
  Promise.all([api(`/api/photo/${id}`), api(`/api/similar/${id}?same=1`)]).then(([d, r]) => {
    if (d.dupes.some((x) => !GOING.has(x.id))) { say('An exact copy of this photo stays in your library, so you will still find it.'); return; }
    if (r.same) say('This photo looks almost the same and stays in your library.', r.same);
  }).catch(() => {});  // only a hint: the question works without it
  return el;
}
// Says when the last copy of a photo on this drive would go. The button waits for that answer and, for many photos (`tick`), for a tick.
// Returns the lines for the dialog; `el.lastOk()` is true once somebody was told (or ticked it).
function lastCopyCheck(sets, btn, tick = true) {
  const el = h('div', { class: 'last-copy', hidden: true });
  const box = h('input', { type: 'checkbox' });
  let told = false;
  el.lastOk = () => (tick ? box.checked : told);
  btn.disabled = true;
  api('/api/delete/look', { sets }).then((r) => {
    const own = r.last === 1;
    if (r.last) {
      box.addEventListener('change', () => { btn.disabled = !box.checked; });
      add(el, h('p', {}, h('b', {}, `If you delete ${own ? 'it' : 'them'}, no copy of ${own ? 'this photo' : `${r.last.toLocaleString()} of these photos`} will be left on this drive.`)),
        tick ? h('label', { class: 'pick-label' }, box, own ? ' Delete the last copy too' : ' Delete the last copies too') : null);
      told = true;
    }
    if (r.apple) {
      add(el, h('p', { class: 'small muted' }, `${plural(r.apple, 'file')} ${r.apple === 1 ? 'is' : 'are'} inside an Apple photo library.`,
        infoTip('The other photos in it keep working. If you open that library on a Mac again, it will say these photos are missing.')));
    }
    el.hidden = !r.last && !r.apple;
    btn.disabled = tick && !!r.last;
  }).catch(() => { btn.disabled = false; });  // the app checks again before it deletes
  return el;
}
function deleteForGood(sets, n, after, opts = {}) {
  const go = h('button', { class: 'danger', onclick: async (e) => {
    if (await archiveJob('delete', sets, n, after, e.currentTarget, last.lastOk(), { done: opts.done })) closeIt();
  } }, n === 1 ? 'Delete file' : `Delete ${n.toLocaleString()} files`);
  const last = lastCopyCheck(sets, go, !!opts.page || n > MANY_AT_ONCE);
  let closeIt;
  modal(`Delete ${plural(n, 'file')} for good?`, h('div', {},
    opts.intro ? h('p', {}, opts.intro) : null,
    h('p', {}, n === 1 ? 'It\'s removed from the drive and won\'t be in the Recycle Bin or Trash. This can\'t be undone.' : 'They\'re removed from the drive and won\'t be in the Recycle Bin or Trash. This can\'t be undone.'),
    last,
    copyLine(sets.flatMap((s) => s.ids))),
  (close) => { closeIt = close; return [h('button', { onclick: close }, 'Cancel'), go]; });
}
// Deleting, archiving and putting back go on in the background (dupes.Deleter): the photos leave the page as soon as they're
// confirmed (`after` runs then), more can be confirmed meanwhile, and nobody waits. GOING keeps photos on their way out of the
// lists the page loads until they're really gone (the app leaves them out too, server._leaving, and fills the page with the next ones). opts.done runs at the end; opts.tier: a whole tab of Duplicates (dupesall.js).
// Resolves to false if it didn't start.
const JOB_WORDS = { delete: ['Deleting', 'Deleted', 'deleted'], archive: ['Archiving', 'Archived', 'archived'],
  restore: ['Putting back', 'Put back', 'put back'] };
const GOING = new Map();  // photo id -> 'delete' | 'archive' | 'restore' | 'hide' (vault.js)
const BATCHES = new Map();  // what this page asked for: number -> { action, sets, tier, done }
const JOB_ON = ['working', 'paused', 'waiting', 'stopping'];
async function archiveJob(action, sets, n, after, btn, lastOk = false, opts = {}) {
  const body = { action, confirm: true, sets: sets.map((s) => ({ ids: s.ids, keep_id: s.keep_id || null })) };
  if (lastOk) body.last_ok = true;  // somebody was told that the last copy goes (lastCopyCheck)
  if (opts.disc) body.disc = true;  // a whole DVD that is here twice (discs.py)
  if (opts.tier) Object.assign(body, { tier: opts.tier, typed: action === 'delete' ? 'DELETE' : '' });
  const go = () => guard(() => api(opts.tier ? '/api/duplicates/all' : '/api/delete', body));
  const st = btn ? await busy(btn, 'Starting…', go) : await go();
  if (!st) return false;
  BATCHES.set(st.batch, { action, sets, tier: opts.tier, done: opts.done });
  if (opts.tier) ALL.sets.set(st.batch, sets);
  for (const s of sets) for (const id of s.ids) { GOING.set(id, action); if (action !== 'restore') DUP.gone.add(id); }
  if (after) after(st);
  watchJobs();
  followGoing();
  return true;
}
function stillThere(path, data) {
  if (!GOING.size || !data || !Array.isArray(data.items) || !/^\/api\/(photos|blurry|screenshots|thumbnails|archive|videos)(\?|$)/.test(path)) return;
  const archive = path.startsWith('/api/archive');
  const left = data.items.filter((x) => !GOING.has(x.id) || (GOING.get(x.id) === 'restore' && !archive));
  if (typeof data.total === 'number') data.total -= data.items.length - left.length;
  data.items = left;
}
// for opts.done: photos that couldn't go are still here, so the list is loaded again to show them
const ifStayed = (reload) => (at) => { if (!at || at.failed || at.state !== 'done') reload(); };
let goingTimer = null;
const wentBy = [];  // finished ones, for one message when all is done
async function followGoing() {
  clearTimeout(goingTimer);
  const st = await apiRaw('/api/delete').catch(() => null);
  const batches = (st && st.batches) || [];
  const lost = st && !JOB_ON.includes(st.state);  // nothing runs: what isn't listed any more is over too
  for (const [id, b] of [...BATCHES]) {
    const at = batches.find((x) => x.id === id);
    if (at ? ['waiting', 'working'].includes(at.state) : !lost) continue;
    BATCHES.delete(id);
    for (const s of b.sets) for (const x of s.ids) GOING.delete(x);
    if (at) wentBy.push({ ...at, sets: b.sets });
    // photos that stayed after all, or came back, belong in the list again
    if (!at || at.failed || at.state !== 'done' || b.action === 'restore') { DUP.data = null; if (DUP.reload) DUP.reload(); }
    if (b.done) b.done(at);
  }
  drawAll(st);
  if (BATCHES.size || (st && allRunning(st))) { goingTimer = setTimeout(followGoing, BATCHES.size > 1 || document.hidden ? 1500 : 700); return; }
  sayWent();
  if (S.lib && S.lib.stats) refreshLib().catch(() => {});
}
// What happened, in words: how many went, and for the ones that stayed each reason once, with how many
function deleteDone(st, action) {
  const [, did, done] = JOB_WORDS[action] || JOB_WORDS.delete;
  const count = { delete: st.deleted, archive: st.archived, restore: st.restored }[action] || 0;
  const reasons = st.reasons, left = st.failed;
  return (count || !left ? `${did} ${plural(count, 'file')}` : `Nothing was ${done}`)
    + (action === 'delete' && st.freed ? `, freed ${fmtBytes(st.freed)}` : '')
    + (action === 'archive' && count ? `. ${count === 1 ? 'It\'s' : 'They\'re'} in Manage › Clean up › Archive` : '') + '.'
    + (left ? ` ${plural(left, 'file')} stayed where ${left === 1 ? 'it was' : 'they were'}. ` : '')
    + reasons.slice(0, 2).map(([k, text]) => (reasons.length > 1 ? `${k.toLocaleString()}: ` : '') + text).join(' ')
    + (st.state === 'stopped' ? ' Stopped before the end.' : '');
}
// Several finished ones as if they were one
function allTogether(of) {
  const st = { deleted: 0, archived: 0, restored: 0, freed: 0, failed: 0, state: of.some((x) => x.state === 'stopped') ? 'stopped' : 'done' };
  const why = new Map();
  for (const x of of) {
    for (const k of ['deleted', 'archived', 'restored', 'freed', 'failed']) st[k] += x[k] || 0;
    for (const [k, text] of x.reasons) why.set(text, (why.get(text) || 0) + k);
  }
  return { ...st, reasons: [...why].map(([text, k]) => [k, text]).sort((a, b) => b[0] - a[0]) };
}
function sayWent() {
  const onPage = S.view === 'manage' && S.tool === 'dupes';
  const went = wentBy.splice(0).filter((x) => !(x.tier && onPage));  // a whole tab says it on the page itself
  const said = ['delete', 'archive', 'restore'].map((action) => {
    const of = went.filter((x) => x.action === action);
    return of.length ? deleteDone(allTogether(of), action) : '';
  }).filter(Boolean).join(' ');
  if (!said) return;
  if (went.some((x) => x.tier)) toastAction(said, 'See how it went', () => { location.hash = '#/manage'; openTool('dupes'); });
  else {
    const sets = went.filter((x) => x.action === 'archive' && x.archived).flatMap((x) => x.sets.map((s) => ({ ids: s.ids.filter((i) => i !== s.keep_id), keep_id: null })));
    if (sets.length) toastAction(said, 'Undo', () => archiveJob('restore', sets, sets.length, null, null, false, { done: showBack }));
    else toast(said);
  }
  if (went.some((x) => x.failed)) { clearTimeout(toastTimer); toastTimer = setTimeout(() => $('#toast').classList.remove('on'), 15000); }  // time to read why
}
// Photos came back with Undo: the page shows them again, unless somebody has picked photos on it meanwhile. An open photo stays open.
function showBack() {
  const again = () => {
    if (S.view === 'photos') { if (!S.selected.size) refreshPhotos(); }
    else if (!(S.view === 'manage' && S.tool === 'dupes') && !$('.picked')) keepScroll(renderView);  // Duplicates loads itself again (followGoing)
  };
  if (!$('.viewer')) again();
  else if (!viewerOnClose) viewerOnClose = again;
}
// A DVD that is on the drive twice: the whole extra one goes, never one of its files (discs.py). Opens at once, then says what goes.
function discFlow(x, kept, after) {
  const body = h('div', { class: 'archive-choice disc-ask' }, h('p', { class: 'muted' }, `Looking at both ${x.disc_kind}s…`));
  let d, shut;
  const start = async (action, e) => {
    if (await archiveJob(action, [{ ids: d.ids, keep_id: kept.id }], d.ids.length, after, e.currentTarget, false, { disc: true })) shut();
  };
  const del = h('button', { class: 'danger', disabled: true, onclick: (e) => start('delete', e) }, 'Delete for good');
  const arc = h('button', { class: 'primary', disabled: true, onclick: (e) => start('archive', e) }, 'Archive it');
  modal(`Archive or delete the other ${x.disc_kind}?`, body, (close) => { shut = close; return [h('button', { onclick: close }, 'Cancel'), del, arc]; });
  const where = (p) => h('b', {}, p.replace(/\//g, ' › '));
  api(`/api/duplicates/disc?id=${x.id}&keep=${kept.id}`).then((r) => {
    if (r.stays) { put(body, h('p', {}, r.stays)); del.remove(); arc.remove(); return; }
    d = r;
    put(body,
      h('p', {}, 'Stays: ', where(r.keep_folder)),
      h('p', {}, 'Goes: ', where(r.folder), ` (${plural(r.files, 'file')}, ${fmtBytes(r.bytes)})`),
      h('p', {}, 'The app reads both from start to end first. If anything differs, nothing goes. ',
        infoTip(`Tags, stories and the best date go to the ${r.kind} you keep. A long ${r.kind} is stored in parts of about 1 GB, so it can show as more than one video.`)),
      h('p', {}, h('b', {}, 'Archive'), ' sets it aside on this drive, where it still takes up space. You can put it back any time.'),
      h('p', {}, h('b', {}, 'Delete for good'), ` frees ${fmtBytes(r.bytes)}. That can't be undone.`),
      copyLine(r.ids));
    del.disabled = arc.disabled = false;
  }).catch((e) => put(body, h('p', { class: 'warn' }, e.message)));
}
function confirmDelete(ids, keepId, after) { deleteFlow([{ ids, keep_id: keepId }], after); }

// Re-draw a view without the page jumping back to the top.
async function keepScroll(fn) {
  const y = window.scrollY;
  await fn();
  window.scrollTo(0, y);
  requestAnimationFrame(() => window.scrollTo(0, y));
}
// Bars that stay in view while you scroll sit just under the app's top bar.
function headHeight() {
  const hd = $('header.top');
  document.documentElement.style.setProperty('--head', `${hd ? hd.offsetHeight : 0}px`);
}
window.addEventListener('resize', headHeight);
// How tall the bar for picked photos and the update banner are now, so whatever floats at the bottom stacks above them.
function stackBottom() {
  const room = (el) => (el && el.offsetHeight ? el.offsetHeight + 10 : 0);
  const root = document.documentElement.style;
  root.setProperty('--actionbar-h', `${room($('.actionbar'))}px`);
  root.setProperty('--update-h', `${room($('#update-bar'))}px`);
}
const bottomSizes = new ResizeObserver(stackBottom);
bottomSizes.observe($('#update-bar'));

// "2,603 extra photos: 3 exact copies + 12 nearly identical + 2,588 look-alikes": never call look-alikes copies
function dupesSummary(m) {
  const t = m.dupes_tiers;
  if (!t) return `${m.dupes.toLocaleString()} to check`;
  const parts = [t.exact ? `${t.exact.toLocaleString()} exact ${t.exact === 1 ? 'copy' : 'copies'}` : '',
    t.same ? `${t.same.toLocaleString()} nearly identical` : '',
    t.similar ? `${t.similar.toLocaleString()} look-alike${t.similar === 1 ? '' : 's'}` : ''].filter(Boolean);
  return parts.join(' · ');  // separate piles: no photo is in two of them
}
const mp = (x) => (x.width && x.height ? x.width * x.height / 1e6 : 0);
// Picture size for the Duplicates and Blurry pages (2.8): the pictures fill the width at this size or
// bigger, remembered on this computer
const RV_MIN = 160, RV_MAX = 760;
const rvTile = (px) => Math.max(RV_MIN, Math.min(RV_MAX, Math.round(Number(px) || 300)));
document.documentElement.style.setProperty('--rv-tile', rvTile(PREF.get('rvTile', 300)) + 'px');
function reviewSizer() {
  const r = h('input', { type: 'range', min: RV_MIN, max: RV_MAX, step: 20, value: rvTile(PREF.get('rvTile', 300)), 'aria-label': 'Picture size', title: 'Picture size' });
  r.addEventListener('input', () => { const px = rvTile(r.value); document.documentElement.style.setProperty('--rv-tile', px + 'px'); PREF.set('rvTile', px); });
  return h('label', { class: 'rv-size small' }, icon('photo', 'size-small'), r, icon('photo', 'size-big'));
}
// Duplicates sets and blurry photos for Swipe review (swipe.js)
const swipeable = (g) => !g.items.some((x) => x.part_of);
function swipeDupes(groups, after) {
  swipeReview(groups.filter(swipeable).map((g) => ({ key: g.key, items: g.items, suggest: dupKeep(g) || g.keep,
    label: [g.kind === 'exact' ? 'Exact copies' : g.kind === 'same' ? 'Nearly identical' : `Look-alikes, ${g.similarity}% alike`,
      g.people ? 'someone in it' : g.maybe ? 'maybe someone' : '', g.burst ? 'burst' : ''].filter(Boolean).join(' · ') })), { onDone: after });
}

// Pages of 60 sets (the family asked for this in 2.3): "Select this page" never reaches photos on another
// page, and picks are cleared when the page changes, so nothing out of sight is archived or deleted.
const DUP_PER = 60;
const DUP = { tier: 'exact', show: 'all', picked: new Set(), skipped: new Set(), page: 0, keep: {}, choice: new Map(), settled: new Set(), data: null, gone: new Set(), looks: null, who: null, reload: null };
const TIER_HELP = {
  exact: 'The very same photo, saved more than once. You lose nothing by removing the extras.',
  same: 'Nearly the same picture. A few may be taken moments apart, so look before you remove any.',
  similar: 'Smaller, edited, or taken moments apart. Look before you remove any.',
};
const KEEP_HELP = {
  exact: 'Suggested: the best name and folder.',
  same: 'Suggested: the best name and folder.',
  similar: 'Suggested: sharp, eyes open, looking at the camera. Blurry ones, ones with closed eyes and smaller copies start as Remove.',
};
const DUP_SHOW = [['all', 'All'], ['people', 'Someone in it'], ['maybe', 'Maybe someone'], ['nopeople', 'No one in it'], ['blurry', 'All of them blurry']];
const PEOPLE_HELP = 'The app checks if anyone is in each photo, also from behind. Where it isn\'t sure, the set is under “Maybe someone”. '
  + 'It can miss somebody small or far away, so look through “No one in it” before you remove a whole page.';
// Photos are still being checked for people: say so, and bring the finished list in when that's done.
function whoLine(v, fresh) {
  if (!DUP.who || !DUP.who.working) return null;
  const words = (w) => `Still checking who\'s in them${w.total ? `: ${w.done.toLocaleString()} of ${w.total.toLocaleString()} photos` : ''}. Photos it hasn't checked yet are under “Maybe someone”.`;
  const el = h('p', { class: 'small warn who-line' }, words(DUP.who));
  const tick = async () => {
    if (!el.isConnected || S.tool !== 'dupes') return;
    const st = await apiRaw('/api/status').catch(() => null);
    if (!el.isConnected) return;
    if (st && !(st.people_check || {}).working) { DUP.who = null; el.remove(); if (v.isConnected) fresh(); return; }
    if (st) { DUP.who = st.people_check; el.textContent = words(DUP.who); }
    setTimeout(tick, 4000);
  };
  setTimeout(tick, 4000);
  return el;
}
// Keep or Remove, for every photo of a set by itself (the family asked for this: several look-alikes can stay). Copies start with one
// kept; look-alikes all start as Keep, apart from the ones the app found to be worse (`worse`: blurry, eyes closed, a smaller copy).
// A choice holds on other pages and tabs too (DUP.choice). One file of a DVD, a phone's backup or a program never goes on its own, and
// of a DVD that is here twice (dupOne) one is kept and the other goes whole, so there it is still one choice (DUP.keep).
const dupOne = (g) => (g.disc_pairs || []).length > 0;
const choiceKey = (g, x) => `${g.kind}:${x.id}`;
function dupGoes(g, x) {
  if (x.part_of || g.stays) return false;
  if (dupOne(g)) return x.id !== dupKeep(g);
  const said = DUP.choice.get(choiceKey(g, x));
  return said ? said === 'remove' : x.id !== g.keep && (g.kind !== 'similar' || !!x.worse);
}
const dupStay = (g) => g.items.filter((x) => !dupGoes(g, x));
// the photo that gets the tags, stories and best date of the ones that go: the suggested one if it stays. null: none stays
function dupKeep(g) {
  if (dupOne(g)) return g.items.some((x) => x.id === DUP.keep[g.key]) ? DUP.keep[g.key] : g.keep;
  const stay = dupStay(g);
  return stay.length ? (stay.find((x) => x.id === g.keep) || stay[0]).id : null;
}
const dupExtras = (g) => g.items.filter((x) => dupGoes(g, x)).map((x) => x.id);
// Several photos of a set stay: somebody looked at them and wants them all, so what is left isn't offered again. It is remembered
// for exactly those photos: with Undo, or when one couldn't go, the whole set is there again.
const dupSeveral = (g) => !g.items.some((x) => x.part_of) && dupStay(g).length > 1;
const keyOf = (items) => items.map((x) => x.id).sort((a, b) => a - b).join(',');
function dupSettle(groups) {
  const keys = [];
  for (const [g, stay] of groups) {
    const key = keyOf(stay);
    if (DUP.settled.has(key)) continue;
    keys.push(key);
    DUP.settled.add(key);
    if (DUP.data) { DUP.data.kept_all += 1; DUP.data.kept_keys[g.tier].push(key); }
  }
  if (keys.length) guard(() => api('/api/duplicates/keep-all', { keys }));
}
// "Remove 7 photos", for one set or the selected ones: into the Archive, never deleted for good from here (the family asked for this)
function dupRemove(groups, after, opts = {}) {
  const sets = groups.map((g) => ({ ids: dupExtras(g), keep_id: dupKeep(g) }));
  const several = groups.filter((g) => dupExtras(g).length && dupSeveral(g)).map((g) => [g, dupStay(g)]);
  const none = groups.filter((g) => !dupKeep(g)).length;
  return deleteFlow(sets, () => { dupSettle(several); after(); }, { ...opts, archiveOnly: true,
    intro: none ? h('b', { class: 'warn' }, groups.length === 1 ? 'No photo in this set stays.' : `In ${plural(none, 'set')}, no photo stays.`) : null,
    also: several.length ? h('p', {}, 'The photos you keep won\'t be shown as look-alikes again.') : null });
}
// While the photos are compared (minutes on a drive with many), the page that waits for it says how far it is and how
// long it still takes. `el` is replaced by the page itself when the answer is in.
function comparingPanel(title) {
  const how = h('p', { class: 'next-left cmp-how' }, 'Just started');
  const bar = h('i', { style: { width: '3%' } });
  const el = h('section', { class: 'panel cmp-panel' }, h('h3', {}, title), how, h('div', { class: 'bar big' }, bar),
    h('p', { class: 'muted' }, 'Every photo is compared with the others, to find copies and look-alikes. Nothing on the drive is changed.'));
  let last = 0;
  const tick = async () => {
    if (!el.isConnected) return;
    const st = await api('/api/jobs').catch(() => null);
    const j = st && st.jobs.find((x) => x.key === 'compare' && x.state === 'working');
    if (j && j.total) {
      last = Math.max(last, Math.min(99, Math.round(100 * j.done / j.total)));
      bar.style.width = `${Math.max(3, last)}%`;
      how.textContent = stillHow({ what: 'compare', done: j.done, total: j.total, eta_seconds: j.eta_seconds });
    } else if (last) { bar.style.width = '99%'; how.textContent = 'Almost done: putting the list together'; }
    setTimeout(tick, 1000);
  };
  setTimeout(tick, 900);
  watchJobs();
  return el;
}
// The list as it was loaded, without the photos that went since (dupes._narrowed does the same): nothing is compared again.
function dupLeft(r) {
  if (!DUP.gone.size && !DUP.settled.size) return r;
  const tiers = {};
  for (const [k, t] of Object.entries(r.tiers)) tiers[k] = { ...t, sets: 0, extra_files: 0, bytes: 0 };
  const groups = [];
  for (let g of r.groups) {
    if (g.items.some((x) => DUP.gone.has(x.id))) {
      const items = g.items.filter((x) => !DUP.gone.has(x.id));
      if (items.length < 2) continue;
      g = { ...g, items, key: keyOf(items), keep: items.some((x) => x.id === g.keep) ? g.keep : items[0].id };
    }
    if (DUP.settled.has(g.key)) continue;
    const t = tiers[g.tier], extra = g.items.filter((x) => x.id !== g.keep);
    t.sets += 1; t.extra_files += extra.length; t.bytes += extra.reduce((a, x) => a + (x.size || 0), 0);
    groups.push(g);
  }
  return { ...r, groups, tiers };
}
async function loadDuplicates() {
  const [r, st] = await Promise.all([api('/api/duplicates?similar=1'), api('/api/status').catch(() => ({}))]);
  DUP.data = r;
  DUP.gone = new Set([...GOING].filter(([, action]) => action !== 'restore').map(([id]) => id));
  DUP.looks = st.look_hashes;
  DUP.who = st.people_check;
}
async function viewDuplicates(v, again) {
  if (!again) { DUP.skipped.clear(); DUP.picked.clear(); DUP.page = 0; put(v, h('main', { class: 'content' }, comparingPanel('Looking for duplicates…'))); }
  if (!again || !DUP.data) {
    if (!await guard(async () => { await loadDuplicates(); return true; })) { if (!again) couldntLoad(v, () => viewDuplicates(v)); return; }
    if (!again) followAll();
  }
  const r = dupLeft(DUP.data), looks = DUP.looks, damaged = DUP.data.damaged || { files: 0, left_alone: 0 };
  // (a tab that was just cleared stays open: another one's button never slides under the pointer)
  if (DUP.tier === 'damaged' && !damaged.files && !damaged.left_alone) DUP.tier = 'exact';
  if (!again && DUP.tier !== 'damaged' && !r.tiers[DUP.tier].sets) DUP.tier = ['exact', 'same', 'similar'].find((t) => r.tiers[t].sets) || 'exact';
  const reload = () => { if (S.view === 'manage' && S.tool === 'dupes' && v.isConnected) keepScroll(() => viewDuplicates(v, true)); };
  DUP.reload = reload;
  // after the photo's own page, where it may have been turned or given a date: the list stays until the new one is in
  const fresh = () => guard(loadDuplicates).then(reload);
  const tab = (k, name, small, line) => h('button', { class: 'tier' + (k === DUP.tier ? ' on' : ''),
    onclick: () => { DUP.tier = k; DUP.picked.clear(); DUP.page = 0; reload(); } }, h('b', {}, name), h('span', { class: 'small muted' }, small), h('div', { class: 'small muted' }, line));
  const tabs = h('div', { class: 'tier-tabs' + (damaged.files || damaged.left_alone ? ' four' : '') },
    ['exact', 'same', 'similar'].map((k) => tab(k, r.tiers[k].label, k === 'exact' ? ' 100%' : k === 'same' ? ' 98%+' : '',
      r.tiers[k].extra_files ? `${plural(r.tiers[k].extra_files, 'extra photo')} · ${fmtBytes(r.tiers[k].bytes)}` : 'None')),
    damaged.files || damaged.left_alone ? tab('damaged', 'Damaged files', '', damaged.files ? `${plural(damaged.files, 'file')} · ${fmtBytes(damaged.bytes)}` : 'None') : null);
  if (DUP.tier === 'damaged') {  // not copies of anything, so no sets: a list of their own (damaged.js)
    const place = h('div', { class: 'damaged-files' });
    put(v, h('main', { class: 'content' }, h('h2', { style: { marginTop: 0 } }, 'Duplicates'), allPanel(), tabs, place));
    return window.damagedFiles(place, fresh);
  }
  const inTier = r.groups.filter((g) => g.tier === DUP.tier);
  const showFn = { all: () => true, people: (g) => g.people, maybe: (g) => !g.people && g.maybe, nopeople: (g) => !g.people && !g.maybe, blurry: (g) => g.all_blurry };
  const groups = inTier.filter((g) => !DUP.skipped.has(g.key) && showFn[DUP.show](g));
  const pages = Math.max(1, Math.ceil(groups.length / DUP_PER));
  DUP.page = Math.max(0, Math.min(pages - 1, DUP.page));
  const onPage = groups.slice(DUP.page * DUP_PER, (DUP.page + 1) * DUP_PER);
  const pageKeys = new Set(onPage.map((g) => g.key));
  for (const k of [...DUP.picked]) if (!pageKeys.has(k)) DUP.picked.delete(k);
  const byKey = Object.fromEntries(r.groups.map((g) => [g.key, g]));
  const list = h('div', { class: 'dup-list' });
  const bar = h('div', { class: 'row sticky-bar' });
  const cards = {};
  const goPage = (p) => { DUP.page = p; DUP.picked.clear(); viewDuplicates(v, true).then(() => { const b = v.querySelector('.dup-list'); if (b) window.scrollTo(0, Math.max(0, b.offsetTop - 120)); }); };
  const pager = () => (pages > 1 ? h('span', { class: 'pager' },
    h('button', { disabled: DUP.page === 0, onclick: () => goPage(DUP.page - 1), 'aria-label': 'Previous page' }, icon('left')),
    h('span', { class: 'small' }, `Page ${DUP.page + 1} of ${pages}`),
    h('button', { disabled: DUP.page >= pages - 1, onclick: () => goPage(DUP.page + 1), 'aria-label': 'Next page' }, icon('right'))) : null);
  const safe = onPage.filter((g) => g.safe);
  const renderBar = () => {
    headHeight();
    const picked = [...DUP.picked].map((k) => byKey[k]).filter(Boolean);
    const files = picked.reduce((a, g) => a + dupExtras(g).length, 0);
    const can = onPage.filter((g) => dupExtras(g).length);  // a whole DVD goes with its own button
    const allOn = can.length && can.every((g) => DUP.picked.has(g.key));
    put(bar,
      h('span', {}, files ? h('b', {}, `${plural(picked.length, 'set')} selected`) : h('span', { class: 'muted small' }, 'Press Keep or Remove under each photo. You can keep as many as you like.')),
      h('span', { class: 'spacer' }),
      safe.length && !allOn ? h('button', { title: DUP.tier === 'similar'
        ? 'Ticks the sets on this page where the others are only smaller copies, with no one in them.'
        : 'Ticks everything on this page that has no one in it.',
      onclick: () => { for (const g of safe) DUP.picked.add(g.key); syncTicks(); } },
      DUP.tier === 'similar' ? 'Select the smaller copies with no one in them' : 'Select the ones with no one in them') : null,
      can.length > 1 ? h('button', { title: 'Ticks everything shown on this page, and nothing on other pages.',
        onclick: () => { for (const g of can) { if (allOn) DUP.picked.delete(g.key); else DUP.picked.add(g.key); } syncTicks(); } },
      allOn ? 'Unselect this page' : 'Select this page') : null,
      picked.length ? h('button', { class: 'link', onclick: () => { DUP.picked.clear(); syncTicks(); } }, 'Clear') : null,
      reviewSizer(),
      pager(),
      groups.slice(DUP.page * DUP_PER).some(swipeable) ? h('button', { class: 'primary swipe-go', title: 'Go through the sets one at a time, on the whole screen',
        onclick: () => swipeDupes(groups.slice(DUP.page * DUP_PER), reload) }, 'Swipe review') : null,
      h('button', { class: 'danger dup-go', disabled: !files, onclick: () => dupRemove(picked, reload) }, files ? `Remove ${plural(files, 'photo')}` : 'Remove photos'));
  };
  const syncTicks = () => {
    for (const [k, c] of Object.entries(cards)) { const b = c.querySelector('input.pick'); if (b) b.checked = DUP.picked.has(k); c.classList.toggle('picked', DUP.picked.has(k)); }
    renderBar();
  };
  const count = (k) => inTier.filter((g) => !DUP.skipped.has(g.key) && showFn[k](g)).reduce((a, g) => a + g.items.filter((x) => x.id !== g.keep).length, 0);
  const showSel = h('select', { 'aria-label': 'Show' }, DUP_SHOW.map(([k, label]) => h('option', { value: k, selected: DUP.show === k },
    `${label} (${count(k).toLocaleString()})`)));
  showSel.addEventListener('change', () => { DUP.show = showSel.value; DUP.page = 0; DUP.picked.clear(); reload(); });
  for (const g of onPage) { cards[g.key] = dupCard(g, renderBar, reload, fresh); add(list, cards[g.key]); }
  put(v, h('main', { class: 'content' },
    h('h2', { style: { marginTop: 0 } }, 'Duplicates'),
    allPanel(),
    tabs,
    h('div', { class: 'panel row tier-bar' },
      h('div', { style: { flex: 1 } }, TIER_HELP[DUP.tier], ' ',
        infoTip(KEEP_HELP[DUP.tier] + ' Later hides a set until next time. Not duplicates hides it for good.'
          + (r.kept_all ? ` ${r.kept_all.toLocaleString()} hidden that way so far.` : ''))),
      h('div', { class: 'tier-side' }, h('div', { class: 'row' }, showSel, infoTip(PEOPLE_HELP)), allButton(DUP.tier, groups, reload))),
    whoLine(v, fresh),
    looks && looks.state === 'working' ? h('p', { class: 'small warn' }, `Still comparing older photos: ${looks.done.toLocaleString()} of ${looks.total.toLocaleString()}`) : null,
    r.kept_keys[DUP.tier].length ? h('p', { class: 'small muted dup-hidden' }, `${plural(r.kept_keys[DUP.tier].length, 'set')} hidden with “Not duplicates”. `,
      h('button', { class: 'link', onclick: async (e) => {
        if (!await busy(e.currentTarget, 'Bringing them back…', () => guard(async () => { await api('/api/duplicates/keep-all', { keys: r.kept_keys[DUP.tier], on: false }); await loadDuplicates(); return true; }))) return;
        for (const k of r.kept_keys[DUP.tier]) { DUP.skipped.delete(k); DUP.settled.delete(k); }
        reload();
      } }, 'Show them again')) : null,
    DUP.skipped.size ? h('p', { class: 'small muted' }, 'Some are put off for later. ',
      h('button', { class: 'link', onclick: () => { DUP.skipped.clear(); reload(); } }, 'Show them again')) : null,
    groups.length ? bar : h('p', { class: 'muted' }, 'Nothing here.'),
    list,
    DUP.tier === 'exact' ? stuckLine(r.stuck || []) : null,
    pages > 1 ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null));
  syncTicks();
  // remember what was skipped so a reload doesn't bring it back
  v._skip = (k) => { DUP.skipped.add(k); DUP.picked.delete(k); if (cards[k]) cards[k].remove(); delete cards[k]; renderBar(); };
}

// The same file in two DVDs that are different otherwise, or in a phone's backup: nothing to clean up, so it isn't in the list.
function stuckLine(stuck) {
  if (!stuck.length) return null;
  const n = stuck.length, one = n === 1;
  const where = (f) => (f.split('/').filter((p) => !/^(video_ts|bdmv|avchd)$/i.test(p)).pop() || 'top folder');
  return h('details', { class: 'panel small dup-stuck' },
    h('summary', {}, `${plural(n, 'file')} ${one ? 'stays, because each of its copies is' : 'stay, because each of their copies is'} needed where it is.`),
    h('p', { class: 'muted' }, 'Two different DVDs can share a video, such as the same opening. Each DVD needs its own copy to play.'),
    h('ul', {}, stuck.slice(0, 50).map((s) => h('li', {}, `${s.name}: ${s.folders.map(where).join(' and ')} (${s.part_of.replace(/^an? /, '')})`)),
      n > 50 ? h('li', { class: 'muted' }, `and ${(n - 50).toLocaleString()} more`) : null));
}

function dupCard(g, onPick, reload, fresh) {
  const card = h('div', { class: 'panel dup' + (DUP.picked.has(g.key) ? ' picked' : ''), 'data-key': g.key });
  const maxPx = Math.max(...g.items.map(mp));
  // it was saved as "Not duplicates": off the page, and counted in the line that brings such sets back
  const hideForGood = () => {
    if (DUP.data) { DUP.data.groups = DUP.data.groups.filter((y) => y.key !== g.key); DUP.data.kept_all += 1; DUP.data.kept_keys[g.tier].push(g.key); }
    const v = card.closest('.tool-body');
    if (v && v._skip) v._skip(g.key); else card.remove();
  };
  const render = () => {
    const keep = dupKeep(g), one = dupOne(g);
    const others = dupExtras(g);
    const kept = g.items.find((x) => x.id === keep);
    const loose = g.stays || one ? [] : g.items.filter((x) => !x.part_of);  // the ones with a Keep and a Remove of their own
    // a set somebody changed is selected with it, so the button at the top takes every set they went through
    const choose = (items, what) => {
      for (const x of items) DUP.choice.set(choiceKey(g, x), what);
      if (dupExtras(g).length) DUP.picked.add(g.key); else DUP.picked.delete(g.key);
      card.classList.toggle('picked', DUP.picked.has(g.key));
      render(); onPick();
    };
    const parts = g.items.filter((x) => x.part_of && x.id !== keep);
    const pairs = g.disc_pairs || [];
    const disc = parts.find((x) => pairs.some(([go, stay]) => go === x.id && stay === keep));
    const tick = h('input', { type: 'checkbox', class: 'pick', checked: DUP.picked.has(g.key), 'aria-label': 'Select this set' });
    tick.addEventListener('change', () => { if (tick.checked) DUP.picked.add(g.key); else DUP.picked.delete(g.key); card.classList.toggle('picked', tick.checked); onPick(); });
    const view = card.closest('.tool-body') || card.parentElement;
    put(card,
      h('div', { class: 'row' },
        others.length ? h('label', { class: 'pick-label' }, tick, ' Select') : null,
        g.stays ? h('span', { class: 'badge warnb' }, 'Not quite the same') : h('span', { class: 'badge' + (g.kind === 'similar' ? '' : ' ok') }, g.kind === 'exact' ? 'Exact copies' : g.kind === 'same' ? 'Nearly identical' : `Look-alikes, ${g.similarity}% alike`),
        g.burst ? h('span', { class: 'badge grey', title: 'Taken moments apart' }, 'Burst') : null,
        g.people ? h('span', { class: 'badge warnb', title: 'Someone is in these photos, so look before you choose.' }, 'Someone in it')
          : g.maybe === 'maybe' ? h('span', { class: 'badge grey', title: 'The app isn\'t sure if there is somebody in these photos. Look before you choose.' }, 'Maybe someone')
            : g.maybe ? h('span', { class: 'badge grey', title: 'The app hasn\'t checked if anyone is in these photos yet.' }, 'Not checked for anyone yet') : null,
        g.all_blurry ? h('span', { class: 'badge grey' }, 'All blurry') : null,
        g.resized ? h('span', { class: 'badge grey', title: 'The others are smaller copies of the suggested one' }, 'Smaller copies') : null,
        g.dates_differ ? h('span', { class: 'badge warnb' }, 'Dates differ') : null,
        h('span', { class: 'spacer' }),
        g.dates_differ && kept && kept.taken_at ? h('button', { onclick: async () => {
          const r = await guard(() => api('/api/tags', { ids: g.items.filter((x) => x.id !== keep && !x.part_of).map((x) => x.id), date_from: keep }));
          if (r) { for (const x of g.items) if (x.id !== keep) { x.taken_at = kept.taken_at; x.date_source = 'user'; } g.dates_differ = false; render(); toast('They all have the same date now.'); }
        } }, 'Use the kept photo\'s date for all') : null,
        g.kind === 'exact' || g.items.some((x) => x.part_of) ? null : h('button', { title: 'Not duplicates, but they belong together? Give them all the same tags, date, event or story.', onclick: () => tagTogether(g, {
          hide: hideForGood, stay: fresh, back: () => { DUP.skipped.delete(g.key); return fresh(); },
        }) }, `Tag ${g.items.length === 2 ? 'both' : `all ${g.items.length}`}`),
        g.kind === 'exact' || g.items.some((x) => x.part_of) ? null : h('button', { title: 'Put them all into one folder on your drive', onclick: () => window.moveToFolder({ ids: g.items.map((x) => x.id) }, { after: fresh }) }, 'Move to folder…'),
        h('button', { class: 'link', title: 'Hide it for now. It comes back the next time you open Duplicates.', onclick: () => {
          const v = card.closest('.tool-body') || view; if (v && v._skip) v._skip(g.key); else card.remove();
        } }, 'Later'),
        h('button', { class: 'link', title: 'They are different photos. Hide this set for good.', onclick: async () => {
          if (await guard(() => api('/api/duplicates/keep-all', { keys: [g.key] }))) { hideForGood(); toast('Kept all of them. This set won\'t show up again.'); }
        } }, 'Not duplicates'),
        disc ? h('button', { class: 'danger disc-go', onclick: () => discFlow(disc, kept, reload) }, `Archive or delete the other ${disc.disc_kind}…`) : null),
      parts.length ? h('p', { class: 'small muted disc-note' }, disc
        ? `This ${disc.disc_kind} is on your drive twice. To remove the extra one, press “Archive or delete the other ${disc.disc_kind}”.`
        : g.stays ? `${g.stays} To hide this set, press “Not duplicates”.` : (pairs.length ? `Only the other ${kept.disc_kind || 'DVD'} is complete, so that's the one to keep. Mark it Keep to remove this one.`
          : `${parts.length === 1 ? 'The other one is' : 'The others are'} part of ${parts[0].part_of}, which stops working without it, so ${parts.length === 1 ? 'it stays' : 'they stay'}.`
            + (kept && kept.part_of ? '' : ' To remove the first one instead, press Remove under it.'))) : null,
      h('div', { class: 'dup-tiles' }, g.items.map((x) => {
        const big = mp(x) && mp(x) === maxPx;
        const folder = x.folder || x.path.slice(0, Math.max(0, x.path.length - x.filename.length - 1));
        const goes = dupGoes(g, x);
        return h('div', { class: 'dup-tile' + (goes ? ' goes' : one && x.id !== keep ? '' : ' keep') + (one ? ' one' : '') },
          x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy', onclick: () => openViewerList(g.items, g.items.indexOf(x), fresh, 'dupes') }) : h('div', { class: 'fd-noimg' }),
          one ? h('label', { class: 'small' }, h('input', { type: 'radio', name: `keep-${g.key}`, checked: x.id === keep, onchange: () => { DUP.keep[g.key] = x.id; render(); onPick(); } }), x.id === keep ? ' Keep this one' : ' Keep')
            : loose.includes(x) ? h('div', { class: 'dup-choice', role: 'group', 'aria-label': `Keep or remove ${x.filename}` },
              h('button', { class: 'dup-keep' + (goes ? '' : ' on'), 'aria-pressed': String(!goes), onclick: (e) => again(e, () => choose([x], 'keep')) }, 'Keep'),
              h('button', { class: 'dup-out' + (goes ? ' on' : ''), 'aria-pressed': String(goes), onclick: (e) => again(e, () => choose([x], 'remove')) }, 'Remove')) : null,
          x.why && x.why.length || x.id === g.keep && loose.length > 1 || x.worse && x.id !== g.keep ? h('div', { class: 'why' },
            x.id === g.keep && loose.length > 1 ? h('span', { class: 'badge ok', title: KEEP_HELP[g.kind] }, 'Suggested') : null,
            (x.why || []).map((w) => h('span', { class: 'badge ok', title: x.id === g.keep ? 'Why the app suggests this one' : '' }, w)),
            x.worse && x.id !== g.keep ? h('span', { class: 'badge grey' }, x.worse) : null) : null,
          h('div', { class: 'dup-name', title: x.filename }, x.filename),
          h('div', { class: 'small' },
            x.kind === 'video' ? `Video${x.duration_ms ? ` · ${fmtLength(x.duration_ms)}` : ''}${x.width ? ` · ${x.width}×${x.height}` : ''}`
              : x.width ? `${x.width}×${x.height}` : 'Picture size unknown',
            x.width && x.kind !== 'video' ? h('span', { class: 'muted' }, ` · ${mp(x).toFixed(1)} MP`) : null,
            big && g.items.some((y) => mp(y) < maxPx) ? h('span', { class: 'badge ok', style: { marginLeft: '6px' } }, 'Biggest picture') : null),
          h('div', { class: 'small muted' }, fmtDate(x.taken_at, true), UNCERTAIN.has(x.date_source) ? h('span', { class: 'warn' }, ' (approx.)') : null,
            ` · ${fmtBytes(x.size)}`),
          x.people || x.maybe === 'maybe' || x.user_tags || x.blurry ? h('div', { class: 'small' },
            [x.uncounted ? 'Someone in it' : x.people ? `${x.people} in it` : x.maybe === 'maybe' ? 'Maybe someone' : '', x.user_tags ? `${plural(x.user_tags, 'tag')} from your family` : '', x.blurry ? `${x.blur_pct}% blurry` : ''].filter(Boolean).join(' · ')) : null,
          h('div', { class: 'small muted dup-path', title: x.path }, folder || '(top folder)'));
      })),
      !loose.length && !others.length ? null : h('div', { class: 'row dup-foot' },
        loose.length && !keep ? h('span', { class: 'warn small' }, 'No photo in this set stays.') : null,
        h('span', { class: 'spacer' }),
        loose.length && others.length ? h('button', { class: 'link', onclick: () => choose(loose, 'keep') }, 'Keep all in this set') : null,
        loose.length > others.length ? h('button', { class: 'link', onclick: () => choose(loose, 'remove') }, 'Remove all') : null,
        h('button', { class: 'danger dup-remove', disabled: !others.length, onclick: () => dupRemove([g], reload) }, others.length ? `Remove ${plural(others.length, 'photo')}` : 'Remove photos')));
  };
  // the card is drawn again after a choice: the same button keeps the focus, for whoever uses the keyboard
  const again = (e, fn) => {
    const at = [...card.querySelectorAll('.dup-choice button')].indexOf(e.currentTarget);
    fn();
    const b = card.querySelectorAll('.dup-choice button')[at];
    if (b) b.focus({ preventScroll: true });
  };
  render();
  return card;
}

// Blurry photos and Screenshots: pages of pictures to pick from. st: {page, per, picked, last}
function reviewPager(st, total, go) {
  const pages = Math.max(1, Math.ceil(total / st.per));
  return h('span', { class: 'pager' },
    h('button', { disabled: st.page === 0, onclick: () => go(st.page - 1), 'aria-label': 'Previous page' }, icon('left')),
    h('span', { class: 'small' }, total ? `${(st.page * st.per + 1).toLocaleString()}–${Math.min(total, (st.page + 1) * st.per).toLocaleString()} of ${total.toLocaleString()}` : '0'),
    h('button', { disabled: st.page >= pages - 1, onclick: () => go(st.page + 1), 'aria-label': 'Next page' }, icon('right')));
}
// open(i): the viewer; changed(): the picks changed; badge, notes, foot: what the page says on, beside the date of and under a picture
function reviewTiles(items, st, { open, changed, badge = () => null, notes = () => null, foot = () => null }) {
  const boxes = [];
  const syncTicks = () => {
    boxes.forEach(([b, x, t]) => { b.checked = st.picked.has(x.id); t.classList.toggle('picked', b.checked); });
    changed();
  };
  const tiles = h('div', { class: 'blur-grid' }, items.map((x, i) => {
    const box = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `Select ${x.filename}` });
    const toggle = (on, shift) => {
      const a = shift && st.last != null ? items.findIndex((y) => y.id === st.last) : -1;
      for (const y of a >= 0 ? items.slice(Math.min(a, i), Math.max(a, i) + 1) : [x]) { if (on) st.picked.add(y.id); else st.picked.delete(y.id); }
      st.last = x.id;
      syncTicks();
    };
    box.addEventListener('click', (e) => { e.stopPropagation(); toggle(box.checked, e.shiftKey); });
    const tile = h('div', { class: 'blur-tile' },
      h('div', { class: 'blur-img' },
        x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb, true), alt: x.filename, loading: 'lazy', onclick: () => open(i) }) : h('div', { class: 'fd-noimg' }),
        badge(x),
        h('label', { class: 'blur-check', title: 'Select (Shift selects a range)' }, box)),
      h('div', { class: 'blur-foot', onclick: (e) => { if (e.target.closest('button')) return; box.checked = !box.checked; toggle(box.checked, e.shiftKey); } },
        h('div', { class: 'small' }, fmtDate(x.taken_at, true), UNCERTAIN.has(x.date_source) ? h('span', { class: 'warn' }, ' (approx.)') : null, notes(x)),
        h('div', { class: 'small muted dup-path', title: x.path }, x.filename, x.width ? ` · ${x.width}×${x.height}` : ''),
        foot(x)));
    boxes.push([box, x, tile]);
    return tile;
  }));
  return { tiles, syncTicks };
}

const BL = { sort: 'blur', year: '', fine: false, show: 'all', page: 0, per: Number(PREF.get('blurPer2', 60)) || 60, picked: new Set(), last: null, seq: 0 };
async function viewBlurry(v, again) {
  const seq = ++BL.seq;
  if (!again) { BL.picked.clear(); put(v, h('main', { class: 'content' }, BL.show === 'sharper' ? comparingPanel('Looking for blurry photos with a sharper copy…') : h('div', { class: 'muted' }, 'Looking for blurry photos…'))); }
  const qs = new URLSearchParams({ sort: BL.sort, limit: String(BL.per), offset: String(BL.page * BL.per), show: BL.show });
  if (BL.year) qs.set('year', BL.year);
  if (BL.fine) qs.set('fine', '1');
  const r = await guard(() => api('/api/blurry?' + qs));
  if (seq !== BL.seq) return;  // a newer one was asked for meanwhile
  if (!r) { if (!again) couldntLoad(v, () => viewBlurry(v)); return; }
  if (!r.items.length && BL.page > 0 && r.total) { BL.page = Math.floor((r.total - 1) / BL.per); return viewBlurry(v, true); }
  const st = await api('/api/status').catch(() => ({}));
  if (seq !== BL.seq) return;
  const job = st.sharpness;
  const picked = BL.picked;
  const reload = (top) => {
    if (!(S.view === 'manage' && S.tool === 'blurry' && v.isConnected)) return;
    if (top) viewBlurry(v, true).then(() => { const g = v.querySelector('.blur-view'); if (g && window.scrollY > g.offsetTop) window.scrollTo(0, g.offsetTop); });
    else keepScroll(() => viewBlurry(v, true));
  };
  const refilter = () => { BL.page = 0; picked.clear(); reload(true); };
  const sel = (label, opts, cur, onchange) => {
    const s = h('select', { 'aria-label': label }, opts.map(([k, t]) => h('option', { value: k, selected: String(cur) === String(k) }, t)));
    s.addEventListener('change', () => onchange(s.value));
    return s;
  };
  const sort = sel('Sort', [['blur', 'Blurriest first'], ['date', 'By date']], BL.sort, (x) => { BL.sort = x; refilter(); });
  const year = sel('Year', [['', 'All years'], ...r.years.map((y) => [y.y, `${y.y} (${y.n})`])], BL.year, (x) => { BL.year = x; refilter(); });
  const show = BL.fine ? null : sel('Show', r.shows.map((s) => [s.key, `${s.label}${s.n != null ? ` (${s.n.toLocaleString()})` : ''}`]), BL.show, (x) => { BL.show = x; refilter(); });
  const per = sel('Photos per page', [[24, '24 per page'], [60, '60 per page'], [120, '120 per page']], BL.per, (x) => { BL.per = Number(x); PREF.set('blurPer2', BL.per); refilter(); });
  const fine = h('input', { type: 'checkbox', checked: BL.fine });
  fine.addEventListener('change', () => { BL.fine = fine.checked; BL.show = 'all'; refilter(); });
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const pages = Math.max(1, Math.ceil(r.total / BL.per));
  const go = (p) => { BL.page = Math.max(0, Math.min(pages - 1, p)); reload(true); };
  const pager = () => reviewPager(BL, r.total, go);
  const renderBar = () => {
    headHeight();
    const ids = [...picked];
    const onPage = r.items.length && r.items.every((x) => picked.has(x.id));
    put(bar,
      h('div', { class: 'row' },
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} selected` : 'Nothing selected'),
        h('button', { onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unselect this page' : 'Select this page'),
        ids.length ? h('button', { class: 'link', onclick: () => { picked.clear(); syncTicks(); } }, 'Clear') : null,
        h('span', { class: 'spacer' }),
        !BL.fine && r.items.length ? h('button', { class: 'primary swipe-go', title: 'Go through this page one photo at a time, on the whole screen',
          onclick: () => swipeReview(r.items.map((x) => ({ key: x.id, items: [x], suggest: null, label: x.blur_pct != null ? `${x.blur_pct}% blurry` : '' })), { onDone: () => { picked.clear(); reload(); }, keep: keepFine }) }, 'Swipe review') : null,
        BL.fine
          ? h('button', { disabled: !ids.length, onclick: () => mark(ids, false) }, 'Put back on the Blurry list')
          : [h('button', { disabled: !ids.length, onclick: () => sharpenFlow(ids, () => reload()) }, 'Make sharper copies'),
            h('button', { disabled: !ids.length, onclick: () => mark(ids, true) }, 'They\'re fine'),
            h('button', { class: 'danger', disabled: !ids.length, onclick: () => deleteFlow([{ ids, keep_id: null }], () => { picked.clear(); reload(); }, { done: ifStayed(reload) }) }, 'Archive or delete…')]),
      h('div', { class: 'row small' }, BL.fine ? null : show, year, sort, per, h('label', {}, fine, ' Show ones marked fine'), reviewSizer(), h('span', { class: 'spacer' }), pager()));
  };
  const fineOnes = (ids, ok) => guard(() => api('/api/blurry/ok', { ids, ok }));
  // Keep in Swipe review is "They're fine"
  const keepFine = { says: (n) => `${n === 1 ? 'It leaves' : 'They leave'} the Blurry list and ${n === 1 ? 'isn\'t' : 'aren\'t'} offered again.`,
    save: async (ids, alone) => { const x = await fineOnes(ids, true); if (x && alone) toast(`Took ${ids.length} off the Blurry list.`); return x; } };
  const mark = async (ids, ok) => {
    const x = await fineOnes(ids, ok);
    if (x) { toast(ok ? `Took ${ids.length} off the Blurry list.` : `Put ${ids.length} back on the Blurry list.`); picked.clear(); reload(); }
  };
  const { tiles, syncTicks } = reviewTiles(r.items, BL, {
    open: (i) => openViewerList(r.items, i, () => reload(), BL.fine ? null : 'blurry'), changed: renderBar,
    badge: (x) => (x.blur_pct != null ? h('span', { class: 'blur-pct', title: `How sharp it is: ${x.sharpness}` }, `${x.blur_pct}% blurry`) : null),
    notes: (x) => [x.people ? h('span', { class: 'badge warnb', style: { marginLeft: '6px' } }, 'Someone in it') : x.maybe ? h('span', { class: 'badge grey', style: { marginLeft: '6px' } }, 'Maybe someone') : null,
      x.sharper_copy ? h('span', { class: 'badge ok', style: { marginLeft: '6px' }, title: 'You have a sharper photo like this one' }, 'Sharper copy exists') : null],
    foot: (x) => (x.copy_id ? h('button', { class: 'small ai-compare', onclick: (e) => { e.stopPropagation(); compareDialog(x, { id: x.copy_id, filename: 'sharpened copy' }); } }, 'Compare with the AI copy') : null) });
  put(v, h('main', { class: 'content blur-view' },
    h('h2', { style: { margin: 0 } }, 'Blurry ', infoTip('The % says how blurry the sharpest part is. Soft on purpose, like fog? Mark it as fine, and it leaves this list.')),
    BL.fine ? h('p', { class: 'muted' }, `${plural(r.total, 'photo')} marked as fine.`)
      : r.total ? null : h('p', { class: 'muted' }, 'No blurry photos found.'),
    job && job.state === 'working' ? h('p', { class: 'small warn' }, `Still checking photos: ${job.done.toLocaleString()} of ${job.total.toLocaleString()}`) : null,
    r.sharpened_originals && r.sharpened_originals.length ? h('div', { class: 'panel row ai-box' },
      h('span', { style: { flex: 1 } }, `${plural(r.sharpened_originals.length, 'photo still shows', 'photos still show')} in searches beside ${r.sharpened_originals.length === 1 ? 'its' : 'their'} AI-sharpened ${r.sharpened_originals.length === 1 ? 'copy' : 'copies'}.`),
      h('button', { class: 'primary', onclick: (e) => archiveOriginals(r.sharpened_originals, () => reload(), e.currentTarget) }, 'Keep only the sharpened copies')) : null,
    bar, tiles,
    pages > 1 ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null));
  syncTicks();
}

// ---------------------------------------------------------------- Archive (a page under Manage)
// Photos set aside from a review: out of searches and the Photos views, kept in _PhotoLibrary\Archive on the
// drive. Here they can be put back where they were or deleted for good to free the space.
const AR = { sort: 'newest', page: 0, per: Number(PREF.get('archivePer', 36)) || 36, picked: new Set(), last: null, seq: 0 };
async function viewArchive(v, again) {
  const seq = ++AR.seq;
  if (!again) { AR.picked.clear(); put(v, h('main', { class: 'content' }, h('div', { class: 'muted' }, 'Opening the Archive…'))); }
  const qs = new URLSearchParams({ sort: AR.sort, limit: String(AR.per), offset: String(AR.page * AR.per) });
  const r = await guard(() => api('/api/archive?' + qs));
  if (!r || S.view !== 'archive' || seq !== AR.seq) return;
  if (!r.items.length && AR.page > 0 && r.total) { AR.page = Math.floor((r.total - 1) / AR.per); return viewArchive(v, true); }
  const picked = AR.picked;
  const reload = () => { if (S.view === 'archive' && v.isConnected) keepScroll(() => viewArchive(v, true)); };
  const pages = Math.max(1, Math.ceil(r.total / AR.per));
  const go = (p) => { AR.page = Math.max(0, Math.min(pages - 1, p)); viewArchive(v, true).then(() => window.scrollTo(0, 0)); };
  const sel = (label, opts, cur, onchange) => {
    const x = h('select', { 'aria-label': label }, opts.map(([k, t]) => h('option', { value: k, selected: String(cur) === String(k) }, t)));
    x.addEventListener('change', () => onchange(x.value));
    return x;
  };
  const sort = sel('Sort', [['newest', 'Newest archived first'], ['oldest', 'Oldest archived first'], ['taken', 'By date taken'], ['biggest', 'Biggest first']],
    AR.sort, (x) => { AR.sort = x; AR.page = 0; picked.clear(); reload(); });
  const per = sel('Photos per page', [[36, '36 per page'], [64, '64 per page'], [120, '120 per page']], AR.per,
    (x) => { AR.per = Number(x); PREF.set('archivePer', AR.per); AR.page = 0; reload(); });
  const pager = () => h('span', { class: 'pager' },
    h('button', { disabled: AR.page === 0, onclick: () => go(AR.page - 1), 'aria-label': 'Previous page' }, icon('left')),
    h('span', { class: 'small' }, r.total ? `${(AR.page * AR.per + 1).toLocaleString()}–${Math.min(r.total, (AR.page + 1) * AR.per).toLocaleString()} of ${r.total.toLocaleString()}` : '0'),
    h('button', { disabled: AR.page >= pages - 1, onclick: () => go(AR.page + 1), 'aria-label': 'Next page' }, icon('right')));
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const tiles = h('div', { class: 'blur-grid archive-grid', style: { '--cols': String(AR.per >= 120 ? 8 : AR.per >= 64 ? 8 : 6) } });
  const boxes = [];
  const after = () => { picked.clear(); reload(); };
  const renderBar = () => {
    headHeight();
    const ids = [...picked];
    const onPage = r.items.length && r.items.every((x) => picked.has(x.id));
    put(bar,
      h('div', { class: 'row' },
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} selected` : 'Nothing selected'),
        r.items.length ? h('button', { onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unselect this page' : 'Select this page') : null,
        r.total > r.items.length ? h('button', { onclick: async (e) => {
          const x = await busy(e.currentTarget, 'Selecting…', () => guard(() => api('/api/archive?ids=1')));
          if (x) { x.ids.forEach((i) => picked.add(i)); syncTicks(); }
        } }, `Select all ${r.total.toLocaleString()}`) : null,
        ids.length ? h('button', { class: 'link', onclick: () => { picked.clear(); syncTicks(); } }, 'Clear') : null,
        h('span', { class: 'spacer' }),
        h('button', { disabled: !ids.length || !r.can_change, onclick: () => archiveJob('restore', [{ ids, keep_id: null }], ids.length, after, null, false, { done: reload }) },
          ids.length ? `Put back ${ids.length.toLocaleString()}` : 'Put back'),
        h('button', { class: 'danger', disabled: !ids.length || !r.can_change, onclick: () => deleteFlow([{ ids, keep_id: null }], after, { archived: true, done: ifStayed(reload) }) },
          ids.length ? `Delete ${ids.length.toLocaleString()} for good…` : 'Delete for good…')),
      h('div', { class: 'row small' }, sort, per, h('span', { class: 'spacer' }), pager()));
  };
  const syncTicks = () => { boxes.forEach(([b, x, t]) => { b.checked = picked.has(x.id); t.classList.toggle('picked', b.checked); }); renderBar(); };
  r.items.forEach((x, i) => {
    const box = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `Select ${x.filename}` });
    const tile = h('div', { class: 'blur-tile archive-tile', 'data-id': x.id });
    const toggle = (on, shift) => {
      if (shift && AR.last != null) {
        const [a, b] = [Math.min(AR.last, i), Math.max(AR.last, i)];
        for (let k = a; k <= b; k++) { if (on) picked.add(r.items[k].id); else picked.delete(r.items[k].id); }
      } else if (on) picked.add(x.id); else picked.delete(x.id);
      AR.last = i;
      syncTicks();
    };
    box.addEventListener('click', (e) => toggle(box.checked, e.shiftKey));
    boxes.push([box, x, tile]);
    put(tile,
      h('div', { class: 'blur-img' },
        x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy', onclick: () => openViewerList(r.items, i, reload, 'archive') })
          : h('div', { class: 'fd-noimg', onclick: () => openViewerList(r.items, i, reload, 'archive') }),
        h('label', { class: 'blur-check' }, box)),
      h('div', { class: 'blur-foot', onclick: (e) => { if (e.target.tagName !== 'INPUT') toggle(!picked.has(x.id), e.shiftKey); } },
        h('div', { class: 'dup-name', title: x.filename }, x.filename),
        h('div', { class: 'small muted dup-path', title: `Was in ${x.archived_from}` }, x.archived_from),
        h('div', { class: 'small muted' }, `${fmtDate(x.taken_at)} · ${fmtBytes(x.size)} · archived ${fmtDate(x.archived_at)}`)));
    add(tiles, tile);
  });
  const disk = r.disk ? h('div', { class: 'archive-space' },
    h('div', { class: 'bar' }, h('i', { style: { width: `${Math.min(100, Math.round((r.disk.used / Math.max(1, r.disk.total)) * 100))}%` } })),
    h('div', { class: 'small' }, h('b', {}, `${fmtBytes(r.disk.free)} free`), ` of ${fmtBytes(r.disk.total)} on this drive. `,
      r.total ? `The Archive takes ${fmtBytes(r.bytes)}.` : '')) : null;
  put(v, h('main', { class: 'content blur-view archive-view' },
    h('h2', { style: { margin: 0 } }, 'Archive'),
    h('p', { class: 'muted' }, r.total
      ? `${plural(r.total, 'photo')} set aside. They don't show in searches or on the Photos tab.`
      : 'Nothing archived yet. Archive a photo to set it aside without deleting it.'),
    r.can_change ? null : h('p', { class: 'small warn' }, 'This drive was set up so nothing on it is ever changed. You can look at archived photos, but not put them back or delete them.'),
    disk,
    r.old_deleted ? h('div', { style: { margin: '10px 0' } }, h('h3', { style: { margin: '0 0 6px' } }, 'From older versions'), deletedPanel()) : null,
    r.total ? [bar, tiles, pages > 1 ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null] : null));
  syncTicks();
}

// Dates: each waiting fix shows the photo with its old date and the new one, and can be undone
// (the photo gets its old date back) before anything is written. Writing asks once more, showing the photos.
function dateFixPanel() {
  const waiting = datesToSave();
  return h('div', {}, fileDatesPanel(() => waiting.reload()), earlyPanel(() => waiting.reload()), printedPanel(() => waiting.reload()), waiting.box);
}
function datesToSave() {
  const box = h('div', { class: 'panel' }, h('div', { class: 'muted small' }, 'Checking…'));
  const open = (list, i) => openViewerList(list.map((x) => ({ id: x.id, filename: x.filename || x.path.split('/').pop(), kind: x.kind || 'photo', thumb: x.thumb, taken_at: x.taken_at })), i, load);
  const pic = (x, list, i) => h('button', { class: 'fd-pic', title: 'See it bigger', onclick: () => open(list, i) },
    x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename || '', loading: 'lazy' }) : h('span', { class: 'fd-noimg' }));
  const forget = async (ids, btn) => {
    const r = await busy(btn, 'Undoing…', () => guard(() => api('/api/datefix/forget', ids === 'all' ? { all: true } : { ids })));
    if (r) { toast(r.undone === 1 ? 'Put the old date back.' : `Put the old dates back on ${r.undone.toLocaleString()} photos.`); load(); }
  };
  const load = async () => {
    const r = await api('/api/datefix').catch((e) => { put(box, h('p', { class: 'bad' }, e.message)); return null; });
    if (!r) return;
    if (window.refreshGuide) window.refreshGuide();  // the bar above says how many are left
    const undoRow = r.runs.length ? h('div', { class: 'fd-runs' }, h('h3', {}, 'Dates already saved in files'), r.runs.slice(0, 5).map((x) =>
      h('div', { class: 'fd-run' },
        h('div', { class: 'row small' }, h('b', {}, fmtDate(x.made, true)), h('span', { class: 'muted' }, plural(x.files, 'file')), h('span', { class: 'spacer' }),
          h('button', { onclick: async (e) => {
            if (!confirm(`Put the ${plural(x.files, 'file')} from ${fmtDate(x.made, true)} back exactly as before? Hand-Down Drive still remembers the fixed dates.`)) return;
            const u = await busy(e.currentTarget, 'Putting back…', () => guard(() => api('/api/datefix/undo', { run: x.run })));
            if (u) { toast(`Put back ${plural(u.restored, 'file')}${u.errors.length ? `, ${u.errors.length} couldn't be` : ''}.`); load(); }
          } }, 'Undo these')),
        x.photos && x.photos.length ? h('div', { class: 'fd-strip' }, x.photos.map((p, i) => pic(p, x.photos, i))) : null))) : null;
    if (!r.count) { put(box, h('p', { class: 'muted' }, 'No dates waiting. When you fix a date in the app, it shows up here, and you can save it in the photo\'s file too.'), undoRow); return; }
    const items = r.items;
    const rows = h('div', { class: 'fd-plans' }, items.slice(0, 300).map((x, i) => h('div', { class: 'fd-plan' },
      pic(x, items, i),
      h('div', { class: 'fd-what' },
        h('div', { class: 'dup-name', title: x.path }, x.filename || x.path.split('/').pop()),
        h('div', { class: 'small muted dup-path', title: x.path }, x.path),
        h('div', { class: 'fd-change' },
          h('span', { class: 'fd-before', title: 'The date it had' }, x.prev_taken_at ? fmtDate(x.prev_taken_at, true) : (x.current_file_date ? x.current_file_date.slice(0, 10).replaceAll(':', '-') : 'unknown before')),
          h('span', { class: 'fd-arrow', 'aria-hidden': 'true' }, icon('arrowright')),
          h('b', { class: 'fd-after', title: 'The date you fixed' }, fmtDate(x.taken_at, true))),
        h('div', { class: 'small muted' },
          x.write_date ? (x.current_file_date ? `The file says ${x.current_file_date.slice(0, 10).replaceAll(':', '-')} now.` : 'The file has no date yet.') : '',
          x.new_filename ? ` Renamed to ${x.new_filename}.` : '', x.note ? ` ${x.note}` : '')),
      h('button', { title: 'Give this photo its old date back', onclick: (e) => forget([x.id], e.currentTarget) }, 'Undo'))));
    const head = h('p', {}, `${r.count.toLocaleString()} ${r.count === 1 ? 'photo has' : 'photos have'} a date you fixed. Save it in the file, so other apps show it too.`);
    if (!r.can_write) {
      put(box, head, h('p', { class: 'small muted' }, 'This drive was set up so nothing on it is ever changed, so the dates can\'t be saved in its files. Hand-Down Drive still uses them.'), rows,
        h('div', { class: 'row', style: { marginTop: '10px' } }, h('button', { onclick: (e) => forget('all', e.currentTarget) }, 'Undo all')));
      return;
    }
    put(box, head,
      h('p', { class: 'small muted' }, `The originals are kept, and you can undo this here.${r.renames ? ` ${plural(r.renames, 'file')} with the wrong date in the name also ${r.renames === 1 ? 'gets' : 'get'} a new one.` : ''}`),
      rows,
      h('div', { class: 'row', style: { marginTop: '10px' } },
        h('button', { class: 'primary', onclick: () => {
          modal('Save these dates in the files?', h('div', {},
            h('p', {}, `This saves the date in ${plural(r.count, 'file')}${r.renames ? ` and gives ${r.renames.toLocaleString()} of them a new name` : ''}. The originals are kept, and you can undo it on this page.`),
            h('div', { class: 'fd-confirm' }, items.slice(0, 60).map((x) => h('figure', {},
              x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: '', loading: 'lazy' }) : h('span', { class: 'fd-noimg' }),
              h('figcaption', { class: 'small' }, fmtDate(x.taken_at))))),
            items.length > 60 ? h('p', { class: 'small muted' }, `…and ${(items.length - 60).toLocaleString()} more.`) : null,
            copyLine(items.map((x) => x.id))),
          (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
            const x = await busy(e.currentTarget, 'Saving the dates…', () => guard(() => api('/api/datefix/apply', {})));
            if (!x) return;
            close();
            toast(`Updated ${plural(x.done, 'file')}${x.errors.length ? `; ${x.errors.length} couldn't be changed (${x.errors[0].error})` : ''}.`);
            load();
          } }, 'Save the dates')], 'wide');
        } }, 'Save the dates in the files…'),
        h('button', { onclick: (e) => { if (confirm(`Give all ${plural(r.count, 'photo')} their old dates back?`)) forget('all', e.currentTarget); } }, 'Undo all')),
      undoRow);
  };
  load();
  return { box, reload: load };
}

// ---------------------------------------------------------------- AI sharper copies
let sharpenPoll = null;
async function sharpenFlow(ids, after) {
  const st = await guard(() => api('/api/sharpen'));
  if (!st) return;
  if (st.job && st.job.state === 'working') { toast('Sharper copies are already being made. Wait for those to finish.'); return; }
  if (!st.setup.supported) { toast('AI sharpening doesn\'t work on this computer.'); return; }
  const keepOnly = h('input', { type: 'checkbox', checked: true });
  const go = async () => {
    const j = await guard(() => api('/api/sharpen', { ids, archive_original: keepOnly.checked }));
    if (j) watchSharpen(after);
  };
  if (st.setup.installed) {
    modal(ids.length === 1 ? 'Make a sharper copy?' : `Make ${ids.length} sharper copies?`, h('div', {},
      h('p', {}, 'AI makes a sharper copy and saves it next to the original. The original doesn\'t change.'),
      h('label', { class: 'check-line' }, keepOnly, ' Then archive the originals, so you only see the sharper copies'),
      h('p', { class: 'small muted' }, 'Each copy says "Edited with AI" in the corner. It takes up to a minute for each photo.'), copyLine(ids)),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: () => { close(); go(); } }, ids.length === 1 ? 'Make the copy' : 'Make the copies')]);
    return;
  }
  const bar = h('div', { class: 'small muted' });
  let started = false, setupBtn;
  const closeIt = modal('Set up AI sharpening', h('div', {},
    h('p', {}, `This downloads a free tool called Real-ESRGAN (${st.setup.download_mb} MB). The sharpening happens on this computer, and your photos are never uploaded.`),
    h('p', { class: 'small muted' }, 'You only do this once.'), bar),
  (close) => [h('button', { onclick: () => close() }, 'Cancel'), setupBtn = h('button', { class: 'primary', onclick: async () => {
    if (started) return;
    started = true; setupBtn.disabled = true; bar.className = 'small muted'; bar.textContent = 'Starting…';
    if (!await guard(() => api('/api/sharpen/setup', {}))) { started = false; setupBtn.disabled = false; }
  } }, 'Download and set up')], '', () => clearInterval(t)); // however it's closed, stop asking
  const t = setInterval(async () => {
    if (!started) return;
    const x = await api('/api/sharpen').catch(() => null);
    if (!x) return;
    if (x.setup.state === 'downloading') bar.textContent = `Downloading… ${Math.round(x.setup.progress * 100)}%`;
    if (x.setup.state === 'failed') { // can be tried again: the button comes back
      bar.textContent = x.setup.error; bar.className = 'small bad'; started = false;
      setupBtn.disabled = false; setupBtn.textContent = 'Try again';
    }
    if (x.setup.installed) { closeIt(); toast('AI sharpening is ready.'); go(); }
  }, 700);
}

function watchSharpen(after) {
  let box = $('#sharpen-status');
  if (!box) { box = h('div', { id: 'sharpen-status', class: 'sharpen-status' }); add(document.body, box); }
  clearInterval(sharpenPoll);
  const tick = async () => {
    const x = await api('/api/sharpen').catch(() => null);
    const j = x && x.job;
    if (!j) return;
    if (j.state === 'working') { put(box, `Making sharper copies: ${j.done} of ${j.total}${j.current ? ` (${j.current})` : ''}…`); return; }
    clearInterval(sharpenPoll);
    box.remove();
    toast(j.errors.length
      ? `Made ${j.made.length} sharper ${j.made.length === 1 ? 'copy' : 'copies'}. ${j.errors.length} didn't work: ${j.errors[0].error}`
      : `Made ${j.made.length} sharper ${j.made.length === 1 ? 'copy' : 'copies'}, next to the originals.${j.archived ? ` ${plural(j.archived, 'original')} archived (Manage › Clean up › Archive).` : ''}`);
    if (after) after(j);
  };
  tick();
  sharpenPoll = setInterval(tick, 1500);
}

// The sharpened copy and its original, made easy to see (2.3: "Compare" was a small link nobody noticed).
function aiCopyBox(it, d) {
  const isCopy = !!d.sharpened_from;
  const copy = d.sharper_copies && d.sharper_copies[0];
  if (!isCopy && !copy) return null;
  const orig = isCopy ? d.sharpened_from : { id: it.id, filename: d.filename };
  const other = isCopy ? d.sharpened_from : copy;
  const sharp = isCopy ? { id: it.id, filename: d.filename } : copy;
  return h('div', { class: 'ai-box' },
    h('div', { class: 'small' }, isCopy ? h('span', {}, h('b', {}, 'AI-sharpened copy'), ` of ${d.sharpened_from.filename}.`)
      : h('span', {}, h('b', {}, 'There is an AI-sharpened copy'), ' of this photo.')),
    h('div', { class: 'row', style: { marginTop: '6px' } },
      h('button', { class: 'primary', onclick: () => compareDialog(orig, sharp) }, 'Compare before and after'),
      other && other.thumb ? h('button', { onclick: () => openViewerList([{ ...other, kind: 'photo' }], 0, viewerOnClose) },
        isCopy ? 'Open the original' : 'Open the sharpened copy') : null,
      !isCopy && !d.archived && copy ? h('button', { title: 'Sets the original aside in the Archive. You can put it back any time.',
        onclick: (e) => archiveOriginals([{ id: it.id, copy_id: copy.id }], () => { closeViewer(); }, e.currentTarget) }, 'Keep only the sharpened copy') : null));
}

// Archive originals that have a sharpened copy, after one clear question. Their stories go to the copy.
function archiveOriginals(pairs, after, btn) {
  const n = pairs.length;
  modal(n === 1 ? 'Keep only the sharpened copy?' : `Keep only the ${n.toLocaleString()} sharpened copies?`, h('div', {},
    h('p', {}, `The ${n === 1 ? 'original moves' : 'originals move'} to the Archive, so you only see the sharpened ${n === 1 ? 'copy' : 'copies'}.`),
    h('p', { class: 'small muted' }, 'Nothing is deleted, and you can put an original back any time.')),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    if (await archiveJob('archive', pairs.map((x) => ({ ids: [x.id], keep_id: x.copy_id })), n, after, e.currentTarget || btn, false, { done: after })) close();
  } }, n === 1 ? 'Archive the original' : `Archive ${n.toLocaleString()} originals`)]);
}

function compareDialog(orig, copy) {
  // one big picture you can flip, so the difference is easy to see; side by side underneath
  let showing = 'copy';
  const big = h('img', { class: 'cmp-big', src: mediaSrc(copy.id), alt: copy.filename });
  const label = h('div', { class: 'cmp-label' }, 'Sharpened');
  const flip = (to) => { showing = to; big.src = mediaSrc(to === 'copy' ? copy.id : orig.id); label.textContent = to === 'copy' ? 'Sharpened' : 'Original'; sw.forEach(([k, b]) => b.classList.toggle('on', k === to)); };
  const sw = [['orig', 'Original'], ['copy', 'Sharpened']].map(([k, t]) => [k, h('button', { class: k === showing ? 'on' : '', onclick: () => flip(k) }, t)]);
  const hold = h('button', {}, 'Hold to see the original');
  hold.addEventListener('pointerdown', () => flip('orig'));
  ['pointerup', 'pointerleave'].forEach((ev) => hold.addEventListener(ev, () => { if (showing === 'orig') flip('copy'); }));
  modal('Before and after: AI sharpening', h('div', { class: 'cmp' },
    h('div', { class: 'row cmp-switch' }, h('span', { class: 'seg' }, sw.map(([, b]) => b)), hold),
    h('div', { class: 'cmp-stage' }, big, label),
    h('details', {}, h('summary', { class: 'small' }, 'Side by side'),
      h('div', { class: 'crop-compare' },
        h('figure', {}, h('img', { class: 'cmp-img', src: mediaSrc(orig.id), alt: orig.filename }), h('figcaption', { class: 'small muted' }, `Original: ${orig.filename}`)),
        h('figure', {}, h('img', { class: 'cmp-img', src: mediaSrc(copy.id), alt: copy.filename }), h('figcaption', { class: 'small muted' }, `Sharpened: ${copy.filename}`)))),
    h('p', { class: 'small muted' }, 'Don\'t like the copy? Open it and press Archive or delete. The original is still on your drive.')),
  (close) => [h('button', { class: 'primary', onclick: close }, 'Close')]);
}

function cleanupPanel() {
  const box = h('div', { class: 'panel' }, h('div', { class: 'muted small' }, 'Checking…'));
  const load = async () => {
    const r = await api('/api/claude/cleanup', {}).catch((e) => { put(box, h('p', { class: 'bad' }, e.message)); return null; });
    if (!r) return;
    const total = r.note_keywords + r.settings_split + r.event_names;
    if (!total) { put(box, h('p', { class: 'muted' }, 'Nothing to tidy. All your AI tags are up to date.')); return; }
    put(box,
      h('p', {}, 'Earlier versions of AI tags left some untidy ones behind. Your own tags stay as they are.'),
      h('ul', {},
        r.note_keywords ? h('li', {}, `Remove ${r.note_keywords.toLocaleString()} remarks used as tags, such as "low value" or "blurry".`) : null,
        r.settings_split ? h('li', {}, `Split ${r.settings_split.toLocaleString()} joined tags such as "home; school" into separate tags, for you to check.`) : null,
        r.event_names ? h('li', {}, `Take ${r.event_names.toLocaleString()} unsure event names (${r.events} ${r.events === 1 ? "event" : "events"}) off the photos. Each event keeps the suggested name, marked "Needs a check" on the Events page.`) : null),
      r.examples.length ? h('details', {}, h('summary', { class: 'small' }, 'Examples'), h('ul', { class: 'small' }, r.examples.map((x) => h('li', {}, x)))) : null,
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: async (e) => {
        if (!confirm('Apply these fixes to the AI\'s tags?')) return;
        const x = await busy(e.currentTarget, 'Tidying…', () => guard(() => api('/api/claude/cleanup', { apply: true })));
        if (x) { toast('The older AI tags are tidied.'); S.tagsCache = null; await refreshLib(); showLibrary(); }
      } }, 'Apply these fixes')));
  };
  load();
  return box;
}

// Quick look: one picture big over the page, ← → through the list, Esc closes. opts.src(item) is the big
// picture, opts.caption(item) the line under it, opts.actions(item, done) the buttons (done(true) drops the
// item from the list and moves on), opts.keys { key: (item, done) => … } extra keys. opts.edit(item) gives
// the photo ({ id, … }) to edit: a panel beside the picture (photoedit.js) adds and renames tags, sets the
// place and event and adds stories. The panel folds away (key I) so the picture can fill the screen.
// The wheel, + - 0, a double-click and a drag zoom like on the photo's own page (addZoom).
function quickLook(list, idx, opts) {
  let i = idx;
  const img = h('img', { alt: '' });
  const cap = h('div', { class: 'ql-cap' });
  const acts = h('div', { class: 'ql-acts' });
  const count = h('span', { class: 'small ql-count' });
  const panel = opts.edit && typeof photoEditPanel === 'function' ? h('aside', { class: 'ql-panel', 'aria-label': 'Photo details' }) : null;
  const togglePanel = () => { if (!panel) return; const on = bg.classList.toggle('ql-panel-off'); PREF.set('qlpanel', !on); };
  const close = () => { bg.remove(); document.removeEventListener('keydown', onKey, true); if (opts.onClose) opts.onClose(); };
  const done = (drop) => {
    if (drop) { list.splice(i, 1); if (!list.length) { close(); return; } if (i >= list.length) i = list.length - 1; }
    show();
  };
  const show = () => {
    const it = list[i];
    stage._zoomReset();  // every picture starts fitted
    img.style.width = img.style.height = '';
    img.src = opts.src(it);
    const full = opts.full ? opts.full(it) : null;
    if (full) {  // the preview shows at once; the full picture replaces it when it has loaded
      const big = new Image();
      big.onload = () => {
        if (list[i] !== it || !bg.isConnected) return;
        // zoomed in already: the sharp picture takes exactly the place of the preview, so nothing jumps
        if (stage.classList.contains('zoomed')) { img.style.width = `${img.offsetWidth}px`; img.style.height = `${img.offsetHeight}px`; }
        img.src = full;
      };
      big.src = full;
    }
    img.alt = it.filename || '';
    put(cap, opts.caption ? opts.caption(it) : '');
    put(acts, opts.actions ? opts.actions(it, done) : null);
    count.textContent = `${i + 1} of ${list.length}`;
    $('.ql-nav.prev', bg).disabled = i === 0;
    $('.ql-nav.next', bg).disabled = i === list.length - 1;
    if (panel) quickLookPanel(panel, opts.edit(it), () => bg.isConnected && list[i] === it);
  };
  const go = (d) => { const n = i + d; if (n >= 0 && n < list.length) { i = n; show(); } };
  const onKey = (e) => {
    if (['INPUT', 'TEXTAREA', 'SELECT'].includes(e.target.tagName) || e.target.isContentEditable) return;
    // a dialog opened from quick look (add a story, change event…) has the keys while it is open
    const lastModal = [...document.querySelectorAll('.modal-bg')].pop();
    if (lastModal && (bg.compareDocumentPosition(lastModal) & Node.DOCUMENT_POSITION_FOLLOWING)) return;
    const k = e.key;
    if (k === ' ' && e.target.tagName === 'BUTTON') return;
    let used = true;
    if (k === 'Escape' || k === ' ') close();
    else if (k === 'ArrowRight') go(1);
    else if (k === 'ArrowLeft') go(-1);
    else if (e.ctrlKey || e.metaKey || e.altKey) used = false;  // Ctrl and + is the browser's own zoom
    else if (k === '+' || k === '=') stage._zoomBy(1.25);
    else if (k === '-' || k === '_') stage._zoomBy(0.8);
    else if (k === '0') stage._zoomReset();
    else if (panel && (k === 'i' || k === 'I')) togglePanel();
    else if (opts.keys && opts.keys[k.toLowerCase()]) opts.keys[k.toLowerCase()](list[i], done);
    else used = false;
    if (used) { e.preventDefault(); e.stopPropagation(); }
  };
  const stage = h('div', { class: 'ql-stage' });
  addZoom(stage, img);
  const bg = h('div', { class: 'ql-bg' + (panel ? ' ql-editing' + (PREF.get('qlpanel', true) ? '' : ' ql-panel-off') : ''), role: 'dialog', 'aria-label': 'Quick look', onclick: (e) => { if (e.target === bg || (e.target === stage && !stage.classList.contains('zoomed'))) close(); } },  // a drag that ends beside a zoomed picture doesn't close it
    h('div', { class: 'ql-main' },
      add(stage, img,
        h('button', { class: 'ql-nav prev', 'aria-label': 'Previous', onclick: () => go(-1) }, icon('left')),
        h('button', { class: 'ql-nav next', 'aria-label': 'Next', onclick: () => go(1) }, icon('right')),
        panel ? h('button', { class: 'ql-panel-toggle', 'aria-label': 'Show or hide the details', title: 'Tags, place, event and stories: show or hide (key I)', onclick: togglePanel }, withIcon('info', 'Edit details')) : null,
        h('button', { class: 'ql-close', 'aria-label': 'Close', title: 'Close (Esc)', onclick: close }, icon('close'))),
      h('div', { class: 'ql-bar' }, h('div', { class: 'ql-text' }, cap, count), acts)),
    panel);
  document.addEventListener('keydown', onKey, true);
  add(document.body, bg);
  show();
  return close;
}

const DEL = { page: 0, per: 60 };
function deletedPanel() {
  const box = h('div', { class: 'panel' }, h('div', { class: 'muted small' }, 'Loading…'));
  const src = (f, large) => `/deleted-thumb/${f.id}?${large ? 's=l&' : ''}v=${encodeURIComponent(f.deleted_at || '')}`;
  const restoreOne = async (f) => {
    const x = await guard(() => api('/api/deleted/restore', { ids: [f.id] }));
    if (x && x.restored) { toast(`Put back in ${f.path.split('/').slice(0, -1).join('/') || 'the top of the drive'}.`); return true; }
    if (x) toast(x.errors[0].error);
    return false;
  };
  const load = async () => {
    const r = await api('/api/deleted').catch(() => null);
    if (!r) return;
    if (!r.files.length) { put(box, h('p', { class: 'muted' }, 'Nothing here. Photos you set aside now go to Manage › Clean up › Archive.')); return; }
    const total = r.files.reduce((a, f) => a + (f.size || 0), 0);
    const pages = Math.max(1, Math.ceil(r.files.length / DEL.per));
    DEL.page = Math.min(DEL.page, pages - 1);
    const shown = r.files.slice(DEL.page * DEL.per, (DEL.page + 1) * DEL.per);
    const go = (p) => { DEL.page = Math.max(0, Math.min(pages - 1, p)); load(); };
    const pager = () => pages > 1 ? h('span', { class: 'pager' },
      h('button', { disabled: DEL.page === 0, onclick: () => go(DEL.page - 1), 'aria-label': 'Previous page' }, icon('left')),
      h('span', { class: 'small' }, `${(DEL.page * DEL.per + 1).toLocaleString()}–${Math.min(r.files.length, (DEL.page + 1) * DEL.per).toLocaleString()} of ${r.files.length.toLocaleString()}`),
      h('button', { disabled: DEL.page >= pages - 1, onclick: () => go(DEL.page + 1), 'aria-label': 'Next page' }, icon('right'))) : null;
    const look = (k) => quickLook(shown.slice(), k, {
      src: (f) => src(f, true),
      caption: (f) => [h('b', {}, f.path.split('/').pop()), h('span', { class: 'muted' }, ` · ${f.path.split('/').slice(0, -1).join('/')} · ${fmtBytes(f.size)}`)],
      actions: (f, done) => r.can_delete ? [h('button', { onclick: async () => { if (await restoreOne(f)) done(true); } }, 'Put back')] : null,
      onClose: load,
    });
    put(box,
      h('p', { class: 'muted' }, `${plural(r.files.length, 'file')} (${fmtBytes(total)}) that an older version of the app set aside.`),
      h('div', { class: 'row' },
        h('button', { class: 'primary', onclick: async (e) => { const x = await busy(e.currentTarget, 'Moving…', () => guard(() => api('/api/archive/adopt-deleted', {}))); if (x) { toast(`Moved ${plural(x.moved, 'file')} into the Archive.` + (x.errors.length ? ` ${x.errors.length} couldn't be moved: ${x.errors[0].error}` : '')); load(); if (box.closest('.archive-view')) keepScroll(renderView); } } }, 'Move them into the Archive'),
        h('button', { onclick: async (e) => { const x = await busy(e.currentTarget, 'Putting back…', () => guard(() => api('/api/deleted/restore', { ids: r.files.map((f) => f.id) }))); if (x) { toast(`Put back ${plural(x.restored, 'file')}.`); load(); } } }, 'Put them all back'),
        h('button', { class: 'danger', onclick: () => emptyDeleted(r.files, load) }, 'Empty Deleted for good…'),
        h('span', { class: 'spacer' }), pager()),
      h('div', { class: 'del-grid' }, shown.map((f, k) => h('div', { class: 'del-tile' + (f.present ? '' : ' gone') },
        h('button', { class: 'del-img', title: f.present ? 'See it bigger' : 'This file is no longer in the Deleted folder', onclick: () => look(k) },
          h('img', { src: src(f), alt: f.path.split('/').pop(), loading: 'lazy', onerror: (e) => { e.currentTarget.replaceWith(h('span', { class: 'del-noimg' }, f.kind === 'video' ? withIcon('play', 'video') : f.path.split('.').pop().toUpperCase())); } })),
        h('div', { class: 'del-foot' },
          h('div', { class: 'dup-name small', title: f.path }, f.path.split('/').pop()),
          h('div', { class: 'row small' }, h('span', { class: 'muted' }, fmtBytes(f.size)), h('span', { class: 'spacer' }),
            h('button', { class: 'link', onclick: async () => { if (await restoreOne(f)) load(); } }, 'Put back')))))),
      pages > 1 ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '10px' } }, pager()) : null);
  };
  load();
  return box;
}

function emptyDeleted(files, after) {
  // first question
  modal('Empty the Deleted folder?', h('p', {}, `This removes ${plural(files.length, 'file')} for good. They won't be in the Recycle Bin or Trash, and the app can't bring them back.`),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: () => {
      close();
      // second question: type DELETE
      const word = h('input', { type: 'text', placeholder: 'DELETE', autocomplete: 'off' });
      modal('Are you sure?', h('div', {}, h('p', {}, 'Type DELETE to delete these files for good.'), word),
        (close2) => [h('button', { onclick: close2 }, 'Cancel'), h('button', { class: 'danger', onclick: async (e) => {
          if (word.value.trim() !== 'DELETE') { toast('Type DELETE in capitals to confirm.'); return; }
          const r = await busy(e.currentTarget, 'Deleting…', () => guard(() => api('/api/deleted/empty', { confirm: 'DELETE' })));
          if (r) { close2(); toast(`Removed ${plural(r.removed, 'file')}, freed ${fmtBytes(r.freed)}.`); after(); }
        } }, 'Delete for good')]);
    } }, 'Continue')]);
}

// ---------------------------------------------------------------- address bar
// The app's place (tab, search, filters, open photo) lives in the URL after '#', so the browser's
// Back and Forward buttons move around inside the app and a refresh keeps your place.
let routing = false;      // true while we're applying a Back/Forward, so we don't record it again
let viewerPushed = false; // opening the viewer added a history entry that closing should undo
function routeOf() {
  if (!S.lib) return '#/';
  const p = new URLSearchParams(S.view === 'photos' && !onSearchHome() ? queryString() : '');
  if (p.get('order') === 'desc') p.delete('order');
  if (S.view === 'photos' && S.mode === 'gallery') p.set('mode', 'gallery');
  if (S.view === 'manage' && S.tool) p.set('tool', S.tool);
  if (S.view === 'manage' && S.tool === 'labels' && S.folderAt) p.set('path', S.folderAt);
  if (S.view === 'people' && S.sub) p.set('sub', S.sub);
  if (S.view === 'growing' && S.who) p.set('who', S.who);
  if (S.view === 'review' && reviewFilter) p.set('grp', reviewFilter);
  if (S.view === 'videos' && typeof videoRoute === 'function') videoRoute(p);
  if (S.view === 'documents') documentRoute(p);
  const it = $('.viewer') && vItems()[viewerIdx];
  if (it) p.set('photo', it.id);
  const qs = p.toString();
  return `#/${S.view}${qs ? '?' + qs : ''}`;
}
function splitRoute(hash) {
  const m = /^#\/(\w*)\??(.*)$/.exec(hash || '');
  return m ? { view: m[1], p: new URLSearchParams(m[2]) } : { view: '', p: new URLSearchParams() };
}
function syncRoute(mode) {
  if (routing) return;
  const r = routeOf();
  if (r === location.hash) return;
  if (!mode) {
    // typing in the search box changes one entry instead of adding one per letter
    const a = splitRoute(location.hash), b = splitRoute(r);
    const qa = a.p.get('q'), qb = b.p.get('q');
    a.p.delete('q'); b.p.delete('q');
    mode = a.view === b.view && a.p.toString() === b.p.toString() && qa && qb ? 'replace' : 'push';
  }
  if (mode === 'replace' || !location.hash) history.replaceState(null, '', r);
  else history.pushState(null, '', r);
}
const routeKey = (hash) => { const { view, p } = splitRoute(hash); p.delete('photo'); return view + '?' + p.toString(); };
let shownKey = null;
async function applyRoute() {
  const { view, p } = splitRoute(location.hash);
  let moved = false;  // an address that lives elsewhere now
  if (!S.lib && view) {
    // Back/Forward from the drive list into a library that is still open
    const st = await api('/api/status').catch(() => null);
    if (!st || !st.library) { history.replaceState(null, '', '#/'); return; }
    S.lib = st.library; S.drive = st.drive;
  }
  if (!S.lib) return;
  if (!view) { closeViewerQuiet(); return showPicker(true); }
  const key = routeKey(location.hash);
  routing = true;
  try {
    if (key !== shownKey || !$('#view')) {
      closeViewerQuiet();
      if (OLD_TABS[view]) {
        const [tab, sub] = OLD_TABS[view];
        S.view = tab;
        if (tab === 'manage') S.tool = sub; else S.sub = sub;
      } else {
        S.view = shownTabs().some(([k]) => k === view) || UNDER_MANAGE[view] || view === 'growing' ? view : 'photos';
        if (S.view === 'manage') S.tool = p.get('tool') || null;
        if (S.tool === 'labels') S.folderAt = p.get('path') || (S.folderAt == null ? null : '');
        if (S.tool === 'faces' && S.view === 'manage') { S.view = 'people'; S.tool = null; moved = true; }  // a tool of its own once: it's on the Family and friends page now
        if (S.view === 'people') S.sub = p.get('sub') || null;
        if (S.view === 'growing') S.who = p.get('who') || '';
      }
      if (S.view === 'photos') {
        S.mode = p.get('mode') === 'gallery' ? 'gallery' : 'search';
        resetFilterOnly();
        S.q = p.get('q') || '';
        S.f.tag = p.getAll('tag');
        for (const k of ['year', 'kind', 'camera', 'event', 'folder', 'since', 'priority', 'place', 'spot', 'person', 'label', 'somebody']) if (p.has(k)) S.f[k] = p.get(k);
        for (const k of ['uncertain', 'untagged', 'gps', 'dupes', 'blurry', 'shots']) S.f[k] = p.get(k) === '1';
        S.order = PHOTO_SORTS.some(([v]) => v === p.get('order')) ? p.get('order') : 'desc';
        S.seed = Number(p.get('seed')) || newSeed();
      }
      if (S.view === 'review') reviewFilter = (p.get('grp') || '').replace('Occasions', 'Events');  // an address from before the two became one
      if (S.view === 'videos' && typeof videoApplyRoute === 'function') videoApplyRoute(p);
      if (S.view === 'documents') documentApplyRoute(p);
      if (!$('#view')) showLibrary(); else { const q = $('header.top input[type=search]'); if (q) q.value = S.q; renderView(); }
    }
    const pid = Number(p.get('photo')) || null;
    if (pid && S.view === 'photos') for (let i = 0; i < 50 && loading; i++) await new Promise((r) => setTimeout(r, 100));
    const cur = $('.viewer') && vItems()[viewerIdx];
    if (!pid) closeViewerQuiet();
    else if (!cur || cur.id !== pid) {
      const idx = S.items.findIndex((x) => x.id === pid);
      if (idx >= 0) openViewer(idx);
      else { const d = await api(`/api/photo/${pid}`).catch(() => null); if (d) openViewerList([d], 0); }
      viewerPushed = false;
    }
  } finally { routing = false; }
  // an old address (#/dupes, #/places…) is rewritten to where that page lives now
  if ((OLD_TABS[view] || moved) && S.lib) { history.replaceState(null, '', routeOf()); shownKey = routeKey(location.hash); }
}
function closeViewerQuiet() {
  const v = $('.viewer');
  if (!v) return;
  v.remove();
  viewerLand();
  const cb = viewerOnClose;
  viewerForget(); viewerPushed = false;
  if (cb) cb();
}
window.addEventListener('popstate', () => { applyRoute(); });

// ---------------------------------------------------------------- updates
const UPD = { dismissed: null, status: null, listeners: new Set() };
const UPD_BUSY = ['downloading', 'waiting', 'installing', 'restarting'];
const UPD_STEP = { downloading: 'Getting the new version…', installing: 'Almost there: putting the new version in place…', restarting: 'Almost there: opening the new version…' };
const updateTitle = (u) => [h('b', {}, 'A new version is ready'), h('span', { class: 'muted' }, ` · version ${u.latest}`)];
// a new version is waiting to be installed: the Manage tab, the Updates card and the update buttons shine
const updateReady = () => !!(UPD.status && UPD.status.available && UPD.status.state !== 'restarting');
// an update that waits for a task the new version couldn't go on with (server.must_finish): what for, and how long
const updateWaits = (u) => [h('b', {}, 'The app updates when this is done'), h('div', {}, u.waiting.label
  + (u.waiting.paused ? ' · Paused' : u.waiting.eta_seconds != null ? ` · ${fmtEta(u.waiting.eta_seconds)}` : ''))];
async function answerUpdate(answer) {
  const u = await guard(() => api('/api/update/install', { answer }));
  if (!u) return;
  if (answer === 'later') UPD.dismissed = u.latest;
  UPD.status = { ...u, state: answer === 'now' ? 'installing' : 'idle' }; renderUpdateBar();
}
function updateNow(u) {
  modal('Update without waiting?', h('p', {}, `This stops: ${u.waiting.label}. What's finished is kept, but the rest won't be done until you start it again.`),
    (close) => [h('button', { onclick: close }, 'Keep waiting'),
      h('button', { class: 'primary', onclick: () => { close(); answerUpdate('now'); } }, 'Stop it and update')], 'click-only');
}
const updateWaitButtons = (u) => h('div', { class: 'row' }, h('button', { onclick: () => updateNow(u) }, 'Update now'),
  h('button', { onclick: () => answerUpdate('later') }, 'Later'));
function markUpdateShine() {
  const on = updateReady();
  const tab = document.querySelector('#tabs [data-tab="manage"]');
  if (tab) { tab.classList.toggle('shine', on); tab.title = on ? 'A new version is ready: Manage › Settings and help › Updates' : ''; }
  document.querySelectorAll('[data-tool="updates"]').forEach((c) => c.classList.toggle('shine', on));
  for (const fn of UPD.listeners) fn(UPD.status);
}
async function checkUpdate(force) {
  const u = await api('/api/update' + (force ? '?check=1' : '')).catch(() => null);
  if (u) {
    UPD.status = u; renderUpdateBar();
    if (UPD_BUSY.includes(u.state)) followUpdate(u.current);  // the page was loaded again meanwhile
  }
  return u;
}
function renderUpdateBar() {
  markUpdateShine();
  const bar = $('#update-bar');
  const u = UPD.status;
  const busy = u && UPD_BUSY.includes(u.state);
  if (!u || (!busy && u.state !== 'failed' && (!u.available || UPD.dismissed === u.latest))) { bar.hidden = true; return; }
  bar.hidden = false;
  if (u.state === 'waiting' && u.waiting) { put(bar, updateWaits(u), updateWaitButtons(u)); return; }
  if (busy) {
    if (u.state === 'downloading' && !UPD.dl) UPD.dl = { t0: Date.now(), p0: u.progress };
    if (u.state !== 'downloading') UPD.dl = null;
    const dlEta = UPD.dl && u.progress > UPD.dl.p0 + 0.02 && Date.now() - UPD.dl.t0 > 2000
      ? ' · ' + fmtEta(((Date.now() - UPD.dl.t0) / 1000) * (1 - u.progress) / (u.progress - UPD.dl.p0)) : '';
    const label = u.state === 'downloading' ? `Getting the new version… ${Math.round(u.progress * 100)}%${dlEta}`
      : UPD_STEP[u.state];
    put(bar, h('div', {}, label), h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round((u.state === 'downloading' ? u.progress : 1) * 100)}%` } })));
    return;
  }
  if (u.state === 'failed') {
    put(bar, h('div', {}, h('b', {}, 'The update didn\'t finish. '), u.error || '', ' Your photos are fine, and you can keep using this version.'),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: installUpdate }, 'Try again'),
        u.url ? h('a', { href: u.url, target: '_blank', rel: 'noopener' }, 'Get the new version') : null,
        h('button', { onclick: () => { UPD.dismissed = u.latest; UPD.status = { ...u, state: 'idle' }; renderUpdateBar(); } }, 'Close')));
    return;
  }
  put(bar, h('div', {}, updateTitle(u)),
    h('div', { class: 'row' },
      u.can_install ? h('button', { class: 'primary shine', onclick: installUpdate }, 'Update and restart')
        : h('a', { href: u.url, target: '_blank', rel: 'noopener' }, 'Get the new version'),
      h('button', { onclick: () => whatsNew(u) }, 'What\'s new'),
      h('button', { onclick: () => { UPD.dismissed = u.latest; renderUpdateBar(); } }, 'Later')),
    !u.can_install && u.blocker ? h('div', { class: 'small muted' }, u.blocker) : null);
}
// a small, safe Markdown subset for release notes: paragraphs, "- " bullets, ### headings, **bold**, [links](https://…)
function mdInline(text) {
  const out = [];
  const re = /\*\*([^*]+)\*\*|\[([^\]]+)\]\((https:\/\/[^)\s]+)\)/g;
  let last = 0, m;
  while ((m = re.exec(text))) {
    if (m.index > last) out.push(text.slice(last, m.index));
    out.push(m[1] ? h('b', {}, m[1]) : h('a', { href: m[3], target: '_blank', rel: 'noopener' }, m[2]));
    last = re.lastIndex;
  }
  if (last < text.length) out.push(text.slice(last));
  return out;
}
function mdBlock(md) {
  const box = h('div', { class: 'md' });
  let list = null, para = [];
  const flush = () => { if (para.length) { add(box, h('p', {}, mdInline(para.join(' ')))); para = []; } };
  for (const raw of (md || '').split('\n')) {
    const line = raw.trim();
    if (/^[-*] /.test(line)) { flush(); if (!list) { list = h('ul', {}); add(box, list); } add(list, h('li', {}, mdInline(line.slice(2)))); continue; }
    list = null;
    if (!line) { flush(); continue; }
    const hm = /^#{1,4}\s+(.*)$/.exec(line);
    if (hm) { flush(); add(box, h('h4', {}, mdInline(hm[1]))); continue; }
    para.push(line);
  }
  flush();
  return box;
}
function versionNotes(v) {
  // a section from CHANGELOG (summary + details) or a GitHub release body
  const body = v.summary != null ? [v.summary ? h('p', { class: 'summary' }, mdInline(v.summary)) : null, mdBlock(v.details)] : mdBlock(v.notes);
  return h('div', { class: 'release' }, h('h3', {}, `Version ${v.version}`, v.date ? h('span', { class: 'muted small' }, ` · ${v.date}`) : null), body);
}
function whatsNew(u) {
  const list = (u.changes && u.changes.length) ? u.changes : [{ version: u.latest, notes: u.notes }];
  modal(list.length > 1 ? `What's new since your version` : `What's new in ${u.latest}`,
    h('div', { class: 'notes' }, list.map(versionNotes),
      u.url ? h('p', { class: 'small' }, h('a', { href: u.url, target: '_blank', rel: 'noopener' }, 'Read this on the web')) : null),
    (close) => [h('button', { onclick: close }, 'Close'),
      u.available && u.can_install ? h('button', { class: 'primary', onclick: () => { close(); installUpdate(); } }, 'Update and restart') : null], 'click-only');
}
async function showChangelog(onlyCurrent) {
  const c = await api('/api/changelog').catch(() => null);
  if (!c || !c.versions.length) return;
  const vs = onlyCurrent ? c.versions.filter((v) => v.version === c.current) : c.versions;
  if (!vs.length) return;
  modal(onlyCurrent ? `What's new in version ${c.current}` : `What's new in ${APP_NAME}`, h('div', { class: 'notes' }, vs.map(versionNotes)),
    (close) => [h('button', { class: 'primary', onclick: close }, onlyCurrent ? 'Got it' : 'Close')]);
}
async function noticeUpdated() {
  // after an update, show what changed once
  const st = await api('/api/update').catch(() => null);
  if (!st) return;
  const seen = localStorage.getItem('fp-version');
  localStorage.setItem('fp-version', st.current);
  if (seen && seen !== st.current) showChangelog(true);
}
async function installUpdate() {
  const shown = UPD.status && UPD.status.latest;
  const u = await guard(() => api('/api/update/install', {}));
  if (!u) return;
  if (shown && u.latest && u.latest !== shown) toast(`An even newer version (${u.latest}) has come out, so you're getting that one.`);
  UPD.status = u; renderUpdateBar();
  followUpdate(u.current);
}
// follow the download, then wait for the new copy to answer and reload the page
async function followUpdate(from) {
  if (UPD.following) return;
  UPD.following = true;
  try { await untilUpdated(from); } finally { UPD.following = false; }
}
async function untilUpdated(from) {
  let gone = 0;
  for (let i = 0; i < 600; i++) {
    await new Promise((r) => setTimeout(r, 1000));
    let st = null;
    try { st = await api('/api/update'); } catch (e) { gone++; }
    if (st) {
      if (st.current !== from) { S.reloading = true; location.reload(); return; }
      if (st.state === 'idle' && st.available === false && i > 3) { UPD.status = st; renderUpdateBar(); return; }
      UPD.status = st; renderUpdateBar();
      if (st.state === 'failed' || (st.state === 'idle' && UPD.dismissed === st.latest)) return;  // (or "Later" was pressed)
      if (st.state === 'waiting') i = 0;  // that can take hours
    } else if (gone > 90) {
      put($('#update-bar'), h('div', {}, `The new version hasn't opened yet. Close this window and open ${APP_NAME} again.`));
      return;
    }
  }
}
// Manage › App on drive: a copy of the app at the top of the drive, so the drive opens on other computers of the same kind
function carryPanel() {
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  const box = h('div', { class: 'panel' }, h('div', { class: 'muted' }, 'Checking the drive…'));
  const where = S.drive ? `${S.drive.label || 'This drive'} (${S.drive.letter})` : 'This drive';
  const show = (st) => {
    if (!st) return;
    const what = st.here
      ? `You're running Hand-Down Drive from ${where}. Updates are saved there too.`
      : st.on_drive
        ? (st.up_to_date ? `${where} carries this version of Hand-Down Drive (${st.current}).`
          : `${where} carries ${st.drive_version ? 'version ' + st.drive_version : 'an older copy'} of Hand-Down Drive. This computer has ${st.current}.`)
        : `${where} doesn't have the app on it yet.`;
    const copy = h('button', { class: st.on_drive && st.up_to_date ? '' : 'primary', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Copying…', () => guard(() => api('/api/portable/copy', {})));
      if (!r) return;
      toast('Hand-Down Drive is on the drive.');
      put(out, `Saved as ${r.path}.`);
      show(r.status);
    } }, st.on_drive ? (st.up_to_date ? 'Copy it again' : 'Update the copy on the drive') : 'Put the app on this drive');
    put(box,
      h('p', {}, what),
      st.for === 'Mac' ? null : h('p', { class: 'muted' }, `On any ${st.for} computer, open the drive and double-click `, h('b', {}, st.file), '. Close the app before you unplug the drive. ',
        infoTip('Nothing is installed on that computer. A copy you hand down doesn\'t carry your product key, so it opens in the free version until someone enters a key.')),
      !st.here && st.can_copy ? h('div', { class: 'row' }, copy, st.size ? h('span', { class: 'muted small' }, `${fmtBytes(st.size)} on the drive`) : null) : null,
      !st.here && !st.can_copy && st.blocker ? h('p', { class: 'muted small' }, st.blocker) : null,
      out);
  };
  guard(() => api('/api/portable')).then(show);
  return box;
}

// Manage › Desktop icon
function desktopPanel() {
  const box = h('div', { class: 'panel' }, h('div', { class: 'muted' }, 'Checking your desktop…'));
  const show = (st) => {
    if (!st) return;
    const act = (what, label, wait, said, cls) => h('button', { class: cls, onclick: async (e) => {
      const r = await desktopIcon(what, e.currentTarget, wait);
      if (r) { toast(said); show(r); }
    } }, label);
    put(box, st.itself ? h('p', {}, 'You opened Hand-Down Drive from your desktop, so it\'s there already.')
      : st.on_desktop ? [h('p', {}, `Hand-Down Drive is ${st.menu ? 'in this computer\'s list of apps' : 'on this computer\'s desktop'}.`),
        h('div', { class: 'row' }, act('remove', st.menu ? 'Take it off the list' : 'Take it off the desktop', 'Taking it off…', `Hand-Down Drive is off your ${st.menu ? 'list of apps' : 'desktop'}. Your photos are as they were.`, ''))]
        : st.can ? [h('p', {}, st.menu ? 'Add the app to this computer\'s list of apps, so you don\'t have to look for it. ' : 'Put an icon on this computer\'s desktop, so you don\'t have to look for the app. ', desktopTip(st)),
          h('div', { class: 'row' }, act('add', st.menu ? 'Add it to my apps' : 'Put it on my desktop', 'Adding…', `Hand-Down Drive is ${st.menu ? 'in your list of apps' : 'on your desktop'}.`, 'primary'))]
          : h('p', { class: 'muted' }, st.blocker));
  };
  guard(() => api('/api/desktop-icon')).then(show);
  return box;
}

// Only when the app is in a browser tab: a window of its own ends the app when it's closed (desktop.py)
async function quitApp(e) {
  if (!await busy(e.currentTarget, 'Closing…', () => guard(() => api('/api/quit', {})))) return;
  put(document.body, h('div', { class: 'picker', role: 'status' }, brand(), h('p', {}, 'Hand-Down Drive is closed. You can close this tab.')));
}
function quitPanel() {
  return h('div', { class: 'panel' }, h('p', {}, 'Anything the app is working on stops, and goes on the next time you open it.'),
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: quitApp }, 'Close Hand-Down Drive')));
}

function updatesPanel() {
  const out = h('div', { class: 'small update-result', style: { marginTop: '8px' } });
  const intro = h('p', { class: 'muted' });
  let checking = true;
  const show = (u) => {
    if (!out.isConnected && !checking) { UPD.listeners.delete(show); return; }
    intro.textContent = `You have version ${u ? u.current : (UPD.status ? UPD.status.current : '…')}.`;
    if (checking) { put(out, 'Looking for a new version…'); return; }
    if (!u) { put(out, 'Couldn\'t look for a new version just now. Press Check again in a moment.'); return; }
    if (u.state === 'waiting' && u.waiting) { put(out, updateWaits(u), updateWaitButtons(u)); return; }
    if (UPD_BUSY.includes(u.state)) { put(out, UPD_STEP[u.state] || ''); return; }
    if (u.available) {
      put(out, h('div', { class: 'update-ready' }, updateTitle(u)),
        h('div', { class: 'row' },
          u.can_install ? h('button', { class: 'primary shine', onclick: installUpdate }, 'Update and restart')
            : u.url ? h('a', { href: u.url, target: '_blank', rel: 'noopener' }, 'Get the new version') : null,
          h('button', { onclick: () => whatsNew(u) }, `What's new in ${u.latest}`)),
        !u.can_install && u.blocker ? h('div', { class: 'small muted' }, u.blocker) : null,
        u.check_error ? h('div', { class: 'small muted' }, u.check_error) : null);
      return;
    }
    const when = u.checked_at ? ` Last checked at ${new Date(u.checked_at * 1000).toLocaleTimeString([], { hour: 'numeric', minute: '2-digit' })}.` : '';
    put(out, u.check_error || (u.not_yet ? `Version ${u.not_yet} is out, but not for this kind of computer yet. When there's a newer one for yours, you'll see it here.${when}`
      : `You're up to date.${when}`));
  };
  const check = async () => { checking = true; show(UPD.status); const u = await checkUpdate(true); checking = false; show(u || UPD.status); };
  UPD.listeners.add(show);
  show(UPD.status);
  check(); // no need to press anything: opening the page checks
  return h('div', { class: 'panel' }, intro,
    h('div', { class: 'row' }, h('button', { onclick: check }, 'Check again'),
      h('button', { onclick: () => showChangelog(false) }, 'What\'s new in each version')), out);
}
// the server checks GitHub at most every 5 minutes (updater.CHECK_EVERY) and in the background, so asking every
// minute here shows a new version within a minute of that check, while the app is open
setInterval(() => checkUpdate(false), 60 * 1000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) checkUpdate(false); });
checkUpdate(false);
noticeUpdated();
setTimeout(() => checkUpdate(false), 20000); // the first check runs in the background at start-up

function start() {
  boot().catch((e) => { put(app(), h('div', { class: 'picker' }, brand(), h('p', { class: 'bad' }, e.message))); });
}
// Start once suggest.js, home.js, keys.js and gallery.js have run too: their functions are only used if
// present, so a fast first answer from the server could otherwise draw the search page without suggestions.
if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', start, { once: true });
else start();
