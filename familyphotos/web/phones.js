'use strict';
/* Import from phone (phones.py): copy new photos and videos off an iPhone, Android phone, camera or memory card,
   by cable or over Wi-Fi. Only what isn't in the library yet is copied, nothing is deleted from the phone, and
   afterwards the new photos can be filed with Sort into folders. */

const PH = { mode: null, tab: null, source: null, timer: null, wifiTimer: null, seq: 0, info: null,
  running: new Set(), told: { url: '', added: 0 }, away: null, sample: [] };

window.phonesCardStatus = () => 'Over Wi-Fi, or from a memory card';

// from anywhere: the header button, the search home, the Manage card
window.openPhones = function openPhones() {
  closeViewerQuiet();
  S.view = 'manage';
  S.tool = 'phones';
  renderView();
};

function phStop() {
  clearTimeout(PH.timer); PH.timer = null;
  clearTimeout(PH.wifiTimer); PH.wifiTimer = null;
}

// An import goes on while the family uses the rest of the app: the bottom bar (app.js) shows it and calls this with
// the running jobs. When one ends away from the import page, a note says what came in.
window.phonesWatch = function phonesWatch(live) {
  const now = new Set(live.map((j) => j.key).filter((k) => PHONE_JOBS.includes(k)));
  const ended = [...PH.running].filter((k) => !now.has(k));
  PH.running = now;
  ended.forEach((k) => phEnded(k).catch(() => {}));
};
async function phEnded(key) {
  const wifi = key === 'phone_wifi';
  const st = await api(wifi ? '/api/phones/wifi' : '/api/phones/job').catch(() => null);
  if (!st || st.added == null) return;
  let n = st.added;
  if (wifi) {  // one Wi-Fi import can take several picks: count what came in since the last note
    n -= PH.told.url === st.url ? PH.told.added : 0;
    PH.told = { url: st.url, added: st.added };
  }
  if (S.lib && S.lib.stats) refreshLib().catch(() => {});
  if (onPhonesPage()) return;  // the page itself says it
  const cut = wifi ? (st.phones || []).some((p) => p.phase === 'sending' || (p.phase === 'stopped' && p.total - p.have - p.skipped > p.sent)) : st.phase !== 'done';
  const bad = (st.errors || []).length;
  const text = [n ? `${plural(n, 'photo or video', 'photos and videos')} added from your phone or card.` : '',
    cut ? 'The import stopped before the end.' : '', bad ? `${plural(bad, 'file')} didn't copy.` : ''].filter(Boolean).join(' ');
  if (n) toastAction(text, 'See them', () => { if (wifi) phAway(st); else PH.dismissed = true; phSee(st.folder); });
  else if (text) toastAction(text, 'Open import', () => window.openPhones());
  else if (!wifi || (st.phones || []).some((p) => p.have)) toast('Nothing new on the phone: it\'s all in your library already.');
}

// ---------------------------------------------------------------- the import workflow
// Once an import starts, the page shows only that import: the steps along the top, the one under way big below.
function phFocus(box, on) {
  box.classList.toggle('ph-focusing', !!on);
}

function phStepper(steps, at) {
  return h('ol', { class: 'ph-flow', 'aria-label': 'Import steps' }, steps.map((s, i) =>
    h('li', { class: i < at ? 'done' : i === at ? 'now' : '', 'aria-current': i === at ? 'step' : null },
      h('span', { class: 'ph-flow-dot', 'aria-hidden': 'true' }, i < at ? '✓' : String(i + 1)), h('span', {}, s))));
}

// Bring part of the page up to date in place. Rebuilding it at every look would start the shine over, make the bar
// jump instead of glide, and take the keyboard focus away. Buttons keep their first onclick.
function phUpdate(host, ...kids) {
  const old = [...host.childNodes];
  const now = norm(kids);
  const card = (n) => (n.dataset ? `${n.dataset.phase || ''} ${n.dataset.session || ''}` : '');
  now.forEach((n, i) => {
    const o = old[i];
    if (!o) host.append(n);
    else if (o.nodeName !== n.nodeName || card(o) !== card(n)) o.replaceWith(n);  // another step or phone: a new card
    else if (o.nodeType === Node.TEXT_NODE) { if (o.data !== n.data) o.data = n.data; }
    else {
      for (const a of [...o.attributes]) if (!n.hasAttribute(a.name) && a.name !== 'open') o.removeAttribute(a.name);
      for (const a of n.attributes) if (o.getAttribute(a.name) !== a.value) o.setAttribute(a.name, a.value);
      phUpdate(o, ...n.childNodes);
    }
  });
  old.slice(now.length).forEach((o) => o.remove());
}

// the bar of an import, by cable or over Wi-Fi. pct null: something is going on, but nobody knows how far it is
function phBar(pct, still) {
  return h('div', { class: 'bar big ph-glisten-bar' + (pct == null ? ' ph-unknown' : '') + (still ? ' ph-still' : ''), role: 'progressbar', 'aria-label': 'Import progress',
    'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': pct == null ? null : Math.round(pct) }, h('i', { style: { width: `${(pct || 0).toFixed(1)}%` } }));
}
const phNumbers = (pct, done, total, eta) => [`${Math.round(pct)}%`, total ? `${fmtBytes(done)} of ${fmtBytes(total)}` : '', eta].filter(Boolean).join(' · ');

// the glistening wait: big words with a shine across them, a shimmering bar, and a word to be patient
function phPatient(title, sofar, ...more) {
  return h('div', { class: 'ph-patient' },
    h('div', { class: 'ph-patient-title ph-glisten', role: 'status' }, title),  // only this is read out, not the ticking time
    sofar ? h('div', { class: 'ph-patient-time' }, sofar) : null,
    h('div', { class: 'ph-shimmer', 'aria-hidden': 'true' }, h('i')),
    ...more);
}

// the photos just imported, in the Photos tab
async function phSee(folder) {
  phStop();
  // only videos came in: the Photos tab leaves those out unless it's asked for them
  const r = withVideos() ? null : await api('/api/photos?' + new URLSearchParams({ folder, novideo: '1', limit: '1' })).catch(() => null);
  resetFilterOnly();
  if (r && r.total === 0) S.f.kind = 'video';
  S.q = ''; S.f.folder = folder; S.view = 'photos'; S.mode = 'search';
  const q = $('header.top input[type=search]');
  if (q) q.value = '';
  renderView();
}
// Sort into folders with only these photos picked
function phOrganize(folder) {
  phStop();
  window.ORG_PRESET = { scope: 'folder', folder };
  S.view = 'manage'; S.tool = 'organize';
  renderView();
}

const PH_STEPS = {
  camera: {
    label: 'Camera or memory card',
    steps: [
      'Put the memory card in the computer\'s card reader (or plug the camera in and turn it on).',
      'It shows up below in a few seconds, like any drive with a DCIM folder.',
    ],
    tips: [],
  },
  iphone: {
    label: 'iPhone',
    steps: [
      'Unlock the iPhone first and stay on the Home Screen (Windows only looks at it the moment it\'s plugged in).',
      'Plug it into this computer with its charging cable. When it asks "Trust This Computer?" (or "Allow this device to access photos and videos?"), tap Trust or Allow and type your passcode.',
      'Keep it unlocked on the Home Screen while it copies. It shows up below in a few seconds. Still says locked after that? Unplug it and plug it in again while it\'s unlocked.',
    ],
    tips: [
      ['Best quality', 'On the iPhone, open Settings › Apps › Photos (Settings › Photos on older iPhones) and, at the bottom under "Transfer to Mac or PC", pick Keep Originals. Hand-Down Drive reads the original HEIC photos and keeps Live Photos whole. With Automatic, the iPhone converts them to JPG on the way.'],
      ['A big first import?', 'Thousands of photos can take an hour. Set Auto-Lock to Never for now (Settings › Display & Brightness › Auto-Lock) and keep the iPhone charging. If it locks, unlock it and press Import again: what was already copied is skipped.'],
      ['Photos in iCloud', 'If "Optimize iPhone Storage" is on, many full-size photos live only in iCloud and the cable can\'t see them. Turn on "Download and Keep Originals" in the same Photos settings and wait for them to download, or use Wi-Fi below for a few at a time.'],
      ['Says it\'s locked, but it isn\'t?', 'Windows only asks an iPhone for its photos at the moment it\'s plugged in, so a phone that was locked then stays "locked". Unlock it, stay on the Home Screen, then press Reconnect it for me (or unplug the cable and plug it back in) and tap Trust. If it never asks, reset that question on the iPhone (Settings › General › Transfer or Reset iPhone › Reset › Reset Location & Privacy).'],
      ['Nothing shows up?', 'Try another cable (some only charge) or another USB port, unplug and plug in again, and unlock the phone. Still nothing: install Apple Devices from the Microsoft Store once; it adds what Windows needs to see an iPhone.'],
    ],
  },
  android: {
    label: 'Android',
    steps: [
      'Plug the phone into this computer with a USB cable.',
      'Unlock it, swipe down from the top and tap the "Charging this device via USB" notice.',
      'Choose File transfer (also called Transfer files or MTP). It shows up below in a few seconds.',
    ],
    tips: [
      ['Nothing shows up?', 'Some cables only charge: try the one that came with the phone, or another USB port. Unlock the phone and pick File transfer again; it goes back to Charging every time it\'s unplugged.'],
      ['Memory card in the phone?', 'It shows up as its own entry below (for example "Card"), so you can import from both.'],
    ],
  },
};

