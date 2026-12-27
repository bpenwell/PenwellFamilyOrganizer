'use strict';
/* Import from phone (phones.py): copy new photos and videos off a phone over Wi-Fi, whole albums with the free Immich app (the first choice)
   or picked ones with the free LocalSend app, or off a memory card that's plugged in. Only what isn't in the library yet is copied, and nothing is deleted from the phone.
   Every photo is saved to the drive and read back as it arrives: nobody has to press anything to keep it, and the page
   says so. Then the app reads them and sorts them into the family's folders by itself, and the finish screen shows the
   years they're in. */

const PH = { source: null, timer: null, wifiTimer: null, seq: 0, info: null, met: {},
  running: new Set(), told: { url: '', added: 0 }, away: null, sample: [] };

// which app the page explains: Immich, until somebody picks the other one
const phWhole = () => PH.app !== 'localsend';

window.phonesCardStatus = () => 'Whole albums, or photos you pick';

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
  const cut = wifi ? (st.phones || []).some((p) => p.phase === 'sending' || (p.phase === 'stopped' && p.total - p.have - p.skipped > p.sent)) || phWifiResult(st).cut : st.phase !== 'done';
  const bad = (st.errors || []).length;
  const text = [n ? `${wifi ? phTally(n, 0) : phTally(n, st.dupes, phNotCopied(st))}.` : '',
    cut ? 'The import stopped before the end.' : '', bad && (wifi || !n || !phNotCopied(st)) ? `${plural(bad, 'file')} didn't copy.` : ''].filter(Boolean).join(' ');
  if (n) toastAction(text, 'See them', () => { const query = wifi ? phQuery(st) : ''; if (wifi) phAway(st); else PH.dismissed = true; phSee(query); });
  else if (text) toastAction(text, 'Open import', () => window.openPhones());
  else if (!wifi || (st.phones || []).some((p) => p.have)) toast('Nothing new came in from the phone.');
}

// ---------------------------------------------------------------- the import workflow
// The steps show from the moment the page opens to the finish screen. Once an import starts, the page shows only that
// import: the steps along the top, the one under way big below.
// Adding a phone's photos to the library isn't one of them: it goes on in the background, and the next batch doesn't wait for it.
const PH_FLOW = ['Connect the phone', 'Pick photos', 'Saving to the drive', 'Done'];
const PH_CARD_FLOW = ['See what\'s new', 'Saving to the drive', 'Adding to your library', 'Done'];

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
    else if (o.nodeType === Node.ELEMENT_NODE && o.dataset.tip && o.dataset.tip === n.dataset.tip) return;  // an ⓘ somebody may be reading
    else if (o.nodeType === Node.TEXT_NODE) { if (o.data !== n.data) o.data = n.data; }
    else {
      for (const a of [...o.attributes]) if (!n.hasAttribute(a.name) && a.name !== 'open') o.removeAttribute(a.name);
      for (const a of n.attributes) if (o.getAttribute(a.name) !== a.value) o.setAttribute(a.name, a.value);
      phUpdate(o, ...n.childNodes);
    }
  });
  old.slice(now.length).forEach((o) => o.remove());
}

// one quiet line while an import runs: what to leave alone until it's done
const PH_MEANWHILE = 'You can use the rest of Hand-Down Drive meanwhile. A bar at the bottom then shows how far the import is. If you press Cancel, what already arrived stays.';
const phMeanwhile = () => infoTip(PH_MEANWHILE, 'What can I do meanwhile?');
const phStay = (words, tip = phMeanwhile()) => h('div', { class: 'ph-stay' }, svgIcon('phone'), h('span', {}, words), tip);
// the bar of an import, from a phone or a card. pct null: something is going on, but nobody knows how far it is
function phBar(pct, still) {
  return h('div', { class: 'bar big ph-glisten-bar' + (pct == null ? ' ph-unknown' : '') + (still ? ' ph-still' : ''), role: 'progressbar', 'aria-label': 'Import progress',
    'aria-valuemin': 0, 'aria-valuemax': 100, 'aria-valuenow': pct == null ? null : Math.round(pct) }, h('i', { style: { width: `${(pct || 0).toFixed(1)}%` } }));
}
// how far the app is with photos that were saved: reading them into the library, then sorting them (phones.Settling)
function phSettling(s, what = 'them') {
  const known = s && s.step && s.total, sorting = !!s && s.step === 'sorting';
  return { pct: known ? Math.min(100, (s.done / s.total) * 100) : null,
    line: `${sorting ? 'Sorting' : 'Adding'} ${what} ${sorting ? 'into your folders' : 'to your library'}${known ? `: ${Math.min(s.done, s.total).toLocaleString()} of ${s.total.toLocaleString()}` : '…'}` };
}
// the same for what goes on behind the finish screen or the next batch of a phone
const phBehind = (w, what) => phSettling(w.scanning ? w.settling : null, what);
// What an import did, in one line: how many were looked at, then how many of them were new. `there` were on the drive
// before and `failed` didn't copy; neither is part of `saved`. `going`: it isn't over, so the numbers still grow.
function phTally(saved, there, failed = 0, { going = false, docs = 0 } = {}) {
  const all = saved + there + failed;
  const some = (n) => going ? n.toLocaleString() : plural(n, 'photo');
  const soFar = going ? ' so far' : '';
  const papers = docs ? plural(docs, 'document') : '';
  if (all === saved) return `${[saved || !docs ? some(saved) : '', papers].filter(Boolean).join(' and ')} saved to your drive${soFar}`;
  if (all === failed) return `${papers ? `${papers} saved to your drive, ` : ''}${some(failed)} didn't copy`;
  return [`${some(all)} checked${soFar}`,
    saved ? `${saved.toLocaleString()} new ${saved === 1 ? 'one' : 'ones'}${papers ? ` and ${papers}` : ''} saved to your drive`
      : failed ? `${there.toLocaleString()} already on your drive` : `${all === 1 ? '' : 'all '}already on your drive`,
    !saved && papers ? `${papers} saved` : '', failed ? `${failed.toLocaleString()} didn't copy` : ''].filter(Boolean).join(', ');
}
// photos and videos of a card or drive that didn't copy (`errors` can hold documents and edit files too)
const phNotCopied = (st) => Math.min((st.errors || []).filter((e) => e.name).length, Math.max(0, (st.media || 0) - st.added - st.dupes - (st.removed || 0)));
const phNumbers = (pct, done, total, eta) => [`${Math.round(pct)}%`, total ? `${fmtBytes(done)} of ${fmtBytes(total)}` : '', eta].filter(Boolean).join(' · ');

// the glistening wait: big words with a shine across them, a shimmering bar, and a word to be patient
function phPatient(title, sofar, ...more) {
  return h('div', { class: 'ph-patient' },
    h('div', { class: 'ph-patient-title ph-glisten', role: 'status' }, title),  // only this is read out, not the ticking time
    sofar ? h('div', { class: 'ph-patient-time' }, sofar) : null,
    h('div', { class: 'ph-shimmer', 'aria-hidden': 'true' }, h('i')),
    ...more);
}

// Photos with one filter on: what just came in, or one year of the library
async function phShow(filter) {
  phStop();
  // only videos: the Photos tab leaves those out unless it's asked for them
  const r = withVideos() ? null : await api('/api/photos?' + new URLSearchParams({ ...filter, novideo: '1', limit: '1' })).catch(() => null);
  resetFilterOnly();
  if (r && r.total === 0) S.f.kind = 'video';
  Object.assign(S.f, filter);
  S.q = ''; S.view = 'photos'; S.mode = 'search';
  const q = $('header.top input[type=search]');
  if (q) q.value = '';
  renderView();
}
const phShown = (query) => api('/api/phones/shown' + query).catch(() => null);
async function phSee(query) {
  const s = await phShown(query);
  if (s && s.since) return phShow({ since: s.since });
  phStop(); resetFilterOnly(); S.q = ''; S.mode = 'gallery'; openTab('photos');
}

// The page opened from somewhere else in the app always starts with the phone; phDraw alone keeps the card being looked at.
window.phonesPanel = function phonesPanel(box) {
  PH.source = null;
  PH.picking = !!PH.pickNext;  // Names and tags sends people here to pick folders on that drive
  PH.pickNext = false;
  return phDraw(box);
};

async function phDraw(box) {
  phStop();
  const seq = ++PH.seq;
  // everything that's known without asking is there at once; the code and the network's name fill in a moment later
  const ui = phSetup();
  const body = h('div', { class: 'ph-body' }, PH.source || PH.running.size ? null : ui.el);
  put(box, h('div', { class: 'ph-head' }, h('h2', { tabindex: '-1' }, PH.picking || String(PH.source).startsWith('pick:') ? 'From drive' : PH.source ? 'Import' : 'From phone')), body,
    PH.source || PH.picking ? null : window.phAlways(() => { PH.app = 'immich'; phDraw(box); }));
  const info = await guard(() => api('/api/phones'));
  if (seq !== PH.seq || !body.isConnected) return;
  if (!info) {
    put(body, h('div', { class: 'ph-warn', role: 'alert' }, h('p', {}, 'This page couldn\'t load.'),
      h('div', { class: 'row' }, h('button', { class: 'primary', onclick: () => phDraw(box) }, 'Try again'))));
    return;
  }
  PH.info = info;
  if (info.cant) { put(body, h('p', { class: 'ph-warn' }, info.cant)); return; }
  const job = info.job;
  if (job && (['working', 'paused', 'waiting', 'stopping'].includes(job.state) || job.phase === 'adding')) { phProgress(body, box); return; }
  const w = info.wifi;
  const phoneBusy = phUnderWay(w);
  if (phoneBusy) PH.source = null;  // a phone that is sending comes before the card
  if (job && ['done', 'stopped', 'failed'].includes(job.phase) && !PH.dismissed && !phoneBusy) { phFinale(body, box, phCardResult(job)); return; }
  if (PH.picking && !phoneBusy) { phPick(body, box); return; }
  if (PH.source) {
    const card = (info.sources || []).find((x) => x.id === PH.source);
    if (card) { (card.airdrop ? phAirDrop : phCard)(body, box, card); return; }
    phCardGone();
  }
  // Wi-Fi import turned itself off while the family was elsewhere: say what came in, until they've seen it
  if (w && !w.on && phHasResult(w)) { phWifiOver(body, box, w); return; }
  put(body, ui.el);
  phWifi(ui, body, box, info);
}

// ---------------------------------------------------------------- a memory card
// One quiet line for each card that's in the computer. A card isn't a way to choose: without one there's no line.
function phFound(sources, box) {
  return sources.filter((x) => !x.picked && !x.airdrop).map((x) => h('p', { class: 'ph-found', 'data-source': x.id }, h('span', { 'aria-hidden': 'true' }, '💾 '), 'Found ', h('b', {}, x.label || x.name), '. ',
    h('button', { class: 'link', onclick: async () => {
      const w = await api('/api/phones/wifi').catch(() => null);
      // a phone that's already connected keeps sending in the background; otherwise nothing needs Wi-Fi any more
      if (w && w.on && !w.phone_seen) await api('/api/phones/wifi/stop', { finish: true }).catch(() => {});
      PH.dismissed = true;  // the last import's finish screen has been seen
      PH.source = x.id;
      phDraw(box);
    } }, 'Import from it')));
}
// what the source is called in the texts of the page: a memory card, folders on another drive, or AirDrop
const phIs = (id, card, drive, air) => String(id).startsWith('pick:') ? drive : id === 'airdrop' ? air : card;

