'use strict';
/* Manage › Thumbnails: small pictures other programs made from the family's photos and videos (toolpics.py says why each is
   listed). "Clear all" takes the sure ones on every page; the rest is only ever picked by hand. */
const TH = { group: 'sure', kept: false, printed: false, page: 0, per: 60, picked: new Set(), last: null, seq: 0 };

window.viewThumbs = async function viewThumbs(v, again) {
  const seq = ++TH.seq;
  if (!again) { TH.picked.clear(); put(v, h('main', { class: 'content' }, h('div', { class: 'muted' }, 'Looking for thumbnails…'))); }
  const qs = new URLSearchParams({ group: TH.group, limit: TH.per, offset: TH.page * TH.per });
  if (TH.printed) qs.set('printed', '1');
  if (TH.kept) qs.set('kept', '1');
  const r = await guard(() => api('/api/thumbnails?' + qs));
  if (seq !== TH.seq) return;
  if (!r) { if (!again) couldntLoad(v, () => viewThumbs(v)); return; }
  if (!r.items.length && TH.page > 0 && r.total) { TH.page = Math.floor((r.total - 1) / TH.per); return viewThumbs(v, true); }
  if (!again && !TH.kept && !r[TH.group] && r[TH.group === 'sure' ? 'check' : 'sure']) { TH.group = TH.group === 'sure' ? 'check' : 'sure'; return viewThumbs(v); }
  const picked = TH.picked;
  const reload = (top) => {
    if (!(S.view === 'manage' && S.tool === 'thumbs' && v.isConnected)) return;
    if (top) viewThumbs(v, true).then(() => { const g = v.querySelector('.blur-view'); if (g && window.scrollY > g.offsetTop) window.scrollTo(0, g.offsetTop); });
    else keepScroll(() => viewThumbs(v, true));
    if (window.refreshGuide) window.refreshGuide();
  };
  const show = (x) => { Object.assign(TH, { page: 0 }, x); picked.clear(); reload(true); };
  const pages = Math.max(1, Math.ceil(r.total / TH.per));
  const go = (p) => { TH.page = Math.max(0, Math.min(pages - 1, p)); reload(true); };
  const pager = () => h('span', { class: 'pager' },
    h('button', { disabled: TH.page === 0, onclick: () => go(TH.page - 1), 'aria-label': 'Previous page' }, '‹'),
    h('span', { class: 'small' }, r.total ? `${(TH.page * TH.per + 1).toLocaleString()}–${Math.min(r.total, (TH.page + 1) * TH.per).toLocaleString()} of ${r.total.toLocaleString()}` : '0'),
    h('button', { disabled: TH.page >= pages - 1, onclick: () => go(TH.page + 1), 'aria-label': 'Next page' }, '›'));
  const keep = async (ids, on) => {
    if (!await guard(() => api('/api/thumbnails/keep', { ids, on }))) return;
    toast(on ? `Kept ${plural(ids.length, 'picture')}. ${ids.length === 1 ? 'It won\'t' : 'They won\'t'} be listed again.` : `Put ${plural(ids.length, 'picture')} back on the list.`);
    drop(ids); reload();
  };
  // Pictures that go leave the page at once, and the next ones come in when the app has them. Nobody waits for the drive.
  const drop = (ids) => {
    const gone = new Set(ids), n = r.items.filter((x) => gone.has(x.id)).length;
    r.items = r.items.filter((x) => !gone.has(x.id));
    r.total = Math.max(r.items.length, r.total - ids.length);
    if (!TH.kept) r[TH.group] = Math.max(r.items.length, r[TH.group] - ids.length);
    for (const b of boxes.splice(0)) { if (gone.has(b[1].id)) b[2].remove(); else boxes.push(b); }
    for (const id of ids) picked.delete(id);
    if (n && !r.items.length && r.total) put(tiles, h('p', { class: 'muted' }, 'Getting the next ones…'));
    syncTicks();
  };
  const mayShow = (n) => (n ? `${plural(n, 'picture', 'pictures')} may show a date printed in the picture that nobody has checked. Manage › Clean up › Dates can read it. That date could help you date the video or photo it came from.` : '');
  const remove = (ids, opts = {}) => deleteFlow([{ ids, keep_id: null }], () => { drop(ids); reload(); }, { ...opts, done: ifStayed(reload) });
  const clearAll = async (btn) => {
    const got = await busy(btn, 'Counting…', () => guard(() => api('/api/thumbnails?all=1' + (TH.printed ? '&printed=1' : ''))));
    if (!got || !got.ids.length) return;
    const wait = TH.printed ? 0 : r.printed, stay = r.sure - got.ids.length - wait, unused = got.dates.filter((d) => got.ids.includes(d.thumb)).length;
    remove(got.ids, { page: true, intro: [`This takes the thumbnails on every page, not only this one.`,
      stay > 0 ? `${plural(stay, 'picture stays', 'pictures stay')}, because you used ${stay === 1 ? 'it' : 'them'}, for example to name a person or a pet.` : '',
      wait ? `${plural(wait, 'more stays', 'more stay')} for now, because a date may be printed in the picture.` : mayShow(r.printed),
      unused ? `${plural(unused, 'thumbnail knows', 'thumbnails know')} a date that the full-size photo is missing. Press Cancel, then "Use these dates", to save ${unused === 1 ? 'it' : 'them'} first.` : ''].filter(Boolean).join(' ') });
  };
  const useDates = async (btn) => {
    const got = await busy(btn, 'Saving…', () => guard(() => api('/api/thumbnails/dates', {})));
    if (got) { toast(`Saved the date on ${plural(got.changed, 'photo')}. You can find them in Manage › Clean up › Dates.`); reload(); }
  };
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const tab = (k, label, n) => h('button', { class: TH.group === k ? 'on' : '', 'aria-pressed': String(TH.group === k), onclick: () => show({ group: k }) }, `${label} (${n.toLocaleString()})`);
  const boxes = [];
  const renderBar = () => {
    headHeight();
    const ids = [...picked], onPage = r.items.length && r.items.every((x) => picked.has(x.id));
    put(bar,
      h('div', { class: 'row' },
        h('b', {}, ids.length ? `${ids.length.toLocaleString()} picked` : 'Nothing picked'),
        h('button', { disabled: !r.items.length, onclick: () => { for (const x of r.items) { if (onPage) picked.delete(x.id); else picked.add(x.id); } syncTicks(); } }, onPage ? 'Unpick this page' : 'Pick this page'),
        ids.length ? h('button', { class: 'link', onclick: () => { picked.clear(); syncTicks(); } }, 'Clear') : null,
        h('span', { class: 'spacer' }),
        TH.kept ? h('button', { disabled: !ids.length, onclick: () => keep(ids, false) }, 'Put back on the list')
          : [h('button', { disabled: !ids.length, onclick: () => keep(ids, true) }, 'Keep these'),
            h('button', { class: 'danger', disabled: !ids.length, onclick: () => remove(ids, { intro: mayShow(r.items.filter((x) => x.printed && picked.has(x.id)).length) }) }, 'Archive or delete…'),
            TH.group === 'sure' && (r.all || TH.printed) ? h('button', { class: 'primary thumbs-all', onclick: (e) => clearAll(e.currentTarget) }, `Clear all ${r.all.toLocaleString()}…`) : null]),
      h('div', { class: 'row small' },
        TH.kept ? null : h('span', { class: 'seg', role: 'group', 'aria-label': 'Which ones' }, tab('sure', 'Thumbnails', r.sure), tab('check', 'Look at these first', r.check)),
        TH.kept ? null : infoTip('The app isn\'t sure about these. For some it found no bigger photo, so the small one may be the only copy you have. Others are very small photos, or big pictures that a program made. "Clear all" never takes them.', 'What does "Look at these first" mean?'),
        r.kept || TH.kept ? h('label', {}, h('input', { type: 'checkbox', checked: TH.kept, onchange: (e) => show({ kept: e.target.checked }) }), ` Show ones you kept (${r.kept.toLocaleString()})`) : null,
        !TH.kept && TH.group === 'sure' && r.printed ? h('span', {}, h('label', {}, h('input', { type: 'checkbox', class: 'thumbs-printed', checked: TH.printed, onchange: (e) => { TH.printed = e.target.checked; reload(); } }),
          ` Also clear ${r.printed.toLocaleString()} that may show a printed date `), infoTip('Stills and strips from home videos often have the date in the picture. Manage › Clean up › Dates can read it for you. Once you say yes or no to a date there, that picture is cleared with the others.')) : null,
        reviewSizer(), h('span', { class: 'spacer' }), pager()));
  };
  const syncTicks = () => { boxes.forEach(([b, x, t]) => { b.checked = picked.has(x.id); t.classList.toggle('picked', b.checked); }); renderBar(); };
  const tiles = h('div', { class: 'blur-grid' }, r.items.map((x) => {
    const box = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `Pick ${x.filename}` });
    const toggle = (on, shift) => {
      const i = r.items.indexOf(x);
      const a = shift && TH.last != null ? r.items.findIndex((y) => y.id === TH.last) : -1;
      for (const y of a >= 0 ? r.items.slice(Math.min(a, i), Math.max(a, i) + 1) : [x]) { if (on) picked.add(y.id); else picked.delete(y.id); }
      TH.last = x.id; syncTicks();
    };
    box.addEventListener('click', (e) => { e.stopPropagation(); toggle(box.checked, e.shiftKey); });
    const tile = h('div', { class: 'blur-tile' },
      h('div', { class: 'blur-img' },
        x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb, true), alt: x.filename, loading: 'lazy', onclick: () => openViewerList(r.items, r.items.indexOf(x), () => reload()) }) : h('div', { class: 'fd-noimg' }),
        h('label', { class: 'blur-check', title: 'Pick (Shift picks a range)' }, box)),
      h('div', { class: 'blur-foot', onclick: (e) => { box.checked = !box.checked; toggle(box.checked, e.shiftKey); } },
        h('div', { class: 'small thumbs-why' }, x.why),
        x.held || x.alone || x.printed ? h('div', { class: 'small' },
          x.held ? h('span', { class: 'badge ok', title: 'Clear all leaves this one here' }, x.held) : null,
          x.printed && !x.held ? h('span', { class: 'badge', title: 'Clear all leaves this one here unless you tick the box above' }, 'May show a date') : null,
          x.alone ? h('span', { class: 'badge warnb', title: 'It may be the only copy of this photo you have' }, 'No bigger photo found') : null) : null,
        x.full ? h('div', { class: 'small' }, h('button', { class: 'link thumbs-full', title: `${x.full.filename} · ${x.full.width}×${x.full.height}`,
          onclick: (e) => { e.stopPropagation(); openViewerList([x.full, x], 0, () => reload()); } }, 'See the full-size photo')) : null,
        h('div', { class: 'small muted dup-path', title: `${x.first_folder}/${x.filename}` }, `${x.filename} · ${x.width}×${x.height}`),
        h('div', { class: 'small muted dup-path', title: x.first_folder }, x.first_folder.split('/').slice(-2).join(' › '))));
    boxes.push([box, x, tile]);
    return tile;
  }));
  put(v, h('main', { class: 'content blur-view thumbs-view' },
    h('h2', { style: { margin: 0 } }, 'Thumbnails ', infoTip('Found by their folder, their name and their size. Pictures you used to name a person or a pet are marked, and "Clear all" leaves them alone. So are ones with a story, a heart, or a tag or date you set.')),
    h('p', { class: 'muted' }, TH.kept ? 'Pictures you kept. You can put any of them back on the list.'
      : !r.sure && !r.check ? 'No thumbnails found.'
        : TH.group === 'check' ? 'These may be the only copy you have, or just small photos. Look before you clear them.'
          : 'Small pictures that other programs made from your photos and videos. Your full-size photos and videos aren\'t in this list.',
      TH.group === 'sure' && !TH.kept && r.sure ? infoTip('If a thumbnail came from a photo, the app found a bigger photo that looks the same. "See the full-size photo" opens it. Album covers and stills from videos have no bigger photo.') : null),
    r.dates.length && !TH.kept ? h('div', { class: 'panel row thumbs-dates' },
      h('span', { style: { flex: 1 } }, `${plural(r.dates.length, 'thumbnail knows', 'thumbnails know')} when a photo was taken, and the full-size photo doesn't. `,
        infoTip('The date is saved on the full-size photo, as if you had fixed it by hand. You can undo it in Manage › Clean up › Dates.')),
      h('button', { class: 'primary', onclick: (e) => useDates(e.currentTarget) }, 'Use these dates')) : null,
    bar, tiles,
    pages > 1 ? h('div', { class: 'row', style: { justifyContent: 'center', marginTop: '14px' } }, pager()) : null));
  syncTicks();
};