window.phonesPanel = async function phonesPanel(box) {
  phStop();
  phFocus(box, false);
  const seq = ++PH.seq;
  put(box, h('div', { class: 'muted small' }, 'Loading…'));
  const info = await guard(() => api('/api/phones'));
  if (!info || seq !== PH.seq) return;
  PH.info = info;
  if (!PH.tab) PH.tab = 'camera';
  const head = h('div', { class: 'ph-head' },
    h('h2', {}, 'Import from phone'),
    h('p', { class: 'muted' }, 'Copy new photos and videos from a phone, camera or memory card onto ', S.drive ? `${S.drive.label || 'this drive'} (${S.drive.letter})` : 'this drive',
      '. Only what isn\'t in your library yet is copied, and nothing is ever deleted from the phone.'));
  const body = h('div', { class: 'ph-body' });
  put(box, head, body);
  if (info.cant) { add(body, h('p', { class: 'ph-warn' }, info.cant)); return; }
  const job = info.job;
  if (job && (['working', 'paused', 'waiting', 'stopping'].includes(job.state) || job.phase === 'adding')) return phProgress(body, box);
  const w = info.wifi;
  const phoneBusy = phUnderWay(w);
  if (phoneBusy) PH.mode = 'wifi';  // a phone that is sending comes before "Other ways"
  if (job && ['done', 'stopped', 'failed'].includes(job.phase) && !PH.dismissed && !phoneBusy) {
    phFocus(box, true);
    phFinale(body, box, phCableResult(job));
    return;
  }
  // Wi-Fi import turned itself off while the family was elsewhere: say what came in, until they've seen it
  if (w && !w.on && (!PH.mode || PH.mode === 'wifi') && phHasResult(w)) { phWifiOver(body, box, w); return; }
  // Wi-Fi is the way in; a memory card, camera or phone on a cable is tucked under "Other ways" (phones on a
  // cable need unlocking, trusting and often replugging before Windows lets anyone read them)
  if (!PH.mode) PH.mode = 'wifi';
  const choose = async (m) => {
    // a phone that's already connected keeps sending in the background; otherwise nothing needs Wi-Fi any more
    const w = m !== 'wifi' && PH.mode === 'wifi' ? await api('/api/phones/wifi').catch(() => null) : null;
    if (w && w.on && !w.phone_seen) await api('/api/phones/wifi/stop', { finish: true }).catch(() => {});
    if (m !== PH.mode) PH.dismissed = true;  // the last import's Done card belongs to the other way in
    PH.mode = m;
    window.phonesPanel(box);
  };
  const choice = (key, icon, title, blurb) => h('button', { class: 'ph-choice' + (PH.mode === key ? ' on' : ''), 'data-mode': key, onclick: () => choose(key) },
    h('span', { class: 'ph-choice-icon', 'aria-hidden': 'true' }, icon),
    h('span', { class: 'ph-choice-text' }, h('b', {}, title), h('span', { class: 'muted small' }, blurb)));
  const found = PH.mode !== 'cable' ? (info.sources || []) : [];
  add(body, h('div', { class: 'ph-choices' },
    choice('wifi', '📶', 'Over Wi-Fi', 'No cable: point the phone\'s camera at a code and pick the photos to send.')),
    found.length ? h('div', { class: 'ph-found small' }, `Found ${found.length === 1 ? found[0].label || found[0].name : plural(found.length, 'phone or card', 'phones or cards')}. `,
      h('button', { class: 'link small', onclick: () => choose('cable') }, 'Import from it instead')) : null,
    h('details', { class: 'ph-other', open: PH.mode === 'cable' },
      h('summary', {}, 'Other ways: memory card, camera or USB cable'),
      h('div', { class: 'ph-choices' },
        choice('cable', '🔌', 'Memory card, camera or USB cable', 'Put a card in the card reader or plug in a camera. A phone on a cable works too, but it has to be unlocked and trusted first, and Windows can be fussy about it.'))));
  if (PH.mode === 'cable') phCable(body, box, info);
  else if (PH.mode === 'wifi') phWifi(body, box, info);
};

// ---------------------------------------------------------------- by cable
function phSteps() {
  const tabs = h('div', { class: 'seg ph-tabs', role: 'tablist' });
  const pane = h('div', { class: 'ph-steps' });
  const draw = () => {
    put(tabs, Object.entries(PH_STEPS).map(([k, t]) => h('button', { role: 'tab', class: PH.tab === k ? 'on' : '', 'aria-selected': PH.tab === k ? 'true' : 'false', 'data-tab': k,
      onclick: () => { PH.tab = k; draw(); } }, t.label)));
    const t = PH_STEPS[PH.tab];
    put(pane, h('ol', { class: 'ph-steplist' }, t.steps.map((s) => h('li', {}, s))),
      t.tips.map(([title, text]) => h('details', { class: 'ph-tip' }, h('summary', {}, title), h('p', { class: 'small' }, text))));
  };
  draw();
  return h('div', { class: 'ph-guide' }, tabs, pane);
}

function phCable(body, box, info) {
  const list = h('div', { class: 'ph-sources' });
  const preview = h('div', { class: 'ph-preview' });
  const guide = phSteps();
  add(body, h('h3', {}, 'Your phone or card'), list, preview, h('h3', { class: 'ph-guide-title' }, 'How to connect'), guide);
  if (!info.usb) add(guide, h('p', { class: 'small muted' }, info.platform === 'win32' ? '' : 'Phones on a cable can be read on Windows. Memory cards and cameras with a drive letter work here too.'));
  const draw = (inf) => {
    const srcs = inf.sources || [];
    put(list,
      inf.usb_error ? h('p', { class: 'ph-warn' }, inf.usb_error) : null,
      (inf.waiting || []).map((w) => h('div', { class: 'ph-waiting', 'data-state': w.state },
        h('b', {}, w.name, w.title ? h('span', { class: 'ph-state' }, ` · ${w.title}`) : null), h('div', {}, w.message),
        w.reconnect ? h('div', { class: 'ph-reconnect' },
          h('button', { class: 'ph-reconnect-btn', onclick: async (e) => {
            const note = e.currentTarget.nextElementSibling;
            const r = await busy(e.currentTarget, 'Reconnecting…', () => api('/api/phones/reconnect', { source: w.id }).catch((err) => ({ error: err.message })));
            if (r) put(note, r.error || r.message);
          } }, 'Reconnect it for me'),
          h('span', { class: 'small muted', 'aria-live': 'polite' }, 'Same as unplugging and plugging it back in. Windows asks for permission first.')) : null,
        w.stuck ? h('div', { class: 'small ph-stuck' }, copyDetailsButton(w.error_id || null, 'Copy error details'), ' ',
          h('button', { class: 'link small', onclick: () => { PH.mode = 'wifi'; window.phonesPanel(box); } }, 'Use Wi-Fi instead')) : null)),
      srcs.map((s) => h('button', { class: 'ph-source' + (PH.source === s.id ? ' on' : ''), 'data-source': s.id, onclick: () => { PH.source = s.id; draw(inf); phPreview(preview, s.id, box); } },
        h('span', { class: 'ph-source-icon', 'aria-hidden': 'true' }, s.kind === 'usb' ? '📱' : '💾'),
        h('span', {}, h('b', {}, s.label || s.name), h('span', { class: 'muted small' }, s.kind === 'usb' ? ' · on the cable' : (s.label || s.name) === s.name ? ' · memory card or drive' : ` · ${s.name}`),
          s.new != null ? h('span', { class: 'small' }, s.new ? ` · ${plural(s.new, 'new photo')}` : ' · nothing new') : null))),
      !srcs.length && !(inf.waiting || []).length ? h('div', { class: 'ph-none' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }),
        inf.usb_checking ? 'Looking for a phone on the cable…' : 'Plug in a phone or memory card and follow the steps below. It shows up here by itself.') : null);
    const ids = srcs.map((s) => s.id);
    if (PH.source && !ids.includes(PH.source)) { PH.source = null; put(preview); }
    if (!PH.source && srcs.length === 1) { PH.source = srcs[0].id; draw(inf); phPreview(preview, PH.source, box); return; }
    guide.hidden = !!PH.source;
    body.querySelector('.ph-guide-title').hidden = !!PH.source;
  };
  const auto = !PH.source;
  draw(info);
  if (!auto && PH.source && (info.sources || []).some((s) => s.id === PH.source)) phPreview(preview, PH.source, box);
  const seq = PH.seq;
  const poll = async () => {
    if (seq !== PH.seq || !box.isConnected || PH.mode !== 'cable') return;
    const inf = await api('/api/phones').catch(() => null);
    if (seq !== PH.seq || !box.isConnected) return;
    if (inf && phUnderWay(inf.wifi)) { window.phonesPanel(box); return; }  // the code was scanned before: that phone picked now
    if (inf) {
      const was = (PH.info.sources || []).map((s) => s.id + (s.new ?? '')).join() + (PH.info.waiting || []).map((w) => w.name + w.state + (w.stuck ? '!' : '')).join() + (PH.info.usb_checking ? '?' : '') + (PH.info.usb_error || '');
      const now = (inf.sources || []).map((s) => s.id + (s.new ?? '')).join() + (inf.waiting || []).map((w) => w.name + w.state + (w.stuck ? '!' : '')).join() + (inf.usb_checking ? '?' : '') + (inf.usb_error || '');
      PH.info = inf;
      if (was !== now) draw(inf);
    }
    PH.timer = setTimeout(poll, 3000);
  };
  PH.timer = setTimeout(poll, 3000);
}

