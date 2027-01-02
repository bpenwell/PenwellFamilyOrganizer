'use strict';
/* Signing in (account.py): the first page of the app, once on each computer. Type an email, open the link we send, and the app goes on by itself. */

// The same words as ACCOUNT_CONSENT on the website (waitlist.py): change both together.
const TIPS_WORDS = 'Also email me tips and news about the app. Every email has a link to stop them.';

// Before anything else is shown. True: this page is up, and boot() runs again once they're signed in.
window.signInFirst = async () => {
  const st = await apiRaw('/api/account').catch(() => null);
  if (!st || !st.need) return false;
  signInPage(st);
  return true;
};

function signInPage(st) {
  const box = h('div', { class: 'sign-in-box' });
  const off = h('div', { class: 'sign-in-offline', hidden: true });
  let timer = null, tips = true, typed = '';
  const gone = () => !box.isConnected;
  const goOn = () => { clearTimeout(timer); boot().catch((e) => toast(e.message, e)); };
  const offline = (late) => {
    off.hidden = false;
    put(off, h('p', {}, h('b', {}, late ? 'Still no email?' : 'We can\'t reach our website.'), late ? ' You can open your photos now and sign in next time.' : ' Check your internet connection. You can also open your photos now and sign in next time.'),
      h('button', { class: 'sign-in-later', onclick: (e) => busy(e.currentTarget, 'Opening…', async () => {
        try { await apiRaw('/api/account/later', {}); goOn(); } catch (err) { off.hidden = true; toast(err.message); }
      }) }, 'Open my photos'));
  };
  const reach = async () => { const r = await apiRaw('/api/account/reach').catch(() => null); if (!gone()) { if (r && (!r.open || r.late)) offline(r.open); else off.hidden = true; } };

  const form = (msg) => {
    clearTimeout(timer);
    const email = h('input', { type: 'email', id: 'sign-in-email', autocomplete: 'email', placeholder: 'name@example.com', maxlength: 254, value: typed });
    const news = h('input', { type: 'checkbox', checked: tips, onchange: () => { tips = news.checked; } });
    const says = h('p', { class: 'bad', role: 'alert', hidden: !msg }, msg || '');
    const go = h('button', { class: 'primary', type: 'submit' }, 'Email me a link');
    const key = keyField();
    put(box, h('h2', {}, 'Sign in with your email'),
      h('p', {}, 'It\'s free, and there\'s no password. We email you a link, and you press one button.'),
      h('form', { novalidate: true, onsubmit: async (e) => {
        e.preventDefault();
        typed = email.value.trim(); says.hidden = true; go.disabled = true;
        try { waiting((await apiRaw('/api/account/ask', { email: typed, tips })).email); }
        catch (err) { put(says, err.message); says.hidden = false; go.disabled = false; email.focus(); reach(); }
      } },
      h('label', { for: 'sign-in-email' }, 'Your email'), email, says,
      h('label', { class: 'sign-in-tips' }, news, h('span', {}, TIPS_WORDS)),
      go),
      h('p', { class: 'muted' }, 'Bought a key? Use the email you paid with, and everything unlocks too.'),
      h('p', { class: 'muted' }, 'We keep your email address. Your photos stay on your drive. ',
        st.privacy_url ? h('a', { href: st.privacy_url, target: '_blank', rel: 'noopener' }, 'What we keep') : null),
      h('details', {}, h('summary', {}, 'Paste the key instead'), key, h('div', { class: 'row' }, saveKeyButton(key, goOn))));
    email.focus();
  };

  const waiting = (email) => {
    typed = email;
    const says = h('p', { class: 'muted', role: 'status' });
    put(box, h('h2', {}, 'Check your email'),
      h('p', {}, 'Open ', h('b', {}, 'Sign in to Hand-Down Drive'), ', sent to ', h('b', {}, email), '. Click the link in it, then press ', h('b', {}, 'Yes, sign me in'), '. Your phone works too.'),
      h('p', {}, 'Leave this open. The app goes on by itself.'),
      h('p', { class: 'muted' }, 'No email after a few minutes? Look in your spam folder.'),
      h('div', { class: 'row' },
        h('button', { onclick: (e) => busy(e.currentTarget, 'Sending…', async () => {
          try { await apiRaw('/api/account/ask', { email, tips }); put(says, 'We sent a new one. Use the newest email.'); } catch (err) { put(says, err.message); reach(); }
        }) }, 'Send it again'),
        h('button', { onclick: async () => { clearTimeout(timer); await apiRaw('/api/account/cancel', {}).catch(() => {}); form(); } }, 'Use a different email')), says);
    let looks = 0;
    const look = async () => {
      if (gone()) return;
      if (++looks % 20 === 0) reach();  // about once a minute
      const r = await apiRaw('/api/account/ask').catch(() => null);
      if (gone() || !box.contains(says)) return;
      if (r && r.state === 'yes') { signedIn(r); return; }
      if (r && r.state === 'no') { form('Somebody pressed "It wasn\'t me", so nobody was signed in.'); return; }
      if (r && r.state !== 'waiting') { form('That link ran out. Press the button for a new one.'); return; }
      timer = setTimeout(look, 3000);
    };
    clearTimeout(timer);
    timer = setTimeout(look, 3000);
  };

  const signedIn = (r) => {
    window.justSignedIn = true;  // they said whether they have a key by typing their email: not asked again right after
    if (r.key) licenceStatus();
    toast(r.key === 'saved' ? 'You\'re signed in, and everything is unlocked.'
      : r.key === 'full' ? 'You\'re signed in. Your key is on another computer: press Unlock everything to move it here.' : 'You\'re signed in.');
    goOn();
  };

  put(app(), h('div', { class: 'picker sign-in' }, brand(), box, off,
    typeof window.helpDialog === 'function' ? h('p', { class: 'picker-help' }, h('button', { class: 'link', onclick: () => window.helpDialog() }, 'Need help?'),
      S.inBrowser ? [' ', h('button', { class: 'link', onclick: quitApp }, 'Close the app')] : null) : null));
  if (st.waiting) waiting(st.waiting); else form();
  reach();
}

// On Manage › Product key: who is signed in on this computer
window.accountLine = () => {
  const line = h('p', { class: 'muted small account-line', hidden: true });
  apiRaw('/api/account').then((a) => {
    if (!a.email) return;
    line.hidden = false;
    put(line, `Signed in as ${a.email}. `, h('button', { class: 'link', onclick: () => modal('Sign out?',
      h('p', {}, 'The app asks for an email the next time it opens on this computer. Your photos, names and key stay.'),
      (close) => [h('button', { onclick: close }, 'Stay signed in'),
        h('button', { class: 'primary', onclick: async () => { if (await guard(() => apiRaw('/api/account/out', {}))) { close(); line.hidden = true; toast('Signed out.'); } } }, 'Sign out')], 'click-only') }, 'Sign out'));
  }).catch(() => {});
  return line;
};
