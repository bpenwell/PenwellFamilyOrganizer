'use strict';
/* Product key (licensing.py): the free Viewer looks, searches and plays; organizing needs a key.
   Manage › Product key shows the key and the admin override; a drive without a key asks for one or the free version; anything the Viewer can't do opens the key dialog. */

const LIC = { status: null };

function setLicence(st) { LIC.status = st; drawFreeBadge(); return st; }
async function licenceStatus() {
  return setLicence(await apiRaw('/api/licence').catch(() => null));
}

// The free version says so in the top bar, on every page, with the way to a key. Nothing there once there's a key.
function drawFreeBadge() {
  const st = LIC.status;
  document.querySelectorAll('.free-badge').forEach((b) => { b.hidden = !st || st.unlocked; });
}
function openUnlock() {
  if (typeof closeViewerQuiet === 'function') closeViewerQuiet();
  S.view = 'manage'; S.tool = 'licence'; renderView();
}
window.freeBadge = () => {
  const b = h('button', { class: 'free-badge', hidden: true, title: 'You\'re using the free version. See what a key adds, or enter yours.', onclick: openUnlock }, 'Unlock everything');
  licenceStatus();  // asked each time a drive opens: the key can be on the drive
  return b;
};

window.licenceCardStatus = () => {
  const st = LIC.status;
  if (!st) {
    licenceStatus().then(() => { const el = document.querySelector('[data-tool="licence"] .tool-status'); if (el) el.textContent = window.licenceCardStatus(); });
    return '';
  }
  if (st.level === 'licensed') return `${String(st.key.tier).replace(/^./, (c) => c.toUpperCase())} key`;
  if (st.level === 'admin') return st.key_problem ? 'Your key needs a look' : 'Everything unlocked';
  return 'Free version';
};

// what anyone can do, and what a key adds: the same two sentences wherever it comes up
const CAN_LOOK = 'Without a key you can look, search, play home videos, name three family members or friends and copy the whole drive for family.';
const NEEDS_KEY = 'You need a key to add or change things, such as bringing in photos from your phone, adding more names and writing stories.';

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
    setLicence(st);
    if (st.keys_on_sale && !st.unlocked) { field.say(st.key_problem || 'This key doesn\'t work.'); return; }
    thankForKey(st);
    if (after) after(st);
  } catch (e) { field.say(e.message); }
}
// a key is one line, so Enter saves it (its box is tall because a key is long)
function saveKeyButton(field, after) {
  const btn = h('button', { class: 'primary', onclick: () => busy(btn, 'Checking…', () => saveKey(field, after)) }, 'Save key');
  enterPresses(btn, field.input);
  return btn;
}
function thankForKey(st) {
  toast(st.level !== 'licensed' ? 'Key saved.'
      : st.key_on_drive ? 'Thank you! Your key is saved on this drive, for your other computer too.'
        : st.drive_open ? 'Thank you! Your key is saved on this computer. It couldn\'t be saved on the drive.'
          : 'Thank you! Your key is saved on this computer.');
}

// The key is known and fine, but on as many computers as it covers: all that's left is to move it here.
const keyElsewhere = (st) => !!(st.keys_page && st.key && st.key.full && st.key.email);