async function phPreview(el, sourceId, box, refresh) {
  const seq = PH.seq;
  const pv = PH.pv = (PH.pv || 0) + 1;  // only the latest look at a phone draws
  put(el, h('div', { class: 'ph-reading' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), 'Looking at the phone…'));
  let p;
  for (let i = 0; ; i++) {
    p = await api(`/api/phones/preview?source=${encodeURIComponent(sourceId)}${refresh && i === 0 ? '&refresh=1' : ''}`).catch((e) => ({ state: 'error', error: e.message, error_id: e.errorId }));
    if (seq !== PH.seq || pv !== PH.pv || !el.isConnected || PH.source !== sourceId) return;
    if (p.state === 'ready' || p.state === 'error') break;
    put(el, h('div', { class: 'ph-reading' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }),
      p.state === 'checking' ? `Found ${plural(p.found, 'file')}. Checking which are new…` : p.found ? `Looking at the phone… ${plural(p.found, 'file')} so far` : 'Looking at the phone…',
      h('div', { class: 'small muted' }, 'A phone with thousands of photos can take a minute or two the first time. Keep it unlocked.')));
    await new Promise((r) => setTimeout(r, 700));
  }
  if (p.state === 'error') {
    put(el, h('div', { class: 'ph-warn' }, p.error, ' ', p.error_id ? copyDetailsButton(p.error_id, 'Copy error details') : null,
      h('div', { class: 'row' }, h('button', { onclick: () => phPreview(el, sourceId, box, true) }, 'Try again'))));
    return;
  }
  const again = h('button', { class: 'link small', onclick: () => phPreview(el, sourceId, box, true) }, 'Look again');
  if (!p.new) {
    put(el, h('div', { class: 'ph-allin' }, h('b', {}, '✓ Everything on ', p.label, ' is already in your library.'),
      h('div', { class: 'muted small' }, `${plural(p.already, 'photo or video', 'photos and videos')} checked. `, again)));
    return;
  }
  const dest = h('input', { type: 'text', class: 'ph-dest', value: (PH.info.options || {}).dest || 'From phones', spellcheck: 'false', 'aria-label': 'Folder on the drive' });
  const name = h('input', { type: 'text', class: 'ph-name', value: p.label, spellcheck: 'false', 'aria-label': 'Folder for this phone' });
  const where = h('code', { class: 'small ph-where' });
  const month = (p.months[0] || {}).month || '2024-07';
  const showWhere = () => { where.textContent = `${dest.value.trim() || 'From phones'}\\${name.value.trim() || 'Phone'}\\${month}\\IMG_1234.HEIC`; };
  dest.addEventListener('input', showWhere); name.addEventListener('input', showWhere); showWhere();
  const counts = [p.photos ? plural(p.photos, 'photo') : '', p.videos ? plural(p.videos, 'video') : ''].filter(Boolean).join(' and ');
  const grid = h('div', { class: 'ph-grid' }, p.sample.map((s) => h('div', { class: 'ph-tile', title: `${s.name}${s.date ? ' · ' + fmtDate(s.date) : ''}` },
    p.thumbs && s.kind === 'photo' ? h('img', { src: `/api/phones/thumb?source=${encodeURIComponent(sourceId)}&key=${encodeURIComponent(s.key)}`, alt: '', loading: 'lazy' })
      : h('span', { class: 'ph-tile-name' }, s.kind === 'video' ? '▶ ' : '', s.name))));
  const go = h('button', { class: 'primary big ph-go', onclick: async (e) => {
    const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/phones/import', { source: sourceId, dest: dest.value, name: name.value })));
    if (!st) return;
    PH.dismissed = false;
    PH.sample = p.thumbs ? p.sample.filter((x) => x.kind === 'photo').slice(0, 5).map((x) => `/api/phones/thumb?source=${encodeURIComponent(sourceId)}&key=${encodeURIComponent(x.key)}`) : [];
    phProgress(box.querySelector('.ph-body') || el, box);
  } }, `Import ${plural(p.new, 'photo or video', 'photos and videos')}`);
  put(el,
    h('div', { class: 'ph-summary' },
      h('div', { class: 'ph-big' }, h('b', {}, `${p.new.toLocaleString()} new`), h('span', { class: 'muted' }, ` ${counts} · ${fmtBytes(p.bytes)}`)),
      h('div', { class: 'muted' }, p.already ? `${plural(p.already, 'photo or video', 'photos and videos')} on ${p.label} ${p.already === 1 ? 'is' : 'are'} already in your library and won't be copied again. ` : '', again)),
    p.vault_locked ? h('div', { class: 'ph-warn small ph-vault' }, 'Your hidden photos are locked, so Hand-Down Drive can\'t tell whether any of these are hidden ones. ',
      'If you hid photos that are still on this phone, unlock Hidden photos (Manage › Hidden photos) first, then press Look again.') : null,
    p.months.length > 1 ? h('div', { class: 'ph-months small' }, p.months.slice(0, 18).map((m) => h('span', { class: 'pill' }, `${m.month === 'Date unknown' ? m.month : fmtMonth(m.month)} · ${m.count.toLocaleString()}`))) : null,
    grid,
    p.new > p.sample.length ? h('div', { class: 'small muted' }, `The newest ${p.sample.length} of ${p.new.toLocaleString()} are shown.`) : null,
    h('details', { class: 'ph-where-box' }, h('summary', {}, 'Where they go: ', where),
      h('label', { class: 'ph-row' }, h('span', {}, 'Folder at the top of the drive'), dest),
      h('label', { class: 'ph-row' }, h('span', {}, 'Folder for this phone'), name),
      h('p', { class: 'small muted' }, 'Inside, one folder per month the photos were taken. Live Photos keep their video and editing files next to them. Nothing is ever overwritten. After copying you can file them into your own folders with Sort into folders.')),
    h('div', { class: 'row' }, go));
}

const fmtMonth = (ym) => {
  const [y, m] = ym.split('-').map(Number);
  return new Date(y, m - 1, 1).toLocaleDateString(undefined, { month: 'short', year: 'numeric' });
};

