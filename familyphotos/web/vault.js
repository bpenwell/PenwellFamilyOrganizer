'use strict';
/* Hidden photos: a passcode-locked vault on the drive (vault.py). Hiding takes a photo out of the library and
   out of every copy of the drive made afterwards; only the passcode or the recovery code opens it again. */

const VAULT = { status: null, picked: new Set(), last: null, sort: 'taken' };

async function vaultStatus() {
  VAULT.status = await apiRaw('/api/vault').catch(() => null);
  VAULT.asked = Date.now();
  return VAULT.status;
}
window.vaultCardStatus = () => {
  const st = VAULT.status;
  // no answer (the drive was unplugged): the card stays empty; asking again at once would never end
  if (!st) { if (Date.now() - (VAULT.asked || 0) > 5000) vaultStatus().then(() => { const el = document.querySelector('[data-place="vault"] .tool-status'); if (el) el.textContent = window.vaultCardStatus(); }); return ''; }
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
      h('p', {}, 'Hidden photos are locked on this drive with a passcode. Anyone with a copy of the drive sees a locked vault, not the photos.'),
      h('p', { class: 'small muted' }, 'A few words you\'ll remember work better than a short code: someone with a copy of the drive could try to guess it.'),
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
      h('p', {}, 'If you forget the passcode, this code is the only other way in. It is shown only this once.'),
      h('div', { class: 'recovery-code', tabindex: 0 }, code),
      h('div', { class: 'row' }, h('button', { onclick: async (e) => {
        try { await navigator.clipboard.writeText(code); e.currentTarget.textContent = 'Copied'; } catch (x) { toast('Select the code and press Ctrl+C.'); }
      } }, 'Copy')),
      h('p', { class: 'small warn' }, 'Keep it somewhere that isn\'t on this drive (a note in your wallet, a password manager). Without the passcode or this code, hidden photos can\'t be opened by anyone, Hand-Down Drive included.'),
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
    for (const inp of [pass, code]) inp.addEventListener('keydown', (e) => { if (e.key === 'Enter') submit(unlockBtn); });
    const close = modal('Unlock hidden photos', h('div', { class: 'vault-form' }, field, err, h('p', {}, swap),
      h('p', { class: 'small muted' }, `It locks again by itself after ${(VAULT.status && VAULT.status.auto_lock_minutes) || 15} minutes without use, and when Hand-Down Drive closes.`)),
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
      h('p', { class: 'small muted' }, 'The hidden photos stay as they are; only the passcode changes. Your recovery code keeps working.'),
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

// Hide photos (from the viewer or the picked photos on the Photos tab).
window.hideFlow = async function hideFlow(ids, after) {
  if (!ids.length) return;
  if (!await vaultReady()) return;
  const c = await guard(() => api('/api/vault/copies?ids=' + ids.join(',')));
  if (!c) return;
  const copies = c.copies.length;
  const also = h('input', { type: 'checkbox', checked: true });
  const n = ids.length;
  modal(`Hide ${plural(n, 'photo')}?`, h('div', { class: 'vault-form' },
    h('p', {}, n === 1 ? 'It is locked into the hidden vault on this drive and taken out of everything else: searches, Photos, Events, People and Manage.' : 'They are locked into the hidden vault on this drive and taken out of everything else: searches, Photos, Events, People and Manage.'),
    h('ul', { class: 'small' },
      h('li', {}, 'Copies of the drive made from now on carry only the locked vault. Only your passcode or recovery code opens it.'),
      h('li', {}, 'The file, its preview, tags, faces and stories are locked away with it. Manage › Hidden photos can put it back exactly as it was.'),
      h('li', { class: 'warn' }, 'Copies of the drive made before today still have it. Hiding can\'t reach those.')),
    copies ? h('label', { class: 'check' }, also, ` Also hide the ${plural(copies, 'other copy', 'other copies')} of ${n === 1 ? 'this picture' : 'these pictures'} on this drive (recommended)`) : null),
  (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async (e) => {
    const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/vault/hide', { ids, copies: !!(copies && also.checked), confirm: true })));
    if (!st) return;
    close();
    vaultProgress('hide', st.total, after);
  } }, `Hide ${plural(n, 'photo')}`)]);
};

