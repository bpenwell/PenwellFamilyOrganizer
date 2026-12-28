'use strict';
/* Looking around while the drive is still being read: "Start looking around" on the scan page (showScan in app.js) opens the
   photos that are in already, and so does everything read for a library that has photos. The bar at the bottom says how far it is, like
   for every other task (the family asked for this: nothing at the top). New ones are only shown when somebody asks: photos never move under their hands. */
(function () {
  const ENOUGH = 200, EVERY = 3000;
  const ACTIVE = ['starting', 'finding', 'reading', 'grouping'];
  const KEY = 'lookAround';  // for this window only: opened again during the scan, it goes on where they were
  const A = { on: false, scan: null, shown: 0, done: false, before: 0, timer: null };  // `before`: new ones of the scans before this one, when folders are read one after the other
  const going = (s) => ACTIVE.includes(s.state) || s.waiting;
  const fresh = () => (A.scan ? A.before + A.scan.new : 0);

  window.lookingAround = () => sessionStorage.getItem(KEY) === '1';
  window.stillArriving = () => A.on;
  // the grid was just loaded afresh, so what has come in up to now is in it
  window.arrivedShown = () => { A.done = false; if (A.on) A.shown = fresh(); renderWorkbar(); };
  // For the bar at the bottom: { n } new ones that this page doesn't show yet, { done } when the last of them came in
  window.newPhotos = () => {
    if (S.view !== 'photos' && S.view !== 'videos') return null;
    if (A.done) return { done: true };
    const n = A.on ? fresh() - A.shown : 0;
    return n > 0 ? { n } : null;
  };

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
    window.followScan();
    resetFilters();
    S.mode = 'gallery'; S.view = 'photos';
    showLibrary();
    return true;
  };

  // Called again while it follows one already, it goes on: the next folder is read after this one
  window.followScan = () => { if (A.on) return; sessionStorage.setItem(KEY, '1'); before = null; A.before = 0; A.on = true; A.scan = null; A.shown = 0; A.done = false; clearTimeout(A.timer); tick(); setTimeout(watchJobs, 400); };

  async function tick() {
    const s = await api('/api/scan').catch(() => null);
    if (s && !going(s)) { await ended(s); return; }
    if (s) {
      if (!A.scan) A.shown = s.new;
      else if (s.id !== A.scan.id) A.before += A.scan.new;
      A.scan = s;
      renderWorkbar();
    }
    A.timer = setTimeout(tick, EVERY);
  }

  async function ended(s) {
    if (A.scan && s.id !== A.scan.id) A.before += A.scan.new;
    const more = A.before + s.new > A.shown;
    A.on = false; A.scan = null; before = null;
    sessionStorage.removeItem(KEY);
    if (s.state === 'idle') { renderWorkbar(); return; }
    await scanEnded(s).catch(() => {});
    A.done = more;
    renderWorkbar();
    // Manage counts for itself (followCounts); a page somebody is looking at isn't drawn again under them
    if (S.view === 'photos' && S.items.length === 0) renderView();
    if (S.view === 'manage' && S.tool === 'labels' && window.foldersChanged) { forgetFolders(); window.foldersChanged(); }  // the counts beside the folders
  }

  window.showNewPhotos = async () => {
    A.done = false;
    await refreshLib().catch(() => {});
    renderView();
    window.scrollTo(0, 0);
  };
})();