function phProgress(el, box) {
  phStop();
  const title = h('h3', { role: 'status' }, 'Getting the first files…');
  const bar = h('div', {});
  const line = h('div', { class: 'ph-line' });
  const sub = h('div', { class: 'small muted' });
  const pause = h('button', { class: 'ph-pause' }, 'Pause');
  const stop = h('button', { class: 'ph-stop', title: 'Stops the import. What is copied so far stays in your library.' }, 'Cancel');
  const steps = h('div', {});
  const setStep = (at) => phUpdate(steps, phStepper(['Copying', 'Adding to your library', 'Done'], at));
  setStep(0);
  phUpdate(bar, phBar(null));
  phFocus(box, true);
  jobsPill();  // the bottom bar picks it up now, not at its next look
  const card = h('div', { class: 'ph-progress' }, steps, title, bar, line, sub,
    h('div', { class: 'row ph-cable-row' }, pause, stop),
    h('p', { class: 'small muted ph-cable-note' }, 'Keep it plugged in, and a phone unlocked. You can use the rest of Hand-Down Drive meanwhile: the bar at the bottom shows how far it is. Pause or Cancel keeps what\'s copied so far.'));
  put(el, card);
  const say = (e, text) => { if (e.textContent !== text) e.textContent = text; };
  let paused = false;
  let asked = '';  // Pause, Resume or Cancel was just pressed: say so at once, before the copying gets there
  const ask = async (what, now) => {
    asked = what;
    pause.disabled = stop.disabled = true;
    title.textContent = now;
    const ok = await guard(() => api(`/api/jobs/phone_import/${what}`, {}));
    if (!ok) asked = '';  // it didn't get through (guard said so): the next look shows how it really is
    clearTimeout(PH.timer);
    tick();
  };
  pause.onclick = () => (paused ? ask('resume', 'Carrying on…') : ask('pause', 'Pausing…'));
  stop.onclick = () => ask('stop', 'Cancelling…');
  const seq = PH.seq;
  let looks = 0;
  const tick = async () => {
    if (seq !== PH.seq || !card.isConnected) return;
    const look = ++looks;
    const st = await api('/api/phones/job').catch(() => null);
    if (seq !== PH.seq || !card.isConnected || look !== looks) return;
    if (!st || st.state === 'none') { PH.timer = setTimeout(tick, 800); return; }
    if (st.phase === 'adding') {
      say(title, 'Adding them to your library…');
      setStep(1);
      phUpdate(bar, phBar(null));
      const sc = st.scan || {};
      line.textContent = sc.found ? `Reading ${Math.min(sc.done || 0, sc.found).toLocaleString()} of ${sc.found.toLocaleString()} new files…` : 'Reading the new photos…';
      sub.textContent = `${plural(st.added, 'photo or video', 'photos and videos')} copied`;
      pause.hidden = stop.hidden = true;
      PH.timer = setTimeout(tick, 700);
      return;
    }
    if (['working', 'paused', 'waiting', 'stopping'].includes(st.state)) {
      const pct = st.total ? Math.min(100, (st.done / st.total) * 100) : 0;
      const going = st.state === 'working';
      const stopping = st.state === 'stopping' || asked === 'stop';
      paused = st.state === 'paused';
      if ((asked === 'pause' && paused) || (asked === 'resume' && !paused)) asked = '';
      pause.disabled = stop.disabled = !!asked || stopping;
      say(pause, paused ? 'Resume' : 'Pause');
      say(title, stopping ? 'Cancelling…' : asked ? title.textContent : paused ? 'Paused' : !going ? JOB_STATE[st.state]
        : st.done ? `Copying from ${st.source}` : 'Getting the first files…');
      phUpdate(bar, phBar(st.done || !going ? pct : null, !going));
      say(line, st.done ? phNumbers(pct, st.done, st.total, going && !asked ? fmtEta(st.eta_seconds) : '') : `${plural(st.files, 'file')}, ${fmtBytes(st.total)}`);
      say(sub, [stopping ? 'What\'s copied so far is kept.' : paused ? 'Press Resume to carry on where it was.' : st.detail ? `Now: ${st.detail}` : '',
        st.added ? `${plural(st.added, 'photo or video', 'photos and videos')} copied` : '',
        st.dupes ? `${st.dupes.toLocaleString()} already there` : '', st.errors.length ? `${plural(st.errors.length, 'problem')}` : ''].filter(Boolean).join(' · '));
      PH.timer = setTimeout(tick, 500);
      return;
    }
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    window.phonesPanel(box);  // the finish screen
  };
  tick();
}

// ---------------------------------------------------------------- the finish screen
// When an import is over the page shows what came in and the next step, nothing else. The same screen for a phone over
// Wi-Fi and for a cable or card, from one result: { added, already, failed, errors, unsent, ok, folder, adding, ... }.
const PH_OVER = ['done', 'finished'];

function phCableResult(st) {
  const errors = st.errors || [];
  return { added: st.added, already: st.dupes, failed: errors.length, errors, error_id: st.error_id, ok: st.phase === 'done', unsent: st.phase === 'done' ? 0 : Math.max(0, (st.media || 0) - st.added - st.dupes - errors.length),
    folder: st.folder, adding: false, cable: true, again: 'Press Import again to try these. What was copied isn\'t copied twice.', all: 'Everything on the phone is already in your library',
    pics: st.phase === 'done' && !errors.length ? PH.sample : [], away: () => { PH.dismissed = true; } };
}

// a page closed halfway and opened again is a new session from the same phone: the old one no longer counts, as long as
// the new pick is at least as big (two phones can both be called "iPhone")
function phReplaced(p, phones) {
  if (['choosing', 'preparing'].includes(p.phase) && p.quiet_s > 600) return true;  // its page was closed (QUIET_PICK)
  return !PH_OVER.includes(p.phase) && (p.quiet_s > 25 || p.phase === 'stopped') && phones.some((q) => q !== p && q.device === p.device && q.for_s < p.quiet_s
    && (!['sending', 'checking', 'held'].includes(p.phase) || (PH_OVER.includes(q.phase) && q.total >= p.total)));
}
// what was already on the finish screen when "Import more" (or See them) was pressed: never shown twice
function phAway(w) {
  PH.away = { url: w.url, over: !w.on, added: w.added, dupes: w.dupes, phones: Object.fromEntries((w.phones || []).map((p) => [p.session, p])) };
}
const phBase = (w) => PH.away && PH.away.url === w.url ? PH.away : null;
const phSamePick = (p, a) => !!a && (p.phase === a.phase || (PH_OVER.includes(p.phase) && PH_OVER.includes(a.phase))) && !PH_BUSY.includes(p.phase) && ['total', 'sent', 'have', 'failed'].every((k) => p[k] === a[k]);
// the phones that matter now: not cancelled, not replaced, and not already seen on a finish screen
function phLive(w) {
  const phones = (w.phones || []).filter((p) => p.phase !== 'cancelled');
  const base = phBase(w);
  return phones.filter((p) => !phReplaced(p, phones) && !(base && phSamePick(p, base.phones[p.session])));
}
const phUnderWay = (w) => !!w && w.on && phLive(w).some((p) => !PH_OVER.includes(p.phase));
const phNews = (w) => { const b = phBase(w); return !b || (!b.over && (w.added > b.added || w.dupes > b.dupes || phLive(w).length > 0)); };

// what came in since the last finish screen (or since the code was first shown)
function phWifiResult(w) {
  const base = (phNews(w) && phBase(w)) || { added: 0, dupes: 0, phones: {} };
  const phones = (w.phones || []).filter((p) => p.phase !== 'cancelled');
  const now = phones.filter((p) => !phReplaced(p, phones));
  const since = (list, k) => list.reduce((n, p) => n + Math.max(0, p[k] - ((base.phones[p.session] || {})[k] || 0)), 0);
  const added = w.added - base.added;
  const dupes = w.dupes - base.dupes;
  // photos an interrupted first try sent are "already here" for the second try, but they came in with this import
  const resent = since(phones.filter((p) => !now.includes(p)), 'sent');
  const pages = Math.max(0, since(now.filter((p) => p.session !== 'shortcut'), 'have') - resent);
  // the iPhone shortcut counts a photo that turned out to be here already itself, so don't count it twice
  const already = pages + Math.max(dupes, since(now.filter((p) => p.session === 'shortcut'), 'have'));
  // a file that failed and then came through on a later try is not a failure
  const here = new Set((w.received || []).map((r) => r.name));
  const bad = new Map((w.errors || []).filter((e) => !here.has(e.name)).map((e) => [e.name, e]));
  const failed = phones.length ? since(now, 'failed') : bad.size;
  const cut = now.filter((p) => ['sending', 'checking', 'held', 'stopped'].includes(p.phase));
  const left = (p) => Math.max(0, p.total - p.have - p.skipped - p.sent - p.failed);
  const unsent = now.reduce((n, p) => n + (p.phase === 'sending' ? left(p) : p.unsent || 0), 0);
  return { added, already, failed, skipped: since(now, 'skipped'), errors: failed ? [...bad.values()].slice(-failed) : [], error_id: null, unsent,
    ok: !unsent && !cut.some((p) => p.phase !== 'sending' || left(p)), folder: w.folder, adding: w.adding,
    again: 'Tap Try again on the phone, or pick them again. What came in isn\'t copied twice.', all: 'Everything you picked is already in your library',
    paths: (w.received || []).filter((r) => r.outcome === 'added' && r.path).map((r) => r.path).slice(0, added), away: () => phAway(w) };
}
function phHasResult(w) {
  if (!phNews(w)) return false;
  const r = phWifiResult(w);
  return !!(r.added || r.already || r.failed || r.skipped || r.unsent);
}

// Draws the finish screen in `host`. Asked again with the same result (the page looks every 1.5 s) it only lets the
// buttons work once the photos are in the library, so a focused button stays focused and nothing is read out twice.
function phFinale(host, box, r) {
  const sig = JSON.stringify([r.added, r.already, r.failed, r.skipped, r.unsent, r.ok, r.folder]);
  let el = host.firstElementChild;
  const fresh = !el || el.phSig !== sig;
  if (fresh) {
    const had = box.contains(document.activeElement);
    el = phDone(r, box);
    el.phSig = sig;
    put(host, el);
    const title = el.querySelector('.ph-done-title');
    // the button just pressed is gone: carry on from the result (which reads it out). Otherwise only say it, once.
    if (had) title.focus({ preventScroll: true });
    else setTimeout(() => { el.querySelector('.ph-say').textContent = title.textContent; }, 200);
    window.scrollTo({ top: 0 });
  }
  el.phAway = r.away;
  el.querySelectorAll('.ph-see, .ph-organize').forEach((b) => { b.disabled = !!r.adding; });
  el.querySelector('.ph-adding').hidden = !r.adding;
  if (!r.adding && !el.phReady) {
    el.phReady = true;
    jobsPill();  // the bottom bar lets go of the import now, not at its next look
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    phFan(el, r);
  }
}

