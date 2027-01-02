// Keys page: opened from an emailed link (#link=...), which is swapped for a session kept in sessionStorage.
// Shows your licence keys and, for the buyer, sends and takes back family keys. No passwords anywhere.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let upgrade = null;   // moving a Personal key to Family, when there is one to move
const money = (cents) => "$" + (cents / 100).toFixed(2).replace(".00", "");
let asking = null;   // a request to unlock a drive, waiting for an answer
let token = sessionStorage.getItem("handdowndrive-token");

function show(id) { ["ask", "acct"].forEach((p) => $("#" + p).classList.toggle("hidden", p !== id)); }
function say(el, text, kind) { el.textContent = text || ""; el.className = "msg" + (kind ? " " + kind : ""); }

async function api(path, body) {
  const opts = { headers: { "Content-Type": "application/json" } };
  if (token) opts.headers.Authorization = "Bearer " + token;
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  let r;
  try { r = await fetch("/api/" + path, opts); }
  catch (e) { throw Object.assign(new Error("We couldn't reach our website. Check your internet connection and try again."), { retry: true }); }
  const data = await r.json().catch(() => null);
  if (r.status === 401 && path !== "session") close("Your page timed out. Ask for a new link below.");
  if (!r.ok || !data) {   // no answer we can read: an error page from in front of our server
    throw Object.assign(new Error((data && data.error) || "Something went wrong on our side. Please try again in a minute."),
      { retry: !data || r.status >= 500 });
  }
  return data;
}

function close(why, kind) {
  token = null; sessionStorage.removeItem("handdowndrive-token");
  say($("#ask-expired"), why || "", why ? kind || "bad" : "");
  say($("#ask-msg"), "");
  show("ask");
}

// "2026-12-22" -> "December 22, 2026"
function niceDate(d) {
  const [y, m, day] = String(d).split("-").map(Number);
  return y && m && day ? new Date(y, m - 1, day).toLocaleDateString("en-US", { year: "numeric", month: "long", day: "numeric" }) : d;
}

// The keys themselves stay off the page until "Show my key" is pressed; Copy works without showing one.
let keys = [];
function showKey(n, on) {
  const box = $("#key-" + n), b = $(`[data-show="${n}"]`);
  box.textContent = on ? keys[n].key : "";
  box.classList.toggle("hidden", !on);
  b.textContent = on ? "Hide my key" : "Show my key";
  b.setAttribute("aria-expanded", String(on));
}

// Browsers that refuse the clipboard get the key shown and selected, ready for Ctrl+C.
async function copyKey(n) {
  try { await navigator.clipboard.writeText(keys[n].key); return true; } catch (err) { showKey(n, true); }
  const box = $("#key-" + n);
  const range = document.createRange();
  range.selectNodeContents(box);
  const sel = getSelection();
  sel.removeAllRanges(); sel.addRange(range);
  try { return document.execCommand("copy"); } catch (e) { return false; }
}

// a computer has no name here, only when it was first and last used
const computer = (c, i) => {
  const day = (t) => new Date(t * 1000).toLocaleDateString("en-US", { month: "long", day: "numeric", year: "numeric" });
  return `<b>Computer ${i + 1}</b><br><span class="fine">Added ${day(c.since)} · last used ${day(c.seen)}</span>`;
};

