/* help.js: Help (from the "?" dialog, the drive list and Manage › Report a problem): short how-tos and how to reach us.
   The address comes from the app (diag.SUPPORT_EMAIL, in /api/status). Uses app.js helpers (h, modal, S, UPD...). */
(function () {
  const HOWTOS = [
    ['Put photos on the drive', 'Open the drive on your computer and copy your photo folders onto it, any way you like. Then come back here and press '
      + 'Manage › Scan for new photos. The app reads your photos where they are; it doesn\'t move them.'],
    ['Find a photo', 'Type what you remember in the search box: a name, a place, a year, or all of them, like Alex Maine 1996. Put "double quotes" around words to find exactly those words. '
      + 'Photos › Gallery shows everything month by month.'],
    ['Tell the app who is who', 'Go to Manage › Name faces, type a name under a group of faces, and that person is found in your other photos too.'],
    ['See the drive on another computer', 'Close the app, unplug the drive, and plug it into any Windows computer. Open the drive and double-click HandDownDrive.'],
    ['Give someone a copy', 'Plug in a second drive and go to Manage › Hand down a copy. They get every photo, name and story, and look at it for free.'],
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

  window.helpDialog = () => {
    modal('Help', h('div', {},
      h('div', { class: 'help-list' }, HOWTOS.map(([q, a]) => h('details', { class: 'help-item' }, h('summary', {}, q), h('p', {}, a)))),
      h('h3', { class: 'help-ask' }, 'Still stuck?'),
      h('p', {}, 'Tell us what you were doing and what you saw. If something went wrong, copy the details first, then paste them into the email.'),
      h('div', { class: 'row' }, copyDetailsButton(null, 'Copy the details'), window.emailUs()),
      window.supportLine()),
    (close) => [h('button', { onclick: close }, 'Close')], 'help-dialog');
  };
}());