// Two ways to unlock: the buyer's email, which they approve, or the key itself. One box, wherever a key is asked for.
// A key that only has to move here needs neither: one button, to the email the key belongs to. `other`: what "Use a different key" does there.
function unlockWays(st, after, other) {
  const box = h('div', { class: 'unlock-ways' });
  let timer = null;
  const paste = () => {
    const field = keyField();
    return [field, h('div', { class: 'row' }, saveKeyButton(field, after), lostLink(st)),
      h('p', { class: 'muted small' }, 'It\'s on your keys page on our website. You only paste it once.')];
  };
  const form = (msg) => {
    clearTimeout(timer);
    const buyer = h('input', { type: 'email', class: 'uw-buyer', autocomplete: 'email', placeholder: 'name@example.com', 'aria-label': 'Email your key belongs to' });
    const buyerLabel = h('label', { class: 'small' }), how = h('span', { class: 'muted small' });
    const mine = h('input', { type: 'email', class: 'uw-mine', autocomplete: 'off', placeholder: 'you@example.com', 'aria-label': 'Your own email' });
    const mineBox = h('div', { hidden: true }, h('label', { class: 'small' }, 'Your own email'), mine,
      h('p', { class: 'muted small' }, 'This works if they have the Family plan, which has keys to give.'));
    const relative = h('input', { type: 'checkbox', class: 'uw-relative', onchange: () => { words(); if (relative.checked) mine.focus(); } });
    // someone who was sent a key uses their own email, like a buyer; only a relative without one needs the buyer's
    const words = () => {
      const r = relative.checked;
      mineBox.hidden = !r;
      put(buyerLabel, r ? 'Their email (whoever bought it)' : 'Your email (the one your key was sent to)');
      buyer.setAttribute('aria-label', buyerLabel.textContent);
      put(go, r ? 'Email them' : 'Email me a link');
      put(how, r ? 'They get an email and press Approve.' : 'Open the link in the email, then press Approve.');
    };
    const says = h('p', { class: 'licence-says bad small', role: 'alert', hidden: !msg }, msg || '');
    const go = h('button', { class: 'primary', type: 'submit' });
    words();
    put(box, h('form', { novalidate: true, onsubmit: async (e) => {
      e.preventDefault();
      if (relative.checked && !mine.value.trim()) { put(says, 'Type your own email too.'); says.hidden = false; mine.focus(); return; }
      go.disabled = true;
      try { waiting(await apiRaw('/api/licence/ask', { email: buyer.value, mine: relative.checked ? mine.value : '' })); }
      catch (err) { put(says, err.message); says.hidden = false; go.disabled = false; }
    } },
    buyerLabel, buyer,
    h('label', { class: 'small uw-check' }, relative, ' I don\'t have a key yet, but someone in my family bought one'), mineBox, says,
    h('div', { class: 'row' }, go, how)),
    h('details', { class: 'uw-paste' }, h('summary', {}, 'Paste the key instead'), paste()));
  };
  const different = other || (() => form());
  const move = (msg) => {
    clearTimeout(timer);
    const says = h('p', { class: 'licence-says bad small', role: 'alert', hidden: !msg }, msg || '');
    const go = h('button', { class: 'primary', onclick: async () => {
      go.disabled = true;
      try { waiting(await apiRaw('/api/licence/ask', { email: st.key.email, mine: '' })); }
      catch (err) { put(says, err.message); says.hidden = false; go.disabled = false; }
    } }, 'Email me a link');
    put(box, h('div', { class: 'row' }, go, h('span', { class: 'muted small' }, `We'll send it to ${st.key.email}.`)), says,
      h('p', {}, h('button', { class: 'link uw-other', onclick: different }, 'Use a different key')));
  };
  const start = keyElsewhere(st) ? move : form;
  const waiting = (a) => {
    const theirs = a.mine && a.mine !== a.email;
    const moving = start === move && !a.mine && a.email === st.key.email;
    put(box, h('div', { class: 'uw-waiting', role: 'status' },
      h('h3', {}, theirs ? 'Ask them to check their email' : 'Check your email'),
      h('p', {}, theirs ? 'They open ' : 'Open ', h('b', {}, 'Unlock Hand-Down Drive?'), ', sent to ', h('b', {}, a.email), theirs ? '. They click the link in it, then press ' : '. Click the link in it, then press ',
        moving ? [h('b', {}, 'Replace'), ' next to the computer you no longer use.'] : [h('b', {}, 'Approve'), '.']),
      h('p', {}, 'Leave this open. The app unlocks by itself.'),
      h('p', { class: 'muted small' }, moving ? 'No email? Look in spam.' : 'No email? Look in spam. If it isn\'t there, no key belongs to that email.'),
      h('button', { onclick: async () => {
        clearTimeout(timer);
        await apiRaw('/api/licence/ask/cancel', {}).catch(() => {});
        if (moving) different(); else form();
      } }, moving ? 'Use a different key' : 'Use a different email')));
    const look = async () => {
      if (!box.isConnected) return;  // the dialog closed: opening one again carries on
      const r = await apiRaw('/api/licence/ask').catch(() => null);
      if (!box.isConnected || !box.querySelector('.uw-waiting')) return;
      if (r && r.state === 'yes') { setLicence(r.licence); thankForKey(r.licence); if (after) after(r.licence); return; }
      if (r && r.state === 'no') { start('They said no, so nothing was unlocked.'); return; }
      if (r && r.state !== 'waiting') { start('Nobody approved it in time. You can ask again.'); return; }
      timer = setTimeout(look, 4000);
    };
    timer = setTimeout(look, 4000);
  };
  if (!st.keys_page) { put(box, paste()); return box; }  // no website to ask
  start();
  apiRaw('/api/licence/ask').then((r) => {
    if (r.state === 'yes') { setLicence(r.licence); thankForKey(r.licence); if (after) after(r.licence); } else if (r.state === 'waiting') waiting(r);
  }).catch(() => {});
  return box;
}

