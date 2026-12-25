'use strict';
/* speech.js: offers speech to text once, on the Videos tab (never on the home page: the family asked for this), when the drive has hours of home videos
   (speechoffer.py). Without a key it only says what a key adds. "Not now" is remembered on this computer for each library,
   and an answer given without a key doesn't count once there is one. Uses app.js's helpers. */
(function () {
  const ASK_AGAIN = 4000;  // while the app is still reading how long the videos are
  const key = () => `speechOffer.${S.lib.id}`;
  const answered = (o) => { const was = PREF.get(key(), null); return was === 'key' || (was === 'free' && !o.unlocked); };

  // "3 hours": whole hours are enough for a guess
  window.speechHours = (n) => plural(Math.max(1, Math.round(n)), 'hour');
  function takes(o) {
    const from = Math.max(1, Math.round(o.takes_from)), to = Math.max(1, Math.round(o.takes_to));
    return from === to ? `about ${plural(to, 'hour')}` : `about ${from.toLocaleString()} to ${plural(to, 'hour')}`;
  }

  function card(o, box) {
    const answer = (then) => () => { PREF.set(key(), o.unlocked ? 'key' : 'free'); put(box); if (then) then(); };
    const have = `You have ${plural(o.videos, 'long video')}, about ${window.speechHours(o.hours)}${o.videos > 1 ? ' in all' : ''}. `;
    return h('section', { class: 'speech-offer', 'aria-label': 'Search what people say in your home videos' },
      h('h2', {}, 'Search what people say in your home videos'),
      h('p', {}, have, o.unlocked ? 'Hand-Down Drive can write down what is said, so a search for "blow out the candles" finds the moment.'
        : 'With a key, Hand-Down Drive writes down what is said, so a search for "blow out the candles" finds the moment.'),
      h('p', { class: 'muted small' }, 'It understands English. It all happens on this computer, and nothing is uploaded.',
        o.unlocked ? ` It takes ${takes(o)}, and you can pause it.` : null,
        o.unlocked && o.download_mb ? ` The first time, it downloads a tool (${o.download_mb} MB).` : null,
        o.unlocked ? infoTip('The time is a guess from this computer\'s speed. You see a better one once it has started. The videos never change, and what is finished is kept when you close the app.') : null),
      h('div', { class: 'row' },
        o.unlocked ? h('button', { class: 'primary speech-go', onclick: answer(openToolStep('transcribe')) }, 'Open Speech to text')
          : h('button', { class: 'primary speech-key', onclick: answer(openUnlock) }, 'See what a key adds'),
        h('button', { class: 'speech-later', onclick: answer() }, 'Not now')));
  }

  window.speechOffer = function () {
    const box = h('div', { class: 'speech-offer-box' });
    const lib = S.lib.id;
    if (PREF.get(key(), null) === 'key') return box;
    const ask = async () => {
      const r = await apiRaw('/api/transcribe/offer').catch(() => null);
      if (!r || !box.isConnected || !S.lib || S.lib.id !== lib) return;
      if (r.measuring) { setTimeout(() => { if (box.isConnected) ask(); }, ASK_AGAIN); return; }
      // somebody who was handed a copy looks at it for free: this isn't for them
      if (r.offer && !answered(r.offer) && (r.offer.unlocked || !S.lib.handed_down)) put(box, card(r.offer, box));
    };
    setTimeout(ask, 0);  // the page around it is put in place first
    return box;
  };
})();
