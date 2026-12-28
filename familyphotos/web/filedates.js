/* filedates.js: photos whose own file has another date than the library (filedates.py), at the top of Manage › Clean up › Dates.
 * Loaded after app.js and uses its helpers. Reading the files changes nothing: a date is only changed when somebody presses the button. */
window.fileDatesPanel = (changed) => {
  const box = h('div', { class: 'panel pd-panel filedates-panel' });
  const flipped = new Set();  // ticks somebody changed stay that way when the list is loaded again
  let timer = null, seen = '';
  const going = (j) => !!j && ['working', 'paused', 'waiting', 'stopping'].includes(j.state);
  const load = async () => {
    clearTimeout(timer);
    const r = await api('/api/file-dates').catch(() => null);
    if (!r) { if (!seen) box.hidden = true; else timer = setTimeout(() => box.isConnected && load(), 3000); return; }
    if (going(r.job)) timer = setTimeout(() => box.isConnected && load(), 1500);
    const now = JSON.stringify(r);
    if (now === seen) return;
    if (seen && !going(r.job) && window.refreshGuide) window.refreshGuide();
    seen = now;
    draw(r);
  };
  const again = () => { load(); changed(); };
  const moved = (r) => `${r.moving ? ' They\'re moving to the right folder.' : ''}${r.waits ? ' Some files stay where they are until you move them in Manage › Clean up › Folders.' : ''}`;
  const undo = async (btn, body) => {
    const go = () => guard(() => api('/api/file-dates/undo', body));
    const u = await (btn ? busy(btn, 'Undoing…', go) : go());
    if (u) { toast('Put the old dates back.'); again(); }
  };
  const save = async (btn, body) => {
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/file-dates/use', body)));
    if (!r) return;
    toastAction(`Date fixed for ${plural(r.changed, 'photo')}.${moved(r)}`, 'Undo', () => undo(null, { ids: r.ids }));
    again();
  };
  const start = (label, cls) => h('button', { class: cls, onclick: async (e) => {
    if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/file-dates/scan', {})))) load();
  } }, label);
  const progress = (j) => [
    h('div', {}, j.total ? `Reading the dates: ${j.done.toLocaleString()} of ${plural(j.total, 'photo')}, ${plural(j.found, 'wrong date')} found so far`
      + (j.state === 'paused' ? ' · paused' : j.state === 'waiting' ? ' · waiting for another task' : j.eta_seconds != null ? ` · ${fmtEta(j.eta_seconds)}` : '') : 'Starting…'),
    j.total ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: `${Math.round((j.done / j.total) * 100)}%` } })) : null,
    h('div', { class: 'row' }, h('button', { onclick: async () => { await guard(() => api('/api/jobs/filedates/stop', {})); setTimeout(load, 500); } }, 'Stop'))];
  const tiles = (r) => {
    const ticked = (x) => x.sure !== flipped.has(x.id);
    const use = h('button', { class: r.sure > r.photos.length ? '' : 'primary', onclick: (e) => save(e.currentTarget, { ids: r.photos.filter(ticked).map((x) => x.id) }) });
    const count = () => { const n = r.photos.filter(ticked).length; use.disabled = !n; use.textContent = n ? `Use ${n === 1 ? 'this date' : `these ${n} dates`}` : 'Tick the dates that are right'; };
    const items = r.photos.map((x) => ({ id: x.id, filename: x.filename, kind: x.kind, thumb: x.thumb, taken_at: x.taken_at }));
    const grid = h('div', { class: 'pd-grid' }, r.photos.map((x, i) => {
      const tick = h('input', { type: 'checkbox', checked: ticked(x), 'aria-label': `${x.label} is right for ${x.filename}` });
      const tile = h('div', { class: 'pd-tile' },
        h('button', { class: 'fd-pic', title: 'See it bigger', onclick: () => openViewerList(items, i, again) },
          x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy' }) : h('span', { class: 'fd-noimg' })),
        x.taken_at ? h('div', { class: 'small' }, h('span', { class: 'fd-before', title: 'The date it has now' }, fmtDate(x.taken_at))) : null,
        h('label', { class: 'check-line' }, tick, ' ', h('b', {}, x.label)),
        x.early.length ? h('div', { class: 'small warn' }, `${wereNot(x.early)}.`) : x.sure ? null : h('div', { class: 'small warn' }, 'May be the day it was scanned or edited'),
        h('div', { class: 'row small pd-more' }, h('button', { class: 'link', onclick: () => fixDateDialog([x.id], again) }, 'Another date…'),
          h('button', { class: 'link', title: 'Don\'t offer this date again', onclick: async () => { if (await guard(() => api('/api/file-dates/no', { ids: [x.id] }))) again(); } }, 'Keep the old date')));
      tick.addEventListener('change', () => { if (tick.checked === x.sure) flipped.delete(x.id); else flipped.add(x.id); tile.classList.toggle('on', tick.checked); count(); });
      tile.classList.toggle('on', tick.checked);
      return tile;
    }));
    count();
    const more = r.waiting - r.photos.length;
    return [h('p', {}, `${plural(r.waiting, 'photo has', 'photos have')} another date in ${r.waiting === 1 ? 'its' : 'their'} own file. Use the new dates?`), grid,
      more > 0 ? h('p', { class: 'small muted' }, `${more.toLocaleString()} more come after these.`) : null,
      h('div', { class: 'row', style: { marginTop: '10px' } },
        r.sure > r.photos.length ? h('button', { class: 'primary', onclick: (e) => {
          const btn = e.currentTarget;
          modal(`Use the new dates for ${plural(r.sure, 'photo')}?`, h('p', {}, 'The photos move to the years they were taken in. You can undo this on this page.'),
            (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: () => { close(); save(btn, { all_sure: true }); } }, 'Use the new dates')]);
        } }, `Use all ${r.sure.toLocaleString()} dates…`) : null, use)];
  };
  const draw = (r) => {
    const old = box.querySelector('.pd-grid'), at = old ? old.scrollTop : 0, on = going(r.job);
    const j = r.job;
    put(box, h('h3', { style: { margin: '0 0 6px' } }, 'Dates inside your photos and videos ', infoTip('Phones and cameras save the date in each file. A date you set yourself never changes.')),
      on ? progress(j) : null,
      !on && r.photos.length ? tiles(r) : null,
      !on && j && j.state === 'failed' ? h('p', { class: 'small bad' }, j.detail, ' ', copyDetailsButton(j.error_id || null)) : null,
      !on && r.to_check ? [r.photos.length ? null : h('p', {}, 'Are photos in the wrong year? The app can look for the right date in each file.'),
        h('div', { class: 'row', style: { marginTop: '10px' } }, start(`Check the dates of ${plural(r.to_check, 'photo')}`, r.photos.length ? '' : 'primary'))] : null,
      !on && !r.to_check && !r.photos.length ? h('p', { class: 'muted' }, 'No wrong dates found.') : null,
      !on && r.used ? h('div', { class: 'row small', style: { marginTop: '10px' } }, h('span', { class: 'muted' }, `${plural(r.used, 'photo')} got the date in ${r.used === 1 ? 'its' : 'their'} file.`),
        h('button', { onclick: (e) => { if (confirm(`Give ${plural(r.used, 'photo')} the old date back?`)) undo(e.currentTarget, { all: true }); } }, 'Undo')) : null);
    const g = box.querySelector('.pd-grid');
    if (g) g.scrollTop = at;
  };
  put(box, h('div', { class: 'muted small' }, 'Checking…'));
  setTimeout(load, 0);
  return box;
};
