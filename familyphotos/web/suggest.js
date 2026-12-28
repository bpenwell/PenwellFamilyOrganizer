/* suggest.js: search-engine style autocomplete for the search boxes.
   Loaded after app.js and uses its helpers ($, h, put, PREF, runSearch, rememberSearch).
   attachSuggest(input, go) puts a list under the box: recent searches while it's empty, and as you type,
   people, places, events, tags and years from /api/suggest, each with how many photos it finds.
   Picking one completes the word being typed ("Alex bas" -> "Alex baseball") and runs the search. */
'use strict';

(function () {
  let quietUntil = 0; // after a search runs, don't pop the list open again on the box that gets focus
  let uid = 0;

  function recentItems(typed) {
    const t = typed.trim().toLowerCase();
    return PREF.get('recent', [])
      .filter((q) => q && (!t || (q.toLowerCase().startsWith(t) && q.toLowerCase() !== t)))
      .slice(0, t ? 2 : 8)
      .map((q) => ({ label: q, kind: 'Recent', query: q, typed: typed.trim() }));
  }
  const CLEAR = { label: 'Clear recent searches', kind: '', query: 'Clear recent searches', clear: true };

  // the label with the typed part in bold
  function marked(label, typed) {
    const t = (typed || '').trim();
    const i = t ? label.toLowerCase().indexOf(t.toLowerCase()) : -1;
    if (i < 0) return [label];
    return [label.slice(0, i), h('strong', { class: 'sg-hit' }, label.slice(i, i + t.length)), label.slice(i + t.length)];
  }

  function attachSuggest(input, go, idea) {  // idea: what Enter in the empty box looks for
    if (!input || input.dataset.suggest) return;
    input.dataset.suggest = '1';
    input.setAttribute('autocomplete', 'off');
    const id = `sg-list-${++uid}`;
    const box = h('div', { class: 'sg-box', id, role: 'listbox', hidden: true });
    input.setAttribute('role', 'combobox');
    input.setAttribute('aria-autocomplete', 'list');
    input.setAttribute('aria-controls', id);
    input.setAttribute('aria-expanded', 'false');
    const host = input.parentElement;
    host.classList.add('sg-host');
    host.appendChild(box);

    let items = [], active = -1, seq = 0, timer = null;

    function close() {
      box.hidden = true; items = []; active = -1;
      input.setAttribute('aria-expanded', 'false');
      input.removeAttribute('aria-activedescendant');
      seq++; // drop answers still on the way
    }
    function setActive(i) {
      active = i;
      box.querySelectorAll('.sg-item').forEach((el, j) => el.classList.toggle('on', j === i));
      if (i >= 0) input.setAttribute('aria-activedescendant', `${id}-${i}`);
      else input.removeAttribute('aria-activedescendant');
    }
    function show(list, typed) {
      items = list; active = -1;
      if (!list.length || document.activeElement !== input) { close(); return; }
      put(box, list.map((it, i) => h('div', {
        class: `sg-item${it.kind === 'Recent' ? ' recent' : it.clear ? ' clear' : ''}`, id: `${id}-${i}`, role: 'option',
        onmousedown: (e) => e.preventDefault(), // keep the focus in the box
        onmousemove: () => { if (active !== i) setActive(i); },
        onclick: () => choose(i),
      },
      h('span', { class: 'sg-icon', 'aria-hidden': 'true' }, icon(it.kind === 'Recent' ? 'recent' : it.clear ? 'close' : 'search')),
      h('span', { class: 'sg-label' }, it.kind === 'Recent' ? marked(it.label, typed) : [it.query.slice(0, it.query.length - it.label.length), marked(it.label, it.typed)],
        it.detail ? h('span', { class: 'sg-detail' }, it.detail) : null),
      h('span', { class: 'sg-meta' }, it.kind === 'Recent' ? 'Recent' : it.kind,
        it.count != null ? h('span', { class: 'sg-count' }, ` · ${Number(it.count).toLocaleString()}`) : null))));
      box.hidden = false;
      input.setAttribute('aria-expanded', 'true');
    }
    function refresh() {
      clearTimeout(timer);
      const q = input.value;
      const mine = ++seq;
      if (!q.trim()) { const r = recentItems(''); show(r.length ? [...r, CLEAR] : r, ''); return; }
      const recent = recentItems(q);
      timer = setTimeout(async () => {
        let got = [];
        try {
          const r = await fetch('/api/suggest?q=' + encodeURIComponent(q));
          if (r.ok) got = (await r.json()).suggestions || [];
        } catch (e) { /* offline: recent searches only */ }
        if (mine !== seq || input.value !== q) return;
        const seen = new Set(recent.map((x) => x.query.toLowerCase()));
        show([...recent, ...got.filter((x) => !seen.has(x.query.toLowerCase()))].slice(0, 8), q);
      }, 90);
    }
    function choose(i) {
      const it = items[i];
      if (!it) return;
      if (it.clear) { PREF.set('recent', []); close(); return; }
      input.value = it.query;
      close();
      quietUntil = Date.now() + 800;
      go(it.query);
    }

    input.addEventListener('input', () => refresh());
    // typed text shows matches on focus; an empty box shows recent searches once clicked (not on page load)
    input.addEventListener('focus', () => { if (Date.now() > quietUntil && input.value.trim()) refresh(); });
    input.addEventListener('mousedown', () => { if (box.hidden) setTimeout(refresh, 0); });
    input.addEventListener('blur', () => close());
    // capture: runs before the box's own Enter handler, so a picked suggestion wins
    input.addEventListener('keydown', (e) => {
      const open = !box.hidden && items.length > 0;
      if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
        if (!open) { refresh(); e.preventDefault(); return; }
        e.preventDefault();
        const n = items.length;
        setActive(e.key === 'ArrowDown' ? (active + 1 + 1) % (n + 1) - 1 : (active + n + 1) % (n + 1) - 1);
      } else if (e.key === 'Enter') {
        if (e.isComposing) return;
        e.preventDefault(); e.stopImmediatePropagation();
        if (open && active >= 0) { choose(active); return; }
        const q = input.value.trim() || (idea ? idea() : '');
        close();
        quietUntil = Date.now() + 800;
        if (q) go(q);
      } else if (e.key === 'Tab' && open && !e.shiftKey) {
        // fill in the suggestion and keep typing
        const it = items[Math.max(active, 0)];
        if (it.clear) return;
        e.preventDefault();
        input.value = it.query + ' ';
        input.dispatchEvent(new Event('input', { bubbles: true }));
      } else if (e.key === 'Escape' && open) {
        e.preventDefault(); e.stopPropagation();
        close();
      }
    }, true);
    return { close, refresh };
  }
  window.attachSuggest = attachSuggest;

  // the search box in the header comes and goes with the library: attach to each new one
  function watchHeader() {
    const el = document.querySelector('header.top input[type=search]');
    if (el && !el.dataset.suggest) {
      attachSuggest(el, (q) => {
        el.value = q;
        if (typeof rememberSearch === 'function') rememberSearch(q);
        runSearch(q);
      });
    }
  }
  const root = document.getElementById('app') || document.body;
  new MutationObserver(watchHeader).observe(root, { childList: true, subtree: true });
  watchHeader();
}());