// The key itself is only ever shown when asked for: it's long, means nothing to read, and works for whoever has it.
function showKey(...more) {
  const text = h('div', { class: 'licence-key-text', tabindex: 0, 'aria-label': 'Your product key', hidden: true });
  const says = h('span', { class: 'small muted', role: 'status' });
  const get = async () => { const r = await guard(() => apiRaw('/api/licence/key')); return r && r.key; };
  const open = (key) => { put(text, key || ''); text.hidden = !key; put(show, key ? 'Hide my key' : 'Show my key'); show.setAttribute('aria-expanded', String(!!key)); };
  const show = h('button', { 'aria-expanded': 'false', onclick: async () => {
    put(says, '');
    if (!text.hidden) { open(''); return; }
    const key = await get();
    if (key) open(key);
  } }, 'Show my key');
  const copy = h('button', { onclick: async () => {
    const key = await get();
    if (!key) return;
    try { await navigator.clipboard.writeText(key); put(says, 'Copied'); } catch (e) {  // the clipboard is refused: ready for Ctrl+C
      open(key);
      getSelection().selectAllChildren(text);
      put(says, 'Press Ctrl+C to copy it.');
    }
  } }, 'Copy my key');
  return h('div', {}, h('div', { class: 'row' }, show, copy, more, says), text);
}

const keyPlan = (k) => `${String(k.tier || '').replace(/^./, (c) => c.toUpperCase())} key`;
const buyLink = (st, cls) => (st.buy_url ? h('a', { class: cls || null, href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key') : null);
const lostLink = (st) => (st.keys_page ? h('a', { href: st.keys_page, target: '_blank', rel: 'noopener' }, 'Lost your key?') : null);

// Manage in the free Viewer: say so once, up front, with the way to a key (manage.js draws it over Next up)
window.viewerNote = () => {
  const st = LIC.status;
  if (!st || st.unlocked) return null;
  if (keyElsewhere(st)) {
    return h('section', { class: 'panel viewer-note' }, h('div', {}, st.key_problem),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: openUnlock }, 'Move my key here')));
  }
  return h('section', { class: 'panel viewer-note' },
    h('div', {}, h('b', {}, CAN_LOOK), ` ${NEEDS_KEY}`),
    st.key_problem ? h('p', { class: 'warn small' }, st.key_problem) : null,
    h('div', { class: 'row' }, h('button', { class: 'primary', onclick: openUnlock }, 'See what a key adds')));
};

