/* tooearly.js: photos dated before somebody in them was born (tooearly.py), the first list on Manage › Clean up › Dates, and the line that
 * says so on the photo's own page and in Fix the date. Loaded after app.js and uses its helpers. No date changes until somebody says yes. */
const wereNot = (names) => `${names.length > 1 ? `${names.slice(0, -1).join(', ')} and ${names[names.length - 1]} weren't` : `${names[0]} wasn't`} born yet`;

// The photo's own page and quick look: why the date can't be right
window.earlyLine = (d) => (d.early && d.early.length
  ? h('div', { class: 'small warn early-line' }, d.early.map((x) => `${x.name} wasn't born until ${x.born}.`).join(' ')) : null);

function birthDateDialog(name, born, after) {
  const box = h('input', { type: 'text', value: born, placeholder: 'July 4 2018, or just 2018', 'aria-label': `When was ${name} born?` });
  modal(`When was ${name} born?`, h('div', {}, box), (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    if (!box.value.trim()) { box.focus(); return; }
    const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/people', { name, birth_date: box.value.trim() })));
    if (r) { close(); after(); }
  } }, 'Save')]);
  setTimeout(() => box.focus(), 0);
}

window.earlyPanel = (changed) => {
  const box = h('div', { class: 'panel pd-panel early-panel', hidden: true });
  const flipped = new Set();  // ticks somebody changed stay that way when the list is loaded again
  const load = async () => {
    const r = await api('/api/early').catch(() => null);
    if (!box.isConnected) return;
    box.hidden = !r || !r.waiting;
    if (!box.hidden) draw(r); else put(box);
  };
  const again = () => { load(); changed(); };
  const save = async (btn, items) => {
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/early/use', { items })));
    if (!r) return;
    toastAction(`Date fixed for ${plural(r.changed, 'photo')}.${r.moving ? ' They\'re moving to the right folder.' : ''}${r.waits ? ' Some files stay where they are until you answer a question in Manage.' : ''}`, 'Undo', async () => {
      const u = await guard(() => api('/api/datefix/forget', { ids: r.ids }));
      if (u) { toast('Put the old dates back.'); again(); }
    });
    again();
  };
  const draw = (r) => {
    const old = box.querySelector('.pd-grid'), at = old ? old.scrollTop : 0;
    const ticked = (x) => !!x.date && x.sure !== flipped.has(x.id);
    const use = h('button', { class: 'primary', onclick: (e) => save(e.currentTarget, r.photos.filter(ticked).map((x) => ({ id: x.id, date: x.date }))) });
    const count = () => { const n = r.photos.filter(ticked).length; use.disabled = !n; use.textContent = n ? `Use ${n === 1 ? 'this date' : `these ${n} dates`}` : 'Tick the dates that are right'; };
    const items = r.photos.map((x) => ({ id: x.id, filename: x.filename, kind: x.kind, thumb: x.thumb, taken_at: x.taken_at }));
    const grid = h('div', { class: 'pd-grid' }, r.photos.map((x, i) => {
      const tick = x.date ? h('input', { type: 'checkbox', checked: ticked(x), 'aria-label': `${x.label} is right for ${x.filename}` }) : null;
      const tile = h('div', { class: 'pd-tile' },
        h('button', { class: 'fd-pic', title: 'See it bigger', onclick: () => openViewerList(items, i, again) },
          x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: x.filename, loading: 'lazy' }) : h('span', { class: 'fd-noimg' })),
        h('div', { class: 'small' }, h('span', { class: 'fd-before', title: 'The date it has now' }, fmtDate(x.taken_at))),
        h('div', { class: 'small warn' }, x.people.map((p) => h('div', {}, `${p.name} was born ${p.born}`))),
        x.date ? h('label', { class: 'check-line' }, tick, ' ', h('b', {}, x.label)) : h('div', { class: 'small muted' }, 'No better date found'),
        x.date ? h('div', { class: 'small muted' }, x.why) : null,
        h('div', { class: 'row small pd-more' }, h('button', { class: 'link', onclick: () => fixDateDialog([x.id], again) }, x.date ? 'Another date…' : 'Pick a date…'),
          h('button', { class: 'link', title: 'Keep this date and take the photo off this list', onclick: async () => { if (await guard(() => api('/api/early/ok', { ids: [x.id] }))) again(); } }, 'Date is right')));
      if (tick) {
        tick.addEventListener('change', () => { if (tick.checked === x.sure) flipped.delete(x.id); else flipped.add(x.id); tile.classList.toggle('on', tick.checked); count(); });
        tile.classList.toggle('on', tick.checked);
      }
      return tile;
    }));
    count();
    const more = r.waiting - r.photos.length;
    put(box, h('h3', { style: { margin: '0 0 6px' } }, 'Dated before somebody was born ', infoTip('Only people you confirmed count, with the birth date you gave them. If the name is wrong instead, open the photo and change it there.')),
      h('p', {}, `${plural(r.waiting, 'photo has', 'photos have')} a date from before somebody in ${r.waiting === 1 ? 'it' : 'them'} was born. Check the new dates.`),
      r.doubt.map((p) => h('p', { class: 'early-doubt' }, `${p.n.toLocaleString()} of ${p.name}'s ${p.of.toLocaleString()} photos are from before ${p.born}. Is that birth date right? `,
        h('button', { onclick: () => birthDateDialog(p.name, p.born, again) }, 'Change the birth date…'))),
      grid, more > 0 ? h('p', { class: 'small muted' }, `${more.toLocaleString()} more come after these.`) : null,
      r.photos.some((x) => x.date) ? h('div', { class: 'row', style: { marginTop: '10px' } }, use) : null);
    const g = box.querySelector('.pd-grid');
    if (g) g.scrollTop = at;
  };
  setTimeout(load, 0);
  return box;
};
