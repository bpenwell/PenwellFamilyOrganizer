'use strict';
/* yearpick.js: the Year list beside Photos and Videos (the family asked for one list to open instead of a row for every year). Decades
 * with their years to tick, as many as somebody likes, and "Unknown date" (`none`). Nothing ticked shows every year.
 * What is picked is kept as text, "1996,1998,none" (search.years_picked). Uses h, icon and plural from app.js. */
const YP = { open: false, top: 0, focus: null };  // the list beside the page is made again after every tick: it stays open where it was
const yearsOf = (value) => String(value || '').split(',').filter(Boolean);
const yearsText = (set) => [...set].sort().join(',') || null;
const decadeOf = (y) => `${String(y).slice(0, 3)}0`;
const wholeDecade = (d) => Array.from({ length: 10 }, (_, i) => String(Number(d) + i));

// "1996", "1990s", "1994 to 1997, 2003", "Unknown date"; more than three of those are counted
function yearsLabel(value) {
  const picked = yearsOf(value), years = picked.filter((y) => /^\d{4}$/.test(y)).map(Number).sort((a, b) => a - b);
  const parts = [];
  for (let i = 0; i < years.length;) {
    let j = i;
    while (j + 1 < years.length && years[j + 1] === years[j] + 1) j++;
    let from = years[i];
    const to = years[j];
    // whole decades first, so 1990 to 2004 is "1990s, 2000 to 2004"
    while (from % 10 === 0 && from + 9 <= to) { parts.push(`${from}s`); from += 10; }
    if (from <= to) parts.push(from === to ? String(from) : `${from} to ${to}`);
    i = j + 1;
  }
  if (picked.includes('none')) parts.push('Unknown date');
  return parts.length > 3 ? `${years.length} years${picked.includes('none') ? ' and unknown date' : ''}` : parts.join(', ');
}
// for the chip of a filter: "Year 1996", "Years 1990s, 2003"
const yearsChip = (value) => (/^\d{4}$/.test(value) ? `Year ${value}` : value === 'none' ? 'Unknown date' : `Years ${yearsLabel(value)}`);

// years: [{ y, n, unsure }], the newest first; undated: how many have no date; pick(text or null)
function yearPicker(years, undated, value, pick) {
  const on = new Set(yearsOf(value));
  const rows = years.map((y) => ({ ...y, y: String(y.y) }));
  const listed = new Set(rows.map((r) => r.y));
  if (!rows.length && !undated && !on.size) return null;
  const decades = [...new Set(rows.map((r) => decadeOf(r.y)))];
  const box = h('div', { class: 'yearpick' + (on.size ? ' on' : '') + (YP.open ? ' open' : '') });
  const change = (id) => {
    YP.focus = id;
    // a picked year that isn't listed any more (nothing matches there) goes, unless it is part of a decade that is still ticked
    for (const y of [...on]) if (y !== 'none' && !listed.has(y) && !rows.some((r) => decadeOf(r.y) === decadeOf(y) && on.has(r.y))) on.delete(y);
    box.classList.toggle('on', on.size > 0);  // at once, before the answer is in
    said.textContent = on.size ? yearsLabel(yearsText(on)) : 'All years';
    pick(yearsText(on));
  };
  const line = (id, label, n, cls, state, set, title) => {
    const b = h('input', { type: 'checkbox', 'data-pick': id });
    b.checked = state === true;
    b.indeterminate = state === 'some';
    b.addEventListener('change', () => { set(b.checked); change(id); });
    return h('label', { class: cls, title }, b, h('span', {}, label), h('span', { class: 'n' }, n.toLocaleString()));
  };
  const list = h('div', { class: 'yp-rows' }, decades.map((d) => {
    const own = rows.filter((r) => decadeOf(r.y) === d);
    const many = own.filter((r) => on.has(r.y)).length;
    return [line(`${d}s`, `${d}s`, own.reduce((a, r) => a + r.n, 0), 'decade', many === own.length ? true : many ? 'some' : false,
      (tick) => { for (const y of wholeDecade(d)) if (tick) on.add(y); else on.delete(y); }),
    own.map((r) => line(r.y, r.y + (r.unsure && r.unsure === r.n ? ' ~' : ''), r.n, 'year', on.has(r.y), (tick) => {
      if (tick) on.add(r.y);
      else { on.delete(r.y); for (const y of wholeDecade(d)) if (!listed.has(y)) on.delete(y); }  // the decade isn't whole any more
    }, r.unsure ? `${r.unsure.toLocaleString()} of these have approximate dates` : null))];
  }), undated || on.has('none') ? line('none', 'Unknown date', undated || 0, 'decade', on.has('none'), (tick) => { if (tick) on.add('none'); else on.delete('none'); }) : null);
  list.addEventListener('scroll', () => { YP.top = list.scrollTop; });
  const open = h('div', { class: 'yp-list' },
    h('div', { class: 'yp-top' },
      h('button', { class: 'link', onclick: () => { for (const d of decades) for (const y of wholeDecade(d)) on.add(y); if (undated) on.add('none'); change(null); } }, 'Select all'),
      h('button', { class: 'link', disabled: !on.size, onclick: () => { on.clear(); change(null); } }, 'Clear')), list);
  const all = on.size && rows.every((r) => on.has(r.y)) && (!undated || on.has('none'));
  const said = h('span', {}, !on.size || all ? 'All years' : yearsLabel(value));
  const btn = h('button', { class: 'yp-btn', 'aria-expanded': String(YP.open), 'aria-label': 'Year', onclick: () => {
    YP.open = !YP.open;
    YP.focus = null;
    box.classList.toggle('open', YP.open);
    btn.setAttribute('aria-expanded', String(YP.open));
    if (YP.open) box.append(open); else open.remove();
  } }, said, icon('down'));
  box.append(btn);
  if (YP.open) {
    box.append(open);
    requestAnimationFrame(() => {
      list.scrollTop = YP.top;
      const at = YP.focus && list.querySelector(`[data-pick="${YP.focus}"]`);
      if (at && (document.activeElement === document.body || !document.activeElement)) at.focus({ preventScroll: true });
      YP.focus = null;
    });
  }
  return box;
}
