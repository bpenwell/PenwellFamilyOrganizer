'use strict';
/* Duplicates › "Tag all 16": look-alikes that aren't duplicates, such as the pages of a diary, get their tags, date, event and story
   together. One dialog, one save (POST /api/together) and one Undo. The set leaves Duplicates with it unless the box is unticked.
   `hide` takes the set off the page, `back` brings it back after Undo, `stay` draws it again when it stays. */

function tagTogether(g, { hide, back, stay }) {
  if ($('.together')) return;
  const ids = g.items.map((x) => x.id), n = ids.length;
  const SHOWN = n > 8 ? 7 : 8;
  const strip = h('div', { class: 'tg-strip', 'aria-hidden': 'true' },
    g.items.slice(0, SHOWN).map((x) => (x.thumb ? h('img', { src: thumbSrc(x.id, x.thumb), alt: '' }) : h('div', { class: 'fd-noimg' }))),
    n > SHOWN ? h('div', { class: 'tg-more' }, `+${n - SHOWN}`) : null);

  // tags: a row each, with the kind in front
  const rows = [], list = h('div', { class: 'tg-tags' });
  const addRow = () => {
    const grp = groupSelect(rows.length ? rows[rows.length - 1].grp.value : 'Things');
    grp.setAttribute('aria-label', 'Kind of tag');
    const box = tagNameInput(grp, '');
    box.name.placeholder = 'Such as diary, Grandma Jo, baseball';
    box.name.setAttribute('aria-label', 'Tag');
    rows.push({ grp, box });
    add(list, h('div', { class: 'tg-tag' }, grp, box.name, box.dl), kindHint(grp));
    return box.name;
  };
  const firstTag = addRow();

  // date: says what it was read as while it's typed
  const date = h('input', { type: 'text', placeholder: 'July 1987, 7/4/1987 or 1987', 'aria-label': 'Date' });
  const OWN = 'Leave this empty to keep the date each photo has.';
  const says = h('div', { class: 'small muted fd-says', 'aria-live': 'polite' }, OWN);
  const readDate = async () => {
    const q = date.value.trim();
    const r = q ? await apiRaw(`/api/date-parse?q=${encodeURIComponent(q)}`).catch(() => null) : null;
    if (date.value.trim() !== q) return false;
    const bad = !!(r && r.error);
    says.className = bad ? 'fd-says fd-bad' : `small fd-says ${r ? 'ok' : 'muted'}`;
    date.classList.toggle('fd-bad-input', bad);
    date.setAttribute('aria-invalid', String(bad));
    put(says, bad ? r.error : r ? [`All ${n} get the date `, h('b', {}, [r.label, ...r.more].join(' · '))] : q ? '' : OWN);
    return !bad;
  };
  date.addEventListener('input', debounce(readDate, 200));

  // event: one that is there already (the nearest in time when several have that name), or a new one
  let events = [];
  const names = h('datalist', { id: 'tg-events' });
  const event = h('input', { type: 'text', list: 'tg-events', autocomplete: 'off', placeholder: 'Such as Grandma\'s diary', 'aria-label': 'Event' });
  const goes = h('div', { class: 'small muted fd-says', 'aria-live': 'polite' });
  const around = Date.parse((g.items.find((x) => x.taken_at) || {}).taken_at);
  const far = (e) => (Number.isNaN(around) || !e.start_at ? Infinity : Math.abs(Date.parse(e.start_at) - around));
  const eventPicked = () => {
    const q = event.value.trim().toLowerCase();
    return q ? events.filter((e) => (e.name || '').toLowerCase() === q).reduce((a, e) => (!a || far(e) < far(a) ? e : a), null) : null;
  };
  const sayEvent = () => {
    const e = eventPicked();
    goes.textContent = !event.value.trim() ? '' : e ? `Adds them to this event: ${eventWhen(e)}, ${plural(e.photo_count, 'photo')}.` : 'Starts a new event with these photos.';
  };
  event.addEventListener('input', sayEvent);
  const eventsKnown = api('/api/events').then((r) => {
    events = r.events;
    put(names, [...new Set(events.map((e) => e.name).filter(Boolean))].map((x) => h('option', { value: x })));
    sayEvent();
    return true;
  }).catch(() => false);

  const story = h('textarea', { rows: 3, 'aria-label': 'Story', placeholder: 'Such as Grandma wrote in this diary every night at the lake house.' });
  const notDup = h('input', { type: 'checkbox', checked: true });

  const save = async (close) => {
    const tags = rows.map((r) => ({ group: r.grp.value, name: r.box.resolve() })).filter((t) => t.name);
    const typed = { date: date.value.trim(), event: event.value.trim(), story: story.value.trim() };
    if (!tags.length && !typed.date && !typed.event && !typed.story) { firstTag.focus(); toast('Fill in at least one of the boxes.'); return; }
    if (typed.date && !await readDate()) { date.focus(); return; }
    if (typed.event && !await eventsKnown) { toast('Your events couldn\'t be loaded, so nothing was saved. Close this and try again.'); return; }
    const e = eventPicked();
    const r = await guard(() => api('/api/together', { ids, tags, date: typed.date, story: typed.story, author: localStorage.getItem('fp-author') || '',
      event: e ? { id: e.id } : { name: typed.event }, not_duplicates: notDup.checked ? g.key : null }));
    if (!r) return;
    close();
    S.tagsCache = null;
    if (notDup.checked) hide(); else stay();
    refreshLib();
    toastAction(`Saved for ${plural(r.photos, 'photo')}.`
      + (r.split_into.length ? ` Added ${r.split_into.join(', ')} as separate people.` : '')
      + (r.moving ? ' They\'re moving to the right folder.' : '')
      + (r.waits ? ' The files stay where they are until you move them in Manage › Folders › Sort photos.' : ''), 'Undo', async () => {
      if (!await guard(() => api('/api/together/undo', { run: r.run }))) return;
      S.tagsCache = null;
      toast('Undone. The photos are as they were.');
      refreshLib();
      back();
    });
  };

  modal(`Tag ${n === 2 ? 'both' : `all ${n}`} photos`, h('div', { class: 'fd tg' }, strip,
    h('label', {}, 'Tags ', infoTip('A tag is a word you can search for: a name, a place or a thing. For a place, type country/state/town, such as USA/Maine/Bar Harbor.')),
    list,
    h('button', { class: 'link', onclick: () => addRow().focus() }, '+ Another tag'),
    h('label', {}, 'Date'), date, says,
    h('label', {}, 'Event ', infoTip('An event keeps photos together under one name. The photos leave the event they are in now.')), event, names, goes,
    h('label', {}, 'Story ', infoTip('It shows beside each of these photos, and you can search for any word in it. Enter starts a new line, and Ctrl+Enter saves.')), story,
    h('label', { class: 'tg-not' }, notDup, ' They\'re not duplicates, so hide this set')),
  (close) => [h('button', { onclick: close }, 'Cancel'),
    h('button', { class: 'primary', onclick: (ev) => busy(ev.currentTarget, 'Saving…', () => save(close)) }, `Save for ${n === 2 ? 'both' : `all ${n}`}`)],
  'together sticky');  // a stray click beside the box must not lose the story
  firstTag.focus();
}
