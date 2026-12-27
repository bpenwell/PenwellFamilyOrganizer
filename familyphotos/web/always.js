'use strict';
/* "Import new photos automatically" (always.py): a tick in Whole albums on the import page, and with the phones during an import,
   so turning it off is where the bottom bar's "Open import" leads. */

let alwaysTurned = null;  // the answer to the tick, for the switch on the page that is drawn again right after
window.phAlways = function phAlways(onTurned) {
  const tick = h('input', { type: 'checkbox', class: 'ph-always-tick' });
  const say = h('div', { class: 'small ph-always-say', role: 'status' });  // only while it's on and something is in the way
  const el = h('div', { class: 'ph-always', hidden: true },
    h('div', { class: 'ph-always-head' }, h('label', {}, tick, ' Import new photos automatically'),
      infoTip('Works while Hand-Down Drive is open and your phone is on the same Wi-Fi. On an iPhone, open Immich now and then.')), say);
  const draw = (st) => {
    el.hidden = false;
    if (!tick.disabled) tick.checked = st.on;
    el.classList.toggle('on', st.on);
    say.textContent = st.on && !st.listening ? st.trouble || 'Getting ready…' : '';
  };
  let turns = 0;  // an answer asked for before the tick no longer counts
  tick.onchange = async () => {
    const on = tick.checked;
    turns += 1;
    tick.disabled = true;
    const st = await guard(() => api(on ? '/api/phones/always' : '/api/phones/always/off', {}));
    tick.disabled = false;
    if (!st) { tick.checked = !on; return; }
    draw(st);
    if (on && onTurned) { alwaysTurned = st; onTurned(); }
  };
  let there = false;
  const look = async () => {
    if (there && !el.isConnected) return;
    there = there || el.isConnected;
    const asked = turns;
    const st = document.hidden ? null : await api('/api/phones/always').catch(() => null);
    if (st && !tick.disabled && asked === turns) draw(st);
    setTimeout(look, 3000);
  };
  if (alwaysTurned) draw(alwaysTurned);
  alwaysTurned = null;
  look();
  return el;
};
