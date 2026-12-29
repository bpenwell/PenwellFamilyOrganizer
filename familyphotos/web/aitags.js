'use strict';
/* Manage › AI tags (ai_tags.py): suggest places, events and things for each event, one of three ways.
   Hand-Down Drive cloud (with a product key), your own API key, or your own AI agent, which gets one prompt to copy
   (agent_prompt.py). The first two run as the "AI tags" job: Start, Pause, Stop, time left. */

const AIT = { timer: null };

const AI_WAYS = [
  ['cloud', 'Hand-Down Drive cloud', 'Recommended · included with a product key',
    'Nothing to set up. The AI looks at small previews of your photos, and they aren\'t kept afterwards.'],
  ['own_key', 'Your own API key', 'Use your own Anthropic account',
    'Use your own account with Anthropic, the company that makes the AI. The previews go to them, and your account pays.'],
  ['files', 'Your own AI agent', 'Copy one prompt, and your agent does the work',
    'An AI agent is a program on your computer that can open files and work through them, such as Claude Code or Codex. It uses the plan you have with that company.'],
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

  const count = h('p', {});
  const sayCount = () => { const now = S.lib.stats; count.textContent = now.events_untagged ? `${n0(now.events_untagged)} of ${n0(now.events)} events still need tags.` : 'Every event has tags.'; };
  sayCount();
  put(box, count,
    h('p', { class: 'muted small' }, 'AI suggests tags such as "beach" or "birthday", so you can search for them. ', infoTip('When the AI isn\'t sure, it asks you first, under AI suggestions. Tags you set yourself are never changed.')),
    choices,
    h('div', { class: 'ait-detail' }, st.provider === 'files' ? agentPart(st, box, sayCount) : runPart(st, redraw)),
    job ? h('div', { class: 'ait-job' }, jobRow(job, redraw)) : null,
    h('p', { class: 'small muted ait-privacy' }, icon('lock'), ' ',
      st.provider === 'files'
        ? 'Your agent sends small previews to the company that makes it, with folder names, dates, places, tags, stories, and the names and birth dates of your people. Hidden and archived photos are never on its list.'
        : 'Small previews leave this computer, with folder names, dates and tags, and only after you press Start. Full-size photos, videos, hidden photos and archived photos never do.'));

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
    st.unlocked ? '. Or select another way above.' : null);
}

function runPart(st, redraw) {
  const job = st.job;
  const live = aiLive(job);
  const parts = [];
  const note = keyNote(st);
  if (note) parts.push(note);
  if (st.provider === 'own_key') parts.push(keyPart(st, redraw));
  const ready = st.unlocked && (st.provider === 'own_key' ? st.has_key : st.has_product_key);
  parts.push(h('div', { class: 'row' },
    live ? null : h('button', { class: 'primary', disabled: !ready, onclick: (e) => startAiTags(e.currentTarget, st, redraw) },
      job && job.state === 'stopped' ? 'Carry on tagging' : 'Start tagging')));
  return parts;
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

async function startAiTags(btn, st, redraw) {
  const go = async () => {
    const r = await busy(btn, 'Starting…', () => guard(() => apiRaw('/api/ai/run', {})));
    if (r) redraw();
  };
  if (st.consent[st.provider]) return go();
  const pv = await guard(() => api('/api/ai/preview'));
  if (!pv) return;
  if (!pv.events) { toast('Every event already has tags.'); return; }
  const who = st.provider === 'cloud' ? 'Hand-Down Drive cloud (which uses Anthropic\'s AI)' : 'Anthropic, using your API key';
  modal('Before you start', h('div', { class: 'ait-consent' },
    h('p', {}, `To tag ${plural(pv.events, 'event')} (${plural(pv.photos, 'photo')}), this computer sends these to ${who}, one event at a time:`),
    h('ul', {}, pv.sends.map((x) => h('li', {}, x))),
    h('p', {}, 'It never sends:'),
    h('ul', {}, pv.never.map((x) => h('li', {}, x))),
    h('p', { class: 'small muted' }, 'You can pause or stop at any time; what\'s finished is kept. You\'re only asked this once on this computer.')),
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
