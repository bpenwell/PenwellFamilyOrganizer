'use strict';
/* People › Share people, and opening a file somebody sent (sharefile.py). The file is locked on this computer and sent by the
   family itself. The website only passes on that something was shared (sharefile.tell), never what. Bringing it in is Names and tags (merge.js). */

(() => {
  const ENDING = '.hdpeople';
  const copyOf = (code) => h('button', { onclick: async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText(code); b.textContent = 'Copied'; } catch (x) { toast('Pick the code with your mouse and press Ctrl+C.'); }
  } }, 'Copy the code');

  // ---------------------------------------------------------------- making one
  window.sharePeople = async function sharePeople() {
    const box = h('div', { class: 'share-people' }, h('p', { class: 'muted' }, 'Getting the list of people…'));
    const go = h('button', { class: 'primary share-make', disabled: true }, 'Make the file');
    const close = modal('Share people', box, (x) => [h('button', { onclick: x }, 'Cancel'), go], 'sticky');
    const r = await guard(() => api('/api/share'));
    if (!r) return close();
    // people who are only on photos in a folder labelled Work, Property ... aren't offered
    const back = r.kept_back ? h('p', { class: 'small muted share-back' }, `${plural(r.kept_back, 'person isn\'t', 'people aren\'t')} listed, because they're only in photos labelled ${r.kept_labels.join(' or ')}. `,
      infoTip('Only photos in Family folders count here. You can change what a folder is for in Your folders.')) : null;
    if (!r.people.length) {
      go.remove();
      return put(box, h('p', {}, 'Nobody has a name you gave yet. Name a few faces first, then share them here.'), back);
    }
    const mine = r.people.filter((p) => !p.from);  // names a relative sent are theirs to share: not ticked by themselves
    const picked = new Set(mine.map((p) => p.name));
    const agreed = h('input', { type: 'checkbox', class: 'share-agreed' });
    const pictures = h('input', { type: 'checkbox', class: 'share-pictures', checked: true });
    const details = h('input', { type: 'checkbox', class: 'share-details' });
    const from = h('input', { type: 'text', class: 'share-from', value: r.from, maxlength: 80 });
    const all = h('button', { class: 'link small', onclick: () => {
      const on = picked.size < r.people.length;
      boxes.forEach((b) => { b.checked = on; if (on) picked.add(b.value); else picked.delete(b.value); });
      says();
    } });
    const boxes = [];
    const says = () => {
      go.disabled = !picked.size || !agreed.checked;
      go.textContent = picked.size ? `Share ${plural(picked.size, 'person', 'people')}` : 'Share people';
      all.textContent = picked.size < r.people.length ? 'Pick everyone' : 'Pick nobody';
    };
    agreed.addEventListener('change', says);
    put(box,
      h('p', {}, 'Send the names you gave to someone in your family. They don\'t need your drive. ', infoTip('The app makes one locked file for you to email. In it are the names, small pictures of their faces, and which photos they are in. None of your photos go along, and nothing is sent to Hand-Down Drive.')),
      h('div', { class: 'row' }, h('b', {}, 'Who do you want to share?'), all),
      h('div', { class: 'share-who' }, r.people.map((p) => {
        const b = h('input', { type: 'checkbox', value: p.name, checked: !p.from, onchange: () => { if (b.checked) picked.add(p.name); else picked.delete(p.name); says(); } });
        boxes.push(b);
        return h('label', {}, b, p.face_id ? h('img', { src: `/face/${p.face_id}`, alt: '', loading: 'lazy' }) : h('span', { class: 'noface', 'aria-hidden': 'true' }, p.name.slice(0, 1).toUpperCase()),
          h('span', {}, p.name, ' ', h('span', { class: 'small muted' }, plural(p.photos, 'photo'), p.from ? h('span', { class: 'share-whose' }, ` · from ${p.from}`) : null)));
      })),
      mine.length < r.people.length ? h('p', { class: 'small muted share-theirs' }, 'Names someone sent you aren\'t ticked. Ask them before you pass those on.') : null,
      back,
      h('label', { class: 'share-line' }, pictures, h('span', {}, 'Include up to 8 small face pictures of each person ', infoTip('With them, their app can also look for these people in photos only they have.'))),
      r.details ? h('label', { class: 'share-line' }, details, h('span', {}, 'Include birthdays, nicknames and how they\'re related ', infoTip('Only for the people you picked, and only what you entered in the app. Notes, addresses, work and school never go along.'))) : null,
      h('label', { class: 'share-line' }, 'Your name, so they know who it\'s from ', from),
      h('label', { class: 'share-line' }, agreed, h('span', {}, 'The people I picked are fine with this. For a child, a parent is.')));
    says();
    go.addEventListener('click', async () => {
      const made = await busy(go, 'Making the file…', () => guard(() => api('/api/share/make', { people: [...picked], pictures: pictures.checked, details: details.checked, from: from.value, agreed: true })));
      if (!made) return;
      close();
      shareMade(made);
    });
  };

  function shareMade(made) {
    const to = h('input', { type: 'email', class: 'share-to', placeholder: 'dad@example.com', 'aria-label': 'Their email address' });
    const mail = h('a', { class: 'as-button share-mail', target: '_blank', rel: 'noopener' }, 'Open an email');
    const told = h('p', { class: 'small share-told', role: 'status', hidden: true });
    let last = '';
    mail.addEventListener('click', async () => {
      const email = to.value.trim();
      if (!email || email === last) return;
      last = email;
      const r = await api('/api/share/tell', { to: email, people: made.people, from: made.from }).catch((e) => ({ why: e.message }));
      put(told, r.told ? withIcon('check', 'Their app will also say that you shared people with them.') : r.why);
      told.hidden = !told.textContent;
      if (!r.told) last = '';  // a corrected address is tried again
    });
    const link = () => {
      const text = `I'm sharing the names of ${plural(made.people, 'person', 'people')} in our photos with you.\n\n1. Save the attached file to your Downloads folder.\n`
        + '2. In Hand-Down Drive, go to Manage, then People, and press "Open shared people".\n3. Type the code I give you separately.\n';
      mail.href = `mailto:${encodeURIComponent(to.value.trim()).replace(/%40/g, '@')}?subject=${encodeURIComponent('Names for our family photos')}&body=${encodeURIComponent(text)}`;
    };
    to.addEventListener('input', link);
    enterPresses(mail, to);  // not Done: the code below is shown only once
    link();
    modal('Send it to your family', h('div', { class: 'share-made' },
      h('ol', {},
        h('li', {}, h('b', {}, 'Email the file. '), `It's called "${made.file}" and is in your Downloads folder. Add it to the email yourself.`,
          h('div', { class: 'row' }, to, mail, h('button', { class: 'share-show', onclick: () => guard(() => api('/api/share/show', { file: made.file })) }, 'Show the file')), told,
          h('p', { class: 'small muted' }, 'If they\'re on your family plan, their app tells them too. ', infoTip('For that, our website gets your email address and theirs, your name and the number of people. It never gets the file, the code, or who is in it. It deletes the note once they answer, or after 30 days.'))),
        h('li', {}, h('b', {}, 'Give them this code another way, '), 'such as by phone or text. The file can\'t be opened without it.',
          h('div', { class: 'recovery-code share-code', tabindex: 0 }, made.code), h('div', { class: 'row' }, copyOf(made.code)))),
      h('p', { class: 'small warn' }, 'You only see the code once. If it gets lost, make a new file.')),
    (close) => [h('button', { class: 'primary', onclick: close }, 'Done')], 'sticky');
  }

  // ---------------------------------------------------------------- opening one
  window.openShared = async function openShared(who) {
    const box = h('div', { class: 'share-open' }, h('p', { class: 'muted' }, 'Looking in your Downloads folder…'));
    const code = h('input', { type: 'text', class: 'share-code-in', placeholder: 'ABCD-EFGH-JKLM', autocomplete: 'off', spellcheck: false });
    const err = h('p', { class: 'bad', role: 'alert', hidden: true });
    let file = null, own = null;
    const go = h('button', { class: 'primary share-go', disabled: true, onclick: async () => {
      err.hidden = true;
      try {
        const body = own ? { data: await base64(own), code: code.value } : { file, code: code.value };
        await busy(go, 'Opening…', () => api('/api/share/open', body));
        close();
        Object.assign(MERGE, { answers: {}, differs: false, go: false });
        S.view = 'manage'; S.tool = 'merge'; renderView();
      } catch (e) { err.textContent = e.message; err.hidden = false; code.select(); }
    } }, 'Open it');
    const says = () => { go.disabled = !(file || own) || code.value.replace(/[^a-z0-9]/gi, '').length < 12; };
    code.addEventListener('input', says);
    const close = modal('Open shared people', box, (x) => [h('button', { onclick: x }, 'Cancel'), go], 'sticky');
    const r = await api('/api/share/found').catch(() => ({ files: [] }));
    file = r.files.length ? r.files[0].file : null;
    const chosen = h('input', { type: 'file', accept: ENDING, class: 'share-file', 'aria-label': 'The file with shared people', onchange: () => {
      own = chosen.files[0] || null;
      box.querySelectorAll('input[name=share-file]').forEach((x) => { x.checked = !own && x.value === file; });
      says();
    } });
    put(box,
      r.files.length ? [h('p', {}, 'Found in your Downloads folder:'),
        r.files.map((f, i) => h('label', { class: 'share-line' }, h('input', { type: 'radio', name: 'share-file', value: f.file, checked: !i, onchange: () => { file = f.file; own = null; chosen.value = ''; says(); } }),
          h('span', {}, f.file, ' ', h('span', { class: 'small muted' }, fmtDate(f.at))))),
        h('details', { class: 'small' }, h('summary', {}, 'It\'s another file'), chosen)]
        : [h('p', {}, who ? `Save the file from ${who}'s email to your Downloads folder, then pick it here.` : 'Pick the file you got by email.', ' Its name ends in ', h('b', {}, ENDING), '.'), chosen],
      h('label', { class: 'share-line' }, 'The code they gave you ', code), err,
      h('p', { class: 'small muted' }, 'You\'ll see who is in it before anything is added.'));
    says();
    code.focus();
  };

  // on the home page: "Mia shared 12 people with you"
  window.sharedNotes = (box) => {
    api('/api/share/waiting').then((r) => {
      if (!box.isConnected) return;
      r.shares.forEach((s) => {
        const gone = () => note.remove();
        const note = h('div', { class: 'home-note share-note' }, h('span', {}, h('b', {}, `${s.from} shared ${plural(s.people, 'person', 'people')} with you`), ' ', h('span', { class: 'small muted' }, s.email)),
          h('span', { class: 'row' }, h('button', { class: 'primary share-accept', onclick: () => acceptShared(s, gone) }, 'Accept'),
            h('button', { class: 'share-decline', onclick: async (e) => { if (await busy(e.currentTarget, 'Saving…', () => guard(() => api('/api/share/answer', { id: s.id, yes: false })))) gone(); } }, 'No thanks')));
        box.prepend(note);
      });
    }).catch(() => {});
  };

  function acceptShared(s, gone) {
    const email = h('input', { type: 'email', class: 'share-email', autocomplete: 'email' });
    const err = h('p', { class: 'bad', role: 'alert', hidden: true });
    const go = h('button', { class: 'primary share-accept-go', onclick: async () => {
      err.hidden = true;
      try { await busy(go, 'Checking…', () => api('/api/share/answer', { id: s.id, yes: true, email: email.value })); } catch (e) { err.textContent = e.message; err.hidden = false; return; }
      close(); gone();
      window.openShared(s.from);
    } }, 'Accept');
    const close = modal(`Accept what ${s.from} shared?`, h('div', { class: 'share-open' },
      h('p', {}, `${s.from} (${s.email}) sent you a file with the names of ${plural(s.people, 'person', 'people')}. You need the file from their email, and the code they give you.`),
      h('label', { class: 'share-line' }, 'Your email address, the one your key was sent to ', email), err),
    (x) => [h('button', { onclick: x }, 'Cancel'), go], 'sticky');
    email.focus();
  }

  const base64 = (f) => new Promise((ok, no) => {
    const r = new FileReader();
    r.onload = () => ok(String(r.result).split(',')[1] || '');
    r.onerror = () => no(new Error('That file couldn\'t be read. Save it to your Downloads folder, then try again.'));
    r.readAsDataURL(f);
  });

  window.shareButtons = () => h('div', { class: 'row share-buttons' }, h('button', { class: 'share-people-btn', onclick: () => window.sharePeople() }, 'Share people'),
    h('button', { class: 'share-open-btn', onclick: () => window.openShared() }, 'Open shared people'),
    infoTip('Send the names you gave to someone in your family by email, or add the names they sent you. No drive needed.'));
})();
