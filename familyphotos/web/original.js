'use strict';
/* Manage › Original folders (oldfolders.py): the drive's folders as they were when the app first saw them, photos first. Only looks. */

const ORIG = { path: '', q: '' };

window.openOriginal = function openOriginal(path) {
  ORIG.path = path; ORIG.q = '';
  S.view = 'manage'; S.tool = 'original';
  window.scrollTo(0, 0);
  renderView();
};

window.originalPanel = async function originalPanel(box) {
  const find = h('input', { type: 'search', class: 'orig-find', placeholder: 'Find a folder by name', 'aria-label': 'Find a folder by name', value: ORIG.q });
  const body = h('div', { class: 'orig-body' });
  let turn = 0, wait = null;

  const go = (path) => { ORIG.path = path; ORIG.q = ''; find.value = ''; window.scrollTo(0, 0); draw(); };

  const card = (f) => h('button', { class: 'orig-card', 'data-path': f.path, title: f.path.replace(/\//g, ' › '), onclick: () => go(f.path) },
    h('span', { class: `orig-show n${f.show.length}`, 'aria-hidden': 'true' }, f.show.length ? f.show.map((p) => h('img', { src: thumbSrc(p.id, p.thumb), alt: '', loading: 'lazy' })) : h('span', { class: 'org-fic big' })),
    h('b', {}, f.name),
    h('span', { class: 'small muted' }, plural(f.count, 'photo or video', 'photos and videos')));

  const crumbs = (path) => {
    const parts = path ? path.split('/') : [];
    return h('nav', { class: 'orig-crumbs', 'aria-label': 'Where you are' },
      h('button', { class: 'link', disabled: !parts.length, onclick: () => go('') }, 'All folders'),
      parts.map((p, i) => [h('span', { class: 'muted', 'aria-hidden': 'true' }, '›'),
        i === parts.length - 1 ? h('b', {}, p) : h('button', { class: 'link', onclick: () => go(parts.slice(0, i + 1).join('/')) }, p)]));
  };

  const photos = (r) => {
    const list = r.items.slice();
    const grid = h('div', { class: 'orig-grid' });
    const tile = (p, i) => h('button', { class: 'home-tile orig-tile', title: p.first_name, 'aria-label': p.first_name, onclick: () => openViewerList(list, i) },
      p.thumb ? h('img', { src: thumbSrc(p.id, p.thumb), alt: '', loading: 'lazy' }) : h('span', { class: 'orig-none small' }, p.first_name),
      p.kind === 'video' ? h('span', { class: 'home-play', 'aria-hidden': 'true' }, '▶') : null);
    add(grid, ...list.map(tile));
    let next = r.start + 200;
    const more = h('button', { hidden: next >= r.own, onclick: () => busy(more, 'Loading…', async () => {
      const x = await guard(() => api(`/api/original-folders?path=${encodeURIComponent(r.path)}&start=${next}`));
      if (!x) return;
      next += 200;
      add(grid, ...x.items.map((p) => { list.push(p); return tile(p, list.length - 1); }));
      more.hidden = next >= r.own;
    }) }, 'Show more');
    return [grid, h('div', { class: 'row' }, more)];
  };

  const draw = async () => {
    const mine = ++turn;
    const r = await guard(() => api('/api/original-folders?' + (ORIG.q ? `q=${encodeURIComponent(ORIG.q)}` : `path=${encodeURIComponent(ORIG.path)}`)));
    if (mine !== turn) return;
    if (!r) { if (ORIG.path) { ORIG.path = ''; draw(); } return; }
    if (ORIG.q) {
      put(body, h('p', { class: 'muted' }, r.total ? `${plural(r.total, 'folder')} with “${ORIG.q}” in the name${r.total > r.folders.length ? `, the first ${r.folders.length} shown` : ''}` : `No folder has “${ORIG.q}” in its name.`),
        h('div', { class: 'orig-cards' }, r.folders.map(card)));
      return;
    }
    put(body, crumbs(r.path),
      r.path && r.moved ? h('p', { class: 'small muted orig-moved' }, `${r.moved === r.count ? (r.count === 1 ? 'This photo has' : 'These photos have') : `${r.moved.toLocaleString()} of these have`} been sorted into other folders since. Here ${r.count === 1 ? 'it is' : 'they are'} together as before.`) : null,
      !r.count ? h('p', { class: 'muted' }, 'There are no photos in the album yet.') : null,
      r.folders.length ? h('div', { class: 'orig-cards' }, r.folders.map(card)) : null,
      r.items.length ? photos(r) : null);
  };

  find.addEventListener('input', () => { clearTimeout(wait); wait = setTimeout(() => { ORIG.q = find.value.trim(); draw(); }, 200); });
  put(box, h('p', { class: 'org-lead' }, 'Your folders with the names you gave them, and their photos together. Sorting never changes what you see here.'), find, body);
  await draw();
};
