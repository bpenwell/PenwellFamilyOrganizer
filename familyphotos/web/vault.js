'use strict';
/* Hidden photos: a passcode-locked vault on the drive (vault.py). Hiding takes a photo out of the library and
   out of every copy of the drive made afterwards; only the passcode or the recovery code opens it again. */

const VAULT = { status: null, picked: new Set(), last: null, sort: 'newest', f: noVaultFilter() };
// what the page is narrowed down to: words, kind of file, year ('none': no date), tag ("group/name")
function noVaultFilter() { return { q: '', kind: '', year: '', tag: '' }; }

async function vaultStatus() {
  VAULT.status = await apiRaw('/api/vault').catch(() => null);
  VAULT.asked = Date.now();
  return VAULT.status;
}
window.vaultCardStatus = () => {
  const st = VAULT.status;
  // no answer (the drive was unplugged): the card stays empty; asking again at once would never end
  if (!st) { if (Date.now() - (VAULT.asked || 0) > 5000) vaultStatus().then(() => { const el = document.querySelector('[data-place="vault"] .tool-status'); if (el) put(el, statusLines(window.vaultCardStatus())); }); return ''; }
  if (!st.set_up) return 'Not set up';
  return st.unlocked ? `${plural(st.count || 0, 'photo')} hidden · unlocked` : 'Locked';
};

// call fn once a dialog is gone (closed by a button, Esc or a click beside it)
function onGone(el, fn) {
  const bg = el.closest('.modal-bg');
  if (!bg) return;
  new MutationObserver((_, obs) => { if (!bg.isConnected) { obs.disconnect(); fn(); } }).observe(document.body, { childList: true });
}

function passField(placeholder, auto) {
  return h('input', { type: 'password', placeholder, autocomplete: auto || 'off', spellcheck: 'false' });
}

// Make sure the vault is set up and unlocked. Resolves true when it is.
async function vaultReady() {
  const st = await guard(() => api('/api/vault'));
  if (!st) return false;
  VAULT.status = st;
  if (st.cant) { toast(st.cant); return false; }
  if (!st.set_up) return vaultSetupDialog();
  if (!st.unlocked) return vaultUnlockDialog();
  return true;
}

function vaultSetupDialog() {
  return new Promise((resolve) => {
    const min = (VAULT.status && VAULT.status.min_passcode) || 8;
    const a = passField(`At least ${min} characters`, 'new-password');
    const b = passField('The same again', 'new-password');
    const err = h('div', { class: 'small warn', role: 'alert' });
    let done = false;
    const close = modal('Set a passcode for hidden photos', h('div', { class: 'vault-form' },
      h('p', {}, 'Only someone with the passcode can open your hidden photos. They stay locked on this drive.'),
      h('p', { class: 'small muted' }, 'A few words you\'ll remember are safer than a short code.'),
      h('label', {}, 'Passcode'), a, h('label', {}, 'Passcode again'), b, err),
    (close) => [h('button', { onclick: () => { close(); } }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      put(err);
      if (a.value.trim().length < min) { put(err, `Use at least ${min} characters.`); return; }
      if (a.value !== b.value) { put(err, 'The two don\'t match.'); return; }
      const r = await busy(e.currentTarget, 'Setting up…', () => apiRaw('/api/vault/setup', { passcode: a.value }).catch((x) => { put(err, x.message); return null; }));
      if (!r) return;
      done = true;
      VAULT.status = r;
      close();
      resolve(await vaultShowRecovery(r.recovery_code, true));
    } }, 'Set passcode')]);
    onGone(err, () => { if (!done) resolve(false); });  // closed without a passcode
    void close;
  });
}

function vaultShowRecovery(code, first) {
  return new Promise((resolve) => {
    const ok = h('input', { type: 'checkbox' });
    const go = h('button', { class: 'primary', disabled: true }, first ? 'Continue' : 'Done');
    ok.addEventListener('change', () => { go.disabled = !ok.checked; });
    const close = modal('Write down your recovery code', h('div', { class: 'vault-form' },
      h('p', {}, 'This code opens your hidden photos if you forget the passcode. You only see it once.'),
      h('div', { class: 'recovery-code', tabindex: 0 }, code),
      h('div', { class: 'row' }, h('button', { onclick: async (e) => {
        try { await navigator.clipboard.writeText(code); e.currentTarget.textContent = 'Copied'; } catch (x) { toast('Select the code and press Ctrl+C.'); }
      } }, 'Copy')),
      h('p', { class: 'small warn' }, 'Keep it away from this drive, such as on a note in your wallet. If you lose both, nobody can open your hidden photos, not even us.'),
      h('label', { class: 'check' }, ok, ' I\'ve written it down somewhere safe')),
    () => [go], 'sticky');
    go.addEventListener('click', close);
    onGone(go, () => resolve(true));  // the vault is set up either way
  });
}

