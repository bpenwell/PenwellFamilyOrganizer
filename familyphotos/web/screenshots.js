'use strict';
/* Manage › Clear screenshots (screenshots.py): pictures of a phone or computer screen, each with the reason it is listed.
   Nothing goes by itself. "Archive all" is only for the sure ones nobody did anything with, and only archives. */

const SHOTS = { group: 'sure', kept: false, page: 0, per: Number(PREF.get('shotsPer', 60)) || 60, picked: new Set(), last: null };

window.screenshotsPage = async function screenshotsPage(v, again) {
  if (!again) { SHOTS.picked.clear(); put(v, h('main', { class: 'content' }, h('div', { class: 'muted' }, 'Looking for screenshots…'))); }
  const qs = new URLSearchParams({ group: SHOTS.group, limit: SHOTS.per, offset: SHOTS.page * SHOTS.per });
  if (SHOTS.kept) qs.set('kept', '1');
  const r = await guard(() => api('/api/screenshots?' + qs));
  if (!r) { if (!again) couldntLoad(v, () => window.screenshotsPage(v)); return; }
  if (!r.items.length && SHOTS.page > 0 && r.total) { SHOTS.page = Math.floor((r.total - 1) / SHOTS.per); window.screenshotsPage(v, true); return; }
  if (!again && !SHOTS.kept && SHOTS.group === 'sure' && !r.sure && r.maybe) { SHOTS.group = 'maybe'; window.screenshotsPage(v, true); return; }
  const job = ((await api('/api/status').catch(() => ({}))) || {}).screenshots;
  const { picked } = SHOTS;
  const reload = (top) => {
    if (!(S.view === 'manage' && S.tool === 'screenshots' && v.isConnected)) return;
    if (top) window.screenshotsPage(v, true).then(() => window.scrollTo(0, 0)); else keepScroll(() => window.screenshotsPage(v, true));
  };
  const show = (change) => { Object.assign(SHOTS, { page: 0 }, change); picked.clear(); reload(true); };
  const go = (p) => { SHOTS.page = Math.max(0, p); picked.clear(); reload(true); };
  const done = () => { picked.clear(); reload(); };
  const keep = async (ids, ok) => {
    if (!await guard(() => api('/api/screenshots/ok', { ids, ok }))) return;
    done();
    if (ok) toastAction(`Kept ${plural(ids.length, 'picture')}. ${ids.length === 1 ? 'It won\'t' : 'They won\'t'} be listed again.`, 'Undo', () => keep(ids, false));
    else toast(`Put ${plural(ids.length, 'picture')} back on the list.`);
  };
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const pager = () => reviewPager(SHOTS, r.total, go);
  const renderBar = () => {
    headHeight();
    const ids = [...picked];
    const onPage = r.items.length && r.items.every((x) => picked.has(x.id));
    const tab = (key, label, n) => h('button', { 'aria-pressed': String(SHOTS.group === key), class: SHOTS.group === key ? 'on' : '', onclick: () => show({ group: key }) }, `${label} (${n.toLocaleString()})`);
    put(bar,
      h('div', { class: 'row' },
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} picked` : 'Nothing picked'),
        h('button', { disabled: !r.items.length, onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unpick this page' : 'Pick this page'),
        ids.length ? h('button', { class: 'link', onclick: () => { picked.clear(); syncTicks(); } }, 'Clear') : null,
        h('span', { class: 'spacer' }),
        SHOTS.kept ? h('button', { disabled: !ids.length, onclick: () => keep(ids, false) }, 'Put back on the list')
          : [r.items.length ? h('button', { class: 'swipe-go', title: 'Go through this page one picture at a time, on the whole screen',
            onclick: () => swipeReview(r.items.map((x) => ({ key: x.id, items: [x], suggest: null, label: x.why })), { onDone: done }) }, 'Swipe review') : null,
          h('button', { disabled: !ids.length, onclick: () => keep(ids, true) }, 'Keep these'),
          h('button', { class: 'danger', disabled: !ids.length, onclick: () => deleteFlow([{ ids, keep_id: null }], done, { done: () => { reload(); } }) }, ids.length ? `Archive or delete ${ids.length.toLocaleString()}…` : 'Archive or delete…'),
          r.all ? h('button', { class: 'primary shots-all', onclick: (e) => archiveAllShots(r, done, e.currentTarget) }, `Archive all ${r.all.toLocaleString()}…`) : null]),
      h('div', { class: 'row small' },
        SHOTS.kept ? null : h('span', { class: 'seg', role: 'group', 'aria-label': 'Which ones' }, tab('sure', 'Surely screenshots', r.sure), tab('maybe', 'Maybe', r.maybe)),
        r.kept || SHOTS.kept ? h('label', {}, h('input', { type: 'checkbox', checked: SHOTS.kept, onchange: (e) => show({ kept: e.target.checked }) }), ` Show ones you kept (${r.kept.toLocaleString()})`) : null,
        reviewSizer(), h('span', { class: 'spacer' }), pager()));
  };
  const { tiles, syncTicks } = reviewTiles(r.items, SHOTS, {
    open: (i) => openViewerList(r.items, i, () => reload()), changed: renderBar,
    foot: (x) => h('div', { class: 'small shots-why' }, x.why, x.held && !SHOTS.kept && SHOTS.group === 'sure' ? h('span', { class: 'badge ok', style: { marginLeft: '6px' }, title: 'Archive all leaves this one here' }, x.held) : null) });
  put(v, h('main', { class: 'content blur-view shots-view' },
    h('h2', { style: { margin: 0 } }, 'Clear screenshots', infoTip('Found by the name, the folder, or a note the phone leaves in the file. "Maybe" are pictures that are exactly as big as a phone screen. Nothing goes without asking.')),
    h('p', { class: 'muted' }, SHOTS.kept ? 'Pictures you kept. You can put any of them back on the list.'
      : r.sure || r.maybe ? 'Pictures of a phone or computer screen, like chats, maps and receipts. Keep the ones you want, and archive the rest. Archived ones can be put back any time.'
        : 'No screenshots found.'),
    job && job.state === 'working' ? h('p', { class: 'small warn' }, `Still checking: ${job.done.toLocaleString()} of ${plural(job.total, 'picture')}. More may be added here.`) : null,
    bar, tiles,
    r.total > SHOTS.per ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null));
  syncTicks();
};

// Every sure one at once, over all pages. Ones with a story, a heart, a named person, or a tag or date set by hand stay on the list.
async function archiveAllShots(r, after, btn) {
  const got = await busy(btn, 'Counting…', () => guard(() => api('/api/screenshots?all=1')));
  if (!got || !got.ids.length) return;
  const { ids } = got;
  const stay = r.sure - ids.length;
  modal(`Archive all ${plural(ids.length, 'screenshot')}?`, h('div', {},
    h('p', {}, `They're set aside, also the ones on other pages. They stay on this drive, and you can put them back any time from Manage › Clean up › Archive.`),
    stay > 0 ? h('p', {}, `${plural(stay, 'picture stays', 'pictures stay')} on the list, because someone wrote a story, added a heart or a tag, set the date, or named a person in ${stay === 1 ? 'it' : 'them'}.`) : null,
    window.copyLine ? copyLine(ids) : null),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: async (e) => {
      // they leave the page at once; when all are archived, the way back is offered
      const ended = (st) => {
        after();
        if (!st || st.state !== 'done' || st.failed || !st.archived) return false;
        toastAction(`Archived ${plural(st.archived, 'screenshot')}.`, 'Put back', () => archiveJob('restore', [{ ids, keep_id: null }], st.archived, null, null, false, { done: () => { after(); } }));
        return true;
      };
      if (await archiveJob('archive', [{ ids, keep_id: null }], ids.length, after, e.currentTarget, false, { done: ended })) close();
    } }, `Archive ${ids.length.toLocaleString()} files`)]);
}
