'use strict';
/* Manage › Screenshots (screenshots.py): pictures of a phone or computer screen, each with the reason it is listed.
   Nothing goes by itself. "Clear all" takes the sure ones on every page, and the ones somebody used too once its box is ticked; Maybe is only ever picked by hand. */

const SHOTS = { group: 'sure', kept: false, page: 0, per: 60, picked: new Set(), last: null, seq: 0 };

window.screenshotsPage = async function screenshotsPage(v, again) {
  const seq = ++SHOTS.seq;
  if (!again) { SHOTS.picked.clear(); put(v, h('main', { class: 'content' }, h('div', { class: 'muted' }, 'Looking for screenshots…'))); }
  const qs = new URLSearchParams({ group: SHOTS.group, limit: SHOTS.per, offset: SHOTS.page * SHOTS.per });
  if (SHOTS.kept) qs.set('kept', '1');
  const r = await guard(() => api('/api/screenshots?' + qs));
  if (seq !== SHOTS.seq) return;
  if (!r) { if (!again) couldntLoad(v, () => window.screenshotsPage(v)); return; }
  if (!r.items.length && SHOTS.page > 0 && r.total) { SHOTS.page = Math.floor((r.total - 1) / SHOTS.per); window.screenshotsPage(v, true); return; }
  if (!again && !SHOTS.kept && !r[SHOTS.group] && r[SHOTS.group === 'sure' ? 'maybe' : 'sure']) { SHOTS.group = SHOTS.group === 'sure' ? 'maybe' : 'sure'; window.screenshotsPage(v); return; }
  const job = ((await api('/api/status').catch(() => ({}))) || {}).screenshots;
  if (seq !== SHOTS.seq) return;
  const { picked } = SHOTS;
  const reload = (top) => {
    if (!(S.view === 'manage' && S.tool === 'screenshots' && v.isConnected)) return;
    if (top) window.screenshotsPage(v, true).then(() => window.scrollTo(0, 0)); else keepScroll(() => window.screenshotsPage(v, true));
    if (window.refreshGuide) window.refreshGuide();
  };
  const show = (change) => { Object.assign(SHOTS, { page: 0 }, change); picked.clear(); reload(true); };
  const go = (p) => { SHOTS.page = Math.max(0, p); picked.clear(); reload(true); };
  const done = () => { picked.clear(); reload(); };
  const keptOnes = (ids, ok) => guard(() => api('/api/screenshots/ok', { ids, ok }));
  const keep = async (ids, ok) => {
    if (!await keptOnes(ids, ok)) return;
    done();
    if (ok) toastAction(`Kept ${plural(ids.length, 'picture')}. ${ids.length === 1 ? 'It won\'t' : 'They won\'t'} be listed again.`, 'Undo', () => keep(ids, false));
    else toast(`Put ${plural(ids.length, 'picture')} back on the list.`);
  };
  const keepShot = { says: (n) => `${n === 1 ? 'It leaves' : 'They leave'} the Screenshots list and ${n === 1 ? 'isn\'t' : 'aren\'t'} offered again.`,
    save: async (ids, alone) => { const x = await keptOnes(ids, true); if (x && alone) toast(`Kept ${plural(ids.length, 'picture')}.`); return x; } };
  const remove = (ids, opts = {}) => deleteFlow([{ ids, keep_id: null }], done, { ...opts, done: ifStayed(reload) });
  const clearAll = async (btn) => {
    const got = await busy(btn, 'Counting…', () => guard(() => api('/api/screenshots?all=1')));
    if (!got || !(got.ids.length + got.used.length)) return;
    const n = got.used.length, only = !got.ids.length;  // only ones somebody used are left: then those are what it is about
    // the box asks the same question again with the other number, so the title and the buttons always say how many go
    const ask = (all) => {
      const box = h('input', { type: 'checkbox', class: 'shots-used', checked: all, onchange: () => { close(); ask(box.checked); } });
      const close = remove(all ? [...got.ids, ...got.used] : got.ids, { page: true, intro: only ? `You used ${n === 1 ? 'this one' : 'these'}, for example with a story, a heart or a tag.` : 'This takes the screenshots on every page, not only this one.',
        also: n && !only ? h('p', {}, h('label', { class: 'pick-label' }, box, ` Also take the ${n === 1 ? 'one' : n.toLocaleString()} you used, for example with a story, a heart or a tag`)) : null });
    };
    ask(only);
  };
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const pager = () => reviewPager(SHOTS, r.total, go);
  const tab = (key, label, n) => h('button', { 'aria-pressed': String(SHOTS.group === key), class: SHOTS.group === key ? 'on' : '', onclick: () => show({ group: key }) }, `${label} (${n.toLocaleString()})`);
  const renderBar = () => {
    headHeight();
    const ids = [...picked], onPage = r.items.length && r.items.every((x) => picked.has(x.id));
    put(bar,
      h('div', { class: 'row' },
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} selected` : 'Nothing selected'),
        h('button', { disabled: !r.items.length, onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unselect this page' : 'Select this page'),
        ids.length ? h('button', { class: 'link', onclick: () => { picked.clear(); syncTicks(); } }, 'Clear') : null,
        h('span', { class: 'spacer' }),
        SHOTS.kept ? h('button', { disabled: !ids.length, onclick: () => keep(ids, false) }, 'Put back on the list')
          : [r.items.length ? h('button', { class: 'swipe-go', title: 'Go through this page one picture at a time, on the whole screen',
            onclick: () => swipeReview(r.items.map((x) => ({ key: x.id, items: [x], suggest: null, label: x.why })), { onDone: done, keep: keepShot }) }, 'Swipe review') : null,
          h('button', { disabled: !ids.length, onclick: () => keep(ids, true) }, 'Keep these'),
          h('button', { class: 'danger', disabled: !ids.length, onclick: () => remove(ids) }, 'Archive or delete…'),
          SHOTS.group === 'sure' && r.sure ? h('button', { class: 'primary shots-all', onclick: (e) => clearAll(e.currentTarget) }, `Clear all ${(r.all || r.sure).toLocaleString()}…`) : null]),
      h('div', { class: 'row small' },
        SHOTS.kept ? null : h('span', { class: 'seg', role: 'group', 'aria-label': 'Which ones' }, tab('sure', 'Screenshots', r.sure), tab('maybe', 'Maybe', r.maybe)),
        SHOTS.kept ? null : infoTip('"Maybe" are pictures exactly as big as a phone screen. "Clear all" never takes them.', 'What are these lists?'),
        r.kept || SHOTS.kept ? h('label', {}, h('input', { type: 'checkbox', checked: SHOTS.kept, onchange: (e) => show({ kept: e.target.checked }) }), ` Show ones you kept (${r.kept.toLocaleString()})`) : null,
        reviewSizer(), h('span', { class: 'spacer' }), pager()));
  };
  const { tiles, syncTicks } = reviewTiles(r.items, SHOTS, {
    open: (i) => openViewerList(r.items, i, () => reload()), changed: renderBar,
    foot: (x) => h('div', { class: 'small shots-why' }, x.why, x.held && !SHOTS.kept && SHOTS.group === 'sure' ? h('span', { class: 'badge ok', style: { marginLeft: '6px' }, title: 'Clear all leaves this one here unless you say so' }, x.held) : null) });
  put(v, h('main', { class: 'content blur-view shots-view' },
    h('h2', { style: { margin: 0 } }, 'Screenshots ', infoTip('Found by their name, their folder or a note the phone leaves in the file. A picture taken with a camera is never listed.')),
    SHOTS.kept ? h('p', { class: 'muted' }, 'Pictures you kept.')
      : r.sure || r.maybe ? h('p', { class: 'muted' }, 'Pictures of a phone or computer screen, such as chats, maps and receipts.')
        : h('p', { class: 'muted' }, 'No screenshots found.'),
    job && job.state === 'working' ? h('p', { class: 'small warn' }, `Still checking: ${job.done.toLocaleString()} of ${plural(job.total, 'picture')}`) : null,
    bar, tiles,
    r.total > SHOTS.per ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null));
  syncTicks();
};
