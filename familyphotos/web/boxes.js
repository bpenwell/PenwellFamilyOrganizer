'use strict';
/* The five boxes on Manage (Import, Clean up, People and tags, Share and back up, Settings and help), and the page each
   one opens: a short list of choices. Everything in TOOLS and PLACES (app.js) belongs to one box; a new tool that isn't
   named here shows under Settings and help › More settings, so nothing gets lost. */

const openTool = (k) => { S.view = 'manage'; S.tool = k; renderView(); watchJobs(); };
const boxKey = (k) => `box-${k}`;
const art = (key, icon) => (STEP_ART[key] ? stepArt(key) : icon);  // the checklist's picture where there is one

// A choice is a tool or a place (by its key), with its own title or line where the box says it better.
const BOXES = [
  { key: 'import', icon: '⇣', title: 'Import', blurb: 'From a phone, a memory card or another drive.', ask: 'What would you like to bring in?',
    items: [
      { tool: 'phones', title: 'Photos from your phone', line: 'Send new photos and videos over your home Wi-Fi.' },
      { tool: 'phones', id: 'drive', icon: '⛁', title: 'Photos from another drive', line: 'Pick the folders you want. The other drive stays as it is.',
        open: () => { Object.assign(PH, { dismissed: true, pickNext: true }); openTool('phones'); } },
      { tool: 'merge', title: 'Names and tags from another drive', line: 'Add the names, tags and stories someone in the family already did.' },
      { tool: 'scan', title: 'New photos already on this drive', line: 'Look for photos you put on the drive yourself.', status: true },
    ] },
  { key: 'clean', icon: '⧉', title: 'Clean up', blurb: 'Copies, blurry photos, folders and dates.', ask: 'What would you like to tidy?',
    items: [{ tool: 'dupes' }, { tool: 'blurry' }, { tool: 'samefolders' }, { tool: 'organize', line: 'Put everything into one tidy set of folders, by year, event, person or place.', status: true },
      { tool: 'original', line: 'Open a folder by the name it had before it was sorted.' }, { tool: 'dates' }, { place: 'archive' }, { tool: 'deleted', when: (m) => m.deleted > 0 }],
    status: (m) => [m.dupes ? plural(m.dupes, 'extra photo') : '', m.blurry ? `${m.blurry.toLocaleString()} blurry` : '',
      m.dates ? `${plural(m.dates, 'date')} to save` : ''].filter(Boolean).join(' · ') },
  { key: 'people', icon: '☺', title: 'People and tags', blurb: 'Name faces and events. Let AI suggest tags.', ask: 'What would you like to name?',
    items: [{ place: 'people', line: 'Name faces and pets, and add birthdays and nicknames.' }, { tool: 'faces', line: 'Look for faces in new photos.' }, { place: 'events' }, { tool: 'tagging' }, { place: 'review', when: () => S.lib.stats.review > 0 }, { tool: 'transcribe' }],
    status: (m) => (m.faces_off ? 'Faces aren\'t turned on yet'
      : [m.faces_groups ? `${plural(m.faces_groups, 'group')} to name` : '', S.lib.stats.review ? `${plural(S.lib.stats.review, 'tag')} to check` : ''].filter(Boolean).join(' · ')) },
  { key: 'share', icon: '⎘', title: 'Share and back up', blurb: 'A copy for the family, or a second copy for you.', ask: 'What would you like to do?',
    items: [{ tool: 'clone', line: 'Every photo, video, name and tag on another drive. For someone in the family, or a second copy for you.' }, { tool: 'secondcheck', status: true }, { tool: 'carry' }, { place: 'vault' }, { tool: 'labels' }] },
  { key: 'settings', icon: '⚙', title: 'Settings and help', blurb: 'Help, updates, product key, switch drive.', ask: '',
    items: [{ tool: 'help' }, { tool: 'updates' }, { tool: 'licence' }, { tool: 'drives' }, { tool: 'desktop' }, { tool: 'jobs' }, { tool: 'diagnostics' }],
    more: [{ tool: 'library' }, { tool: 'videos' }, { tool: 'tidy' }, { tool: 'fingerprints' }, { tool: 'opensource' }],
    status: () => (updateReady() ? 'A new version is ready' : '') },
];
const boxItems = (b) => [...b.items, ...(b.more || [])];
// a tool or page nobody put in a box
const strays = () => TOOLS.filter((t) => !BOXES.some((b) => boxItems(b).some((i) => i.tool === t.key))).map((t) => ({ tool: t.key }));
const boxOf = (key) => BOXES.find((b) => boxItems(b).some((i) => (i.tool || i.place) === key)) || BOXES[BOXES.length - 1];
const boxByTool = (tool) => BOXES.find((b) => boxKey(b.key) === tool);