function phCardGone() {
  const drive = String(PH.source).startsWith('pick:');
  PH.source = null;
  toast(drive ? 'That drive isn\'t connected any more. Plug it back in to import from it.' : 'The memory card was taken out. Put it back in to import from it.');
}

// ---------------------------------------------------------------- another drive: which one, then which folders
// ---------------------------------------------------------------- AirDrop, on a Mac (airdrop.py)
function phAirOffer(box) {
  return h('div', { class: 'ph-other ph-air-offer' }, h('div', {}, h('b', {}, 'A few photos on an iPhone?'), h('span', { class: 'muted' }, ' Send them to this Mac with AirDrop.')),
    h('button', { class: 'ph-air-open', onclick: async (e) => {
      const r = await busy(e.currentTarget, 'Opening…', () => guard(() => api('/api/phones/airdrop', {})));
      if (!r) return;
      const w = await api('/api/phones/wifi').catch(() => null);
      if (w && w.on && !w.phone_seen) await api('/api/phones/wifi/stop', { finish: true }).catch(() => {});
      PH.dismissed = true;
      PH.source = r.source;
      phDraw(box);
    } }, 'Use AirDrop'));
}

function phAirDrop(body, box, card) {
  const b = (t) => h('b', {}, t);
  const preview = h('div', { class: 'ph-preview' });
  const watching = h('div', { class: 'ph-wifi-status', 'aria-live': 'polite' }, phWaiting('photos'));
  const steps = [
    ['On the iPhone, open ', b('Photos'), ', pick your photos and tap the Share button.',
      infoTip('AirDrop suits up to about 100 photos at a time. For more, send whole albums over Wi-Fi instead.')],
    ['Tap ', b('Options'), ' at the top, turn on ', b('All Photos Data'), ' and tap ', b('Done'), '.',
      infoTip('Without it, photos can arrive without their place, and Live Photos without their moving part.')],
    ['Tap ', b('AirDrop'), ', then ', b(card.computer || 'this Mac'), '. If the Mac asks, press ', b('Accept'), ' and pick Downloads.',
      infoTip('Is the Mac not in the list? Open Finder, press Go › AirDrop, and let everyone find this Mac. Wi-Fi and Bluetooth must be on, on both.')],
  ];
  put(body, h('div', { class: 'ph-steps-top' }, phStepper(PH_CARD_FLOW, 0)),
    h('div', { class: 'ph-card ph-air' },
      h('div', { class: 'ph-card-head' }, h('h3', {}, 'AirDrop from an iPhone'),
        h('button', { class: 'link ph-back', onclick: () => window.phonesPanel(box) }, 'Send over Wi-Fi instead')),
      h('ol', { class: 'ph-how' }, steps.map((kids, i) => h('li', {}, h('span', { class: 'ph-flow-dot', 'aria-hidden': 'true' }, String(i + 1)), h('div', {}, kids)))),
      watching, preview));
  const seq = PH.seq;
  let sign = null;
  const look = async () => {
    const [a, inf] = await Promise.all([api('/api/phones/airdrop').catch((e) => ({ error: e.message })), api('/api/phones').catch(() => null)]);
    if (seq !== PH.seq || !preview.isConnected) return;
    if (inf && (phUnderWay(inf.wifi) || !(inf.sources || []).some((x) => x.id === card.id))) { phDraw(box); return; }
    if (a.error) { phUpdate(watching, h('div', { class: 'ph-warn' }, a.error)); PH.timer = setTimeout(look, 3000); return; }
    phUpdate(watching, a.arriving ? h('div', { class: 'ph-none' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), h('span', {}, 'Photos are arriving…'))
      : a.count ? h('p', { class: 'small muted' }, 'These came with AirDrop in the last day. Send more, and they show here too.') : phWaiting('photos'));
    // looked through again only once everything that is arriving is here
    if (!a.arriving && a.sign !== sign) {
      sign = a.sign;
      if (a.count) phPreview(preview, card.id, box, true); else put(preview);
    }
    PH.timer = setTimeout(look, 2000);
  };
  look();
}

const PH_PICK_FLOW = ['Pick folders', 'See what\'s new', 'Saving to the drive', 'Adding to your library', 'Done'];

function phOther(box) {
  return h('div', { class: 'ph-other' }, h('div', {}, h('b', {}, 'Photos on another drive?'), h('span', { class: 'muted' }, ' Pick the folders you want.')),
    h('button', { class: 'ph-pick-open', onclick: async () => {
      const w = await api('/api/phones/wifi').catch(() => null);
      if (w && w.on && !w.phone_seen) await api('/api/phones/wifi/stop', { finish: true }).catch(() => {});
      PH.dismissed = true;
      PH.source = null;
      PH.picking = true;
      phDraw(box);
    } }, 'Import from another drive'));
}

async function phPick(body, box) {
  const seq = PH.seq;
  const list = h('div', { class: 'ph-drives' }, h('div', { class: 'muted small' }, 'Looking for drives…'));
  const where = h('div', { class: 'ph-pick-tree' });
  put(body, h('div', { class: 'ph-steps-top' }, phStepper(PH_PICK_FLOW, 0)),
    h('div', { class: 'ph-card ph-pick' },
      h('div', { class: 'ph-card-head' }, h('h3', {}, 'Which drive are they on?'),
        h('button', { class: 'link ph-back', onclick: () => window.phonesPanel(box) }, 'Import from a phone instead')),
      list, where));
  const data = await guard(() => api('/api/drives'));
  if (seq !== PH.seq || !body.isConnected || !data) return;
  const drives = data.drives.filter((d) => !S.drive || d.volume_id !== S.drive.volume_id);
  const show = async (d) => {
    PH.pickDrive = d.volume_id;
    put(where, h('div', { class: 'muted small' }, 'Reading its folders…'));
    const r = await guard(() => api('/api/folders/quick?volume_id=' + encodeURIComponent(d.volume_id)));
    if (seq !== PH.seq || PH.pickDrive !== d.volume_id) return;
    if (!r) { put(where); return; }
    const kept = (PH.picks || {})[d.volume_id];
    const tree = folderTree(d.volume_id, { first: r.folders, picked: kept || null });
    const go = h('button', { class: 'primary big ph-pick-go', onclick: async (e) => {
      const p = tree.picked();
      const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/phones/pick', { volume_id: d.volume_id, ...p })));
      if (!st) return;
      PH.picks = { ...PH.picks, [d.volume_id]: p };
      PH.picking = false;
      PH.source = st.source;
      phDraw(box);
    } }, 'See what\'s new');
    const say = h('span', { class: 'small muted' });
    const count = () => { const p = tree.picked(); go.disabled = !p.take.length; say.textContent = !p.take.length ? 'Tick the folders you want.' : `${p.take[0] === '' ? 'The whole drive' : plural(p.take.length, 'folder')}${p.skip.length ? `, without ${plural(p.skip.length, 'folder')} inside` : ''}`; };
    tree.onchange = count;
    count();
    put(where, h('h3', {}, 'Which folders?', infoTip('Open a folder with the arrow to pick or leave out the ones inside. Folder names like “Fargo trip” stay on the photos as tags, and the app remembers the whole old path.')),
      tree.el, h('div', { class: 'row' }, go, say), h('p', { class: 'small muted' }, 'Nothing on that drive is changed. Photos you already have aren\'t copied again.'));
  };
  put(list, drives.length ? drives.map((d) => h('label', { class: 'ph-drive' }, h('input', { type: 'radio', name: 'ph-drive', value: d.volume_id, checked: PH.pickDrive === d.volume_id, onchange: () => show(d) }),
    h('span', {}, h('b', {}, `${d.label || 'Drive'} (${d.letter})`), h('span', { class: 'small muted' }, d.total ? `${fmtBytes(d.total - d.free)} used` : d.type))))
    : h('p', {}, 'No other drive is plugged in. Plug it in, then ', h('button', { class: 'link', onclick: () => phDraw(box) }, 'look again'), '.'));
  const last = drives.find((d) => d.volume_id === PH.pickDrive) || (drives.length === 1 ? drives[0] : null);
  if (last) { const r = list.querySelector(`input[value="${last.volume_id}"]`); if (r) r.checked = true; show(last); }
}
function phCard(body, box, card) {
  const preview = h('div', { class: 'ph-preview' });
  put(body, h('div', { class: 'ph-steps-top' }, card.picked ? phStepper(PH_PICK_FLOW, 1) : phStepper(PH_CARD_FLOW, 0)),
    h('div', { class: 'ph-card' },
      h('div', { class: 'ph-card-head' }, h('h3', {}, `💾 ${card.label || card.name}`),
        card.picked ? h('button', { class: 'link ph-back', onclick: () => { PH.source = null; PH.picking = true; phDraw(box); } }, 'Change the folders')
          : h('button', { class: 'link ph-back', onclick: () => window.phonesPanel(box) }, 'Import from a phone instead')),
      card.picked && card.closed.length ? h('p', { class: 'ph-warn small' }, `${plural(card.closed.length, 'folder')} wouldn't open and ${card.closed.length === 1 ? 'is' : 'are'} left out: ${card.closed.join(', ')}.`) : null,
      preview));
  phPreview(preview, card.id, box);
  const seq = PH.seq;
  const poll = async () => {
    const inf = await api('/api/phones').catch(() => null);
    if (seq !== PH.seq || !body.isConnected) return;
    if (inf && (phUnderWay(inf.wifi) || !(inf.sources || []).some((x) => x.id === card.id))) { phDraw(box); return; }
    PH.timer = setTimeout(poll, 3000);
  };
  PH.timer = setTimeout(poll, 3000);
}

