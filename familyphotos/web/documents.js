/* documents.js: the Documents tab. PDFs, Word files, spreadsheets, slides and text files in the library as a grid of first pages with
 * their names. By kind of file, year and folder; the search box at the top searches their names and folders.
 * The pictures are made in the background (doclook.py); the ones on the screen come first and appear as they get ready (documentLooks).
 * Opening one shows it in the viewer (a PDF and text by the browser, the rest as a page the app makes), or offers this computer's own program.
 * Loaded after app.js and uses its helpers ($, h, put, add, api, S, plural, fmtDate, fmtBytes, openViewerList, syncRoute, routeKey, busy, guard). */
const DOC = { q: '', type: null, year: null, folder: null, order: 'desc', items: [], total: 0, seq: 0, allFolders: false };
const DOC_KINDS = { pdf: 'PDF', word: 'Word', sheet: 'Spreadsheets', slides: 'Slides', text: 'Text' };
const DOC_PAPER = { pdf: 'PDF', word: 'Word', sheet: 'Sheet', slides: 'Slides', text: 'Text' };
const DOC_SORTS = [['desc', 'Newest first'], ['asc', 'Oldest first'], ['name', 'Name, A to Z']];
const DOC_HINT = 'Search documents by name or folder: recipe · letter from Grandma Jo · 1994';
const DOC_FOLDERS = 12;

function documentRoute(p) {
  if (DOC.q) p.set('q', DOC.q);
  for (const k of ['type', 'year', 'folder']) if (DOC[k]) p.set(k, DOC[k]);
  if (DOC.order !== 'desc') p.set('order', DOC.order);
}
function documentApplyRoute(p) {
  DOC.takenOff = null;
  DOC.q = p.get('q') || '';
  for (const k of ['type', 'year', 'folder']) DOC[k] = p.get(k) || null;
  DOC.order = DOC_SORTS.some(([k]) => k === p.get('order')) ? p.get('order') : 'desc';
}
const documentFilters = () => [
  DOC.type ? [DOC_KINDS[DOC.type] || DOC.type, 'type'] : null,
  DOC.year ? [`Year ${DOC.year}`, 'year'] : null,
  DOC.folder ? [`Folder ${DOC.folder.split('/').pop()}`, 'folder'] : null].filter(Boolean);
function clearDocumentSearch() { DOC.q = ''; clearDocumentFilters(); renderView(); }
function clearDocumentFilters() { DOC.type = null; DOC.year = null; DOC.folder = null; DOC.takenOff = null; }
// typing in the header box while on this tab: new words start a fresh search, as on the other tabs
function documentSearch(text) {
  const q = text.trim();
  if (q !== DOC.q) {
    const off = takenOff(DOC.takenOff, documentFilters(), { type: DOC.type, year: DOC.year, folder: DOC.folder });
    clearDocumentFilters();
    DOC.takenOff = off;
    DOC.q = q;
  }
  renderView();
}
function openDocumentsFor(q, year, folder) {
  clearDocumentFilters();
  DOC.q = q || ''; DOC.year = year || null; DOC.folder = folder || null;
  openTab('documents');
}
function setDoc(k, val) {
  DOC.takenOff = null;
  DOC[k] = String(DOC[k]) === String(val) ? null : val;
  renderView();
}

// The tab is there once the library has a document
function markDocumentsTab() {
  const b = document.querySelector('#tabs [data-tab="documents"]');
  if (b) b.hidden = !(S.lib && S.lib.stats && S.lib.stats.documents) && S.view !== 'documents';
}
// "3 documents match too" above a search's photos. Only when the count is the one the tab will show.
function documentNote(n, hidden) {
  const el = $('#docnote');
  if (!el) return;
  const narrowed = Object.entries(S.f).some(([k, v]) => k !== 'year' && (k === 'tag' ? v.length : v));
  el.hidden = !n || !hidden || !S.q || narrowed;
  if (el.hidden) return put(el);
  put(el, `${plural(n, 'document matches', 'documents match')} too. `,
    h('button', { class: 'link', onclick: () => openDocumentsFor(S.q, S.f.year) }, n === 1 ? 'See it in Documents' : 'See them in Documents'));
}