function vaultUnlockDialog() {
  return new Promise((resolve) => {
    let useCode = false, done = false;
    const pass = passField('Passcode', 'current-password');
    const code = h('input', { type: 'text', placeholder: 'XXXX-XXXX-XXXX-XXXX-XXXX-XXXX', autocomplete: 'off', spellcheck: 'false' });
    const err = h('div', { class: 'small warn', role: 'alert' });
    const field = h('div', {});
    const swap = h('button', { class: 'link' });
    const draw = () => {
      put(field, useCode ? [h('label', {}, 'Recovery code'), code] : [h('label', {}, 'Passcode'), pass]);
      swap.textContent = useCode ? 'Use the passcode instead' : 'Forgot the passcode? Use the recovery code';
      (useCode ? code : pass).focus();
    };
    swap.addEventListener('click', () => { useCode = !useCode; put(err); draw(); });
    const submit = async (btn) => {
      put(err);
      const body = useCode ? { recovery: code.value } : { passcode: pass.value };
      const r = await busy(btn, 'Unlocking…', () => apiRaw('/api/vault/unlock', body).catch((x) => { put(err, x.message); return null; }));
      if (!r) return;
      done = true;
      VAULT.status = r;
      close();
      if (useCode) {
        toast('Unlocked with the recovery code. Set a new passcode.');
        await vaultPasscodeDialog(true);
      }
      resolve(true);
    };
    const unlockBtn = h('button', { class: 'primary', onclick: (e) => submit(e.currentTarget) }, 'Unlock');
    const close = modal('Unlock hidden photos', h('div', { class: 'vault-form' }, field, err, h('p', {}, swap),
      h('p', { class: 'small muted' }, `They lock again after ${(VAULT.status && VAULT.status.auto_lock_minutes) || 15} minutes without use, and when you close the app.`)),
    (c) => [h('button', { onclick: c }, 'Cancel'), unlockBtn]);
    draw();
    onGone(err, () => { if (!done) resolve(false); });
  });
}

function vaultPasscodeDialog(afterRecovery) {
  return new Promise((resolve) => {
    const min = (VAULT.status && VAULT.status.min_passcode) || 8;
    const a = passField(`At least ${min} characters`, 'new-password');
    const b = passField('The same again', 'new-password');
    const err = h('div', { class: 'small warn', role: 'alert' });
    modal(afterRecovery ? 'Set a new passcode' : 'Change the passcode', h('div', { class: 'vault-form' },
      h('p', { class: 'small muted' }, 'Your hidden photos stay as they are, and your recovery code still works.'),
      h('label', {}, 'New passcode'), a, h('label', {}, 'New passcode again'), b, err),
    (close) => [h('button', { onclick: () => { close(); resolve(false); } }, afterRecovery ? 'Later' : 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
      put(err);
      if (a.value.trim().length < min) { put(err, `Use at least ${min} characters.`); return; }
      if (a.value !== b.value) { put(err, 'The two don\'t match.'); return; }
      const r = await busy(e.currentTarget, 'Saving…', () => apiRaw('/api/vault/passcode', { new_passcode: a.value }).catch((x) => { put(err, x.message); return null; }));
      if (!r) return;
      close();
      toast('Passcode changed.');
      resolve(true);
    } }, 'Save passcode')]);
  });
}

