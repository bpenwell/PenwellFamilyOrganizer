"use strict";
/* Everybody sees the app's video at the top, beside what the app does, and the button without scrolling on a small laptop.
   Somebody who pressed an ad lands on the same words and picture: ?ref=ad-tapes (home videos) or ad-names (keep the names), with anything after it (ad-tapes-2).
   ad-story says "my dad's photos", so its visitors read that here too. Everybody else sees the page as it is written. ad-full and ad-bill never get here: the server sends them to
   /phone-photos (PAGE_ADDRESS_JS in infra). Runs right after the hero, before it is painted. */
const ad = (/^ad-(tapes|story|names)(-|$)/.exec((new URLSearchParams(location.search).get("ref") || "").trim().toLowerCase()) || [])[1];
const $h = (s) => document.querySelector(".hero " + s);
// The ad's own picture at the top; the video goes where the page's picture is, further down (index.html calls kHow there)
function adPicture(src, alt) {
  const top = $h("figure"), video = [...top.childNodes];
  top.replaceChildren(Object.assign(new Image(960, 720), { src, alt }));
  window.kHow = (figure) => figure.replaceChildren(...video);
}
if (ad === "story") {
  const em = document.createElement("em");
  em.textContent = "my dad's photos.";
  $h("h1").replaceChildren("I made an app to search ", em);
  $h("#hero-whose").textContent = "My dad had";
  window.kHow = (figure) => {   // the ad's picture, under the video
    const img = figure.querySelector("img");
    img.src = "assets/hero-story.jpg";
    img.alt = img.alt.replace("Family photos", "Dad's photos");
  };
}
if (ad === "tapes") {
  const em = document.createElement("em");
  em.textContent = "Now watch them.";
  $h(".kicker").textContent = "For tapes and prints you had digitized";
  $h("h1").replaceChildren("You paid to digitize them. ", em);
  $h(".lead").textContent = "Put the files on a hard drive and open them on your computer. Search for \"happy birthday\" and go to the moment everyone sang it. It gets some words wrong, and works in English.";
  $h("#hero-story").remove();
  $h("#hero-needs").textContent = "Playing your videos is free. The full app, to search what was said, is";
  adPicture("assets/hero-tapes.jpg", "A drawn computer screen playing a home video from 1989 of a girl on a tricycle, with two tapes beside it and a mother and daughter watching.");
}
if (ad === "names") {
  const em = document.createElement("em");
  em.textContent = "with your family's photos.";
  $h("h1").replaceChildren("Keep the names ", em);
  $h(".lead").textContent = "You know who everyone is. Add the names now, and your family will know too.";
  $h("#hero-story").textContent = "Then copy the drive for your family. They open their copy free, on their own computer, and see the names.";
  adPicture("assets/hero-keep-names.jpg", "A drawn stack of old family photos beside a hard drive labeled Family photos. In the top one, two children and an older man stand on a lake dock, with the names Mia, Theo and Grandpa Walt.");
}