function phDone(r, box) {
  const ok = r.ok && !r.failed;
  const what = plural(r.added, 'photo or video', 'photos and videos');
  const title = r.added ? `${r.ok ? '' : 'Stopped: '}${what} added` : !r.ok ? 'Stopped before anything was added'
    : r.failed ? 'Nothing was added' : r.already ? r.all : 'Nothing was imported';
  const line = [r.already && !(ok && !r.added) ? `${r.already.toLocaleString()} ${r.already === 1 ? 'was' : 'were'} already in your library` : '',
    r.unsent ? `${r.unsent.toLocaleString()} ${r.unsent === 1 ? 'was' : 'were'} not ${r.cable ? 'copied' : 'sent'} yet` : '',
    r.skipped ? `${plural(r.skipped, 'file')} ${r.skipped === 1 ? 'wasn\'t a photo or video' : 'weren\'t photos or videos'}` : ''].filter(Boolean).join(' · ');
  const leave = (go) => () => { el.phAway(); go(r.folder); };
  const pics = r.added && ((r.paths || []).length || (r.pics || []).length);
  const el = h('div', { class: 'ph-done ph-finale' + (ok ? '' : ' partly') },
    pics ? h('div', { class: 'ph-fan', 'aria-hidden': 'true' }) : null,
    h('div', { class: 'ph-check', 'aria-hidden': 'true' }, ok ? '✓' : '!'),
    h('h2', { class: 'ph-done-title', tabindex: '-1' }, title),
    line ? h('p', { class: 'muted ph-done-line' }, line) : null,
    r.added ? h('div', { class: 'ph-finale-row' },
      h('button', { class: 'primary big ph-see', title: `They're in ${r.folder.replace(/\//g, '\\')}`, onclick: leave(phSee) }, 'See them'),
      h('button', { class: 'big ph-organize', title: 'File just these by year, event, person or place', onclick: leave(phOrganize) }, 'Sort into folders')) : null,
    h('p', { class: 'small muted ph-adding' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), 'Adding them to your library…'),
    r.failed ? h('details', { class: 'ph-errors' }, h('summary', {}, `${plural(r.failed, 'file')} didn't copy`),
      r.errors.length ? h('ul', { class: 'small' }, r.errors.slice(0, 30).map((e) => h('li', {}, e.name ? h('b', {}, e.name, ': ') : null, e.error))) : null,
      r.error_id ? copyDetailsButton(r.error_id, 'Copy error details') : null,
      h('p', { class: 'small muted' }, r.again)) : null,
    h('button', { class: 'link ph-more', onclick: async () => {
      el.phAway();
      await window.phonesPanel(box);
      const first = box.querySelector('.ph-choice.on');
      if (first) first.focus({ preventScroll: true });
    } }, 'Import more'),
    h('div', { class: 'ph-say', role: 'status', 'aria-live': 'polite' }));
  return el;
}

// a small fan of the prints that just came in; it only decorates, so anything that doesn't load is left out
async function phFan(el, r) {
  const fan = el.querySelector('.ph-fan');
  if (!fan) return;
  let srcs = r.pics || [];
  if (!srcs.length) {
    const want = new Set(r.paths);
    const folders = [...new Set(r.paths.map((p) => p.slice(0, p.lastIndexOf('/'))))].slice(0, 3);
    const found = await Promise.all(folders.map((folder) => api('/api/photos?' + new URLSearchParams({ folder, limit: '300' })).catch(() => null)));
    srcs = found.flatMap((f) => (f ? f.items : [])).filter((it) => it.thumb && want.has(it.path)).slice(0, 5).map((it) => thumbSrc(it.id, it.thumb));
  }
  if (!srcs.length) { fan.remove(); return; }
  put(fan, srcs.map((src, i) => {
    const mid = i - (srcs.length - 1) / 2;
    const img = h('img', { src, alt: '', style: { '--turn': `${mid * 7}deg`, '--drop': `${mid * mid * 5}px`, '--i': i } });
    img.onerror = () => img.remove();
    return img;
  }));
}

// Wi-Fi import is off (Cancel or Finish pressed, or it ended by itself): the finish screen, waiting for the last scan
function phWifiOver(body, box, w) {
  phStop();
  phFocus(box, true);
  phFinale(body, box, phWifiResult(w));
  if (!w.adding) return;
  const seq = PH.seq;
  const wait = async () => {
    if (seq !== PH.seq || !body.isConnected) return;
    const now = await api('/api/phones/wifi').catch(() => null);
    if (seq !== PH.seq || !body.isConnected) return;
    if (now && now.url === w.url) phFinale(body, box, phWifiResult(now));
    if (!now || now.adding) PH.wifiTimer = setTimeout(wait, 1000);
  };
  PH.wifiTimer = setTimeout(wait, 1000);
}

// ---------------------------------------------------------------- over Wi-Fi
const phSecs = (s) => s >= 3600 ? `${Math.floor(Math.round(s / 60) / 60)} h ${Math.round(s / 60) % 60} min` : s >= 90 ? `${Math.round(s / 60)} min` : plural(Math.max(1, Math.round(s)), 'second');

const PH_BUSY = ['choosing', 'preparing', 'checking', 'held', 'sending'];
const PH_STEP = { choosing: 0, picker_failed: 0, preparing: 1, checking: 2, held: 2, sending: 2, stopped: 2 };  // the step of the Wi-Fi workflow each is on

// what one phone says it is doing (its page reports it every second or so while it works). A phone whose page may be
// closed gets the code right on its card (qrSrc): the setup page is gone by then.
// On another network that code is dead, and the banner above offers a new one.
function phWifiPhone(p, w, qrSrc) {
  const who = p.device || 'The phone';
  const card = (cls, ...kids) => h('div', { class: `ph-phone ${cls}`, 'data-phase': p.phase, 'data-session': p.session }, ...kids);
  if (p.phase === 'choosing') {
    return card('ph-phone-big', phPatient(`${who} is choosing photos…`, '',
      h('p', {}, 'Pick the photos and videos on the phone, then tap Add. This page follows along.')));
  }
  if (p.phase === 'held') {
    return card('ph-warn', h('b', {}, `${who} picked ${p.total.toLocaleString()}, but they look like smaller copies, not the originals.`),
      h('div', { class: 'small' }, 'Nothing was sent yet. On the phone, tap Choose again and set Options to Current in the photo picker, or tap Send these anyway.'));
  }
  if (p.phase === 'preparing' && p.session === 'shortcut') {
    return card('ph-phone-big', phPatient(`${who} is about to send ${p.label ? p.label.toLowerCase() : 'whole years'}`, `${phSecs(p.for_s)} so far`,
      h('p', {}, 'The Hand-Down Drive shortcut opens on the phone and sends the photos one by one. If the phone asks, tap Allow.')));
  }
  if (p.phase === 'preparing') {
    return card('ph-phone-big', phPatient(`${who} is getting the photos ready to send`, `${phSecs(p.for_s)} so far`,
      h('p', {}, 'After Add is tapped, the phone copies every picked photo before it can send any. With hundreds of photos, or videos, that takes a few minutes. Nothing arrives here until it\'s done.'),
      h('p', { class: 'ph-patient-note' }, 'Please be patient: nothing is stuck. Keep the phone unlocked with its page open, and the photos start arriving here on their own.')));
  }
  const ok = w.net === 'ok';
  const app = p.session.startsWith('localsend-');  // sent with the LocalSend app: there is no page to open again
  const code = () => !ok ? null : h('img', { class: 'ph-qr-again', src: qrSrc, alt: 'QR code to open the page on the phone again', width: 150, height: 150 });
  const quiet = p.stale && app ? h('div', { class: 'ph-warn small' }, `${who} hasn't sent anything for ${phSecs(p.quiet_s)}. Unlock it and keep LocalSend open on the screen.`) : p.stale ? h('div', { class: 'ph-warn small' }, `${who} hasn't sent anything for ${phSecs(p.quiet_s)}. Its screen may have turned off: unlock it and keep the page open.`,
    phNetName(w) ? ` Check that it's on the Wi-Fi ${phNetName(w)}.` : '',
    ok ? ' If the page was closed, scan the code again and pick the same photos: what\'s already here is skipped and a half-sent file carries on.' : '', code()) : null;
  if (p.phase === 'checking') {
    return card('ph-phone-big', phPatient(`${p.total ? `${who} picked ${p.total.toLocaleString()}. ` : ''}Checking which are new…`, '', quiet));
  }
  if (p.phase === 'picker_failed') {
    return card('ph-warn', h('b', {}, `${who}'s photo picker closed without handing over the photos.`),
      h('div', { class: 'small' }, 'Usually the phone ran out of space while copying them, or photos kept in iCloud couldn\'t be downloaded. Pick fewer at a time (about 100). To give back the space it used, close the page on the phone and scan the code again.'), code());
  }
  if (p.phase === 'sending') {
    const line = `Receiving ${Math.min(p.batch_total, p.batch_done + 1).toLocaleString()} of ${p.batch_total.toLocaleString()} from ${who}` + (p.label ? ` (${p.label})` : '');
    // the Hand-Down Drive shortcut (whole years) counts files, not bytes: no sizes and no time left
    const sub = [phNumbers(p.pct, p.batch_bytes_sent, p.batch_bytes, p.stale ? '' : fmtEta(p.secs_left)),
      p.have ? `${p.have.toLocaleString()} already here` : '', p.failed ? `${p.failed} failed` : ''].filter(Boolean).join(' · ');
    return card('ph-phone-big' + (p.stale ? ' stale' : ''), h('div', { class: 'ph-line' }, line), phBar(p.pct || (p.stale ? 0 : null), p.stale), h('div', { class: 'small muted ph-numbers' }, sub), quiet);
  }
  const n = Math.max(0, p.total - p.have - p.skipped);
  const left = Math.max(0, n - p.sent);
  if (p.phase === 'stopped' && left && app) {
    return card('ph-warn ph-phone-stopped', h('b', {}, `${who} stopped: ${p.sent.toLocaleString()} of ${n.toLocaleString()} sent, ${left.toLocaleString()} still to go.`),
      h('div', { class: 'small' }, 'To send the rest, pick the same photos in LocalSend again and tap Hand-Down Drive. What\'s already here is skipped.'));
  }
  if (p.phase === 'stopped' && left) {
    return card('ph-warn ph-phone-stopped', h('b', {}, `${who} stopped: ${p.sent.toLocaleString()} of ${n.toLocaleString()} sent, ${left.toLocaleString()} still to go.`),
      h('div', { class: 'small' }, `To send the rest, use the page on the phone if it's still open.${ok ? ' Otherwise scan the code again and pick the same photos: what\'s already here is skipped.' : ''}`), code());
  }
  if (p.phase === 'done' || p.phase === 'stopped' || p.phase === 'finished') {
    const sent = p.sent.toLocaleString();
    return card('ph-phone-done', `✓ ${who} finished: ${sent} sent` + (p.have ? `, ${p.have.toLocaleString()} were already here` : '') + (p.failed ? `, ${p.failed} didn't make it` : '') + '.',
      h('div', { class: 'small muted' }, app ? (p.failed ? 'In LocalSend, tap the ones that didn\'t make it to try again.' : 'You can close LocalSend on the phone.')
        : p.phase === 'finished' ? 'The phone is finished. Close its browser tab so it can remove its copies.'
        : 'Tap Done on the phone when there\'s nothing more to send.'));
  }
  return null;
}