async function phPreview(el, sourceId, box, refresh) {
  const seq = PH.seq;
  const pv = PH.pv = (PH.pv || 0) + 1;  // only the latest look at a card draws
  put(el, h('div', { class: 'ph-reading' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), phIs(sourceId, 'Looking at the card…', 'Looking through the folders…', 'Looking at what came in…')));
  let p;
  for (let i = 0; ; i++) {
    p = await api(`/api/phones/preview?source=${encodeURIComponent(sourceId)}${refresh && i === 0 ? '&refresh=1' : ''}`).catch((e) => ({ state: 'error', error: e.message, error_id: e.errorId }));
    if (seq !== PH.seq || pv !== PH.pv || !el.isConnected || PH.source !== sourceId) return;
    if (p.state === 'ready' || p.state === 'error') break;
    put(el, h('div', { class: 'ph-reading' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }),
      p.state === 'checking' ? `Found ${plural(p.found, 'file')}. Checking which are new…` : p.found ? `${phIs(sourceId, 'Looking at the card', 'Looking through the folders', 'Looking at what came in')}… ${plural(p.found, 'file')} so far` : phIs(sourceId, 'Looking at the card…', 'Looking through the folders…', 'Looking at what came in…'),
      h('div', { class: 'small muted' }, 'With thousands of photos this can take a minute or two the first time.')));
    await new Promise((r) => setTimeout(r, 700));
  }
  if (p.state === 'error') {
    put(el, h('div', { class: 'ph-warn' }, p.error, ' ', p.error_id ? copyDetailsButton(p.error_id, 'Copy error details') : null,
      h('div', { class: 'row' }, h('button', { onclick: () => phPreview(el, sourceId, box, true) }, 'Try again'))));
    return;
  }
  const again = h('button', { class: 'link small', onclick: () => phPreview(el, sourceId, box, true) }, 'Look again');
  const drive = !!p.folders;
  // documents stay on the other drive unless somebody ticks this
  const docs = p.documents ? h('input', { type: 'checkbox', class: 'ph-docs' }) : null;
  const docsRow = docs ? h('label', { class: 'ph-docs-row' }, docs, h('span', {}, h('b', {}, 'Include documents'),
    h('span', { class: 'muted' }, ` · ${p.documents.toLocaleString()} PDF, Word and similar ${p.documents === 1 ? 'file' : 'files'}, ${fmtBytes(p.doc_bytes)}`)),
  infoTip('They go into a folder of their own on your drive, “Imported documents”, and show in the Documents tab. Without this they stay on the other drive.')) : null;
  const go = h('button', { class: 'primary big ph-go', onclick: async (e) => {
    const st = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/phones/import', { source: sourceId, dest: dest.value, name: name.value, documents: !!(docs && docs.checked) })));
    if (!st) return;
    PH.dismissed = false;
    PH.sample = p.thumbs ? p.sample.filter((x) => x.kind === 'photo').slice(0, 5).map((x) => `/api/phones/thumb?source=${encodeURIComponent(sourceId)}&key=${encodeURIComponent(x.key)}`) : [];
    phProgress(box.querySelector('.ph-body') || el, box);
  } });
  const dest = h('input', { type: 'text', class: 'ph-dest', value: (PH.info.options || {}).dest || 'From phones', spellcheck: 'false', 'aria-label': 'Folder on the drive' });
  const name = h('input', { type: 'text', class: 'ph-name', value: p.label, spellcheck: 'false', 'aria-label': phIs(sourceId, 'Folder for this card', '', 'Folder for these photos') });
  enterPresses(go, dest, name);
  const sayGo = () => {
    const what = [p.new ? plural(p.new, 'photo') : '', docs && docs.checked ? plural(p.documents, 'document') : ''].filter(Boolean);
    go.textContent = `Import ${what.join(' and ')}`;
    go.hidden = !what.length;
  };
  if (docs) docs.addEventListener('change', sayGo);
  sayGo();
  if (!p.new && !p.already && !p.removed && docs) {
    put(el, h('div', { class: 'ph-allin' }, h('b', {}, 'There are no photos or videos in these folders.'), docsRow, h('div', { class: 'row' }, go), h('div', { class: 'small' }, again)));
    return;
  }
  if (!p.new) {
    put(el, h('div', { class: 'ph-allin' }, h('b', {}, p.already ? `${p.removed ? '' : '✓ '}${phTally(0, p.already)}` : `Nothing new on ${p.label}`),
      p.removed ? h('div', { class: 'small ph-left-out' }, phLeftOut(p.removed, phIs(sourceId, 'this card', 'that drive', 'your phone'))) : null,
      h('div', { class: 'small' }, again),
      docsRow, docs ? h('div', { class: 'row' }, go) : null,
      drive && p.already && typeof window.mergeOffer === 'function' ? window.mergeOffer(sourceId.slice(5)) : null,
      drive && p.already ? h('div', { class: 'row' }, h('button', { class: 'ph-names', onclick: async (e) => {
        const r = await busy(e.currentTarget, 'Adding…', () => guard(() => api('/api/phones/names', { source: sourceId })));
        if (r) toast(`${plural(r.kept, 'photo')} now ${r.kept === 1 ? 'has its' : 'have their'} folder names as tags.`);
      } }, 'Add their folder names as tags')) : null));
    return;
  }
  const where = h('code', { class: 'small ph-where' });
  const month = (p.months[0] || {}).month || '2024-07';
  const showWhere = () => { where.textContent = `${dest.value.trim() || 'From phones'}\\${name.value.trim() || 'Card'}\\${month}\\IMG_1234.HEIC`; };
  dest.addEventListener('input', showWhere); name.addEventListener('input', showWhere); showWhere();
  const grid = h('div', { class: 'ph-grid' }, p.sample.map((s) => h('div', { class: 'ph-tile', title: `${s.name}${s.date ? ' · ' + fmtDate(s.date) : ''}` },
    p.thumbs && s.kind === 'photo' ? h('img', { src: `/api/phones/thumb?source=${encodeURIComponent(sourceId)}&key=${encodeURIComponent(s.key)}`, alt: '', loading: 'lazy' })
      : h('span', { class: 'ph-tile-name' }, s.kind === 'video' ? '▶ ' : '', s.name))));
  put(el,
    h('div', { class: 'ph-summary' },
      h('div', { class: 'ph-big' }, h('b', {}, p.already ? `${plural(p.new + p.already, 'photo')} checked, ${p.new.toLocaleString()} new` : plural(p.new, 'new photo')),
        h('span', { class: 'muted' }, ` · ${fmtBytes(p.bytes)}`)),
      h('div', { class: 'muted' }, again),
      p.removed ? h('div', { class: 'small muted ph-left-out' }, phLeftOut(p.removed, phIs(sourceId, 'this card', 'that drive', 'your phone'))) : null),
    p.vault_locked ? h('div', { class: 'ph-warn small ph-vault' }, 'Your hidden photos are locked, so the app can\'t tell if any of these are among them. ',
      'To check, unlock them in Manage › Share and back up › Hidden photos, then press Look again.') : null,
    drive ? h('div', { class: 'ph-months ph-folders small' }, p.folders.slice(0, 12).map((f) => h('span', { class: 'pill', title: f.path }, `${f.path.split('/').pop() || 'Top of the drive'} · ${f.count.toLocaleString()}`)),
      p.folders.length > 12 ? h('span', { class: 'muted' }, `and ${plural(p.folders.length - 12, 'more folder')}`) : null)
      : p.months.length > 1 ? h('div', { class: 'ph-months small' }, p.months.slice(0, 18).map((m) => h('span', { class: 'pill' }, `${m.month === 'Date unknown' ? m.month : fmtMonth(m.month)} · ${m.count.toLocaleString()}`))) : null,
    grid,
    p.new > p.sample.length ? h('div', { class: 'small muted' }, `Showing the newest ${p.sample.length}.`) : null,
    h('details', { class: 'ph-where-box' }, h('summary', {}, 'Where they go: ', h('code', { class: 'small ph-sorted' }, (PH.info.sorts_into || 'Photos').replace(/\//g, '\\'))),
      drive ? h('p', { class: 'small muted' }, 'Folder names like “Fargo trip” stay on the photos as tags, and each photo remembers its whole old path.') : [
        h('p', { class: 'small muted' }, 'First to ', where),
        h('label', { class: 'ph-row' }, h('span', {}, 'Folder at the top of the drive'), dest),
        h('label', { class: 'ph-row' }, h('span', {}, phIs(sourceId, 'Folder for this card', '', 'Folder for these photos')), name)],
      h('p', { class: 'small muted' }, 'The app then sorts them into your folders. Live Photos keep their video and editing files next to them. Nothing is ever overwritten.')),
    docsRow, h('div', { class: 'row' }, go));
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
  const sub = h('div', { class: 'small muted ph-card-sub' });
  const pause = h('button', { class: 'ph-pause' }, 'Pause');
  const stop = h('button', { class: 'ph-stop', title: 'Stops the import. What is copied so far stays in your library.' }, 'Cancel');
  const steps = h('div', {});
  const setStep = (at) => phUpdate(steps, phStepper(PH_CARD_FLOW, at + 1));
  setStep(0);
  phUpdate(bar, phBar(null));
  watchJobs();  // the bottom bar picks it up now, not at its next look
  const card = h('div', { class: 'ph-progress' }, title, bar, line, sub,
    h('div', { class: 'row ph-card-row' }, pause, stop),
    phStay(phIs(PH.source, 'Leave the card in until it\'s done.', 'Leave the drive plugged in until it\'s done.', 'You can use the rest of the app meanwhile.')));
  put(el, h('div', { class: 'ph-steps-top' }, steps), card);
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
      setStep(1);
      const go = phSettling(st.settling);
      say(title, go.line);
      phUpdate(bar, phBar(go.pct));
      say(line, '');
      sub.textContent = phTally(st.added, st.dupes, phNotCopied(st), { docs: st.docs_added });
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
      say(sub, [stopping ? 'What\'s copied so far is kept.' : paused ? 'Press Resume to carry on where it was.' : '',
        st.added || st.dupes || phNotCopied(st) ? phTally(st.added, st.dupes, phNotCopied(st), { going: true }) : ''].filter(Boolean).join(' · '));
      PH.timer = setTimeout(tick, 500);
      return;
    }
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    phDraw(box);  // the finish screen
  };
  tick();
}

// ---------------------------------------------------------------- the finish screen
// When an import is over the page shows what came in and the next step, nothing else. The same screen for a phone
// and for a card, from one result: { added, already, failed, errors, unsent, ok, folder, adding, ... }.
const PH_OVER = ['done', 'finished'];

function phCardResult(st) {
  const errors = st.errors || [];
  const ok = st.phase === 'done';
  return { added: st.added, docs: st.docs_added || 0, docsFolder: st.docs_folder, already: st.dupes, removed: st.removed || 0, failed: errors.length, missed: phNotCopied(st), errors, error_id: st.error_id, ok, unsent: ok ? 0 : Math.max(0, (st.media || 0) - st.added - st.dupes - (st.removed || 0) - errors.length),
    query: '', adding: false, card: true, drive: String(PH.source).startsWith('pick:') ? String(PH.source).slice(5) : null, again: 'Press Import again to try these. What was copied isn\'t copied twice.', airdrop: st.source === 'AirDrop', from: st.source === 'AirDrop' ? 'your phone' : phIs(PH.source, 'the card', 'the other drive'),
    pics: ok && !errors.length ? PH.sample : [], away: () => {
      PH.dismissed = true;
      PH.source = ok && !errors.length ? null : PH.source;  // something is left on it: Import more goes back to the card
    } };
}

// skipped, but not because it's here: never counted as "already on the drive"
const phLeftOut = (n, from) => n === 1
  ? `1 left out because it was deleted or hidden before. Keep it on ${from} if you still want it.`
  : `${n.toLocaleString()} left out because they were deleted or hidden before. Keep them on ${from} if you still want them.`;

