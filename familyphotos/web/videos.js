/* videos.js: the Videos tab. Every video on the drive as a card with its preview, length, tape number,
 * date and people, browsable by year, tape and person. The search box at the top searches the videos and
 * what was said in them (from Tape transcription); a matching line opens the video at that moment.
 * Loaded after app.js and uses its helpers ($, h, put, add, api, S, PREF, fmtDate, fmtClock, fmtHours,
 * thumbSrc, openViewerList, syncRoute, routeKey, toast). */
const VID = { q: '', year: null, tape: null, tag: null, order: 'desc', items: [], total: 0, seq: 0, tagName: {} };

function videoRoute(p) {
  if (VID.q) p.set('q', VID.q);
  if (VID.year) p.set('year', VID.year);
  if (VID.tape != null) p.set('tape', VID.tape);
  if (VID.tag) p.set('tag', VID.tag);
  if (VID.order !== 'desc') p.set('order', VID.order);
}
function videoApplyRoute(p) {
  VID.takenOff = null;
  VID.q = p.get('q') || '';
  VID.year = p.get('year') || null;
  VID.tape = p.get('tape') || null;
  VID.tag = p.get('tag') || null;
  VID.order = p.get('order') || 'desc';
}
function videoQuery(extra = {}) {
  const p = new URLSearchParams();
  if (VID.q) p.set('q', VID.q);
  if (VID.year) p.set('year', VID.year);
  if (VID.tape != null) p.set('tape', VID.tape);
  if (VID.tag) p.set('tag', VID.tag);
  p.set('order', VID.order);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p.toString();
}

// typing in the header box while on this tab
function videoSearch(text) {
  const q = text.trim();
  if (q !== VID.q) {
    // new words start a fresh search, as on the Photos tab (setWords in app.js)
    const off = takenOff(VID.takenOff, videoFilters(), { year: VID.year, tape: VID.tape, tag: VID.tag });
    clearVideoFilters();
    VID.takenOff = off;
    VID.q = q;
  }
  renderView();
}
function clearVideoSearch() { VID.q = ''; clearVideoFilters(); renderView(); }
function clearVideoFilters() { VID.year = null; VID.tape = null; VID.tag = null; VID.takenOff = null; }
// every filter that is on, as [label, its name in VID]
const videoFilters = () => [
  VID.year ? [yearsChip(VID.year), 'year'] : null,
  VID.tape != null ? [`Tape ${VID.tape}`, 'tape'] : null,
  VID.tag ? [VID.tagName[String(VID.tag)] || 'Name', 'tag'] : null].filter(Boolean);
// "12 videos match too" on the Photos tab: the same search here
function openVideosFor(q, year) {
  clearVideoFilters();
  VID.q = q || ''; VID.year = year || null;
  openTab('videos');
}

const fmtLength = (ms) => (ms ? fmtClock(ms) : '');

function viewVideos(v) {
  put(v, h('div', { class: 'layout videos-page' },
    h('aside', { class: 'side', id: 'vside' }, h('div', { class: 'muted small' }, 'Loading…')),
    h('main', { class: 'content' },
      typeof window.speechOffer === 'function' && !VID.q && !videoFilters().length ? window.speechOffer() : null,
      h('div', { class: 'chips', id: 'vchips' }),
      h('div', { id: 'vgrid', class: 'vgrid' }),
      h('div', { id: 'vmore' }))));
  loadVideos(true);
}

async function loadVideos(reset) {
  const seq = ++VID.seq;
  if (reset) { syncRoute(); shownKey = routeKey(location.hash); }
  const offset = reset ? 0 : VID.items.length;
  let r = null, err = null;
  try { r = await api('/api/videos?' + videoQuery({ offset, limit: 200 })); } catch (e) { err = e; }
  if (seq !== VID.seq || S.view !== 'videos') return;
  const grid = $('#vgrid');
  if (!grid) return;
  if (!r) {
    put(grid, h('div', { class: 'panel' }, h('p', { class: 'bad' }, `Couldn't load the videos. ${err ? err.message : ''}`),
      h('button', { onclick: () => loadVideos(true) }, 'Try again')));
    return;
  }
  if (reset) { VID.items = []; put(grid); }
  const from = VID.items.length;
  VID.items.push(...r.items);
  VID.total = r.total;
  if (reset) { videoSide(r); videoChips(r); }
  if (!VID.items.length) {
    put(grid, h('div', { class: 'empty' }, VID.q || VID.year || VID.tape || VID.tag
      ? 'No videos match that. Try fewer words, or clear the filters.'
      : 'No videos found on this drive yet.'));
  }
  for (let i = from; i < VID.items.length; i++) add(grid, videoCard(VID.items[i], i));
  const more = $('#vmore');
  if (more) put(more, VID.items.length < VID.total
    ? h('button', { class: 'vmore', onclick: () => loadVideos(false) }, `Show more (${(VID.total - VID.items.length).toLocaleString()} left)`) : null);
}

