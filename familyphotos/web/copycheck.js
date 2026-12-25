'use strict';
/* "Make a second copy first?" (copycheck.py): the question before photos are sorted, dated in their files, archived in large
   numbers or deleted for good, the line about a second copy in other dialogs, and the line on Manage.
   `api()` in app.js calls askSecondCopy when the server wants an answer, so every page that changes files gets it. */

const COPY_DO = {
  sort: { start: (n) => `You're about to move ${plural(n, 'file')}`, go: 'Move without a copy', what: 'sorting' },
  dates: { start: (n) => `You're about to change ${plural(n, 'file')}`, go: 'Save without a copy', what: 'saving dates' },
  archive: { start: (n) => `You're about to archive ${plural(n, 'file')}`, go: 'Archive without a copy', what: 'archiving' },
  delete: { start: (n) => `You're about to delete ${plural(n, 'file')}`, go: 'Delete without a copy' },
};
const COPY_TIP = 'A second copy on another drive is the only way back if this drive breaks. Hand down a copy makes one, reads every file back, and changes nothing here. '
  + 'If you copied the drive yourself, the app can check if that copy is complete.';

function copyGoTo(tool) {
  document.querySelectorAll('.modal-bg, .ql-bg').forEach((x) => x.remove());
  location.hash = '#/manage';
  openTool(tool);
}

// Resolves to true to go on without a copy, false to leave everything as it is.
window.askSecondCopy = (q) => new Promise((resolve) => {
  const d = COPY_DO[q.action];
  const one = q.files === 1;
  let answer = false;
  const line = q.uncovered < q.files
    ? `${q.uncovered.toLocaleString()} of these ${plural(q.files, 'file')} ${q.uncovered === 1 ? 'isn\'t' : 'aren\'t'} on your second copy.`
    : `${d.start(q.files)}, and the app hasn't seen a second copy of ${one ? 'it' : 'them'}.`;
  modal('Make a second copy first?', h('div', { class: 'copy-ask' },
    h('p', {}, line, infoTip(COPY_TIP)),
    q.action === 'delete' ? h('p', {}, h('b', {}, 'Deleted photos can\'t be brought back.')) : null,
    q.remembered ? h('p', { class: 'small muted' }, `If you go on, the app won't ask again before ${d.what} on this drive. You can change that in Manage.`) : null),
  (close) => [
    h('button', { onclick: close }, 'Cancel'),
    h('button', { class: `copy-go-on${q.action === 'delete' ? ' danger' : ''}`, onclick: () => { answer = true; close(); } }, d.go),
    h('button', { class: 'copy-check', onclick: () => { close(); copyGoTo('secondcheck'); } }, 'Check a copy I have'),
    h('button', { class: 'primary copy-make', onclick: () => { close(); copyGoTo('clone'); } }, 'Make a second copy')], '', () => resolve(answer));
});

// One line for a dialog that doesn't ask by itself: is this photo safe somewhere else?
window.copyLine = (ids) => {
  const p = h('p', { class: 'small muted copy-line', hidden: true });
  api('/api/second-copy/look', { ids }).then((r) => {
    if (!r.files) return;
    const it = r.files === 1 ? 'This photo is' : 'These photos are';
    p.textContent = !r.uncovered && r.copy ? `${it} also on ${r.copy.name}, ${r.copy.how === 'checked' ? 'checked' : 'copied'} ${fmtDate(r.copy.at)}.`
      : r.uncovered === r.files ? `The app hasn't seen a second copy of ${r.files === 1 ? 'this photo' : 'these photos'}.`
        : `${r.uncovered.toLocaleString()} of these ${plural(r.files, 'photo')} ${r.uncovered === 1 ? 'isn\'t' : 'aren\'t'} on your second copy.`;
    p.hidden = false;
  }).catch(() => {});
  return p;
};

// The line on Manage: how it stands, and the way back to being asked.
window.copyState = (m, redraw) => {
  const c = m && m.second_copy;
  if (!c) return null;
  const make = (label) => h('button', { onclick: () => openTool('clone') }, label);
  const words = !c.copy ? 'The app hasn\'t seen a second copy of this drive.'
    : c.uncovered ? `${plural(c.uncovered, 'photo')} ${c.uncovered === 1 ? 'isn\'t' : 'aren\'t'} on ${c.copy.name}, your second copy.`
      : `All your photos are also on ${c.copy.name}, ${c.copy.how === 'checked' ? 'checked' : 'copied'} ${fmtDate(c.copy.at)}.`;
  const said = c.went_on.map((k) => COPY_DO[k].what);
  return h('section', { class: 'copy-state', 'aria-label': 'Second copy' },
    h('div', { class: 'copy-state-row' }, h('span', {}, words, infoTip(COPY_TIP)), c.uncovered ? h('span', { class: 'copy-state-go' }, h('button', { onclick: () => openTool('secondcheck') }, 'Check a second copy'), make('Make a second copy')) : null),
    c.waiting ? h('div', { class: 'copy-state-row copy-waiting' },
      h('span', {}, `${plural(c.waiting, 'photo')} ${c.waiting === 1 ? 'waits' : 'wait'} to move to the folder of ${c.waiting === 1 ? 'its' : 'their'} new date.`),
      h('button', { onclick: async (e) => {
        const r = await busy(e.currentTarget, 'Starting…', () => guard(() => api('/api/second-copy/move', {})));
        if (r) { toast('The photos are moving to their folders.'); redraw(); }
      } }, c.waiting === 1 ? 'Move it' : 'Move them')) : null,
    said.length ? h('div', { class: 'copy-state-row small muted' },
      h('span', {}, `You chose to go on with ${said.length > 1 ? `${said.slice(0, -1).join(', ')} and ${said[said.length - 1]}` : said[0]} without a second copy.`),
      h('button', { class: 'link', onclick: async () => { if (await guard(() => api('/api/second-copy/ask-again', {}))) redraw(); } }, 'Ask me again')) : null);
};
