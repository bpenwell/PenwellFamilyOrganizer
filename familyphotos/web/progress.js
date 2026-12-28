/* progress.js: Manage › Progress. Who can be found now, what was done on this drive so far, and what's left. Done and left
   are never put in one fraction: naming a face finds more faces to check, and that must not take anything away.
   Opens from "See your progress" on Manage. The numbers come from progress.py, the steps from manage.js. */
(function () {
  let who = null;  // the person whose photos are on top

  function focus(p) {
    if (!p.face) return '';
    const pct = (at, size) => `${Math.round(Math.min(1, Math.max(0, at + size / 2)) * 100)}%`;
    return `${pct(p.face.x, p.face.w)} ${pct(p.face.y, p.face.h)}`;
  }
  const picture = (p, large) => h('img', { src: thumbSrc(p.id, p.thumb, large), alt: '', decoding: 'async', style: { objectPosition: focus(p) } });

  function people(d, redraw) {
    const p = d.people.find((x) => x.name === who) || d.people[0];
    const n = d.done.people, now = d.start && d.start.nobody && n > 0
      ? `When you started, nobody had a name. Now ${n === 1 ? '1 person does' : `${n.toLocaleString()} people do`}.` : null;
    return h('section', { class: 'prog-people' },
      h('h3', {}, `You can find ${p.name} in ${plural(p.photos, 'photo')} now`),
      now ? h('p', { class: 'muted' }, now) : null,
      h('div', { class: 'prog-prints' }, p.pictures.map((x, i) => h('button', { title: 'See it bigger', 'aria-label': `${p.name}, ${fmtDate(x.taken_at)}`,
        onclick: () => openViewerList(p.pictures, i) }, picture(x, true)))),
      d.people.length > 1 ? h('div', { class: 'prog-faces' }, d.people.map((x) => h('button', { class: x === p ? 'on' : '', 'aria-pressed': String(x === p),
        onclick: () => { who = x.name; redraw(); const b = document.querySelector('.prog-faces .on'); if (b) b.focus(); } },
      h('span', {}, picture(x.face)), h('b', {}, x.name)))) : null);
  }

  function facts(d) {
    const x = d.done, freed = x.freed ? `about ${fmtBytes(x.freed)} freed` : null;
    const list = [
      [x.copies, 'extra copy cleared', 'extra copies cleared', freed],
      [x.photos, 'other photo cleared', 'other photos cleared', x.copies ? null : freed],
      [x.faces, 'face named by hand', 'faces named by hand', x.faces_app ? `the app recognized ${x.faces_app.toLocaleString()} more` : null],
      [x.dates, 'date fixed', 'dates fixed'], [x.events, 'event confirmed', 'events confirmed'], [x.stories, 'story written', 'stories written'],
    ].filter(([n]) => n > 0);
    return list.length ? h('dl', { class: 'prog-facts' }, list.map(([n, one, many, more]) => h('div', {},
      h('dt', {}, n === 1 ? one : many, more ? h('span', { class: 'muted small' }, more) : null), h('dd', {}, n.toLocaleString())))) : null;
  }

  function since(d) {
    const s = d.start;
    if (!s) return null;
    const about = s.about ? 'About ' : '';
    return h('span', { class: 'muted prog-since' }, `Since ${fmtDate(s.at)}`,
      infoTip(`${about}${plural(s.photos, 'photo')} at the start${s.added ? `, ${s.added.toLocaleString()} added since` : ''}. This page counts everything done on this drive, by anyone who uses it.`));
  }

  async function setEnough(btn, st, on, redraw) {
    const r = await busy(btn, 'Saving…', () => guard(() => api('/api/progress/enough', { step: st.key, on, left: stepLeft(st) || 0 })));
    if (!r) return;
    manageSummary.enough = r.enough;
    redraw();
    if (on) toast(`${st.title} is finished. New photos won't undo that.`);
  }

  function steps(m, redraw) {
    const list = shownSteps(m).filter((st) => stepEnough(st, m) || stepLeft(st, m) > 0);
    if (!list.length) return null;
    return h('section', { class: 'prog-left' },
      h('h3', {}, 'What\'s left', infoTip('You decide when a step is finished. "That\'s enough" ticks it off, and photos you add later don\'t undo it. You can open it again at any time.')),
      h('ul', {}, list.map((st) => {
        const ok = stepEnough(st, m);
        return h('li', { class: ok ? 'done' : '', 'data-step': st.key },
          h('button', { class: 'link prog-step', onclick: () => goStep(st) }, ok ? withIcon('check', st.title) : st.title),
          h('span', { class: 'muted' }, stepLine(st, m)),
          h('button', { class: 'prog-enough', 'aria-label': `${ok ? 'Open again' : 'That\'s enough'}: ${st.title}`, onclick: (e) => setEnough(e.currentTarget, st, !ok, redraw) }, ok ? 'Open again' : 'That\'s enough'));
      })));
  }

  window.progressPanel = async function (box) {
    box.classList.remove('panel');
    box.classList.add('prog');
    put(box, h('p', { class: 'muted' }, 'Counting what was done…'));
    const here = () => box.isConnected;
    const [d] = await Promise.all([guard(() => api('/api/progress')), loadManageSummary().catch(() => null)]);
    if (!here() || !d) return;
    const draw = (m = manageSummary) => {
      const nx = nextStep(m, new Set()), go = nx && stepTodo(nx.st, m) > 0 ? nx.st : null;
      const some = facts(d);
      put(box,
        d.people.length ? people(d, draw) : null,
        some || h('p', {}, 'Nothing here yet. Clear out a duplicate or name a face, and it shows up on this page.'),
        h('div', { class: 'prog-next' },
          go ? h('button', { class: 'primary', onclick: () => goStep(go) }, `Next: ${go.title} ›`)
            : h('button', { class: 'primary', onclick: () => { S.mode = 'gallery'; openTab('photos'); } }, 'Browse photos'),
          some ? since(d) : null),
        steps(m, draw));
    };
    draw();
    followCounts(here, (m) => { if (!box.querySelector('.info-tip:hover, .info-tip.show, :focus-visible')) draw(m); });
  };
}());
