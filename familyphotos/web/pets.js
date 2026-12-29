/* pets.js: the Pets page (People › Pets). The dogs and cats found in the photos (pets.py), grouped by look and named like
 * faces. Loaded after app.js and people.js and uses their helpers. */
const PETS_UI = { left: new Map(), drafts: new Map(), shown: 0, poll: null, every: false };
const PET_FEW = [5, 10, 20, 50];
const PETS_KEEP = new Set();  // named since the app opened: listed, however few photos they're in
const petSrc = (p) => `/pet/${p.id}`;
const petWord = (n) => plural(n, 'picture');
const openPet = (p, list) => openFacePhoto(p.photo_id, null, (list || []).map((x) => ({ id: null, photo_id: x.photo_id })));
const refreshPets = (v) => keepScroll(() => renderPets(v));
const petsOpen = (v) => S.view === 'people' && S.sub === 'pets' && v.isConnected;

// Every change is saved in turn, and the page is drawn again after the last one
function savePets(v, say, path, body, done) {
  return saveInTurn(say, async () => {
    const r = await api(path, body, SAVE_WAIT);
    if (r.name) PETS_KEEP.add(r.name.toLowerCase());
    S.tagsCache = null;
    toast(done(r) + (r.new_auto ? ` The app then found ${plural(r.new_auto, 'more picture')}.` : ''));
    return r;
  }, { key: 'pets', run: () => petsOpen(v) && refreshPets(v) });
}
const petNamed = (r) => `Named ${petWord(r.named)} ${r.name}, now in ${plural(r.photos, 'photo')}.`;

function petTile(p, on, cls, list, tip) {
  const el = h('button', { class: 'face pet' + (on.has(p.id) ? ` ${cls}` : ''), 'aria-pressed': String(on.has(p.id)), title: `${faceDate(p)}\n${p.path}\n${tip} Double-click to open the photo.` },
    h('img', { src: petSrc(p), alt: `A ${p.species}`, loading: 'lazy' }),
    cls === 'picked' && p.source ? h('span', { class: `src src-${p.source}` }, p.source === 'user' ? icon('check') : p.source === 'auto' ? 'auto' : '?') : null);
  el.addEventListener('click', () => {
    if (on.has(p.id)) on.delete(p.id); else on.add(p.id);
    el.classList.toggle(cls, on.has(p.id));
    el.setAttribute('aria-pressed', String(on.has(p.id)));
    el.dispatchEvent(new CustomEvent('picked', { bubbles: true }));
  });
  el.addEventListener('dblclick', () => openPet(p, list));
  return el;
}

