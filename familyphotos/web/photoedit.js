'use strict';
// Editing one photo's tags, place, event and stories. Shared by the full viewer (app.js renderViewer) and
// the quick look the Review page opens (quickLook with opts.edit): the same chips and dialogs in both.

const TAG_SOURCE = { claude: 'Suggested by AI', file: 'From the file', user: 'Added by family', pet: 'Pet found by the app' };
function tagSourceText(t) {
  const who = t.source === 'face' ? (t.confidence < 1 ? 'Recognized by the app' : 'Named by family') : (TAG_SOURCE[t.source] || t.source);
  return `${who}${t.confidence < 1 ? `, ${Math.round(t.confidence * 100)}% sure` : ''}${t.status === 'review' ? ' (needs a check)' : ''}`;
}

// One tag on one photo: click the name to rename it (or move it to another kind), ✓ keeps an unsure one,
// × takes it off. after() redraws whatever shows the photo.
function photoTagChip(it, t, after, canEdit) {
  const editable = canEdit && t.status !== 'rejected';
  const chip = h('span', {
    class: `tag ${t.status}${editable ? ' tag-edit' : ''}`,
    title: tagSourceText(t) + (editable ? ' · Click to rename' : ''),
    role: editable ? 'button' : null, tabindex: editable ? 0 : null,
    onclick: (e) => { if (editable && !e.target.closest('button')) editTagDialog(it, t, after); },
    onkeydown: (e) => { if (editable && e.key === 'Enter' && e.target === chip) { e.preventDefault(); editTagDialog(it, t, after); } },
  },
  t.name.split('/').join(' › '), t.status === 'review' ? ' ?' : '',
  t.status === 'review' && canEdit ? h('button', { class: 'link tag-keep', 'aria-label': 'Keep tag', title: 'The AI wasn\'t sure. Keep it?', onclick: async () => {
    const r = await guard(() => api('/api/review', { decisions: [{ photo_id: it.id, tag_id: t.id, accept: true }] }));
    if (r) { setReviewCount(r.remaining); after(); }
  } }, icon('check')) : null,
  editable ? h('button', { class: 'link tag-x', 'aria-label': 'Remove tag', title: 'Take it off this photo', onclick: async () => {
    // gone at once; the catalog catches up in the background and the tag comes back only if that fails
    chip.classList.add('removing');
    const ok = await apiQuiet('/api/tags', { ids: [it.id], remove: [t.id] });
    if (!ok) { chip.classList.remove('removing'); return; }
    chip.remove();
    toast(`Removed ${t.name.split('/').pop()}.`);
    if (t.status === 'review' && S.lib) setReviewCount(S.lib.stats.review - 1);
    S.tagsCache = null;
  } }, '×') : null);
  return chip;
}

// A name box that offers the tags already in the library (any kind); picking one also picks its kind.
function tagNameInput(grp, value) {
  let tags = S.tagsCache || [];  // the box shows at once; the tags to pick from arrive a moment later if need be
  const id = 'tl' + Math.random().toString(36).slice(2, 8);
  const dl = h('datalist', { id });
  const fill = () => put(dl, ...tags.map((t) => h('option', { value: t.name, label: groupName(t.grp) })));
  fill();
  if (!S.tagsCache) tagOptions().then((t) => { tags = t; fill(); }).catch(() => null);
  const name = h('input', { type: 'text', list: id, value: value || '', autocomplete: 'off',
    placeholder: 'Such as Grandma Jo, baseball, Christmas, USA/Maine/Bar Harbor' });
  let picked = false;
  grp.addEventListener('change', () => { picked = true; });
  name.addEventListener('input', () => {
    if (picked) return;  // the family chose the kind by hand: keep it
    const hit = tags.find((t) => t.name.toLowerCase() === name.value.trim().toLowerCase());
    if (hit) { grp.value = hit.grp; grp.dispatchEvent(new Event('kind')); }
  });
  const resolve = () => {  // the existing spelling when only the capitals differ
    const typed = name.value.trim();
    const same = tags.find((t) => t.grp === grp.value && t.name.toLowerCase() === typed.toLowerCase());
    return same ? same.name : typed;
  };
  return { name, dl, resolve };
}

