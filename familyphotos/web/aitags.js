'use strict';
/* Manage › AI tags (ai_tags.py): suggest places, events and things for each event. Hand-Down Drive cloud comes first; your own
   AI agent (one prompt to copy, agent_prompt.py) and your own API key are under "Other ways". Except for the agent it begins
   with one event: see what the AI makes of it, keep it or throw it away, then tag the rest as the "AI tags" job. */

const AIT = { timer: null, seen: [] };  // seen: the events that were offered and passed over

const AI_WAYS = [
  ['cloud', 'Hand-Down Drive cloud', 'Recommended · included with a product key',
    'Nothing to set up. The AI looks at small previews of your photos, never the photos themselves.'],
  ['files', 'Your own AI agent', 'Copy one prompt, and your agent does the work',
    'An AI agent is a program on your computer that can open files and work through them, such as Claude Code or Codex. It uses the plan you have with that company.'],
  ['own_key', 'Your own API key', 'Use your own Anthropic account',
    'Use your own account with Anthropic, the company that makes the AI. The previews go to them, and your account pays.'],
];

const aiLive = (j) => j && ['working', 'paused', 'waiting', 'stopping'].includes(j.state);

window.aiTagsPanel = async (box) => {
  clearTimeout(AIT.timer);
  const st = await guard(() => api('/api/ai/settings'));
  if (!st) { put(box, h('p', {}, 'Couldn\'t read the AI tags settings.')); return; }
  const redraw = () => window.aiTagsPanel(box);
  const job = st.job;
  const live = aiLive(job);
  const pick = async (way) => {
    if (way === st.provider) return;
    await guard(() => apiRaw('/api/ai/settings', { provider: way }));
    redraw();  // also when it wasn't saved: the page shows the way that's really on
  };
  const choices = h('div', { class: 'ait-ways', role: 'radiogroup', 'aria-label': 'How to make AI tags' },
    AI_WAYS.filter(([key]) => st.providers.includes(key)).map(([key, title, sub, tip]) => h('label', { class: 'ait-way', 'data-way': key },
      h('input', { type: 'radio', name: 'ait-way', value: key, checked: st.provider === key, disabled: live, onchange: () => pick(key) }),
      h('span', { class: 'ait-way-text' },
        h('b', {}, title, ' ', infoTip(tip)),
        h('span', { class: 'small muted' }, sub)))));
  const others = h('details', { class: 'ait-advanced ait-others', open: st.provider !== st.providers[0] },
    h('summary', {}, 'Other ways: your own AI agent or API key'), choices);

  const count = h('p', {});
  const sayCount = () => { const now = S.lib.stats; count.textContent = now.events_untagged ? `${n0(now.events_untagged)} of ${n0(now.events)} events still need tags.` : 'Every event has tags.'; };
  sayCount();
  put(box, count,
    h('p', { class: 'muted small' }, 'AI suggests tags such as "beach" or "birthday", so you can search for them. ', infoTip('When the AI isn\'t sure, it asks you first, under AI suggestions. Tags you set yourself are never changed.')),
    st.provider === 'files' ? others : null,
    h('div', { class: 'ait-detail' }, st.provider === 'files' ? agentPart(st, box, sayCount) : runPart(st, redraw)),
    job ? h('div', { class: 'ait-job' }, jobRow(job, redraw)) : null,
    job && !live && st.provider !== 'files' && S.lib.stats.review ? h('div', { class: 'row' }, h('button', { onclick: () => openTab('review') }, `Check ${plural(S.lib.stats.review, 'suggestion')}`)) : null,
    h('p', { class: 'small muted ait-privacy' }, icon('lock'), ' ',
      st.provider === 'files'
        ? 'Your agent sends small previews to the company that makes it, with folder names, dates, places, tags, stories, and the names and birth dates of your people. Hidden and archived photos are never on its list.'
        : 'Small previews leave this computer, with folder names, dates and tags, and only after you press a button here. Full-size photos, videos, hidden photos and archived photos never do.'),
    st.provider === 'files' ? null : others);

  if (live) AIT.timer = setTimeout(async () => {
    if (!box.isConnected) return;
    const next = await apiRaw('/api/ai/settings').catch(() => null);
    if (next && !aiLive(next.job)) { S.tagsCache = null; await refreshLib(); }
    if (box.isConnected) redraw();
  }, 2000);
};