function petStatus(v, r) {
  const box = h('div', { class: 'panel pet-status' });
  const sm = r.summary, job = r.job;
  const going = !!job && ['starting', 'downloading', 'finding', 'grouping'].includes(job.state);
  clearTimeout(PETS_UI.poll);
  if (!r.support.ok) return put(box, h('div', { class: 'muted' }, r.support.reason));
  const start = (body, label, cls) => h('button', { class: cls, onclick: async (e) => {
    if (await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/pets/scan', body)))) refreshPets(v);
  } }, label);
  if (going) {
    const pct = job.total ? Math.round((job.done / job.total) * 100) : 0;
    put(box,
      h('div', {}, job.state === 'finding' ? `Finding pets: ${job.done.toLocaleString()} of ${plural(job.total, 'photo')}, ${petWord(job.found)} so far${job.paused ? ' · paused' : job.waiting ? ' · waiting for another task' : job.eta_seconds != null ? ' · ' + fmtEta(job.eta_seconds) : ''}`
        : job.state === 'downloading' ? job.message || 'Downloading the pet finder…' : job.state === 'grouping' ? 'Putting pets that look alike together…' : 'Starting…'),
      job.state === 'finding' ? h('div', { class: 'bar', style: { margin: '6px 0' } }, h('i', { style: { width: pct + '%' } })) : null,
      h('div', { class: 'row' },
        h('button', { onclick: async () => { await guard(() => api(`/api/jobs/pets/${job.paused ? 'resume' : 'pause'}`, {})); refreshPets(v); } }, job.paused ? 'Resume' : 'Pause'),
        h('button', { onclick: async () => { await guard(() => api('/api/pets/cancel', {})); setTimeout(() => petsOpen(v) && refreshPets(v), 600); } }, 'Stop')));
    const poll = async () => {
      if (!box.isConnected || !petsOpen(v)) return;
      const r2 = await api('/api/pets').catch(() => null);
      if (!box.isConnected || !petsOpen(v)) return;
      if (!r2) { PETS_UI.poll = setTimeout(poll, 3000); return; }
      if (r2.job && ['starting', 'downloading', 'finding', 'grouping'].includes(r2.job.state)) box.replaceWith(petStatus(v, r2));
      else refreshPets(v);
    };
    PETS_UI.poll = setTimeout(poll, 1500);
    return box;
  }
  return put(box,
    !sm.photos_checked ? h('div', {}, 'The app can look for the dogs and cats in your photos, so you can name them. ',
      infoTip('This happens on this computer. Your photos are never uploaded or changed. After the first time, new photos are checked by themselves.'))
      : h('div', {}, sm.pets ? `${petWord(sm.pets)} of dogs and cats: ${sm.named.toLocaleString()} named by you, ${sm.auto.toLocaleString()} recognized by the app` : `No dogs or cats found in ${plural(sm.photos_checked, 'photo')}.`),
    !r.support.models_ready && sm.photos_to_check ? h('div', { class: 'small muted' }, `The first time, it downloads a free pet finder (${r.support.download_mb} MB).`) : null,
    job && job.message ? h('div', { class: 'small ' + (job.state === 'error' ? 'bad' : 'muted') }, job.message, job.state === 'error' ? [' ', copyDetailsButton(job.error_id || null)] : null) : null,
    sm.photos_to_check ? h('div', { class: 'row', style: { marginTop: '8px' } }, start({}, sm.photos_checked ? `Check ${plural(sm.photos_to_check, 'more photo')}` : 'Look for pets', 'primary')) : null,
    sm.photos_checked && !sm.photos_to_check ? h('details', { class: 'small', style: { marginTop: '8px' } }, h('summary', {}, 'Start over'),
      h('p', { class: 'muted' }, 'The names you gave are kept.'), start({ redo_all: true }, 'Look again in every photo', '')) : null);
}

function petGroupCard(g, v) {
  const key = g.sample.map((p) => p.id).join();
  if (!PETS_UI.left.has(key)) PETS_UI.left.set(key, new Set());
  const left = PETS_UI.left.get(key);
  const all = async () => (await api(`/api/pets/pictures?group=${g.id}`)).pets.map((p) => p.id);
  const name = h('input', { type: 'text', list: 'petlist', placeholder: 'What\'s their name?', 'aria-label': 'Name for this pet', value: PETS_UI.drafts.get(key) || '' });
  name.addEventListener('input', () => PETS_UI.drafts.set(key, name.value));
  const send = async (say, path, body, done, before) => {
    if (!organizeOn()) return toast('Open your photo library first.');
    card.classList.add('saving');
    const ids = all();
    ids.catch(() => {});
    const r = await saveInTurn(say, async () => {
      const every = await ids;
      if (before) await before(every);
      const out = await api(path, { ...body, pet_ids: every.filter((i) => !left.has(i)) }, SAVE_WAIT);
      if (out.name) PETS_KEEP.add(out.name.toLowerCase());
      PETS_UI.left.delete(key); PETS_UI.drafts.delete(key); S.tagsCache = null;
      toast(done(out) + (out.new_auto ? ` The app then found ${plural(out.new_auto, 'more picture')}.` : ''));
      return out;
    }, { key: 'pets', run: () => petsOpen(v) && refreshPets(v) });
    if (!r) card.classList.remove('saving');
  };
  const save = () => {
    const who = name.value.trim();
    if (!who) { toast('Type a name first.'); name.focus(); return; }
    if (left.size >= g.pictures) return toast('You left out every picture, so there is nothing to name.');
    send(`Naming ${petWord(g.pictures - left.size)} ${who}`, '/api/pets/name', { name: who }, petNamed,
      (every) => { const out = every.filter((i) => left.has(i)); return out.length ? api('/api/pets/not', { pet_ids: out, name: who }, SAVE_WAIT) : null; });
  };
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); save(); } });
  const years = [g.first, g.last].map((d) => (d || '').slice(0, 4)).filter(Boolean);
  const card = h('div', { class: 'panel facegroup petgroup' },
    h('div', { class: 'row' }, h('b', {}, `${petWord(g.pictures)} of a ${g.species}`), h('span', { class: 'muted small' }, [...new Set(years)].join('–'))),
    h('div', { class: 'faces' }, g.sample.map((p) => petTile(p, left, 'off', g.sample, 'Not the same pet? Click it.'))),
    g.pictures > g.sample.length ? h('div', { class: 'small muted' }, `+ ${(g.pictures - g.sample.length).toLocaleString()} more`) : null,
    g.guess ? h('div', { class: 'small muted' }, `Might be ${g.guess}. `, h('button', { class: 'link', onclick: () => { name.value = g.guess; PETS_UI.drafts.set(key, g.guess); name.focus(); } }, 'Use that name')) : null,
    h('div', { class: 'row', style: { marginTop: '6px' } }, name, h('button', { class: 'primary', onclick: save }, 'Name'),
      h('button', { onclick: () => petSorter(v, `${petWord(g.pictures)} that look alike`, 'Select the ones that are the same pet, then type the name.', `group=${g.id}`) }, 'See all…'),
      h('button', { class: 'link', title: 'For something that isn\'t a pet, or somebody else\'s. The photos stay as they are.', onclick: () => send(`Leaving out ${petWord(g.pictures)}`, '/api/pets/ignore', {}, (r) => `Left out ${petWord(r.changed)}. The photos stay as they are.`) }, 'Not our pet')));
  return card;
}