// Rename a tag on this photo only: done as take-off-the-old + add-the-new, so the new one is the family's own.
async function editTagDialog(it, t, after) {
  const grp = groupSelect(t.grp);
  const box = tagNameInput(grp, t.name);
  modal(`Change “${t.name.split('/').pop()}” on this photo`,
    h('div', {}, h('label', {}, 'Kind of tag'), grp, kindHint(grp), h('label', {}, 'Tag'), box.name, box.dl,
      h('p', { class: 'small muted' }, 'Only this photo changes. The AI won\'t change it back.')),
    (close) => [
      h('button', { class: 'danger', onclick: async () => {
        if (await guard(() => api('/api/tags', { ids: [it.id], remove: [t.id] }))) {
          close(); S.tagsCache = null; toast(`Removed ${t.name.split('/').pop()}.`);
          if (t.status === 'review' && S.lib) setReviewCount(S.lib.stats.review - 1);
          after();
        }
      } }, 'Remove from this photo'),
      h('span', { class: 'spacer' }),
      h('button', { onclick: close }, 'Cancel'),
      h('button', { class: 'primary', onclick: async (e) => {
        const nm = box.resolve();
        if (!nm) return toast('Type a tag.');
        if (nm === t.name && grp.value === t.grp && t.source === 'user') { close(); return; }
        const r = await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/tags', { ids: [it.id], add: [{ group: grp.value, name: nm }], remove: [t.id] })));
        if (r) {
          close(); S.tagsCache = null;
          if (t.status === 'review' && S.lib) setReviewCount(Math.max(0, S.lib.stats.review - 1));
          toast(r.split_into && r.split_into.length ? `Changed to ${r.split_into.join(', ')}.` : `Changed to ${nm.split('/').pop()}.`);
          after();
        }
      } }, 'Save')]);
  box.name.focus(); box.name.select();
}

const eventLabel = (e) => e.name || (e.folder || '(top of drive)').split('/').pop();
const eventWhen = (e) => (e.start_at ? fmtDate(e.start_at) : 'Unknown date')
  + (e.end_at && e.start_at && e.end_at.slice(0, 10) !== e.start_at.slice(0, 10) ? ' – ' + fmtDate(e.end_at) : '');