// AI tags come with a product key: said before anybody presses a button that needs one
function keyNote(st) {
  if (st.unlocked && (st.provider !== 'cloud' || st.has_product_key)) return null;
  return h('p', { class: 'small ait-note' }, st.unlocked ? 'Hand-Down Drive cloud comes with a product key. ' : 'AI tags need a product key. ',
    h('button', { class: 'link', onclick: () => { S.tool = 'licence'; renderView(); } }, 'Add your key'),
    st.buy_url ? [' · ', h('a', { href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key')] : null,
    st.unlocked ? '. Or use another way below.' : null);
}

// The cloud and an own API key: what is left of the plan, one event to try, then the rest
function runPart(st, redraw) {
  const live = aiLive(st.job);
  const ready = st.unlocked && (st.provider === 'own_key' ? st.has_key : st.has_product_key);
  const left = h('p', { class: 'small ait-left', role: 'status' });
  const work = h('div', { class: 'ait-try-box' });
  const parts = [keyNote(st), st.provider === 'own_key' ? keyPart(st, redraw) : left, work];
  if (!live) setTimeout(async () => {
    const [t, plan] = await Promise.all([guard(() => api(`/api/ai/try?skip=${AIT.seen.join(',')}`)),
      st.provider === 'cloud' && ready ? api('/api/ai/left').catch(() => null) : null]);
    if (!work.isConnected || !t) return;
    if (plan && plan.error) put(left, plan.error);
    else if (plan && !plan.open) put(left, 'Hand-Down Drive cloud is switched off for a moment. Try again later.');
    else if (plan) put(left, h('b', {}, n0(plan.left)), ` of the ${n0(plan.limit)} photos in your plan left. `, infoTip('A photo counts once each time the AI looks at it. Everybody on a family plan shares them. Trying an event uses only the photos you see.'));
    put(work, t.answer ? tryAnswer(st, t, plan, redraw) : tryPick(st, t, plan, ready, redraw));
  }, 0);  // once it is on the page
  return parts;
}

const tryTitle = (e) => (e.folder || '').split('/').pop() || 'Photos';
const tryTile = (e, p, under) => h('div', { class: 'ait-tile' },
  h('button', { class: 'ait-pic', title: 'Open this photo', onclick: () => openViewerList(e.photos, e.photos.indexOf(p)) },
    h('img', { src: thumbSrc(p.id, p.thumb), alt: p.filename, loading: 'lazy' })), under);
// after what tagging them would use: does the plan have that many?
function planLine(photos, plan) {
  if (!plan || plan.left == null) return '';
  return plan.left >= photos ? ' Your plan has enough left for all of them.'
    : ` Your plan has ${n0(plan.left)} left, so in big events the AI looks at 12 photos and tags the whole event from those.`;
}

// one event to try: its photos first, so it's clear what the AI gets to see
function tryPick(st, t, plan, ready, redraw) {
  const e = t.event;
  if (!e) return t.checked && t.events ? restRow(st, t, plan, ready, redraw) : null;
  const says = h('span', { class: 'small', role: 'status' });
  const go = h('button', { class: t.checked ? '' : 'primary', disabled: !ready || !!(plan && plan.left != null && plan.left < 1) }, 'Try this event');
  const next = h('button', { onclick: () => { AIT.seen.push(e.event_id); redraw(); } }, 'Show me another');
  go.onclick = () => withYes(st, async () => {
    next.disabled = true;
    put(says, 'The AI is looking at the photos. This can take a minute.');
    const r = await busy(go, 'Looking…', () => guard(() => apiRaw('/api/ai/try', { event_id: e.event_id })));
    next.disabled = false;
    if (r) redraw(); else put(says);
  });
  const card = h('section', { class: 'ait-try' },
    h('h3', {}, t.checked ? 'Try another event' : 'Try one event first'),
    h('p', { class: 'small muted' }, t.checked ? 'See what the AI says before anything is saved.' : 'See what the AI says about it. Nothing is saved until you say so.'),
    h('p', {}, h('b', {}, tryTitle(e)), h('span', { class: 'muted' }, ` · ${fmtDate(e.start)} · ${plural(e.photo_count, 'photo')}`)),
    h('div', { class: 'ait-tiles' }, e.photos.map((p) => tryTile(e, p))),
    h('div', { class: 'row' }, go, t.more ? next : null, says),
    h('p', { class: 'small muted' }, st.provider === 'cloud' ? `This uses ${plural(e.photos.length, 'photo')} of your plan.` : 'Your Anthropic account pays for it, usually less than a cent a photo.'));
  return t.checked ? [restRow(st, t, plan, ready, redraw), h('details', { class: 'ait-advanced' }, h('summary', {}, 'Try another event first'), card)] : card;
}

function restRow(st, t, plan, ready, redraw) {
  const go = h('button', { class: 'primary', disabled: !ready || !!(plan && plan.left != null && plan.left < 1) }, st.job && st.job.state === 'stopped' ? 'Carry on tagging' : 'Tag the rest');
  go.onclick = () => withYes(st, async () => { if (await busy(go, 'Starting…', () => guard(() => apiRaw('/api/ai/run', {})))) redraw(); });
  return h('div', { class: 'ait-rest' }, h('p', {}, `${plural(t.photos, 'photo')} in ${plural(t.events, 'event')} to go.${planLine(t.photos, plan)}`), h('div', { class: 'row' }, go));
}

// what the AI said, before anything is saved. A tag it isn't sure about has a question mark: those are asked about first
function tryAnswer(st, t, plan, redraw) {
  const a = t.answer;
  const chip = (x) => h('span', { class: 'ait-tag' + (x.sure ? '' : ' unsure') }, x.name, x.sure ? '' : ' ?');
  const row = (label, what) => (what && what.length ? h('div', { class: 'ait-said' }, h('span', { class: 'small muted' }, label), h('span', {}, what)) : null);
  const others = t.events - 1;  // the one that was tried still counts as waiting
  const photos = Math.max(0, t.photos - a.photo_count);
  const done = (body, label) => async (ev) => {
    const r = await busy(ev.currentTarget, label, () => guard(() => apiRaw('/api/ai/try/done', body)));
    if (!r) { redraw(); return; }
    if (!body.keep) AIT.seen.push(a.event_id);
    else { S.tagsCache = null; await refreshLib(); }
    redraw();
  };
  return h('section', { class: 'ait-try' },
    h('h3', {}, 'Here\'s what the AI said'),
    h('p', { class: 'small muted' }, `About "${tryTitle(a)}". Nothing is saved yet. `, 'A question mark means it isn\'t sure, and asks you first.'),
    row('Event', a.name ? [chip(a.name)] : null),
    row('Place', a.place ? [chip(a.place)] : null),
    row('On every photo', a.about.map(chip)),
    a.evidence ? row('Why', [a.evidence]) : null,
    !a.name && !a.place && !a.about.length && !a.photos.some((p) => p.tags.length) ? h('p', {}, 'It had nothing to say about this one. Try another event.') : null,
    h('div', { class: 'ait-tiles said' }, a.photos.map((p) => tryTile(a, p, h('div', { class: 'ait-tags' }, p.tags.map(chip))))),
    others > 0 ? h('p', {}, `${plural(photos, 'photo')} in ${plural(others, 'other event')} to go.${planLine(photos, plan)}`) : null,
    h('div', { class: 'row' },
      others > 0 ? h('button', { class: 'primary', onclick: done({ keep: true, rest: true }, 'Starting…') }, 'Keep these and tag the rest') : null,
      h('button', { class: others > 0 ? '' : 'primary', onclick: done({ keep: true }, 'Saving…') }, others > 0 ? 'Keep only these' : 'Keep these'),
      h('button', { onclick: done({ keep: false }, '…') }, 'Throw away')));
}

function keyPart(st, redraw) {
  const field = h('input', { type: 'password', class: 'ait-key', placeholder: st.has_key ? `Saved: ${st.key_hint}` : 'sk-ant-…',
    autocomplete: 'off', spellcheck: 'false', 'aria-label': 'Anthropic API key' });
  const model = h('input', { type: 'text', class: 'ait-model', value: st.model, placeholder: st.default_model, spellcheck: 'false', 'aria-label': 'Model' });
  const save = async (body) => { if (await guard(() => apiRaw('/api/ai/settings', body))) { toast('Saved on this computer.'); redraw(); } };
  const saveKeyBtn = h('button', { onclick: () => field.value.trim() && save({ api_key: field.value }) }, 'Save key');
  const saveModel = h('button', { onclick: () => save({ model: model.value.trim() }) }, 'Save');
  enterPresses(saveKeyBtn, field); enterPresses(saveModel, model);
  return h('div', { class: 'ait-own' },
    h('label', { class: 'small' }, st.has_key ? `API key saved (${st.key_hint}). Paste a new one to replace it.` : 'Your Anthropic API key',
      ' ', infoTip('Make one at console.anthropic.com under API keys. It is saved in this computer\'s settings only, so copies of the drive you hand down never carry it.')),
    h('div', { class: 'row' }, field, saveKeyBtn,
      st.has_key ? h('button', { class: 'link', onclick: () => confirm('Remove the API key from this computer?') && save({ remove_key: true }) }, 'Remove') : null),
    h('details', { class: 'ait-advanced' }, h('summary', { class: 'small' }, 'Model'),
      h('p', { class: 'small muted' }, `Leave this as ${st.default_model} unless you know you want another.`),
      h('div', { class: 'row' }, model, saveModel)));
}

// Three steps: copy the prompt, paste it into the agent, watch the tags come in. The page looks for new files by itself.
function agentPart(st, box, sayCount) {
  const says = h('div', { class: 'small', role: 'status' });
  const text = h('textarea', { class: 'ait-prompt', readonly: true, rows: 12, 'aria-label': 'The prompt' });
  const copyBtn = h('button', { class: 'primary', disabled: true }, 'Copy the prompt');
  const see = h('details', { class: 'ait-advanced' }, h('summary', { class: 'small' }, 'See the prompt'), text);
  const copyStep = h('li', {}, h('b', {}, 'Get the words for your agent'),
    h('p', { class: 'small muted' }, 'The prompt says where your photos are and how to tag them.'),
    h('div', { class: 'row' }, copyBtn, says), see);
  const pasteStep = h('li', {}, h('b', {}, 'Paste it into your AI agent'),
    h('p', { class: 'small muted' }, 'Use an agent on this computer that can open files, such as Claude Code or Codex. A chat in a web browser can\'t open your drive.'));
  const come = h('div', {});
  const comeStep = h('li', {}, h('b', {}, 'Your tags show up here'), come);
  const steps = h('ol', { class: 'ait-steps' }, copyStep, pasteStep, comeStep);
  const out = h('div', {}, keyNote(st), steps);
  let a = null, copying = false;

  const copyText = async (words) => {
    try { await navigator.clipboard.writeText(words); return true; } catch (e) { return false; }
  };
  const draw = () => {
    if (text.value !== a.prompt) text.value = a.prompt;
    const all = !a.left && !a.bad_files;
    copyBtn.disabled = !st.unlocked || copying || !a.left;
    copyBtn.classList.toggle('primary', !a.asked_at);
    if (!copying) put(copyBtn, a.asked_at ? 'Copy the prompt again' : 'Copy the prompt');
    [[copyStep, !a.asked_at && a.left], [pasteStep, a.asked_at && !a.done && a.left], [comeStep, a.asked_at ? a.done || all : all]]
      .forEach(([el, on]) => el.classList.toggle('now', !!on));
    const check = a.review ? h('div', { class: 'row' }, h('button', { class: all ? 'primary' : '', onclick: () => openTab('review') }, `Check ${plural(a.review, 'suggestion')}`)) : null;
    put(come,
      a.total && a.asked_at ? h('div', { class: 'bar' }, h('i', { style: { width: `${Math.round((a.done / a.total) * 100)}%` } })) : null,
      h('p', { class: 'small' + (a.asked_at ? '' : ' muted') },
        !a.left ? (a.bad_files ? null : a.asked_at && a.total ? `All ${plural(a.total, 'event')} done.` : 'Every event is done. After you add photos, come back for a new prompt.')
          : !a.asked_at ? 'They come in by themselves while Hand-Down Drive is open.'
            : a.done ? `${n0(a.done)} of ${plural(a.total, 'event')} done.` : `Waiting for your agent. It has ${plural(a.total, 'event')} to do.`),
      a.asked_at && a.done && a.left ? h('p', { class: 'small muted' }, 'If your agent stopped, copy the prompt again. It goes on from here.') : null,
      a.bad_files ? h('div', { class: 'ait-note small' }, `The app can't read ${plural(a.bad_files, 'file')} from your agent. Your photos are fine. `,
        h('button', { class: 'link', onclick: async (e) => { const b = e.currentTarget; if (await copyText(a.fix)) b.textContent = 'Copied. Paste it into your agent'; else toast('Couldn\'t copy. Try again.'); } }, 'Copy a message that asks it to fix them')) : null,
      check);
  };
  const look = async () => {
    clearTimeout(AIT.timer);
    let next = await apiRaw('/api/ai/agent').catch(() => null);
    if (next && next.new_files && st.unlocked) {
      await apiRaw('/api/ai/import', {}).catch(() => null);
      S.tagsCache = null;
      await refreshLib();
      sayCount();
      next = await apiRaw('/api/ai/agent').catch(() => null) || next;
    }
    if (next) {
      if (a && next.done > a.done) put(says);  // it was pasted
      a = next;
      draw();
    }
    if (!out.isConnected) return;
    if (!a) put(says, 'This page couldn\'t load the prompt. It tries again by itself.');
    AIT.timer = setTimeout(look, 10000);
  };
  copyBtn.onclick = async () => {
    copying = true;
    copyBtn.disabled = true;
    // copied first, while the click still counts for the clipboard; a list of a very big library takes a moment
    const copied = await copyText(a.prompt);
    put(says, 'Getting the to-do list ready…');
    const r = await guard(() => apiRaw('/api/ai/worklist', {}));
    copying = false;
    if (!r) { put(says, 'The to-do list couldn\'t be saved. Try again.'); draw(); return; }
    if (copied) put(says, icon('check'), ' Copied. Now paste it into your agent.');
    else {  // the clipboard is refused: ready for Ctrl+C
      see.open = true;
      text.focus();
      text.select();
      put(says, 'Press Ctrl+C to copy the prompt, then paste it into your agent.');
    }
    await look();
  };
  setTimeout(look, 0);  // once it is on the page
  return out;
}

// Before anything leaves this computer the first time: what does, and where it goes
async function withYes(st, go) {
  if (st.consent[st.provider]) return go();
  const pv = await guard(() => api('/api/ai/preview'));
  if (!pv) return;
  const cloud = st.provider === 'cloud';
  modal('Before you start', h('div', { class: 'ait-consent' },
    h('p', {}, cloud ? 'To tag your photos, this computer sends these to Hand-Down Drive. We ask Claude, an AI made by Anthropic, and send back its answer. We keep nothing, and Anthropic normally deletes it within 30 days.'
      : 'To tag your photos, this computer sends these to Anthropic, using your API key:'),
    cloud ? h('p', {}, 'It sends:') : null,
    h('ul', {}, pv.sends.map((x) => h('li', {}, x))),
    h('p', {}, 'It never sends:'),
    h('ul', {}, pv.never.map((x) => h('li', {}, x))),
    h('p', { class: 'small muted' }, 'It starts with one event. You\'re only asked this once on this computer.')),
  (close) => [
    h('button', { onclick: close }, 'Not now'),
    h('button', { class: 'primary', onclick: async () => {
      if (!(await guard(() => apiRaw('/api/ai/settings', { agree: st.provider })))) return;
      close();
      st.consent[st.provider] = true;
      go();
    } }, 'Agree and start'),
  ], 'ait-consent-dialog click-only');
}
