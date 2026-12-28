'use strict';
/* Import › From phone: the phones that are signed in with Immich, each with a sign-in of its own (phonelogins.py). The list is on the page before
   anything is sent and at its foot during an import, so a second phone can be added while the first one sends. */

// What a phone is doing: the same state all the while it sends (`Immich.status`), so the line never jumps between two photos
const phDoing = (p) => ['icloud', 'idle'].includes(p.why) && !['sending', 'out', 'moved'].includes(p.state) ? p.why : p.state;
const phState = (p) => ({ sending: 'Sending', paused: 'Paused', here: 'Connected', icloud: 'Waiting for photos kept in iCloud', idle: 'Immich is open, but not sending', away: 'Seems to be on mobile data', out: 'Signed out',
  moved: 'Sign in again: this computer has a new address' }[phDoing(p)] || (p.ago == null ? 'Not connected' : `Last connected ${phAgo(p.ago)}`));
const phAgo = (s) => s < 90 ? 'a moment ago' : s < 5400 ? `${Math.round(s / 60)} minutes ago` : s < 129600 ? `${plural(Math.round(s / 3600), 'hour')} ago` : `${plural(Math.round(s / 86400), 'day')} ago`;
const phOf = (w, device) => ((w.immich || {}).phones || []).find((p) => p.name === device);

// Why a phone sends nothing, when that can be told: { title, text, tip }. null: nobody knows, open Immich again
function phWhy(device, w) {
  const p = phOf(w, device), who = device || 'Your phone';
  if (p && p.why === 'away') {
    const net = phNetName(w);
    return { title: `${who} seems to be on mobile data`, text: `Put it back on ${net || 'the same Wi-Fi as this computer'}, then open Immich.`,
      tip: 'It was on this Wi-Fi a moment ago and doesn\'t answer any more. 5G or LTE at the top of its screen means it isn\'t on Wi-Fi.' };
  }
  if (p && p.why === 'icloud') {
    return { title: `${who} seems to be waiting for photos kept in iCloud`, text: 'Free up space on the phone and keep Immich open.',
      tip: 'Older photos can be only in iCloud. The phone downloads each one before it sends it.' };
  }
  if (p && p.why === 'idle') {
    return { title: `Immich on ${device || 'your phone'} has stopped sending`, text: 'More photos to send? Go to the phone\'s home screen, then open Immich again.',
      tip: 'Immich is open, but nothing is coming in. It only sends the photos it had ready when it started. Opening it again sends the rest. In Immich, Remainder shows how many are left.' };
  }
  return null;
}

// What to type into Immich, and a code that opens the same on the phone with buttons to copy. `im` is the import's `immich`, `one` a phone that signs in again
function phSignIn() {
  let password = '', timer = null, saved = '';
  const say = (label) => { const v = h('code', { class: 'ph-type' }, '\u00a0'); return [h('div', { class: 'small muted' }, label), v]; };
  const url = say('Server Endpoint URL'), email = say('Email'), pass = say('Password');
  const name = h('input', { type: 'text', class: 'ph-whose', maxlength: 40, placeholder: 'For example, Mom', autocomplete: 'off', spellcheck: 'false' });
  const byName = h('b'), also = h('div', { class: 'small muted ph-home-url', hidden: true }, 'To stay signed in on other computers with this drive, type ', byName, ' instead.');
  const whose = h('label', { class: 'ph-whose-row' }, h('span', {}, 'Whose phone?'), name);
  const qr = h('img', { class: 'ph-in-qr', alt: 'QR code to open this sign-in on the phone', width: 132, height: 132 });
  const save = async () => {
    clearTimeout(timer);
    if (name.value.trim() === saved) return;
    saved = name.value.trim();
    const w = await api('/api/phones/wifi/immich/name', { id: '', name: saved }).catch(() => null);
    if (w && w.immich && w.immich.password === password) setText(email[1], w.immich.email);
  };
  name.oninput = () => { clearTimeout(timer); timer = setTimeout(save, 500); };
  name.onchange = save;
  name.onkeydown = (e) => { if (e.key === 'Enter') { e.stopPropagation(); save(); } };
  const el = h('div', { class: 'ph-sign-in' }, whose, h('b', { class: 'ph-type-head' }, 'Sign in to Immich'), url, also, email, pass,
    h('div', { class: 'ph-in-code' }, qr, h('div', { class: 'small muted' }, 'Or scan to copy them')));
  return { el, name, draw(im, one) {
    const x = one || im;
    if (!x.password) return;
    whose.hidden = !!one;
    also.hidden = !im.home_url;
    setText(byName, im.home_url || '');
    if (x.password !== password) {
      password = x.password;
      qr.src = `/api/phones/qr.svg?in=${password}`;
      if (!one) { saved = im.name || ''; name.value = saved; }
    }
    for (const [v, t] of [[url[1], im.url], [email[1], x.email], [pass[1], x.password]]) setText(v, t);
  } };
}