// The way back from a page that isn't in the checklist: to the box it's in
window.boxBack = (key) => {
  const b = boxOf(key);
  return h('button', { class: 'link back', onclick: () => openTool(boxKey(b.key)) }, `‹ ${b.title}`);
};

// The Import button at the top. An import that's under way opens straight away.
window.openImport = () => {
  closeViewerQuiet();
  if (PH.running.size) window.openPhones(); else openTool(boxKey('import'));
};

function boxCards(m) {
  return h('div', { class: 'box-cards' }, BOXES.map((b) => {
    const st = b.status ? b.status(m) : '';
    return h('button', { class: 'tool-card box-card' + (b.key === 'settings' && updateReady() ? ' shine' : ''), 'data-box': b.key, onclick: () => openTool(boxKey(b.key)) },
      h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, art({ clean: 'dupes', people: 'naming', share: 'clone' }[b.key], b.icon)),
      h('span', { class: 'tool-text' }, h('b', {}, b.title), h('span', { class: 'muted' }, b.blurb),
        st ? h('span', { class: 'tool-status small todo' }, st) : null));
  }));
}

function boxRow(i, m) {
  const place = i.place && PLACES.find((p) => p[0] === i.place);
  const t = i.tool && toolByKey(i.tool);
  if (!place && (!t || (t.available && !t.available())) || (i.when && !i.when(m))) return null;
  const [icon, title, line] = place ? [place[1], place[2], place[3]] : [t.icon, t.title, t.blurb];
  const status = i.line && !i.status ? '' : place ? place[4]() : t.status(m) || '';
  const open = i.open || (place ? () => openTab(i.place) : i.tool === 'drives' ? async () => { await api('/api/close', {}); showPicker(); } : () => openTool(i.tool));
  const todo = t && toolWaiting(t, m);
  const attrs = { class: (place ? 'place-card' : 'tool-card') + ' box-row' + (i.tool === 'updates' && updateReady() ? ' shine' : ''), onclick: open };
  attrs[place ? 'data-place' : 'data-tool'] = i.id || i.place || i.tool;
  return h('button', attrs,
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, i.icon || art(i.place === 'people' ? 'naming' : i.tool || i.place, icon)),
    h('span', { class: 'tool-text' }, h('b', {}, i.title || title), h('span', { class: 'muted' }, i.line || line)),
    status ? h('span', { class: 'tool-status small' + (todo ? ' todo' : '') }, status) : null,
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, '›'));
}

// The rows again with newer counts. A row that is there already stays the same button: swapped for a new one while
// somebody is pressing it, the click would be lost.
function drawRows(box, rows) {
  const key = (r) => r.dataset.place || r.dataset.tool;
  const old = new Map([...box.children].map((r) => [key(r), r]));
  const next = rows.filter(Boolean).map((r) => {
    const was = old.get(key(r));
    if (!was) return r;
    if (was.className !== r.className) was.className = r.className;
    if (was.innerHTML !== r.innerHTML) was.replaceChildren(...r.childNodes);
    return was;
  });
  if (next.length !== box.children.length || next.some((r, i) => r !== box.children[i])) put(box, next);
}

function boxPage(v, b) {
  sameLibrary();
  const list = h('div', { class: 'box-list' });
  const more = h('details', { class: 'box-more', open: PREF.get('moreTools', false) }, h('summary', {}, 'More settings'), h('div', { class: 'box-list' }));
  more.addEventListener('toggle', () => PREF.set('moreTools', more.open));
  put(v, h('main', { class: 'content manage box-page' },
    h('button', { class: 'link back', onclick: () => openTab('manage') }, '‹ Manage'),
    h('h2', { class: 'manage-title' }, b.title), b.ask ? h('p', { class: 'muted' }, b.ask) : null, list, b.more ? more : null));
  const draw = (m) => {
    drawRows(list, b.items.map((i) => boxRow(i, m)));
    if (b.more) drawRows(more.lastChild, [...b.more, ...strays()].map((i) => boxRow(i, m)));
  };
  draw(manageSummary);
  const here = () => list.isConnected && S.view === 'manage' && S.tool === boxKey(b.key);
  Promise.all([loadManageSummary(), typeof licenceStatus === 'function' ? licenceStatus() : null])
    .then(([m]) => { if (here()) { draw(m); followCounts(here, (x) => { if (!list.querySelector(':focus-visible')) draw(x); }); } })
    .catch(() => {});
}
