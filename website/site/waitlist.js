// Waitlists: "windows" is the launch list, joined from every buy and download button until sales open (site.js), with the
// plan or drive they picked; Mac, Linux, iPhone and iPad, and Android come later. The email goes to
// POST /api/waitlist, kept in its own table; we write once when that version ships. #wait-website is a honeypot.
(() => {
  const q = (s) => document.querySelector(s);
  const dlg = q("#wait");
  if (!dlg) return;
  const names = { windows: "Windows", mac: "Mac", linux: "Linux", ios: "iPhone and iPad", android: "Android" };
  let platform = null, wants = [];

  const launch = () => platform === "windows";

  function open(b) {
    platform = b.dataset.waitlist;
    const card = b.closest("[data-drive-card]"), key = card && card.querySelector("[data-drive-tier]");
    wants = [b.dataset.want, key && key.value].filter(Boolean);
    const picked = [b.dataset.wantName, key && key.value && (tiers.find((t) => t.id === key.value) || {}).name + " key"].filter(Boolean);
    q("#wait-want").textContent = ["Waitlist", picked.join(" + ")].filter(Boolean).join(" · ");
    q("#wait-title").textContent = launch() ? "Be first to know" : `Hand-Down Drive for ${names[platform]}`;
    q("#wait-msg").textContent = ""; q("#wait-msg").className = "msg";
    q("#wait-go").disabled = false; q("#wait-go").classList.remove("hidden");
    dlg.showModal();
    q("#wait-email").focus();
    window.kTrack && kTrack("waitlist_opened", { platform, wants: wants.join(",") });
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-waitlist]");
    if (b) open(b);
    if (e.target.closest("[data-close-wait]")) dlg.close();
  });

  q("#wait-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const go = q("#wait-go"), msg = q("#wait-msg");
    go.disabled = true; msg.className = "msg"; msg.textContent = "Adding you…";
    try {
      const r = await fetch("/api/waitlist", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ platform, wants, email: q("#wait-email").value, consent: q("#wait-consent").checked,
          website: q("#wait-website").value, ref: window.kRef ? kRef() : "" }) });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
      msg.className = "msg good";
      msg.textContent = `You're on the list. We'll email you when Hand-Down Drive ${launch() ? "" : `for ${names[platform]} `}is ready.`;
      go.classList.add("hidden");
    } catch (err) {
      msg.className = "msg bad"; msg.textContent = err.message;
      go.disabled = false;
    }
  });
})();
