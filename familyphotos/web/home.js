/* home.js: the strip under the search box on the Photos home page.
   "On this day" (photos from today's date in earlier years) or, when there are none, the latest photos.
   Loaded after app.js and uses its helpers ($, h, put, add, api, S, PREF, ...). Loads after the search box
   is ready and shows nothing if anything goes wrong. */
(function () {
  const pad = (n) => String(n).padStart(2, '0');

  function tile(list, idx) {
    const p = list[idx];
    const label = `${p.filename || 'Photo'}, ${fmtDate(p.taken_at)}`;
    const r = typeof cellRatio === 'function' ? cellRatio(p) : 1;   // the photo's own shape, as in the gallery
    const el = h('button', { class: 'home-tile', title: label, 'aria-label': label, style: { '--r': String(r) }, onclick: () => openTile(el) },
      h('img', { src: thumbSrc(p.id, p.thumb), alt: '', loading: 'lazy', decoding: 'async' }),
      p.kind === 'video' ? h('span', { class: 'home-play', 'aria-hidden': 'true' }, '▶') : null);
    el._photo = p;
    return el;
  }

  function seeYear(y) {
    S.mode = 'gallery'; S.q = ''; resetFilterOnly(); S.f.year = y; renderView();
  }

  // ---- an empty library (a new drive): the phone first, then three steps for photos kept elsewhere. Also on Manage (manage.js).
  window.firstPhotos = function () {
    const step = (n, title, text, action) => h('li', { class: 'first-step' }, h('span', { class: 'first-num', 'aria-hidden': 'true' }, String(n)),
      h('div', { class: 'first-text' }, h('b', {}, title), h('span', { class: 'muted' }, text)), action);
    // bringing them from a phone changes the library: without a key the card stays, says so, and leads to the key
    const locked = h('span', { class: 'first-key', hidden: true }, 'This part needs a key.');
    const showLock = (st) => { locked.hidden = !st || st.unlocked; };
    const start = async () => {
      const st = typeof licenceStatus === 'function' ? await licenceStatus() : null;  // asked again: a key may have been entered since
      showLock(st);
      if (st && !st.unlocked) window.needKey('', '/api/phones'); else window.openPhones();
    };
    const phone = typeof window.openPhones !== 'function' ? null : h('div', { class: 'first-phone' },
      h('div', { class: 'first-text' }, h('h2', {}, 'Bring in photos from your phone'),
        h('p', {}, 'iPhone or Android, over your home Wi-Fi. Send whole albums or only some photos. Nothing is deleted from the phone.'), locked),
      h('button', { class: 'primary big', onclick: start }, 'Start with my phone'));
    if (phone && typeof licenceStatus === 'function') licenceStatus().then(showLock);
    return h('section', { class: 'first-photos' }, phone,
      h('h3', { class: 'first-other' }, 'Already on a computer or another drive?'),
      h('ol', { class: 'first-steps' },
        step(1, 'Open the drive\'s folder', 'It opens in a window of its own. Leave what\'s already there: that\'s the app.',
          h('button', { onclick: (e) => busy(e.currentTarget, 'Opening…', () => guard(() => api('/api/drive-folder', {}))) }, 'Open the folder')),
        step(2, 'Copy your photos in', 'Drag your photo folders into that window, and wait until they\'re all copied.'),
        step(3, 'Press Refresh', 'The app finds your photos and makes a thumbnail of each one. Then you can browse.',
          h('button', { onclick: async () => { if (await guard(() => api('/api/scan', {}))) showScan(S.drive, S.lib.name); } }, 'Refresh'))));
  };

  // ---- one-line notes over the search box: a damaged library, and a drive that was handed down
  window.homeNotes = function () {
    const box = h('div', { class: 'home-notes' });
    if (S.damaged) {
      add(box, h('div', { class: 'home-note bad-note', role: 'alert' }, h('span', {}, 'Part of the file with your names and tags is damaged. Your photos are fine.'),
        h('button', { class: 'primary', onclick: (e) => openDrive(S.drive, e.currentTarget) }, 'Fix this…')));
    }
    const seen = `handedHello.${S.lib.id}`;
    if (S.lib.handed_down && !PREF.get(seen, false)) {
      const st = S.lib.stats || {};
      const card = h('section', { class: 'home-hello', 'aria-label': 'Welcome' },
        h('h2', {}, 'Welcome'),
        S.lib.note ? h('p', { class: 'hello-note' }, S.lib.note) : null,
        h('p', {}, 'Your family made this copy for you. Search for a name, a place or a year, or let the app pick a photo.'),
        h('div', { class: 'row' },
          typeof window.openLucky === 'function' && (st.photos || st.total) !== 0 ? h('button', { class: 'primary big', onclick: () => window.openLucky() }, 'Show me a photo') : null,
          h('button', { onclick: () => { PREF.set(seen, true); card.remove(); } }, 'Got it')));
      add(box, card);
    }
    if (typeof window.unhiddenNote === 'function') window.unhiddenNote(box);
    if (typeof window.sharedNotes === 'function') window.sharedNotes(box);
    if (typeof window.faceQuestion === 'function') window.faceQuestion(box);
    const off = `handedNote.${S.lib.id}`;
    if (S.lib.handed_down && !PREF.get(off, false) && typeof licenceStatus === 'function') {
      licenceStatus().then((st) => {
        if (!st || st.has_key || !st.how_url || !box.isConnected) return;
        const note = h('div', { class: 'home-note handed-note' },
          h('span', {}, 'Have photos of your own to add? ', h('a', { href: st.how_url, target: '_blank', rel: 'noopener' }, 'See how')),
          h('button', { class: 'link', 'aria-label': 'Don\'t show this again', title: 'Don\'t show this again', onclick: () => { PREF.set(off, true); note.remove(); } }, '✕'));
        add(box, note);
      });
    }
    return box;
  };

  function stillHome(el) { return el.isConnected && S.view === 'photos'; }

  window.heroExtras = async function (el) {
    // Growing up (growing.js) is one short row, so it comes first and never waits for the pictures under it
    const kids = h('div', { class: 'home-kids' }), days = h('div', {});
    put(el, kids, days);
    await Promise.all([strip(days), typeof window.growingHome === 'function' ? window.growingHome(kids) : null]);
    // then "A day from the past" (lucky.js) under it
    if (stillHome(el) && typeof window.luckyDay === 'function') window.luckyDay(el);
  };

  // "Theo was 2 and Sam was 9 months old": the children in one year's photos, oldest first
  function agesLine(people) {
    const parts = (people || []).map((p) => `${p.name} was ${p.age ? p.age : !p.months ? 'less than a month old' : `${p.months} month${p.months === 1 ? '' : 's'} old`}`);
    return parts.length > 1 ? `${parts.slice(0, -1).join(', ')} and ${parts[parts.length - 1]}` : parts[0] || '';
  }

  async function strip(el) {
    const now = new Date();
    const md = `${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
    try {
      const r = await apiRaw(`/api/onthisday?md=${md}&y=${now.getFullYear()}`);
      if (!stillHome(el)) return;
      const groups = (r.groups || []).filter((g) => g.items && g.items.length);
      if (groups.length) {
        const all = groups.flatMap((g) => g.items);
        let i = 0;
        put(el, h('section', { class: 'home-sec' },
          h('h2', { class: 'home-h' }, 'On this day',
            h('span', { class: 'muted small' }, r.window ? ` · around ${MONTHS[now.getMonth()]} ${now.getDate()}` : ` · ${MONTHS[now.getMonth()]} ${now.getDate()}`)),
          groups.map((g) => {
            const ago = now.getFullYear() - g.year;
            const ages = agesLine(g.people);
            const row = h('div', { class: 'home-row' }, g.items.map(() => tile(all, i++)));
            return h('div', { class: 'home-year' },
              h('div', { class: 'home-yh' },
                h('span', {}, `${ago} year${ago === 1 ? '' : 's'} ago · ${g.year}`, ages ? ' · ' : null, ages ? h('b', { class: 'home-ages' }, ages) : null),
                h('button', { class: 'link small', onclick: () => seeYear(g.year) }, `All of ${g.year}`)),
              row);
          })));
        return;
      }
      const latest = await apiRaw('/api/photos?order=desc&limit=40');
      if (!stillHome(el)) return;
      // only things with a picture: documents and unreadable files have no preview
      const items = (latest.items || []).filter((p) => p.thumb).slice(0, 24);
      if (!items.length) return;
      put(el, h('section', { class: 'home-sec' },
        h('h2', { class: 'home-h' }, 'Latest photos'),
        h('div', { class: 'home-row' }, items.map((_, k) => tile(items, k)))));
    } catch (e) {
      /* the home page works fine without the strip */
    }
  }
})();
