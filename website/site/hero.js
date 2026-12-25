"use strict";
/* Somebody who pressed an ad lands on the same words and picture they pressed on: ?ref=ad-tapes, ad-story, ad-bill or ad-names, with
   anything after it (ad-tapes-2). Everybody else, and ad-full, sees the page as it is written. Runs right after the hero, before it is painted. */
{
  const ADS = {
    tapes: {
      kicker: "For tapes and prints you had digitized",
      head: ["You paid to digitize them.", "Now watch them."],
      lead: "Put the files on a hard drive and open them on your Windows PC. Search for \"happy birthday\" and go to the moment everyone sang it. Name a face once, and it looks for that person in your other photos.",
      needs: "Turning speech into text works in English and needs a key,",
      alt: "A drawn computer screen playing a home video from 1989 of a girl on a tricycle, with two tapes beside it and a mother and daughter watching.",
    },
    story: {
      kicker: "From Ben, who made the app",
      head: ["My dad had 40,000 photos of us.", "I'd never gone through them."],
      lead: "Are your family's photos on a PC or a hard drive? Open them as an album on your Windows PC. Name yourself once, and it looks for you in the other photos. You check its guesses.",
      needs: "It's free to look through them and name three people. Naming everyone needs a key,",
      alt: "A drawn stack of old family photos beside a hard drive labeled Dad's photos. In the top one, two children and an older man stand on a lake dock, and the small boy has the name Me.",
    },
    bill: {
      kicker: "One payment, no subscription",
      head: ["Your photos shouldn't come with", "a monthly bill."],
      lead: "Keep them on a hard drive you own, in an album on your Windows PC. Look through them by year, and find people by name. You copy the photos yourself, and another drive holds your second copy.",
      needs: "It's free to look through your photos. Bringing in phone photos and naming everyone needs a key,",
      alt: "A drawn monthly bill for photo storage that two children have covered with crayon drawings of a house, a sun and their family.",
    },
    names: {
      kicker: "For the one who knows who's who",
      head: ["Name the faces once.", "Hand down the whole story."],
      lead: "Name someone, and it looks for them in your other photos. You check its guesses. Add the stories only you know, then copy the drive for your family. They open their copy free on a Windows PC, with the names in it.",
      needs: "Adding stories and naming more than three people needs a key,",
      alt: "A drawn birthday photo with the names Rosa and Eli beside the two children, and the words: He blew them out twice.",
    },
  };
  const q = new URLSearchParams(location.search);
  const name = /^ad-(tapes|story|bill|names)(-|$)/.exec((q.get("ref") || "").trim().toLowerCase());
  if (name) {
    const ad = ADS[name[1]], $h = (s) => document.querySelector(".hero " + s), em = document.createElement("em");
    em.textContent = ad.head[1];
    $h(".kicker").textContent = ad.kicker;
    $h("h1").replaceChildren(ad.head[0] + " ", em);
    $h(".lead").textContent = ad.lead;
    $h("#hero-needs").textContent = ad.needs;
    $h(".heropic img").src = `assets/hero-${name[1]}.jpg`;
    $h(".heropic img").alt = ad.alt;
    if (name[1] === "tapes") $h("#hero-tapes").remove();   // the line that asks about tapes
    if (name[1] === "tapes" || name[1] === "story") {
      const go = $h("[data-second]");   // their files are on a computer already, so they can try it today
      go.textContent = "Download it free";
      go.href = "download";
      go.dataset.trackCta = "hero_download";
    }
  }
}