// All the pictures of one group, of one pet, or without a name: pick some, then say who they are
function petSorter(v, title, help, query, pet) {
  const picked = new Set();
  let list = [], total = 0;
  const grid = h('div', { class: 'faces sorter-grid pet-grid' });
  const count = h('span', { class: 'small muted', 'aria-live': 'polite' });
  const name = h('input', { type: 'text', list: 'petlist', placeholder: pet ? 'Move them to… (any name)' : 'What\'s their name?', 'aria-label': 'Name for the selected pictures' });
  const buttons = [];
  const more = h('button', { onclick: () => load(true) }, 'Show more');
  const say = () => {
    count.textContent = `${petWord(total)}${picked.size ? ` · ${picked.size.toLocaleString()} selected` : ''}`;
    buttons.forEach((b) => { b.disabled = !picked.size; });
  };
  const draw = () => { put(grid, list.length ? list.map((p) => petTile(p, picked, 'picked', list, 'Click to select.')) : h('div', { class: 'muted small' }, 'No pictures here now.')); more.hidden = list.length >= total; say(); };
  const load = async (add) => {
    const r = await guard(() => api(`/api/pets/pictures?${query}&offset=${add ? list.length : 0}`));
    if (!r) return;
    const had = new Set(add ? list.map((p) => p.id) : []);
    list = add ? list.concat(r.pets.filter((p) => !had.has(p.id))) : r.pets;
    total = r.total;
    draw();
  };
  grid.addEventListener('picked', say);
  const act = (label, cls, path, body, doing, done) => {
    const b = h('button', { class: cls, disabled: true, onclick: async () => {
      const extra = body();
      if (!extra) return;
      const ids = [...picked];
      picked.clear();
      list = list.filter((p) => !ids.includes(p.id));
      total -= ids.length;
      draw();
      await savePets(v, `${doing} ${petWord(ids.length)}`, path, { pet_ids: ids, ...extra }, done);
      if (grid.isConnected) load();
    } }, label);
    buttons.push(b);
    return b;
  };
  const typed = () => { const n = name.value.trim(); if (!n) { toast('Type a name first.'); name.focus(); return null; } return { name: n }; };
  const nameBtn = act(pet ? 'Move selected' : 'Name selected', 'primary', '/api/pets/name', typed, 'Naming', petNamed);
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !nameBtn.disabled) { e.preventDefault(); nameBtn.click(); } });
  const body = h('div', { class: 'pet-sorter' }, h('p', { class: 'small muted' }, help),
    h('div', { class: 'row' }, h('button', { onclick: () => { list.forEach((p) => picked.add(p.id)); draw(); } }, 'Select all'), h('button', { onclick: () => { picked.clear(); draw(); } }, 'Unselect all'), count),
    grid, more,
    h('div', { class: 'row pet-actions' },
      pet ? act(`Yes, ${pet}`, '', '/api/pets/confirm', () => ({}), 'Saving', (r) => `${petWord(r.changed)} saved as ${pet}.`) : null,
      pet ? act(`Not ${pet}`, '', '/api/pets/not', () => ({ name: pet }), 'Taking the name off', (r) => `The name ${pet} came off ${petWord(r.changed)}.`) : null,
      name, nameBtn,
      act('Not our pet', 'link', '/api/pets/ignore', () => ({}), 'Leaving out', (r) => `Left out ${petWord(r.changed)}. The photos stay as they are.`)));
  modal(title, body, (close) => [h('button', { onclick: close }, 'Close')], 'wide');
  load();
}

