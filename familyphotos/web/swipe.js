/* swipe.js: Swipe review (2.8). A full-screen way through Duplicates, look-alikes and Blurry:
 * every photo of one set side by side, as big as the screen allows, and a quick call on each one.
 * Most sets need one keystroke: 1–9 keeps that photo and sends the rest of the set away; Enter does the same
 * for the suggested one (★). Where the rest go is the mode, switched with M or the button at the top:
 * "Archive the rest" (the default, easy to put back) or "Delete the rest" (for good). Remembered (PREF 'swipeMode').
 * One photo at a time (the highlighted one, Tab moves it):
 *   ← or swipe left: delete   ↓ or swipe down: archive   → or swipe right: keep
 *   Z / Backspace: undo   S or ↑: skip the set
 * Nothing touches a file while you swipe: every call can be undone. "Done" shows what will happen, and only
 * after that confirmation do the picks go through the usual jobs (archive first, then delete for good), the
 * same ones deleteFlow uses, with the photo kept in each set getting the tags of the ones that go. On the Blurry
 * page Keep is "They're fine": those photos leave the list (opts.keep).
 * Loaded after app.js and uses its helpers (h, put, add, modal, toast, plural, thumbSrc, mediaSrc, fmtDate,
 * fmtBytes, archiveJob, PREF). */
