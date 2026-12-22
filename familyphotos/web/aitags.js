'use strict';
/* Manage › AI tags (ai_tags.py): suggest places, occasions and things for each event, one of three ways.
   Hand-Down Drive cloud (with a product key), your own API key, or your own AI agent on a schedule (the file
   exchange in docs/claude-tags-format.md). The first two run as the "AI tags" job: Start, Pause, Stop, time left. */

const AIT = { timer: null };

const AI_WAYS = [
  ['cloud', 'Hand-Down Drive cloud', 'Recommended · included with a product key',
    'It looks at small previews of each event and suggests places, occasions and things. Nothing to set up. Hand-Down Drive doesn\'t keep your previews after the tags are made.'],
  ['own_key', 'Your own API key', 'Use your own Anthropic account',
    'Paste an API key from your own Anthropic account. This computer sends the previews straight to Anthropic, and your account pays for what it uses. The key stays on this computer, never on the drive.'],
  ['files', 'Your own AI agent', 'Scheduled runs, for the technically minded',
    'For an AI agent you run on a schedule. It reads a to-do list on the drive and writes its suggestions back as files, which Hand-Down Drive picks up by itself every few minutes.'],
];

const aiLive = (j) => j && ['working', 'paused', 'waiting', 'stopping'].includes(j.state);

window.aiTagsPanel = async (box) => {
  clearTimeout(AIT.timer);
  const st = await guard(() => api('/api/ai/settings'));
  if (!st) { put(box, h('p', {}, 'Couldn\'t read the AI tags settings.')); return; }
  const redraw = () => window.aiTagsPanel(box);
  const s = S.lib.stats;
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

  put(box,
    h('p', {}, s.events_untagged
      ? `${n0(s.events_untagged)} of ${n0(s.events)} events still need tags.`
      : 'Every event has tags.'),
    h('p', { class: 'muted small' }, 'AI tags suggest a name and a place for each event, and occasions, activities and things for each photo, so you can find them by searching. Anything it isn\'t sure about waits for you under Check AI suggestions. Tags you set yourself are never changed.'),
    choices,
    h('div', { class: 'ait-detail' }, st.provider === 'files' ? filesPart() : runPart(st, redraw)),
    job ? h('div', { class: 'ait-job' }, jobRow(job, redraw)) : null,
    h('p', { class: 'small muted ait-privacy' }, '🔒 ',
      st.provider === 'files'
        ? 'Your agent reads the to-do list and small previews on the drive. Hidden and archived photos are never on the list.'
        : 'Only small previews and folder, date and tag details leave this computer, and only after you press Start. Full-size photos, videos, hidden and archived photos never do.'));

  if (live) AIT.timer = setTimeout(async () => {
    if (!box.isConnected) return;
    const next = await apiRaw('/api/ai/settings').catch(() => null);
    if (next && !aiLive(next.job)) { S.tagsCache = null; await refreshLib(); }
    if (box.isConnected) redraw();
  }, 2000);
};

function runPart(st, redraw) {
  const job = st.job;
  const live = aiLive(job);
  const parts = [];
  if (!st.unlocked || (st.provider === 'cloud' && !st.has_product_key)) {
    parts.push(h('p', { class: 'small ait-note' }, st.unlocked ? 'Hand-Down Drive cloud comes with a product key. ' : 'AI tags need a product key. ',
      h('button', { class: 'link', onclick: () => { S.tool = 'licence'; renderView(); } }, 'Add your key'),
      st.buy_url ? [' · ', h('a', { href: st.buy_url, target: '_blank', rel: 'noopener' }, 'Get a key')] : null,
      st.unlocked ? '. Or pick another way above.' : null));
  }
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
  return h('div', { class: 'ait-own' },
    h('label', { class: 'small' }, st.has_key ? `API key saved (${st.key_hint}). Paste a new one to replace it.` : 'Your Anthropic API key',
      ' ', infoTip('Make one at console.anthropic.com under API keys. It is saved in this computer\'s settings only, so copies of the drive you hand down never carry it.')),
    h('div', { class: 'row' }, field,
      h('button', { onclick: () => field.value.trim() && save({ api_key: field.value }) }, 'Save key'),
      st.has_key ? h('button', { class: 'link', onclick: () => confirm('Remove the API key from this computer?') && save({ remove_key: true }) }, 'Remove') : null),
    h('details', { class: 'ait-advanced' }, h('summary', { class: 'small' }, 'Model'),
      h('p', { class: 'small muted' }, `Which Anthropic model looks at the previews. Leave it as ${st.default_model} unless you know you want another.`),
      h('div', { class: 'row' }, model, h('button', { onclick: () => save({ model: model.value.trim() }) }, 'Save'))));
}

function filesPart() {
  const out = h('div', { class: 'small', style: { marginTop: '8px' } });
  return h('div', {},
    h('p', { class: 'muted small' }, 'For your agent: the to-do list of untagged events is in _PhotoLibrary/claude-work and its answers go in _PhotoLibrary/claude-tags, following docs/claude-tags-format.md. Hand-Down Drive picks the results up whenever it\'s open.'),
    h('div', { class: 'row' },
      h('button', { onclick: async () => {
        if (!confirm('Replace the agent\'s to-do list with every event that still needs tags? Finished work is kept.')) return;
        out.textContent = 'Writing…';
        const r = await guard(() => api('/api/ai/worklist', {}));
        out.textContent = r ? `New to-do list: ${n0(r.events)} events (${n0(r.photos)} photos and videos).` : '';
      } }, 'Make a new to-do list'),
      h('button', { class: 'primary', onclick: async (e) => {
        const r = await busy(e.currentTarget, 'Looking…', () => guard(() => api('/api/ai/import', {})));
        if (r) { out.textContent = r.files ? `Brought in ${plural(r.files, 'file')}: ${n0(r.applied)} tags added, ${n0(r.review)} to check, ${n0(r.events)} events named, ${n0(r.dates)} dates estimated.` : 'Nothing new from your agent yet.'; S.tagsCache = null; await refreshLib(); }
      } }, 'Bring in new tags now')), out);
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
  const who = st.provider === 'cloud' ? 'Hand-Down Drive\'s cloud tagging (which uses Anthropic\'s AI)' : 'Anthropic, using your API key';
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
  ], 'ait-consent-dialog');
}