function render(a) {
  show("acct");
  const owner = a.role === "owner", free = a.role === "free";
  $("#ac-plan").textContent = a.plan ? `Hand-Down Drive ${a.plan.name}` : free ? "Free version" : "No key on this email";
  $("#ac-hello").textContent = free ? "Your free account" : owner ? "Your Hand-Down Drive keys" : "Your key from the family";
  $("#ac-who").textContent = owner
    ? `For ${a.email}.${a.plan ? ` Each key works on ${a.plan.pcs} computers, with any drives and any photos.` : ""}`
    : `For ${a.email}. ${a.plan ? `${a.plan.owner} sent you this key. It works on ${a.plan.pcs} of your computers, with any drives and any photos.` : ""}`;
  $("#ac-free").classList.toggle("hidden", !free);
  asking = a.asking || null;
  let noSeat = false;
  $("#ac-asking").classList.toggle("hidden", !asking);
  if (asking) {
    const me = asking.who === a.email, left = (a.invites_allowed || 0) - (a.members || []).length;
    const when = asking.ago < 90 ? "just now" : `${Math.round(asking.ago / 60)} minutes ago`;
    $("#as-title").textContent = me ? "Unlock Hand-Down Drive?" : `Unlock Hand-Down Drive for ${asking.who}?`;
    $("#as-text").textContent = me ? `Someone typed ${a.email} in the app ${when}. If that was you, ${asking.full ? "select a computer below" : "press Approve"}.`
      : `They asked ${when}. ` + (asking.seat ? "They already have a key from you, so this uses no new one."
        : left > 0 ? `This gives them one of your ${left} remaining family keys.`
          : a.invites_allowed ? "All your family keys are in use. Take one back below first."
            : "Your plan has no key to give. They can still look through their copy of the drive free.");
    noSeat = !me && !asking.seat && left <= 0;
    $("#as-yes").disabled = noSeat;
    $("#as-yes").classList.toggle("hidden", !!asking.full);
    $("#as-full").innerHTML = asking.full ? `
      <p>${me ? "Your" : "Their"} key is already on ${asking.full.length} computer${asking.full.length === 1 ? "" : "s"}. Select the one to replace; it goes back to the free version.</p>
      <ul class="members">${asking.full.map((c, i) => `<li><span>${computer(c, i)}</span>
        <button type="button" class="btn small" data-replace="${esc(c.id)}" aria-label="Replace computer ${i + 1}">Replace</button></li>`).join("")}</ul>
      ${owner && a.plan && !a.invites_allowed ? '<p class="fine">Is it for someone else in your family? The Family plan has a key for each person.</p>' : ""}` : "";
  }
  keys = a.keys.filter((k) => !k.revoked);
  $("#ac-presale").classList.toggle("hidden", !a.presale || !keys.length || !!asking);
  $("#ac-email").textContent = a.email;
  // one question at a time: the rest of the page comes back once it's answered
  $("#ac-keys").classList.toggle("hidden", !!asking || free);
  $("#ac-how").classList.toggle("hidden", !keys.length || !!asking);
  $("#ac-keys").innerHTML = keys.length ? keys.map((k, i) => `
      <p class="label">${esc(k.tier)} key · ${esc(niceDate(k.issued))}</p>
      <div class="keyrow"><button class="btn small ghost" data-show="${i}" aria-expanded="false" aria-controls="key-${i}">Show my key</button>
      <button class="btn small" data-copy="${i}" data-track="key_copied" data-track-tier="${esc(k.tier)}">Copy my key</button><span class="fine" id="copied-${i}" role="status"></span></div>
      <div class="keybox hidden" id="key-${i}" tabindex="0" role="textbox" aria-readonly="true" aria-label="Your ${esc(k.tier)} key"></div>
      <p class="fine">Used on ${k.computers.length} of ${k.pcs} computers</p>
      ${k.computers.length ? `<ul class="members">${k.computers.map((c, n) => `<li><span>${computer(c, n)}</span>
        <button type="button" class="btn small ghost" data-off="${esc(c.id)}" data-key="${esc(k.id)}" aria-label="Take computer ${n + 1} off this key">Take off</button></li>`).join("")}</ul>` : ""}`).join("")
    : '<p class="fine">There is no working key on this email. A refunded key stops working.</p>';
  // someone waiting for a key this plan can't give is the moment to offer more keys, beside the question
  upgrade = a.upgrade || null;
  $("#ac-upgrade").classList.toggle("hidden", !upgrade || (!!asking && !noSeat && !asking.full));
  if (upgrade) {
    const free = !upgrade.price_cents;   // while a launch price makes both plans cost the same
    $("#up-text").textContent = (free ? `${upgrade.name} costs the same as ${upgrade.from} through ${upgrade.last_day}, so moving is free. Your key` : `Pay the ${money(upgrade.price_cents)} difference and your key`)
      + ` becomes a ${upgrade.name} key, with ${upgrade.keys} more keys to send. Your own key keeps working.`;
    $("#up-go").textContent = `Move to ${upgrade.name} for ${free ? "free" : money(upgrade.price_cents)}`;
  }
  $("#ac-owner").classList.toggle("hidden", !owner || !a.invites_allowed || (!!asking && !noSeat));
  if (owner && a.invites_allowed) {
    $("#ac-count").textContent = `(${a.members.length} of ${a.invites_allowed} sent)`;
    $("#ac-members").innerHTML = a.members.length ? a.members.map((m) => `
      <li><span>${esc(m.email)}</span>
      <span style="display:flex; gap:8px"><button class="btn small ghost" data-resend="${esc(m.email)}" aria-label="Send ${esc(m.email)} their key again">Send again</button>
      <button class="btn small ghost" data-remove="${esc(m.email)}" aria-label="Take back the key from ${esc(m.email)}">Take back</button></span></li>`).join("")
      : '<li class="fine">No family keys sent yet.</li>';
    $("#invite").classList.toggle("hidden", a.members.length >= a.invites_allowed);
  }
}

$("#ask").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("link", { email: $("#ask-email").value });
    say($("#ask-msg"), "A link is on its way to that email. Check spam too; it can take a few minutes.", "good");
    if (location.port) $("#ask-msg").innerHTML += ' Local test: see the <a href="/dev-inbox.html">mock mailbox</a>.';
  } catch (err) { say($("#ask-msg"), err.message, "bad"); }
});

