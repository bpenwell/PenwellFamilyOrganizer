/* growing.js: Growing up. One person's photos with a row for every age, newborn to now, and a then-and-now pair on
   top. Opens from the home page, from a search for one person, and from the People page (window.openGrowing).
   Loaded after app.js and uses its helpers ($, h, put, add, api, apiRaw, guard, busy, S, ...). It only looks, apart
   from saving a birth date the family types in. The words and pictures come from growing.py. */
(function () {
  const G = { pair: 0 };

  window.openGrowing = function (name) {
    S.who = name; S.view = 'growing'; G.pair = 0;
    window.scrollTo(0, 0);
    renderView();
  };

  // "3 months old", "2 years old", "less than a month old"; "about 7" when only the birth year is known
  function ageWords(p, about) {
    if (p.age === 0 && p.months != null) return !p.months ? 'less than a month old' : `${p.months} month${p.months === 1 ? '' : 's'} old`;
    if (p.age === 0) return 'under a year old';
    return `${about ? 'about ' : ''}${p.age} year${p.age === 1 ? '' : 's'} old`;
  }
  const capital = (s) => s.charAt(0).toUpperCase() + s.slice(1);
  const monthYear = (iso) => `${MONTHS[+iso.slice(5, 7) - 1]} ${iso.slice(0, 4)}`;
  const span = (r) => (monthYear(r.from) === monthYear(r.to) ? monthYear(r.from) : `${monthYear(r.from)} to ${monthYear(r.to)}`);

  // keeps the person in the middle when a picture is cropped to a print
  function focus(p) {
    if (!p.face) return null;
    const pct = (at, size) => `${Math.round(Math.min(1, Math.max(0, at + size / 2)) * 100)}%`;
    return `${pct(p.face.x, p.face.w)} ${pct(p.face.y, p.face.h)}`;
  }
  const picture = (p, large) => h('img', { src: thumbSrc(p.id, p.thumb, large), alt: '', loading: large ? 'eager' : 'lazy', decoding: 'async', style: { objectPosition: focus(p) || '' } });

  function tile(list, idx, d) {
    const p = list[idx];
    const label = `${d.name}, ${ageWords(p, d.about)}, ${fmtDate(p.taken_at)}`;
    const el = h('button', { class: 'home-tile grow-tile', title: label, 'aria-label': label, style: { '--r': String(cellRatio(p)) }, onclick: () => openTile(el) },
      picture(p), p.kind === 'video' ? h('span', { class: 'home-play', 'aria-hidden': 'true' }, '▶') : null);
    el._photo = p;
    return el;
  }

  function pairSection(d) {
    const box = h('section', { class: 'grow-pair', 'aria-label': 'Then and now' });
    const print = (list, i, word) => {
      const p = list[i];
      return h('button', { class: 'grow-print', title: 'See it bigger', onclick: () => openViewerList(list, i) },
        h('span', { class: 'grow-photo' }, picture(p, true)),
        h('span', { class: 'grow-cap' }, h('b', {}, word), h('span', {}, `${capital(ageWords(p, d.about))} · ${monthYear(p.taken_at)}`)));
    };
    const draw = () => {
      const pair = d.pairs[G.pair % d.pairs.length];
      put(box, h('div', { class: 'grow-prints' }, print(pair, 0, 'Then'), print(pair, 1, d.now ? 'Now' : 'Later')),
        d.pairs.length > 1 ? h('button', { class: 'grow-another', onclick: () => { G.pair += 1; draw(); $('.grow-another', box).focus(); } }, 'Another pair') : null);
    };
    draw();
    return box;
  }

  function ageRow(d, r) {
    const row = h('div', { class: 'home-row grow-row' });
    const fill = (items) => put(row, items.map((_, i) => tile(items, i, d)));
    fill(r.items);
    const more = r.count > r.items.length ? h('button', { class: 'link', onclick: async (e) => {
      const all = await busy(e.currentTarget, 'Loading…', () => guard(() => api(`/api/growing/age?name=${encodeURIComponent(d.name)}&key=${encodeURIComponent(r.key)}`)));
      if (!all || !row.isConnected) return;
      fill(all.items);
      if (all.items.length < r.count) more.replaceWith(h('span', { class: 'muted small' }, `The first ${all.items.length.toLocaleString()} of ${r.count.toLocaleString()}`)); else more.remove();
      $('.grow-tile', row).focus({ preventScroll: true });
    } }, `Show all ${r.count.toLocaleString()}`) : null;
    return h('section', { class: 'grow-age', 'data-age': r.key },
      h('div', { class: 'grow-head' }, h('h2', {}, `${d.about && /^\d+$/.test(r.key) && +r.key > 0 ? 'About ' : ''}${r.label}`), h('span', { class: 'muted' }, span(r)), more),
      row);
  }

  // no birth date yet, or one that can't be right: ask for it here
  function askBirth(d, v) {
    const org = organizeOn();
    const box = h('input', { type: 'text', placeholder: 'July 4 2018, or just 2018', 'aria-label': `When was ${d.name} born?`, value: d.birth_date || '', disabled: !org });
    const save = h('button', { class: 'primary', disabled: !org }, 'Save');
    const go = async () => {
      if (!box.value.trim()) { box.focus(); return; }
      const r = await busy(save, 'Saving…', () => guard(() => api('/api/people', { name: d.name, birth_date: box.value.trim() })));
      if (r && v.isConnected && S.view === 'growing') viewGrowing(v);
    };
    save.addEventListener('click', go);
    box.addEventListener('keydown', (e) => { if (e.key === 'Enter') go(); });
    return h('div', { class: 'panel grow-ask' }, h('h2', {}, `When was ${d.name} born?`),
      h('p', {}, 'The ages on this page come from the birth date.'),
      h('div', { class: 'row' }, box, save));
  }

  const seePhotos = (name) => { resetFilterOnly(); S.mode = 'search'; S.q = name; S.view = 'photos'; window.scrollTo(0, 0); showLibrary(); };

  function notes(d) {
    const many = (n, one, more) => (n === 1 ? one : `${n.toLocaleString()} ${more}`);
    const out = [];
    if (d.unsure) out.push(h('p', {}, `${many(d.unsure, '1 more photo has', 'more photos have')} no sure date, so ${d.unsure === 1 ? 'it isn\'t' : 'they aren\'t'} here. Fix a date, and the photo shows up at the right age. `,
      h('button', { class: 'link', onclick: () => { seePhotos(d.name); S.f.uncertain = true; renderView(); } }, d.unsure === 1 ? 'See it' : 'See them')));
    if (d.before) out.push(h('p', {}, `${many(d.before, '1 photo is', 'photos are')} dated before ${d.name} was born, so ${d.before === 1 ? 'its date or name is' : 'their dates or names are'} probably wrong. `,
      h('button', { class: 'link', onclick: () => { S.view = 'manage'; S.tool = 'dates'; renderView(); } }, 'Check the dates')));
    return out.length ? h('div', { class: 'grow-notes muted' }, out) : null;
  }

  async function others(name) {
    const r = await apiRaw('/api/growing/people').catch(() => null);
    return ((r && r.people) || []).filter((p) => p.name !== name);
  }
  const face = (p, onclick) => h('button', { class: 'grow-kid', onclick },
    h('span', { class: 'grow-round' }, picture(p.photo)), h('b', {}, p.name));

  window.viewGrowing = async function (v) {
    const name = S.who || '';
    put(v, h('main', { class: 'content growing' }, h('p', { class: 'muted' }, 'Loading…')));
    const [d, more] = await Promise.all([guard(() => api(`/api/growing?name=${encodeURIComponent(name)}`)), others(name)]);
    if (!v.isConnected || S.view !== 'growing' || S.who !== name) return;
    if (!d) { put(v, h('main', { class: 'content growing' }, h('p', {}, 'This page needs someone who is named in your photos.'), h('button', { onclick: () => openTab('photos') }, 'Go to Photos'))); return; }
    const rows = d.rows;
    const empty = !d.birth_date ? askBirth(d, v)
      : !d.tagged ? h('div', { class: 'panel' }, h('p', {}, `No photos have ${d.name}'s name on them yet. Name their face in a few, and they show up here by age.`),
        h('button', { class: 'primary', onclick: () => namePeople() }, 'Go to People'))
      : !rows.length ? h('div', { class: 'panel' }, h('p', {}, `None of ${d.name}'s photos has a sure date after they were born.`)) : null;
    put(v, h('main', { class: 'content growing' },
      h('header', { class: 'grow-top' },
        h('div', {}, h('h1', {}, `${d.name}, growing up`),
          rows.length ? h('p', { class: 'muted' }, `${plural(d.shown, 'photo')}, ${span({ from: rows[0].from, to: rows[rows.length - 1].to })}`) : null),
        rows.length ? h('button', { onclick: () => seePhotos(d.name) }, `All of ${d.name}'s photos`) : null),
      empty,
      d.pairs.length ? pairSection(d) : null,
      rows.map((r) => ageRow(d, r)),
      notes(d),
      !rows.length && d.birth_date && d.tagged ? askBirth(d, v) : null,
      more.length ? h('section', { class: 'grow-more' }, h('h2', {}, 'See someone else grow up'), h('div', { class: 'grow-kids' }, more.map((p) => face(p, () => window.openGrowing(p.name))))) : null));
  };
  const namePeople = () => { S.view = 'people'; S.sub = null; window.scrollTo(0, 0); renderView(); };

  // the row on the search home page: everyone who can be seen growing up
  window.growingHome = async function (el) {
    const list = await others(null);
    if (!list.length || !el.isConnected || S.view !== 'photos') return;
    add(el, h('section', { class: 'home-sec grow-home' },
      h('h2', { class: 'home-h' }, 'Growing up'),
      h('div', { class: 'grow-kids' }, list.map((p) => face(p, () => window.openGrowing(p.name))))));
  };
}());