function viewDocuments(v) {
  put(v, h('div', { class: 'layout documents-page' },
    h('aside', { class: 'side', id: 'dside' }, h('div', { class: 'muted small' }, 'Loading…')),
    h('main', { class: 'content' },
      h('div', { class: 'chips', id: 'dchips' }),
      h('div', { class: 'doc-narrow', id: 'dnarrow' }),
      h('div', { id: 'dlist', class: 'doc-grid' }),
      h('div', { id: 'dmore' }))));
  loadDocuments(true);
}

async function loadDocuments(reset) {
  const seq = ++DOC.seq;
  if (reset) { syncRoute(); shownKey = routeKey(location.hash); }
  const p = new URLSearchParams();
  documentRoute(p);
  p.set('order', DOC.order); p.set('offset', reset ? 0 : DOC.items.length); p.set('limit', 200);
  let r = null;
  try { r = await api('/api/documents?' + p); } catch (e) { /* said below */ }
  if (seq !== DOC.seq || S.view !== 'documents') return;
  const list = $('#dlist');
  if (!list) return;
  if (!r) {
    const again = h('button', { onclick: () => loadDocuments(reset) }, 'Try again');
    const words = 'Couldn\'t load the documents. Your files are fine. Check that the drive is plugged in, then try again.';
    if (reset) { put($('#dside')); put(list, h('div', { class: 'panel' }, h('p', { class: 'bad' }, words), again)); }
    else put($('#dmore'), h('p', { class: 'bad' }, words), again);
    return;
  }
  if (reset) { DOC.items = []; put(list); }
  const from = DOC.items.length;
  DOC.items.push(...r.items);
  DOC.total = r.total;
  if (reset) { documentSide(r); documentChips(r); documentNarrow(r); }
  if (!DOC.items.length) {
    put(list, h('div', { class: 'empty' }, DOC.q || documentFilters().length
      ? 'No documents match that. Try fewer words, or clear the filters.'
      : 'No documents yet. To add PDF, Word and text files, press Import, then Drive photos, pick This drive, and tick "Include documents".'));
  }
  for (let i = from; i < DOC.items.length; i++) add(list, documentCard(DOC.items[i], i));
  documentLooks();
  put($('#dmore'), DOC.items.length < DOC.total
    ? h('button', { class: 'vmore', onclick: () => loadDocuments(false) }, `Show more (${(DOC.total - DOC.items.length).toLocaleString()} left)`) : null);
}

function documentSort() {
  const s = h('select', { 'aria-label': 'Sort order' }, DOC_SORTS.map(([k, l]) => h('option', { value: k, selected: DOC.order === k }, l)));
  s.addEventListener('change', () => { DOC.order = s.value; renderView(); });
  return s;
}

function documentSide(r) {
  const side = $('#dside');
  const row = (label, n, k, val, title) => {
    const on = String(DOC[k]) === String(val);
    const go = () => setDoc(k, val);
    return h('div', { class: 'facet' + (on ? ' on' : ''), title: title || null, onclick: go }, h('span', {}, label), h('span', { class: 'n' }, n.toLocaleString()));
  };
  const section = (title, rows) => { if (rows.length) add(side, h('h3', {}, title), rows); };
  put(side, countsNote(DOC.q, documentFilters(), 'documents', clearDocumentSearch), h('h3', {}, 'Sort'), documentSort());
  section('Kind of file', r.types.map((t) => row(DOC_KINDS[t.type], t.n, 'type', t.type)));
  section('Years', r.years.map((y) => row(y.y, y.n, 'year', y.y)));
  section('Folders', r.folders.slice(0, DOC.allFolders ? undefined : DOC_FOLDERS).map((f) => row(f.folder.split('/').join(' › '), f.n, 'folder', f.folder, 'This folder and the ones in it')));
  if (r.folders.length > DOC_FOLDERS) {
    add(side, h('button', { class: 'link more', onclick: () => { DOC.allFolders = !DOC.allFolders; documentSide(r); } }, DOC.allFolders ? 'Show less' : `Show all ${r.folders.length}`));
  }
}
// where there's no room for the sidebar
function documentNarrow(r) {
  const kind = h('select', { 'aria-label': 'Kind of file' }, h('option', { value: '' }, 'Every kind of file'),
    r.types.map((t) => h('option', { value: t.type, selected: DOC.type === t.type }, `${DOC_KINDS[t.type]} (${t.n.toLocaleString()})`)));
  kind.addEventListener('change', () => { DOC.takenOff = null; DOC.type = kind.value || null; renderView(); });
  put($('#dnarrow'), kind, documentSort());
}