function setVid(k, val) {
  VID.takenOff = null;
  VID[k] = VID[k] != null && String(VID[k]) === String(val) ? null : val;
  renderView();
}

function videoSide(r) {
  const side = $('#vside');
  if (!side) return;
  put(side);
  const f = r.facets;
  for (const p of f.people) VID.tagName[String(p.id)] = p.name;
  add(side, countsNote(VID.q, videoFilters(), 'videos', clearVideoSearch));
  const row = (label, n, on, onclick) => h('div', { class: 'facet' + (on ? ' on' : ''), onclick }, h('span', {}, label), h('span', { class: 'n' }, n.toLocaleString()));
  const section = (title, rows) => { if (rows.length) add(side, h('h3', {}, title), rows); };
  const sum = [r.total_ms ? `${fmtHours(r.total_ms / 1000)} in all` : '', r.said ? `${r.said.toLocaleString()} with searchable speech` : ''].filter(Boolean);
  if (sum.length) add(side, h('div', { class: 'small muted vsum' }, sum.join(' · ')));
  const ord = h('select', { 'aria-label': 'Sort order' },
    [['desc', 'Newest first'], ['asc', 'Oldest first'], ['tape', 'By tape number']].map(([k, l]) => h('option', { value: k, selected: VID.order === k }, l)));
  ord.addEventListener('change', () => { VID.order = ord.value; renderView(); });
  add(side, h('h3', {}, 'Sort'), ord);
  // only what the years change is loaded again, so the list stays where it is
  section('Year', [yearPicker(f.years, f.undated, VID.year, (years) => { VID.takenOff = null; VID.year = years; loadVideos(true); })].filter(Boolean));
  section('Tapes', f.tapes.map((t) => row(`Tape ${t.tape}`, t.n, String(VID.tape) === String(t.tape), () => setVid('tape', t.tape))));
  section('Family and friends', f.people.map((p) => row(p.name, p.n, String(VID.tag) === String(p.id), () => setVid('tag', p.id))));
}

function videoChips(r) {
  const box = $('#vchips');
  if (!box) return;
  put(box);
  if (VID.takenOff) add(box, takenOffNote(VID.takenOff, () => { Object.assign(VID, VID.takenOff.saved, { takenOff: null }); renderView(); }));
  for (const c of r.chips) {
    const kind = c.type === 'tag' ? 'words' : c.type === 'years' || c.type === 'date' || c.type === 'birthday' ? 'when' : c.type === 'age' ? 'age' : c.type === 'blurry' || c.type === 'shots' ? 'look' : c.type === 'tape' ? 'tape' : c.type === 'exact' ? 'exactly' : 'words';
    add(box, h('span', { class: 'chip word', title: c.type === 'tag' ? `${c.label} in a tag or a name, or "${c.phrase}" was said` : null }, h('b', {}, kind), c.label,
      chipX(c, (q) => { VID.q = q; renderView(); })));
  }
  for (const [label, k] of videoFilters()) {
    add(box, h('span', { class: 'chip' }, h('b', {}, 'filter'), label,
      h('button', { 'aria-label': 'Remove filter', onclick: () => { VID.takenOff = null; VID[k] = null; renderView(); } }, '×')));
  }
  add(box, VID.q || videoFilters().length ? h('button', { class: 'link', onclick: clearVideoSearch }, 'Clear all') : null,
    h('span', { class: 'spacer' }), h('span', { class: 'muted small total' }, `${r.total.toLocaleString()} ${r.total === 1 ? 'video' : 'videos'}`));
}

function openVideo(idx, ms) {
  const it = VID.items[idx];
  if (ms != null) viewerSeek = { id: it.id, ms };
  openViewerList(VID.items, idx);
}