(() => {
  const WORD = { delete: 'Delete', archive: 'Archive', keep: 'Keep' };
  const SWIPE_PX = 90;
  let mode = PREF.get('swipeMode', 'archive') === 'delete' ? 'delete' : 'archive';  // where the rest of a set goes

  // sets: [{ key, label, items: [...photos], suggest: id or null }]; opts.onDone() after the jobs finish (or on close)
  // opts.keep: what Keep does on this page, when it's more than leaving the photo alone: { says(n), save(ids) }
  function swipeReview(sets, opts = {}) {
    sets = sets.map((s) => ({ ...s, items: s.items.filter((x) => !x.archived) })).filter((s) => s.items.length);
    if (!sets.length) { toast('Nothing to review here.'); return; }
    const calls = new Map();  // photo id -> 'delete' | 'archive' | 'keep'
    const history = [];       // undo steps: each a list of { si, id, prev } (id null = the set was skipped)
    let si = 0, focus = 0, advanceTimer = null;

    const bg = h('div', { class: 'sw-bg', role: 'dialog', 'aria-label': 'Swipe review', tabindex: '-1' });
    const head = h('div', { class: 'sw-head' });
    const stage = h('div', { class: 'sw-stage' });
    const help = h('div', { class: 'sw-help small' },
      '');
    const renderHelp = () => { help.textContent = `Nothing changes until you press Done. Keys: 1–9 or Enter (★) keeps one and ${mode}s the rest · ← delete, ↓ archive, → keep (or swipe) · Z undo · S skip`; };
    add(bg, head, stage, help);

    const set = () => sets[si];
    const undecided = (s) => s.items.filter((x) => !calls.has(x.id));
    const counts = () => {
      const c = { delete: 0, archive: 0, keep: 0 };
      for (const v of calls.values()) c[v] += 1;
      return c;
    };

    function renderHead() {
      const c = counts();
      const s = set();
      put(head,
        h('div', { class: 'sw-title' }, h('b', {}, s ? `Set ${si + 1} of ${sets.length}` : 'All sets done'),
          s && s.label ? h('span', { class: 'small sw-label' }, s.label) : null),
        h('div', { class: 'sw-tally small' },
          h('span', { class: 'sw-t-del' }, `${c.delete} to delete`), ' · ',
          h('span', { class: 'sw-t-arc' }, `${c.archive} to archive`), ' · ',
          h('span', { class: 'sw-t-keep' }, `${c.keep} kept`)),
        h('span', { class: 'spacer' }),
        h('span', { class: 'sw-mode', role: 'group', 'aria-label': 'Where the rest of a set goes', title: 'When you keep one photo (1–9 or Enter), the others are… (M switches)' },
          h('span', { class: 'small' }, 'The rest:'),
          ['archive', 'delete'].map((m) => h('button', { class: 'sw-m sw-m-' + m + (mode === m ? ' on' : ''), 'aria-pressed': String(mode === m),
            onclick: () => setMode(m) }, m === 'archive' ? 'Archive' : 'Delete'))),
        h('button', { disabled: si === 0, onclick: () => go(si - 1), title: 'Back to the set before' }, '‹ Back'),
        h('button', { disabled: !history.length, onclick: undo, title: 'Undo the last choice (Z)' }, withIcon('undo', 'Undo')),
        s ? h('button', { onclick: skip, title: 'Leave this set as it is and go on (S)' }, 'Skip set') : null,
        h('button', { class: 'primary', onclick: finish, title: 'See what will happen, then confirm' }, 'Done…'),
        h('button', { class: 'sw-close', onclick: finish, 'aria-label': 'Close' }, icon('close')));
    }

    function card(x, i, s) {
      const call = calls.get(x.id);
      const img = h('img', { alt: x.filename, draggable: 'false', src: x.thumb ? thumbSrc(x.id, x.thumb, true) : '' });
      if (x.kind !== 'video' && x.kind !== 'document' && x.thumb) {
        // the big preview shows at once; the full photo replaces it when it has loaded, so details can be judged
        const full = new Image();
        full.src = mediaSrc(x.id, x.thumb);
        full.onload = () => { if (img.isConnected) img.src = full.src; };
      }
      const btn = (kind, label, key) => h('button', {
        class: `sw-b sw-b-${kind}` + (call === kind ? ' on' : ''), title: `${WORD[kind]} (${key})`,
        onclick: (e) => { e.stopPropagation(); decide(x.id, call === kind ? null : kind); },
      }, label);
      const el = h('div', { class: 'sw-card' + (i === focus ? ' focus' : '') + (call ? ` is-${call}` : ''), 'data-id': x.id,
        onclick: () => { focus = i; render(); } },
      h('div', { class: 'sw-img' }, img,
        call ? h('div', { class: `sw-stamp sw-stamp-${call}` }, WORD[call]) : null,
        s.suggest === x.id ? h('span', { class: 'sw-star', title: 'The app suggests keeping this one' }, withIcon('star', 'Suggested')) : null,
        s.items.length > 1 && i < 9 ? h('span', { class: 'sw-num', title: `Press ${i + 1} to keep this one and ${mode} the rest` }, String(i + 1)) : null),
      h('div', { class: 'sw-info small' },
        h('div', { class: 'sw-name', title: x.path || x.filename }, x.filename),
        h('div', { class: 'sw-meta' }, [
          x.width ? `${x.width}×${x.height}` : '',
          x.size ? fmtBytes(x.size) : '',
          x.taken_at ? fmtDate(x.taken_at, true) : '',
          x.blur_pct != null ? `${x.blur_pct}% blurry` : '',
        ].filter(Boolean).join(' · ')),
        x.why && x.why.length ? h('div', { class: 'sw-why' }, x.why.join(' · ')) : null),
      h('div', { class: 'sw-btns' }, btn('delete', withIcon('close', 'Delete'), '←'), btn('archive', withIcon('arrowdown', 'Archive'), '↓'), btn('keep', withIcon('check', 'Keep'), '→'),
        s.items.length > 1 ? h('button', { class: 'sw-b sw-b-only', title: `Keep this one and ${mode} the others (${i < 9 ? i + 1 : 'click'})`,
          onclick: (e) => { e.stopPropagation(); focus = i; keepOne(x.id); } }, `Keep only this${i < 9 ? ` (${i + 1})` : ''}`) : null));
      dragToDecide(el, x.id);
      return el;
    }

    function render() {
      renderHead();
      renderHelp();
      const s = set();
      if (!s) {
        put(stage, h('div', { class: 'sw-end' }, h('h2', {}, 'Nothing has changed yet'),
          h('p', {}, 'Press Done to see what will happen, then confirm.'),
          h('div', { class: 'row', style: { justifyContent: 'center' } },
            h('button', { onclick: undo, disabled: !history.length }, withIcon('undo', 'Undo the last choice')),
            h('button', { class: 'primary', onclick: finish }, 'Done…'))));
        return;
      }
      focus = Math.max(0, Math.min(s.items.length - 1, focus));
      stage.style.setProperty('--n', String(s.items.length));
      put(stage, s.items.map((x, i) => card(x, i, s)));
    }

    function go(n) {
      clearTimeout(advanceTimer);
      si = Math.max(0, Math.min(sets.length, n));
      const s = set();
      focus = s ? Math.max(0, s.items.findIndex((x) => !calls.has(x.id))) : 0;
      render();
    }

    function decide(id, kind) {
      const prev = calls.get(id) || null;
      if (prev === kind) return;
      history.push([{ si, id, prev }]);
      if (kind) calls.set(id, kind); else calls.delete(id);
      const s = set();
      const left = undecided(s);
      if (!left.length) {
        render();
        clearTimeout(advanceTimer);
        advanceTimer = setTimeout(() => go(si + 1), 280);  // a moment to see the last call land
        return;
      }
      // move on to the next photo of the set that has no call yet
      const at = s.items.findIndex((x) => x.id === id);
      const next = s.items.findIndex((x, i) => i > at && !calls.has(x.id));
      focus = next >= 0 ? next : s.items.indexOf(left[0]);
      render();
    }

    function setMode(m) {
      mode = m;
      PREF.set('swipeMode', m);
      render();
    }

    // keep one photo of the set; the others are archived or deleted, as the mode says
    function keepOne(keep) {
      const s = set();
      if (!s) return;
      if (keep == null) keep = s.suggest && s.items.some((x) => x.id === s.suggest) ? s.suggest : s.items[focus].id;
      const step = [];
      for (const x of s.items) {
        const kind = x.id === keep ? 'keep' : mode;
        if (calls.get(x.id) !== kind) { step.push({ si, id: x.id, prev: calls.get(x.id) || null }); calls.set(x.id, kind); }
      }
      if (step.length) history.push(step);
      render();
      clearTimeout(advanceTimer);
      advanceTimer = setTimeout(() => go(si + 1), 280);
    }

    function skip() {
      if (!set()) return;
      history.push([{ si, id: null, prev: null }]);
      go(si + 1);
    }

    function undo() {
      const step = history.pop();
      if (!step) return;
      clearTimeout(advanceTimer);
      for (const x of step) if (x.id != null) { if (x.prev) calls.set(x.id, x.prev); else calls.delete(x.id); }
      const u = step[step.length - 1];
      si = u.si;
      const s = set();
      const at = u.id != null ? s.items.findIndex((x) => x.id === u.id) : -1;
      focus = at >= 0 ? at : 0;
      render();
    }

    // drag a photo left, right or down to make the call; a short drag springs back
    function dragToDecide(el, id) {
      const pic = el.querySelector('.sw-img');
      let start = null;
      pic.addEventListener('pointerdown', (e) => {
        if (e.button !== 0) return;
        start = { x: e.clientX, y: e.clientY };
        pic.setPointerCapture(e.pointerId);
      });
      pic.addEventListener('pointermove', (e) => {
        if (!start) return;
        const dx = e.clientX - start.x, dy = Math.max(0, e.clientY - start.y);
        pic.style.transform = `translate(${dx}px, ${dy}px) rotate(${dx / 30}deg)`;
        const kind = Math.abs(dx) > dy ? (dx < -SWIPE_PX ? 'delete' : dx > SWIPE_PX ? 'keep' : null) : (dy > SWIPE_PX ? 'archive' : null);
        pic.dataset.hint = kind || '';
      });
      const end = (e) => {
        if (!start) return;
        const dx = e.clientX - start.x, dy = e.clientY - start.y;
        start = null;
        pic.style.transform = '';
        pic.dataset.hint = '';
        const kind = Math.abs(dx) > Math.abs(dy) ? (dx < -SWIPE_PX ? 'delete' : dx > SWIPE_PX ? 'keep' : null) : (dy > SWIPE_PX ? 'archive' : null);
        if (kind) { e.stopPropagation(); decide(id, kind); }
      };
      pic.addEventListener('pointerup', end);
      pic.addEventListener('pointercancel', () => { start = null; pic.style.transform = ''; pic.dataset.hint = ''; });
    }

    function onKey(e) {
      if (!bg.isConnected || $('.modal-bg')) return;
      if (e.ctrlKey || e.metaKey || e.altKey) return;
      const s = set();
      const cur = s && s.items[focus];
      const k = e.key;
      let used = true;
      if (k === 'ArrowLeft' && cur) decide(cur.id, 'delete');
      else if (k === 'ArrowDown' && cur) decide(cur.id, 'archive');
      else if (k === 'ArrowRight' && cur) decide(cur.id, 'keep');
      else if ((k === 'ArrowUp' || k === 's' || k === 'S') && s) skip();
      else if (k === 'z' || k === 'Z' || k === 'Backspace') undo();
      else if (k === 'Enter' && s) keepOne(null);
      else if (k === 'm' || k === 'M') setMode(mode === 'archive' ? 'delete' : 'archive');
      else if (k === 'Tab' && s) { focus = (focus + (e.shiftKey ? s.items.length - 1 : 1)) % s.items.length; render(); }
      else if (/^[1-9]$/.test(k) && s && Number(k) <= s.items.length) { focus = Number(k) - 1; keepOne(s.items[focus].id); }
      else if (k === 'Escape') finish();
      else used = false;
      if (used) { e.preventDefault(); e.stopPropagation(); }
    }

    function close() {
      clearTimeout(advanceTimer);
      document.removeEventListener('keydown', onKey, true);
      bg.remove();
      document.body.classList.remove('sw-open');
    }

    function plan(kind) {
      const out = [];
      for (const s of sets) {
        const ids = s.items.filter((x) => calls.get(x.id) === kind).map((x) => x.id);
        if (!ids.length) continue;
        const kept = s.items.find((x) => calls.get(x.id) === 'keep');
        out.push({ ids, keep_id: kept ? kept.id : null });
      }
      return out;
    }

    // Done: say what will happen, then archive and delete in the background
    function finish() {
      const arc = plan('archive'), del = plan('delete');
      const na = arc.reduce((a, s) => a + s.ids.length, 0), nd = del.reduce((a, s) => a + s.ids.length, 0);
      const kept = opts.keep ? plan('keep').flatMap((s) => s.ids) : [];
      if (!na && !nd && !kept.length) { close(); if (opts.onDone) opts.onDone(); return; }
      bg.style.display = 'none';
      const go = h('button', { class: nd ? 'danger' : 'primary', onclick: async (e) => {
        const btn = e.currentTarget;
        const ok = last && last.lastOk();
        // the kept ones first: saving them again does no harm if the next step is called off
        if (kept.length && !await busy(btn, 'Saving…', () => opts.keep.save(kept, !na && !nd))) return;
        // both go on in the background, the archiving first
        if (na && !await archiveJob('archive', arc, na, null, btn)) return;
        if (nd && !await archiveJob('delete', del, nd, null, btn, ok) && !na) return;
        closeIt();
        close();
        if (opts.onDone) opts.onDone();
      } }, [na ? `Archive ${na.toLocaleString()}` : '', nd ? `delete ${nd.toLocaleString()} for good` : '', na || nd ? '' : `Keep ${kept.length.toLocaleString()}`].filter(Boolean).join(' and ').replace(/^d/, 'D'));
      const last = nd ? lastCopyCheck(del, go, nd > MANY_AT_ONCE) : null;
      let closeIt;
      modal('Go ahead with your choices?', h('div', {},
        na ? h('p', {}, h('b', {}, `Archive ${plural(na, 'photo')}.`), ' They stay on this drive, and you can put them back from Manage › Clean up › Archive.') : null,
        nd ? h('p', {}, h('b', {}, `Delete ${plural(nd, 'photo')} for good.`), ' They won\'t be in the Recycle Bin or Trash. This can\'t be undone.') : null,
        last,
        kept.length ? h('p', {}, h('b', {}, `Keep ${plural(kept.length, 'photo')}.`), ` ${opts.keep.says(kept.length)}`) : null,
        [...arc, ...del].some((x) => x.keep_id) ? h('p', { class: 'small muted' }, 'Their tags, stories and best date go to the photo you keep.') : null),
      (closeModal) => { closeIt = closeModal; return [
        h('button', { onclick: () => { closeModal(); bg.style.display = ''; bg.focus(); } }, 'Go back'),
        h('button', { onclick: () => { closeModal(); close(); if (opts.onDone) opts.onDone(); } }, 'Forget my choices'),
        go,
      ]; }, 'sticky', () => { if (bg.isConnected && bg.style.display === 'none') { bg.style.display = ''; bg.focus(); } }); // Escape is Go back
    }

    document.addEventListener('keydown', onKey, true);
    add(document.body, bg);
    document.body.classList.add('sw-open');
    go(0);
    bg.focus();
  }

  window.swipeReview = swipeReview;
})();
