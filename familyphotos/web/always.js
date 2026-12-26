'use strict';
/* Import › "Always receive from my phone" (always.py): a switch at the foot of the import page, there at every step of an import,
   so turning it off is where the bottom bar's "Open import" leads. */

window.phAlways = function phAlways(onTurned) {
  const tick = h('input', { type: 'checkbox', class: 'ph-always-tick' });
  const say = h('div', { class: 'small muted ph-always-say', role: 'status' });
  const el = h('section', { class: 'ph-card ph-always', hidden: true },
    h('div', { class: 'ph-always-head' }, h('label', {}, tick, ' ', h('b', {}, 'Always receive from my phone')),
      infoTip('Your phone needs the Immich app, signed in here once. This computer has to be on, on the same Wi-Fi, with your photo drive plugged in. An iPhone sends little by itself, so open Immich now and then.')), say);
  const draw = (st) => {
    el.hidden = false;
    if (!tick.disabled) tick.checked = st.on;
    el.classList.toggle('on', st.on);
    say.textContent = !st.on ? 'Photos you back up with Immich come in whenever Hand-Down Drive is open. You don\'t need this page for it.'
      : st.listening ? 'On. Photos from Immich come in whenever Hand-Down Drive is open. Untick this to stop.'
        : `On, but not ready yet. ${st.trouble || 'Getting ready…'}`;
  };
  tick.onchange = async () => {
    const on = tick.checked;
    tick.disabled = true;
    const st = await guard(() => api(on ? '/api/phones/always' : '/api/phones/always/off', {}));
    tick.disabled = false;
    if (!st) { tick.checked = !on; return; }
    draw(st);
    if (on && onTurned) onTurned();
  };
  let there = false;
  const look = async () => {
    if (there && !el.isConnected) return;
    there = there || el.isConnected;
    const st = document.hidden ? null : await api('/api/phones/always').catch(() => null);
    if (st && !tick.disabled) draw(st);
    setTimeout(look, 3000);
  };
  look();
  return el;
};
