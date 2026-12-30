'use strict';
/* Duplicates › Damaged files (broken.py): videos and photos with nothing in them that can be shown. They are in no set of copies.
   Nothing goes by itself: somebody picks what goes to the Archive, or leaves them alone. */

const DMG = { kept: false, page: 0, per: 60, picked: new Set(), last: null, seq: 0 };

// el: the place under the tabs. again(): the whole page once more, with new counts on the tabs
window.damagedFiles = async function damagedFiles(el, again) {
  const seq = ++DMG.seq;
  const qs = new URLSearchParams({ limit: DMG.per, offset: DMG.page * DMG.per });
  if (DMG.kept) qs.set('kept', '1');
  const r = await guard(() => api('/api/damaged?' + qs));
  if (seq !== DMG.seq || !el.isConnected) return;
  if (!r) { couldntLoad(el, () => damagedFiles(el, again)); return; }
  if (!r.items.length && DMG.page > 0 && r.total) { DMG.page = Math.floor((r.total - 1) / DMG.per); return damagedFiles(el, again); }
  const picked = DMG.picked;
  const reload = () => { picked.clear(); again(); };
  const go = (p) => { DMG.page = p; picked.clear(); damagedFiles(el, again); };
  const leave = async (ids, ok) => {
    if (!await guard(() => api('/api/damaged/ok', { ids, ok }))) return;
    toast(ok ? `Left ${plural(ids.length, 'file')} alone. ${ids.length === 1 ? 'It isn\'t' : 'They aren\'t'} listed again.` : `Put ${plural(ids.length, 'file')} back on the list.`);
    reload();
  };
  const archive = (ids) => deleteFlow([{ ids, keep_id: null }], reload, { archiveOnly: true, noun: 'file' });
  const bar = h('div', { class: 'row sticky-bar' });
  const { tiles, syncTicks } = reviewTiles(r.items, DMG, {
    open: () => {},
    changed: () => {
      headHeight();
      const ids = [...picked], onPage = r.items.length && r.items.every((x) => picked.has(x.id));
      put(bar,
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} selected` : 'Nothing selected'),
        h('button', { onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unselect this page' : 'Select this page'),
        h('span', { class: 'spacer' }),
        r.total > DMG.per ? reviewPager(DMG, r.total, go) : null,
        DMG.kept ? h('button', { disabled: !ids.length, onclick: () => leave(ids, false) }, 'Put back on the list')
          : [h('button', { disabled: !ids.length, onclick: () => leave(ids, true) }, 'Leave them alone'),
            h('button', { class: 'danger', disabled: !ids.length, onclick: () => archive(ids) }, ids.length ? `Move ${plural(ids.length, 'file')} to the Archive` : 'Move to the Archive')]);
    },
    notes: (x) => h('span', { class: 'badge warnb', style: { marginLeft: '6px' } }, x.why),
    foot: (x) => h('div', { class: 'small' }, h('span', { class: 'muted' }, `${x.kind === 'video' ? 'Video' : 'Photo'} · ${fmtBytes(x.size || 0)} · ${x.folder || 'top folder'}`),
      x.good ? h('div', {}, `${x.kind === 'video' ? 'A video' : 'A photo'} with the same name works. `,
        h('button', { class: 'link', title: x.good.path, onclick: (e) => { e.stopPropagation(); openViewerList([x.good], 0); } }, 'Open it')) : null),
  });
  const all = h('button', { onclick: async () => {
    const a = await guard(() => api('/api/damaged?all=1'));
    if (a) archive(a.ids);
  } }, `Move all ${r.total.toLocaleString()} to the Archive…`);
  put(el,
    h('div', { class: 'panel row tier-bar' },
      h('div', { style: { flex: 1 } }, DMG.kept ? 'Files you left alone.' : 'The app found nothing to show in these files. They aren\'t copies of each other. ',
        DMG.kept ? null : infoTip('This happens when copying was cut short or an old drive wore out. The app can\'t repair them. An empty or blank file has nothing left to repair. '
          + 'For the others, look for the same video on an old phone, camera, disc or drive, or try the free VLC player.')),
      !DMG.kept && r.total > 1 ? all : null),
    r.left_alone || DMG.kept ? h('p', { class: 'small muted' }, DMG.kept ? '' : `${plural(r.left_alone, 'file')} left alone. `,
      h('button', { class: 'link', onclick: () => { DMG.kept = !DMG.kept; go(0); } }, DMG.kept ? 'Back to the list' : 'Show them')) : null,
    r.items.length ? [bar, tiles] : h('p', { class: 'muted' }, 'Nothing here.'));
  syncTicks();
};