function petRow(p, v) {
  const org = organizeOn();
  const name = h('input', { type: 'text', value: p.name, disabled: !org, 'aria-label': `Name of ${p.name}` });
  name.addEventListener('keydown', (e) => { if (e.key === 'Enter') name.blur(); });
  name.addEventListener('change', async () => {
    const to = name.value.trim();
    if (!to || to === p.name) { name.value = p.name; return; }
    if (PETS_UI.names.some((n) => n !== p.name && n.toLowerCase() === to.toLowerCase()) && !confirm(`There already is a pet called ${to}. Make ${p.name} and ${to} one pet?`)) { name.value = p.name; return; }
    await savePets(v, `Renaming ${p.name}`, '/api/pets/rename', { name: p.name, rename_to: to }, (r) => `Saved. ${p.name} is now ${r.name}.`);
  });
  return h('tr', { 'data-pet': p.name },
    h('td', { class: 'avatar' }, h('img', { src: `/pet/${p.pet_id}`, alt: '' })),
    h('td', {}, name),
    h('td', {}, h('button', { class: 'link', onclick: () => { resetFilterOnly(); S.q = ''; S.f.person = p.name; S.view = 'photos'; S.sub = null; window.scrollTo(0, 0); showLibrary(); } }, plural(p.photos, 'photo'))),
    h('td', {}, h('button', { class: p.suggested ? '' : 'link', onclick: () => petSorter(v, `${p.name}'s pictures`, `The ones the app is least sure of come first. Select the right ones and press "Yes, ${p.name}", or the wrong ones and press "Not ${p.name}".`, `name=${encodeURIComponent(p.name)}`, p.name) },
      p.suggested ? `Check ${plural(p.suggested, 'guess', 'guesses')}` : petWord(p.pictures))),
    h('td', { class: 'row-actions' }, org ? h('button', { class: 'link bad', onclick: () => {
      if (confirm(`Take the name ${p.name} off ${plural(p.photos, 'photo')}? The photos stay, and you can name the pictures again.`)) savePets(v, `Deleting the name ${p.name}`, '/api/pets/delete', { name: p.name }, () => `The name ${p.name} is gone. The photos stay.`);
    } }, 'Delete') : null));
}

// Which pets to list, like "Who to list" on the People page. Pets in only a few photos (often somebody else's) are left out of a long
// list, with a name or without. Always listed: one with guesses to check, or just named.
function petsToList(v, r, few) {
  const choose = h('select', { 'aria-label': 'Which pets to list' },
    h('option', { value: 'auto' }, r.automatic ? `Automatic (${r.automatic} or more photos)` : 'Automatic (every pet)'),
    PET_FEW.map((n) => h('option', { value: n }, `${n} or more photos`)), h('option', { value: 0 }, 'Every pet'));
  choose.value = String(PREF.get('petsMin', 'auto'));
  choose.addEventListener('change', () => {
    PREF.set('petsMin', choose.value === 'auto' ? 'auto' : +choose.value);
    PETS_UI.every = false;
    PETS_UI.shown = 0;
    refreshPets(v);
  });
  const hidden = r.summary.groups - r.total;
  const left = [few.length ? plural(few.length, 'pet') : '', hidden ? plural(hidden, 'group') : ''].filter(Boolean).join(' and ');
  return h('div', { class: 'row small pets-few', style: { margin: '10px 0' } }, h('label', {}, 'Which pets to list ', choose),
    infoTip('Nothing is deleted, and search still finds every pet. A pet with guesses to check is always listed.'),
    left && !PETS_UI.every ? h('span', { class: 'muted' }, `${left} not listed`) : null,
    left || PETS_UI.every ? h('button', { onclick: () => { PETS_UI.every = !PETS_UI.every; PETS_UI.shown = 0; refreshPets(v); } }, PETS_UI.every ? 'Show fewer' : 'Show every pet') : null);
}