const VAULT_WORDS = { hide: ['Hiding', 'Hid'], unhide: ['Putting back', 'Put back'], delete: ['Deleting', 'Deleted'] };
function vaultProgress(action, n, after) {
  const [doing, did] = VAULT_WORDS[action];
  const bar = h('i', { style: { width: '0%' } });
  const line = h('div', { class: 'small muted' }, 'Starting…');
  let stop;
  const close = modal(`${doing} ${plural(n, 'photo')}`, h('div', { class: 'del-progress' }, h('div', { class: 'bar big' }, bar), line),
    () => [stop = h('button', { onclick: async () => { stop.disabled = true; await api('/api/jobs/vault/stop', {}).catch(() => {}); } }, 'Stop')]);
  const tick = async () => {
    const st = await api('/api/vault/job').catch(() => null);
    if (!st || st.state === 'none') { setTimeout(tick, 600); return; }
    const pct = st.total ? Math.min(100, Math.round((st.done / st.total) * 100)) : 0;
    bar.style.width = pct + '%';
    if (['working', 'paused', 'waiting', 'stopping'].includes(st.state)) {
      line.textContent = [`${Math.round(st.done).toLocaleString()} of ${Math.round(st.total).toLocaleString()}`, `${pct}%`,
        st.state === 'working' ? fmtEta(st.eta_seconds) : JOB_STATE[st.state]].filter(Boolean).join(' · ');
      setTimeout(tick, 400);
      return;
    }
    close();
    toast(`${did} ${plural(st.done || 0, 'photo')}.`
      + (action === 'hide' && st.done ? ` ${st.done === 1 ? 'It\'s' : 'They\'re'} in Manage › Hidden photos.` : '')
      + (st.errors.length ? ` ${st.errors.length} didn't work: ${st.errors[0].error}` : '')
      + (st.state === 'stopped' ? ' Stopped before the end.' : ''), st.errors.length && st.error_id ? { errorId: st.error_id } : undefined);
    vaultStatus();
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    if (after) after(st);
  };
  tick();
}

