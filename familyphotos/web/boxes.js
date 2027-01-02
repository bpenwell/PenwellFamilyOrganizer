'use strict';
/* The boxes on Manage (Your checklist, Long tasks, Import, Clean up, Folders, People and tags, Share and back up, Settings and help), and the page each
   one opens: a short list of choices. Everything in TOOLS and PLACES (app.js) belongs to one box; a new tool that isn't
   named here shows under Settings and help › More settings, so nothing gets lost. */

const openTool = (k) => { S.view = 'manage'; S.tool = k; renderView(); watchJobs(); };
const boxKey = (k) => `box-${k}`;

// Counts and statuses, each on a line of its own (the family asked for this): whatever a status puts between " · "
const statusLines = (text) => String(text).split(' · ').map((s) => h('span', { class: 'st-line' }, s));
const statusEl = (text, todo) => h('span', { class: 'tool-status small' + (todo ? ' todo' : '') }, statusLines(text));

// Long tasks has a box of its own, and a row at the end of Clean up and of the checklist: those lists fill up from its tasks
const TASKS_ROW = { tool: 'longtasks', id: 'tasksrow', line: 'The app looks for more to clean up by itself. Start or resume it here.', status: true };

// A choice is a tool or a place (by its key), with its own title or line where the box says it better.
const BOXES = [
  { key: 'checklist', icon: 'checklist', title: 'Your checklist', blurb: 'Tidy your photos, one step at a time.', items: [], page: (v, b) => checklistPage(v, b),
    when: () => !emptyLibrary(),
    status: (m) => { if (!('dupes' in m)) return ''; const n = stepCounts(m).todo; return n ? `${n} to do` : 'All done'; } },
  // beside the checklist: that is what you do, this is what the app does by itself. It has one page, so the box opens it
  { key: 'tasks', icon: 'longtasks', title: 'Long tasks', blurb: 'What the app can do by itself, and how long it takes.', items: [{ tool: 'longtasks' }], opens: 'longtasks',
    when: () => !emptyLibrary(), status: () => taskCounts() },
  { key: 'import', icon: 'import', title: 'Import', blurb: 'From a phone, a memory card or another drive.',
    items: [
      { tool: 'phones', title: 'Phone photos', line: 'Over your home Wi-Fi' },
      { tool: 'phones', id: 'drive', icon: 'drive', title: 'Drive photos', line: 'From another drive or a memory card',
        open: () => { Object.assign(PH, { dismissed: true, pickNext: true }); openTool('phones'); } },
      { tool: 'merge', line: 'From a relative\'s drive, or a file they emailed you' },
    ] },
  { key: 'clean', icon: 'clean', title: 'Clean up', blurb: 'Screenshots, copies, blurry photos and dates.',
    items: [{ tool: 'screenshots' }, { tool: 'dupes' }, { tool: 'blurry' }, { tool: 'thumbs' }, { tool: 'dates' }, { place: 'archive' }, { tool: 'deleted', when: (m) => m.deleted > 0 }, TASKS_ROW],
    status: (m) => [m.screenshots ? plural(m.screenshots, 'screenshot') : '', m.dupes ? plural(m.dupes, 'extra photo') : '', m.blurry ? `${m.blurry.toLocaleString()} blurry` : '',
      m.file_dates ? `${plural(m.file_dates, 'date')} to fix` : '', m.early ? `${plural(m.early, 'date')} can't be right` : '', m.printed ? `${plural(m.printed, 'printed date')} to check` : '', m.dates ? `${plural(m.dates, 'date')} to save` : ''].filter(Boolean).join(' · ') },
  { key: 'folders', icon: 'folder', title: 'Folders', blurb: 'Move photos into your own folders, or sort them all.',
    items: [{ tool: 'labels', title: 'Your folders' }, { tool: 'organize', line: 'Into folders by year, event, name or place.', status: true }, { tool: 'original', line: 'Open a folder by the name it had before it was sorted.' }, { tool: 'samefolders' }],
    status: (m) => (toMove(m) ? `${plural(toMove(m), 'photo')} to move` : '') },
  { key: 'people', icon: 'people', title: 'Family, events and tags', blurb: 'Name family, friends and events. Let AI suggest tags.',
    items: [{ place: 'people', line: 'Name family, friends and pets. Add birthdays.' }, { place: 'events' }, { tool: 'tagging' }, { place: 'review', when: () => S.lib.stats.review > 0 }, { tool: 'transcribe' }],
    status: (m) => (m.faces_off ? 'Family and friends aren\'t turned on yet'
      : [m.faces_groups ? `${plural(m.faces_groups, 'group')} to name` : '', S.lib.stats.review ? `${plural(S.lib.stats.review, 'tag')} to check` : ''].filter(Boolean).join(' · ')) },
  { key: 'share', icon: 'share', title: 'Share and back up', blurb: 'A copy for the family, or a second copy for you.',
    items: [{ tool: 'clone', line: 'Your photos on another drive, for family or as your second copy.' },
      { tool: 'merge', id: 'sharepeople', icon: 'people', title: 'Share names', line: 'Email the names you gave to someone in your family. No drive needed.', open: () => window.sharePeople() }, { tool: 'secondcheck', status: true }, { tool: 'carry' }, { place: 'vault' }] },
  { key: 'settings', icon: 'settings', title: 'Settings and help', blurb: 'Help, updates, product key, switch drive.',
    items: [{ tool: 'progress' }, { tool: 'help' }, { tool: 'updates' }, { tool: 'scan', status: true }, { tool: 'licence' }, { tool: 'drives' }, { tool: 'quit' }, { tool: 'desktop' }, { tool: 'jobs' }, { tool: 'diagnostics' }],
    more: [{ tool: 'library' }, { tool: 'videos' }, { tool: 'tidy' }, { tool: 'fingerprints' }, { tool: 'opensource' }],
    status: () => (updateReady() ? 'A new version is ready' : '') },
];
// photos that stay where they are until somebody says they may move to the folder of their new date (copycheck.py, `waiting`)
const toMove = (m) => (m.second_copy && m.second_copy.waiting) || 0;
const boxItems = (b) => [...b.items, ...(b.more || [])];
// a tool or page nobody put in a box
const strays = () => TOOLS.filter((t) => !BOXES.some((b) => boxItems(b).some((i) => i.tool === t.key))).map((t) => ({ tool: t.key }));
const boxOf = (key) => BOXES.find((b) => boxItems(b).some((i) => (i.tool || i.place) === key)) || BOXES[BOXES.length - 1];
const boxByTool = (tool) => BOXES.find((b) => boxKey(b.key) === tool);

