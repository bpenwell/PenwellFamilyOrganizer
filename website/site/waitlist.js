// Waitlists for the platforms that aren't ready yet (Mac, Linux, iPhone and iPad, Android). The email goes to
// POST /api/waitlist, kept in its own table; we write once when that version ships. #wait-website is a honeypot.
(() => {
  const q = (s) => document.querySelector(s);
  const dlg = q("#wait");
  if (!dlg) return;
  const names = { mac: "Mac", linux: "Linux", ios: "iPhone and iPad", android: "Android" };
  let platform = null;

  function open(id) {
    platform = id;
    q("#wait-name").textContent = names[id] || id;
    q("#wait-msg").textContent = ""; q("#wait-msg").className = "msg";
    q("#wait-go").disabled = false; q("#wait-go").classList.remove("hidden");
    dlg.showModal();
    q("#wait-email").focus();
    window.kTrack && kTrack("waitlist_opened", { platform: id });
  }

  document.addEventListener("click", (e) => {
    const b = e.target.closest("[data-waitlist]");
    if (b) open(b.dataset.waitlist);
    if (e.target.closest("[data-close-wait]")) dlg.close();
  });

  q("#wait-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const go = q("#wait-go"), msg = q("#wait-msg");
    go.disabled = true; msg.className = "msg"; msg.textContent = "Adding you…";
    try {
      const r = await fetch("/api/waitlist", { method: "POST", headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ platform, email: q("#wait-email").value, consent: q("#wait-consent").checked,
          website: q("#wait-website").value }) });
      const data = await r.json();
      if (!r.ok) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
      msg.className = "msg good";
      msg.textContent = `You're on the list. We'll email you when Hand-Down Drive for ${names[platform]} is ready.`;
      go.classList.add("hidden");
    } catch (err) {
      msg.className = "msg bad"; msg.textContent = err.message;
      go.disabled = false;
    }
  });
})();