window.licencePanel = async (box) => {
  put(box, h('p', { class: 'muted' }, 'Loading…'));
  const st = await licenceStatus();
  if (!st) { put(box, h('p', {}, 'Couldn\'t check your key. Open this page again in a moment.')); return; }
  const redraw = () => window.licencePanel(box);
  if (st.level === 'viewer' && st.keys_on_sale) { unlockPage(box, st); return; }
  const k = st.key;
  const ok = st.level === 'licensed';
  const field = keyField();
  const enter = [field, h('div', { class: 'row' }, saveKeyButton(field, redraw), ok ? null : buyLink(st), lostLink(st))];
  const saved = st.key_on_drive ? withIcon('check', 'Saved on this drive')
    : st.drive_open ? ['Saved on this computer only. ', h('button', { class: 'link licence-to-drive', onclick: async () => { if (await keepOnDrive()) redraw(); } }, 'Keep it on this drive too')]
      : 'Saved on this computer';
  const remove = st.has_key ? h('button', { onclick: () => removeKey(redraw) }, 'Remove key') : null;
  put(box, h('h2', {}, 'Product key'),
    h('p', { class: 'licence-level licence-' + st.level }, h('b', {}, ok ? withIcon('check', 'Everything is unlocked') : st.why)),
    k ? h('div', { class: 'licence-key' },
      h('div', {}, `${keyPlan(k)} for ${k.email}${k.role === 'family' && k.by ? `, from ${k.by}` : ''}, since ${fmtDate(k.issued)}`),
      h('div', { class: 'small muted' }, `Works on ${plural(k.pcs || 2, 'computer')} of yours, with any drives and any photos.`),
      h('div', { class: 'small' }, saved),
      showKey(remove)) : null,
    window.accountLine(),
    ok ? null : h('p', { class: 'muted small' }, st.unlocked ? 'Bought a key? Enter it here so it\'s ready when a later version asks for it.' : NEEDS_KEY),
    st.key_problem ? h('p', { class: 'warn small' }, st.key_problem) : null,
    ok ? h('div', { class: 'licence-more' },
      h('h3', {}, 'Another drive or computer'),
      st.keys_page ? h('p', { class: 'small' }, st.key_on_computer ? 'On another computer, type ' : 'For a different drive, or on another computer, type ', h('b', {}, k.email), ' when the app asks for a key, then click the link we email you.') : null,
      h('p', { class: 'small' }, 'Copies you hand down carry the photos, not your key.'))
      : [h('label', { class: 'small' }, st.has_key ? 'Replace the key' : 'Enter your key'), enter, k ? null : remove],
    ok ? h('details', { class: 'licence-replace' }, h('summary', {}, 'Use a different key'), enter) : null,
    // once keys are on sale this switch does nothing, and a buyer would take "the owner" for themselves
    (st.keys_on_sale && st.override !== 'on') || st.level === 'licensed' ? null : h('details', { class: 'licence-admin', open: st.override === 'off' || null },
      h('summary', {}, 'For the maker of Hand-Down Drive'),
      h('p', { class: 'small muted' }, st.keys_on_sale
        ? 'This version checks keys. This switch no longer unlocks anything here.'
        : 'You can leave this alone. It keeps everything unlocked; turning it off shows what a family without a key will see in a later version.'),
      st.override_changeable
        ? h('label', { class: 'row' },
          h('input', { type: 'checkbox', checked: st.override !== 'off', onchange: async (e) => {
            if (await guard(() => apiRaw('/api/licence/override', { mode: e.target.checked ? 'auto' : 'off' }))) redraw();
          } }),
          st.override === 'on' ? 'Unlocked for development' : 'Keep everything unlocked')
        : h('p', { class: 'small' }, `Set by KINSHELF_LICENCE_OVERRIDE=${st.override} on this computer.`)));
};

function removeKey(after) {
  const st0 = LIC.status || {};
  modal('Remove the key?', h('p', {}, (st0.key_on_drive ? 'It comes off this drive and this computer. ' : 'It comes off this computer. ')
    + (st0.keys_on_sale ? 'You can\'t add or change things until you enter a key again. ' : '') + 'Everything you\'ve named, tagged and fixed stays. Your key still works, and you can enter it again any time.'),
    (close) => [h('button', { onclick: close }, 'Keep it'),
      h('button', { class: 'primary', onclick: async () => {
        const st = await guard(() => apiRaw('/api/licence/remove', {}));
        if (!st) return;
        setLicence(st);
        close();
        after();
      } }, 'Remove key')], 'click-only');
}

