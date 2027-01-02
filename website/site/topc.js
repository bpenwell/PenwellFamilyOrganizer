"use strict";
/* The app runs on a computer, and many people read the site on a phone. There, "Download it free" (data-dl="where") asks for an email and we send
   the download link (POST /api/download-link); on a computer it is a plain link that starts the download. The download page shows the same box
   at once (#dl-phone). Loaded right after the buttons, before they are painted. */
if (/iphone|ipad|ipod|android|mobile/i.test(navigator.userAgent) || (/Macintosh/.test(navigator.userAgent) && navigator.maxTouchPoints > 1)) {   // an iPad says it's a Mac
  document.documentElement.classList.add("on-phone");
  const look = () => {
    for (const b of document.querySelectorAll("[data-second]")) b.classList.add("ghost");   // the filled button is the download
    for (const b of document.querySelectorAll("[data-dl]")) b.classList.remove("ghost");
  };
  look();
  document.addEventListener("DOMContentLoaded", look);   // and the ones further down the page

  let counted = false;
  const make = (tag, props, ...inside) => { const x = Object.assign(document.createElement(tag), props); x.append(...inside); return x; };
  function form(where) {
    const email = make("input", { id: "topc-email", type: "email", autocomplete: "email", required: true, maxLength: 254 });
    const bot = make("input", { id: "topc-website", type: "text", tabIndex: -1, autocomplete: "off" });
    const hidden = make("div", { className: "hp" }, make("label", { htmlFor: "topc-website", textContent: "Leave this empty" }), bot);
    hidden.setAttribute("aria-hidden", "true");
    const go = make("button", { className: "btn", type: "submit", textContent: "Email me the download" }), said = make("p", { className: "msg" });
    said.setAttribute("role", "status");
    // the server keeps the first sentence with the address (waitlist.py LINK_CONSENT): change both together
    const box = make("form", { id: "topc", className: "topc" }, make("label", { htmlFor: "topc-email", textContent: "Your email" }), email, hidden, go, said,
      make("p", { className: "fine" }, "We'll email you the link, and nothing else. Open it on your computer. ", make("a", { href: "/privacy", textContent: "Privacy" })));
    box.addEventListener("submit", async (e) => {
      e.preventDefault();
      if (go.disabled) return;
      const to = email.value.trim();
      go.disabled = true; said.className = "msg"; said.textContent = "Sending…";
      try {
        const r = await fetch("/api/download-link", { method: "POST", headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ email: to, website: bot.value, ref: window.kRef ? window.kRef() : "" }) });
        const d = await r.json().catch(() => ({}));
        if (!r.ok) throw new Error(d.error || "That didn't work. Try again in a few minutes.");
        said.textContent = `Sent to ${to}. Open it on your computer. Not there? Look in your spam folder.`;
        if (!counted && window.kTrack) window.kTrack("sent_to_pc", { how: "email", where });
        counted = true;
      } catch (err) {
        said.className = "msg bad";
        said.textContent = err instanceof TypeError ? "We couldn't reach the website. Try again in a few minutes." : err.message;
      }
      go.disabled = false;
    });
    return box;
  }

  const page = document.getElementById("dl-phone");
  if (page) page.append(form("download_page"));
  document.addEventListener("click", (e) => {
    const button = e.target.closest("[data-dl]");
    if (!button) return;
    e.preventDefault();
    const old = document.getElementById("topc");
    if (!old || old.previousElementSibling !== button) { if (old) old.remove(); button.after(form(button.dataset.dl)); }
    document.getElementById("topc-email").focus();
  });
}
