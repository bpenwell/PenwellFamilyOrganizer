/* progress.js: Manage › Progress. How many photos there were at the start and what became of them, who can be found now,
   what was done so far, and what's left. Done and left are never put in one fraction: naming a face finds more faces to
   check, and that must not take anything away. Opens from "See your progress" on Manage. The numbers come from
   progress.py, the steps from manage.js. */
(function () {
  const num = (n) => n.toLocaleString();

  // ---- at the start + added - removed = now
  function story(s) {
    const removed = (s.deleted || 0) + (s.archived || 0), same = s.photos != null && !s.added && !removed;
    const end = h('div', { class: 'prog-end prog-now' }, h('span', {}, s.videos && s.videos === s.now ? 'Videos Now' : 'Photos Now'), h('b', {}, num(s.now)),
      h('span', {}, same ? `No change since ${fmtDate(s.at)}` : s.videos && s.videos < s.now ? `Including ${plural(s.videos, 'video')}` : ''));
    // the drive is still being read, or nothing changed yet: one number, not the same one twice
    if (s.photos == null || same) return h('section', { class: 'prog-story one' }, end);
    const where = [s.deleted ? `${num(s.deleted)} deleted for good` : '', s.archived ? `${num(s.archived)} in the Archive` : ''].filter(Boolean).join(', ');
    return h('section', { class: 'prog-story' },
      h('div', { class: 'prog-end prog-start' }, h('span', {}, 'Photos at Start'), h('b', {}, num(s.photos)),
        h('span', {}, s.handed ? `Copy first opened ${fmtDate(s.at)}` : s.about ? `Estimate for ${fmtDate(s.at)}` : fmtDate(s.at),
          s.about ? infoTip('The app didn\'t keep this number yet when you started. It\'s estimated from the days your photos were added.') : null)),
      h('ul', { class: 'prog-thread' },
        s.added ? h('li', {}, h('b', {}, `+${num(s.added)}`), ' Added') : null,
        removed ? h('li', {}, h('b', {}, `−${num(removed)}`), ' Removed', infoTip(`${where}.`)) : null),
      end);
  }

  // ---- a bar for every year; one opens that year's photos
  function byYear(list) {
    if (list.length < 3) return null;
    const n = new Map(list), first = list[0][0], last = list[list.length - 1][0], most = Math.max(...n.values());
    const all = Array.from({ length: last - first + 1 }, (_, i) => first + i);
    const every = [1, 2, 5, 10, 20, 50].find((x) => all.length / x <= 9);
    const open = (y) => { S.mode = 'gallery'; S.q = ''; resetFilterOnly(); S.f.year = String(y); openTab('photos'); };
    return h('section', { class: 'prog-years' }, h('h3', {}, 'Photos by Year'),
      h('div', { class: 'prog-bars' }, all.map((y, i) => {
        const some = n.get(y) || 0, words = `${y}: ${plural(some, 'photo')}`;
        const side = i < all.length * 0.12 ? ' left' : i > all.length * 0.88 ? ' right' : '';
        const mark = y % every === 0 ? h('small', { 'aria-hidden': 'true' }, String(y)) : null;
        return some ? h('button', { class: 'prog-year' + side, 'aria-label': words, 'data-tip': words, onclick: () => open(y) },
          h('i', { style: { height: `${Math.max(2, 100 * some / most)}%` } }), mark) : h('span', { class: 'prog-year' }, mark);
      })));
  }

  // ---- who can be found now
  let who = null;  // the person whose photos are shown

  function focus(p) {
    if (!p.face) return '';
    const pct = (at, size) => `${Math.round(Math.min(1, Math.max(0, at + size / 2)) * 100)}%`;
    return `${pct(p.face.x, p.face.w)} ${pct(p.face.y, p.face.h)}`;
  }
  const picture = (p, large) => h('img', { src: thumbSrc(p.id, p.thumb, large), alt: '', decoding: 'async', style: { objectPosition: focus(p) } });

  function drawPeople(box, list) {
    if (!list.length) { box.remove(); return; }
    const p = list.find((x) => x.name === who) || list[0];
    put(box,
      h('h3', {}, `${p.name} · ${plural(p.photos, 'photo')}`),
      h('div', { class: 'prog-prints' }, p.pictures.map((x, i) => h('button', { 'aria-label': `${p.name}, ${x.taken_at ? fmtDate(x.taken_at) : 'no date'}`,
        onclick: () => openViewerList(p.pictures, i) }, picture(x, true)))),
      list.length > 1 ? h('div', { class: 'prog-faces' }, list.map((x) => h('button', { class: x === p ? 'on' : '', 'aria-pressed': String(x === p),
        onclick: () => { who = x.name; drawPeople(box, list); const b = box.querySelector('.prog-faces .on'); if (b) b.focus(); } },
      h('span', {}, picture(x.face)), h('b', {}, x.name)))) : null);
  }

  // ---- what was done
  function done(x) {
    const list = [
      [x.people, 'Name Added', 'Names Added'], [x.faces, 'Picture You Named', 'Pictures You Named'],
      [x.faces_app, 'Picture the App Named', 'Pictures the App Named'], [x.copies, 'Duplicate Removed', 'Duplicates Removed'],
      [x.dates, 'Date Fixed', 'Dates Fixed'], [x.events, 'Event Confirmed', 'Events Confirmed'], [x.stories, 'Story Written', 'Stories Written'],
    ].filter(([n]) => n > 0).map(([n, one, many]) => [num(n), n === 1 ? one : many]);
    if (x.freed >= 1e6) list.splice(list.findIndex(([, w]) => w.startsWith('Duplicate')) + 1 || list.length, 0, [fmtBytes(x.freed), 'Space Freed']);
    return list.length ? h('section', { class: 'prog-done' }, h('h3', {}, 'Done'),
      h('dl', {}, list.map(([n, words]) => h('div', {}, h('dt', {}, words), h('dd', {}, n))))) : null;
  }

  // ---- what's left
  function line(st, m) {
    const n = stepLeft(st, m);
    return stepEnough(st, m) || !n || st.key === 'naming' ? stepLine(st, m) : `${num(n)} to check`;
  }

  async function setEnough(btn, st, on, redraw) {
    const of = manageOf;
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/progress/enough', { step: st.key, on, left: stepLeft(st) || 0 })));
    if (!r || of !== manageOf) return;
    keepEnough(st.key, r.enough[st.key]);
    redraw();
    const b = document.querySelector(`.prog-left li[data-step="${st.key}"] .prog-enough`);
    if (b) b.focus();
  }

  function drawLeft(box, m) {
    const redraw = () => drawLeft(box, manageSummary);
    const nx = nextStep(m, new Set()), go = nx && stepTodo(nx.st, m) > 0 ? nx.st : null;
    const steps = shownSteps(m), over = steps.filter((st) => stepEnough(st, m));
    const open = steps.filter((st) => !stepEnough(st, m) && (stepLeft(st, m) > 0 || stepStill(st, m) || stepFailed(st, m)));
    const known = !manageError && Object.keys(m).length;
    put(box,
      h('div', { class: 'prog-left-head' },
        open.length || !known ? h('h3', {}, 'To Do', infoTip('Had enough of a step? Press "Mark done". New photos won\'t bring it back, but "Reopen" does.'))
          : h('h3', {}, 'All Caught Up'),
        go ? h('button', { class: 'primary', onclick: () => goStep(go) }, `Next: ${go.title} ›`)
          : h('button', { class: 'primary', onclick: () => { S.mode = 'gallery'; openTab('photos'); } }, 'Browse photos')),
      known ? null : h('p', { class: 'prog-soft' }, 'This list didn\'t load. Your photos are fine. ',
        h('button', { class: 'link', onclick: (e) => busy(e.currentTarget, 'Counting…', () => guard(() => loadManageSummary())).then(redraw) }, 'Try again')),
      h('ul', {}, [...open, ...over].map((st) => {
        const ok = stepEnough(st, m);
        return h('li', { class: ok ? 'done' : '', 'data-step': st.key },
          h('button', { class: 'link prog-step', onclick: () => goStep(st) }, ok ? withIcon('check', st.title) : st.title),
          h('span', { class: 'prog-soft' }, line(st, m)),
          ok || stepLeft(st, m) > 0 ? h('button', { class: 'link prog-enough', 'aria-label': `${ok ? 'Reopen' : 'Mark done'}: ${st.title}`,
            onclick: (e) => setEnough(e.currentTarget, st, !ok, redraw) }, ok ? 'Reopen' : 'Mark done') : null);
      })));
  }

  // Every part comes in by itself, as soon as it's counted: nothing waits for the slowest one, and each has its place from the start.
  window.progressPanel = function (box) {
    box.classList.remove('panel');
    box.classList.add('prog');
    const here = () => box.isConnected;
    const waits = (cls, title, more) => h('section', { class: cls, 'aria-busy': 'true' }, h('h3', {}, title), more);
    const counting = () => h('p', { class: 'prog-soft' }, 'Counting…');
    const top = h('section', { class: 'prog-story one', 'aria-busy': 'true' },
      h('div', { class: 'prog-end prog-now' }, h('span', {}, 'Photos Now'), h('b', {}, '…'), h('span', {}, 'Counting…')));
    const people = waits('prog-people', 'Loading Family and Friends…', h('div', { class: 'prog-prints waiting', 'aria-hidden': 'true' }, Array.from({ length: 8 }, () => h('span'))));
    const did = waits('prog-done', 'Done', counting()), left = waits('prog-left', 'To Do', counting());
    const bars = waits('prog-years', 'Photos by Year', h('div', { class: 'prog-bars' }));
    put(box, top, people, h('div', { class: 'prog-two' }, did, left), bars);

    const swap = (old, el) => (el ? old.replaceWith(el) : old.remove());
    guard(() => api('/api/progress')).then((d) => {
      if (!here()) return;
      if (d) { swap(top, story(d.story)); swap(did, done(d.done)); swap(bars, byYear(d.years)); return; }
      did.remove(); bars.remove();
      top.removeAttribute('aria-busy');
      put(top, h('p', {}, 'Your progress didn\'t load. Your photos are fine. ', h('button', { class: 'link', onclick: () => window.progressPanel(box) }, 'Try again')));
    });
    guard(() => api('/api/progress/people')).then((p) => {
      people.removeAttribute('aria-busy');
      if (here()) drawPeople(people, (p && p.people) || []);
    });
    const draw = (m) => {
      if (left.querySelector('.info-tip:hover, .info-tip.show, :focus-visible, button:active')) return;  // somebody is using it
      left.removeAttribute('aria-busy');
      drawLeft(left, m);
    };
    sameLibrary();
    if (Object.keys(manageSummary).length) draw(manageSummary);  // counted a moment ago, on Manage: it shows at once
    loadManageSummary().catch(() => null).then(() => {
      if (!here()) return;
      draw(manageSummary);
      followCounts(here, draw);
    });
  };
}());