// How to build the Hand-Down Drive shortcut by hand, once (docs/phone-shortcut.md has the same steps). A new shortcut
// that only has the name does nothing: the phone page says so when it runs without reaching the computer.
const PH_SHORTCUT = [
  ['Make the shortcut', [
    'In the Shortcuts app tap +. Tap the name at the top, choose Rename and type Hand-Down Drive (exactly).',
    'Everything below is an action: tap Search Actions (at the bottom), type its name and tap it. Blue words in an action are filled in by tapping them. "Base", "Job" and the like are variables: tap a field, then choose the variable (or the earlier action\'s result) from the list above the keyboard.']],
  ['Start', [
    'Set Variable: name it Base, value Shortcut Input. (If Shortcut Input isn\'t offered, tap ⓘ at the bottom, turn on Show in Share Sheet, and set the input to Text.)',
    'Get Contents of URL: URL = Base, then type job right after it (no space).',
    'Get Dictionary Value: Value for do in Contents of URL. Then Set Variable: Do.',
    'Get Dictionary Value: Value for years in Contents of URL. Then Set Variable: Years.',
    'If: Do is count.']],
  ['Inside If (counting)', [
    'Repeat with Each: item in Years.',
    'Inside the repeat: Get Dictionary Value from in Repeat Item → Date (Specified Date: that value) → Set Variable From.',
    'Get Dictionary Value to in Repeat Item → Date → Set Variable To.',
    'Get Dictionary Value year in Repeat Item → Set Variable Year.',
    'Find Photos: Add Filter → Date Taken is between From and To.',
    'Count: Items in Photos.',
    'Get Contents of URL: Base + count?year= + Year + &n= + Count.']],
  ['Under Otherwise (sending)', [
    'Repeat with Each: item in Years. Inside it, make From and To exactly as when counting.',
    'Find Photos: Date Taken is between From and To. Sort by Date Taken, Oldest First.',
    'Repeat with Each: item in Photos (this is Repeat Item 2).',
    'Inside it: Get Name of Repeat Item 2 → URL Encode → Set Variable Name.',
    'Get Details of Images: Date Taken of Repeat Item 2 → Format Date: ISO 8601, include time → URL Encode → Set Variable Taken.',
    'Get Contents of URL: Base + has?name= + Name + &modified= + Taken.',
    'Get Dictionary Value: send in Contents of URL. If: Dictionary Value is yes.',
    'Inside that If: Get Contents of URL: Base + upload?name= + Name + &modified= + Taken. Show More: Method POST, Request Body File, File = Repeat Item 2.',
    'After both repeats end: Get Contents of URL: Base + finished.']],
  ['Try it', [
    'Done. On the phone page tap Count my photos by year. The years should appear on the phone within a minute.',
    'Then share it so others get it in one tap: press and hold Hand-Down Drive › Share › Copy iCloud Link.']],
];
function phShortcutSteps() {
  return h('div', { class: 'small ph-steps-build' },
    h('p', {}, 'The phone page can only run a shortcut called Hand-Down Drive; it can\'t add one. Make it once on the iPhone with these steps (about 25 actions). A shortcut that only has the name does nothing.'),
    PH_SHORTCUT.map(([title, steps]) => [h('b', {}, title), h('ol', {}, steps.map((t) => h('li', {}, t)))]));
}

// The help for a phone that can't open the page: nearly always it's on another network than the computer.
function phNetName(w) { return (w.network && w.network.wifi !== false && w.network.name) || ''; }
function phWifiHelp(w, onCheck, onAddress, onCable) {
  const name = phNetName(w);
  const pub = w.network && w.network.public;
  const wired = w.network && w.network.wifi === false;
  const others = (w.ips || []).filter((ip) => ip !== w.ip);
  return [
    h('p', { class: 'ph-help-lead' }, h('b', {}, 'Your phone and computer need to be on the same Wi-Fi.')),
    h('ol', { class: 'ph-steplist' },
      h('li', {}, 'On the phone, open Settings › Wi-Fi and join ', name ? h('b', {}, name) : wired ? 'the Wi-Fi from the same router this computer is plugged into' : 'the Wi-Fi this computer is on', '.'),
      h('li', {}, 'Scan the code again, or reload the page on the phone.')),
    h('div', { class: 'row' }, h('button', { class: 'ph-check', onclick: onCheck }, 'Check again'), h('button', { class: 'link small', onclick: onCable }, 'Use a cable instead')),
    h('p', { class: 'ph-help-still' }, h('b', {}, 'Still won\'t open?')),
    h('ul', { class: 'small' },
      pub ? h('li', { class: 'ph-public' }, h('b', {}, 'Windows has this network set to Public, which usually keeps phones out. '), 'At home, change it: Settings › Network & internet › ', wired ? 'Ethernet' : 'Wi-Fi › this network\'s properties', ' › Private network.') : null,
      h('li', {}, h('b', {}, 'Guest Wi-Fi: '), 'guest networks keep devices apart. Put both on the main one.'),
      h('li', {}, h('b', {}, 'VPN: '), 'turn it off on the phone and on this computer while you import.'),
      h('li', {}, h('b', {}, 'No Wi-Fi around? '), 'Turn on the phone\'s hotspot, connect this computer to it, then press Check again.'),
      h('li', {}, h('b', {}, 'Windows Firewall: '), 'if you pressed Cancel when it asked about Hand-Down Drive, open Start, type "Allow an app through Windows Firewall", press Change settings and tick Hand-Down Drive under Private.'),
      others.length ? h('li', { class: 'ph-ips' }, h('b', {}, 'Another address: '), 'this computer has more than one. ', others.map((ip) => h('button', { class: 'link small', 'data-ip': ip, onclick: (e) => onAddress(e, ip) }, `Try ${ip}`))) : null),
  ];
}

