'use strict';
/* "Make a second copy first?" (copycheck.py): the question before photos are sorted, dated in their files, or
   archived or deleted a whole tab of Duplicates at once, the line about a second copy in other dialogs, and the line on Manage.
   `api()` in app.js calls askSecondCopy when the server wants an answer, so every page that changes files gets it. */

const COPY_DO = {
  sort: { start: (n) => `You're about to move ${plural(n, 'file')}`, go: 'Move', verb: 'move', only: 'Files are only moved on', now: (n, at) => `moves the ${n} on ${at} now`, what: 'sorting' },
  dates: { start: (n) => `You're about to change ${plural(n, 'file')}`, go: 'Save', verb: 'change', only: 'Dates are only saved on', now: (n, at) => `saves the dates in the ${n} on ${at} now`, what: 'saving dates' },
  archive: { start: (n) => `You're about to archive ${plural(n, 'file')}`, go: 'Archive', verb: 'archive', only: 'Photos are only set aside on', now: (n, at) => `sets the ${n} on ${at} aside now`, what: 'archiving' },
  delete: { start: (n) => `You're about to delete ${plural(n, 'file')}`, go: 'Delete', verb: 'delete', only: 'Photos are only deleted from', now: (n, at) => `deletes the ${n} from ${at} now` },
};
const COPY_TIP = 'A second copy on another drive is the only way back if this drive breaks. Hand down a copy makes one, reads every file back, and changes nothing here. '
  + 'If you copied the drive yourself, the app can check if that copy is complete.';

function copyGoTo(tool) {
  document.querySelectorAll('.modal-bg, .ql-bg').forEach((x) => x.remove());
  location.hash = '#/manage';
  openTool(tool);
}

const copyDrive = (x) => (x.letter && x.letter !== x.name ? `${x.name} (${x.letter})` : x.name);

// What the app knows more than "no second copy" (copycheck.py, _news): the title, the lines and the buttons.
// Another drive is named here, so every one of these says first that only the open drive changes.
function copyStop(q, d) {
  const x = q.stop, other = copyDrive(x), here = (q.here && copyDrive(q.here)) || 'this drive';
  const files = plural(q.files, 'file');
  const only = h('p', { class: 'copy-only' }, h('b', {}, `${d.only} ${here}.`), ` Nothing on ${other} is touched.`);
  if (x.why === 'unchecked') {
    return { title: 'Check your other drive first?', only, line: `${other} looks like a second copy of this drive, but the app hasn't checked that everything is on it.`,
      check: `Check ${x.name} first`, go: `${d.go} without checking`,
      ways: [`reads both drives and shows what is missing on ${x.name}. That can take hours. You can come back to this afterwards.`,
        `${d.now(files, here)}. Pick this if you know that ${x.name} has your photos.`] };
  }
  if (x.why === 'is a copy') return { title: 'This drive is a second copy', only, line: `It's the second copy of ${x.name}. If you ${d.verb} ${files} here, the two drives aren't the same any more.`, check: '', go: `${d.go} anyway` };
  const n = plural(q.uncovered, 'file');
  return { title: `${n} ${q.uncovered === 1 ? 'isn\'t' : 'aren\'t'} on your second copy`, only,
    line: `If something goes wrong here, ${q.uncovered === 1 ? 'that file' : `those ${n}`} can't be brought back from ${x.name}.`,
    check: x.how === 'checked' ? 'See what is missing' : 'Check the second copy', go: `${d.go} anyway` };
}

// Resolves to what goes along with the request to go on without a copy, or to null to leave everything as it is.
// `path`: the address that asked. For deleting, DELETE was typed one step before, so it isn't asked for again.
window.askSecondCopy = (q, path) => new Promise((resolve) => {
  const d = COPY_DO[q.action], stop = q.stop ? copyStop(q, d) : null, del = q.action === 'delete';
  const tick = !!stop && !del;
  let answer = null;
  const line = stop ? stop.line : q.uncovered < q.files
    ? `${q.uncovered.toLocaleString()} of these ${plural(q.files, 'file')} ${q.uncovered === 1 ? 'isn\'t' : 'aren\'t'} on your second copy.`
    : `${d.start(q.files)}, and the app hasn't seen a second copy of ${q.files === 1 ? 'it' : 'them'}.`;
  const goWord = stop ? stop.go : `${d.go} without a copy`;
  const go = h('button', { class: `copy-go-on${del ? ' danger' : ''}`, disabled: tick, onclick: () => { answer = tick ? { understood: true } : {}; close_(); } }, goWord);
  const box = h('input', { type: 'checkbox', class: 'copy-sure', onchange: () => { go.disabled = !box.checked; } });
  let close_;
  modal(stop ? stop.title : 'Make a second copy first?', h('div', { class: 'copy-ask' },
    stop ? stop.only : null,
    h('p', {}, line, infoTip(COPY_TIP)),
    stop && stop.ways ? h('ul', { class: 'copy-ways' }, [stop.check, stop.go].map((w, i) => h('li', {}, h('b', {}, w), ` ${stop.ways[i]}`))) : null,
    path === '/api/duplicates/all' ? h('p', {}, 'Either way, one photo of each set stays on this drive.') : null,
    del ? h('p', {}, h('b', {}, 'Deleted photos can\'t be brought back.')) : null,
    tick ? h('label', { class: 'copy-risk' }, box, ' I understand that these files may be nowhere else') : null,
    q.remembered ? h('p', { class: 'small muted' }, `If you go on, the app won't ask again before ${d.what} on this drive${stop ? ', unless it finds out something new' : ''}. You can change that in Manage.`) : null),
  (close) => {
    close_ = close;
    const to = (tool, label, cls) => h('button', { class: cls, onclick: () => { close(); copyGoTo(tool); } }, label);
    return [h('button', { onclick: close }, 'Cancel'), go,
      ...(stop ? (stop.check ? [to('secondcheck', stop.check, 'primary copy-check')] : []) : [to('secondcheck', 'Check a copy I have', 'copy-check'), to('clone', 'Make a second copy', 'primary copy-make')])];
  }, '', () => resolve(answer));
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