// ---------------------------------------------------------------- the Hidden photos page (under Manage)
window.viewVault = async function viewVault(v) {
  const st = await guard(() => api('/api/vault'));
  if (!st || S.view !== 'vault') return;
  VAULT.status = st;
  const again = () => { if (S.view === 'vault' && v.isConnected) keepScroll(() => window.viewVault(v)); };
  const about = h('details', { class: 'vault-about' }, h('summary', {}, 'How hiding keeps photos out of copies of the drive'),
    h('ul', { class: 'small' },
      h('li', {}, 'A hidden photo is locked with strong encryption (AES-256) in a vault on this drive. The original file, its preview and everything Hand-Down Drive knew about it (name, folder, date, place, tags, faces, stories) are removed from the library and the drive.'),
      h('li', {}, 'Whoever copies the drive gets the locked vault only. Without the passcode or the recovery code it can\'t be opened, by Hand-Down Drive or anything else.'),
      h('li', {}, 'Copies made before a photo was hidden still have it. Hiding can\'t take it back from those.'),
      h('li', {}, 'Someone with a copy can see that a vault exists and roughly how big it is, and could delete it from their copy. Your own drive is not affected.'),
      h('li', {}, 'Forget the passcode and lose the recovery code, and the hidden photos are gone for good.')));
  const head = (extra) => h('div', { class: 'vault-head' }, h('h2', { style: { margin: 0 } }, '🔒 Hidden photos'), h('span', { class: 'spacer' }), extra);
  if (st.cant) { put(v, h('main', { class: 'content vault-view' }, head(), h('p', { class: 'warn' }, st.cant), about)); return; }
  if (!st.set_up) {
    put(v, h('main', { class: 'content vault-view' }, head(),
      h('p', {}, 'Keep photos to yourself. A hidden photo stays on this drive, locked with your passcode, and never shows up for anyone using a copy of the drive.'),
      h('p', { class: 'muted' }, 'To hide a photo, open it and press Hide, or pick photos on the Photos tab and press Hide in the bar at the bottom.'),
      h('button', { class: 'primary', onclick: async () => { if (await vaultSetupDialog()) again(); } }, 'Set a passcode'),
      about));
    return;
  }
  if (!st.unlocked) {
    put(v, h('main', { class: 'content vault-view' }, head(),
      h('div', { class: 'vault-locked' }, h('div', { class: 'vault-lock-icon', 'aria-hidden': 'true' }, '🔒'),
        h('p', {}, 'Hidden photos are locked.'),
        h('button', { class: 'primary', onclick: async () => { if (await vaultUnlockDialog()) again(); } }, 'Unlock')),
      about));
    return;
  }
  const r = await guard(() => api('/api/vault/list?sort=' + VAULT.sort));
  if (!r || S.view !== 'vault') return;
  const picked = VAULT.picked;
  for (const id of [...picked]) if (!r.items.some((x) => x.entry === id)) picked.delete(id);
  const bar = h('div', { class: 'sticky-bar blur-bar' });
  const tiles = h('div', { class: 'blur-grid archive-grid vault-grid' });
  const boxes = [];
  const after = () => { picked.clear(); again(); };
  const putBack = (entries) => guard(() => api('/api/vault/unhide', { entries, confirm: true })).then((x) => { if (x) vaultProgress('unhide', entries.length, after); });
  const delForGood = (entries) => modal(`Delete ${plural(entries.length, 'hidden photo')} for good?`,
    h('p', {}, 'They are removed from the vault and the drive. This can\'t be undone.'),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: async (e) => {
      const x = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/vault/delete', { entries, confirm: true })));
      if (x) { close(); vaultProgress('delete', entries.length, after); }
    } }, entries.length === 1 ? 'Delete it' : `Delete ${entries.length.toLocaleString()}`)]);
  const sortSel = h('select', { 'aria-label': 'Sort' }, [['taken', 'By date taken'], ['hidden', 'Hidden most recently']].map(([k, t]) => h('option', { value: k, selected: VAULT.sort === k }, t)));
  sortSel.addEventListener('change', () => { VAULT.sort = sortSel.value; again(); });
  const renderBar = () => {
    const ids = [...picked];
    const all = r.items.length && r.items.every((x) => picked.has(x.entry));
    put(bar, h('div', { class: 'row' },
      h('b', {}, ids.length ? `${ids.length.toLocaleString()} picked` : 'Nothing picked'),
      r.items.length ? h('button', { onclick: () => { for (const x of r.items) { if (all) picked.delete(x.entry); else picked.add(x.entry); } sync(); } }, all ? 'Unpick all' : 'Pick all') : null,
      h('span', { class: 'spacer' }), sortSel,
      h('button', { disabled: !ids.length, onclick: () => putBack(ids) }, ids.length ? `Put back ${ids.length.toLocaleString()}` : 'Put back'),
      h('button', { class: 'danger', disabled: !ids.length, onclick: () => delForGood(ids) }, ids.length ? `Delete ${ids.length.toLocaleString()} for good…` : 'Delete for good…')));
  };
  const sync = () => { boxes.forEach(([b, x, t]) => { b.checked = picked.has(x.entry); t.classList.toggle('picked', b.checked); }); renderBar(); };
  r.items.forEach((x, i) => {
    const box = h('input', { type: 'checkbox', class: 'pick', 'aria-label': `Pick ${x.filename}` });
    const tile = h('div', { class: 'blur-tile archive-tile', 'data-entry': x.entry });
    const toggle = (on, shift) => {
      if (shift && VAULT.last != null) {
        const [a, b] = [Math.min(VAULT.last, i), Math.max(VAULT.last, i)];
        for (let k = a; k <= b; k++) { if (on) picked.add(r.items[k].entry); else picked.delete(r.items[k].entry); }
      } else if (on) picked.add(x.entry); else picked.delete(x.entry);
      VAULT.last = i;
      sync();
    };
    box.addEventListener('click', (e) => toggle(box.checked, e.shiftKey));
    boxes.push([box, x, tile]);
    put(tile,
      h('div', { class: 'blur-img' },
        x.thumb ? h('img', { src: `/vault/thumb/${x.entry}`, alt: x.filename, loading: 'lazy', onclick: () => vaultViewer(r.items, i, { putBack, delForGood }) })
          : h('div', { class: 'fd-noimg', onclick: () => vaultViewer(r.items, i, { putBack, delForGood }) }, x.kind === 'video' ? '▶' : ''),
        h('label', { class: 'blur-check' }, box)),
      h('div', { class: 'blur-foot', onclick: (e) => { if (e.target.tagName !== 'INPUT') toggle(!picked.has(x.entry), e.shiftKey); } },
        h('div', { class: 'dup-name', title: x.filename }, x.filename),
        h('div', { class: 'small muted dup-path', title: `Was in ${x.path}` }, x.path),
        h('div', { class: 'small muted' }, `${fmtDate(x.taken_at)} · ${fmtBytes(x.size)}`)));
    add(tiles, tile);
  });
  put(v, h('main', { class: 'content blur-view vault-view' },
    head([h('button', { onclick: () => vaultPasscodeDialog(false) }, 'Change passcode'),
      h('button', { onclick: async () => {
        if (!confirm('Make a new recovery code? The old one stops working.')) return;
        const x = await guard(() => api('/api/vault/recovery', {}));
        if (x) vaultShowRecovery(x.recovery_code, false);
      } }, 'New recovery code'),
      h('button', { class: 'primary', onclick: async () => { await api('/api/vault/lock', {}); VAULT.picked.clear(); again(); } }, 'Lock now')]),
    h('p', { class: 'muted' }, r.total
      ? `${plural(r.total, 'photo')} hidden on this drive. Only you can see them, and only while unlocked. It locks again after ${st.auto_lock_minutes} minutes without use.`
      : 'Nothing hidden yet. Open a photo and press Hide, or pick photos on the Photos tab and press Hide in the bar at the bottom.'),
    r.damaged ? h('p', { class: 'small warn' }, `${plural(r.damaged, 'hidden file')} couldn't be read. The vault folder may have been changed by hand.`) : null,
    r.total ? [bar, tiles] : null, about));
  sync();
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
    (c) => [h('button', { onclick: () => { i = Math.max(0, i - 1); draw(); }, 'aria-label': 'Previous' }, '‹'),
      h('button', { onclick: () => { i = Math.min(items.length - 1, i + 1); draw(); }, 'aria-label': 'Next' }, '›'),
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
