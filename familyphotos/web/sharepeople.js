'use strict';
/* People › Share people, and opening a file somebody sent (sharefile.py). The file is locked on this computer and sent by the
   family itself. The website only passes on that something was shared (sharefile.tell), never what. Bringing it in is Names and tags (merge.js). */

(() => {
  const ENDING = '.hdpeople';
  const TOO_BIG = 14e6;  // bytes: a file grows by over a third in an email, and iCloud stops at 20 MB, Gmail and others at 25
  // where the email is written. Most families have theirs in the browser, where a mailto: link opens nothing or the wrong program
  const MAIL = [
    ['gmail', 'Gmail', (to, su, body) => `https://mail.google.com/mail/?view=cm&fs=1&to=${to}&su=${su}&body=${body}`],
    ['outlook', 'Outlook.com', (to, su, body) => `https://outlook.live.com/mail/0/deeplink/compose?to=${to}&subject=${su}&body=${body}`],
    ['yahoo', 'Yahoo Mail', (to, su, body) => `https://compose.mail.yahoo.com/?to=${to}&subject=${su}&body=${body}`],
    ['program', 'Email program', (to, su, body) => `mailto:${to.replace(/%40/g, '@')}?subject=${su}&body=${body}`],
  ];
  const copyOf = (code) => h('button', { onclick: async (e) => {
    const b = e.currentTarget;
    try { await navigator.clipboard.writeText(code); b.textContent = 'Copied'; } catch (x) { toast('Select the code with your mouse, then copy it.'); }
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
      const people = h('button', { class: 'primary share-name-first', onclick: () => { close(); S.sub = null; openTab('people'); } }, 'Name faces');
      if (S.view === 'people') go.remove(); else go.replaceWith(people);
      return put(box, h('p', {}, r.kept_back ? 'Nobody here can be shared yet. Name a few faces in your family photos first.' : 'You haven\'t named anyone yet. Name a few faces first, then share them here.'), back);
    }
    const mine = r.people.filter((p) => !p.from);  // names a relative sent are theirs to share: not ticked by themselves
    const picked = new Set(mine.map((p) => p.name));
    const agreed = h('input', { type: 'checkbox', class: 'share-agreed' });
    const pictures = h('input', { type: 'checkbox', class: 'share-pictures', checked: true });
    const details = h('input', { type: 'checkbox', class: 'share-details' });
    const from = h('input', { type: 'text', class: 'share-from', value: PREF.get('shareFrom', ''), placeholder: 'For example, Theo', maxlength: 80 });
    const why = h('p', { class: 'small muted share-why', role: 'status' });
    const all = h('button', { class: 'link small', onclick: () => {
      const on = picked.size < r.people.length;
      boxes.forEach((b) => { b.checked = on; if (on) picked.add(b.value); else picked.delete(b.value); });
      says();
    } });
    const boxes = [];
    // a long list: type part of a name. Who is ticked stays ticked, also while it isn't shown
    const find = h('input', { type: 'text', class: 'share-find', placeholder: 'Find a name', 'aria-label': 'Find a name', oninput: () => {
      const q = find.value.trim().toLowerCase();
      boxes.forEach((b) => { b.closest('label').hidden = !b.value.toLowerCase().includes(q); });
    } });
    const says = () => {
      go.disabled = !picked.size || !agreed.checked;
      go.textContent = picked.size ? `Share ${plural(picked.size, 'person', 'people')}` : 'Share people';
      why.textContent = !picked.size ? 'Select at least one person.' : agreed.checked ? '' : 'Tick the box above to go on.';
      all.textContent = picked.size < r.people.length ? 'Select everyone' : 'Select nobody';
    };
    agreed.addEventListener('change', says);
    put(box,
      h('p', {}, 'Send the names you gave to someone in your family. They don\'t need your drive. ', infoTip('The app makes one locked file for you to email. In it are the names, small pictures of their faces, and which photos they are in. None of your photos go along, and nothing is sent to Hand-Down Drive.')),
      h('div', { class: 'row' }, h('b', {}, 'Who do you want to share?'), all),
      r.people.length > 12 ? find : null,
      h('div', { class: 'share-who' }, r.people.map((p) => {
        const b = h('input', { type: 'checkbox', value: p.name, checked: !p.from, onchange: () => { if (b.checked) picked.add(p.name); else picked.delete(p.name); says(); } });
        boxes.push(b);
        return h('label', {}, b, p.face_id ? h('img', { src: `/face/${p.face_id}`, alt: '', loading: 'lazy' }) : h('span', { class: 'noface', 'aria-hidden': 'true' }, p.name.slice(0, 1).toUpperCase()),
          h('span', {}, p.name, ' ', h('span', { class: 'small muted' }, plural(p.photos, 'photo'), p.from ? h('span', { class: 'share-whose' }, ` · from ${p.from}`) : null)));
      })),
      mine.length < r.people.length ? h('p', { class: 'small muted share-theirs' }, 'Names someone sent you aren\'t ticked. Ask them before you pass those on.') : null,
      back,
      h('label', { class: 'share-line' }, pictures, h('span', {}, 'Include up to 8 small face pictures of each person ', infoTip('With them, their app can also look for these people in photos only they have.'))),
      r.details ? h('label', { class: 'share-line' }, details, h('span', {}, 'Include birthdays, nicknames and how they\'re related ', infoTip('Only for the people you selected, and only what you entered in the app. Notes, addresses, work and school never go along.'))) : null,
      h('label', { class: 'share-field' }, 'Your name, so they know who it\'s from', from),
      h('label', { class: 'share-line' }, agreed, h('span', {}, 'The people I selected are fine with this. For a child, a parent is.')), why);
    says();
    go.addEventListener('click', async () => {
      const made = await busy(go, 'Making the file…', () => guard(() => api('/api/share/make', { people: [...picked], pictures: pictures.checked, details: details.checked, from: from.value, agreed: true })));
      if (!made) return;
      PREF.set('shareFrom', from.value.trim());
      close();
      shareMade(made);
    });
  };

  function shareMade(made) {
    const to = h('input', { type: 'email', class: 'share-to', placeholder: 'dad@example.com', 'aria-label': 'Their email address' });
    const told = h('p', { class: 'small share-told', role: 'status', hidden: true });
    let last = '';
    const tell = async () => {
      const email = to.value.trim();
      if (!email || email === last) return;
      last = email;
      const r = await api('/api/share/tell', { to: email, people: made.people, from: made.from }).catch((e) => ({ why: e.message }));
      put(told, r.told ? withIcon('check', 'Their app will also say that you shared people with them.') : r.why);
      told.hidden = !told.textContent;
      if (!r.told) last = '';  // a corrected address is tried again
    };
    const subject = 'Names for our family photos';
    const text = [`I'm sharing the names of ${plural(made.people, 'person', 'people')} in our photos with you.`, '',
      `1. On your computer, save the attached file (${made.file}) to your Downloads folder.`,
      '2. Open Hand-Down Drive and go to Manage, People and tags, People. Press "Open shared people".',
      '3. Select the file and type the code. I\'ll give you the code by phone or text.', '',
      'You\'ll see who is in it before anything is added.', '',
      'Don\'t have Hand-Down Drive? Download it at https://handdowndrive.com/download', 'Looking at photos is free. Adding these names needs a product key.', ''].join('\r\n');
    // a link can't bring a file along: they add it themselves (step 2)
    const used = PREF.get('mailWith', 'program');
    const via = MAIL.map(([id, label, address]) => {
      const a = h('a', { class: `as-button share-via-${id}${id === 'program' ? ' share-mail' : ''}`, target: '_blank', rel: 'noopener', onclick: () => { PREF.set('mailWith', id); on(id); tell(); } }, label);
      a.link = () => { a.href = address(encodeURIComponent(to.value.trim()), encodeURIComponent(subject), encodeURIComponent(text)); };
      a.link();
      return a;
    });
    const on = (id) => via.forEach((a) => a.classList.toggle('other', !a.classList.contains(`share-via-${id}`)));
    on(used);
    to.addEventListener('input', () => via.forEach((a) => a.link()));
    to.addEventListener('keydown', (e) => {  // not Done: the code below is shown only once
      if (e.key !== 'Enter' || e.isComposing) return;
      e.preventDefault(); e.stopPropagation();
      if (!e.repeat) via.find((a) => !a.classList.contains('other')).click();
    });
    const copyText = h('button', { class: 'link small share-copy-text', onclick: async () => {
      try { await navigator.clipboard.writeText(text); copyText.textContent = 'Copied. Paste it into a new email.'; tell(); } catch (x) { toast('The text couldn\'t be copied. Write a few words of your own instead.'); }
    } }, 'Copy the text instead');
    modal('Send it to your family', h('div', { class: 'share-made' },
      made.size > TOO_BIG ? h('p', { class: 'warn share-too-big' }, `This file is ${fmtBytes(made.size)}, too big for most email. Press Done, then share fewer people at a time or leave out the face pictures.`) : null,
      h('ol', {},
        h('li', {}, h('b', {}, 'Write the email. '), 'Type their address, then select the email you use.',
          h('div', { class: 'row' }, to), h('div', { class: 'row share-via' }, via, copyText), told,
          h('p', { class: 'small muted' }, 'If they\'re on your family plan, their app tells them too. ', infoTip('For that, our website gets your email address and theirs, your name and the number of people. It never gets the file, the code, or who is in it. It deletes the note once they answer, or after 30 days.'))),
        h('li', {}, h('b', {}, 'Add the file to it. '), `In the email, press the paperclip and select "${made.file}" from your Downloads folder.`,
          h('div', { class: 'row' }, h('button', { class: 'share-show', onclick: () => guard(() => api('/api/share/show', { file: made.file })) }, 'Show the file'))),
        h('li', {}, h('b', {}, 'Give them this code another way, '), 'such as by phone or text. The file can\'t be opened without it.',
          h('div', { class: 'recovery-code share-code', tabindex: 0 }, made.code), h('div', { class: 'row' }, copyOf(made.code)),
          h('p', { class: 'small warn' }, 'You only see the code once. If it gets lost, make a new file.'))),
      h('p', { class: 'small muted share-needs' }, 'They need a product key to add the names. ', infoTip('The Family plan comes with keys to send to relatives. Each person gets a key of their own by email.'))),
    (close) => [h('button', { class: 'primary', onclick: close }, 'Done')], 'sticky');
  }

  // ---------------------------------------------------------------- opening one
  // onOpened: called once the file has opened, not when somebody cancels
  window.openShared = async function openShared(who, onOpened) {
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
        if (onOpened) onOpened();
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
      r.files.length ? [h('p', {}, r.files.length > 1 ? 'Found in your Downloads folder. Select the one you were sent.' : 'Found in your Downloads folder:'),
        r.files.map((f, i) => h('label', { class: 'share-line' }, h('input', { type: 'radio', name: 'share-file', value: f.file, checked: !i, onchange: () => { file = f.file; own = null; chosen.value = ''; says(); } }),
          h('span', {}, f.file, ' ', h('span', { class: 'small muted' }, fmtDate(f.at))))),
        h('details', { class: 'small' }, h('summary', {}, 'It\'s another file'), chosen)]
        : [h('p', {}, who ? `Save the file from ${who}'s email to your Downloads folder, then select it here.` : 'Select the file you got by email.', ' Its name ends in ', h('b', {}, ENDING), '.'), chosen],
      h('label', { class: 'share-field' }, 'The code they gave you', code), err,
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

  // The note stays until the file has opened: whoever has no file or code yet finds it here again
  function acceptShared(s, gone) {
    const open = () => window.openShared(s.from, () => {
      gone();
      api('/api/share/answer', { id: s.id, yes: true, email: s.mine }).catch(() => {});  // offline: the note comes back, and can be answered then
    });
    if (s.mine) return open();
    const email = h('input', { type: 'email', class: 'share-email', autocomplete: 'email' });
    const err = h('p', { class: 'bad', role: 'alert', hidden: true });
    const go = h('button', { class: 'primary share-accept-go', onclick: async () => {
      err.hidden = true;
      try { await busy(go, 'Checking…', () => api('/api/share/answer', { id: s.id, yes: true, email: email.value, check: true })); } catch (e) { err.textContent = e.message; err.hidden = false; return; }
      s.mine = email.value;
      close();
      open();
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
