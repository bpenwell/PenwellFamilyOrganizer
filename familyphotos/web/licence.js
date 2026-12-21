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

function keyField() {
  return h('textarea', { class: 'licence-key-input', rows: 3, placeholder: 'Paste your key: KS1.…', spellcheck: 'false', autocomplete: 'off', 'aria-label': 'Product key' });
}

async function saveKey(field, after) {
  try {
    const st = await apiRaw('/api/licence/key', { key: field.value });
    LIC.status = st;
    toast(st.level === 'licensed' ? 'Key saved. Organizing is unlocked on this computer.' : st.key_problem || 'Key saved.');
    if (after) after(st);
  } catch (e) { toast(e.message, e); }
}

window.licencePanel = async (box) => {
  put(box, h('p', { class: 'muted' }, 'Loading…'));
  const st = await licenceStatus();
  if (!st) { put(box, h('p', {}, 'Couldn\'t read the key settings.')); return; }
  const redraw = () => window.licencePanel(box);
  const field = keyField();
  const k = st.key;
  put(box,
    h('p', { class: 'licence-level licence-' + st.level }, h('b', {}, st.why)),
    h('p', { class: 'muted small' }, 'Looking, searching, On this day and home videos are free for anyone with a copy of the drive. ',
      'A key unlocks organizing: naming faces, tags, dates, duplicates, importing from phones, moving and hiding photos. ',
      'Keys are checked on this computer, with no account and no internet. The key stays on this computer, not on the drive, so copies you hand down carry the photos, not your key.'),
    k ? h('div', { class: 'licence-key' },
      h('div', {}, `Hand-Down Drive ${k.tier} · ${k.email}${k.role === 'family' && k.by ? ` (from ${k.by})` : ''} · since ${k.issued}`),
      h('div', { class: 'small muted' }, `Works on ${k.pcs || 2} computers.`)) : null,
    st.key_problem ? h('p', { class: 'warn small' }, st.key_problem) : null,
    h('label', { class: 'small' }, st.has_key ? 'Replace the key' : 'Enter your key'),
    field,
    h('div', { class: 'row' },
      h('button', { class: 'primary', onclick: () => saveKey(field, redraw) }, 'Save key'),
      st.has_key ? h('button', { onclick: async () => { if (await guard(() => apiRaw('/api/licence/remove', {}))) redraw(); } }, 'Remove key from this computer') : null,
      st.buy_url ? h('a', { href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key') : null,
      st.keys_page ? h('a', { href: st.keys_page, target: '_blank', rel: 'noopener' }, 'Lost your key?') : null),
    h('details', { class: 'licence-admin', open: st.override === 'off' || null },
      h('summary', {}, 'Admin override'),
      h('p', { class: 'small muted' }, st.keys_on_sale
        ? 'This version checks keys. The override no longer unlocks anything here.'
        : 'Product keys aren\'t on sale yet, so the override keeps everything unlocked. Turn it off to see what a family without a key sees.'),
      st.override_changeable
        ? h('label', { class: 'row' },
          h('input', { type: 'checkbox', checked: st.override !== 'off', onchange: async (e) => {
            if (await guard(() => apiRaw('/api/licence/override', { mode: e.target.checked ? 'auto' : 'off' }))) redraw();
          } }),
          st.override === 'on' ? 'Unlocked for development' : 'Unlock everything until keys go on sale')
        : h('p', { class: 'small' }, `Set by KINSHELF_LICENCE_OVERRIDE=${st.override} on this computer.`)));
};

// Something the Viewer can't do: ask for a key, then the family member tries again.
function needKey(message) {
  if (document.querySelector('.modal.licence-needed')) return;
  const field = keyField();
  const st = LIC.status || {};
  modal('Organizing needs a product key', h('div', {},
    h('p', {}, message || 'Looking, searching and playing stay free. A key unlocks naming faces, tags, dates, clean-up and importing.'),
    field,
    st.buy_url ? h('p', { class: 'small' }, h('a', { href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key'), ' · ',
      h('a', { href: st.keys_page, target: '_blank', rel: 'noopener' }, 'Lost your key?')) : null),
  (close) => [
    h('button', { onclick: close }, 'Not now'),
    h('button', { class: 'primary', onclick: () => saveKey(field, (s) => { if (s.unlocked) { close(); toast('Unlocked. Try that again.'); } }) }, 'Save key'),
  ], 'licence-needed');
}
window.needKey = needKey;

// every request: a "needs a key" answer opens the key dialog
(() => {
  const raw = window.apiRaw;
  if (typeof raw !== 'function') return;
  window.apiRaw = async (path, body) => {
    try { return await raw(path, body); } catch (e) {
      if (e && e.status === 402) { licenceStatus(); needKey(); }
      throw e;
    }
  };
})();