// a page closed halfway and opened again is a new session from the same phone: the old one no longer counts, as long as
// the new pick is at least as big (two phones can both be called "iPhone")
function phReplaced(p, phones) {
  if (['choosing', 'preparing'].includes(p.phase) && p.quiet_s > 600) return true;  // its page was closed (QUIET_PICK)
  return !PH_OVER.includes(p.phase) && (p.quiet_s > 25 || p.phase === 'stopped') && phones.some((q) => q !== p && q.device === p.device && q.for_s <= p.quiet_s
    && (!['sending', 'checking', 'held'].includes(p.phase) || (PH_OVER.includes(q.phase) && q.total >= p.total)));
}
// what was already on the finish screen when "Import more" (or See them) was pressed: never shown twice
function phAway(w) {
  PH.away = { url: w.url, last: ((w.received || [])[0] || { i: -1 }).i, over: !w.on, added: w.added, dupes: w.dupes, removed: w.removed, phones: Object.fromEntries((w.phones || []).map((p) => [p.session, p])) };
}
const phBase = (w) => PH.away && PH.away.url === w.url ? PH.away : null;
const phQuery = (w) => `?after=${phNews(w) && phBase(w) ? phBase(w).last : -1}`;  // what came in since then (`shown`)
const phSamePick = (p, a) => !!a && (p.phase === a.phase || (PH_OVER.includes(p.phase) && PH_OVER.includes(a.phase))) && !PH_BUSY.includes(p.phase) && ['total', 'sent', 'have', 'failed'].every((k) => p[k] === a[k]);
// the phones that matter now: not cancelled, not replaced, and not already seen on a finish screen
function phLive(w) {
  const phones = (w.phones || []).filter((p) => p.phase !== 'cancelled');
  const base = phBase(w);
  return phones.filter((p) => !phReplaced(p, phones) && !(base && phSamePick(p, base.phones[p.session])));
}
// the app on the phone that sends these photos, or '' for the page the code opens in its browser
const phApp = (p) => p.session.startsWith('localsend-') ? 'LocalSend' : p.session.startsWith('immich-') ? 'Immich' : '';
const phUnderWay = (w) => !!w && w.on && phLive(w).some((p) => !PH_OVER.includes(p.phase));
const phNews = (w) => { const b = phBase(w); return !b || (!b.over && (w.added > b.added || w.dupes > b.dupes || w.removed > b.removed || phLive(w).length > 0)); };

// what came in since the last finish screen (or since the code was first shown)
function phWifiResult(w) {
  const base = (phNews(w) && phBase(w)) || { added: 0, dupes: 0, removed: 0, phones: {} };
  const phones = (w.phones || []).filter((p) => p.phase !== 'cancelled');
  const page = (p) => !phApp(p);  // the phone page counts these itself, the apps can't
  const now = phones.filter((p) => !phReplaced(p, phones));
  const before = (session, k) => (base.phones[session] || {})[k] || 0;
  const since = (list, k) => list.reduce((n, p) => n + Math.max(0, p[k] - before(p.session, k)), 0);
  const added = w.added - base.added;
  const dupes = w.dupes - base.dupes;
  // photos an interrupted first try sent are "already here" for the second try, but they came in with this import
  const old = phones.filter((p) => !now.includes(p));
  // (LocalSend's batches say so themselves, by batch: `again`)
  const again = now.reduce((n, p) => n + Object.entries(p.again || {}).reduce((m, [s, k]) => m + Math.max(0, k - before(s, 'sent')), 0), 0);
  const resent = since(old.filter(page), 'sent') + again;
  const gone = since(now, 'removed');
  const already = Math.max(0, since(now, 'have') - gone - resent) + dupes;
  const removed = now.some(page) ? Math.max(gone, w.removed - base.removed) : gone + w.removed - base.removed;
  const fresh = now.filter((p) => !phSamePick(p, base.phones[p.session]));  // newest first
  // a file that failed and then came through on a later try is not a failure
  const here = new Set((w.received || []).map((r) => r.name));
  const bad = new Map((w.errors || []).filter((e) => !here.has(e.name)).map((e) => [e.name, e]));
  const failed = phones.length ? since(now, 'failed') : bad.size;
  const cut = now.filter((p) => ['sending', 'checking', 'held', 'stopped'].includes(p.phase));
  // Immich broke off in the middle of a photo, and hasn't sent anything since
  const broke = now.some((p) => p.cut && !now.some((q) => q !== p && q.device === p.device && q.for_s < p.for_s));
  // Cancel while Immich was sending: it never says how many are left, so nothing counts as missing, but this wasn't all of it
  const halted = fresh.some((p) => p.phase === 'stopped' && phApp(p) === 'Immich');
  const left = (p) => Math.max(0, p.total - p.have - p.skipped - p.sent - p.failed);
  const unsent = now.reduce((n, p) => n + (p.phase === 'sending' ? left(p) : p.unsent || 0), 0);
  // each phone's own share, once they have names or there are more of them
  const by = new Map();
  for (const p of now) if (phApp(p) === 'Immich') by.set(p.device, (by.get(p.device) || 0) + Math.max(0, p.sent - before(p.session, 'sent')));
  const from = [...by].filter(([, n]) => n > 0);
  const named = from.filter(([d]) => (phOf(w, d) || {}).named);
  return { fromWhom: from.length > 1 ? from.map(([d, n]) => `${n.toLocaleString()} from ${d}`).join(' · ') : named.length ? `From ${named[0][0]}` : '',
    why: fresh.map((p) => phWhy(p.device, w)).find(Boolean) || null,
    added, already, removed, failed, missed: failed, skipped: since(now, 'skipped'), errors: failed ? [...bad.values()].slice(-failed) : [], error_id: null, unsent,
    cut: broke, halted, ok: !broke && !unsent && !cut.some((p) => p.phase !== 'sending' || left(p)), query: phQuery(w),
    adding: w.adding || (w.on && (w.scanning || w.added > w.in_library)), w, open: w.on && !w.closing, app: phApp(fresh.find((p) => !page(p)) || { session: '' }),
    batches: fresh.map((p) => p.sent - before(p.session, 'sent')).filter((n) => n > 0),
    again: 'Tap Try again on the phone, or pick them again. What came in isn\'t copied twice.',
    paths: (w.prints || []).filter((r) => r.path).map((r) => r.path).slice(0, added), away: () => phAway(w) };
}
function phHasResult(w) {
  if (!phNews(w)) return false;
  const r = phWifiResult(w);
  return !!(r.added || r.already || r.removed || r.failed || r.skipped || r.unsent);
}

// Draws the finish screen in `host`. Asked again with the same result (the page looks every 1.5 s) it only lets the
// buttons work once the photos are in the library, so a focused button stays focused and nothing is read out twice.
function phFinale(host, box, r) {
  const sig = JSON.stringify([r.added, r.docs, r.already, r.removed, r.failed, r.skipped, r.unsent, r.ok, r.cut, r.halted, r.query, r.fromWhom, r.why && r.why.title]);
  let el = host.querySelector(':scope > .ph-finale');
  const fresh = !el || el.phSig !== sig;
  if (fresh) {
    const had = box.contains(document.activeElement);
    el = phDone(r, box);
    el.phSig = sig;
    // stopped halfway: the steps weren't all done, so they aren't shown as if they were
    put(host, r.ok && !r.failed ? h('div', { class: 'ph-steps-top' }, phStepper(r.card ? PH_CARD_FLOW : PH_FLOW, 5)) : null, el);
    const title = el.querySelector('.ph-done-title');
    // the button just pressed is gone: carry on from the result (which reads it out). Otherwise only say it, once.
    if (had) title.focus({ preventScroll: true });
    else setTimeout(() => { el.querySelector('.ph-say').textContent = title.textContent; }, 200);
    window.scrollTo({ top: 0 });
    if (r.adding && r.open) phFan(el, { pics: phArrived(r) });  // they can't be looked at in the library yet, but here they are
  }
  el.phAway = r.away;
  el.querySelectorAll('.ph-see, .ph-clear').forEach((b) => { b.disabled = !!r.adding; });
  phTimes(el.querySelector('.ph-times'), r.w && r.added ? r.w.timing : null);
  const behind = el.querySelector('.ph-adding');
  behind.hidden = !r.adding;
  if (r.adding && r.w) { const go = phBehind(r.w); phUpdate(behind, h('p', { class: 'ph-behind-line' }, go.line), phBar(go.pct)); }
  if (!r.adding && !el.phReady) {
    el.phReady = true;
    watchJobs();  // the bottom bar lets go of the import now, not at its next look
    if (S.lib && S.lib.stats) refreshLib().catch(() => {});
    if (!el.querySelector('.ph-fan img')) phFan(el, r);
    if (r.added) phYears(el, r);
  }
}

// Where the time of the last batch went (importclock.py): one sentence, the steps behind it. More is known a while after
const phTook = (s) => s < 60 ? `${s} s` : `${Math.floor(s / 60)} min${s % 60 ? ` ${s % 60} s` : ''}`;
function phTimes(el, t) {
  const sig = JSON.stringify(t || null);
  if (el.phSig === sig) return;
  el.phSig = sig;
  el.hidden = !t;
  if (!t) return;
  const row = (x) => h('tr', {}, h('td', {}, x.label), h('td', {}, phTook(x.secs)), h('td', {}, x.part == null ? '' : `${x.part}%`));
  put(el, h('summary', {}, t.line), h('table', {}, h('tbody', {}, t.rows.map(row), t.after.length ? h('tr', {}, h('th', { colspan: 3 }, 'After they were saved')) : null, t.after.map(row))),
    t.speed ? h('p', { class: 'small muted' }, `${t.speed}.`) : null);
}

