'use strict';
/* The panel on top of Events (splitevents.py): events that hold photos from different times. Each one is shown as the parts it would become,
   with their photos and dates, before anything happens. "Split" does them all with one Undo, which stays until the page is left;
   "Keep together" takes an event off the list for good. Nothing here is told by color or place alone. */

// a folder that is only a month, "2016-12", reads as "December 2016"
function eventTitle(e) {
  if (e.name) return e.name;
  const last = (e.folder || '').split('/').pop();
  if (!last) return 'Top of the drive';
  const m = last.match(/^((?:19|20)\d\d)[-_. ](0?[1-9]|1[0-2])$/);
  return m ? `${MONTHS[Number(m[2]) - 1]} ${m[1]}` : last;
}

// when the photos of one part are from: "March 4 to 6, 2017", or "About 2004" when the dates are a guess
function partWhen(p, withTime) {
  if (!p.start) return 'No date';
  const a = p.start.slice(0, 10), b = p.end.slice(0, 10);
  if (p.guess) return `About ${a.slice(0, 4)}${a.slice(0, 4) === b.slice(0, 4) ? '' : ` to ${b.slice(0, 4)}`}`;
  if (a === b) return fmtDate(p.start, withTime);
  const [y, m, d] = a.split('-').map(Number), [y2, m2, d2] = b.split('-').map(Number);
  if (y !== y2) return `${fmtDate(a)} to ${fmtDate(b)}`;
  return `${MONTHS[m - 1]} ${d} to ${m === m2 ? d2 : `${MONTHS[m2 - 1]} ${d2}`}, ${y}`;
}

