"use strict";
/* The app runs on a computer, and many people read the site on a phone. Buttons with data-topc="where" show only there and
   hand the download page's address to the phone's own share menu. Without one (some apps' built-in browsers) the visitor can
   email it to themselves, copy it or type it. We send nothing and never see an address. Loaded right after the buttons, before they are painted. */
if (/iphone|ipad|ipod|android|mobile/i.test(navigator.userAgent)) {
  document.documentElement.classList.add("on-phone");
  const second = () => { for (const b of document.querySelectorAll("[data-second]")) b.classList.add("ghost"); };   // the filled button is the one for the computer
  second();
  document.addEventListener("DOMContentLoaded", second);   // and the ones further down the page

  const TITLE = "Hand-Down Drive", TEXT = "Open this on your computer to try Hand-Down Drive free:";
  const address = () => {
    const url = new URL("/download", location.origin), ref = window.kRef ? window.kRef() : "";
    if (ref && ref !== "mine") url.searchParams.set("ref", ref);   // so an order from the computer still says which link it came from
    return url.href;
  };
  let counted = false;
  const sent = (how, where) => { if (!counted && window.kTrack) window.kTrack("sent_to_pc", { how, where }); counted = true; };

  const make = (tag, text, cls) => { const x = document.createElement(tag); x.textContent = text; if (cls) x.className = cls; return x; };
  function ways(button) {
    let box = document.getElementById("topc");
    if (!box) {
      box = make("div", "", "topc");
      box.id = "topc";
      const mail = make("a", "Email it to yourself", "btn ghost"), copy = make("button", "Copy the link", "btn ghost"), said = make("p", "", "fine");
      const typed = make("p", "Or type this into the browser on your computer: ", "fine");
      typed.append(make("b", location.host + "/download"));
      mail.href = `mailto:?subject=${encodeURIComponent(TITLE)}&body=${encodeURIComponent(TEXT + "\n" + address())}`;
      mail.addEventListener("click", () => sent("email", button.dataset.topc));
      copy.type = "button";
      said.setAttribute("role", "status");
      copy.addEventListener("click", async () => {
        try { await navigator.clipboard.writeText(address()); said.textContent = "Copied. Paste it into a message to yourself."; sent("copy", button.dataset.topc); }
        catch (e) { said.textContent = "The link couldn't be copied. Type the address below on your computer."; }
      });
      box.append(mail, copy, said, typed);
    }
    (button.closest("p") || button).after(box);   // right under the button that was pressed
    box.querySelector("a").focus();
  }

  document.addEventListener("click", async (e) => {
    const button = e.target.closest("[data-topc]");
    if (!button) return;
    if (!navigator.share) return ways(button);
    try { await navigator.share({ title: TITLE, text: TEXT, url: address() }); sent("share", button.dataset.topc); }
    catch (err) { if (err.name !== "AbortError") ways(button); }   // AbortError: they closed the menu
  });
}
