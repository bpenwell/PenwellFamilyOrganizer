/* lucky.js: the Slideshow, opened from the random photos on the search page (carousel.js; it was "Surprise me", and "I'm feeling lucky" before
   that). Photos from anywhere in the library, full screen, one every few seconds, with a few words about each (when, how long ago,
   who and how old they were, where). Space for another one, ← to go back, P to pause (while it plays the buttons go away until the mouse moves), F to make it a favorite, D to see the whole day, Delete to archive or delete it. A theme
   (on this day, favorites, one event after the other), a person and a decade narrow it; a click on a name or an
   event under the photo does too. Also "A day from the past" on the search home page.
   Loaded after app.js and uses its helpers ($, h, put, add, api, apiRaw, toast, thumbSrc, mediaSrc,
   openViewerList, MONTHS, PREF, deleteFlow). It changes nothing by itself: only the favorite star (/api/priority) and Archive or delete, which asks first (deleteFlow). */
(function () {
  const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const SHOW_MS = 7000, IDLE_MS = 3000;
  const STAY = 6;  // photos of one event before the next one
  const reduced = () => window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;

  function dayOf(iso) {
    const [y, m, d] = iso.slice(0, 10).split('-').map(Number);
    return new Date(y, m - 1, d);
  }
  function longDate(iso) {
    const dt = dayOf(iso);
    return `${DAYS[dt.getDay()]}, ${MONTHS[dt.getMonth()]} ${dt.getDate()}, ${dt.getFullYear()}`;
  }
  function agoText(n) {
    if (n == null) return '';
    if (n <= 0) return 'This year';
    return n === 1 ? 'A year ago' : `${n} years ago`;
  }
  // "Alex (7), Sam and Jo": a click on a name keeps to photos with that person
  function names(people) {
    const known = new Set(((L.opts || {}).people || []).map((p) => p.name));
    return people.map((p, i) => {
      const text = p.age != null ? `${p.name} (${p.age})` : p.name;
      return [i ? (i === people.length - 1 ? ' and ' : ', ') : '',
        known.has(p.name) && L.filt.who !== p.name ? h('button', { class: 'lk-link', title: `Only photos with ${p.name}`, onclick: () => narrow({ who: p.name }) }, text) : text];
    });
  }
  function preload(src) {
    return new Promise((res) => {
      const im = new Image();
      im.onload = () => res(im);
      im.onerror = () => res(null);
      im.src = src;
    });
  }

  // ------------------------------------------------------------------ the full-screen page
  const L = { el: null, shown: [], at: -1, next: null, none: false, busy: false, timer: null, idle: null, playing: false, opts: null, filt: {}, went: false };

  function query() {
    const q = new URLSearchParams();
    if (L.filt.who) q.set('who', L.filt.who);
    if (L.filt.decade) q.set('decade', L.filt.decade);
    if (L.filt.theme) q.set('theme', L.filt.theme);
    if (L.filt.event) q.set('event', L.filt.event.id);
    else if (L.filt.theme === 'event' && L.shown.length) {
      const ids = L.shown.slice(-STAY).map((x) => x.event && x.event.id), now = ids[ids.length - 1];
      if (now && (ids.length < STAY || ids.some((x) => x !== now))) q.set('stay', now);
    }
    const skip = L.shown.map((x) => x.photo.id).slice(-60);
    if (skip.length) q.set('skip', skip.join(','));
    return q.toString();
  }

  // the next pick is fetched and its picture loaded while the current one is on screen, so Space is instant
  function fetchNext() {
    const key = JSON.stringify(L.filt);
    const next = { key };
    const p = apiRaw(`/api/lucky?${query()}`).then(async (r) => {
      if (r.photo) {
        next.id = r.photo.id;
        await preload(thumbSrc(r.photo.id, r.photo.thumb, true));
        new Image().src = mediaSrc(r.photo.id, r.photo.thumb);  // the sharp one is on its way too, so it doesn't pop in late
      }
      return r;
    });
    next.p = p;
    L.next = next;
    p.catch(() => {});
    return p;
  }

  async function another() {
    if (L.busy) return;
    if (L.at < L.shown.length - 1) { L.at += 1; show(L.shown[L.at]); return; }
    L.busy = true;
    try {
      let r, key;
      do {  // asked once more when somebody picked something else meanwhile
        key = JSON.stringify(L.filt);
        const pending = L.next && L.next.key === key ? L.next.p : fetchNext();
        L.next = null;
        r = await pending;
        if (!L.el) return;
      } while (key !== JSON.stringify(L.filt));
      if (!r.photo) { empty(); return; }
      L.shown.push(r);
      if (L.shown.length > 200) L.shown.shift();
      L.at = L.shown.length - 1;
      show(r);
      fetchNext();
    } catch (e) {
      toast(`Couldn't select a photo: ${e.message || e}`, e);
    } finally {
      L.busy = false;
    }
  }

  function back() {
    if (L.none ? L.at < 0 : L.at <= 0) return;
    if (!L.none) L.at -= 1;
    show(L.shown[L.at]);
  }

  // the buttons that do something with the photo on the screen, only while there is one
  function photoButtons(on) { for (const b of L.el.querySelectorAll('.lk-fav, .lk-open, .lk-del')) b.hidden = !on; }

  function empty() {
    L.none = true;
    put($('.lk-stage', L.el));
    photoButtons(false);
    $('.lk-back', L.el).disabled = L.at < 0;
    put($('.lk-cap', L.el), h('div', { class: 'lk-empty' },
      h('div', { class: 'lk-date' }, 'No photos fit'),
      h('div', { class: 'lk-ago' }, L.filt.who || L.filt.decade || L.filt.theme ? 'Try "Anything", "Anyone" and "Any time" above.' : 'Put some photos on the drive first.')));
    setPlaying(false);
  }

  function show(r) {
    const p = r.photo;
    L.none = false;
    photoButtons(true);
    const stage = $('.lk-stage', L.el);
    const img = h('img', { class: 'lk-img', alt: p.filename || 'Photo', src: thumbSrc(p.id, p.thumb, true), draggable: 'false' });
    // drift a little, a different way each time (not when the computer asks for less motion)
    img.style.setProperty('--dx', `${(Math.random() * 4 - 2).toFixed(2)}%`);
    img.style.setProperty('--dy', `${(Math.random() * 4 - 2).toFixed(2)}%`);
    const full = new Image();
    full.src = mediaSrc(p.id, p.thumb);
    (full.decode ? full.decode() : Promise.reject()).then(() => { img.src = full.src; }, () => {});
    // the photo's own colors, soft and dark, where its shape leaves the screen empty
    const glow = h('img', { class: 'lk-glow', alt: '', src: thumbSrc(p.id, p.thumb), draggable: 'false' });
    const old = [...stage.children];
    stage.append(glow, img);
    requestAnimationFrame(() => {
      glow.classList.add('on');
      img.classList.add('on');
      old.forEach((o) => { o.classList.remove('on'); o.classList.add('off'); setTimeout(() => o.remove(), 1000); });
    });
    caption(r);
    $('.lk-back', L.el).disabled = L.at <= 0;
    if (L.playing) restartTimer();
  }

  function caption(r) {
    const p = r.photo;
    const fav = (p.priority || 0) > 0;
    const when = r.sure && p.taken_at ? longDate(p.taken_at) : (r.year ? `Around ${r.year}` : 'Date unknown');
    const bits = [];
    if (r.place) bits.push(h('span', { class: 'lk-bit', title: 'Where it was taken' }, withIcon('pin', r.place)));
    const what = (r.event && r.event.name) || r.occasion;
    if (what) {
      bits.push(h('span', { class: 'lk-bit' }, icon('events'), ' ', r.event && r.event.name && !(L.filt.event && L.filt.event.id === r.event.id)
        ? h('button', { class: 'lk-link', title: 'Only photos from this event', onclick: () => narrow({ theme: 'event', event: r.event }) }, what) : what));
    }
    if (r.same_day > 1) bits.push(h('span', { class: 'lk-bit' }, h('button', { class: 'lk-link lk-day', title: 'Look through that whole day (D)', onclick: wholeDay }, `${r.same_day.toLocaleString()} photos from that day`)));
    put($('.lk-cap', L.el),
      h('div', { class: 'lk-ago' }, r.sure ? agoText(r.ago) : r.year ? 'The date is a guess' : ''),
      h('div', { class: 'lk-date' }, when),
      r.people.length ? h('div', { class: 'lk-who', title: 'Ages are on that day' }, names(r.people)) : null,
      bits.length ? h('div', { class: 'lk-bits' }, bits) : null);
    const heart = $('.lk-fav', L.el);
    heart.classList.toggle('on', fav);
    heart.setAttribute('aria-pressed', fav ? 'true' : 'false');
    heart.title = fav ? 'A favorite. Click to make it a normal photo again (F)' : 'Make it a favorite (F)';
    put(heart, icon(fav ? 'star' : 'starline'));
  }

  function current() { return L.none ? null : L.shown[L.at]; }

  async function toggleFav() {
    const r = current();
    if (!r) return;
    const want = (r.photo.priority || 0) > 0 ? 'normal' : 'favorite';
    const ok = await apiQuiet('/api/priority', { ids: [r.photo.id], level: want });
    if (!ok || !L.el) return;
    r.photo.priority = want === 'favorite' ? 1 : 0;
    caption(r);
    if (want === 'favorite') {
      const burst = h('div', { class: 'lk-burst', 'aria-hidden': 'true' }, icon('star'));
      $('.lk-stage', L.el).append(burst);
      setTimeout(() => burst.remove(), 900);
      toast('Saved as a favorite. It comes first in searches.');
    }
  }

  async function wholeDay() {
    const r = current();
    if (!r || !r.photo.taken_at) return;
    setPlaying(false);
    const d = await guard(() => api(`/api/lucky/day?date=${r.photo.taken_at.slice(0, 10)}`));
    if (!d || !d.items.length || !L.el) return;
    const idx = Math.max(0, d.items.findIndex((x) => x.id === r.photo.id));
    openViewerList(d.items, idx, () => L.el && L.el.focus());
  }

  function openHere() {
    const r = current();
    if (!r) return;
    setPlaying(false);
    openViewerList([r.photo], 0, () => L.el && L.el.focus());
  }

  function remove() {
    const r = current();
    if (!r) return;
    const ids = [r.photo.id];
    deleteFlow([{ ids, keep_id: null }], () => { if ($('.car')) $('.car').drop(ids); window.luckyDrop(ids); });
  }
  // Photos that were archived, deleted or hidden, here or on a photo's own page opened from here (viewerGone in app.js): never shown
  // again, and the next one comes straight away. Until it's there no photo is `current`, so a key can't reach the one before by mistake.
  window.luckyDrop = (ids) => {
    if (!L.el) return;
    const gone = new Set(ids), now = current();
    L.went = true;
    L.at -= L.shown.slice(0, L.at + 1).filter((r) => gone.has(r.photo.id)).length;
    L.shown = L.shown.filter((r) => !gone.has(r.photo.id));
    if (L.next && (!L.next.id || gone.has(L.next.id))) L.next = null;
    if (!now || !gone.has(now.photo.id)) { $('.lk-back', L.el).disabled = L.none ? L.at < 0 : L.at <= 0; return; }
    L.none = true;
    photoButtons(false);
    for (const x of $('.lk-stage', L.el).children) x.classList.remove('on');
    put($('.lk-cap', L.el), h('div', { class: 'lk-ago' }, 'Selecting a photo…'));
    $('.lk-back', L.el).disabled = L.at < 0;
    another();
  };

  // ---- the slideshow: a new one every few seconds. The buttons go away until the mouse moves or a key is pressed
  function restartTimer() {
    clearTimeout(L.timer);
    L.timer = setTimeout(() => {
      if (!L.el || !L.playing) return;
      if ($('.viewer, .modal-bg') || document.hidden) { restartTimer(); return; }
      another();
    }, SHOW_MS);
  }
  function setPlaying(on) {
    L.playing = on;
    if (!L.el) return;
    L.el.classList.toggle('playing', on);
    const b = $('.lk-play', L.el);
    put(b, icon(on ? 'pause' : 'play'), h('span', { class: 'lk-lbl' }, on ? ' Pause' : ' Play'));
    b.title = on ? 'Pause (P)' : `A new photo every ${SHOW_MS / 1000} seconds (P)`;
    if (on) restartTimer(); else clearTimeout(L.timer);
    awake();
  }
  function awake() {
    clearTimeout(L.idle);
    if (!L.el) return;
    L.el.classList.remove('idle');
    if (L.playing) L.idle = setTimeout(() => L.el && L.playing && L.el.classList.add('idle'), IDLE_MS);
  }

  // ---- narrowing: a theme, one person, one decade
  function narrow(to) {
    L.filt = { ...L.filt, ...to };
    if (L.filt.theme !== 'event') delete L.filt.event;
    const { event, ...keep } = L.filt;  // one event is for now, not for the next time
    PREF.set('lucky', event ? { ...keep, theme: '' } : keep);
    L.next = null;
    L.shown = L.shown.slice(0, L.at + 1);
    put($('.lk-filtbox', L.el), filters());
    L.el.focus();
    another();
  }
  function filters() {
    const o = L.opts || { people: [], decades: [], favorites: 0, events: 0, this_day: 0 };
    const only = L.filt.event;
    const themes = [['', 'Anything'], o.this_day ? ['day', o.window ? 'Around this day' : 'On this day'] : null, o.favorites ? ['fav', 'Favorites'] : null,
      o.events ? ['event', 'One event at a time'] : null, only ? ['only', only.name] : null].filter(Boolean);
    const theme = h('select', { class: 'lk-theme', 'aria-label': 'Theme', title: 'Which photos to show' },
      themes.map(([v, label]) => h('option', { value: v, selected: v === (only ? 'only' : L.filt.theme || '') }, label)));
    theme.addEventListener('change', () => narrow({ theme: theme.value, event: undefined }));
    const who = h('select', { 'aria-label': 'Who should be in it', title: 'Only photos with this person in them (people named in tags or faces)' },
      h('option', { value: '' }, 'Anyone'),
      o.people.map((p) => h('option', { value: p.name, selected: L.filt.who === p.name }, p.name)));
    const dec = h('select', { 'aria-label': 'When', title: 'Only photos from this decade (photos with a sure date)' },
      h('option', { value: '' }, 'Any time'),
      o.decades.map((d) => h('option', { value: d, selected: String(L.filt.decade) === String(d) }, `The ${d}s`)));
    who.addEventListener('change', () => narrow({ who: who.value }));
    dec.addEventListener('change', () => narrow({ decade: dec.value }));
    return h('div', { class: 'lk-filters' }, themes.length > 1 ? theme : null, o.people.length ? who : null, o.decades.length > 1 ? dec : null);
  }

  function onKey(e) {
    if (!L.el || $('.viewer') || $('.modal-bg')) return;
    awake();
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName) && e.key !== 'Escape') return;
    const k = e.key;
    if (k === ' ' && e.target.tagName === 'BUTTON') return;  // it presses the button that has the focus
    let done = true;
    if (k === 'Escape') close();
    else if (k === ' ' || k === 'ArrowRight' || (k === 'Enter' && e.target === L.el)) another();
    else if (k === 'ArrowLeft') back();
    else if (k === 'p' || k === 'P') setPlaying(!L.playing);
    else if (k === 'f' || k === 'F') toggleFav();
    else if (k === 'd' || k === 'D') wholeDay();
    else if (k === 'Delete') remove();
    else if (k === 'i' || k === 'I' || k === 'o' || k === 'O') openHere();
    else if (k === '?') done = false; // the shortcuts list
    else done = /^[0-9a-z/]$/i.test(k); // swallow other letters and numbers so tabs don't switch underneath
    if (done) { e.preventDefault(); e.stopPropagation(); }
  }

  function close() {
    if (!L.el) return;
    setPlaying(false);
    clearTimeout(L.idle);
    L.el.remove();
    L.el = null;
    window.removeEventListener('keydown', onKey, true);
    if (L.returnFocus && L.returnFocus.isConnected) L.returnFocus.focus();
    if (L.went) { if (S.view === 'photos') refreshPhotos(); else keepScroll(renderView); }  // the page behind may still show them
  }

  // `first`: the photo to begin with (the one in the middle of the search page), and it plays from there
  window.openLucky = async function (filt, first) {
    if (L.el) { another(); return; }
    L.returnFocus = document.activeElement;
    L.filt = filt || PREF.get('lucky', {}) || {};
    if (L.filt.fav) L.filt = { who: L.filt.who, decade: L.filt.decade, theme: 'fav' };  // kept by an older version
    L.shown = []; L.at = -1; L.next = null; L.none = false; L.playing = false; L.went = false;
    const btn = (cls, label, title, fn, pic) => h('button', { class: `lk-btn ${cls}`, title, 'aria-label': label, onclick: (e) => { e.currentTarget.blur(); fn(); } }, pic);
    const filtBox = h('div', { class: 'lk-filtbox' });
    L.el = h('div', { class: 'lucky', tabindex: -1, role: 'dialog', 'aria-label': 'Slideshow', onpointermove: awake, onpointerdown: awake },
      h('div', { class: 'lk-stage', onclick: (e) => { if (e.target.classList.contains('lk-img')) another(); } }),
      h('div', { class: 'lk-top' },
        h('div', { class: 'lk-title' }, icon('play'), h('span', { class: 'lk-words' }, ' Slideshow'),
          infoTip('Click the photo for another one.')),
        filtBox,
        h('button', { class: 'lk-close', onclick: close, 'aria-label': 'Close', title: 'Close (Esc)' }, icon('close'))),
      h('div', { class: 'lk-bottom' },
        h('div', { class: 'lk-cap', 'aria-live': 'polite' }, h('div', { class: 'lk-ago' }, 'Selecting a photo…')),
        h('div', { class: 'lk-bar' },
          btn('lk-back', 'Back', 'The one before (←)', back, icon('left')),
          h('button', { class: 'lk-btn lk-go primary', title: 'Another random photo (Space)', onclick: (e) => { e.currentTarget.blur(); another(); } }, h('span', { class: 'lucky-die', 'aria-hidden': 'true' }, icon('dice')), ' Another one'),
          btn('lk-play', 'Play or pause', '', () => setPlaying(!L.playing), icon('play')),
          btn('lk-fav', 'Favorite', '', toggleFav, icon('starline')),
          btn('lk-open', 'Details', 'Open the photo\'s own page: tags, date, people, map (I)', openHere, icon('info')),
          btn('lk-del', 'Archive or delete', 'Archive or delete this photo (Delete)', remove, icon('deleted')))));
    document.body.append(L.el);
    setPlaying(false);
    window.addEventListener('keydown', onKey, true);
    L.el.focus();
    if (first) { L.shown = [first]; L.at = 0; show(first); setPlaying(true); fetchNext(); } else another();
    try {
      L.opts = await apiRaw('/api/lucky/options');
      if (!L.el) return;
      // a choice kept from another day or another drive that nothing here fits any more (the last favorite was
      // un-starred, the person isn't on this drive) has no box to turn it off: drop it and pick again
      const o = L.opts, f = L.filt;
      const keep = { who: o.people.some((p) => p.name === f.who) ? f.who : '',
        decade: o.decades.length > 1 && o.decades.some((d) => String(d) === String(f.decade)) ? f.decade : '',
        theme: { day: o.this_day, fav: o.favorites, event: o.events }[f.theme] ? f.theme : '' };
      const gone = (f.who && !keep.who) || (f.decade && !keep.decade) || (f.theme && !keep.theme);
      if (gone && !filt) { L.filt = keep; PREF.set('lucky', keep); L.next = null; }
      put(filtBox, filters());
      if (current()) caption(current());  // now it's known which names can be clicked
      if (gone && !filt) { while (L.busy) await new Promise((r) => setTimeout(r, 30)); if (L.el && !first) { L.shown = []; L.at = -1; another(); } }
    } catch (e) { /* the page works without the choices */ }
  };

  // ------------------------------------------------------------------ "A day from the past" on the search home
  window.luckyDay = async function (el) {
    const box = h('section', { class: 'home-sec lk-dayhome' });
    el.append(box);
    const seen = [];
    async function load() {
      let d;
      try { d = await apiRaw(`/api/lucky/day${seen.length ? `?skip=${seen.join(',')}` : ''}`); } catch (e) { return; }
      if (!box.isConnected) return;
      if (!d.date || !d.items.length) { box.remove(); return; }
      seen.push(d.date);
      const items = d.items;
      put(box,
        h('h2', { class: 'home-h' }, 'A day from the past',
          infoTip('One day selected at random from your library.')),
        h('div', { class: 'home-yh' },
          h('span', {}, `${longDate(d.date)}${d.ago != null && d.ago > 0 ? ` · ${agoText(d.ago).toLowerCase()}` : ''}${d.event ? ` · ${d.event}` : ''}`),
          d.count > items.length ? h('span', { class: 'muted' }, `${items.length} of ${d.count}`) : null,
          h('button', { class: 'link small', onclick: load }, withIcon('dice', 'Another day'))),
        h('div', { class: 'home-row lk-dayrow' }, items.map((p) => {
          const el = h('button', { class: 'home-tile', title: `${p.filename}, ${longDate(p.taken_at)}`, 'aria-label': p.filename,
            onclick: () => openTile(el) },
          h('img', { src: thumbSrc(p.id, p.thumb), alt: '', loading: 'lazy', decoding: 'async' }));
          el._photo = p;
          return el;
        })));
    }
    await load();
  };
}());