// ---------------------------------------------------------------- filter and sort (all of it on the page: the list is only here while it's unlocked)
const VAULT_SORTS = [['newest', 'Newest first'], ['oldest', 'Oldest first'], ['hidden', 'Hidden most recently'], ['name', 'By name'], ['biggest', 'Biggest first']];
const vaultYear = (x) => (x.taken_at ? x.taken_at.slice(0, 4) : 'none');
const vaultTags = (x) => x.tags.map((t, i) => `${x.tag_groups[i]}/${t}`);
function vaultShown(items) {
  const f = VAULT.f;
  const words = f.q.toLowerCase().split(/\s+/).filter(Boolean);
  const list = items.filter((x) => {
    if (f.kind && x.kind !== f.kind) return false;
    if (f.year && vaultYear(x) !== f.year) return false;
    if (f.tag && !vaultTags(x).includes(f.tag)) return false;
    const text = [x.path, x.filename, fmtDate(x.taken_at), ...x.tags].join(' ').toLowerCase();
    return words.every((w) => text.includes(w));
  });
  const text = (a, b) => (a || '').localeCompare(b || '', undefined, { numeric: true });
  const by = {
    newest: (a, b) => text(b.taken_at, a.taken_at),
    oldest: (a, b) => (!a.taken_at - !b.taken_at) || text(a.taken_at, b.taken_at),  // no date: last here too
    hidden: (a, b) => text(b.hidden_at, a.hidden_at),
    name: (a, b) => text(a.filename, b.filename),
    biggest: (a, b) => (b.size || 0) - (a.size || 0),
  };
  return list.sort(by[VAULT.sort]);
}

// The row of filters. Each one offers only what is among the hidden photos; `changed` draws the photos again.
function vaultFilters(items, changed) {
  const f = VAULT.f;
  const count = (keys) => { const n = new Map(); for (const k of keys) n.set(k, (n.get(k) || 0) + 1); return n; };
  const pick = (key, label, all, options) => {
    // the last photo with this year or tag was put back: a filter that can't be seen mustn't hold the rest back
    if (f[key] && !options.some(([k]) => k === f[key])) f[key] = '';
    if (options.length < 2 && !f[key]) return null;
    const x = h('select', { 'aria-label': label }, h('option', { value: '' }, all),
      options.map(([k, t, n]) => h('option', { value: k, selected: f[key] === k }, `${t} (${n.toLocaleString()})`)));
    x.addEventListener('change', () => { f[key] = x.value; changed(); });
    return x;
  };
  const kinds = count(items.map((x) => x.kind));
  const years = count(items.map(vaultYear));
  const tags = count(items.flatMap(vaultTags));
  const search = h('input', { type: 'search', placeholder: 'Search your hidden photos', 'aria-label': 'Search your hidden photos', value: f.q });
  search.addEventListener('input', debounce(() => { if (search.isConnected) { f.q = search.value; changed(); } }, 200));
  const sort = h('select', { 'aria-label': 'Sort' }, VAULT_SORTS.map(([k, t]) => h('option', { value: k, selected: VAULT.sort === k }, t)));
  sort.addEventListener('change', () => { VAULT.sort = sort.value; changed(); });
  return h('div', { class: 'row small vault-filters' }, search,
    pick('kind', 'Type', 'Every type', [['photo', 'Photos'], ['video', 'Videos'], ['document', 'Documents']].filter(([k]) => kinds.has(k)).map(([k, t]) => [k, t, kinds.get(k)])),
    pick('year', 'Year', 'Every year', [...years].sort(([a], [b]) => (a === 'none') - (b === 'none') || b.localeCompare(a)).map(([k, n]) => [k, k === 'none' ? 'No date' : k, n])),
    pick('tag', 'Person or tag', 'Everyone and every tag', [...tags].sort(([a], [b]) => (b.startsWith('People/') - a.startsWith('People/')) || a.localeCompare(b))
      .map(([k, n]) => [k, k.slice(k.indexOf('/') + 1).split('/').join(' › '), n])),
    h('span', { class: 'spacer' }), sort);
}

// Hide photos (from the viewer or the picked photos on the Photos tab). `after` runs as soon as it's confirmed, with every photo that goes; `opts.done` when they are
// hidden, or stayed after all.
window.hideFlow = async function hideFlow(ids, after, opts = {}) {
  if (!ids.length) return;
  if (!await vaultReady()) return;
  const n = ids.length;
  let copies = [];
  const also = h('input', { type: 'checkbox', checked: true });
  const others = h('div', { class: 'vault-copies' });
  const go = h('button', { class: 'primary', disabled: true, onclick: () => {
    close();
    hideInTurn(also.checked ? [...ids, ...copies] : ids, after, opts.done);
  } }, `Hide ${plural(n, 'photo')}`);
  const close = modal(`Hide ${plural(n, 'photo')}?`, h('div', { class: 'vault-form' },
    h('p', {}, `Only your passcode or recovery code opens ${n === 1 ? 'it' : 'them'}. You can put ${n === 1 ? 'it' : 'them'} back any time.`),
    h('ul', { class: 'small' },
      h('li', {}, 'Tags, faces and stories are hidden too.'),
      h('li', { class: 'warn' }, `Copies of the drive you already made still have ${n === 1 ? 'it' : 'them'}.`)),
    others, copyLine(ids)),
  (c) => [h('button', { onclick: c }, 'Cancel'), go]);
  // the dialog is there at once; the button waits until it's known whether the same pictures are here twice
  const c = await guard(() => api('/api/vault/copies?ids=' + ids.join(',')));
  if (!c) { close(); return; }
  copies = c.copies;
  if (copies.length) put(others, h('label', { class: 'check' }, also, ` Also hide the ${plural(copies.length, 'other copy', 'other copies')} of ${n === 1 ? 'this picture' : 'these pictures'} on this drive (recommended)`));
  go.disabled = false;
};