function documentChips(r) {
  const box = $('#dchips');
  put(box);
  if (DOC.takenOff) add(box, takenOffNote(DOC.takenOff, () => { Object.assign(DOC, DOC.takenOff.saved, { takenOff: null }); renderView(); }));
  for (const c of r.chips) {
    const kind = c.type === 'tag' ? 'words' : c.type === 'years' || c.type === 'date' || c.type === 'birthday' ? 'when' : c.type === 'age' ? 'age' : c.type === 'exact' ? 'exactly' : c.type === 'text' ? 'words' : 'type';
    add(box, h('span', { class: 'chip word' }, h('b', {}, kind), c.label, chipX(c, (q) => { DOC.q = q; renderView(); })));
  }
  for (const [label, k] of documentFilters()) {
    add(box, h('span', { class: 'chip' }, h('b', {}, 'filter'), label,
      h('button', { 'aria-label': 'Remove filter', onclick: () => { DOC.takenOff = null; DOC[k] = null; renderView(); } }, '×')));
  }
  add(box, DOC.q || documentFilters().length ? h('button', { class: 'link', onclick: clearDocumentSearch }, 'Clear all') : null,
    h('span', { class: 'spacer' }), h('span', { class: 'muted small total' }, plural(r.total, 'document')));
}

// ---- the grid
const documentPicture = (it) => h('img', { src: `${thumbSrc(it.id, it.thumb, true)}&m=${Math.round(it.mtime || 0)}`, alt: '', loading: 'lazy', decoding: 'async',
  onload: (e) => e.currentTarget.classList.toggle('wide', e.currentTarget.naturalWidth > e.currentTarget.naturalHeight) });
function documentCard(it, idx) {
  const about = [it.taken_at ? fmtDate(it.taken_at) : 'Unknown date', fmtBytes(it.size)].join(' · ');
  return h('button', { class: 'doc-card', 'data-id': it.id, title: [it.filename, it.folder ? it.folder.split('/').join(' › ') : null].filter(Boolean).join('\n'),
    onclick: () => openViewerList(DOC.items, idx) },
    h('span', { class: `doc-page doc-${it.type}` }, it.thumb ? documentPicture(it) : h('span', { class: 'doc-blank', 'aria-hidden': 'true' }),
      h('span', { class: 'doc-kind' }, DOC_PAPER[it.type])),
    h('span', { class: 'doc-about' }, h('b', { class: 'doc-name' }, it.filename), h('span', { class: 'small muted' }, about)));
}
// Pictures that aren't there yet: the ones on the screen are asked for, and put in their place as they get ready
let docLooksTimer = null;
function documentLooks() {
  clearTimeout(docLooksTimer);
  const seq = DOC.seq;
  const ask = async () => {
    if (S.view !== 'documents' || seq !== DOC.seq) return;
    const open = (c) => { const r = c.getBoundingClientRect(); return r.bottom > -200 && r.top < innerHeight + 600; };
    const cards = new Map([...document.querySelectorAll('.doc-card')].filter((c) => c.querySelector('.doc-blank:not(.never)') && open(c)).slice(0, 80).map((c) => [Number(c.dataset.id), c]));
    if (cards.size && !document.hidden && !$('.viewer')) {
      let r = null;
      try { r = await api('/api/documents/looks?ids=' + [...cards.keys()].join(',')); } catch (e) { /* the next look asks again */ }
      if (seq !== DOC.seq) return;
      for (const [id, thumb] of Object.entries(r ? r.items : {})) {
        const card = cards.get(Number(id)), it = DOC.items.find((x) => x.id === Number(id));
        if (!card || !it || thumb === null) continue;
        it.thumb = thumb || null;
        const blank = card.querySelector('.doc-blank');
        if (thumb) blank.replaceWith(documentPicture(it)); else blank.classList.add('never');
      }
      for (const c of cards.values()) c.classList.toggle('making', !!(r && r.going) && !!c.querySelector('.doc-blank:not(.never)'));
    }
    docLooksTimer = setTimeout(ask, cards.size ? 700 : 1500);
  };
  ask();
}
document.addEventListener('keydown', (e) => {
  if (!e.key.startsWith('Arrow') || $('.viewer')) return;
  const card = document.activeElement && document.activeElement.closest('.doc-card');
  if (!card) return;
  const all = [...document.querySelectorAll('.doc-card')], top = all[0].offsetTop;
  const across = all.findIndex((c) => c.offsetTop !== top);
  const by = { ArrowRight: 1, ArrowLeft: -1, ArrowDown: across < 0 ? all.length : across, ArrowUp: across < 0 ? -all.length : -across }[e.key];
  const next = all[all.indexOf(card) + by];
  if (next) { e.preventDefault(); next.focus(); }
});

