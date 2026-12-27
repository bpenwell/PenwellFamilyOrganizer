// A key as a gift: gift.html opens one with the code on the card, gift-card.html is the card its buyer prints. The code comes
// after the # in the address, which no server log or count of visits sees.
const $ = (s) => document.querySelector(s);
const code = new URLSearchParams(location.hash.slice(1)).get("code") || "";

async function post(url, body) {
  let r;
  try {
    r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (e) {
    throw new Error("We couldn't reach our website. Check your internet connection and try again.");
  }
  const data = await r.json().catch(() => null);
  if (!r.ok || !data) throw new Error((data && data.error) || "Something went wrong on our side. Please try again in a minute.");
  return data;
}

if ($("#gf-form")) {
  $("#gf-code").value = code;
  $(code ? "#gf-email" : "#gf-code").focus();
  $("#gf-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    const msg = $("#gf-msg"), go = $("#gf-go");
    go.disabled = true; msg.className = "msg"; msg.textContent = "Opening your gift…";
    try {
      const d = await post("/api/gift/open", { code: $("#gf-code").value, email: $("#gf-email").value });
      $("#gf-text").textContent = `We sent your key to ${d.email}, with the steps to use it. It can take a few minutes, so check your spam folder too. Next, get the app on your computer.`;
      $("#gf-form").classList.add("hidden");
      $("#gf-done").classList.remove("hidden");
      $("#gf-title").focus();
    } catch (err) { msg.className = "msg bad"; msg.textContent = err.message; }
    go.disabled = false;
  });
}

if ($("#gc-card")) {
  const words = () => {
    const to = $("#gc-to").value.trim(), note = $("#gc-note").value.trim(), from = $("#gc-from").value.trim();
    $("#gc-title").textContent = to ? `A gift for ${to}` : "A gift for you";
    $("#gc-words").textContent = note;
    $("#gc-words").classList.toggle("blank", !note);   // lines to write on
    $("#gc-by").textContent = from ? `From ${from}` : "";
  };
  for (const id of ["#gc-to", "#gc-note", "#gc-from"]) $(id).addEventListener("input", words);
  $("#gc-print").addEventListener("click", () => print());
  $("#gc-copy").addEventListener("click", async () => {
    const link = `${location.origin}/gift#code=${code}`;
    try { await navigator.clipboard.writeText(link); $("#gc-copied").textContent = "Copied."; }
    catch (e) { $("#gc-copied").textContent = link; }
  });
  (async () => {
    if (!code) { $("#gc-say").textContent = "Open this page with the link in the email we sent when you paid. It has the code for your card."; return; }
    try {
      const g = await post("/api/gift", { code });
      if (g.state !== "ready") {
        $("#gc-say").textContent = g.state === "opened" ? "This gift has been opened, so there's no card to print any more."
          : "This gift was refunded, so its code doesn't work any more.";
        return;
      }
      $("#gc-say").textContent = `Hand-Down Drive ${g.plan}. Nobody has opened it yet, and we haven't written to anyone but you.`;
      $("#gc-what").textContent = "Hand-Down Drive is an app that turns your family's photos into an album on your own computer: by year, by person and by place. "
        + (g.keys > 1 ? `This gift unlocks all of it for you, and for ${g.keys - 1} relatives you choose.` : "This gift unlocks all of it for you.");
      $("#gc-code").textContent = g.code;
      $("#gc-address").textContent = `${location.host}/gift`;
      $("#gc-make").classList.remove("hidden");
      $("#gc-card").classList.remove("hidden");
    } catch (err) { $("#gc-say").textContent = err.message; }
  })();
}