// Hiding, putting back and deleting go on in the background (vault.VaultJob), like archiveJob in app.js: the photos leave the page as
// soon as it's confirmed (`after`), more can be confirmed meanwhile, and nobody waits. `items`: photo ids to hide, or hidden entries.
// Resolves to false if it didn't start.
const VAULT_DID = { hide: 'Hid', unhide: 'Put back', delete: 'Deleted' };
const VAULT_BATCHES = new Map();  // what this page asked for: number -> { action, ids, done }
const vaultWent = [];  // finished ones, for one message when all is done
let vaultTimer = null;
async function vaultJob(action, items, body, after, btn, done) {
  const start = () => guard(() => api(`/api/vault/${action}`, { [action === 'hide' ? 'ids' : 'entries']: items, confirm: true, ...body }));
  const st = btn ? await busy(btn, 'Starting…', start) : await start();
  if (!st) return false;
  VAULT_BATCHES.set(st.batch, { action, ids: action === 'hide' ? items : [], done });
  if (action === 'hide') for (const id of items) { GOING.set(id, 'hide'); DUP.gone.add(id); }
  if (after) after(st);
  watchJobs();
  followVault();
  return true;
}
// The dialog closes at once and the photos leave the page; asking the app to begin is a change like any other in the bar at the bottom, so
// a busy drive holds nobody up. When it couldn't begin they come back, and the bar offers "Try again".
function hideInTurn(ids, after, done) {
  const going = () => { for (const id of ids) { GOING.set(id, 'hide'); DUP.gone.add(id); } };
  going();
  if (after) after(ids);
  saveInTurn(`Hiding ${plural(ids.length, 'photo')}`, async () => {
    going();
    let st;
    try { st = await api('/api/vault/hide', { ids, confirm: true }, SAVE_WAIT); } catch (e) {
      for (const id of ids) { GOING.delete(id); DUP.gone.delete(id); }
      DUP.data = null;
      if (DUP.reload) DUP.reload();
      if (done) done(null);
      throw e;
    }
    VAULT_BATCHES.set(st.batch, { action: 'hide', ids, done });
    watchJobs();
    followVault();
  });
}
async function followVault() {
  clearTimeout(vaultTimer);
  const st = await apiRaw('/api/vault/job').catch(() => null);
  const over = st && !JOB_ON.includes(st.state);  // nothing runs: what isn't listed any more is over too
  for (const [id, b] of [...VAULT_BATCHES]) {
    const at = st && (st.batches || []).find((x) => x.id === id);
    if (at ? ['waiting', 'working'].includes(at.state) : !over) continue;
    VAULT_BATCHES.delete(id);
    for (const x of b.ids) GOING.delete(x);
    if (at) vaultWent.push(at);
    const stayed = !at || at.failed || at.state !== 'done';
    if (stayed && b.ids.length) { DUP.data = null; if (DUP.reload) DUP.reload(); }
    if (b.done) b.done(at);
    if (S.view === 'vault' && VAULT.reload) VAULT.reload();
  }
  if (VAULT_BATCHES.size) { vaultTimer = setTimeout(followVault, document.hidden ? 1500 : 500); return; }
  sayVault(st && st.error_id);
  watchJobs();  // the bar at the bottom says the same
  vaultStatus();
  if (S.lib && S.lib.stats) refreshLib().catch(() => {});
}
function sayVault(errorId) {
  const went = vaultWent.splice(0);
  const failed = went.flatMap((x) => x.errors), left = went.reduce((a, x) => a + x.failed, 0);
  const said = Object.keys(VAULT_DID).map((action) => {
    const of = went.filter((x) => x.action === action);
    const n = of.reduce((a, x) => a + x.done, 0);
    return n ? `${VAULT_DID[action]} ${plural(n, 'photo')}.` + (action === 'hide' ? ` ${n === 1 ? 'It\'s' : 'They\'re'} in Manage › Share and back up › Hidden photos.` : '') : '';
  }).filter(Boolean);
  if (left) said.push(`${plural(left, 'photo')} stayed where ${left === 1 ? 'it was' : 'they were'}: ${failed[0].error}`);
  if (went.some((x) => x.state === 'stopped')) said.push('Stopped before the end.');
  if (said.length) toast(said.join(' '), left && errorId ? { errorId } : undefined);
}

