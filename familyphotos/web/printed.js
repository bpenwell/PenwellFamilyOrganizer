/* printed.js: dates printed on the picture itself (printed.py). The line at the top of Fix the date, and the list on Manage › Clean up › Dates.
 * Loaded after app.js and uses its helpers. A printed date is only offered: it's saved when somebody says yes. */
const printedSrc = (id, date) => `/printed/${id}?v=${date}`;
const PRINTED_TIP = 'This happens on this computer. Your photos are never uploaded, and no date changes until you say so.';
const printedGoing = (job) => !!job && ['starting', 'downloading', 'reading'].includes(job.state);

// Fix the date, for one photo: the date printed on it, with that part of the photo beside it to check
// (`use` saves one date, `fill` puts several in the box)
window.printedLine = (id, kind, use, fill) => {
  const video = kind === 'video', on = video ? 'in the video' : 'on the photo';
  const el = h('div', { class: 'pd-line', 'aria-live': 'polite' });
  const say = (...x) => put(el, h('div', { class: 'small muted' }, ...x));
  const look = async (start) => {
    const r = await apiRaw('/api/printed/read', { id, look: start === true }).catch(() => null);
    if (!el.isConnected) return;
    if (!r || r.error) { put(el); return; }
    if (r.state === 'found' && r.more.length) {  // a sheet of stills, an album page or a tape: tick the days that matter, and they go in the box below
      const all = [r.dates[0], ...r.more].sort((a, b) => (a.date < b.date ? -1 : 1));
      const ticked = () => fill(all.filter((_, i) => boxes[i].checked).map((x) => x.label.replace(',', '')));
      const boxes = all.map(() => h('input', { type: 'checkbox', checked: video, onchange: ticked }));
      put(el, h('div', { class: 'pd-found pd-several' }, h('div', { class: 'small muted' }, video ? 'There are several days in this video. Untick any that are wrong, then save.' : 'Several dates are printed on this photo. Tick the ones to keep. '),
        h('div', { class: 'pd-ticks' }, all.map((d, i) => h('label', { class: 'check-line' }, boxes[i], ' ', d.label)))));
      if (video) ticked();
    } else if (r.state === 'found') {
      put(el, r.dates.map((d, i) => h('div', { class: 'fd-row pd-found' },
        h('img', { class: 'pd-strip', src: printedSrc(id, r.dates[0].date), alt: `The date ${on}` }),
        h('div', { class: 'fd-text' }, h('div', {}, h('b', {}, d.label)), h('div', { class: 'small muted' }, i ? 'Or read the other way round' : `Printed ${on}`), d.early.length ? h('div', { class: 'small warn' }, `${wereNot(d.early)}.`) : null),
        h('button', { class: i ? '' : 'primary', onclick: () => use(d.date) }, 'Use this date'))));
    } else if (r.state === 'wait') {
      say(r.message || 'Getting the date reader ready…');
      setTimeout(() => el.isConnected && look(), 1000);
    } else if (r.state === 'offer') {
      put(el, h('div', { class: 'row' }, h('button', { onclick: (e) => busy(e.currentTarget, 'Starting…', () => look(true)) }, 'Look for a date in this video'),
        infoTip(`Old camcorders showed the date in a corner of the picture. A long tape can take a few minutes, and you can close this meanwhile. ${PRINTED_TIP}`)),
      r.message ? h('div', { class: 'small bad' }, r.message) : null);
    } else if (r.state === 'ask') {
      put(el, h('div', { class: 'row' }, h('button', { onclick: async (e) => {
        if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/printed/scan', { id })))) look();
      } }, video ? 'Look for a date in this video' : 'Read the date printed on the photo'),
      infoTip(`The first time, it downloads a free date reader (${r.download_mb} MB). It then checks your other photos and videos without a sure date, one after the other. ${PRINTED_TIP}`)),
      r.message ? h('div', { class: 'small bad' }, r.message) : null);
    } else say(video ? 'No date found in this video.' : 'No date found printed on this photo.');
  };
  if (!video) say('Looking for a date printed on the photo…');
  setTimeout(look, 0);
  return el;
};

