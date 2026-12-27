/* help.js: Help (Manage › Settings and help, the list of shortcuts and the drive list): short how-tos and how to reach us.
   The address comes from the app (diag.SUPPORT_EMAIL, in /api/status). Uses app.js helpers (h, modal, S, UPD...). */
(function () {
  // what to check before clearing a phone: the same words in Help and after an import (phones.js)
  const secondCopy = 'Make a second copy on another drive. One drive can break.';
  const CLEAR_PHONE = [
    'Open a few of the photos here, and a video. Do they look right?',
    secondCopy,
    'Delete from the phone yourself, and only the photos you sent. This app never deletes them for you.',
    'Is iCloud Photos or Google Photos syncing? Then deleting on the phone deletes them there and on your other devices too.',
    'Space may not come back until you empty Recently Deleted (Trash on Android).',
  ];
  const clearPhone = (copyBtn) => [
    h('ol', { class: 'clear-steps' }, CLEAR_PHONE.map((t) => h('li', {}, t, t === secondCopy ? copyBtn : null))),
    h('p', { class: 'small muted' }, 'Live Photos sent with LocalSend arrive as still photos, so their moving part is only on your phone. Photos you\'ve hidden in this app don\'t go into a second copy.'),
  ];
  window.clearPhoneDialog = () => {
    let close;
    const copy = typeof window.openClone === 'function' ? h('button', { onclick: () => { close(); window.openClone(); } }, 'Make a second copy') : null;
    close = modal('Before you clear your phone', h('div', {}, clearPhone(copy)), (done) => [h('button', { onclick: done }, 'Close')], 'clear-phone');
  };

  const needsKey = () => (typeof LIC !== 'undefined' && LIC.status && !LIC.status.unlocked ? ' This part needs a key.' : '');
  const HOWTOS = [
    ['Bring in photos from my phone', () => 'Press Import at the top, then From phone. Get Immich on the phone, a free app made by other people, and type in the address, email and password from the import page. '
      + 'Each phone gets its own password: for the next one, press "Add another phone" there. '
      + 'Choose your albums and turn on Enable Backup. The phone and this computer need to be on the same Wi-Fi. '
      + 'Did it stop? Open Immich on your phone, and it carries on. If it doesn\'t, check that your phone has free space: photos kept in iCloud are downloaded to it first. To send only a few, choose "Photos you pick" on the import page. '
      + `Nothing is deleted from the phone.${needsKey()}`],
    ['Make room on my phone', () => clearPhone()],
    ['Bring in photos from another drive', () => 'Plug it in, press Import at the top, then From drive. Pick the drive and tick the folders you want. '
      + `Nothing on that drive is changed, and photos you already have aren\'t copied again.${needsKey()}`],
    ['Put photos on the drive', 'Open the drive on your computer and copy your photo folders onto it, any way you like. Then come back here and press '
      + 'Import at the top, then Refresh. The app finds the new ones and reads your photos where they are; it doesn\'t move them.'],
    ['Find a photo', 'Type what you remember in the search box: a name, a place, a year, or all of them, like Alex Maine 1996. Put "double quotes" around words to find exactly those words. '
      + 'Photos › Gallery shows everything month by month.'],
    ['Find a letter or a PDF', 'Open Documents at the top. Pick a kind of file or a year, or type part of the name in the search box. '
      + 'No Documents at the top? Press Import, then Refresh, and tick Include documents.'],
    ['Tell the app who is who', 'Go to Manage › People and tags › People, press Look for faces, and type a name under a group of faces. The app then looks for that person in your other photos.'],
    ['Stop asking about people in the crowd', 'Point at the face in the list beside the photo and press Stranger, or press Strangers under a group of faces on the People page. The app won\'t ask about them again, and sets the same face aside in other photos. '
      + 'Did you know them after all? They are under Strangers at the bottom of the People page.'],
    ['Send names to someone in your family', 'Go to Manage › People and tags › People and press Share people. The app makes a locked file and a code. Email the file, and give them the code by phone or text. '
      + 'They press Open shared people in their app. Names they set themselves stay.'],
    ['See the drive on another computer', 'Close the app, unplug the drive, and plug it in there. Open the drive and double-click HandDownDrive. If it isn\'t there, or on a Mac, get the app at handdowndrive.com and pick the drive in it.'],
    ['Give someone a copy', 'Plug in a second drive and go to Manage › Share and back up › Copy drive. They get your photos, names and stories, and need no key to look, search and play videos. It can be a second copy for you, too.'],
    ['Unplug the drive safely', 'Close the app first. Then eject the drive on your computer, and unplug it when the computer says it\'s safe.'],
    ['My drive isn\'t in the list', 'Wait a few seconds after plugging it in, then press Refresh. If it\'s still missing, try another USB port or cable.'],
  ];

  // an email with the subject filled in. The details don't fit in a link, so they are copied and pasted
  window.emailUs = (label = 'Email us', cls = 'as-button') => {
    if (!S.support) return null;
    const v = UPD.status && UPD.status.current;
    const q = `subject=${encodeURIComponent(`Hand-Down Drive${v ? ` ${v}` : ''}: `)}&body=${encodeURIComponent('What happened:\n\n\nDetails (paste them here):\n')}`;
    return h('a', { class: `${cls} email-us`, href: `mailto:${S.support}?${q}`, target: '_blank', rel: 'noopener' }, label);
  };
  window.supportLine = () => (S.support ? h('p', { class: 'small muted support-line' }, 'No email program on this computer? Write to ',
    h('b', { class: 'support-address' }, S.support), ' from your phone or any other computer.') : null);

  const helpBody = () => [
    h('div', { class: 'help-list' }, HOWTOS.map(([q, a]) => h('details', { class: 'help-item' }, h('summary', {}, q), typeof a === 'function' ? h('div', { class: 'help-text' }, a()) : h('p', {}, a)))),
    h('h3', { class: 'help-ask' }, 'Still stuck?'),
    h('p', {}, 'Tell us what you were doing and what you saw. If something went wrong, copy the details first, then paste them into the email.'),
    h('div', { class: 'row' }, copyDetailsButton(null, 'Copy the details'), window.emailUs()),
    window.supportLine(),
  ];
  window.helpDialog = () => {
    modal('Help', h('div', {}, helpBody()),
    (close) => [h('button', { onclick: close }, 'Close')], 'help-dialog');
  };
  // the same on its own page: Manage › Settings and help › Help
  window.helpPanel = (box) => put(box, helpBody(),
    h('h3', { class: 'help-ask' }, 'Keyboard shortcuts'),
    h('p', {}, 'If you like using the keyboard, there is a key for most things. Press ? to see the list, unless you are typing in a box.'),
    h('div', { class: 'row' }, h('button', { onclick: () => window.shortcutsHelp() }, 'Show the shortcuts')));
}());