// The app closed while photos were still waiting to be hidden: they're in the library, so say so (over the search box, home.js)
window.unhiddenNote = async (box) => {
  const st = await apiRaw('/api/vault').catch(() => null);
  const ids = (st && !st.cant && st.unfinished) || [];
  if (!ids.length || !box.isConnected) return;
  const n = ids.length;
  const note = h('div', { class: 'home-note unhidden-note', role: 'status' },
    h('span', {}, `${plural(n, 'photo')} ${n === 1 ? 'wasn\'t' : 'weren\'t'} hidden before the app closed.`),
    h('button', { class: 'primary', onclick: async (e) => {
      const btn = e.currentTarget;
      if (await vaultReady() && await vaultJob('hide', ids, {}, null, btn)) note.remove();
    } }, n === 1 ? 'Hide it now' : 'Hide them now'),
    h('button', { onclick: async (e) => { if (await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/vault/leave', {})))) note.remove(); } }, n === 1 ? 'Keep it in the library' : 'Keep them in the library'));
  add(box, note);
};

// ---------------------------------------------------------------- the Hidden photos page (under Manage)
window.viewVault = async function viewVault(v) {
  const st = await guard(() => api('/api/vault'));
  if (!st || S.view !== 'vault') return;
  VAULT.status = st;
  const again = () => { if (S.view === 'vault' && v.isConnected) keepScroll(() => window.viewVault(v)); };
  const about = h('details', { class: 'vault-about' }, h('summary', {}, 'How hiding works'),
    h('ul', { class: 'small' },
      h('li', {}, 'A hidden photo is locked on this drive with strong encryption (AES-256). Its preview, name, date, tags and stories are locked with it.'),
      h('li', {}, 'A copy you make without the app holds only the locked version. It can\'t be opened without the passcode or the recovery code.'),
      h('li', {}, 'Copies you made before you hid a photo still have it.'),
      h('li', {}, 'Someone looking through the drive\'s files can see that there are hidden photos, but not what they are.'),
      h('li', {}, 'Forget the passcode and lose the recovery code, and the hidden photos are gone for good.')));
  const head = (extra) => h('div', { class: 'vault-head' }, h('h2', { style: { margin: 0 } }, withIcon('lock', 'Hidden photos')), h('span', { class: 'spacer' }), extra);
  if (st.cant) { put(v, h('main', { class: 'content vault-view' }, head(), h('p', { class: 'warn' }, st.cant), about)); return; }
  if (!st.set_up) {
    put(v, h('main', { class: 'content vault-view' }, head(),
      h('p', {}, 'Photos only you can open, with a passcode. They never go into a copy you hand down.'),
      h('p', { class: 'muted' }, 'To hide photos, open one or select some on the Photos tab, then press Hide.'),
      h('button', { class: 'primary', onclick: async () => { if (await vaultSetupDialog()) again(); } }, 'Set a passcode'),
      about));
    return;
  }
  if (!st.unlocked) {
    put(v, h('main', { class: 'content vault-view' }, head(),
      h('div', { class: 'vault-locked' }, h('div', { class: 'vault-lock-icon', 'aria-hidden': 'true' }, icon('lock')),
        h('p', {}, 'Hidden photos are locked.'),
        h('button', { class: 'primary', onclick: async () => { if (await vaultUnlockDialog()) again(); } }, 'Unlock')),
      about));
    return;
  }
  const r = await guard(() => api('/api/vault/list'));
  if (!r || S.view !== 'vault') return;
  const picked = VAULT.picked;
  let shown = [];
  const bar = h('div', { class: 'row' });
  const tiles = h('div', { class: 'blur-grid archive-grid vault-grid' });
  const count = h('p', { class: 'muted', role: 'status' });
  let boxes = [];
  // they leave the page at once; one that couldn't go comes back when the page loads its list again (VAULT.reload)
  const left = (entries) => () => { const gone = new Set(entries); entries.forEach((x) => picked.delete(x)); r.items = r.items.filter((x) => !gone.has(x.entry)); r.total = r.items.length; drawFilters(); draw(); };
  const putBack = (entries) => vaultJob('unhide', entries, {}, left(entries));
  const delForGood = (entries) => modal(`Delete ${plural(entries.length, 'hidden photo')} for good?`,
    h('p', {}, 'This can\'t be undone.'),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: async (e) => {
      if (await vaultJob('delete', entries, {}, left(entries), e.currentTarget)) close();
    } }, entries.length === 1 ? 'Delete it' : `Delete ${entries.length.toLocaleString()}`)]);
  const renderBar = () => {
    const ids = [...picked];
    const all = shown.length && shown.every((x) => picked.has(x.entry));
    put(bar,
      h('b', {}, ids.length ? `${ids.length.toLocaleString()} selected` : 'Nothing selected'),
      shown.length ? h('button', { onclick: () => { for (const x of shown) { if (all) picked.delete(x.entry); else picked.add(x.entry); } sync(); } }, all ? 'Unselect all' : 'Select all') : null,
      h('span', { class: 'spacer' }),
      h('button', { disabled: !ids.length, onclick: () => putBack(ids) }, ids.length ? `Put back ${ids.length.toLocaleString()}` : 'Put back'),
      h('button', { class: 'danger', disabled: !ids.length, onclick: () => delForGood(ids) }, ids.length ? `Delete ${ids.length.toLocaleString()} for good…` : 'Delete for good…'));
  };
  const sync = () => { boxes.forEach(([b, x, t]) => { b.checked = picked.has(x.entry); t.classList.toggle('picked', b.checked); }); renderBar(); };
  const tileOf = (x, i) => {
    const box = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `Select ${x.filename}` });
    const tile = h('div', { class: 'blur-tile archive-tile', 'data-entry': x.entry });
    const toggle = (on, shift) => {
      if (shift && VAULT.last != null) {
        const [a, b] = [Math.min(VAULT.last, i), Math.max(VAULT.last, i)];
        for (let k = a; k <= b; k++) { if (on) picked.add(shown[k].entry); else picked.delete(shown[k].entry); }
      } else if (on) picked.add(x.entry); else picked.delete(x.entry);
      VAULT.last = i;
      sync();
    };
    box.addEventListener('click', (e) => toggle(box.checked, e.shiftKey));
    boxes.push([box, x, tile]);
    const open = () => vaultViewer(shown, i, { putBack, delForGood });
    return put(tile,
      h('div', { class: 'blur-img' },
        x.thumb ? h('img', { src: `/vault/thumb/${x.entry}`, alt: x.filename, loading: 'lazy', onclick: open })
          : h('div', { class: 'fd-noimg', onclick: open }, x.kind === 'video' ? icon('play') : ''),
        h('label', { class: 'blur-check' }, box)),
      h('div', { class: 'blur-foot', onclick: (e) => { if (e.target.tagName !== 'INPUT') toggle(!picked.has(x.entry), e.shiftKey); } },
        h('div', { class: 'dup-name', title: x.filename }, x.filename),
        h('div', { class: 'small muted dup-path', title: `Was in ${x.path}` }, x.path),
        h('div', { class: 'small muted' }, `${fmtDate(x.taken_at)} · ${fmtBytes(x.size)}${VAULT.sort === 'hidden' ? ` · hidden ${fmtDate(x.hidden_at)}` : ''}`))), tile;
  };
  // the photos the filters leave. One that is filtered out is unpicked too, so nothing out of sight is put back or deleted
  const draw = () => {
    shown = vaultShown(r.items);
    const here = new Set(shown.map((x) => x.entry));
    for (const id of [...picked]) if (!here.has(id)) picked.delete(id);
    VAULT.last = null;
    boxes = [];
    put(tiles, shown.map(tileOf));
    if (!shown.length && r.total) put(tiles, h('p', { class: 'muted vault-none' }, 'None of your hidden photos match. ', h('button', { class: 'link', onclick: clear }, 'Show them all')));
    put(count, !r.total ? 'Nothing hidden yet. Open a photo or select some on the Photos tab, then press Hide.'
      : shown.length === r.total ? `${plural(r.total, 'photo')} hidden. This page locks again after ${st.auto_lock_minutes} minutes without use.`
        : [`Showing ${shown.length.toLocaleString()} of ${plural(r.total, 'hidden photo')}. `, h('button', { class: 'link', onclick: clear }, 'Show them all')]);
    sync();
  };
  const filters = h('div', {});
  const drawFilters = () => put(filters, vaultFilters(r.items, draw));
  const clear = () => { VAULT.f = noVaultFilter(); drawFilters(); draw(); };
  drawFilters();
  VAULT.reload = async () => {
    if (!tiles.isConnected) return;
    const x = await apiRaw('/api/vault/list').catch(() => null);
    if (!tiles.isConnected) return;
    if (!x || !x.total || !r.total) { again(); return; }  // locked meanwhile, or the first or the last one
    Object.assign(r, x);
    if (!filters.contains(document.activeElement)) drawFilters();  // not while somebody types there
    draw();
  };
  put(v, h('main', { class: 'content blur-view vault-view' },
    head([h('button', { onclick: () => vaultPasscodeDialog(false) }, 'Change passcode'),
      h('button', { onclick: async () => {
        if (!confirm('Make a new recovery code? The old one stops working.')) return;
        const x = await guard(() => api('/api/vault/recovery', {}));
        if (x) vaultShowRecovery(x.recovery_code, false);
      } }, 'New recovery code'),
      h('button', { class: 'primary', onclick: async () => { await api('/api/vault/lock', {}); VAULT.picked.clear(); VAULT.f = noVaultFilter(); again(); } }, 'Lock now')]),
    count,
    r.damaged ? h('p', { class: 'small warn' }, `${plural(r.damaged, 'hidden file')} couldn't be read. Something may have changed the files on the drive.`) : null,
    r.total ? [h('div', { class: 'sticky-bar blur-bar' }, bar, filters), tiles] : null, about));
  draw();
};