async function keepOnDrive() {
  const st = await guard(() => apiRaw('/api/licence/drive', {}));
  if (!st) return false;
  setLicence(st);
  toast('Your key is saved on this drive too.');
  return true;
}

// Opening a drive that has no key on it: ask once each time the app opens, until there's one. While nothing needs a key
// yet, they can also say to stop.
const keyAsked = new Set();
window.askForKey = async () => {
  const id = S.lib && S.lib.id;
  const off = `keyAsk.${id}`;
  if (!id || keyAsked.has(id)) return;
  keyAsked.add(id);
  const st = await licenceStatus();
  if (!st) { keyAsked.delete(id); return; }
  // "Don't ask again" is from before keys were needed. It still stops the other two questions, never this one.
  const choose = st.ask === 'key' && st.keys_on_sale;
  if (!st.ask || (!choose && PREF.get(off, false))) return;
  // nothing here yet and nothing asks for a key: the first screen comes first, and this waits for some photos
  if (!st.keys_on_sale && emptyLibrary()) { keyAsked.delete(id); return; }
  const here = () => S.lib && S.lib.id === id;
  while (here() && document.querySelector('.modal-bg, .viewer')) await new Promise((r) => setTimeout(r, 1000));  // one thing at a time
  if (!here()) { keyAsked.delete(id); return; }
  const never = (close) => h('button', { class: 'link', onclick: () => {
    PREF.set(off, true); close(); toast('OK. You can enter a key any time: Manage, then Settings and help, then Product key.');
  } }, 'Don\'t ask again');
  if (st.ask === 'drive') {
    modal('Keep your key on this drive?', h('p', {}, 'Your key is only on this computer. Keep it on the drive too, and your other computer has it as well.'),
      (close) => [never(close), h('button', { onclick: close }, 'Not now'),
        h('button', { class: 'primary', onclick: async () => { if (await keepOnDrive()) close(); } }, 'Keep it on the drive')], 'licence-ask');
    return;
  }
  if (choose) { if (!window.justSignedIn || keyElsewhere(st)) chooseVersion(st); return; }
  const field = keyField();
  modal('Enter your product key', h('div', {},
    st.key_problem ? h('p', { class: 'warn' }, st.key_problem) : null,
    h('p', {}, 'Paste it once. It\'s kept on this drive, so it\'s there when you plug the drive into your other computer.'),
    h('p', { class: 'muted small' }, 'No key? Press Not now. This version works without one.'),
    field,
    st.buy_url ? h('p', { class: 'row' }, buyLink(st), lostLink(st)) : null),
  (close) => [never(close), h('button', { onclick: close }, 'Not now'),
    saveKeyButton(field, () => { close(); redrawLocked(); })], 'licence-ask');
};
// pages that say what's locked draw themselves again once there's a key; the others keep what was picked or typed
function redrawLocked() {
  if ((S.view === 'manage' && [null, 'licence', 'tagging', 'phones'].includes(S.tool)) || document.querySelector('.first-photos')) renderView();
}

// A key is needed and this drive has none: enter it, or go on with the free version, which says what it does and doesn't do.
const FREE_CAN = ['Look through, search and play everything', 'Find family and friends, and name three of them', 'Copy the whole drive for family'];
const KEY_ADDS = ['Bring in photos from your phone', 'Name everyone', 'Add stories, tags and dates, by hand or with AI', 'Clear out duplicates and blurry photos'];
function chooseVersion(st) {
  const list = (cls, items) => h('ul', { class: cls }, items.map((t) => h('li', {}, t)));
  let shut = () => {};
  const body = h('div', {},
    st.key_problem ? h('p', { class: 'warn' }, st.key_problem) : null,
    h('p', {}, 'Everything already on this drive stays, with or without a key.'),
    h('div', { class: 'version-choice' },
      h('section', { class: 'with-key' }, h('h3', {}, 'With your key'), list('adds', KEY_ADDS),
        unlockWays(st, () => { shut(); redrawLocked(); }), st.buy_url && !keyElsewhere(st) ? h('p', { class: 'small' }, 'No key yet? ', buyLink(st)) : null),
      h('section', { class: 'for-free' }, h('h3', {}, 'Free version'), list('can', FREE_CAN),
        h('button', { class: 'go-free', onclick: () => shut() }, 'Use the free version'))));
  shut = modal(keyElsewhere(st) ? 'Move your key to this computer?' : 'Do you have a product key?', body, () => [], 'licence-ask licence-choice sticky');
}

