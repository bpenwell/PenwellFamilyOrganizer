/* lucky.js: "Surprise me" (first called "I'm feeling lucky"). One photo from anywhere in the library, full screen, with a few words about
   it (when, how long ago, who and how old they were, where). Space for another one, ← to go back, P to let it
   shuffle on its own, F to make it a favorite, D to see the whole day. Can be narrowed to one person, one
   decade or the favorites. Also "A day from the past" on the search home page.
   Loaded after app.js and uses its helpers ($, h, put, add, api, apiRaw, toast, thumbSrc, mediaSrc,
   openViewerList, MONTHS, PREF). Read-only apart from the favorite star (/api/priority). */
(function () {
  const DAYS = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
  const SHUFFLE_MS = 7000;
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
  // "Alex, Sam and Jo" / "Alex (7) and Sam (4)"
  function names(people) {
    const ns = people.map((p) => (p.age != null ? `${p.name} (${p.age})` : p.name));
    if (ns.length <= 1) return ns.join('');
    return `${ns.slice(0, -1).join(', ')} and ${ns[ns.length - 1]}`;
  }
  function preload(src) {
    return new Promise((res) => {
      const im = new Image();
      im.onload = () => res(im);
      im.onerror = () => res(null);
      im.src = src;
    });
  }

  // ------------------------------------------------------------------ the full-screen Surprise me page
  const L = { el: null, shown: [], at: -1, next: null, busy: false, timer: null, playing: false, opts: null, filt: {} };

  function query() {
    const q = new URLSearchParams();
    if (L.filt.who) q.set('who', L.filt.who);
    if (L.filt.decade) q.set('decade', L.filt.decade);
    if (L.filt.fav) q.set('fav', '1');
    const skip = L.shown.map((x) => x.photo.id).slice(-60);
    if (skip.length) q.set('skip', skip.join(','));
    return q.toString();
  }

  // the next pick is fetched and its picture loaded while the current one is on screen, so Space is instant
  function fetchNext() {
    const key = JSON.stringify(L.filt);
    const p = apiRaw(`/api/lucky?${query()}`).then(async (r) => {
      if (r.photo) await preload(thumbSrc(r.photo.id, r.photo.thumb, true));
      return r;
    });
    L.next = { key, p };
    p.catch(() => {});
    return p;
  }

  async function another() {
    if (L.busy) return;
    if (L.at < L.shown.length - 1) { L.at += 1; show(L.shown[L.at]); return; }
    L.busy = true;
    try {
      const key = JSON.stringify(L.filt);
      const pending = L.next && L.next.key === key ? L.next.p : fetchNext();
      L.next = null;
      const r = await pending;
      if (!L.el) return;
      if (!r.photo) { empty(); return; }
      L.shown.push(r);
      if (L.shown.length > 200) L.shown.shift();
      L.at = L.shown.length - 1;
      show(r);
      fetchNext();
    } catch (e) {
      toast(`Couldn't pick a photo: ${e.message || e}`, e);
    } finally {
      L.busy = false;
    }
  }

  function back() {
    if (L.at <= 0) return;
    L.at -= 1;
    show(L.shown[L.at]);
  }

  function empty() {
    const stage = $('.lk-stage', L.el);
    stage.querySelectorAll('.lk-img').forEach((x) => x.remove());
    put($('.lk-cap', L.el), h('div', { class: 'lk-empty' },
      h('div', { class: 'lk-date' }, 'No photos fit'),
      h('div', { class: 'lk-ago' }, L.filt.who || L.filt.decade || L.filt.fav ? 'Try "Anyone" and "Any time" above.' : 'Put some photos on the drive first.')));
    setPlaying(false);
  }

  function show(r) {
    const p = r.photo;
    const stage = $('.lk-stage', L.el);
    const img = h('img', { class: 'lk-img', alt: p.filename || 'Photo', src: thumbSrc(p.id, p.thumb, true), draggable: 'false' });
    // drift a little, a different way each time (not when the computer asks for less motion)
    img.style.setProperty('--dx', `${(Math.random() * 4 - 2).toFixed(2)}%`);
    img.style.setProperty('--dy', `${(Math.random() * 4 - 2).toFixed(2)}%`);
    const full = new Image();
    full.src = mediaSrc(p.id, p.thumb);
    (full.decode ? full.decode() : Promise.reject()).then(() => { img.src = full.src; }, () => {});
    const old = [...stage.querySelectorAll('.lk-img')];
    stage.append(img);
    requestAnimationFrame(() => {
      img.classList.add('on');
      old.forEach((o) => { o.classList.remove('on'); o.classList.add('off'); setTimeout(() => o.remove(), 700); });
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
    if (r.place) bits.push(h('span', { class: 'lk-bit', title: 'Where it was taken' }, '📍 ', r.place));
    const what = (r.event && r.event.name) || r.occasion;
    if (what) bits.push(h('span', { class: 'lk-bit', title: 'The event or occasion' }, '✦ ', what));
    put($('.lk-cap', L.el),
      h('div', { class: 'lk-ago' }, r.sure ? agoText(r.ago) : 'The date is a guess'),
      h('div', { class: 'lk-date' }, when),
      r.people.length ? h('div', { class: 'lk-who', title: 'Who is in it (ages on that day, when birthdays are known)' }, names(r.people)) : null,
      bits.length ? h('div', { class: 'lk-bits' }, bits) : null);
    const heart = $('.lk-fav', L.el);
    heart.classList.toggle('on', fav);
    heart.setAttribute('aria-pressed', fav ? 'true' : 'false');
    heart.title = fav ? 'A favorite. Click to make it a normal photo again (F)' : 'Make it a favorite: favorites come first in searches and turn up more often here (F)';
    put(heart, fav ? '★' : '☆', h('span', { class: 'lk-lbl' }, fav ? ' Favorite' : ' Favorite'));
    const dayBtn = $('.lk-day', L.el);
    dayBtn.hidden = !(r.same_day > 1);
    put(dayBtn, '▦', h('span', { class: 'lk-lbl' }, ` The whole day (${r.same_day})`));
  }

  function current() { return L.shown[L.at]; }

  async function toggleFav() {
    const r = current();
    if (!r) return;
    const want = (r.photo.priority || 0) > 0 ? 'normal' : 'favorite';
    const ok = await apiQuiet('/api/priority', { ids: [r.photo.id], level: want });
    if (!ok || !L.el) return;
    r.photo.priority = want === 'favorite' ? 1 : 0;
    caption(r);
    if (want === 'favorite') {
      const burst = h('div', { class: 'lk-burst', 'aria-hidden': 'true' }, '★');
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

  // ---- shuffle play: a new one every few seconds, with a thin bar showing when
  function restartTimer() {
    clearTimeout(L.timer);
    const bar = $('.lk-progress', L.el);
    if (bar) { bar.classList.remove('run'); void bar.offsetWidth; bar.classList.add('run'); }
    L.timer = setTimeout(() => {
      if (!L.el || !L.playing) return;
      if ($('.viewer') || document.hidden) { restartTimer(); return; }
      another();
    }, SHUFFLE_MS);
  }
  function setPlaying(on) {
    L.playing = on;
    if (!L.el) return;
    L.el.classList.toggle('playing', on);
    const b = $('.lk-play', L.el);
    put(b, on ? '❚❚' : '▶', h('span', { class: 'lk-lbl' }, on ? ' Pause' : ' Shuffle play'));
    b.title = on ? 'Stop shuffling (P)' : `Show a new photo every ${SHUFFLE_MS / 1000} seconds, like a slideshow (P)`;
    if (on) restartTimer();
    else { clearTimeout(L.timer); const bar = $('.lk-progress', L.el); if (bar) bar.classList.remove('run'); }
  }

  // ---- narrowing: anyone / one person, any time / one decade, favorites only
  function filters() {
    const o = L.opts || { people: [], decades: [], favorites: 0 };
    const change = () => {
      L.filt = { who: who.value, decade: dec.value, fav: fav.checked };
      PREF.set('lucky', L.filt);
      L.next = null;
      L.shown = L.shown.slice(0, L.at + 1);
      another();
    };
    const who = h('select', { 'aria-label': 'Who should be in it', title: 'Only photos with this person in them (people named in tags or faces)' },
      h('option', { value: '' }, 'Anyone'),
      o.people.map((p) => h('option', { value: p.name, selected: L.filt.who === p.name }, p.name)));
    const dec = h('select', { 'aria-label': 'When', title: 'Only photos from this decade (photos with a sure date)' },
      h('option', { value: '' }, 'Any time'),
      o.decades.map((d) => h('option', { value: d, selected: String(L.filt.decade) === String(d) }, `The ${d}s`)));
    const fav = h('input', { type: 'checkbox', checked: !!L.filt.fav });
    who.addEventListener('change', change);
    dec.addEventListener('change', change);
    fav.addEventListener('change', change);
    return h('div', { class: 'lk-filters' },
      o.people.length ? who : null, o.decades.length > 1 ? dec : null,
      o.favorites ? h('label', { class: 'lk-check', title: `Only the ${o.favorites.toLocaleString()} photos marked as favorites` }, fav, ' ★ Favorites only') : null);
  }

  function onKey(e) {
    if (!L.el || $('.viewer') || $('.modal-bg')) return;
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    if (['INPUT', 'SELECT', 'TEXTAREA'].includes(e.target.tagName) && e.key !== 'Escape') return;
    const k = e.key;
    let done = true;
    if (k === 'Escape') close();
    else if (k === ' ' || k === 'ArrowRight' || (k === 'Enter' && e.target === L.el)) another();
    else if (k === 'ArrowLeft') back();
    else if (k === 'p' || k === 'P') setPlaying(!L.playing);
    else if (k === 'f' || k === 'F') toggleFav();
    else if (k === 'd' || k === 'D') wholeDay();
    else if (k === 'i' || k === 'I' || k === 'o' || k === 'O') openHere();
    else if (k === '?') done = false; // the shortcuts list
    else done = /^[0-9a-z/]$/i.test(k); // swallow other letters and numbers so tabs don't switch underneath
    if (done) { e.preventDefault(); e.stopPropagation(); }
  }

  function close() {
    if (!L.el) return;
    setPlaying(false);
    L.el.remove();
    L.el = null;
    window.removeEventListener('keydown', onKey, true);
    if (L.returnFocus && L.returnFocus.isConnected) L.returnFocus.focus();
  }

  window.openLucky = async function (filt) {
    if (L.el) { another(); return; }
    L.returnFocus = document.activeElement;
    L.filt = filt || PREF.get('lucky', {}) || {};
    L.shown = []; L.at = -1; L.next = null; L.playing = false;
    const btn = (cls, label, title, fn, icon) => h('button', { class: `lk-btn ${cls}`, title, 'aria-label': label, onclick: (e) => { e.currentTarget.blur(); fn(); } },
      icon, h('span', { class: 'lk-lbl' }, ` ${label}`));
    const filtBox = h('div', { class: 'lk-filtbox' });
    L.el = h('div', { class: 'lucky', tabindex: -1, role: 'dialog', 'aria-label': 'Surprise me' },
      h('div', { class: 'lk-stage', onclick: (e) => { if (e.target.classList.contains('lk-img')) another(); } }),
      h('div', { class: 'lk-progress', 'aria-hidden': 'true' }),
      h('div', { class: 'lk-top' },
        h('div', { class: 'lk-title' }, '🎲 ', h('span', {}, 'Surprise me'),
          infoTip('Opens a random photo from anywhere in your library. Press Space or click the photo for another one, ← goes back. Favorites turn up a little more often.')),
        filtBox,
        h('button', { class: 'lk-close', onclick: close, 'aria-label': 'Close', title: 'Close (Esc)' }, '✕')),
      h('div', { class: 'lk-bottom' },
        h('div', { class: 'lk-cap', 'aria-live': 'polite' }, h('div', { class: 'lk-ago' }, 'Picking a photo…')),
        h('div', { class: 'lk-bar' },
          btn('lk-back', 'Back', 'The one before (←)', back, '‹'),
          h('button', { class: 'lk-btn lk-go primary', title: 'Another random photo (Space)', onclick: (e) => { e.currentTarget.blur(); another(); } }, '🎲 Another one'),
          btn('lk-play', 'Shuffle play', '', () => setPlaying(!L.playing), '▶'),
          btn('lk-fav', 'Favorite', '', toggleFav, '☆'),
          btn('lk-day', 'The whole day', 'Every photo from that day, in the viewer (D)', wholeDay, '▦'),
          btn('lk-open', 'Details', 'Open it in the viewer: tags, date, people, map (I)', openHere, 'ⓘ'))));
    document.body.append(L.el);
    setPlaying(false);
    window.addEventListener('keydown', onKey, true);
    L.el.focus();
    another();
    try {
      L.opts = await apiRaw('/api/lucky/options');
      if (!L.el) return;
      // a choice kept from another day or another drive that nothing here fits any more (the last favorite was
      // un-starred, the person isn't on this drive) has no box to turn it off: drop it and pick again
      const o = L.opts, f = L.filt;
      const keep = { who: o.people.some((p) => p.name === f.who) ? f.who : '',
        decade: o.decades.length > 1 && o.decades.some((d) => String(d) === String(f.decade)) ? f.decade : '', fav: !!(f.fav && o.favorites) };
      const gone = (f.who && !keep.who) || (f.decade && !keep.decade) || (f.fav && !keep.fav);
      if (gone && !filt) { L.filt = keep; PREF.set('lucky', keep); L.next = null; }
      put(filtBox, filters());
      if (gone && !filt) { while (L.busy) await new Promise((r) => setTimeout(r, 30)); if (L.el) { L.shown = []; L.at = -1; another(); } }
    } catch (e) { /* the page works without the choices */ }
  };

  // the dice in the top bar, on every page
  window.luckyButton = function () {
    return h('button', { class: 'lucky-btn', title: 'Opens a random photo from anywhere in your library (L)', 'aria-label': 'Surprise me', onclick: () => window.openLucky() },
      h('span', { class: 'lucky-die', 'aria-hidden': 'true' }, '🎲'), h('span', { class: 'lucky-word' }, ' Surprise me'));
  };

  // L anywhere (not while typing, not in the viewer or a dialog) opens it
  document.addEventListener('keydown', (e) => {
    if (L.el || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    if (e.key !== 'l' && e.key !== 'L') return;
    const t = e.target;
    if (t && (['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName) || t.isContentEditable)) return;
    if ($('.viewer') || $('.modal-bg') || !$('#tabs')) return;
    e.preventDefault();
    window.openLucky();
  });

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
          infoTip('One day picked at random from your library. Click a photo to see it bigger, or press Another day for a different one.')),
        h('div', { class: 'home-yh' },
          h('span', {}, `${longDate(d.date)}${d.ago != null && d.ago > 0 ? ` · ${agoText(d.ago).toLowerCase()}` : ''}${d.event ? ` · ${d.event}` : ''}`),
          d.count > items.length ? h('span', { class: 'muted' }, `${items.length} of ${d.count}`) : null,
          h('button', { class: 'link small', title: 'Another day, picked at random', onclick: load }, '🎲 Another day')),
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
