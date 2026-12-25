'use strict';
/* Looking around while the drive is still being read: "Start looking around" on the scan page (showScan in app.js) opens the
   photos that are in already. A note under the top bar says that more are coming, so a photo that isn't there yet isn't taken
   for lost. New ones are only shown when somebody asks: photos never move under their hands. */
(function () {
  const ENOUGH = 200, EVERY = 3000;
  const ACTIVE = ['starting', 'finding', 'reading', 'grouping'];
  const KEY = 'lookAround';  // for this window only: opened again during the scan, it goes on where they were
  const A = { on: false, scan: null, shown: 0, timer: null };

  window.lookingAround = () => sessionStorage.getItem(KEY) === '1';
  window.stillArriving = () => A.on;
  // the grid was just loaded afresh, so what has come in up to now is in it
  window.arrivedShown = () => { if (A.on) { A.shown = A.scan ? A.scan.new : 0; window.drawArriving(); } };

  // Is there something to look at yet? A library that had photos before this scan always has.
  let before = null;
  window.enoughToSee = async (s) => {
    if (!ACTIVE.includes(s.state)) return false;
    if (s.new >= ENOUGH) return true;
    if (before == null) {
      const st = await api('/api/status').catch(() => null);
      if (!st) return false;
      const n = st.library ? st.library.stats.photos + st.library.stats.videos - s.new : 0;
      before = n >= ENOUGH;
    }
    return before;
  };

  window.lookAround = async () => {
    const st = await guard(() => api('/api/status'));
    if (!st || !st.library) return false;
    S.lib = st.library; S.drive = st.drive;
    sessionStorage.setItem(KEY, '1');
    window.followScan();
    resetFilters();
    S.mode = 'gallery'; S.view = 'photos';
    showLibrary();
    return true;
  };

  window.followScan = () => { A.on = true; A.scan = null; A.shown = 0; clearTimeout(A.timer); tick(); };

  async function tick() {
    const s = await api('/api/scan').catch(() => null);
    if (s && !ACTIVE.includes(s.state)) { await ended(s); return; }
    if (s) {
      if (!A.scan) A.shown = s.new;
      A.scan = s;
      window.drawArriving();
    }
    A.timer = setTimeout(tick, EVERY);
  }

  async function ended(s) {
    const fresh = s.new > A.shown;
    A.on = false; A.scan = null; before = null;
    sessionStorage.removeItem(KEY);
    if (s.state === 'idle') { window.drawArriving(); return; }
    await scanEnded(s).catch(() => {});
    window.drawArriving(fresh);
    // Manage counts for itself (followCounts); a page somebody is looking at isn't drawn again under them
    if (S.view === 'photos' && S.items.length === 0) renderView();
  }

  async function showNew() {
    await refreshLib().catch(() => {});
    renderView();
    window.scrollTo(0, 0);
  }

  // `done`: the scan has ended, with photos in it that this page doesn't show yet
  window.drawArriving = (done = false) => {
    const box = document.getElementById('arriving');
    if (!box) return;
    const s = A.scan;
    box.hidden = !(A.on && s) && !done;
    if (box.hidden) return;
    const grid = S.view === 'photos' || S.view === 'videos';
    const n = s ? s.new - A.shown : 0;
    const words = done ? 'All your photos are in now.'
      : s.state === 'reading' ? `Your photos are still coming in: ${s.done.toLocaleString()} of ${s.found.toLocaleString()} read${s.paused ? ' · paused' : s.eta_seconds != null ? ` · ${fmtEta(s.eta_seconds)}` : ''}.`
        : s.state === 'grouping' ? 'Your photos are in. Hand-Down Drive is grouping them into events.' : `The app is still finding your photos: ${s.found.toLocaleString()} so far.`;
    put(box, h('span', {}, words, done ? null : infoTip('A photo you miss may not be here yet. The app reads the folders with the latest dates in their names first. You can pause or stop it under Details, at the bottom.')),
      done || (n > 0 && grid) ? h('button', { class: 'link', onclick: () => { if (done) box.hidden = true; showNew(); } }, done ? 'Show them' : `Show ${plural(n, 'new one')}`) : null);
  };
})();
