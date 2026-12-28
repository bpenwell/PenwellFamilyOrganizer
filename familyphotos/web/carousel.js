/* carousel.js: random photos from the whole library across the top of the search page, with the library's name over their bottom edge.
   One moves to the middle every few seconds, unless somebody points at them, types, asked for less motion or left the window open.
   Shuffle (or L) deals new ones, ← → and a swipe go one on, a click opens the photo, Slideshow shows them full screen (lucky.js).
   Loaded after app.js and lucky.js and uses their helpers. Read-only. */
(function () {
  const ASK = 14, MOVE_MS = 6000, FADE_MS = 350;
  const FEW = 8;           // with fewer photos than this there is no going round: each is shown once
  const KEEP = 40;         // the oldest ones leave the page after this many
  const QUIET_MS = 240000; // nobody touched the computer: stop, so a window left open lets the drive rest
  const seen = [];         // shown lately, so new ones come up first
  const dropped = new Set();  // archived, deleted or hidden from here: never again, also while the app is still at it
  let touched = Date.now();
  for (const ev of ['pointermove', 'pointerdown', 'keydown', 'wheel']) window.addEventListener(ev, () => { touched = Date.now(); }, { passive: true, capture: true });

  // "June 2019 · Theo (1) and Sam (3) · First steps"
  function words(r) {
    const at = r.photo.taken_at || '';
    const when = r.sure && at ? `${MONTHS[Number(at.slice(5, 7)) - 1]} ${at.slice(0, 4)}` : r.year ? `Around ${r.year}` : '';
    const who = r.people.slice(0, 3).map((p) => (p.age != null ? `${p.name} (${p.age})` : p.name)).join(', ') + (r.people.length > 3 ? ` +${r.people.length - 3}` : '');
    return [when, who, (r.event && r.event.name) || r.occasion || r.place].filter(Boolean).join(' · ');
  }

  window.photoCarousel = function () {
    let list = [], at = 0, all = false, loading = null, timer = null, shuffling = false;
    const track = h('div', { class: 'car-track' });
    const view = h('div', { class: 'car-view' }, track);
    const arrow = (cls, pic, label, d) => h('button', { class: `car-btn ${cls}`, 'aria-label': label, title: label, onclick: () => go(d) }, icon(pic));
    const prev = arrow('car-prev', 'left', 'Previous photo', -1), next = arrow('car-next', 'right', 'Next photo', 1);
    const mix = h('button', { class: 'car-btn car-mix', title: 'Show other photos (L)', 'aria-label': 'Shuffle', onclick: () => shuffle() }, withIcon('shuffle', 'Shuffle'));
    const play = h('button', { class: 'car-btn car-play', title: 'Random photos, full screen', 'aria-label': 'Slideshow', onclick: () => window.openLucky(null, list[at]) }, withIcon('play', 'Slideshow'));
    const el = h('section', { class: 'car', 'aria-label': 'Random photos' }, view, prev, next, h('div', { class: 'car-tools' }, mix, play));

    function tile(r) {
      const p = r.photo, said = words(r);
      const t = h('button', { class: 'car-tile', tabindex: -1, 'aria-label': said ? `Photo: ${said}` : 'Photo', style: { '--r': String(cellRatio(p)) }, onclick: () => open(t) },
        h('img', { src: thumbSrc(p.id, p.thumb, true), alt: '', decoding: 'async', draggable: 'false', onload: (e) => e.target.classList.add('in') }),
        said ? h('span', { class: 'car-words', 'aria-hidden': 'true' }, said) : null);
      t._r = r;
      return t;
    }
    function open(t) {
      if (swiped) return;
      const ps = list.map((r) => r.photo);
      openViewerList(ps, Math.max(0, list.indexOf(t._r)), () => { place(); wait(); });
    }

    // the photo at `at` in the middle of the page
    function place(still) {
      const t = track.children[at];
      if (!t) return;
      if (still) track.classList.add('still');
      track.style.transform = `translateX(${Math.round(view.clientWidth / 2 - t.offsetLeft - t.offsetWidth / 2)}px)`;
      [...track.children].forEach((x, i) => { x.classList.toggle('mid', i === at); x.tabIndex = i === at ? 0 : -1; });
      if (still) { void track.offsetWidth; track.classList.remove('still'); }
      prev.disabled = at === 0;
      next.disabled = all && at === list.length - 1;
    }
    async function ask() {
      const r = await apiRaw(`/api/lucky/some?n=${ASK}&skip=${seen.slice(-60).join(',')}`);
      const last = new Set(list.slice(-FEW + 1).map((x) => x.photo.id));
      const got = r.items.filter((x) => !GOING.has(x.photo.id) && !dropped.has(x.photo.id) && !last.has(x.photo.id));
      seen.push(...got.map((x) => x.photo.id));
      seen.splice(0, seen.length - 200);
      return got;
    }
    function more() {
      if (all || loading || list.length - at > 6) return loading;
      loading = ask().then((got) => {
        if (list.length > KEEP) {
          const n = at - FEW;
          list.splice(0, n); at -= n;
          [...track.children].slice(0, n).forEach((x) => x.remove());
          place(true);
        }
        list.push(...got);
        add(track, got.map(tile));
        place();
      }).catch(() => {}).finally(() => { loading = null; });
      return loading;
    }
    async function go(d) {
      if (shuffling || !list.length) return;
      if (d > 0 && at === list.length - 1) await more();
      at = Math.max(0, Math.min(list.length - 1, at + d));
      place(); wait(); more();
    }
    function wait() {
      clearTimeout(timer);
      timer = setTimeout(() => {
        if (!el.isConnected) return;
        const box = $('.hero-input'), busyNow = document.hidden || calm() || el.matches(':hover, :focus-within') || (box && box.value)
          || $('.viewer, .modal-bg, .lucky, .sg-box:not([hidden])') || Date.now() - touched > QUIET_MS || view.getBoundingClientRect().bottom < 60;
        if (busyNow || list.length < 2) { wait(); return; }
        if (all && at === list.length - 1) at = -1;
        go(1);
      }, MOVE_MS);
    }
    // a new hand, also the first one: shown once the ones in the middle have their pictures (or after a moment)
    async function shuffle() {
      if (shuffling) return;
      shuffling = true;
      track.classList.add('away');
      try {
        const [got] = await Promise.all([ask(), loading, list.length && !calm() ? new Promise((r) => setTimeout(r, FADE_MS)) : null]);
        // a library with a few photos has nothing new to deal: the same ones in another order
        const few = !list.length ? got.length < FEW : all;
        if (few && list.length) list = list.map((x) => [Math.random(), x]).sort((a, b) => a[0] - b[0]).map((x) => x[1]);
        else if (got.length) list = got;
        all = few;
        if (!list.length) { el.remove(); return; }
        at = all ? Math.floor(list.length / 2) : Math.min(3, list.length - 1);
        put(track, list.map(tile));
        el.classList.toggle('one', list.length === 1);
        place(true);
        const near = [...track.querySelectorAll('img')].slice(Math.max(0, at - 2), at + 3);
        await Promise.race([Promise.all(near.map((i) => i.decode().catch(() => {}))), new Promise((r) => setTimeout(r, 1200))]);
      } catch (e) {
        if (!list.length) el.remove();  // the page is fine without them
      } finally {
        shuffling = false;
        el.classList.remove('empty');
        track.classList.remove('away');
        wait();
      }
    }

    // a swipe, on a touch screen or a trackpad
    let from = null, swiped = false, rolled = 0, rolledAt = 0;
    view.addEventListener('pointerdown', (e) => { swiped = false; from = e.pointerType === 'mouse' ? null : e.clientX; });
    view.addEventListener('pointermove', (e) => { if (from !== null && Math.abs(e.clientX - from) > 40) { go(e.clientX < from ? 1 : -1); from = null; swiped = true; } });
    view.addEventListener('wheel', (e) => {
      if (Math.abs(e.deltaX) <= Math.abs(e.deltaY)) return;
      e.preventDefault();
      if (Date.now() - rolledAt < 450) return;
      rolled += e.deltaX;
      if (Math.abs(rolled) > 50) { go(rolled > 0 ? 1 : -1); rolled = 0; rolledAt = Date.now(); }
    }, { passive: false });
    el.addEventListener('keydown', (e) => {
      if (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight') return;
      e.preventDefault();
      const on = document.activeElement.classList.contains('car-tile');
      go(e.key === 'ArrowRight' ? 1 : -1).then(() => { if (on && track.children[at]) track.children[at].focus({ preventScroll: true }); });
    });
    new ResizeObserver(() => place(true)).observe(view);

    el.classList.add('empty');
    el.go = go;
    el.shuffle = shuffle;
    // photos that were archived, deleted or hidden: off the page at once
    el.drop = (ids) => {
      const gone = new Set(ids);
      for (const id of ids) dropped.add(id);
      const mid = list[at];
      list = list.filter((r) => !gone.has(r.photo.id));
      if (!list.length) { el.remove(); return; }
      [...track.children].forEach((t) => { if (gone.has(t._r.photo.id)) t.remove(); });
      at = list.includes(mid) ? list.indexOf(mid) : Math.min(at, list.length - 1);
      place(true); more();
    };
    shuffle();
    return el;
  };

  // L deals new photos; on any other page it goes to them. Not while typing, in the viewer or in a dialog.
  document.addEventListener('keydown', (e) => {
    if ((e.key !== 'l' && e.key !== 'L') || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    const t = e.target;
    if (t && (['INPUT', 'SELECT', 'TEXTAREA'].includes(t.tagName) || t.isContentEditable)) return;
    if ($('.viewer, .modal-bg, .lucky, .sw-bg, .ql-bg') || !$('#tabs')) return;
    e.preventDefault();
    const car = $('.car');
    if (car) { car.shuffle(); return; }
    S.mode = 'search'; S.q = ''; resetFilterOnly(); S.view = 'photos';
    renderView();
  });
}());