// The ways in from the Photos tab: a line in Filters, and one above the results when somebody searches for "hidden"
window.openHidden = () => { S.view = 'vault'; renderView(); };
window.hiddenNote = (q) => {
  if (!/^\s*(my |all |show )*hidden( (photos?|pictures?|videos?|files?))?\s*$/i.test(q || '')) return null;
  return ['Looking for photos you hid? ', h('button', { class: 'link', onclick: window.openHidden }, 'Open Hidden photos')];
};

// A hidden photo, big, with Put back and Delete for good. Arrows step through the list.
function vaultViewer(items, idx, acts) {
  let i = idx;
  const stage = h('div', { class: 'vault-stage' });
  const title = h('div', { class: 'small' });
  const draw = () => {
    const x = items[i];
    put(stage, x.kind === 'video' ? h('video', { src: `/vault/media/${x.entry}`, controls: true, autoplay: true })
      : x.kind === 'photo' ? h('img', { src: `/vault/media/${x.entry}`, alt: x.filename })
      : h('a', { href: `/vault/media/${x.entry}`, download: x.filename }, `Open ${x.filename}`));
    put(title, h('b', {}, x.filename), ` · ${fmtDate(x.taken_at, true)} · was in ${x.path}`, x.tags.length ? ` · ${x.tags.join(', ')}` : '');
  };
  const close = modal('Hidden photo', h('div', {}, stage, title),
    (c) => [h('button', { onclick: () => { i = Math.max(0, i - 1); draw(); }, 'aria-label': 'Previous' }, icon('left')),
      h('button', { onclick: () => { i = Math.min(items.length - 1, i + 1); draw(); }, 'aria-label': 'Next' }, icon('right')),
      h('span', { class: 'spacer' }),
      h('button', { class: 'danger', onclick: () => { c(); acts.delForGood([items[i].entry]); } }, 'Delete for good…'),
      h('button', { onclick: () => { c(); acts.putBack([items[i].entry]); } }, 'Put back'),
      h('button', { class: 'primary', onclick: c }, 'Close')], 'vault-viewer');
  draw();
  const bg = stage.closest('.modal-bg');
  bg.addEventListener('keydown', (e) => {
    if (e.key === 'ArrowRight') { i = Math.min(items.length - 1, i + 1); draw(); }
    if (e.key === 'ArrowLeft') { i = Math.max(0, i - 1); draw(); }
  });
  bg.tabIndex = -1;
  bg.focus();
  void close;
}