async function renderPets(v) {
  const which = `few=${PREF.get('petsMin', 'auto')}${PETS_UI.every ? '&every=1' : ''}`;
  const r = await guard(() => api(`/api/pets?${which}`));
  if (!r || !petsOpen(v)) return;
  while (r.groups.length < Math.min(PETS_UI.shown, r.total)) {  // as many as were shown before the page was drawn again
    const g2 = await api(`/api/pets?${which}&offset=${r.groups.length}`).catch(() => null);
    if (!g2 || !g2.groups.length) break;
    r.groups.push(...g2.groups);
  }
  if (!petsOpen(v)) return;
  PETS_UI.names = r.pets.map((p) => p.name);
  PETS_UI.shown = r.groups.length;
  const few = r.pets.filter((p) => p.photos < r.least && !p.suggested && !PETS_KEEP.has(p.name.toLowerCase()));
  const listed = PETS_UI.every ? r.pets : r.pets.filter((p) => !few.includes(p));
  const box = h('div', { class: 'facegroups' }, r.groups.map((g) => petGroupCard(g, v)));
  const more = r.total > r.groups.length ? h('button', { onclick: () => { PETS_UI.shown += 40; refreshPets(v); } }, 'Show more groups') : null;
  put(v, h('main', { class: 'content pets-page' }, PETS_UI.tabs,
    h('datalist', { id: 'petlist' }, PETS_UI.names.map((n) => h('option', { value: n }))),
    h('h2', {}, 'Pets'),
    petStatus(v, r),
    r.pets.length || r.summary.groups ? petsToList(v, r, few) : null,
    listed.length ? [h('h2', {}, 'Your pets'), h('div', { class: 'panel people-list' }, h('table', { class: 'list' },
      h('tr', {}, ['', 'Name', 'Photos', 'Pictures', ''].map((x) => h('th', {}, x))), listed.map((p) => petRow(p, v))))] : null,
    r.total ? [h('h2', {}, `Name these pets (${plural(r.total, 'group')}) `,
      infoTip('Look-alike pets can be mixed up. One pet can have several groups. Give them all the same name.')),
    h('p', { class: 'muted small' }, 'Click a picture of a different pet to leave it out, then name the rest.'), box, more] : null,
    r.summary.loose ? h('div', { class: 'panel row', style: { marginTop: '12px' } }, h('span', {}, `${petWord(r.summary.loose)} without a group`),
      h('button', { onclick: () => petSorter(v, 'Pictures without a group', 'These look like no other pet the app found. Select some and type a name.', '') }, 'Go through them…')) : null));
}
// ---------------------------------------------------------------- pets in the photo viewer
// Below the faces, each pet the app found in the photo: who it is, or a box to name it, and "Not our pet" for a wrong one.
const petDrafts = new Map();  // names typed on a pet that couldn't be saved
function viewerPets(it, d, info, media, typing = null) {
  const list = d.pets || [];
  if (!list.length) return;
  const org = organizeOn();
  const outline = photoOutline(media, d);
  const typingNow = () => { const a = document.activeElement; return !!a && a.matches('.vface input') && !a.disabled && !!a.value.trim(); };
  const redraw = { key: `viewer:${it.id}`, run: () => { S.tagsCache = null; return $('.viewer') && !typingNow() && (vItems()[viewerIdx] || {}).id === it.id ? renderViewer() : null; } };
  const save = (say, path, body, done) => saveInTurn(say, async () => {
    const r = await api(path, body, SAVE_WAIT);
    toast(done(r) + (r.new_auto ? ` The app then found ${plural(r.new_auto, 'more picture')}.` : ''));
    return r;
  }, redraw);
  const row = (p, asked) => {
    const guess = p.name && p.source === 'suggested', named = p.name && !guess;
    const input = h('input', { type: 'text', list: 'viewer-petlist', placeholder: p.name ? 'Who is it then?' : 'What\'s their name?', 'aria-label': 'Name for this pet', disabled: !org, value: petDrafts.get(p.id) || '' });
    const name = async () => {
      const n = input.value.trim();
      if (!n || input.disabled) return;
      petDrafts.delete(p.id);
      input.disabled = true;  // Enter and leaving the box both save: only once
      await saveInTurn(`Naming a pet ${n}`, async () => {
        try {
          const r = await api('/api/pets/name', { pet_ids: [p.id], name: n }, SAVE_WAIT);
          toast(petNamed(r) + (r.new_auto ? ` The app then found ${plural(r.new_auto, 'more picture')}.` : ''));
        } catch (e) { input.disabled = false; petDrafts.set(p.id, n); throw e; }
      }, redraw);
    };
    input.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); name(); } });
    input.addEventListener('change', name);
    const asks = !p.name || asked || petDrafts.has(p.id);
    const act = (label, cls, tip, say, path, body, done) => h('button', { class: cls, title: tip, onclick: (e) => spinning(e.currentTarget, () => save(say, path, { pet_ids: [p.id], ...body }, done)) }, label);
    const notOurs = () => act('Not our pet', 'link', 'For something that isn\'t a pet, or somebody else\'s. It leaves the Pets page, and the photo stays as it is.', 'Leaving out a pet', '/api/pets/ignore', {}, () => 'Left out. The photo stays as it is.');
    const el = h('div', { class: 'vface vpet', 'data-face': `pet${p.id}` },
      h('img', { src: petSrc(p), alt: `A ${p.species}` }),
      h('div', { class: 'vface-who' },
        h('div', {}, guess ? ['Is this ', h('b', {}, p.name), '?'] : named ? h('b', { title: p.source === 'user' ? 'Named by you' : 'Recognized by the app' }, p.name) : h('span', { class: 'muted' }, `A ${p.species} without a name`),
          org && !p.name ? [' ', notOurs()] : null,
          p.source === 'user' ? h('span', { class: 'small muted' }, ' · named by you') : null),
        org && p.name ? h('div', { class: 'row vface-acts' },
          guess ? act('Yes', '', `Yes, this is ${p.name}`, `Confirming ${p.name}`, '/api/pets/confirm', {}, () => `Saved as ${p.name}.`) : null,
          act(guess ? 'No' : `Not ${p.name}`, guess ? '' : 'link', `This isn't ${p.name}: take the name off this photo`, `Taking ${p.name} off a pet`, '/api/pets/not', { name: p.name }, () => (guess ? `Noted: that isn't ${p.name}.` : `Took ${p.name} off this photo.`)),
          asks ? null : h('button', { class: 'link', title: 'Type who this is instead', onclick: () => { const next = row(p, true); el.replaceWith(next); next.querySelector('input').focus(); } }, 'Another pet…')) : null,
        org && asks ? h('div', { class: 'row' }, input) : null));
    el.addEventListener('mouseenter', () => outline(p, true));
    el.addEventListener('mouseleave', () => outline(p, false));
    return el;
  };
  const sec = h('div', { class: 'viewer-faces viewer-pets' }, h('div', { class: 'small muted' }, `Pets (${list.length})`),
    h('datalist', { id: 'viewer-petlist' }, (d.pet_names || []).map((n) => h('option', { value: n }))),
    list.map((p) => row(p, !!typing && typing.face === `pet${p.id}`)));
  const stories = info.querySelector('.vstories');
  if (stories) info.insertBefore(sec, stories); else add(info, sec);
}
window.viewPets = (v, tabs) => { PETS_UI.tabs = tabs; return renderPets(v); };