function phDone(r, box) {
  const ok = r.ok && !r.failed;
  const saved = r.added + (r.docs || 0);
  const told = saved || r.already || (r.ok && r.missed);
  const title = told ? `${r.ok ? '' : 'Stopped: '}${phTally(r.added, r.already, r.missed, { docs: r.docs })}`
    : !r.ok ? 'Stopped before anything was saved' : r.failed ? 'Nothing was saved' : r.removed ? 'Nothing new was saved' : 'Nothing was imported';
  const many = (r.batches || []).length;
  const line = [r.fromWhom || '', r.app === 'LocalSend' && many > 1 ? `${r.batches[0].toLocaleString()} in the last batch` : '',
    r.unsent ? `${r.unsent.toLocaleString()} not ${r.card ? 'copied' : 'sent'} yet` : '',
    r.skipped ? `${plural(r.skipped, 'file')} ${r.skipped === 1 ? 'wasn\'t a photo or video' : 'weren\'t photos or videos'}` : ''].filter(Boolean).join(' · ');
  const pics = r.added && ((r.paths || []).length || (r.pics || []).length);
  const el = h('div', { class: 'ph-done ph-finale' + (ok ? '' : ' partly') },
    pics ? h('div', { class: 'ph-fan', 'aria-hidden': 'true' }) : null,
    h('div', { class: 'ph-check', 'aria-hidden': 'true' }, ok ? '✓' : '!'),
    h('h2', { class: 'ph-done-title', tabindex: '-1' }, title),
    saved ? h('p', { class: 'ph-safe' }, `Each one was read back from the drive to check it.${ok && !r.open ? ' You can close this page.' : ''}`) : null,
    r.halted ? h('p', { class: 'ph-not-here' }, 'Any that are left are still on your phone. Send them again any time: what came in isn\'t copied twice.') : null,
    line ? h('p', { class: 'muted ph-done-line' }, line) : null,
    r.removed ? h('p', { class: 'ph-left-out' }, phLeftOut(r.removed, r.card ? r.from || 'the card' : 'your phone')) : null,
    // the next batch comes first: with thousands of photos on the phone, someone is waiting to send it
    r.open && r.app ? h('div', { class: 'ph-next' }, h('b', {}, r.why ? r.why.title : r.app === 'Immich' ? (r.cut ? PH_GO_ON : 'Not everything here yet?') : ok ? 'Ready for the next batch' : 'Ready for the rest'),
      r.why ? h('p', {}, r.why.text, infoTip(r.why.tip, 'How can you tell?')) : r.app === 'Immich' ? h('p', {}, r.cut ? 'It stopped partway, and carries on by itself once Immich is on the screen again.' : `${PH_GO_ON}. To send others, choose more albums there.`, phStuck())
      : h('p', {}, 'In LocalSend, pick ', ok ? 'more photos' : 'them again', ' and tap ', h('b', {}, 'Hand-Down Drive'), '.',
        infoTip('LocalSend takes up to 999 at a time. You don\'t have to wait between batches, and photos you sent before are skipped.'))) : null,
    h('div', { class: 'ph-adding', hidden: true }, r.w ? null : [h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), 'Getting them ready to look at…']),
    r.added ? h('div', { class: 'ph-finale-row' },
      h('button', { class: 'primary big ph-see', onclick: () => { el.phAway(); phSee(r.query); } }, 'See them')) : null,
    r.docs ? h('div', { class: 'ph-finale-row' }, h('button', { class: 'big ph-see ph-see-docs' + (r.added ? '' : ' primary'), onclick: () => { el.phAway(); openDocumentsFor('', null, r.docsFolder); } }, 'See the documents')) : null,
    r.added ? h('div', { class: 'ph-years', hidden: true }) : null,
    h('details', { class: 'ph-times', hidden: true }),
    r.drive && typeof window.mergeOffer === 'function' ? window.mergeOffer(r.drive) : null,
    // photos from a phone: what to check before deleting them there, once everything that was picked is here
    r.added && r.airdrop ? h('p', { class: 'small muted ph-air-left' }, 'The copies in this Mac\'s Downloads folder are still there. The app never deletes those.') : null,
    r.added && (!r.card || r.airdrop) ? h('p', { class: 'ph-keep' }, 'These are on one drive. Keep them on your phone until you\'ve made a second copy.',
      ok && !r.skipped && typeof window.clearPhoneDialog === 'function' ? h('button', { class: 'link ph-clear', onclick: () => window.clearPhoneDialog() }, 'Before you clear your phone') : null) : null,
    !ok && !r.card && (r.failed || r.unsent) ? h('p', { class: 'ph-keep ph-not-here' }, 'The ones that didn\'t come in are only on your phone. Don\'t delete them there.') : null,
    r.failed ? h('details', { class: 'ph-errors' }, h('summary', {}, told && r.missed === r.failed ? 'See what didn\'t copy' : `${plural(r.failed, 'file')} didn't copy`),
      r.errors.length ? h('ul', { class: 'small' }, r.errors.slice(0, 30).map((e) => h('li', {}, e.name ? h('b', {}, e.name, ': ') : null, e.error))) : null,
      r.error_id ? copyDetailsButton(r.error_id, 'Copy error details') : null,
      h('p', { class: 'small muted' }, r.again)) : null,
    h('button', { class: 'link ph-more', onclick: async () => {
      el.phAway();
      await phDraw(box);
      const head = box.querySelector('.ph-head h2');
      if (head) head.focus({ preventScroll: true });
    } }, r.open && r.app ? 'Use another phone' : 'Import more'),
    h('div', { class: 'ph-say', role: 'status', 'aria-live': 'polite' }));
  return el;
}

// Proof that they're in the library: the years they went to, each a way into that year
async function phYears(el, r) {
  const s = await phShown(r.query);
  const box = el.querySelector('.ph-years');
  if (!s || !box || !el.isConnected || !(s.shown || s.not_shown)) return;
  const about = s.years.reduce((n, y) => n + y.about, 0);
  const year = (y) => h('button', { class: 'ph-year', title: y.y ? `Every photo from ${y.y}` : '', onclick: () => { el.phAway(); phShow({ year: y.y }); } },
    h('b', {}, y.y), h('span', { class: 'muted' }, ` ${y.n.toLocaleString()}`));
  put(box, s.shown ? h('p', {}, s.years.length > 1 ? 'They\'re in your library, sorted by year:' : `${s.shown === 1 ? 'It\'s' : 'They\'re'} in your library, under ${s.years[0].y}:`) : null,
    h('div', { class: 'ph-year-row' }, s.years.filter((y) => y.y).map(year)),
    about ? h('p', { class: 'small muted ph-about' }, `${about.toLocaleString()} came without a sure date, so ${about === 1 ? 'its year is' : 'their years are'} a guess.`,
      infoTip('Screenshots and pictures saved from messages often don\'t say when they were taken. They\'re shown by the date the phone gave them. Open one and press its date to fix it.')) : null,
    s.not_shown ? h('p', { class: 'small muted' }, `${plural(s.not_shown, 'file')} ${s.not_shown === 1 ? 'is' : 'are'} saved on the drive but too small to show as a photo.`) : null);
  box.hidden = false;
}

// previews of what just arrived, straight from where it was saved
const phArrived = (r) => ((r.w || {}).prints || []).filter((x) => x.kind === 'photo').slice(0, Math.min(5, r.added))
  .map((x) => `/api/phones/arrived?i=${x.i}&t=${Math.round(performance.timeOrigin)}`);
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

// The prints of a phone import, laid down as they land: up to eight, then a new one drops on top of the oldest, so none
// loads again. Only new photos (`w.prints`), and a place is made once there is something to put on it: most of what Immich
// sends the first time can be on the drive already, and empty places looked like photos that didn't load. It only
// decorates. A video gets a ▶ card, and a picture that doesn't load is left out.
const PH_PRINTS = 8;
function phPrints() {
  const el = h('div', { class: 'ph-prints', 'aria-hidden': 'true', hidden: true });
  const t = Date.now();  // the numbers start again with the next import: never a picture kept from this one
  let last = null;
  let turn = 0;
  let showing = false;
  const lay = (print) => {
    if (el.children.length < PH_PRINTS) { el.append(h('span', { class: 'ph-print-place' }, print)); el.hidden = !showing; return; }
    const slot = el.children[turn++ % PH_PRINTS];
    const under = [...slot.children];
    slot.append(print);
    setTimeout(() => under.forEach((u) => u.remove()), 700);  // once the new one covers it
  };
  el.phShow = (w, show) => {
    const base = phBase(w);
    const from = last ?? (base && !base.over ? base.last : -1);
    const came = (w.prints || []).filter((r) => r.i > from).reverse();
    showing = show;
    el.hidden = !show || !el.children.length;
    if (!show || !came.length) return;
    // empty places first, then two at each look: the photos on their way matter more
    const some = came.slice(-Math.max(2, PH_PRINTS - el.children.length));
    last = came.at(-1).i;
    some.forEach((r) => {
      if (r.kind === 'video') { lay(h('span', { class: 'ph-print ph-print-video' }, '▶')); return; }
      const img = h('img', { class: 'ph-print', alt: '' });
      img.onload = () => lay(img);
      img.src = `/api/phones/arrived?i=${r.i}&t=${t}`;
    });
  };
  return el;
}