// Change event…: rename this photo's event, move the photo(s) to another event (nearest dates first,
// with a search) or start a new one. Moving marks the destination as the family's, so the AI leaves it.
async function changeEventDialog(ids, d, after) {
  const cur = d.event || null;
  const taken = d.taken_at ? Date.parse(d.taken_at) : NaN;
  const r = await guard(() => api('/api/events'));
  if (!r) return;
  const far = (e) => (Number.isNaN(taken) || !e.start_at ? Infinity : Math.abs(Date.parse(e.start_at) - taken));
  const all = r.events.filter((e) => !cur || e.id !== cur.id).sort((a, b) => far(a) - far(b));
  const search = h('input', { type: 'search', placeholder: 'Search events by name, place, folder or year', 'aria-label': 'Search events' });
  const listBox = h('div', { class: 'pe-events' });
  const what = ids.length === 1 ? 'this photo' : `these ${ids.length} photos`;
  let closeIt = null;
  const move = async (body, label) => {
    const x = await guard(() => api('/api/events/move', Object.assign({ ids }, body)));
    if (!x) return;
    if (closeIt) closeIt();
    S.tagsCache = null;
    toast(`Moved ${plural(x.moved, 'photo')} to ${label}.`);
    after();
  };
  const fill = () => {
    const q = search.value.trim().toLowerCase();
    const hits = all.filter((e) => !q || [e.name, e.place, e.folder, (e.start_at || '').slice(0, 4)].some((s) => s && s.toLowerCase().includes(q))).slice(0, 40);
    put(listBox, hits.length ? hits.map((e) => h('button', { class: 'pe-event', onclick: () => move({ event_id: e.id }, `“${eventLabel(e)}”`) },
      h('b', {}, eventLabel(e)),
      h('span', { class: 'small muted' }, ` ${eventWhen(e)} · ${plural(e.photo_count, 'item')}${e.place ? ' · ' + e.place.split('/').pop() : ''}`)))
      : h('div', { class: 'small muted' }, 'No events match.'));
  };
  search.addEventListener('input', debounce(fill, 120));
  fill();
  const rnName = h('input', { type: 'text', value: cur ? cur.name || '' : '', placeholder: 'Event name, such as 2005 Lake Tahoe Trip', 'aria-label': 'Event name' });
  const rnPlace = h('input', { type: 'text', value: cur ? cur.place || '' : '', placeholder: 'Place, such as USA/California/Lake Tahoe', 'aria-label': 'Event place' });
  const nwName = h('input', { type: 'text', placeholder: 'New event name', 'aria-label': 'New event name' });
  const nwPlace = h('input', { type: 'text', placeholder: 'Place (optional)', 'aria-label': 'New event place' });
  const rnBtn = h('button', { onclick: async () => {
    if (await busy(rnBtn, 'Saving…', () => guard(() => api('/api/events', { id: cur.id, name: rnName.value, place: rnPlace.value })))) {
      if (closeIt) closeIt();
      S.tagsCache = null; toast('Saved.'); after();
    }
  } }, 'Save name');
  const nwBtn = h('button', { onclick: () => {
    if (!nwName.value.trim() && !nwPlace.value.trim()) return toast('Give the new event a name or a place.');
    busy(nwBtn, 'Moving…', () => move({ new: { name: nwName.value, place: nwPlace.value } }, `“${nwName.value.trim() || nwPlace.value.trim()}”`));
  } }, 'Move to a new event');
  enterPresses(rnBtn, rnName, rnPlace); enterPresses(nwBtn, nwName, nwPlace);
  modal(`Event for ${what}`, h('div', { class: 'pe-evdialog' },
    cur ? h('section', {},
      h('h4', {}, `Now in: ${eventLabel(cur)}`), h('div', { class: 'small muted' }, `${eventWhen(cur)} · ${plural(cur.photo_count || 0, 'item')}`),
      h('label', {}, 'Rename this event (all its photos)'), rnName, rnPlace,
      h('div', { class: 'row' }, rnBtn)) : h('p', { class: 'small muted' }, `${what[0].toUpperCase() + what.slice(1)} isn't in an event yet.`),
    h('section', {}, h('h4', {}, `Move ${what} to another event`), search, listBox),
    h('section', {}, h('h4', {}, 'Or start a new event'), nwName, nwPlace,
      h('div', { class: 'row' }, nwBtn))),
  (close) => { closeIt = close; return [h('button', { onclick: close }, 'Close')]; });
  (cur ? rnName : search).focus();
}