async function phWifi(body, box, info) {
  const el = h('div', { class: 'ph-wifi' }, h('div', { class: 'muted small' }, 'Turning on Wi-Fi import…'));
  add(body, el);
  const start = (more) => api('/api/phones/wifi/start', { dest: (info.options || {}).dest, ...more });
  const useCable = async () => {
    const w = await api('/api/phones/wifi').catch(() => null);
    if (w && w.on && !w.phone_seen) await api('/api/phones/wifi/stop', { finish: true }).catch(() => {});
    PH.mode = 'cable';
    window.phonesPanel(box);
  };
  let st = info.wifi;
  if (!st || !st.on || (st.net === 'changed' && !st.phone_seen)) {
    try { st = await start(); } catch (e) {
      if (el.isConnected && e.status === 402) {  // the key dialog is already open; nothing went wrong here
        put(el, h('div', { class: 'ph-needs-key' }, h('p', {}, 'Importing from a phone needs a product key.'),
          h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => window.phonesPanel(box) }, 'Enter a key'))));
      } else if (el.isConnected) {
        put(el, h('div', { class: 'ph-warn ph-nostart', role: 'alert' }, h('b', {}, 'Wi-Fi import couldn\'t start'), h('p', {}, e.message),
          h('div', { class: 'row' }, h('button', { class: 'primary ph-retry', onclick: () => window.phonesPanel(box) }, 'Try again'),
            h('button', { class: 'link small', onclick: useCable }, 'Use a cable instead'))));
      }
      return;
    }
  }
  if (!st || !el.isConnected) return;
  const qrSrc = `/api/phones/qr.svg?t=${Date.now()}`;
  const qrImg = h('img', { class: 'ph-qr', src: qrSrc, alt: `QR code for ${st.url}`, width: 240, height: 240 });
  const status = h('div', { class: 'ph-wifi-status', 'aria-live': 'polite' });
  const recv = h('div', { class: 'ph-recv' });
  const years = h('div', { class: 'ph-years-box', 'aria-live': 'polite' });
  const hint = h('div', { class: 'ph-hints' });
  const join = h('li', { class: 'ph-join' });
  const netBox = h('div', { class: 'ph-net', 'aria-live': 'polite' });
  const helpBody = h('div', { class: 'ph-help-body' });
  const help = h('details', { class: 'ph-tip ph-help' }, h('summary', {}, 'Page won\'t open on the phone?'), helpBody);
  let helpShown = false;  // it opens by itself once; closed by hand, it stays closed
  let netKey = null;
  const checkAgain = async (e) => {
    const r = await busy(e.currentTarget, 'Checking…', () => guard(() => start()));
    if (!r) return;
    if (r.url !== st.url) { window.phonesPanel(box); return; }
    if (el.isConnected) toast('The code is still good. Scan it again with the phone on the same Wi-Fi.');
  };
  const otherAddress = async (e, ip) => {
    if (await busy(e.currentTarget, 'Switching…', () => guard(() => start({ ip })))) window.phonesPanel(box);
  };
  const drawNet = (w) => {  // only when something changed, so nothing moves under the pointer
    const key = JSON.stringify([w.net, w.network, w.ips, w.phone_seen]);
    if (key === netKey) return;
    netKey = key;
    const name = phNetName(w);
    const wired = w.network && w.network.wifi === false;
    put(join, 'Put the phone on the same Wi-Fi as this computer', name ? [': ', h('b', { class: 'ph-ssid' }, `📶 ${name}`)] : '.',
      wired ? h('span', { class: 'small muted' }, ' This computer is on a network cable, so use the Wi-Fi from the same router.') : null);
    put(helpBody, phWifiHelp(w, checkAgain, otherAddress, useCable));
    put(netBox, w.net === 'none' ? h('div', { class: 'ph-warn' }, h('b', {}, 'This computer lost its network'), h('div', { class: 'small' }, 'Connect it to the same Wi-Fi as the phone. The import carries on by itself.'))
      : w.net === 'changed' ? h('div', { class: 'ph-warn' }, h('b', {}, 'This computer is on another network now'), h('div', { class: 'small' }, 'The phone needs a new code. Connect both to the same Wi-Fi first.'),
        h('button', { class: 'ph-check', onclick: checkAgain }, 'Make a new code')) : null);
  };
  const flow = h('div', { class: 'ph-focus-view' });
  const trouble = h('div', { class: 'ph-trouble', role: 'alert' });  // the photo drive can't take anything: shown whatever else is
  const finish = h('button', { class: 'primary ph-finish', onclick: async (e) => {
    const r = await busy(e.currentTarget, 'Finishing…', () => guard(() => api('/api/phones/wifi/stop', { finish: true })));
    if (!r) return;
    PH.mode = null;
    if (document.activeElement === document.body) finish.focus();  // working buttons lose the focus: hand it to the result
    phWifiOver(body, box, r);
  } }, 'Finish');
  // under the workflow, outside the part that is redrawn at every look, so "Cancelling…" stays until it's done
  let cancelling = false;  // the looks meanwhile draw nothing: the old code would flash by
  const cancel = h('button', { class: 'ph-cancel', title: 'Stops the import. What already arrived stays in your library.', onclick: async (e) => {
    cancelling = true;
    const r = await busy(e.currentTarget, 'Cancelling…', () => guard(() => api('/api/phones/wifi/stop', { cancel: true })));
    cancelling = false;
    if (!r || seq !== PH.seq || !el.isConnected) return;
    PH.mode = null;
    const came = phWifiResult(r);
    if (came.added || came.already || came.failed) { phWifiOver(body, box, r); return; }
    phAway(r);  // nothing came in: back to the start, with a new code
    toast('Import cancelled. Nothing was copied.');
    window.phonesPanel(box);
  } }, 'Cancel');
  const roam = h('p', { class: 'small muted ph-roam' }, 'You can use the rest of Hand-Down Drive meanwhile. The bar at the bottom shows how far it is.');
  const aloud = h('div', { class: 'ph-say', role: 'status' });  // the steps without a big title of their own, for screen readers
  const foot = h('div', { class: 'ph-focus-foot', hidden: true }, roam, cancel, aloud);
  const seq = PH.seq;
  const askBox = h('div', { class: 'ph-ask-box', role: 'alert' });
  const drawAsk = (w) => {  // a phone waits in LocalSend for a yes; redrawn only when the question changes
    const a = w.localsend && w.localsend.ask && w.localsend.ask.new != null ? w.localsend.ask : null;
    if (askBox.dataset.id === (a ? a.id : '')) return;
    askBox.dataset.id = a ? a.id : '';
    const say = (yes) => async (e) => {
      const r = await busy(e.currentTarget, yes ? 'Letting it in…' : 'Saying no…', () => guard(() => api('/api/phones/wifi/answer', { id: a.id, yes })));
      if (r && seq === PH.seq && el.isConnected) draw(r);
    };
    put(askBox, a ? h('div', { class: 'ph-ask' },
      h('b', {}, `${a.device} "${a.who}" wants to send ${plural(a.total, 'photo or video', 'photos and videos')}`),
      h('div', { class: 'small muted' }, !a.new ? 'All of them are in your library already.' : a.new < a.total ? `${a.new.toLocaleString()} are new. The rest are in your library already and are skipped.` : 'All of them are new.'),
      h('div', { class: 'row' }, h('button', { class: 'primary ph-let-in', onclick: say(true) }, 'Let it in'), h('button', { class: 'ph-keep-out', onclick: say(false) }, 'No'))) : null);
  };
  const near = h('p', { class: 'small ph-near', hidden: true }, '✓ A phone with LocalSend open can see this computer.');
  const app = !st.localsend ? null : h('div', { class: 'ph-app' },
    h('h3', {}, 'iPhone or iPad: use the free LocalSend app ',
      infoTip('Safari copies every photo you pick on an iPhone and may not give that space back. LocalSend makes copies while it sends, so the iPhone needs room for the photos you picked, but it clears them when it\'s done. Send a few hundred at a time if the iPhone is nearly full.')),
    h('ol', { class: 'ph-steplist' },
      join,
      h('li', {}, h('b', {}, 'First time: '), 'point the Camera at the code and tap ', h('b', {}, 'Get LocalSend'), ' on the page that opens.'),
      h('li', {}, 'In LocalSend, tap ', h('b', {}, 'Send'), ' › ', h('b', {}, 'Media'), ' and pick your photos.'),
      h('li', {}, 'Tap ', h('b', {}, 'Hand-Down Drive'), ' under Nearby devices. The photos arrive here.')),
    near,
    h('details', { class: 'ph-tip ph-app-help' }, h('summary', {}, 'Hand-Down Drive isn\'t in the list?'),
      h('ul', { class: 'small' },
        h('li', {}, 'Keep this page open, and put the iPhone on the same Wi-Fi as this computer.'),
        h('li', {}, 'On the iPhone, open Settings › Privacy & Security › Local Network and turn on LocalSend.'),
        h('li', {}, 'Close LocalSend and open it again.'),
        h('li', {}, 'Guest Wi-Fi and VPNs keep devices apart. Use the main Wi-Fi and turn the VPN off.'))));
  put(el,
    trouble,
    netBox,
    askBox,
    h('div', { class: 'ph-wifi-cols' },
      h('div', { class: 'ph-qr-box' }, qrImg, h('div', { class: 'small muted' }, 'Or type this into the phone\'s browser:'), h('code', { class: 'ph-url', 'data-url': st.url }, st.url)),
      h('div', {},
        app,
        app ? h('h3', {}, 'Android: use the phone\'s browser') : null,
        h('ol', { class: 'ph-steplist' },
          app ? null : join,
          h('li', {}, 'Open the phone\'s Camera and point it at the code. Tap the link that pops up.'),
          h('li', {}, 'On the page that opens, tap ', h('b', {}, 'Choose photos and videos'), ' and pick them. Keep that page open until it says Done.')),
        status, hint, help,
        h('details', { class: 'ph-tip' }, h('summary', {}, 'iPhone: send the originals'),
          h('p', { class: 'small' }, 'In the photo picker, tap Options and choose Current. Otherwise the iPhone sends smaller JPG copies and squeezes videos. The phone page checks what was picked and stops to ask before sending copies. It can\'t see the setting itself, so a camera set to save JPG (Settings › Camera › Formats › Most Compatible) is asked too. Live Photos arrive as the still photo; for the whole Live Photo, use the cable.')),
        h('details', { class: 'ph-tip' }, h('summary', {}, 'Send whole years'),
          h('p', { class: 'small' }, 'On the phone page, tick the years to send instead of picking photos one by one. iPhone does this with the free Hand-Down Drive shortcut; Android picks the Camera folder.')),
        h('details', { class: 'ph-tip ph-build' }, h('summary', {}, 'Build the iPhone shortcut'), phShortcutSteps()))),
    years,
    flow,
    foot,
    recv,
    h('div', { class: 'row ph-finish-row' }, finish, h('span', { class: 'small muted' }, 'Once your phone has opened the page you can leave this one: photos keep coming in, and the bar at the bottom shows how far it is.')));
  const draw = (w) => {
    if (cancelling) return true;
    if (!w.on) {
      if (phHasResult(w)) { phWifiOver(body, box, w); return false; }
      phFocus(box, false);
      el.classList.remove('focusing');
      put(el, h('div', { class: 'ph-warn ph-off', role: 'alert' }, h('p', {}, w.stopped_reason === 'idle' ? 'Wi-Fi import turned itself off after 30 minutes without a phone. ' : 'Wi-Fi import is off.'),
        h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => window.phonesPanel(box) }, 'Turn it on again'))));
      return false;
    }
    // nobody has the code yet and the computer moved to another network: the page makes a new one by itself
    if (w.net === 'changed' && !w.phone_seen) { window.phonesPanel(box); return false; }
    drawNet(w);
    drawAsk(w);
    near.hidden = !(w.localsend && w.localsend.nearby);
    help.hidden = !!w.phone_seen;
    if (w.firewall_hint && !helpShown) { helpShown = true; help.open = true; }
    const phones = phLive(w);
    if (trouble.dataset.code !== ((w.trouble || {}).code || '')) {
      trouble.dataset.code = (w.trouble || {}).code || '';
      put(trouble, w.trouble ? h('div', { class: 'ph-warn' }, h('b', {}, w.trouble.error), ' ',
        h('span', { class: 'small' }, 'What the phone sent before is safe. '), copyDetailsButton(w.trouble.error_id, 'Copy error details')) : null);
    }
    // from the first pick on the phone to the finish screen the page shows the workflow: its steps and the step it's
    // on, nothing of the setup. The way out is Cancel.
    const going = phones.filter((p) => !PH_OVER.includes(p.phase));
    const focus = phones.length > 0;
    // `added` is ahead of `in_library` from the last photo's arrival until the scan (a few seconds later) is done
    const adding = focus && !going.length && (w.scanning || w.active.length > 0 || w.added > w.in_library);
    phFocus(box, focus);
    el.classList.toggle('focusing', focus);
    foot.hidden = !focus || (!going.length && !adding);
    cancel.hidden = !going.length;  // once everything has arrived there's nothing left to cancel
    roam.hidden = !adding && !going.some((p) => PH_BUSY.includes(p.phase));
    const tell = going.map((p) => { const who = p.device || 'The phone'; return p.stale ? `${who} went quiet` : { sending: `Receiving photos from ${who}`, held: `${who} is waiting for an answer`, stopped: `${who} stopped`, picker_failed: `${who} couldn't hand over the photos` }[p.phase]; }).filter(Boolean).join('. ');
    if (aloud.textContent !== tell) aloud.textContent = tell;
    if (focus && !going.length && !adding) {
      phFinale(flow, box, phWifiResult(w));
      return true;
    }
    const yp = w.years && w.years.plan;
    const errors = () => {  // (a drive that can't take anything has its own banner)
      const list = (w.errors || []).filter((e) => !w.trouble || e.error !== w.trouble.error).slice(-3);
      return list.length ? h('div', { class: 'ph-warn small ph-reasons' }, list.map((e) => h('div', {}, e.name ? `${e.name}: ` : '', e.error))) : null;
    };
    if (focus) {
      const at = adding ? 3 : Math.min(...going.map((p) => PH_STEP[p.phase]));
      phUpdate(flow, phStepper(['Pick on the phone', 'Phone gets them ready', 'Sending', 'Adding to your library', 'Done'], at),
        going.map((p) => phWifiPhone(p, w, qrSrc)),
        adding ? h('div', { class: 'ph-phone ph-phone-big', 'data-phase': 'adding' }, phPatient('Adding what came in to your library…', '',
          h('p', {}, `${plural(phWifiResult(w).added, 'photo or video', 'photos and videos')} received. They show up in your library in a moment.`))) : null,
        yp && yp.copies ? h('div', { class: 'ph-warn small ph-copies' }, `${plural(yp.copies, 'file', 'files')} from the shortcut look like smaller copies, not the originals. If the iPhone's camera is set to Most Compatible, they are the originals. Otherwise import those years by cable.`) : null,
        going.length && !going.some((p) => PH_BUSY.includes(p.phase)) ? errors() : null);
    } else put(flow);
    phUpdate(status,
      w.active.length
        ? h('div', { class: 'ph-active-list small muted' }, w.active.slice(0, 4).map((a) => h('div', { class: 'ph-active' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), `Receiving ${a.name} · ${Math.round((a.done / Math.max(1, a.size)) * 100)}%`)))
        : w.phone_seen ? h('div', { class: 'ph-connected' }, `✓ ${(w.devices || []).join(', ') || 'A phone'} connected. Waiting for photos…`)
          : h('div', { class: 'ph-none' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), 'Waiting for your phone… It shows here as soon as the page opens on it.'),
      w.scanning ? h('div', { class: 'ph-adding small' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), 'Adding what came in to your library…')
        : w.in_library && phNews(w) ? h('div', { class: 'small muted ph-inlib' }, `✓ ${plural(w.in_library, 'photo is', 'photos are')} in your library already.`) : null);
    put(hint,
      !w.private ? h('div', { class: 'ph-warn small' }, 'This computer\'s address doesn\'t look like a home network. Wi-Fi import works on home Wi-Fi, not on public or office networks.') : null);
    // a Shortcut run shows as a phone card (phone_state, session "shortcut"); before that, what it counted
    put(years, w.years && w.years.counts && w.years.counts.length && !yp ? h('div', { class: 'small muted ph-years' }, `The phone counted ${w.years.counts.reduce((a, r) => a + r.count, 0).toLocaleString()} photos and videos in ${plural(w.years.counts.length, 'year', 'years')}. Waiting for years to be picked on the phone…`) : null);
    const news = phNews(w);  // after Import more the page starts fresh
    const came = phWifiResult(w);
    put(recv, news && ((w.received || []).length || w.added || w.dupes) ? [
      h('div', { class: 'ph-big' }, h('b', {}, `${came.added.toLocaleString()} received`), came.already ? h('span', { class: 'muted' }, ` · ${came.already.toLocaleString()} already in your library`) : null),
      errors()] : null);
    finish.hidden = !(news && (came.added || came.already || came.failed));  // nothing to finish yet
    finish.textContent = news && came.added ? `Finish: add ${plural(came.added, 'photo or video', 'photos and videos')}` : 'Finish';
    return true;
  };
  draw(st);
  const poll = async () => {
    if (seq !== PH.seq) return;
    // left the page: the import goes on by itself, and turns off when the phone is done (WifiReceiver._watch)
    if (!el.isConnected) { jobsPill(); return; }
    const w = await api('/api/phones/wifi').catch(() => null);
    if (seq !== PH.seq || !el.isConnected) return;
    if (w && !draw(w)) return;
    PH.wifiTimer = setTimeout(poll, 1500);
  };
  PH.wifiTimer = setTimeout(poll, 1500);
}