// The Dates page: start, how far it is, and the dates that were read, to say yes or no to
window.printedPanel = (changed) => {
  const box = h('div', { class: 'panel pd-panel' });
  let timer = null, seen = '';
  const off = new Set(), on = new Set();  // what somebody ticked or unticked stays that way while more come in
  const load = async () => {
    clearTimeout(timer);
    const r = await api('/api/printed').catch(() => null);
    if (!r) { put(box); box.hidden = true; return; }
    if (!r.support.ok) { box.hidden = true; return; }
    if (printedGoing(r.job)) timer = setTimeout(() => box.isConnected && load(), 2000);
    const now = JSON.stringify([r.job, r.waiting, r.to_check, r.videos]);
    if (now !== seen) { if (seen && !printedGoing(r.job) && window.refreshGuide) window.refreshGuide(); seen = now; draw(r); }
  };
  const start = (label, cls) => h('button', { class: cls, onclick: async (e) => {
    if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/printed/scan', {})))) load();
  } }, label);
  const progress = (job) => [
    h('div', {}, job.state === 'reading' && !job.total ? (job.paused ? 'Paused' : job.waiting ? 'Waiting for another task to finish' : 'Starting…') : job.state === 'reading' ? `Reading printed dates: ${job.done.toLocaleString()} of ${plural(job.total, job.unit === 'videos' ? 'video' : 'photo')}, ${plural(job.found, 'date')} found so far`
      + (job.paused ? ' · paused' : job.waiting ? ' · waiting for another task' : job.eta_seconds != null ? ` · ${fmtEta(job.eta_seconds)}` : '') : job.message || 'Starting…'),
    job.state === 'reading' && job.total ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: `${job.total ? Math.round((job.done / job.total) * 100) : 0}%` } })) : null,
    h('div', { class: 'row' },
      h('button', { onclick: async () => { await guard(() => api(`/api/jobs/printed/${job.paused ? 'resume' : 'pause'}`, {})); load(); } }, job.paused ? 'Resume' : 'Pause'),
      h('button', { onclick: async () => { await guard(() => api('/api/printed/cancel', {})); setTimeout(load, 600); } }, 'Stop'))];
  const save = async (btn, body) => {
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/printed/use', body)));
    if (!r) return;
    toastAction(`Date fixed for ${plural(r.changed, 'photo')}.${r.moving ? ' They\'re moving to the right folder.' : ''}${r.waits ? ' Some files stay where they are until you answer a question in Manage.' : ''}`, 'Undo', async () => {
      const u = await guard(() => api('/api/datefix/forget', { ids: r.ids }));
      if (u) { toast('Put the old dates back.'); load(); changed(); }
    });
    load();
    changed();
  };
  // "120 photos and 14 videos"
  const many = (r) => [r.to_check ? plural(r.to_check, 'photo') : '', r.videos ? plural(r.videos, 'video') : ''].filter(Boolean).join(' and ');
  const tiles = (r) => {
    const ticked = (x) => (x.sure ? !off.has(x.id) : on.has(x.id));
    const use = h('button', { class: 'primary', onclick: (e) => save(e.currentTarget, { ids: r.photos.filter(ticked).map((x) => x.id) }) });
    const count = () => { const n = r.photos.filter(ticked).length; use.disabled = !n; use.textContent = n ? `Use ${n === 1 ? 'this date' : `these ${n} dates`}` : 'Tick the dates that are right'; };
    const items = r.photos.map((x) => ({ id: x.id, filename: x.filename, kind: x.kind, thumb: x.thumb, taken_at: x.taken_at }));
    const grid = h('div', { class: 'pd-grid' }, r.photos.map((x, i) => {
      const tick = h('input', { type: 'checkbox', checked: ticked(x), 'aria-label': `${x.label} is right for ${x.filename}` });
      const tile = h('div', { class: 'pd-tile' },
        h('button', { class: 'fd-pic', title: 'See it bigger', onclick: () => openViewerList(items, i, () => load()) },
          x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy' }) : h('span', { class: 'fd-noimg' })),
        h('img', { class: 'pd-strip', src: printedSrc(x.id, x.date), alt: x.kind === 'video' ? 'The date in the video' : 'The date on the photo', loading: 'lazy' }),
        h('label', { class: 'check-line' }, tick, ' ', h('b', {}, x.label)),
        x.early.length ? h('div', { class: 'small warn' }, `${wereNot(x.early)}.`) : x.other ? h('div', { class: 'small warn' }, 'Can be read two ways') : x.more && x.kind === 'video' ? h('div', { class: 'small muted', title: x.more_labels.join(' · ') }, `and ${plural(x.more_labels.length, 'more day')} in this video`) : x.more ? h('div', { class: 'small warn' }, 'Has other dates on it too') : null,
        h('div', { class: 'row small pd-more' }, h('button', { class: 'link', onclick: () => fixDateDialog([x.id], () => { load(); changed(); }) }, x.more ? 'Pick the dates…' : 'Another date…'),
          h('button', { class: 'link', title: 'Don\'t offer this date again', onclick: async () => { if (await guard(() => api('/api/printed/no', { ids: [x.id] }))) load(); } }, 'Not its date')));
      tick.addEventListener('change', () => { (tick.checked ? off : on).delete(x.id); (tick.checked ? on : off).add(x.id); tile.classList.toggle('on', tick.checked); count(); });
      tile.classList.toggle('on', tick.checked);
      return tile;
    }));
    count();
    const more = r.waiting - r.photos.length;
    return [h('p', {}, `${plural(r.waiting, 'photo has', 'photos have')} a date printed on ${r.waiting === 1 ? 'it' : 'them'}. Check that they were read right.`), grid,
      more > 0 ? h('p', { class: 'small muted' }, `${more.toLocaleString()} more come after these.`) : null,
      h('div', { class: 'row', style: { marginTop: '10px' } }, use,
        more > 0 ? h('button', { onclick: (e) => {
          if (confirm(`Use the printed date for all ${r.waiting.toLocaleString()} photos? Dates that were hard to read, or that can be read two ways, stay in the list. You can undo this.`)) save(e.currentTarget, { all_sure: true });
        } }, `Use all ${r.waiting.toLocaleString()} dates…`) : null)];
  };
  const draw = (r) => {
    const top = box.scrollTop, grid = box.querySelector('.pd-grid'), at = grid ? grid.scrollTop : 0;
    const going = printedGoing(r.job);
    put(box, h('h3', { style: { margin: '0 0 6px' } }, 'Dates printed on photos and videos ', infoTip(`Old cameras and camcorders printed the date in a corner of the picture. The app looks for it on photos and videos without a sure date. ${PRINTED_TIP}`)),
      going ? progress(r.job) : null,
      r.photos.length ? tiles(r) : null,
      !going && r.job && r.job.message ? h('p', { class: `small ${r.job.state === 'error' ? 'bad' : 'muted'}` }, r.job.message, r.job.state === 'error' ? [' ', copyDetailsButton(r.job.error_id || null)] : null) : null,
      !going && many(r) ? [
        !r.asked ? h('p', {}, 'The app can read the date a camera printed on the picture, and offer it to you.') : null,
        !r.support.models_ready ? h('p', { class: 'small muted' }, `The first time, it downloads a free date reader (${r.support.download_mb} MB).`) : null,
        h('div', { class: 'row' }, start(`Check ${many(r)} for a printed date`, r.photos.length ? '' : 'primary'))] : null,
      !going && !many(r) && !r.photos.length ? h('p', { class: 'muted' }, 'No printed dates to check.') : null);
    box.scrollTop = top;
    const g = box.querySelector('.pd-grid');
    if (g) g.scrollTop = at;
  };
  put(box, h('div', { class: 'muted small' }, 'Checking…'));
  setTimeout(load, 0);
  return box;
};