document.addEventListener("click", async (e) => {
  const show = e.target.closest("[data-show]");
  if (show) showKey(show.dataset.show, show.getAttribute("aria-expanded") !== "true");
  const copy = e.target.closest("[data-copy]");
  if (copy) {
    const n = copy.dataset.copy;
    $("#copied-" + n).textContent = await copyKey(n) ? "Copied. Now paste it into Hand-Down Drive."
      : "The key is selected. Press Ctrl and C to copy it.";
  }
  const swap = e.target.closest("[data-replace]");
  if (swap) answer(true, swap.dataset.replace);
  const off = e.target.closest("[data-off]");
  if (off) {
    if (!confirm("Take this computer off your key? It goes back to the free version, and your key can be used on another one. You can do this 3 times a year.")) return;
    try { render(await api("computers/remove", { key: off.dataset.key, computer: off.dataset.off })); say($("#as-msg"), "Done. You can use your key on another computer now.", "good"); }
    catch (err) { say($("#as-msg"), err.message, "bad"); }
  }
  const resend = e.target.closest("[data-resend]");
  if (resend) {
    try { render(await api("invites/resend", { email: resend.dataset.resend })); say($("#iv-msg"), `Sent ${resend.dataset.resend} their key again.`, "good"); }
    catch (err) { say($("#iv-msg"), err.message, "bad"); }
  }
  const remove = e.target.closest("[data-remove]");
  if (remove) {
    if (!confirm(`Take back the key you sent ${remove.dataset.remove}? It stops working and you can send it to someone else.`)) return;
    try { render(await api("invites/remove", { email: remove.dataset.remove })); say($("#iv-msg"), "Key taken back. You can send it to someone else.", "good"); }
    catch (err) { say($("#iv-msg"), err.message, "bad"); }
  }
});

let answered = false;
async function answer(yes, replace) {
  if (answered || !asking) return;
  answered = true; say($("#as-msg"), yes ? "Unlocking…" : "Saving…");
  try {
    render(await api("unlock/answer", { yes, at: asking.at, replace }));
    say($("#as-msg"), yes ? "Approved. Go back to Hand-Down Drive: it unlocks by itself in a few seconds." : "OK, nothing was unlocked.", "good");
  } catch (err) { say($("#as-msg"), err.message, "bad"); }
  answered = false;
}
$("#as-yes").addEventListener("click", () => answer(true));
$("#as-no").addEventListener("click", () => answer(false));

$("#invite").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("#iv-email").value.trim(), go = e.target.querySelector("button");
  go.disabled = true; say($("#iv-msg"), "Sending…");
  try {
    const a = await api("invites", { email });
    $("#iv-email").value = ""; render(a); say($("#iv-msg"), `Key sent to ${email}.`, "good");
  } catch (err) { say($("#iv-msg"), err.message, "bad"); }
  go.disabled = false;
});

$("#up-go").addEventListener("click", async (e) => {
  const go = e.currentTarget;
  const { name, price_cents } = upgrade;
  go.disabled = true; say($("#up-msg"), price_cents ? "Opening the payment page…" : "Moving your key…");
  try {
    const { url, moved } = await api("upgrade", { price_cents });
    if (moved) {
      await open();
      say($("#up-msg"), ""); go.disabled = false;
      say($("#iv-msg"), `You have ${name} now. Type a relative's email above to send them a key.`, "good");
      return;
    }
    kTrack("checkout_started", { tier: "family", upgrade: true, value: price_cents / 100, currency: "USD" });
    location.href = url;
  } catch (err) { say($("#up-msg"), err.message, "bad"); go.disabled = false; }
});
// Back from the payment page: the browser may show this page as it was left
window.addEventListener("pageshow", (e) => { if (e.persisted) { $("#up-go").disabled = false; say($("#up-msg"), ""); if (token) open(); } });

$("#signout").addEventListener("click", () => close("Signed out on this computer. Ask for a new link any time.", "good"));
$("#signout-all").addEventListener("click", async () => {
  if (!confirm("Every link we've emailed you, and this page on any other device, will stop working. Continue?")) return;
  try { await api("signout", {}); } catch (err) {   // don't say it's done when it isn't
    if (token) say($("#iv-msg"), err.message, "bad");
    return;
  }
  close("Signed out everywhere. Ask for a new link any time.", "good");
});

// The keys page couldn't be read this time (offline, or our side): offer the same again, keeping the emailed link.
function offerRetry(err, link) {
  if (!err.retry) return;
  const b = document.createElement("button");
  b.type = "button"; b.className = "linkish"; b.textContent = "Try again";
  b.addEventListener("click", () => { say($("#ask-expired"), "Opening your keys…"); open(link); });
  $("#ask-expired").append(" ", b);
}

async function open(again) {
  const link = again || new URLSearchParams(location.hash.slice(1)).get("link");
  if (link) {
    history.replaceState(null, "", location.pathname);   // keep the link out of history and bookmarks
    try {
      const d = await api("session", { link });
      token = d.token; sessionStorage.setItem("handdowndrive-token", token);
      render(d.account);
    } catch (err) { close(err.message); offerRetry(err, link); }
    return;
  }
  if (!token) { show("ask"); return; }
  try { render(await api("account")); }
  catch (e) { if (token) { show("ask"); say($("#ask-expired"), e.message, "bad"); offerRetry(e); } }   // no session left: api() already said why
}
open();
// a second emailed link pasted into this same tab only changes the #part, which doesn't reload the page
window.addEventListener("hashchange", () => { if (location.hash.includes("link=")) open(); });