// The way back from a page that isn't in the checklist: to the box it's in
window.boxBack = (key) => {
  if (key === 'progress' || key === 'longtasks') return backButton('Manage', () => openTab('manage'));  // each has its own way in on Manage
  const b = boxOf(key);
  return backButton(b.title, () => openTool(boxKey(b.key)));
};

// The Import button at the top. An import that's under way opens straight away.
window.openImport = () => {
  closeViewerQuiet();
  if (PH.running.size) window.openPhones(); else openTool(boxKey('import'));
};

function boxCards(m) {
  return h('div', { class: 'box-cards' }, BOXES.filter((b) => !b.when || b.when()).map((b) => {
    const st = b.status ? b.status(m) : '';
    return h('button', { class: 'tool-card box-card' + (b.key === 'settings' && updateReady() ? ' shine' : ''), 'data-box': b.key, onclick: () => openTool(b.opens || boxKey(b.key)) },
      h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, icon(b.icon)),
      h('span', { class: 'tool-text' }, h('b', {}, b.title), h('span', { class: 'muted' }, b.blurb),
        st ? statusEl(st, true) : null));
  }));
}

function boxRow(i, m) {
  const place = i.place && PLACES.find((p) => p[0] === i.place);
  const t = i.tool && toolByKey(i.tool);
  if (!place && (!t || (t.available && !t.available())) || (i.when && !i.when(m))) return null;
  const [pic, title, line] = place ? [place[1], place[2], place[3]] : [t.icon, t.title, t.blurb];
  const status = i.line && !i.status ? '' : place ? place[4]() : t.status(m) || '';
  const open = i.open || (place ? () => openTab(i.place) : i.tool === 'drives' ? switchDrive : () => openTool(i.tool));
  const todo = t && toolWaiting(t, m);
  const attrs = { class: (place ? 'place-card' : 'tool-card') + ' box-row' + (i.tool === 'updates' && updateReady() ? ' shine' : ''), onclick: open };
  attrs[place ? 'data-place' : 'data-tool'] = i.id || i.place || i.tool;
  return h('button', attrs,
    h('span', { class: 'tool-icon', 'aria-hidden': 'true' }, icon(i.icon || pic)),
    h('span', { class: 'tool-text' }, h('b', {}, i.title || title), h('span', { class: 'muted' }, i.line || line)),
    status ? statusEl(status, todo) : null,
    h('span', { class: 'step-go', 'aria-hidden': 'true' }, icon('right')));
}

// The rows again with newer counts. A row that is there already stays the same button: swapped for a new one while
// somebody is pressing it, the click would be lost.
function drawRows(box, rows) {
  const key = (r) => r.dataset.place || r.dataset.tool || r.dataset.step;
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
  if (b.page) { b.page(v, b); return; }
  sameLibrary();
  const list = h('div', { class: 'box-list' });
  const more = h('details', { class: 'box-more', open: PREF.get('moreTools', false) }, h('summary', {}, 'More settings'), h('div', { class: 'box-list' }));
  more.addEventListener('toggle', () => PREF.set('moreTools', more.open));
  put(v, h('main', { class: 'content manage box-page' },
    backButton('Manage', () => openTab('manage')),
    h('h2', { class: 'manage-title' }, b.title), list, b.more ? more : null));
  const draw = (m) => {
    drawRows(list, b.items.map((i) => boxRow(i, m)));
    if (b.more) drawRows(more.lastChild, [...b.more, ...strays()].map((i) => boxRow(i, m)));
  };
  draw(manageSummary);
  const here = () => list.isConnected && S.view === 'manage' && S.tool === boxKey(b.key);
  Promise.all([loadManageSummary(), typeof licenceStatus === 'function' ? licenceStatus() : null])
    .then(([m]) => { if (here()) { draw(m); followCounts(here, (x) => { if (!list.querySelector(':focus-visible')) draw(x); }); } })
    .catch(() => {});
  if (b.items.includes(TASKS_ROW)) followTasks(here, () => { if (!list.querySelector(':focus-visible')) draw(manageSummary); });
}