// ---- Unlock everything: what Manage › Product key is while there's no key
// what each locked request was for, to name it in the dialog
const FEATURE_OF = [
  [/^\/api\/phones/, 'Bring in photos from your phone'],
  [/^\/api\/(faces|people)/, 'Name everyone in your photos'],
  [/^\/api\/stories/, 'Write down the stories'],
  [/^\/api\/(ai|claude|review)/, 'Let AI help with tags'],
  [/^\/api\/(delete|duplicates|archive|blurry|screenshots|thumbnails)/, 'Archive and delete photos'],
  [/^\/api\/transcribe/, 'Search what was said in videos'],
  [/^\/api\/vault/, 'Hide private photos'],
  [/^\/api\/reorganize/, 'Sort photos into folders'],
  [/^\/api\/(crop|rotate|sharpen)/, 'Crop, turn and sharpen photos'],
];
// [what, without a key, with one]
const COMPARE = [
  ['Look through, search and play everything', true, true],
  ['Copy the whole drive for family', true, true],
  ['Name family and friends', '3 names', 'Everyone'],
  ['Bring in photos from your phone', false, true],
  ['Add stories, tags and dates', false, true],
  ['Get help with tags from AI', false, true],
  ['Clear out duplicates and blurry photos', false, true],
  ['Search what was said in home videos', false, true],
  ['Crop, sharpen and hide photos', false, true],
];
// what's waiting on this drive, in its own numbers; only things the app has really found
function waitingFor(m) {
  const n = (v) => Number(v || 0).toLocaleString();
  return [[m.faces_groups, `${n(m.faces_groups)} ${m.faces_groups === 1 ? 'group' : 'groups'} to name`],
    [m.dupes, `${n(m.dupes)} extra ${m.dupes === 1 ? 'copy' : 'copies'} to clear out`],
    [m.blurry, `${n(m.blurry)} blurry ${m.blurry === 1 ? 'photo' : 'photos'} to check`],
    [m.speech && m.speech.videos, `${m.speech ? window.speechHours(m.speech.hours) : ''} of home videos to search by what was said`]].filter(([c]) => c > 0).map(([, t]) => t);
}
function unlockPage(box, st) {
  const waiting = h('div', { class: 'unlock-waiting', hidden: true });
  const plans = h('div', { class: 'unlock-plans' });
  const buy = h('div', { class: 'row unlock-buy' }, buyLink(st, 'as-button'));
  const cell = (v) => h('td', {}, v === true ? h('span', { class: 'yes', role: 'img', 'aria-label': 'Yes' }, icon('check')) : v || h('span', { class: 'muted', 'aria-label': 'No' }, '–'));
  const get = h('section', { class: 'panel' }, h('h3', {}, 'Get a key'), plans, buy,
    h('p', { class: 'muted small' }, 'Your key is kept on this drive, so your other computer has it too.'));
  const have = h('section', { class: 'panel licence-viewer' }, h('h3', {}, keyElsewhere(st) ? 'Move your key here' : 'Already bought?'), unlockWays(st, () => window.licencePanel(box)),
    st.has_key ? h('button', { onclick: () => removeKey(() => window.licencePanel(box)) }, 'Remove key') : null, window.accountLine());
  put(box, h('div', { class: 'unlock-page' },
    h('h2', {}, 'Unlock everything'),
    h('p', { class: 'unlock-lead' }, 'Name everyone and write down the stories while someone still remembers them. You pay once, with no monthly bill.'),
    st.key_problem ? h('p', { class: 'warn' }, st.key_problem) : null,
    waiting,
    h('div', { class: 'unlock-cols' },
      h('section', { class: 'panel' },
        h('table', { class: 'unlock-table' },
          h('thead', {}, h('tr', {}, h('th', {}, ''), h('th', {}, 'Free version'), h('th', {}, 'With a key'))),
          h('tbody', {}, COMPARE.map(([what, free, all]) => h('tr', {}, h('th', { scope: 'row' }, what), cell(free), cell(all))))),
        h('p', { class: 'muted small' }, 'Everything already on this drive stays, with or without a key.')),
      h('div', { class: 'unlock-side' },
        keyElsewhere(st) ? [have, get] : [get, have]))));
  apiRaw('/api/manage').then((m) => {
    const w = waitingFor(m);
    if (!w.length) return;
    put(waiting, h('b', {}, 'Waiting on this drive: '), w.map((t) => h('span', { class: 'unlock-chip' }, t)));
    waiting.hidden = false;
  }).catch(() => {});
  apiRaw('/api/licence/shop').then((shop) => {
    put(plans, shop.plans.map((p) => h('div', { class: 'unlock-plan' }, h('b', {}, p.name), h('span', { class: 'price' }, p.price), h('span', { class: 'muted small' }, p.blurb))));
    // not on sale yet: say so here, not after they've pressed
    if (shop.open === false && st.buy_url) {
      put(buy, h('p', {}, 'Keys aren\'t on sale yet.'), h('a', { class: 'as-button', href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Tell me when they are'));
    }
  }).catch(() => {});
}

// Something the Viewer can't do: ask for a key, then the family member tries again.
let needingKey = false;
async function needKey(why, path, different) {
  if (needingKey || document.querySelector('.modal.licence-needed')) return;
  needingKey = true;  // fresh every time: it says whether there's a key here that stopped working, and where to get one
  const st = (await licenceStatus()) || {};
  needingKey = false;
  const what = FEATURE_OF.find(([re]) => re.test(path || ''));
  let shut = () => {};
  const unlocked = () => {
    shut();
    toast('Unlocked, thank you! Now press the same button again.');
    redrawLocked();
  };
  const kept = h('p', { class: 'muted small uw-before' }, 'What you typed is still there when you close this.');
  const moving = keyElsewhere(st) && !different;
  // once the email is on its way, only what to do with it is left on the screen (`uw-before` in look.css)
  const body = moving
    ? h('div', {}, h('p', { class: 'uw-before' }, st.key_problem), unlockWays(st, unlocked, () => { shut(); needKey(why, path, true); }))
    : h('div', {},
      h('div', { class: 'uw-before' },
        st.key_problem && !different ? h('p', { class: 'warn' }, st.key_problem) : null,
        /^You've given three/.test(why || '') ? h('p', {}, why) : h('p', {}, NEEDS_KEY),
        h('p', { class: 'row' }, h('button', { class: 'see-all', onclick: () => { shut(); openUnlock(); } }, 'See everything a key adds'), buyLink(st)),
        h('h3', { class: 'licence-have' }, 'Already have a key?')),
      unlockWays(different ? { ...st, key: null } : st, unlocked));
  add(body, kept);
  shut = modal(moving ? 'Move your key to this computer?' : what ? `${what[1]} with a key` : 'This needs a product key', body,
    (close) => [h('button', { onclick: close }, 'Not now')], 'licence-needed');
}
window.needKey = needKey;

// every request: a "needs a key" answer opens the key dialog
(() => {
  const raw = window.apiRaw;
  if (typeof raw !== 'function') return;
  window.apiRaw = async (...args) => {
    try { return await raw(...args); } catch (e) {
      if (e && e.status === 402) needKey(e.message, args[0]);
      throw e;
    }
  };
})();