function videoCard(it, idx) {
  const title = it.tape != null ? `Tape ${it.tape}` : it.filename.replace(/\.[^.]+$/, '');
  const said = it.transcript === 'done' ? 'Searchable speech' : it.transcript === 'partial' ? 'Partly searchable speech' : it.transcript === 'failed' ? 'No sound' : '';
  return h('div', { class: 'vcard' },
    h('button', { class: 'vthumb', title: it.filename, 'aria-label': `Play ${title}`, onclick: () => openVideo(idx) },
      it.thumb ? h('img', { src: thumbSrc(it.id, it.thumb), loading: 'lazy', decoding: 'async', alt: '' }) : h('span', { class: 'vnoimg' }, icon('play')),
      it.duration_ms ? h('span', { class: 'vlen' }, fmtLength(it.duration_ms)) : null,
      h('span', { class: 'vplay', 'aria-hidden': 'true' }, icon('play'))),
    h('div', { class: 'vmeta' },
      h('div', { class: 'vtitle', title: it.filename }, title),
      h('div', { class: 'small muted' }, it.taken_at ? fmtDate(it.taken_at) : 'Unknown date', said ? ` · ${said}` : ''),
      it.people && it.people.length ? h('div', { class: 'small vpeople' }, it.people.map((n) => n.split('/').pop()).join(', ')) : null,
      it.hits ? h('div', { class: 'vhits' },
        it.hits.lines.map((l) => h('button', { class: 'vhit', title: 'Play from here', onclick: () => openVideo(idx, l.start_ms) },
          h('span', { class: 'tt' }, fmtClock(l.start_ms)), ' ', l.text)),
        it.hits.n > it.hits.lines.length ? h('div', { class: 'small muted' }, `and ${(it.hits.n - it.hits.lines.length).toLocaleString()} more`) : null) : null));
}

// ---------------------------------------------------------------- playing any video in the viewer
// Most phone videos play as they are. Camcorder, DVD and old computer videos don't, so the app makes them playable while they
// play (playable.py). That can't be wound like a file: another place is a new start there, and a slider of our own shows
// where we are. A file that should play but doesn't (an old kind of picture inside a .mov) goes the same way.
const PLAYS_AS_IS = /\.(mp4|m4v|mov|webm)$/i;
function playVideo(it, media, failed) {
  let made = false, from = 0, wanted = 0, lastTry = -1;
  media.placeNow = () => (made ? from : 0) + media.currentTime;
  const start = (s) => {
    from = Math.max(0, s);
    media.src = `/media/${it.id}/play?t=${from.toFixed(2)}`;
    media.play().catch(() => {});
  };
  const make = (s) => {
    if (made) return;
    made = true;
    media.classList.add('made');
    media.dispatchEvent(new Event('made'));
    start(s);
    api(`/api/videos/${it.id}/length`).then((r) => { media.lengthMs = r.ms; media.dispatchEvent(new Event('made')); }).catch(() => {});
  };
  media.goTo = (s) => {
    wanted = s;
    if (made) start(s);
    else if (media.readyState >= 1) media.currentTime = s;
    else media.addEventListener('loadedmetadata', () => { if (!made) media.currentTime = s; }, { once: true });
  };
  media.addEventListener('loadedmetadata', () => { if (!made && !media.videoWidth) make(wanted); });  // sound, but no picture it knows
  media.addEventListener('error', () => {
    if (!media.isConnected || !media.getAttribute('src')) return;
    if (!made) { make(wanted); return; }
    const at = media.placeNow();  // cut off while it played (a long pause, a drive that came back): on from there, once for each place
    if (media.currentTime > 0 && at !== lastTry) { lastTry = at; start(at); } else failed();
  });
  if (PLAYS_AS_IS.test(it.filename)) media.src = `/media/${it.id}`;
  else make(0);
}

function videoSlider(stage, media) {
  let held = false;
  const slide = h('input', { type: 'range', min: 0, max: 1, step: 0.1, value: 0, 'aria-label': 'Place in the video' });
  const time = h('span', { class: 'vplace-t' });
  const bar = h('div', { class: 'vplace', hidden: true }, slide, time);
  const say = () => {
    const at = held ? Number(slide.value) : media.placeNow();
    if (!held) slide.value = at;
    const clock = `${fmtClock(at * 1000)} / ${fmtClock(media.lengthMs || 0)}`;
    time.textContent = clock;
    slide.setAttribute('aria-valuetext', clock);
  };
  const show = () => {
    stage.classList.toggle('made', media.classList.contains('made'));
    bar.hidden = !(media.classList.contains('made') && media.lengthMs);
    if (!bar.hidden) { slide.max = media.lengthMs / 1000; say(); }
  };
  slide.addEventListener('input', () => { held = true; say(); });
  slide.addEventListener('change', () => { held = false; media.goTo(Number(slide.value)); say(); });
  slide.addEventListener('keydown', (e) => e.stopPropagation());  // the arrows move along the video here, not to the next photo
  media.addEventListener('timeupdate', say);
  media.addEventListener('made', show);
  stage.append(bar);
  show();
}