// {el, ready}: the panel, hidden while there is nothing to split, and a promise for when that is known.
// `reload` draws the events below again; `unnamed` shows the ones without a name there
function splitEvents({ reload, unnamed }) {
  const FIRST = 3, PARTS = 3;
  const el = h('section', { class: 'panel split-ev', 'aria-labelledby': 'split-ev-title', hidden: true });
  let events = [], tags = false, all = false, done = false;  // done: the panel says what was split
  const title = (text) => h('h3', { id: 'split-ev-title', tabindex: '-1' }, text);
  const focusTitle = () => { const t = $('h3', el); if (t) t.focus({ preventScroll: true }); };

  const part = (p, withTime) => h('li', {},
    h('div', { class: 'se-pics' }, p.thumbs.length ? p.thumbs.map((t) => h('img', { src: thumbSrc(t.id, t.thumb), alt: '', loading: 'lazy' })) : h('div', { class: 'icon-box' }, icon('photo'))),
    h('div', {},
      h('div', { class: 'se-when' }, partWhen(p, withTime)),
      h('div', {}, plural(p.count, 'photo'), p.guess && p.start ? ', date is a guess' : ''),
      h('div', { class: 'muted' }, p.stays ? 'Stays in this event' : 'Gets its own event')));

  const row = (e) => {
    const days = e.parts.filter((p) => p.start && !p.guess).flatMap((p) => [...new Set([p.start.slice(0, 10), p.end.slice(0, 10)])]);
    const sameDay = new Set(days).size < days.length;  // a morning and an evening: only the time tells them apart
    const more = e.parts.length > PARTS + 1 ? e.parts.length - PARTS : 0;
    const path = (e.folder || '').split('/'), name = eventTitle(e), inside = e.name ? path[path.length - 1] : path[path.length - 2];
    return h('li', { tabindex: '-1', 'data-event': e.id },
      h('div', { class: 'se-head' },
        h('div', {}, h('h4', {}, name), inside && inside !== name ? h('div', { class: 'small muted', title: e.folder }, `In the folder ${inside}`) : null),
        h('button', { class: 'link', 'aria-label': `Keep ${name} together`, title: 'Leave this event as it is, and don\'t ask again', onclick: (ev) => keep(e, ev.currentTarget) }, 'Keep together')),
      h('ul', { class: 'se-parts' }, e.parts.slice(0, more ? PARTS : e.parts.length).map((p) => part(p, sameDay)),
        more ? h('li', { class: 'se-more muted' }, `and ${more} more events`) : null));
  };

  const draw = () => {
    const n = events.length;
    el.hidden = !n;
    if (!n) { put(el); return; }
    const split = () => h('button', { class: 'primary se-split', onclick: (ev) => go(ev.currentTarget) }, `Split ${plural(n, 'event')}`);
    const shown = all ? events : events.slice(0, FIRST);
    put(el,
      title(n === 1 ? '1 event holds photos from different times' : `${n.toLocaleString()} events hold photos from different times`),
      h('p', {}, `Split ${n === 1 ? 'it' : 'them'} into separate events. Your photo files stay where they are, and you can undo it until you leave this page.`),
      tags ? h('p', { class: 'muted' }, 'The new events start without the name, place and event tags the AI suggested. Tags you added stay.') : null,
      h('div', { class: 'se-do' }, split()),
      h('ul', { class: 'se-list' }, shown.map(row)),
      n > FIRST ? h('div', { class: 'se-do' },
        h('button', { class: 'se-all', 'aria-expanded': String(all), onclick: () => {
          all = !all;
          draw();
          const at = all ? rowAt(FIRST) : $('h3', el);
          if (at) at.focus({ preventScroll: all });
          if (!all) el.scrollIntoView({ block: 'nearest' });
        } }, all ? 'Show fewer' : `Show all ${n.toLocaleString()} events`),
        all ? split() : null) : null);
  };
  const rowAt = (i) => el.querySelectorAll('.se-list > li')[i];

  const load = async () => {
    const r = await api('/api/events/regroup', { apply: false }).catch(() => null);  // an offer: without an answer there is just no panel
    if (!r) return;
    events = r.events;
    tags = r.claude_tags_removed > 0;
    draw();
  };

  const keep = async (e, btn) => {
    if (!await busy(btn, 'Saving…', () => guard(() => api('/api/events/keep-together', { id: e.id })))) return;
    const i = events.indexOf(e);
    events = events.filter((x) => x !== e);
    draw();
    const next = rowAt(Math.min(i, el.querySelectorAll('.se-list > li').length - 1));
    if (next) next.focus({ preventScroll: true });
    toastAction(`${eventTitle(e)} stays together.`, 'Undo', async () => {
      if (!await guard(() => api('/api/events/keep-together', { id: e.id, on: false }))) return;
      if (done) return;  // it's offered again the next time the page opens
      events.splice(i, 0, e);
      draw();
    });
  };

  const go = async (btn) => {
    const r = await busy(btn, 'Splitting…', () => guard(() => api('/api/events/regroup', { apply: true, ids: events.map((e) => e.id) })));
    if (!r) return;
    S.tagsCache = null;
    if (!r.events_split) { toast('These events have changed since. Here is the list again.'); await load(); reload(); return; }
    done = true;
    const undo = h('button', { onclick: (ev) => back(r.run, ev.currentTarget) }, 'Undo');
    put(el, title(`${plural(r.events_split, 'event')} split`),
      h('p', {}, `You have ${plural(r.new_events, 'new event')} without a name.`),
      h('div', { class: 'se-do' }, h('button', { class: 'primary', onclick: unnamed }, 'Show events without a name'), undo));
    focusTitle();
    el.scrollIntoView({ block: 'nearest' });
    reload();
    await refreshLib();
    setReviewCount(S.lib.stats.review);
  };

  const back = async (run, btn) => {
    const r = await busy(btn, 'Undoing…', () => guard(() => api('/api/events/regroup/undo', { run })));
    if (!r) return;
    S.tagsCache = null;
    all = done = false;
    await load();
    focusTitle();
    toast(r.left ? `${plural(r.events, 'event')} put back. ${plural(r.left, 'event')} changed since, so ${r.left === 1 ? 'it stays' : 'they stay'} split.` : 'Undone. The events are as they were.');
    reload();
    await refreshLib();
    setReviewCount(S.lib.stats.review);
  };

  return { el, ready: load() };
}
