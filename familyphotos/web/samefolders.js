'use strict';
/* Manage › Duplicate folders (samefolders.py): pick a pair, both are read whole, then the photos that are the same can go from one of them. */

window.sameFoldersPanel = async function sameFoldersPanel(box) {
  const here = () => box.isConnected && S.tool === 'samefolders';
  const name = (p) => h('b', {}, p.split('/').pop());
  const where = (p) => h('span', { class: 'small muted same-where' }, p.replace(/\//g, ' › '));
  const lead = 'Compare two folders, then keep their photos once. Only photos and videos that are exactly the same can go.';

  const list = async () => {
    const r = await guard(() => api('/api/same-folders'));
    if (!r || !here()) return;
    if (r.job && (r.job.state === 'working' || r.job.state === 'paused' || r.job.state === 'waiting' || r.job.state === 'stopping')) { follow(); return; }
    put(box, h('p', { class: 'org-lead' }, lead, infoTip('Both folders are read from start to end first, documents too.')),
      r.pairs.length ? null : h('p', { class: 'muted' }, 'No two folders hold the same photos.'),
      h('div', { class: 'same-list' }, r.pairs.map((p) => h('div', { class: 'same-pair' },
        h('div', { class: 'same-side' }, name(p.a), where(p.a), h('span', { class: 'small' }, plural(p.a_count, 'photo'))),
        h('div', { class: 'same-side' }, name(p.b), where(p.b), h('span', { class: 'small' }, plural(p.b_count, 'photo'))),
        h('div', { class: 'same-go' }, h('span', { class: 'small muted' }, `${p.same.toLocaleString()} look the same`),
          h('button', { class: 'primary', onclick: (e) => busy(e.currentTarget, 'Starting…', () => compare(p.a, p.b)) }, 'Compare'))))),
      r.total > r.pairs.length ? h('p', { class: 'small muted' }, `The ${r.pairs.length} biggest of ${r.total.toLocaleString()} are shown.`) : null);
  };

  const compare = async (a, b) => { if (await guard(() => api('/api/same-folders/compare', { a, b }))) follow(); };

  const follow = async () => {
    const bar = h('i', { style: { width: '0%' } }), line = h('div', { class: 'small muted' }, 'Starting…');
    const stop = h('button', { onclick: async () => { stop.disabled = true; await api('/api/jobs/samefolders/stop', {}).catch(() => {}); } }, 'Stop');
    let first = true, misses = 0;
    const tick = async () => {
      const r = await api('/api/same-folders').catch(() => null);
      if (!here()) return;
      const j = r && r.job;
      if (!j) { if (++misses < 15) setTimeout(tick, 700); else list(); return; }
      misses = 0;
      if (first) {
        first = false;
        put(box, h('h3', {}, 'Comparing every file'), h('p', { class: 'same-names' }, name(j.a), ' and ', name(j.b)), h('div', { class: 'bar big' }, bar), line, h('div', { class: 'row' }, stop));
      }
      if (['working', 'paused', 'waiting', 'stopping'].includes(j.state)) {
        const pct = j.total ? Math.min(100, Math.round((j.done / j.total) * 100)) : 0;
        bar.style.width = `${pct}%`;
        line.textContent = j.total ? [`${fmtBytes(j.done)} of ${fmtBytes(j.total)}`, `${pct}%`, j.state === 'working' ? fmtEta(j.eta_seconds) : JOB_STATE[j.state]].filter(Boolean).join(' · ') : 'Listing the files…';
        setTimeout(tick, 500);
      } else if (j.state === 'done' && j.result) result(j);
      else { if (j.state === 'failed') toast(j.detail || 'The folders couldn\'t be compared.'); list(); }
    };
    tick();
  };

  const names = (n, some, words) => (n ? h('details', { class: 'same-names-list' }, h('summary', {}, words),
    h('ul', {}, some.map((x) => h('li', {}, x.replace(/\//g, ' › '))), n > some.length ? h('li', { class: 'muted' }, `and ${(n - some.length).toLocaleString()} more`) : null)) : null);

  const result = (j) => {
    const r = j.result, n = r.sets.length;
    const allSame = r.same === r.a_files && r.same === r.b_files && !r.unread;
    const side = (k, other) => {
      const path = j[k], stay = r[`${k}_stay`];
      return h('div', { class: 'same-side' }, name(path), where(path),
        h('span', { class: 'small' }, plural(r[`${k}_files`], 'file')),
        names(r[`only_${k}`], r[`only_${k}_names`], `${plural(r[`only_${k}`], 'file')} only in this one`),
        n ? h('div', { class: 'row' }, h('button', { onclick: () => {
          const at = k === 'a' ? 0 : 1;
          deleteFlow(r.sets.map((s) => ({ ids: [s[at]], keep_id: s[1 - at] })), () => { if (here()) list(); }, {
            done: () => { if (here()) list(); },
            intro: `The photos and videos in ${path.replace(/\//g, ' › ')} go, and the ones in ${j[other].replace(/\//g, ' › ')} stay. `
              + (stay ? `${plural(stay, 'other file stays', 'other files stay')} where ${stay === 1 ? 'it is' : 'they are'}. ` : '')
              + 'Do this only when you have a second copy of the whole drive that was checked.' });
        } }, 'Take the copies out of this one…')) : null);
    };
    put(box, h('button', { class: 'link', onclick: list }, '‹ Duplicate folders'),
      h('h3', {}, allSame ? 'These two folders are exactly the same' : `${plural(r.same, 'file is', 'files are')} exactly the same`),
      h('p', {}, n ? `You can take out one copy of ${plural(n, 'photo or video', 'photos and videos')} (${fmtBytes(r.bytes)}).` : 'There\'s nothing to take out.'),
      r.in_disc ? h('p', { class: 'small' }, `${plural(r.in_disc, 'video')} ${r.in_disc === 1 ? 'is' : 'are'} part of a DVD or another set of files that only works whole, so ${r.in_disc === 1 ? 'it stays' : 'they stay'}. `,
        h('button', { class: 'link', onclick: () => openTool('dupes') }, 'Duplicates'), ' can take out a whole DVD that is here twice.') : null,
      names(r.differ, r.differ_names, `${plural(r.differ, 'file has', 'files have')} the same name but ${r.differ === 1 ? 'isn\'t' : 'aren\'t'} the same. Both stay`),
      names(r.unread, r.unread_names, `${plural(r.unread, 'file', 'files')} couldn't be compared and ${r.unread === 1 ? 'stays' : 'stay'}`),
      h('div', { class: 'same-pair same-two' }, side('a', 'b'), side('b', 'a')));
  };

  await list();
};
