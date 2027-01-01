"use strict";
/* Somebody who pressed the home video ad lands on the same words and picture: ?ref=ad-tapes, with anything after it (ad-tapes-2).
   ad-story says "my dad's photos", so its visitors read that here too. Everybody else sees the page as it is written. ad-full and ad-bill never get here: the server sends them to
   /phone-photos (PAGE_ADDRESS_JS in infra). Runs right after the hero, before it is painted. */
const ad = (/^ad-(tapes|story)(-|$)/.exec((new URLSearchParams(location.search).get("ref") || "").trim().toLowerCase()) || [])[1];
const $h = (s) => document.querySelector(".hero " + s);
if (ad === "story") {
  const em = document.createElement("em");
  em.textContent = "my dad's photos.";
  $h("h1").replaceChildren("I made an app to search ", em);
  $h("#hero-whose").textContent = "My dad had";
  $h(".heropic img").src = "assets/hero-story.jpg";
  $h(".heropic img").alt = $h(".heropic img").alt.replace("Family photos", "Dad's photos");
}
if (ad === "tapes") {
  const em = document.createElement("em");
  em.textContent = "Now watch them.";
  $h(".kicker").textContent = "For tapes and prints you had digitized";
  $h("h1").replaceChildren("You paid to digitize them. ", em);
  $h(".lead").textContent = "Put the files on a hard drive and open them on your computer. Search for \"happy birthday\" and go to the moment everyone sang it. It gets some words wrong, and works in English.";
  $h("#hero-story").remove();
  $h("#hero-needs").textContent = "Playing your videos is free. The full app, to search what was said, is";
  $h(".heropic img").src = "assets/hero-tapes.jpg";
  $h(".heropic img").alt = "A drawn computer screen playing a home video from 1989 of a girl on a tricycle, with two tapes beside it and a mother and daughter watching.";
}
