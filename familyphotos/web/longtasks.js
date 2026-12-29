'use strict';
/* Manage › Long tasks (longtasks.py): every task that can take long, how it stands and how long it takes, before anybody starts
   it. What is paused comes ticked, so one press goes on with it after a restart. Uses app.js's helpers. */
(function () {
  const LT = { lib: null, picks: null, open: false };  // what is ticked, for this library, until the app is reloaded

  // What each is for: the words of Activity, and the ones it has none for
  const TIPS = { ...JOB_TIPS,
    scan: 'Reads the photos and videos that aren\'t in your library yet.',
    printed: 'Finds the date printed in the corner of a photo or a home video. You say which are right, in Manage › Clean up › Dates.',
    aitags: 'Suggests places, events and things to search for. This one uses the internet.',
    tones: 'Looks for pictures that are almost one color, such as a black frame. They show up in Manage › Clean up › Thumbnails.',
    reorganize: 'Puts photos into folders by date or event. You see every move before anything changes.',
    clone: 'Puts your photos, names and tags on another drive.',
    secondcheck: 'Checks that every photo on this drive is on your second copy too.' };
  // These ask something first, so they get a button in place of a box to tick
  const PAGE_BUTTONS = { organize: 'Preview moves', clone: 'Choose drive', secondcheck: 'Choose drive' };

  // "about 40 min", "about 3 h", "about 2 days": how exact depends on how long
  function long(sec) {
    if (sec < 60) return 'less than a minute';
    const m = sec / 60;
    if (m < 10) return `${Math.round(m)} min`;
    if (m < 57.5) return `${Math.round(m / 5) * 5} min`;
    const hr = m / 60;
    if (hr < 10) return `${(Math.round(hr * 2) / 2).toLocaleString()} h`;
    return hr < 48 ? `${Math.round(hr)} h` : `${Math.round(hr / 24)} days`;
  }
  window.taskTime = (from, to) => {
    if (from == null) return '';
    const a = long(from), b = long(to);
    if (a === b) return to < 60 ? a : `about ${a}`;
    if (from < 60) return `up to ${b}`;
    const [, n, unit] = a.match(/^(\S+) (.+)$/);  // "2 to 6 h", "40 min to 2 h"
    return b.endsWith(` ${unit}`) ? `${n} to ${b}` : `${a} to ${b}`;
  };

  const videoHours = (sec) => (sec < 5400 ? `${Math.max(1, Math.round(sec / 60))} min of video` : `${Math.round(sec / 3600).toLocaleString()} h of video`);
  function leftWords(t) {
    if (t.left == null) return t.key === 'scan' ? 'It counts them first' : 'It counts them when it starts';
    if (t.key === 'printed' && t.videos) {
      const photos = t.left - t.videos;
      return [photos ? plural(photos, 'photo') : '', `${videoHours(t.video_seconds)} left`].filter(Boolean).join(' and ');
    }
    if (t.key === 'transcribe') return `${plural(t.left, 'video')}, ${videoHours(t.video_seconds)} left`;
    if (t.unit === 'bytes') return `${fmtBytes(t.left)}${t.part ? ' left' : ''}`;
    return `${plural(t.left, t.unit.replace(/s$/, ''))} left`;
  }
  const tip = (t) => (TIPS[t.key] ? infoTip(TIPS[t.key]) : null);
  const extra = (t) => [t.download_mb ? `Downloads ${t.download_mb} MB first` : '', t.costs === 'plan' ? 'Uses photos from your plan' : t.costs ? 'Your AI account pays for it' : ''].filter(Boolean).join(' · ');
  const time = (t) => h('b', { class: 'lt-time' }, taskTime(t.from, t.to) || (t.state === 'done' ? '' : 'No time yet'));

  function liveRow(t, again) {
    const pct = t.total ? Math.min(100, Math.round((100 * t.done) / t.total)) : 0;
    const act = (e) => busy(e.currentTarget, '…', async () => { await guard(() => api(`/api/jobs/${t.key}/pause`, {})); await again(true); });
    return h('div', { class: 'lt-row', 'data-task': t.key },
      h('span', { class: 'spin lt-spin' + (t.state === 'waiting' ? ' off' : ''), 'aria-hidden': 'true' }),
      h('div', { class: 'lt-text' }, h('div', {}, h('b', {}, t.name), ' ', tip(t)),
        h('div', { class: 'small muted' }, t.state === 'waiting' ? jobState(t) : [t.total ? `${pct}%` : '', t.note || ''].filter(Boolean).join(' · ') || 'Getting ready'),
        t.total ? h('div', { class: 'bar' }, h('i', { style: { width: `${pct}%` } })) : null),
      h('b', { class: 'lt-time' }, t.state === 'working' && t.eta != null ? fmtEta(t.eta) : t.elsewhere ? '' : taskTime(t.from, t.to)),
      t.can_pause ? h('button', { onclick: act }, 'Pause') : null);
  }

  function pickRow(t, changed) {
    const words = statusLines([leftWords(t), extra(t)].filter(Boolean).join(' · '));
    const text = h('div', { class: 'lt-text' }, h('div', {}, h('b', {}, t.name), ' ', tip(t)), h('div', { class: 'small muted' }, words));
    if (t.setup && t.state !== 'paused') {
      return h('div', { class: 'lt-row', 'data-task': t.key }, h('span'), text, time(t),
        h('button', { class: 'lt-setup', onclick: () => (t.setup.page === 'people' ? openTab('people') : openTool(t.setup.page)) }, `${t.setup.text} ›`));
    }
    const box = h('input', { type: 'checkbox', checked: LT.picks.has(t.key), 'aria-label': t.name,
      onchange: () => { if (box.checked) LT.picks.add(t.key); else LT.picks.delete(t.key); changed(); } });
    return h('label', { class: 'lt-row lt-pick', 'data-task': t.key }, box, text, time(t));
  }

  function pageRow(p) {
    const words = statusLines([p.part ? 'Not finished' : '', leftWords(p), p.part ? 'It goes on where it stopped.' : ''].filter(Boolean).join(' · '));
    return h('div', { class: 'lt-row', 'data-task': p.key }, h('span'),
      h('div', { class: 'lt-text' }, h('div', {}, h('b', {}, p.name), ' ', tip(p)), h('div', { class: 'small muted' }, words)), time(p),
      h('button', { class: 'lt-setup', onclick: () => openTool(p.page) }, `${p.part ? 'Continue' : PAGE_BUTTONS[p.page]} ›`));
  }

  window.longTasksPanel = function (box) {
    const go = h('button', { class: 'primary lt-go' }), sum = h('span', { class: 'lt-sum', role: 'status' }), all = h('button', { class: 'link lt-all' });
    const live = h('section', { class: 'lt-list lt-live' }), pick = h('section', { class: 'lt-list' }), done = h('div');
    const problems = h('div', { class: 'lt-problems', role: 'alert' });
    let last = null, timer = null;
    const ready = () => last.tasks.filter((t) => ['paused', 'todo'].includes(t.state) && !(t.setup && t.state !== 'paused') && !t.elsewhere);

    function drawGo() {
      const can = ready(), on = can.filter((t) => LT.picks.has(t.key)), timed = on.filter((t) => t.from != null);
      const free = can.filter((t) => !t.costs);  // what costs money is only ever ticked by hand
      const every = free.length > 0 && free.every((t) => LT.picks.has(t.key));
      go.disabled = !on.length;
      setText(go, !on.length ? 'Start' : `${on.every((t) => t.state === 'paused') ? 'Resume' : 'Start'} ${plural(on.length, 'task')}`);
      const add = (k) => timed.reduce((s, t) => s + t[k], 0), rest = on.length - timed.length;
      setText(sum, !on.length ? (can.length ? 'Tick what you want done.' : '')
        : [timed.length ? `${taskTime(add('from'), add('to'))}${on.length > 1 ? ' in all' : ''}` : '', rest ? `${rest === on.length ? 'no' : `${rest} without a`} time yet` : ''].filter(Boolean).join(' · '));
      all.hidden = free.length < 2;
      setText(all, every ? 'Untick all' : 'Tick all');
      all.onclick = () => { free.forEach((t) => (every ? LT.picks.delete(t.key) : LT.picks.add(t.key))); draw(true); };
      go.parentElement.hidden = !can.length;
    }
    // A part is only drawn again when it says something else, and not while somebody reads an ⓘ there or is on it with the keyboard
    function fill(el, what, rows, force) {
      const now = JSON.stringify(what);
      if (!force && (el._was === now || el.querySelector('.info-tip:hover, .info-tip.show, :focus-visible'))) return;
      el._was = now;
      put(el, rows());
    }
    function draw(force) {
      const of = (...s) => last.tasks.filter((t) => s.includes(t.state));
      const going = of('working', 'waiting'), paused = of('paused'), todo = of('todo'), finished = of('done');
      const more = paused.filter((t) => t.elsewhere);
      fill(live, going, () => (going.length ? [h('h3', {}, 'In Progress'), going.map((t) => liveRow(t, load))] : []), force);
      fill(pick, [paused, todo, last.pages], () => [
        paused.length ? [h('h3', {}, 'Paused'), paused.filter((t) => !t.elsewhere).map((t) => pickRow(t, drawGo)), more.map((t) => h('div', { class: 'lt-row', 'data-task': t.key }, h('span'),
          h('div', { class: 'lt-text' }, h('b', {}, t.name), h('div', { class: 'small muted' }, 'Paused')), h('b', { class: 'lt-time' }),
          h('button', { onclick: (e) => busy(e.currentTarget, '…', async () => { await guard(() => api(`/api/jobs/${t.key}/resume`, {})); await load(true); }) }, 'Resume')))] : null,
        !going.length && !paused.length && !todo.length ? h('p', { class: 'lt-none' }, withIcon('check', 'The app has nothing left to do by itself. New photos bring new tasks.')) : null,
        todo.length || last.pages.length ? [h('h3', {}, 'To Do'), todo.map((t) => pickRow(t, drawGo)), last.pages.map(pageRow)] : null], force);
      fill(done, finished.map((t) => t.key), () => {
        if (!finished.length) return [];
        const d = h('details', { class: 'lt-done', open: LT.open }, h('summary', {}, `Done (${finished.length})`), h('ul', {}, finished.map((t) => h('li', { 'data-task': t.key }, withIcon('check', t.name)))));
        d.addEventListener('toggle', () => { LT.open = d.open; });
        return d;
      }, force);
      drawGo();
    }
    async function load(force) {
      clearTimeout(timer);
      const r = await (last ? apiRaw : api)('/api/tasks').catch(() => null);
      if (!live.isConnected) return;
      if (r) {
        last = r;
        if (!LT.picks || LT.lib !== S.lib.id) Object.assign(LT, { lib: S.lib.id, picks: new Set(r.tasks.filter((t) => t.state === 'paused' && !t.elsewhere).map((t) => t.key)) });
        const can = new Set(ready().map((t) => t.key));
        for (const k of [...LT.picks]) if (!can.has(k)) LT.picks.delete(k);  // it began, or there is nothing left of it
        draw(force === true);
      } else if (!last) put(pick, h('p', { class: 'muted' }, 'Hand-Down Drive is busy. Still trying…'));
      clearTimeout(timer);
      timer = setTimeout(() => { if (live.isConnected) load(); }, 3000);
    }
    go.onclick = () => busy(go, 'Starting…', async () => {
      put(problems);
      const r = await guard(() => api('/api/jobs/start', { keys: [...LT.picks] }));
      if (!r) return;
      r.started.forEach((k) => LT.picks.delete(k));
      const name = (k) => (last.tasks.find((t) => t.key === k) || {}).name || k;
      put(problems, r.problems.map((p) => h('p', { class: 'warn-box' }, h('b', {}, `${name(p.key)}: `), p.message)));
      watchJobs();
      await load(true);
    }).then(() => { if (last && live.isConnected) drawGo(); });
    put(box, h('p', { class: 'lt-intro' }, 'See how long each task takes, then start the ones you want. ',
      infoTip('Times come from how fast this computer worked before. A range is a first guess, for a task it hasn\'t done yet. You can pause a task and close the app: it goes on where it stopped.', 'About the times.')),
    h('div', { class: 'lt-bar', hidden: true }, go, sum, all), problems, live, pick, done);
    put(pick, h('p', { class: 'muted' }, 'Counting what\'s left…'));
    load();
  };

  // For the box on Manage and the row on Clean up and the checklist: how the tasks stand, asked apart from the other counts so
  // those never wait for it. "Ready" are the ones Start can begin.
  const SUM = { lib: null, text: '' };
  let sumTimer = null;
  window.taskCounts = () => (S.lib && SUM.lib === S.lib.id ? SUM.text : '');
  window.followTasks = async (alive, draw) => {
    clearTimeout(sumTimer);
    const lib = S.lib && S.lib.id, r = await apiRaw('/api/tasks').catch(() => null);
    if (!alive()) return;
    if (r && r.tasks) {
      const n = (...s) => r.tasks.filter((t) => s.includes(t.state)).length;
      const going = n('working', 'waiting'), paused = n('paused'), ready = r.tasks.filter((t) => t.state === 'todo' && !t.setup && !t.elsewhere).length;
      const text = [going ? `${going} in progress` : '', paused ? `${paused} paused` : '', ready ? `${ready} ready to start` : ''].filter(Boolean).join(' · ');
      const was = window.taskCounts();
      Object.assign(SUM, { lib, text });
      if (text !== was) draw();
    }
    clearTimeout(sumTimer);
    sumTimer = setTimeout(() => { if (alive()) window.followTasks(alive, draw); }, 10000);
  };

  // On Manage: what is waiting for somebody to press Resume, as after a restart
  window.pausedNote = (m) => (m.paused ? h('section', { class: 'lt-note' }, h('b', {}, `${plural(m.paused, 'task')} paused`),
    h('button', { class: 'primary', onclick: () => openTool('longtasks') }, m.paused > 1 ? 'See them ›' : 'See it ›')) : null);
})();
