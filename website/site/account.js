// Account page: sign in, choose a password, invite family. The token lives in sessionStorage only.
const $ = (s) => document.querySelector(s);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
const panels = ["signin", "forgot", "setpw", "acct"];
let token = sessionStorage.getItem("kinshelf-token");
let account = null;

function show(id) { panels.forEach((p) => $("#" + p).classList.toggle("hidden", p !== id)); }
function say(el, text, kind) { el.textContent = text || ""; el.className = "msg" + (kind ? " " + kind : ""); }

async function api(path, body) {
  const opts = { headers: { "Content-Type": "application/json" } };
  if (token) opts.headers.Authorization = "Bearer " + token;
  if (body !== undefined) { opts.method = "POST"; opts.body = JSON.stringify(body); }
  const r = await fetch("/api/" + path, opts);
  const data = await r.json().catch(() => ({}));
  if (r.status === 401 && path !== "login") { signOut(); }
  if (!r.ok) throw new Error(data.error || "Something went wrong");
  return data;
}

function signOut() { token = null; account = null; sessionStorage.removeItem("kinshelf-token"); show("signin"); }
function keep(t) { token = t; sessionStorage.setItem("kinshelf-token", t); }

function render(a) {
  account = a;
  if (a.must_change) { askPassword(true); return; }
  show("acct");
  $("#ac-plan").textContent = a.plan ? a.plan.name : "No plan";
  $("#ac-hello").textContent = a.role === "owner" ? "Your Kinshelf" : "You're on the family plan";
  $("#ac-who").textContent = a.role === "owner"
    ? `Signed in as ${a.email}. Use this email and password in the Kinshelf app.`
    : `Signed in as ${a.email}. ${a.plan ? a.plan.owner + " shared Kinshelf with you." : ""} Use this email and password in the Kinshelf app.`;
  const owner = a.role === "owner";
  $("#ac-owner").classList.toggle("hidden", !owner || !a.invites_allowed);
  if (owner) {
    $("#ac-count").textContent = `(${a.members.length} of ${a.invites_allowed} used)`;
    $("#ac-members").innerHTML = a.members.length ? a.members.map((m) => `
      <li><span>${esc(m.email)} <span class="pill ${m.joined ? "ok" : "wait"}">${m.joined ? "Joined" : "Invited"}</span></span>
      <button class="btn small ghost" data-remove="${esc(m.email)}">Take back</button></li>`).join("")
      : '<li class="fine">Nobody yet.</li>';
    $("#invite").classList.toggle("hidden", a.members.length >= a.invites_allowed);
  }
}

function askPassword(first) {
  show("setpw");
  $("#sp-user").value = account ? account.email : "";
  $("#sp-kicker").textContent = first ? "One more step" : "Change password";
  $("#sp-title").textContent = first ? "Choose your password" : "New password";
  $("#sp-current-box").classList.toggle("hidden", first);
  $("#sp-current").required = !first;
  $("#sp-cancel").classList.toggle("hidden", first);
  say($("#sp-msg"));
}

$("#signin").addEventListener("submit", async (e) => {
  e.preventDefault();
  say($("#si-msg"), "Signing in…");
  try {
    const d = await api("login", { email: $("#si-email").value, password: $("#si-pw").value });
    keep(d.token); $("#si-pw").value = ""; say($("#si-msg")); render(d.account);
  } catch (err) { say($("#si-msg"), err.message, "bad"); }
});

$("#forgot-link").addEventListener("click", (e) => { e.preventDefault(); $("#fg-email").value = $("#si-email").value; show("forgot"); });
document.querySelectorAll("[data-show]").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); show(a.dataset.show); }));

$("#forgot").addEventListener("submit", async (e) => {
  e.preventDefault();
  try {
    await api("password/forgot", { email: $("#fg-email").value });
    say($("#fg-msg"), "If that email has a Kinshelf account, a temporary password is on its way.", "good");
  } catch (err) { say($("#fg-msg"), err.message, "bad"); }
});

$("#setpw").addEventListener("submit", async (e) => {
  e.preventDefault();
  if ($("#sp-new").value !== $("#sp-new2").value) { say($("#sp-msg"), "The two passwords don't match", "bad"); return; }
  try {
    const d = await api("password", { new_password: $("#sp-new").value, current_password: $("#sp-current").value });
    keep(d.token); ["#sp-new", "#sp-new2", "#sp-current"].forEach((s) => ($(s).value = ""));
    render(d.account);
  } catch (err) { say($("#sp-msg"), err.message, "bad"); }
});
$("#sp-cancel").addEventListener("click", (e) => { e.preventDefault(); render(account); });
$("#change-pw").addEventListener("click", (e) => { e.preventDefault(); askPassword(false); });
$("#signout").addEventListener("click", (e) => { e.preventDefault(); signOut(); });

$("#invite").addEventListener("submit", async (e) => {
  e.preventDefault();
  const email = $("#iv-email").value;
  try {
    const a = await api("invites", { email });
    $("#iv-email").value = ""; render(a); say($("#iv-msg"), `Invite sent to ${email}.`, "good");
  } catch (err) { say($("#iv-msg"), err.message, "bad"); }
});

$("#ac-members").addEventListener("click", async (e) => {
  const b = e.target.closest("[data-remove]");
  if (!b) return;
  if (!confirm(`Take back the invite for ${b.dataset.remove}? They won't be able to sign in any more.`)) return;
  try { render(await api("invites/remove", { email: b.dataset.remove })); say($("#iv-msg"), "Invite taken back. That seat is free again.", "good"); }
  catch (err) { say($("#iv-msg"), err.message, "bad"); }
});

(async () => {
  if (!token) { show("signin"); return; }
  try { render(await api("account")); } catch (e) { signOut(); }
})();