// The details beside the picture in quick look: tags (rename, remove, add), place, event, stories.
// Returns an element; after() reloads the photo and draws it again.
function photoEditPanel(it, d, after) {
  const canEdit = organizeOn() && !d.archived;
  const byGroup = {};
  for (const t of d.tags) if (t.status !== 'rejected') (byGroup[t.grp] = byGroup[t.grp] || []).push(t);
  const addRow = h('div', { class: 'pe-add' });
  const openAdd = openOnce(async () => {
    const grp = groupSelect('People');
    grp.setAttribute('aria-label', 'Kind of tag');
    const box = tagNameInput(grp, '');
    box.name.setAttribute('aria-label', 'New tag');
    const save = async () => {
      const nm = box.resolve();
      if (!nm) return toast('Type a tag.');
      const r = await guard(() => api('/api/tags', { ids: [it.id], add: [{ group: grp.value, name: nm }] }));
      if (r) { S.tagsCache = null; toast(r.split_into && r.split_into.length ? `Added ${r.split_into.join(', ')} as separate names.` : `Added ${nm.split('/').pop()}.`); after(); }
    };
    box.name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save(); } if (e.key === 'Escape') { e.stopPropagation(); put(addRow, addBtn); } });
    put(addRow, grp, box.name, box.dl, h('button', { class: 'primary', onclick: save }, 'Add'), h('button', { class: 'link', onclick: () => put(addRow, addBtn) }, 'Cancel'));
    box.name.focus();
  });
  const addBtn = h('button', { onclick: openAdd }, '+ Add tag');
  put(addRow, addBtn);
  const ev = d.event;
  return h('div', { class: 'pe-panel' },
    h('div', { class: 'pe-head' },
      h('b', {}, d.date_said ? d.date_said.when : fmtDate(d.taken_at, true)),
      d.other_dates && d.other_dates.length ? h('div', { class: 'small muted' }, 'Also from ', d.other_dates.join(' · ')) : null,
      earlyLine(d),
      canEdit ? h('button', { class: 'link', onclick: () => fixDateDialog([it.id], after) }, 'Wrong date?') : null,
      h('div', { class: 'small muted pe-file', title: d.path }, d.filename)),
    h('div', { class: 'pe-sec' },
      h('div', { class: 'small muted' }, 'Event'),
      h('div', {}, ev ? [h('span', {}, eventLabel(ev)), ev.place ? h('span', { class: 'muted' }, ` · ${ev.place.split('/').join(' › ')}`) : null,
        ev.status === 'confirmed' ? null : h('span', { class: 'small muted' }, ev.status === 'untagged' ? ' (not named yet)' : ' (named by AI)')]
        : h('span', { class: 'muted' }, 'Not in an event')),
      canEdit ? h('button', { class: 'link', onclick: () => changeEventDialog([it.id], d, after) }, ev ? 'Change event…' : 'Add to an event…') : null),
    h('div', { class: 'pe-sec' },
      h('div', { class: 'small muted' }, 'Tags', canEdit && d.tags.length ? h('span', {}, ' · click one to rename it') : null),
      GROUPS.filter((g) => byGroup[g]).map((g) => h('div', { class: 'pe-grp' }, h('span', { class: 'small muted pe-glabel', title: GROUP_HINTS[g] }, groupName(g)), byGroup[g].map((t) => photoTagChip(it, t, after, canEdit)))),
      Object.keys(byGroup).length ? null : h('div', { class: 'small muted' }, 'No tags yet.'),
      canEdit ? addRow : null,
      canEdit ? h('div', { class: 'row pe-btns' },
        h('button', { title: 'Name the place in this photo. If you use AI tags, the AI looks for it in other photos too.', onclick: () => thisIsDialog([it.id], after) }, 'Set place…')) : null),
    h('div', { class: 'pe-sec' },
      h('div', { class: 'small muted' }, 'Stories'),
      d.stories.map((s) => h('div', { class: 'pe-story' },
        h('div', { class: 'small muted' }, storyAbout(s, d), s.author ? ` · ${s.author}` : ''),
        s.title ? h('b', {}, s.title) : null,
        h('div', { class: 'pe-story-body' }, s.body),
        canEdit ? h('button', { class: 'link', onclick: () => storyDialog(d, after, s) }, 'Edit') : null)),
      canEdit ? h('button', { onclick: () => storyDialog(d, after) }, d.stories.length ? 'Add another story' : 'Add a story') : null));
}

// Quick look's side panel: loads the photo and draws photoEditPanel; redraws after every change.
async function quickLookPanel(panel, it, still) {
  put(panel, h('div', { class: 'small muted' }, 'Loading…'));
  const d = await api(`/api/photo/${it.id}`).catch(() => null);
  if (!still()) return;
  if (!d) { put(panel, h('div', { class: 'small muted' }, 'Couldn\'t load this photo\'s details.')); return; }
  put(panel, photoEditPanel(it, d, () => { if (still()) quickLookPanel(panel, it, still); }));
}

// these load something before they show: pressing again meanwhile doesn't open a second one
changeEventDialog = openOnce(changeEventDialog);