// Add a phone, or sign one in again: over the page, so it works while another phone is sending
function phAddPhone(again) {
  const form = phSignIn();
  const status = h('div', { class: 'ph-wifi-status', role: 'status' }, phWaiting());
  let open = true, known = null;
  const close = modal(again ? `Sign in ${again.name} again` : 'Add another phone',
    h('div', { class: 'ph-add' }, h('p', { class: 'muted' }, again ? 'The phone that used this sign-in before is signed out once this one is in.' : 'Every phone gets its own sign-in.'), form.el, status),
    (done) => [h('button', { onclick: done }, 'Close')], 'click-only', () => { open = false; });
  const look = async () => {
    if (!open) return;
    const w = await api('/api/phones/wifi').catch(() => null);
    if (!open) return;
    if (w && !w.on) { close(); return; }
    if (w && w.immich) {
      const list = w.immich.phones;
      const one = again && list.find((p) => p.id === again.id);
      const come = again ? (one && !one.password ? one : null) : known && list.find((p) => !known.includes(p.id));
      if (come && form.el.isConnected) {
        put(form.el);
        put(status, h('div', { class: 'ph-connected' }, h('span', {}, h('b', {}, withIcon('check', `${come.name} is signed in.`)), ' Choose albums in Immich and turn on Enable Backup. Then go to the home screen and open Immich again.')));
        return;
      }
      known = known || list.map((p) => p.id);
      form.draw(w.immich, one);
    }
    setTimeout(look, 1500);
  };
  const first = again ? api('/api/phones/wifi/immich/again', { id: again.id }) : Promise.resolve();
  first.then(look, (e) => { toast(e.message); close(); });
}

function phNamePhone(p, redraw) {
  const name = h('input', { type: 'text', class: 'ph-whose', maxlength: 40, value: p.named ? p.name : '', placeholder: 'For example, Mom', autocomplete: 'off' });
  modal('Whose phone is this?', h('div', {}, name, h('p', { class: 'small muted' }, 'New photos from it get this name as a tag.')),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'primary', onclick: async () => {
      if (!name.value.trim()) return;
      const w = await guard(() => api('/api/phones/wifi/immich/name', { id: p.id, name: name.value }));
      if (w) { close(); redraw(w); }
    } }, 'Save')]);
}

function phRemovePhone(p, redraw) {
  modal(`Remove ${p.name}?`, h('p', {}, 'It can\'t send photos here until you add it again. Photos that came from it stay on your drive.'),
    (close) => [h('button', { onclick: close }, 'Cancel'), h('button', { class: 'danger', onclick: async () => {
      const w = await guard(() => api('/api/phones/wifi/immich/remove', { id: p.id }));
      if (w) { close(); redraw(w); }
    } }, 'Remove')], 'click-only');
}

// Photos that are on the drive don't have to be sent: how far the app is with finding them (knownsums.py). null: nothing to say
function phKnown(im) {
  const k = im.known || {};
  if (['working', 'waiting', 'paused'].includes(k.state)) {
    const how = k.state === 'paused' ? 'paused' : [k.percent ? `${k.percent}%` : '', k.state === 'working' && k.eta != null ? fmtEta(k.eta) : ''].filter(Boolean).join(', ');
    return { text: `Finding photos your phone can skip${how ? `: ${how}` : ''}`, tip: 'These are on your drive already. Turn on Enable Backup when this is done, or Immich sends some of them again.' };
  }
  return k.untold ? { text: 'Close Immich on your phone and open it again. Then it skips the photos your drive already has.', now: true } : null;
}

// Redrawn only when something on it changed, so nothing moves under the pointer. `counts`: how many ever came from each phone, left out while
// photos come in and on the finish screen, where the big line counts them
function phPhoneList(host, w, redraw, counts = false) {
  const list = (w.immich || {}).phones || [];
  const known = phKnown(w.immich || {});
  const key = JSON.stringify([known, list.map((p) => [p.id, p.name, p.named, phState(p), counts && p.sent])]);
  if (host.dataset.key === key) return;
  host.dataset.key = key;
  put(host, h('b', { class: 'ph-type-head' }, list.length > 1 ? 'Your phones' : 'Your phone'),
    h('ul', { class: 'ph-phones' }, list.map((p) => h('li', { 'data-state': phDoing(p) },
      h('div', { class: 'ph-phone-row' }, h('b', {}, p.name), h('span', { class: 'small ph-phone-state' }, h('i', { 'aria-hidden': 'true' }), h('span', {}, phState(p))),
        counts && p.sent ? h('span', { class: 'small muted ph-phone-sent' }, `${plural(p.sent, 'photo')} saved`) : null),
      h('div', { class: 'ph-phone-do small' }, h('button', { class: 'link', onclick: () => phNamePhone(p, redraw) }, p.named ? 'Rename' : 'Name it'),
        h('button', { class: 'link', onclick: () => phAddPhone(p) }, 'Sign in again'), h('button', { class: 'link', onclick: () => phRemovePhone(p, redraw) }, 'Remove'))))),
    known ? h('div', { class: 'ph-known small' + (known.now ? ' now' : ''), role: 'status' }, known.text, known.tip ? [' ', infoTip(known.tip)] : null) : null,
    h('button', { class: 'ph-add-phone', onclick: () => phAddPhone() }, 'Add another phone'));
}