// ---- in the viewer
const documentPlain = (it) => /\.(pdf|txt|md)$/i.test(it.filename);  // the browser shows these by itself
function documentButtons(it) {
  const go = (how, label) => h('button', { 'data-doc-open': how, onclick: (e) => busy(e.currentTarget, 'Opening…', () => guard(() => api('/api/documents/open', { id: it.id, how }))) }, label);
  return h('div', { class: 'row doc-open' }, go('program', 'Open on this computer'), go('folder', 'Show in its folder'));
}
function documentStage(it) {
  if (documentPlain(it)) return h('iframe', { class: 'doc-frame', src: `/media/${it.id}${/\.pdf$/i.test(it.filename) ? '#navpanes=0&view=FitH' : ''}`, title: it.filename });  // as wide as there's room for
  const box = h('div', { class: 'doc-opening' }, it.thumb ? h('img', { src: thumbSrc(it.id, it.thumb, true), alt: '' }) : null, h('p', { class: 'small', role: 'status' }, 'Opening the document…'));
  documentPage(it, box);
  return box;
}
// A page the app made of a Word file, a spreadsheet or slides. Nothing in it can run, and the arrow keys and Esc work on it too.
async function documentPage(it, box) {
  let page = null, why = '';
  try {
    const r = await fetch(`/media/${it.id}/page`);
    if (r.ok) page = await r.text(); else why = ((await r.json()) || {}).error || '';
  } catch (e) { why = 'The app didn\'t answer. Your document is fine. Close it and open it again.'; }
  if (!box.isConnected) return;
  if (page === null) {
    box.replaceWith(h('div', { class: 'doc-cant' }, h('span', { class: 'doc-paper', 'aria-hidden': 'true' }, (it.filename.split('.').pop() || '').toUpperCase()),
      h('p', { class: 'doc-name' }, it.filename), h('p', { class: 'small' }, why || 'This kind of file opens in its own program.'), documentButtons(it)));
    return;
  }
  const frame = h('iframe', { class: 'doc-frame', sandbox: 'allow-same-origin', title: it.filename });
  frame.srcdoc = page;
  frame.addEventListener('load', () => {
    try {
      frame.contentDocument.addEventListener('keydown', (e) => {
        if (['ArrowLeft', 'ArrowRight', 'Escape'].includes(e.key)) { e.preventDefault(); document.dispatchEvent(new KeyboardEvent('keydown', { key: e.key, bubbles: true, cancelable: true })); }
      });
    } catch (e) { /* then the buttons still work */ }
  });
  box.replaceWith(frame);
}
window.viewDocuments = viewDocuments;