// Wi-Fi import is off (Cancel or Finish pressed, or it ended by itself): the finish screen, waiting for the last scan
function phWifiOver(body, box, w) {
  phStop();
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
const PH_STEP = { choosing: 1, picker_failed: 1, preparing: 1, checking: 2, held: 2, sending: 2, stopped: 2 };  // which of PH_FLOW each is on

// under the bar: how far it is on the left, the library catching up on the right
const phFacts = (left, behind) => h('div', { class: 'ph-facts small muted' }, h('span', { class: 'ph-numbers' }, left), behind ? h('span', { class: 'ph-behind' }, behind) : null);
// what became of the photos that a title already counted
const phOutcome = (r) => [r.added ? `${r.already || r.failed ? `${r.added.toLocaleString()} new, saved` : 'All new and saved'} to your drive` : '',
  r.already ? `${r.already.toLocaleString()} already ${r.added ? 'there' : 'on your drive'}` : '', r.failed ? `${r.failed.toLocaleString()} didn't copy` : ''].filter(Boolean).join(' · ');
// what one phone says it is doing (its page reports it every second or so while it works). A phone whose page may be
// closed gets the code right on its card (qrSrc): the setup page is gone by then.
// On another network that code is dead, and the banner above offers a new one.
// `more`: what came in (`came`, when it's all from this phone) and what goes on in the background (`behind`)
const PH_GO_ON = 'Open Immich on your phone to continue';
function phWifiPhone(p, w, qrSrc, more = {}) {
  const who = p.device || 'The phone';
  const card = (cls, ...kids) => h('div', { class: `ph-phone ${cls}`, 'data-phase': p.phase, 'data-session': p.session }, ...kids);
  if (p.phase === 'choosing') {
    return card('ph-phone-big', phPatient(`${who} is choosing photos…`, '',
      h('p', {}, 'Pick the photos and videos on the phone, then tap Add.')));
  }
  if (p.phase === 'held') {
    return card('ph-warn', h('b', {}, `${who} picked ${p.total.toLocaleString()}, but they look like smaller copies, not the originals.`),
      h('div', { class: 'small' }, 'Nothing was sent yet. On the phone, tap Choose again and set Options to Current in the photo picker, or tap Send these anyway.'));
  }
  if (p.phase === 'preparing') {
    return card('ph-phone-big', phPatient(`${who} is getting the photos ready to send`, `${phSecs(p.for_s)} so far`,
      h('p', {}, 'The phone copies every picked photo before it sends the first. With hundreds of photos, or videos, that takes a few minutes.'),
      h('p', { class: 'ph-patient-note' }, 'Nothing is stuck. Keep the phone unlocked with its page open.')));
  }
  const ok = w.net === 'ok';
  const app = phApp(p);  // sent with the LocalSend app: there is no page to open again
  const code = () => !ok ? null : h('img', { class: 'ph-qr-again', src: qrSrc, alt: 'QR code to open the page on the phone again', width: 150, height: 150 });
  const quiet = p.stale && app ? h('div', { class: 'ph-warn small' }, `${who} hasn't sent anything for ${phSecs(p.quiet_s)}. Unlock it and keep LocalSend open on the screen.`) : p.stale ? h('div', { class: 'ph-warn small' }, `${who} hasn't sent anything for ${phSecs(p.quiet_s)}. Its screen may have turned off: unlock it and keep the page open.`,
    phNetName(w) ? ` Check that it's on the Wi-Fi ${phNetName(w)}.` : '',
    ok ? ' If the page was closed, scan the code again and pick the same photos: what\'s already saved is skipped.' : '', code()) : null;
  if (p.phase === 'checking') {
    return card('ph-phone-big', phPatient(`${p.total ? `${who} picked ${p.total.toLocaleString()}. ` : ''}Checking which are new…`, '', quiet));
  }
  if (p.phase === 'picker_failed') {
    return card('ph-warn', h('b', {}, `${who}'s photo picker closed without handing over the photos.`),
      h('div', { class: 'small' }, 'Usually the phone ran out of space while copying them, or photos kept in iCloud couldn\'t be downloaded. Pick fewer at a time (about 100). To give back the space it used, close the page on the phone and scan the code again.'), code());
  }
  if (p.phase === 'sending') {
    // the ones that are here and are being read back from the drive, beside the next ones coming in (LocalSend)
    const checking = (w.active || []).filter((a) => a.saving && a.device === p.device).length;
    if (p.open) {  // Immich doesn't say how many are coming: what has come in so far, from one phone counted since the last finish screen
      const still = p.stale || p.cut;
      const n = more.came ? more.came.added + more.came.already + more.came.failed : p.sent;
      const why = still ? phWhy(p.device, w) : null;
      return card('ph-phone-big' + (still ? ' stale' : ''), h('div', { class: 'ph-line' }, why ? why.title : still ? PH_GO_ON : `${plural(n, 'photo')} from ${who} so far`), phBar(still ? 0 : null, still),
        why ? h('div', { class: 'ph-why' }, why.text, infoTip(why.tip, 'How can you tell?'), h('div', { class: 'small muted ph-numbers' }, `${plural(n, 'photo')} saved so far. It carries on by itself.`))
          : still ? h('div', { class: 'small muted ph-numbers' }, `${who} stopped sending after ${plural(n, 'photo')}. It carries on by itself once Immich is on the screen again.`, phStuck())
          : phFacts(more.came ? phOutcome(more.came) : '', more.behind));
    }
    const all = checking && p.batch_done + checking >= p.batch_total;
    const line = all ? `Everything arrived. Checking the last ${checking > 1 ? checking.toLocaleString() : 'one'} on your drive`
      : `Receiving ${Math.min(p.batch_total, p.batch_done + checking + 1).toLocaleString()} of ${p.batch_total.toLocaleString()} from ${who}`;
    const sub = [phNumbers(p.pct, p.batch_bytes_sent, p.batch_bytes, p.stale ? '' : fmtEta(p.secs_left)),
      checking > 1 && !all ? `checking ${checking.toLocaleString()} on your drive` : ''].filter(Boolean).join(' · ');
    return card('ph-phone-big' + (p.stale ? ' stale' : ''), h('div', { class: 'ph-line' }, line), phBar(p.pct || (p.stale ? 0 : null), p.stale), phFacts(sub, more.behind), quiet);
  }
  const n = Math.max(0, p.total - p.have - p.skipped);
  const left = Math.max(0, n - p.sent);
  if (p.phase === 'stopped' && left && app) {
    return card('ph-warn ph-phone-stopped', h('b', {}, `${who} stopped: ${p.sent.toLocaleString()} of ${n.toLocaleString()} saved, ${left.toLocaleString()} still to go.`),
      h('div', { class: 'small' }, 'To send the rest, pick the same photos in LocalSend again and tap Hand-Down Drive. What\'s already saved is skipped.'));
  }
  if (p.phase === 'stopped' && left) {
    return card('ph-warn ph-phone-stopped', h('b', {}, `${who} stopped: ${p.sent.toLocaleString()} of ${n.toLocaleString()} saved, ${left.toLocaleString()} still to go.`),
      h('div', { class: 'small' }, `To send the rest, use the page on the phone if it's still open.${ok ? ' Otherwise scan the code again and pick the same photos: what\'s already saved is skipped.' : ''}`), code());
  }
  if (p.phase === 'done' || p.phase === 'stopped' || p.phase === 'finished') {
    return card('ph-phone-done', `✓ ${who} finished: ${phTally(p.sent, Math.max(0, p.have - p.removed), p.failed)}.`,
      h('div', { class: 'small muted' }, app === 'Immich' ? (p.failed ? 'Immich sends the ones that didn\'t copy again next time.' : 'You can close Immich on the phone once it shows nothing left to back up.')
        : app ? (p.failed ? 'Pick the same photos in LocalSend again: only the ones that didn\'t copy are sent.' : 'You can close LocalSend on the phone.')
        : p.phase === 'finished' ? 'The phone is finished. Close its browser tab so it can remove its copies.'
        : 'Tap Done on the phone when there\'s nothing more to send.'));
  }
  return null;
}

function phNetName(w) { return (w.network && w.network.wifi !== false && w.network.name) || ''; }

// The help for a phone that can't find this computer, the most likely reason first.
const PH_ROOM = 'check that your phone has free space. Photos kept in iCloud are downloaded to the phone before they\'re sent.';
const phKeepOpen = (more = '') => infoTip(`Phones pause an app that isn't on the screen. Immich carries on by itself when you open it again. If it doesn't, ${PH_ROOM}${more}`, 'Why?');
// nothing came for a while: often the phone is full (Immich fills it with originals from iCloud, and stops)
const phStuck = () => infoTip(`Is Immich open already? Then ${PH_ROOM} Once there's room, Immich carries on.`, 'Still stopped?');
function phWifiHelp(w, onCheck, onAddress) {
  const name = phNetName(w);
  const wired = w.network && w.network.wifi === false;
  const app = phWhole() ? 'Immich' : 'LocalSend';
  const others = (w.ips || []).filter((ip) => ip !== w.ip);
  const item = (title, ...kids) => h('li', {}, h('b', {}, `${title}: `), ...kids);
  return [
    h('ul', {},
      item('Same Wi-Fi', 'on the phone, open Settings › Wi-Fi and join ', name ? h('b', {}, name) : wired ? 'the Wi-Fi from the router this computer is plugged into' : 'the one this computer is on', '. If you see 5G or LTE at the top of the phone\'s screen, it\'s on mobile data and can\'t reach this computer.'),
      w.network && w.network.public ? h('li', { class: 'ph-public' }, h('b', {}, 'Windows has this network set to Public: '), 'that usually keeps phones out. At home, open Settings › Network & internet › ',
        wired ? 'Ethernet' : 'Wi-Fi › this network\'s properties', ' and pick Private network.') : null,
      item('iPhone', `open Settings › Privacy & Security › Local Network and turn on ${app}.`),
      app === 'Immich' ? item('The address', 'type all of it, from http:// to the numbers after the last colon.') : null,
      item(app, 'close it and open it again. Keep this page open too.'),
      item('Guest Wi-Fi or a VPN', 'both keep devices apart. Use the main Wi-Fi, and turn the VPN off on the phone and here.'),
      S.os === 'mac' ? item('This Mac', 'open System Settings › Privacy & Security › Local Network and turn on Hand-Down Drive. If the Mac\'s firewall is on, allow Hand-Down Drive there too.')
        : S.os === 'linux' ? item('Firewall', 'if this computer has one turned on, let ports 53317, 53319 and 8766 to 8768 through for your home network.')
        : item('Windows Firewall', 'if you pressed Cancel when it asked about Hand-Down Drive, open Start, type "Allow an app through Windows Firewall", press Change settings and tick Hand-Down Drive under Private.'),
      item('No Wi-Fi around', 'turn on the phone\'s hotspot, connect this computer to it, then press Check again.'),
      others.length ? h('li', { class: 'ph-ips' }, h('b', {}, 'Another address: '), 'this computer has more than one. ', others.map((ip) => h('button', { class: 'link', 'data-ip': ip, onclick: (e) => onAddress(e, ip) }, `Try ${ip}`))) : null,
      app === 'Immich' ? item('Still nothing', 'press "Photos you pick" above and send them with LocalSend instead.') : item('Can\'t use the app', 'the page the code opens can send photos too.')),
    h('button', { class: 'ph-check', onclick: onCheck }, 'Check again'),
  ];
}

// The start of the page, drawn before anything is known: the steps, a place for the code, and what to do. phWifi
// fills it in where it stands, so nothing jumps.
function phSetup() {
  const ui = {
    steps: h('div', { class: 'ph-steps-top' }, phStepper(PH_FLOW, 0)),
    banners: h('div', { class: 'ph-banners' }),
    qr: h('div', { class: 'ph-qr-frame' }, h('i'), h('i'), h('i')),
    url: h('code', { class: 'ph-url' }, '\u00a0'),
    pick: h('div', { class: 'ph-apps', role: 'group', 'aria-label': 'What to send' }),
    how: h('div', {}),
    status: h('div', { class: 'ph-wifi-status', 'aria-live': 'polite' }, phWaiting()),
    help: h('details', { class: 'ph-help' }, h('summary', {}, 'Hand-Down Drive isn\'t in the list?'), h('div', { class: 'ph-help-body' })),
    under: h('div', { class: 'ph-under' }),
  };
  phHow(ui, null, 0);
  ui.card = h('div', { class: 'ph-card ph-wifi-cols' },
    h('div', { class: 'ph-qr-box' }, ui.qr, h('div', { class: 'small muted' }, 'Or type this into the phone\'s browser:'), ui.url),
    phImmichBox(ui),
    h('div', { class: 'ph-do' },
      h('div', { class: 'ph-do-head' }, h('h3', {}, 'iPhone or Android, it works the same'),
        infoTip('Both ways send the original photos and videos, not smaller copies.')),
      ui.pick, ui.how, ui.tight = h('p', { class: 'ph-tight' }, 'Phone nearly full? Send a few hundred at a time. Live Photos arrive as still photos.'),
      ui.open = h('p', { class: 'ph-tight ph-open' }, h('b', {}, 'Keep Immich open on your phone while it sends.'), phKeepOpen()),
      ui.careful = h('p', { class: 'ph-tight', hidden: true }, 'Don\'t use "Free Up Space" in Immich before you\'ve made a second copy: it deletes photos from the phone.'), ui.status, ui.help));
  phWhichApp(ui, {});
  ui.choose = (app) => { PH.app = app; phWhichApp(ui, {}); phHow(ui, null, 0); };  // until phWifi knows more
  ui.setup = h('div', { class: 'ph-setup' }, ui.card, ui.under,
    h('p', { class: 'small muted ph-lead' }, 'Only new photos are copied. Nothing is ever deleted from the phone.'));
  ui.el = h('div', { class: 'ph-wifi' }, ui.steps, ui.banners, ui.setup);
  return ui;
}

// The three things to do on the phone. `done` is how many of them the phone has been seen to do.
function phHow(ui, w, done) {
  const name = w ? phNetName(w) : '';
  const wired = w && w.network && w.network.wifi === false;
  const b = (t) => h('b', {}, t);
  const app = !w || w.localsend;
  const im = phWhole() ? (w && w.immich) || {} : null;
  const list = im ? [
    ['Put the phone on the same Wi-Fi as this computer', name ? [': ', h('b', { class: 'ph-ssid' }, `📶 ${name}`)] : '.',
      wired ? infoTip('This computer is on a network cable, so use the Wi-Fi from the same router.', 'Which Wi-Fi?') : null],
    im.phones && im.phones.length ? ['Open ', b('Immich'), ' on a phone that\'s signed in. For any other phone, press ', b('Add another phone'), '.'] : ['Get ', b('Immich'), ' from the App Store or Google Play and open it. Type in the address, email and password shown here. ', h('span', { class: 'muted' }, 'It\'s a free phone app made by other people.'),
      infoTip('Immich sends your photos straight to this computer. There\'s no account to make, and nothing goes online.')],
    ['In Immich, tap the cloud at the top, choose your albums and turn on ', b('Enable Backup'), '.',
      infoTip('For everything on an iPhone, choose the album Recents. The first time, Immich sends every photo in the albums you choose. Ones already on your drive aren\'t saved twice. Live Photos keep their moving part.')],
  ] : [
    ['Put the phone on the same Wi-Fi as this computer', name ? [': ', h('b', { class: 'ph-ssid' }, `📶 ${name}`)] : '.',
      wired ? infoTip('This computer is on a network cable, so use the Wi-Fi from the same router.', 'Which Wi-Fi?') : null],
    app ? ['Point the phone\'s camera at the code, then open ', b('LocalSend'), ' on the phone. ', h('span', { class: 'muted' }, 'It\'s a free phone app made by other people. Not on the phone yet? The code leads you to it.')]
      : ['Point the phone\'s camera at the code and open the page.'],
    app ? ['In LocalSend, tap ', b('Send'), ' › ', b('Media'), ' and pick your photos. Then tap ', b('Hand-Down Drive'), ' under Nearby devices.']
      : ['On that page, pick your photos. Keep it open until it says Done.'],
  ];
  const key = JSON.stringify([name, wired, !app, done, !!im, !!(im && im.phones && im.phones.length)]);
  if (ui.how.dataset.key === key) return;  // left alone otherwise: an open info bubble stays open
  ui.how.dataset.key = key;
  phUpdate(ui.how, h('ol', { class: 'ph-how' }, list.map((kids, i) =>
    h('li', { class: i < done ? 'done' : i === done && done ? 'now' : '' }, h('span', { class: 'ph-flow-dot', 'aria-hidden': 'true' }, i < done ? '✓' : String(i + 1)),
      h('div', {}, i < done ? h('span', { class: 'ph-say' }, 'Done: ') : null, kids)))));
}
// Immich instead of the code: what to type into it, or the phones that are signed in already (phonelist.js)
function phImmichBox(ui) {
  ui.signIn = phSignIn();
  ui.phones = h('div', { hidden: true });
  return ui.immich = h('div', { class: 'ph-type-box', hidden: true }, ui.signIn.el, ui.phones);
}
// Whole albums (Immich) or photos you pick (LocalSend): which one the page explains. Both can send all the while.
function phWhichApp(ui, w) {
  const im = phWhole();
  if (!ui.pick.children.length) {
    const one = (id, name, about) => h('button', { 'data-app': id, onclick: (e) => ui.choose && ui.choose(id, e.currentTarget) }, h('b', {}, name), h('span', { class: 'small muted' }, about));
    put(ui.pick, one('immich', ['Whole albums', h('span', { class: 'ph-best' }, 'Recommended')], 'With the free Immich app. As many as you like'),
      one('localsend', 'Photos you pick', 'With the free LocalSend app. Up to 999 at a time'));
  }
  for (const b of ui.pick.children) b.setAttribute('aria-pressed', String((b.dataset.app === 'immich') === im));
  ui.card.querySelector('.ph-qr-box').hidden = im;
  ui.immich.hidden = !im;
  ui.tight.hidden = im;
  ui.careful.hidden = ui.open.hidden = !im;
  ui.help.querySelector('summary').textContent = im ? 'Immich can\'t find this computer?' : 'Hand-Down Drive isn\'t in the list?';
  const x = w.immich || {};
  const some = !!(x.phones && x.phones.length);
  ui.signIn.el.hidden = some;
  ui.phones.hidden = !some;
  if (some) phPhoneList(ui.phones, w, (now) => phWhichApp(ui, now)); else ui.signIn.draw(x);
}
const phWaiting = (what = 'phone') => h('div', { class: 'ph-none' }, h('span', { class: 'ph-pulse', 'aria-hidden': 'true' }), h('span', {}, `Watching for your ${what}…`));

async function phWifi(ui, body, box, info) {
  const el = ui.el;
  const seq = PH.seq;
  const again = () => phDraw(box);
  const start = (more) => api('/api/phones/wifi/start', { dest: (info.options || {}).dest, ...more });
  const drawFound = (inf) => {  // redrawn only when a card came or went, so nothing moves under the pointer
    const list = inf.sources || [];
    const key = JSON.stringify(list.map((x) => [x.id, x.label || x.name]));
    if (found.dataset.key === key) return;
    found.dataset.key = key;
    put(found, phFound(list, box), S.os === 'mac' ? phAirOffer(box) : null, phOther(box));
  };
  const found = h('div', { class: 'ph-founds', 'aria-live': 'polite' });
  put(ui.under, found);
  drawFound(info);
  const lookForCards = async () => {
    // not while a phone is sending: the line isn't shown then
    const inf = document.hidden || !ui.setup.offsetParent ? null : await api('/api/phones').catch(() => null);
    if (seq !== PH.seq || !el.isConnected) return;
    if (inf) drawFound(inf);
    PH.timer = setTimeout(lookForCards, 4000);
  };
  PH.timer = setTimeout(lookForCards, 4000);

  let st = info.wifi;
  if (!st || !st.on || (st.net === 'changed' && !st.phone_seen)) {
    try { st = await start(); } catch (e) {
      if (seq !== PH.seq || !el.isConnected) return;
      ui.card.replaceWith(e.status === 402  // the key dialog is already open; nothing went wrong here
        ? h('div', { class: 'ph-card ph-needs-key' }, h('p', {}, 'Importing from a phone needs a product key.'),
          h('div', { class: 'row' }, h('button', { class: 'primary', onclick: again }, 'Enter a key')))
        : h('div', { class: 'ph-warn ph-nostart', role: 'alert' }, h('b', {}, 'The import couldn\'t start'), h('p', {}, e.message),
          h('div', { class: 'row' }, h('button', { class: 'primary ph-retry', onclick: again }, 'Try again'))));
      return;
    }
  }
  if (st && st.on && phWhole() && !st.immich) {
    st = await api('/api/phones/wifi/immich', {}).catch((e) => { PH.app = 'localsend'; toast(e.message); return st; });  // no way in for it: the other app still works
    phWhichApp(ui, st);
  }
  if (!st || seq !== PH.seq || !el.isConnected) return;
  const qrSrc = `/api/phones/qr.svg?t=${Date.now()}`;
  const qrImg = h('img', { class: 'ph-qr', src: qrSrc, alt: 'QR code to point the phone\'s camera at', width: 240, height: 240 });
  qrImg.onload = () => ui.qr.classList.add('ready');
  add(ui.qr, qrImg, h('span', { class: 'ph-here', 'aria-hidden': 'true' }, '✓'));
  ui.url.dataset.url = st.url;
  ui.url.textContent = st.url;
  const hint = h('div', { class: 'ph-hints' });
  const recv = h('div', { class: 'ph-recv' });
  const netBox = h('div', { class: 'ph-net', 'aria-live': 'polite' });
  const helpBody = ui.help.querySelector('.ph-help-body');
  let helpShown = false;  // it opens by itself once; closed by hand, it stays closed
  let netKey = null;
  const checkAgain = async (e) => {
    const r = await busy(e.currentTarget, 'Checking…', () => guard(() => start()));
    if (!r) return;
    if (r.url !== st.url) { again(); return; }
    if (el.isConnected) toast(`The ${phWhole() ? 'address' : 'code'} is still good. Check that the phone is on the same Wi-Fi, then open ${phWhole() ? 'Immich' : 'LocalSend'} again.`);
  };
  const otherAddress = async (e, ip) => {
    if (await busy(e.currentTarget, 'Switching…', () => guard(() => start({ ip })))) again();
  };
  const drawNet = (w) => {  // only when something changed, so nothing moves under the pointer
    const key = JSON.stringify([w.net, w.network, w.ips, PH.app]);
    if (key === netKey) return;
    netKey = key;
    put(helpBody, phWifiHelp(w, checkAgain, otherAddress));
    put(netBox, w.net === 'none' ? h('div', { class: 'ph-warn' }, h('b', {}, 'This computer lost its network'), h('div', { class: 'small' }, 'Connect it to the same Wi-Fi as the phone. The import carries on by itself.'))
      : w.net === 'changed' ? h('div', { class: 'ph-warn' }, h('b', {}, 'This computer is on another network now'), h('div', { class: 'small' }, 'The phone needs a new code. Connect both to the same Wi-Fi first.'),
        h('button', { class: 'ph-check', onclick: checkAgain }, 'Make a new code')) : null);
  };
  const flow = h('div', { class: 'ph-focus-view' });
  const prints = phPrints();
  const trouble = h('div', { class: 'ph-trouble', role: 'alert' });  // the photo drive can't take anything: shown whatever else is
  const finish = h('button', { class: 'primary ph-finish', onclick: async (e) => {
    const r = await busy(e.currentTarget, 'Finishing…', () => guard(() => api('/api/phones/wifi/stop', { finish: true })));
    if (!r) return;
    if (document.activeElement === document.body) finish.focus();  // working buttons lose the focus: hand it to the result
    phWifiOver(body, box, r);
  } }, 'Finish');
  const finishRow = h('div', { class: 'row ph-finish-row', hidden: true }, finish);
  // under the workflow, outside the part that is redrawn at every look, so "Cancelling…" stays until it's done
  let cancelling = false;  // the looks meanwhile draw nothing: the old code would flash by
  const cancel = h('button', { class: 'ph-cancel', title: 'Stops the import. What already arrived stays in your library.', onclick: async (e) => {
    cancelling = true;
    const always = !!$('.ph-always.on');  // (Cancel turns that off too)
    const r = await busy(e.currentTarget, 'Cancelling…', () => guard(() => api('/api/phones/wifi/stop', { cancel: true })));
    cancelling = false;
    if (!r || seq !== PH.seq || !el.isConnected) return;
    if (always) toast('"Always receive from my phone" is off now too, so the import doesn\'t start again.');
    const came = phWifiResult(r);
    if (came.added || came.already || came.removed || came.failed) { phWifiOver(body, box, r); return; }
    phAway(r);  // nothing came in: back to the start, with a new code
    if (!always) toast('Import cancelled. Nothing was copied.');
    again();
  } }, 'Cancel');
  const keepWords = h('span', {});
  const keepTip = h('span', {}, phMeanwhile());
  const keep = phStay(keepWords, keepTip);
  keep.hidden = true;
  const aloud = h('div', { class: 'ph-say', role: 'status' });  // the steps without a big title of their own, for screen readers
  const foot = h('div', { class: 'ph-focus-foot', hidden: true }, keep, cancel, aloud);
  const askBox = h('div', { class: 'ph-ask-box', role: 'alert' });
  let letIn = 0;  // Let it in was just pressed: the photos start a moment later, and the code doesn't flash by meanwhile
  // a phone waits in LocalSend for a yes; redrawn only when the question changes
  const drawAsk = (w, focus) => {
    const a = w.localsend && w.localsend.ask && w.localsend.ask.new != null ? w.localsend.ask : null;
    const soon = !a && !focus && Date.now() - letIn < 6000;
    const id = a ? a.id : soon ? 'soon' : '';
    if (askBox.dataset.id === id) return !!id;
    askBox.dataset.id = id;
    const say = (yes) => async (e) => {
      const r = await busy(e.currentTarget, yes ? 'Letting it in…' : 'Saying no…', () => guard(() => api('/api/phones/wifi/answer', { id: a.id, yes })));
      if (!r || seq !== PH.seq || !el.isConnected) return;
      if (yes) letIn = Date.now();
      draw(r);
      if (yes) { clearTimeout(PH.wifiTimer); PH.wifiTimer = setTimeout(poll, 400); }
    };
    const known = a ? a.total - (a.other || 0) - a.new - a.removed : 0;
    put(askBox, a ? h('div', { class: 'ph-ask' },
      h('div', { class: 'ph-ask-title' }, `${a.device} "${a.who}" wants to send ${a.total > (a.other || 0) ? plural(a.total - (a.other || 0), 'photo') : plural(a.total, 'file')}`),
      h('div', { class: 'muted' }, a.total === a.other || a.new === a.total - (a.other || 0) ? '' : !a.new && !a.removed ? `${known === 1 ? 'It\'s' : 'All'} already on your drive.`
        : [`${a.new ? a.new.toLocaleString() : 'None'} new`, known ? `${known.toLocaleString()} already on your drive` : '', a.removed ? `${a.removed.toLocaleString()} deleted or hidden before` : ''].filter(Boolean).join(', ') + '.',
        a.other ? ` ${plural(a.other, 'file')} ${a.other === 1 ? 'isn\'t a photo or video and stays' : 'aren\'t photos or videos and stay'} on the phone.` : ''),
      h('div', { class: 'ph-ask-row' }, h('button', { class: 'primary big ph-let-in', onclick: say(true) }, 'Let it in'), h('button', { class: 'big ph-keep-out', onclick: say(false) }, 'No')))
      : soon ? h('div', { class: 'ph-phone ph-phone-big' }, phPatient('Here they come…')) : null);
    return !!id;
  };
  put(ui.banners, trouble, netBox, askBox);
  put(ui.under, hint, recv, finishRow, found);
  const phonesFoot = h('section', { class: 'ph-card ph-phones-foot', hidden: true });  // during an import: who is signed in, and a way in for one more
  add(el, flow, foot, prints, phonesFoot);

  ui.choose = async (app, button) => {
    button.disabled = true;
    const r = await guard(() => app === 'immich' ? api('/api/phones/wifi/immich', {}) : api('/api/phones/wifi'));
    button.disabled = false;
    if (!r || seq !== PH.seq || !el.isConnected) return;
    PH.app = app;
    draw(r);
  };

  const drawSetup = (w) => {
    const im = phWhole();
    const near = !!(im ? w.immich && w.immich.met : w.localsend && w.localsend.nearby);
    phWhichApp(ui, w);
    // once a phone was here its ticks stay, even if it naps for a moment
    if (PH.met.url !== w.url || PH.met.im !== im) PH.met = { url: w.url, im, page: false, app: false };
    PH.met.app = PH.met.app || near;
    PH.met.page = PH.met.page || (!im && w.phone_seen);
    PH.met.page = PH.met.page || (im && !!w.immich && w.immich.reached);  // it opened the page with its sign-in
    const met = PH.met.app ? 2 : PH.met.page ? 1 : 0;
    ui.qr.classList.toggle('met', met > 0);
    phHow(ui, w, met);
    if (w.firewall_hint && !met && !helpShown) { helpShown = true; ui.help.open = true; }
    else if (met && helpShown && ui.help.open && !ui.help.dataset.met) ui.help.open = false;  // it opened by itself, and isn't needed now
    if (met) ui.help.dataset.met = '1';
    const here = im && w.immich ? w.immich.phones.filter((p) => ['here', 'sending'].includes(p.state)).map((p) => p.name) : w.devices || [];
    const who = here.join(' and ') || 'Your phone';
    const pulse = () => h('span', { class: 'ph-pulse', 'aria-hidden': 'true' });
    phUpdate(ui.status, w.active.length
      ? h('div', { class: 'ph-active-list small muted' }, w.active.slice(0, 4).map((a) => h('div', { class: 'ph-active' }, pulse(), a.saving ? `Checking ${a.name}` : `Receiving ${a.name} · ${Math.round((a.done / Math.max(1, a.size)) * 100)}%`)))
      : met ? h('div', { class: 'ph-connected' }, h('span', { class: 'ph-wave', 'aria-hidden': 'true' }, '👋'),
        h('span', {}, h('b', {}, `${who} ${here.length > 1 ? 'are' : 'is'} here!`), im && met < 2 ? ' Now sign in to Immich on it.' : im ? ' Choose your albums in Immich and turn on Enable Backup.' : !w.localsend ? ' Pick your photos on it.' : met > 1 ? ' Pick your photos in LocalSend.' : ' Open LocalSend on it next.'))
        : phWaiting(),
      w.scanning ? h('div', { class: 'ph-adding small' }, pulse(), 'Adding what came in to your library…') : null);
    put(hint, w.firewall_hint && !met && im ? h('div', { class: 'ph-warn small ph-no-phone' }, h('b', {}, 'No phone has reached this computer yet.'), ' If you see 5G or LTE at the top of the phone\'s screen, it\'s on mobile data. Connect it to the same Wi-Fi as this computer.') : null,
      !w.private ? h('div', { class: 'ph-warn small' }, 'This computer\'s address doesn\'t look like a home network. This works on home Wi-Fi, not on public or office networks.') : null);
    const news = phNews(w);  // after Import more the page starts fresh
    const came = phWifiResult(w);
    put(recv, news && ((w.received || []).length || w.added || w.dupes) ? [
      h('div', { class: 'ph-big' }, h('b', {}, phTally(came.added, came.already, came.failed, { going: true }))),
      errorList(w)] : null);
    finishRow.hidden = !(news && (came.added || came.already || came.removed || came.failed));  // nothing to finish yet
    return met ? 1 : 0;
  };
  const errorList = (w) => {  // (a drive that can't take anything has its own banner)
    const list = (w.errors || []).filter((e) => !w.trouble || e.error !== w.trouble.error).slice(-3);
    return list.length ? h('div', { class: 'ph-warn small ph-reasons' }, list.map((e) => h('div', {}, e.name ? `${e.name}: ` : '', e.error))) : null;
  };

  const draw = (w) => {
    if (cancelling) return true;
    if (!w.on) {
      if (phHasResult(w)) { phWifiOver(body, box, w); return false; }
      put(el, ui.steps, h('div', { class: 'ph-warn ph-off', role: 'alert' }, h('p', {}, w.stopped_reason === 'idle' ? 'The import turned itself off after 30 minutes without a phone. ' : 'The import is off.'),
        h('div', { class: 'row' }, h('button', { class: 'primary', onclick: again }, 'Turn it on again'))));
      ui.steps.hidden = false;
      phUpdate(ui.steps, phStepper(PH_FLOW, 0));
      return false;
    }
    // nobody has the code yet and the computer moved to another network: the page makes a new one by itself
    if (w.net === 'changed' && !w.phone_seen) { again(); return false; }
    drawNet(w);
    const phones = phLive(w);
    if (trouble.dataset.code !== ((w.trouble || {}).code || '')) {
      trouble.dataset.code = (w.trouble || {}).code || '';
      put(trouble, w.trouble ? h('div', { class: 'ph-warn' }, h('b', {}, w.trouble.error), ' ',
        h('span', { class: 'small' }, 'What the phone sent before is safe. '), copyDetailsButton(w.trouble.error_id, 'Copy error details')) : null);
    }
    // from the first pick on the phone to the finish screen the page shows the step it's on, nothing of the setup.
    // The way out is Cancel.
    const going = phones.filter((p) => !PH_OVER.includes(p.phase));
    const focus = phones.length > 0;
    // Everything that was picked is on the drive: the batch is over, and the next one can come. Adding it to the library
    // goes on behind the finish screen, and behind the next batch.
    const over = focus && !going.length;
    const behind = going.length > 0 && (w.scanning || w.batch_waits);
    const asking = drawAsk(w, focus);
    // another step: the bottom bar follows now, not at its next look
    const step = JSON.stringify([asking, behind, over, going.map((p) => [p.session, p.phase])]);
    if (el.dataset.step !== step) { if (el.dataset.step) watchJobs(); el.dataset.step = step; }
    const sending = going.filter((p) => p.phase === 'sending');
    prints.phShow(w, sending.length > 0);
    ui.setup.hidden = focus || asking;
    phonesFoot.hidden = !focus || !(w.immich && w.immich.phones.length);
    if (!phonesFoot.hidden) phPhoneList(phonesFoot, w, draw);
    ui.steps.hidden = over;  // the finish screen has them, all ticked
    foot.hidden = !focus || over;
    cancel.hidden = !going.length;  // once everything has arrived there's nothing left to cancel
    const busyPhones = going.filter((p) => PH_BUSY.includes(p.phase));
    keep.hidden = !busyPhones.length;  // everything has arrived: the phone isn't needed any more
    const apps = [...new Set(busyPhones.map(phApp).filter(Boolean))].sort();
    // (a phone that sends from its browser has no app to keep open)
    setText(keepWords, `${apps.length ? `Keep ${apps.join(' and ')} open and stay` : 'Keep the phone and this computer'} on this Wi-Fi until it's done.${apps.includes('Immich') ? ' Immich shows how many are left.' : ''}`);
    const im = String(apps.includes('Immich'));
    if ((keepTip.dataset.immich || 'false') !== im) { keepTip.dataset.immich = im; put(keepTip, im === 'true' ? phKeepOpen(` ${PH_MEANWHILE}`) : phMeanwhile()); }  // left alone otherwise: an open info bubble stays open
    const tell = going.map((p) => { const who = p.device || 'The phone'; return (p.stale || p.cut) && p.open ? (phWhy(p.device, w) || { title: PH_GO_ON }).title : p.stale ? `${who} went quiet` : { sending: `Receiving photos from ${who}`, held: `${who} is waiting for an answer`, stopped: `${who} stopped`, picker_failed: `${who} couldn't hand over the photos` }[p.phase]; }).filter(Boolean).join('. ');
    if (aloud.textContent !== tell) aloud.textContent = tell;
    if (over) { phFinale(flow, box, phWifiResult(w)); return true; }
    if (!focus) {
      put(flow);
      const met = drawSetup(w);
      phUpdate(ui.steps, phStepper(PH_FLOW, asking || w.active.length ? 2 : met));
      return true;
    }
    phUpdate(ui.steps, phStepper(PH_FLOW, Math.min(...going.map((p) => PH_STEP[p.phase]))));
    const came = phWifiResult(w);
    const alone = sending.length === 1 && going.length === 1;
    // what came in before this batch isn't in its own count
    const before = !alone || (w.phones || []).length > 1 || sending[0].sent > sending[0].batch_done || came.already || came.failed;
    phUpdate(flow, going.map((p) => phWifiPhone(p, w, qrSrc, { came: alone ? came : null, behind: behind && p === sending[0] ? phBehind(w, 'the earlier ones').line : '' })),
      !(alone && sending[0].open) && before && (came.added || came.already || came.failed) ? h('p', { class: 'ph-saved' }, `${came.failed ? '' : '✓ '}${phTally(came.added, came.already, came.failed, { going: true })}`) : null,
      sending.some((p) => !p.stale && !p.cut) && came.already && !came.added ? h('p', { class: 'ph-none-new muted' }, 'No new photos yet. New ones show up here as they come in.') : null,
      behind && !sending.length ? h('p', { class: 'ph-behind small muted' }, phBehind(w, 'the earlier ones').line) : null,
      going.length && !going.some((p) => PH_BUSY.includes(p.phase)) ? errorList(w) : null);
    return true;
  };
  const poll = async () => {
    if (seq !== PH.seq) return;
    // left the page: the import goes on by itself, and turns off when the phone is done (WifiReceiver._watch)
    if (!el.isConnected) { watchJobs(); return; }
    const w = await api('/api/phones/wifi').catch(() => null);
    if (seq !== PH.seq || !el.isConnected) return;
    if (w && !draw(w)) return;
    clearTimeout(PH.wifiTimer);
    PH.wifiTimer = setTimeout(poll, 1500);
  };
  if (draw(st)) PH.wifiTimer = setTimeout(poll, 1500);
}
