// Waitlists: "windows" is the launch list, joined from every buy and download button until sales open (site.js), with the
// plan or drive they picked; Mac, Linux, iPhone and iPad, and Android come later. The email goes to
// POST /api/waitlist, kept in its own table; we write once when that version ships. #wait-website is a honeypot.
(() => {
  const q = (s) => document.querySelector(s);
  const dlg = q("#wait");
  if (!dlg) return;
  const names = { windows: "Windows", mac: "Mac", linux: "Linux", ios: "iPhone and iPad", android: "Android" };
  let platform = null, wants = [], picked = "", where = "";

  const launch = () => platform === "windows";

  function ask() {   // the form, before or instead of the "you're on the list" part
    q("#wait-title").textContent = launch() ? "Be first to know" : `Hand-Down Drive for ${names[platform]}`;
    q("#wait-msg").textContent = ""; q("#wait-msg").className = "msg";
    q("#wait-go").disabled = false;
    q("#wait-go").textContent = launch() ? "Email me when it opens" : "Email me when it's ready";
    q("#wait-ask").classList.remove("hidden"); q("#wait-done").classList.add("hidden");
  }

  function open(b) {
    platform = b.dataset.waitlist;
    wants = (b.dataset.want || "").split(",").filter(Boolean);
    picked = b.dataset.wantName || "";
    where = b.dataset.where || "";
    q("#wait-want").textContent = picked || "Waitlist";
    ask();
    dlg.showModal();
    q("#wait-email").focus();
    window.kTrack && kTrack("waitlist_opened", { platform, wants: wants.join(","), where });
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-waitlist]");
    if (b) open(b);
    if (e.target.closest("[data-close-wait]")) dlg.close();
  });
  q("#wait-again").addEventListener("click", () => { ask(); q("#wait-email").select(); });

  q("#wait-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const go = q("#wait-go"), msg = q("#wait-msg");
    if (go.disabled) return;
    const email = q("#wait-email").value.trim();
    go.disabled = true; msg.className = "msg"; msg.textContent = "Adding you…";
    try {
      // pressing the button under the sentence in #wait-consent is the yes
      await post("/api/waitlist", { platform, wants, email, consent: true, website: q("#wait-website").value, ref: window.kRef ? kRef() : "" });
      q("#wait-title").textContent = "You're on the list";
      q("#wait-done-text").textContent = `We'll email ${email} once, when Hand-Down Drive ${launch() ? "" : `for ${names[platform]} `}is ready.`
        + (picked ? ` You picked: ${picked}.` : "") + (launch() ? " Nothing to pay now." : "");
      q("#wait-ask").classList.add("hidden"); q("#wait-done").classList.remove("hidden");
      q("#wait-title").focus();
      window.kTrack && kTrack("waitlist_submitted", { platform, wants: wants.join(","), where });
    } catch (err) {
      let text = err.message;
      if (launch()) {   // a page left open since before opening day: the launch list is closed because it's for sale
        const now = await getTiers().catch(() => null);
        if (now && now.sales_open === true) text = "Good news: Hand-Down Drive is on sale now. Refresh the page to see it.";
      }
      msg.className = "msg bad"; msg.textContent = text;
      window.kTrack && kTrack("waitlist_failed", { platform, where, error: text.slice(0, 120) });
      go.disabled = false;
    }
  });
})();
