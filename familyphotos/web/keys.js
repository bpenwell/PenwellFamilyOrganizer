/* keys.js: keyboard shortcuts and the "?" help overlay. Loaded after app.js and uses its helpers
   ($, h, modal, S, renderView, openTab, cycleTheme, setSide, sideOpen, onSearchHome).
   The photo viewer's own keys (arrows, Escape) stay in app.js; this file only lists them in the help. */
(function () {
  const TAB_KEYS = { p: 'photos', v: 'videos', d: 'documents', e: 'events', o: 'people', r: 'review', m: 'manage', a: 'archive' };
  // number keys follow the tabs shown in the top bar (Photos, Videos, Documents once there is one, Manage)
  const numTabs = () => [...document.querySelectorAll('#tabs button[data-tab]:not([hidden])')].map((b) => b.dataset.tab);
  const GROUPS = [
    ['Anywhere', [
      [['/'], 'Jump to the search box'],
      [['?'], 'Show this list of shortcuts'],
      [['g', 'p'], 'Go to Photos'],
      [['g', 'v'], 'Go to Videos'],
      [['g', 'd'], 'Go to Documents'],
      [['g', 'e'], 'Go to Events'],
      [['g', 'o'], 'Go to Family and friends'],
      [['g', 'r'], 'Go to AI suggestions'],
      [['g', 'm'], 'Go to Manage'],
      [['g', 'a'], 'Go to Archive'],
      [['1'], '…', '4', 'Go to a tab, in the order of the top bar'],
      [['t'], 'Switch light / dark look'],
      [['l'], 'Other random photos on the search page'],
    ]],
    ['Search page', [
      [['←'], 'The random photo before (while the search box is empty)'],
      [['→'], 'The next one'],
    ]],
    ['Slideshow', [
      [['Space'], 'Another random photo'],
      [['←'], 'The one before'],
      [['p'], 'Pause, or go on'],
      [['f'], 'Make it a favorite (or not)'],
      [['d'], 'Every photo from that day'],
      [['i'], 'Open the photo\'s own page'],
      [['Delete'], 'Archive or delete the photo (asks first)'],
      [['Esc'], 'Close'],
    ]],
    ['Photos', [
      [['f'], 'Show or hide the filters'],
      [['Ctrl', 'click'], 'Select several photos'],
      [['Shift', 'click'], 'Select every photo in between'],
      [['Enter'], 'Open the highlighted photo'],
      [['Space'], 'Select the highlighted photo'],
      [['Esc'], 'Unselect all photos'],
    ]],
    ['AI suggestions (a card)', [
      [['Space'], 'Select the highlighted photo'],
      [['Shift', 'click'], 'Select every photo in between'],
      [['Ctrl', 'a'], 'Select every photo on the card'],
      [['Delete'], 'Remove the suggestion from the selected photos'],
      [['Esc'], 'Unselect them all'],
      [['k'], 'Bigger view: keep the suggestion (x removes it)'],
      [['+'], 'Bigger view: zoom in (- zooms out, 0 fits the photo again; the mouse wheel zooms too)'],
    ]],
    ['Swipe review (Duplicates, Blurry, Screenshots)', [
      [['1'], '…', '9', 'Keep that photo, archive or delete the rest of the set'],
      [['Enter'], 'Keep the suggested photo (★), archive or delete the rest'],
      [['m'], 'Switch between archiving and deleting the rest'],
      [['←'], 'Delete the highlighted photo'],
      [['↓'], 'Archive the highlighted photo'],
      [['→'], 'Keep the highlighted photo'],
      [['Tab'], 'Next photo of the set'],
      [['z'], 'Undo the last choice'],
      [['s'], 'Skip the set'],
    ]],
    ['One photo', [
      [['←'], 'Previous photo'],
      [['→'], 'Next photo'],
      [['Esc'], 'Close the photo'],
      [['i'], 'Show or hide the details beside the photo'],
      [['r'], 'Turn the photo right (Shift+R turns left)'],
      [['+'], 'Zoom in (the mouse wheel zooms too; drag to move around, double-click fits it again)'],
      [['-'], 'Zoom out'],
      [['0'], 'Fit the photo to the screen again'],
      [['l'], 'Play a Live Photo (iPhone photos marked LIVE)'],
      [['f'], 'Blurry: it\'s fine, take it off the list'],
      [['Delete'], 'Duplicates and Blurry: delete the photo (asks first)'],
    ]],
  ];
  // Rows like [['1'], '…', '5', label] show a range; others are [keys, label] where keys pressed together or in turn.
  const COMBO = new Set(['Ctrl', 'Shift']);
  function keysCell(row) {
    const label = row[row.length - 1];
    let parts;
    if (row.length === 4) parts = [h('kbd', {}, row[0][0]), h('span', { class: 'keys-sep' }, ' to '), h('kbd', {}, row[2])];
    else {
      const ks = row[0];
      parts = [];
      ks.forEach((k, i) => {
        if (i) parts.push(h('span', { class: 'keys-sep' }, COMBO.has(ks[0]) ? ' + ' : ' then '));
        parts.push(k === 'click' ? h('span', { class: 'keys-word' }, 'click') : h('kbd', {}, k));
      });
    }
    return [h('dt', {}, parts), h('dd', {}, label)];
  }

  let closeHelp = null;
  window.shortcutsHelp = function () {
    if (closeHelp) return;
    const body = h('div', { class: 'keys-grid' }, GROUPS.map(([title, rows]) =>
      h('section', { class: 'keys-group' }, h('h3', {}, title), h('dl', {}, rows.map(keysCell)))));
    const note = h('p', { class: 'muted small keys-note' }, 'Shortcuts don\'t work while you are typing in a box.');
    const help = typeof window.helpDialog === 'function' ? h('p', { class: 'keys-help-row' }, 'Need a hand? ',
      h('button', { class: 'open-help', onclick: () => { closeHelp(); window.helpDialog(); } }, 'Open Help')) : null;
    const close = modal('Keyboard shortcuts', [help, body, note].filter(Boolean), (c) => [h('button', { class: 'primary', onclick: c }, 'Close')], 'keys-help');
    const bg = $('.modal.keys-help') && $('.modal.keys-help').parentNode;
    closeHelp = () => { closeHelp = null; close(); };
    if (bg) {
      // the backdrop removes itself on click/Escape; notice that so "?" can open it again
      new MutationObserver((_, obs) => { if (!bg.isConnected) { closeHelp = null; obs.disconnect(); } }).observe(document.body, { childList: true });
      const btn = bg.querySelector('.actions button');
      if (btn) btn.focus({ preventScroll: true });  // the list opens at its top
    }
  };

  function typing(el) {
    if (!el || !el.tagName) return false;
    return ['INPUT', 'TEXTAREA', 'SELECT'].includes(el.tagName) || el.isContentEditable;
  }

  function focusSearch() {
    const box = (S.view === 'photos' && onSearchHome() && $('.hero-input')) || $('header.top input[type=search]');
    if (!box) return;
    box.focus();
    box.select();
  }

  function goTab(k) {
    if (!$('#tabs')) return; // still on the drive picker
    openTab(k);
  }

  let pendingG = 0;
  document.addEventListener('keydown', (e) => {
    if (e.ctrlKey || e.altKey || e.metaKey || e.defaultPrevented) return;
    if ($('.ql-bg') || $('.sw-bg')) return; // quick look and swipe review handle their own keys
    const modalOpen = $('.modal-bg');
    if (modalOpen) {
      // Escape normally reaches the modal itself; this covers focus having wandered outside it
      if (e.key === 'Escape' && closeHelp && !modalOpen.contains(e.target)) closeHelp();
      return;
    }
    if (typing(e.target)) return;
    if ($('.viewer')) { // the viewer handles its own keys
      if (e.key === '?') { e.preventDefault(); shortcutsHelp(); }
      return;
    }
    const k = e.key;
    if (pendingG && Date.now() - pendingG < 1000) {
      pendingG = 0;
      const t = TAB_KEYS[k.toLowerCase()];
      if (t) { e.preventDefault(); goTab(t); return; }
    }
    pendingG = 0;
    if (k === '/') { e.preventDefault(); focusSearch(); }
    else if (k === '?') { e.preventDefault(); shortcutsHelp(); }
    else if (k === 'g' || k === 'G') { pendingG = Date.now(); }
    else if (k >= '1' && k <= '9' && k.length === 1 && numTabs()[Number(k) - 1]) { e.preventDefault(); goTab(numTabs()[Number(k) - 1]); }
    else if (k === 'f' || k === 'F') {
      if (S.view === 'photos' && $('#filters-btn')) { e.preventDefault(); setSide(!sideOpen()); }
    } else if (k === 't' || k === 'T') { if ($('#theme-switch') || $('#tabs')) cycleTheme(); }
    else if (k === 'Escape') {
      if (S.selected && S.selected.size) { S.selected.clear(); refreshSelection(); }
    }
  });
}());
