// Keys page: opened from an emailed link (#link=...), which is swapped for a session kept in sessionStorage.
// Shows your licence keys and, for the buyer, sends and takes back family keys. No passwords anywhere.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
let token = sessionStorage.getItem("handdowndrive-token");

function show(id) { ["ask", "acct"].forEach((p) => $("#" + p).classList.toggle("hidden", p !== id)); }
function say(el, text, kind) { el.textContent = text || ""; el.className = "msg" + (kind ? " " + kind : ""); }

async function api(path, body) {
  const opts = { headers: { "Content-Type": "application/json" } };
  if (token) opts.headers.Authorization = "Bearer " + token;
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  const r = await fetch("/api/" + path, opts);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "session") close("Your page timed out. Ask for a new link below.");
  if (!r.ok) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
  return data;
}

function close(why) {
  token = null; sessionStorage.removeItem("handdowndrive-token");
  say($("#ask-expired"), why || "", why ? "bad" : "");
  show("ask");
}

function render(a) {
  show("acct");
  const owner = a.role === "owner";
  $("#ac-plan").textContent = a.plan ? `Hand-Down Drive ${a.plan.name}` : "No plan";
  $("#ac-hello").textContent = owner ? "Your Hand-Down Drive keys" : "Your key from the family";
  $("#ac-who").textContent = owner
    ? `For ${a.email}. Each key works on ${a.plan ? a.plan.pcs : 2} of your computers.`
    : `For ${a.email}. ${a.plan ? a.plan.owner + " sent you this key." : ""}`;
  $("#ac-presale").classList.toggle("hidden", !a.presale);
  const keys = a.keys.filter((k) => !k.revoked);
  $("#ac-keys").innerHTML = keys.length ? keys.map((k, i) => `
      <label>${esc(k.tier)} key · ${esc(k.issued)}</label>
      <div class="keybox" id="key-${i}">${esc(k.key)}</div>
      <div class="keyrow"><button class="btn small" data-copy="key-${i}" data-track="key_copied" data-track-tier="${esc(k.tier)}">Copy key</button><span class="fine" id="copied-${i}" role="status"></span></div>`).join("")
    : '<p class="fine">No keys on this email yet.</p>';
  $("#ac-owner").classList.toggle("hidden", !owner || !a.invites_allowed);
  if (owner && a.invites_allowed) {
    $("#ac-count").textContent = `(${a.members.length} of ${a.invites_allowed} sent)`;
    $("#ac-members").innerHTML = a.members.length ? a.members.map((m) => `
      <li><span>${esc(m.email)}</span>
      <span style="display:flex; gap:8px"><button class="btn small ghost" data-resend="${esc(m.email)}">Send again</button>
      <button class="btn small ghost" data-remove="${esc(m.email)}">Take back</button></span></li>`).join("")
      : '<li class="fine">No family keys sent yet.</li>';
    $("#invite").classList.toggle("hidden", a.members.length >= a.invites_allowed);
  }
}

$("#ask").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("link", { email: $("#ask-email").value });
    say($("#ask-msg"), "If that email has a Hand-Down Drive key, a link is on its way. Check spam too; it can take a few minutes.", "good");
    if (location.port) $("#ask-msg").innerHTML += ' Local test: see the <a href="/dev-inbox.html">mock mailbox</a>.';
  } catch (err) { say($("#ask-msg"), err.message, "bad"); }
});

document.addEventListener("click", async (e) => {
  const copy = e.target.closest("[data-copy]");
  if (copy) {
    const n = copy.dataset.copy.split("-")[1];
    try { await navigator.clipboard.writeText($("#" + copy.dataset.copy).textContent); $("#copied-" + n).textContent = "Copied."; }
    catch (err) { $("#copied-" + n).textContent = "Select the key and copy it with Ctrl+C."; }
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

$("#invite").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("#iv-email").value;
  try {
    const a = await api("invites", { email });
    $("#iv-email").value = ""; render(a); say($("#iv-msg"), `Key sent to ${email}.`, "good");
  } catch (err) { say($("#iv-msg"), err.message, "bad"); }
});

$("#signout").addEventListener("click", (e) => { e.preventDefault(); close(); });
$("#signout-all").addEventListener("click", async (e) => {
  e.preventDefault();
  if (!confirm("Every link we've emailed you, and this page on any other device, will stop working. Continue?")) return;
  try { await api("signout", {}); } catch (err) { /* closing anyway */ }
  close("Signed out everywhere. Ask for a new link any time.");
});

(async () => {
  const link = new URLSearchParams(location.hash.slice(1)).get("link");
  if (link) {
    history.replaceState(null, "", location.pathname);   // keep the link out of history and bookmarks
    try {
      const d = await api("session", { link });
      token = d.token; sessionStorage.setItem("handdowndrive-token", token);
      render(d.account);
    } catch (err) { close(err.message); }
    return;
  }
  if (!token) { show("ask"); return; }
  try { render(await api("account")); } catch (e) { close(); }
})();
