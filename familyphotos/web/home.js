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
    return h('button', { class: 'home-tile', title: label, 'aria-label': label, style: { '--r': String(r) }, onclick: () => openViewerList(list, idx) },
      h('img', { src: thumbSrc(p.id, p.thumb), alt: '', loading: 'lazy', decoding: 'async' }),
      p.kind === 'video' ? h('span', { class: 'home-play', 'aria-hidden': 'true' }, '▶') : null);
  }

  function seeYear(y) {
    S.mode = 'gallery'; resetFilterOnly(); S.f.year = y; renderView();
  }

  function stillHome(el) { return el.isConnected && S.view === 'photos'; }

  window.heroExtras = async function (el) {
    await strip(el);
    // then "A day from the past" (lucky.js) under it
    if (stillHome(el) && typeof window.luckyDay === 'function') window.luckyDay(el);
  };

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
            const row = h('div', { class: 'home-row' }, g.items.map(() => tile(all, i++)));
            return h('div', { class: 'home-year' },
              h('div', { class: 'home-yh' },
                h('span', {}, `${ago} year${ago === 1 ? '' : 's'} ago · ${g.year}`),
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
