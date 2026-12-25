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
    h('p', { class: 'small muted' }, 'Live Photos arrive as still photos, so the moving part is only on your phone. Photos you\'ve hidden in this app don\'t go into a second copy.'),
  ];
  window.clearPhoneDialog = () => {
    let close;
    const copy = typeof window.openClone === 'function' ? h('button', { onclick: () => { close(); window.openClone(); } }, 'Make a second copy') : null;
    close = modal('Before you clear your phone', h('div', {}, clearPhone(copy)), (done) => [h('button', { onclick: done }, 'Close')], 'clear-phone');
  };

  const needsKey = () => (typeof LIC !== 'undefined' && LIC.status && !LIC.status.unlocked ? ' This part needs a key.' : '');
  const HOWTOS = [
    ['Bring in photos from my phone', () => 'Open your photo drive here and press Import at the top, then Photos from your phone. Point the phone\'s camera at the code, then open LocalSend on the phone. It\'s a free phone app made by other people, and the code leads you to it if the phone doesn\'t have it yet. '
      + 'Pick your photos in it, last month\'s to start with, and send them to Hand-Down Drive. The phone and this computer need to be on the same Wi-Fi. '
      + `Nothing is deleted from the phone.${needsKey()}`],
    ['Make room on my phone', () => clearPhone()],
    ['Bring in photos from another drive', () => 'Plug it in, press Import at the top, then Photos from another drive. Pick the drive, open its folders and tick the ones you want. '
      + `Nothing on that drive is changed, photos you already have aren\'t copied again, and folder names like “Fargo trip” stay on the photos as tags.${needsKey()}`],
    ['Put photos on the drive', 'Open the drive on your computer and copy your photo folders onto it, any way you like. Then come back here and press '
      + 'Import at the top, then New photos already on this drive. The app reads your photos where they are; it doesn\'t move them.'],
    ['Find a photo', 'Type what you remember in the search box: a name, a place, a year, or all of them, like Alex Maine 1996. Put "double quotes" around words to find exactly those words. '
      + 'Photos › Gallery shows everything month by month.'],
    ['Find a letter or a PDF', 'Open Documents at the top. Pick a kind of file or a year, or type part of the name in the search box. '
      + 'No Documents at the top? Press Import, then New photos already on this drive, and tick Include documents.'],
    ['Tell the app who is who', 'Go to Manage › Name faces, type a name under a group of faces, and that person is found in your other photos too.'],
    ['See the drive on another computer', 'Close the app, unplug the drive, and plug it into any Windows computer. Open the drive and double-click HandDownDrive.'],
    ['Give someone a copy', 'Plug in a second drive and go to Manage › Share and back up › Hand down a copy. They get every photo, name and story. Without a key, they can look, search, play videos and copy the drive. It can be a second copy for you, too.'],
    ['Unplug the drive safely', 'Close the app first. Then use Eject in Windows, wait for it to say it\'s safe, and unplug the drive.'],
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
