// Waitlists: "windows" is the launch list, open until sales open (site.js), kept with the plan or drive they picked; Mac, Linux,
// iPhone and iPad, and Android come later. The box asks which one: only a button that names a platform (data-waitlist="mac")
// answers for them. "Not sure" goes on the launch list, the first version there will be. The email goes to
// POST /api/waitlist, kept in its own table; we write once when that version ships. #wait-website is a honeypot.
(() => {
  const q = (s) => document.querySelector(s);
  const dlg = q("#wait");
  if (!dlg) return;
  const names = { windows: "Windows", mac: "Mac", linux: "Linux", ios: "iPhone and iPad", android: "Android" };
  const soon = "That version is planned, with no date yet.";
  const hints = {
    "": "It runs on Windows 10 and 11 for now. Reading this on your phone? That's fine. Open our email later on your Windows PC.",
    windows: "Reading this on your phone? That's fine. Open our email later on your Windows PC.",
    unsure: "We'll email you when the Windows version is ready. That's the first one.",
    mac: soon, linux: soon, ios: soon, android: soon,
  };
  let platform = null, wants = [], picked = "", where = "";

  const launch = () => platform === "windows";
  const devices = [...document.querySelectorAll('#wait-devices input')];

  // The computer they're reading on, when that says something. A phone doesn't: they may well have a PC at home.
  function guess() {
    const ua = navigator.userAgent;
    if (/Windows NT/.test(ua)) return selling ? "" : "windows";
    return /Macintosh/.test(ua) && !(navigator.maxTouchPoints > 1) ? "mac" : "";   // an iPad says it's a Mac too
  }

  function choose(v) {
    devices.forEach((d) => { d.checked = d.value === v; });
    platform = v === "unsure" ? "windows" : v;
    let hint = hints[v];
    if ((v === "ios" || v === "android") && !selling) hint += " Have a Windows PC too? Pick that instead: it brings in the photos from your phone.";
    if (selling && !v) hint = "The Windows version is on sale now. For another one, pick it here.";
    q("#wait-hint").textContent = hint;
  }

  function ask() {   // the form, before or instead of the "you're on the list" part
    q("#wait-title").textContent = "We'll email you when it's ready";
    q("#wait-msg").textContent = ""; q("#wait-msg").className = "msg";
    q("#wait-go").disabled = false;
    q("#wait-go").textContent = "Email me when it's ready";
    q("#wait-ask").classList.remove("hidden"); q("#wait-done").classList.add("hidden");
  }

  function open(b) {
    const named = b.dataset.waitlist;
    document.querySelectorAll("#wait-devices .pre-sale").forEach((l) => {   // Windows is for sale then, and its list is closed
      l.classList.toggle("hidden", selling); l.firstElementChild.disabled = selling;
    });
    q("#wait-linux").classList.toggle("hidden", named !== "linux");
    choose(named || guess());
    wants = (b.dataset.want || "").split(",").filter(Boolean);
    picked = b.dataset.wantName || "";
    where = b.dataset.where || "";
    q("#wait-want").textContent = picked || "Coming soon";
    ask();
    dlg.showModal();
    (platform ? q("#wait-email") : q("#wait-title")).focus();   // on a phone the keyboard would cover the question
    window.kTrack && kTrack("waitlist_opened", { platform, wants: wants.join(","), where });
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-waitlist]");
    if (b) open(b);
    if (e.target.closest("[data-close-wait]")) dlg.close();
  });
  devices.forEach((d) => d.addEventListener("change", () => choose(d.value)));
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
      q("#wait-done-text").textContent = `We'll email ${email} once, when Hand-Down Drive for ${names[platform]} is ready.`
        + (picked ? ` You picked: ${picked}.` : "") + (launch() ? " There's nothing to pay now." : "");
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
