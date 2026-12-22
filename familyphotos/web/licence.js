'use strict';
/* Product key (licensing.py): the free Viewer looks, searches and plays; organizing needs a key.
   Manage › Product key shows the key and the admin override; anything the Viewer can't do opens the key dialog. */

const LIC = { status: null };

async function licenceStatus() {
  LIC.status = await apiRaw('/api/licence').catch(() => null);
  return LIC.status;
}

window.licenceCardStatus = () => {
  const st = LIC.status;
  if (!st) {
    licenceStatus().then(() => { const el = document.querySelector('[data-tool="licence"] .tool-status'); if (el) el.textContent = window.licenceCardStatus(); });
    return '';
  }
  if (st.level === 'licensed') return `${String(st.key.tier).replace(/^./, (c) => c.toUpperCase())} key`;
  if (st.level === 'admin') return 'Everything unlocked';
  return 'Viewer (free)';
};

// The box to paste a key in, with room under it to say what's wrong with it.
function keyField() {
  const box = h('textarea', { class: 'licence-key-input', rows: 3, placeholder: 'Paste your key here. It starts with KS1.', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Product key' });
  const says = h('p', { class: 'licence-says bad small', role: 'alert', hidden: true });
  box.addEventListener('input', () => { says.hidden = true; });
  const el = h('div', {}, box, says);
  el.input = box;
  el.say = (msg) => { put(says, msg); says.hidden = false; box.focus(); };
  return el;
}

async function saveKey(field, after) {
  try {
    const st = await apiRaw('/api/licence/key', { key: field.input.value });
    LIC.status = st;
    if (st.keys_on_sale && !st.unlocked) { field.say(st.key_problem || 'This key doesn\'t work.'); return; }
    toast(st.level === 'licensed' ? 'Thank you! Your key is saved, and everything is unlocked on this computer.' : 'Key saved.');
    if (after) after(st);
  } catch (e) { field.say(e.message); }
}

const keyPlan = (k) => `${String(k.tier || '').replace(/^./, (c) => c.toUpperCase())} key`;
const buyLink = (st, cls) => (st.buy_url ? h('a', { class: cls || null, href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key') : null);
const lostLink = (st) => (st.keys_page ? h('a', { href: st.keys_page, target: '_blank', rel: 'noopener' }, 'Lost your key?') : null);

// Manage in the free Viewer: say so once, up front, with the way to a key (manage.js draws it over Next up)
window.viewerNote = () => {
  const st = LIC.status;
  if (!st || st.unlocked) return null;
  return h('section', { class: 'panel viewer-note' },
    h('div', {}, h('b', {}, 'You\'re using the free Viewer.'), ' Browse, search and play as much as you like. '
      + 'Naming faces, cleaning up and everything else that changes the library needs a product key.'),
    st.key_problem ? h('p', { class: 'warn small' }, st.key_problem) : null,
    h('div', { class: 'row' }, buyLink(st, 'as-button'), h('button', { onclick: () => { S.view = 'manage'; S.tool = 'licence'; renderView(); } }, 'Enter a key')));
};

window.licencePanel = async (box) => {
  put(box, h('p', { class: 'muted' }, 'Loading…'));
  const st = await licenceStatus();
  if (!st) { put(box, h('p', {}, 'Couldn\'t read the key settings.')); return; }
  const redraw = () => window.licencePanel(box);
  const field = keyField();
  const k = st.key;
  put(box,
    h('p', { class: 'licence-level licence-' + st.level }, h('b', {}, st.why)),
    st.level === 'licensed' ? null : h('p', { class: 'muted small' }, 'A key unlocks organizing: naming faces, tags, dates, duplicates, importing from phones, moving and hiding photos. '
      + 'Looking, searching, On this day and home videos are free for anyone with a copy of the drive.'),
    h('p', { class: 'muted small' }, 'There\'s no account, and the key works without the internet. It stays on this computer, not on the drive, so copies you hand down carry the photos, not your key.'),
    k ? h('div', { class: 'licence-key' },
      h('div', {}, `${keyPlan(k)} · ${k.email}${k.role === 'family' && k.by ? ` (from ${k.by})` : ''} · since ${fmtDate(k.issued)}`),
      h('div', { class: 'small muted' }, `You can use it on ${plural(k.pcs || 2, 'computer')}: paste the same key on each one.`)) : null,
    st.key_problem ? h('p', { class: 'warn small' }, st.key_problem) : null,
    h('label', { class: 'small' }, st.has_key ? 'Replace the key' : 'Enter your key'),
    field,
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: () => saveKey(field, redraw) }, 'Save key'),
      st.has_key ? h('button', { onclick: () => removeKey(redraw) }, 'Remove key from this computer') : null,
      st.level === 'licensed' ? null : buyLink(st), lostLink(st)),
    // once keys are on sale this switch does nothing, and a buyer would take "the owner" for themselves
    st.keys_on_sale && st.override !== 'on' ? null : h('details', { class: 'licence-admin', open: st.override === 'off' || null },
      h('summary', {}, 'For the owner'),
      h('p', { class: 'small muted' }, st.keys_on_sale
        ? 'This version checks keys. This switch no longer unlocks anything here.'
        : 'Product keys aren\'t on sale yet, so this keeps everything unlocked. Turn it off to see what a family without a key sees.'),
      st.override_changeable
        ? h('label', { class: 'row' },
          h('input', { type: 'checkbox', checked: st.override !== 'off', onchange: async (e) => {
            if (await guard(() => apiRaw('/api/licence/override', { mode: e.target.checked ? 'auto' : 'off' }))) redraw();
          } }),
          st.override === 'on' ? 'Unlocked for development' : 'Unlock everything until keys go on sale')
        : h('p', { class: 'small' }, `Set by KINSHELF_LICENCE_OVERRIDE=${st.override} on this computer.`)));
};

function removeKey(after) {
  modal('Remove the key from this computer?', h('p', {}, 'Organizing locks on this computer until you enter a key again. Everything you\'ve named, tagged and fixed stays. Your key is still in your email, and you can paste it back any time.'),
    (close) => [h('button', { onclick: close }, 'Keep it'),
      h('button', { class: 'primary', onclick: async () => {
        const st = await guard(() => apiRaw('/api/licence/remove', {}));
        if (!st) return;
        LIC.status = st;
        close();
        after();
      } }, 'Remove key')]);
}

// Something the Viewer can't do: ask for a key, then the family member tries again.
let needingKey = false;
async function needKey() {
  if (needingKey || document.querySelector('.modal.licence-needed')) return;
  needingKey = true;  // fresh every time: it says whether there's a key here that stopped working, and where to get one
  const st = (await licenceStatus()) || {};
  needingKey = false;
  const field = keyField();
  modal('This needs a product key', h('div', {},
    st.key_problem ? h('p', { class: 'warn' }, st.key_problem) : null,
    h('p', {}, 'A key unlocks naming faces, tags, dates, clean-up and importing on this computer. Looking, searching and playing stay free, and nothing you see here goes away.'),
    st.buy_url ? h('p', { class: 'row' }, buyLink(st, 'as-button'), lostLink(st)) : null,
    h('p', { class: 'small licence-have' }, st.buy_url ? 'Already have one? Paste it from your email:' : 'Paste it from your email:'),
    field),
  (close) => [
    h('button', { onclick: close }, 'Not now'),
    h('button', { class: 'primary', onclick: () => saveKey(field, () => {
      close();
      toast('Unlocked, thank you! Now do that again.');
      // these pages say what's locked; the others keep what was picked or typed
      if (S.view === 'manage' && [null, 'licence', 'tagging', 'phones'].includes(S.tool)) renderView();
    }) }, 'Unlock'),
  ], 'licence-needed');
}
window.needKey = needKey;

// every request: a "needs a key" answer opens the key dialog
(() => {
  const raw = window.apiRaw;
  if (typeof raw !== 'function') return;
  window.apiRaw = async (path, body) => {
    try { return await raw(path, body); } catch (e) {
      if (e && e.status === 402) needKey();
      throw e;
    }
  };
})();
