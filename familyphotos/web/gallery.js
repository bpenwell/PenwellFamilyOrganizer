/* gallery.js: gallery polish that sits on top of app.js without changing it.
 *  - Tile size slider in the photo toolbar (#gtools), remembered on this computer (PREF 'tile'),
 *    applied through the --tile CSS variable; Ctrl+mouse wheel over the grid changes it too.
 *  - Tiles fade in as their picture arrives (only pictures not yet loaded are hidden, so nothing
 *    stays blank if this file fails). Sticky month headings are pure CSS in gallery.css.
 * Loaded after app.js and uses its helpers ($, h, PREF, ...). */
(() => {
  const TILE_MIN = 100, TILE_MAX = 280, TILE_DEF = 150;
  const clampTile = (px) => Math.max(TILE_MIN, Math.min(TILE_MAX, Math.round(Number(px) || TILE_DEF)));
  let tile = clampTile(PREF.get('tile', TILE_DEF));

  function applyTile(px, save) {
    tile = clampTile(px);
    document.documentElement.style.setProperty('--tile', tile + 'px');
    const r = $('#tile-size');
    if (r && Number(r.value) !== tile) r.value = String(tile);
    if (save) PREF.set('tile', tile);
  }
  applyTile(tile);

  function sizeControl() {
    const range = h('input', {
      type: 'range', id: 'tile-size', min: TILE_MIN, max: TILE_MAX, step: 10, value: tile,
      'aria-label': 'Picture size', title: 'Picture size (Ctrl + mouse wheel over the pictures works too)',
    });
    range.addEventListener('input', () => applyTile(range.value, true));
    return h('label', { class: 'tile-size' },
      h('span', { class: 'ts-small', 'aria-hidden': 'true' }, '▪'), range, h('span', { class: 'ts-big', 'aria-hidden': 'true' }, '■'));
  }

  function fadeIn(root) {
    root.querySelectorAll('.cell img:not([data-fade])').forEach((img) => {
      img.dataset.fade = '1';
      if (img.complete) return;
      img.classList.add('loading');
      const done = () => img.classList.remove('loading');
      img.addEventListener('load', done, { once: true });
      img.addEventListener('error', done, { once: true });
    });
  }

  function enhance() {
    const tools = $('#gtools');
    if (tools && !tools.querySelector('.tile-size')) tools.append(sizeControl());
    const grid = $('#grid');
    if (grid) fadeIn(grid);
  }

  let queued = false;
  new MutationObserver(() => {
    if (queued) return;
    queued = true;
    // microtask: runs before the browser paints, so new tiles never flash
    queueMicrotask(() => { queued = false; enhance(); });
  }).observe(document.body, { childList: true, subtree: true });
  enhance();

  document.addEventListener('wheel', (e) => {
    if (!(e.ctrlKey || e.metaKey) || !e.target.closest || !e.target.closest('#grid')) return;
    e.preventDefault();
    applyTile(tile + (e.deltaY < 0 ? 20 : -20), true);
  }, { passive: false });
})();
