// The link in the email somebody gets when they sign in to the app (accounts.py). The app waits meanwhile and opens by itself.
// Opening this page does nothing yet: mail programs open links by themselves, so a person has to press the button.
const $ = (s) => document.querySelector(s);
const token = new URLSearchParams(location.hash.slice(1)).get("t") || "";   // after the #, where no server log sees it

async function post(path, body) {
  let r;
  try { r = await fetch("/api/signin/" + path, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ token, ...body }) }); }
  catch (e) { throw Object.assign(new Error("We couldn't reach our website. Check your internet connection and try again."), { retry: true }); }
  const data = await r.json().catch(() => null);
  if (!r.ok || !data) throw Object.assign(new Error((data && data.error) || "Something went wrong on our side. Please try again in a minute."), { retry: r.status >= 500 });
  return data;
}

function show(title, text, ask) {
  $("#si-title").textContent = title; $("#si-text").textContent = text;
  $("#si-ask").classList.toggle("hidden", !ask); $("#si-retry").classList.add("hidden"); $("#si-msg").textContent = "";
}
function draw(d) {
  if (d.state === "yes") show("You're signed in", "Go back to Hand-Down Drive on your computer. It opens by itself in a few seconds, and you can close this page.");
  else if (d.state === "no") show("Nobody was signed in", "Thank you. You don't need to do anything else.");
  else {
    const min = Math.round((d.ago || 0) / 60);
    show("Sign in to Hand-Down Drive?", `Someone typed ${d.email} in the app ${min < 2 ? "just now" : min < 90 ? `${min} minutes ago` : `${Math.round(min / 60)} hours ago`}. Was that you?`, true);
  }
}

async function look() {
  if (!token) { show("Open the link in the email", "This page needs the link we emailed you. In the app, type your email and press Email me a link."); return; }
  try { draw(await post("look", {})); } catch (e) { show("That didn't work", e.message); $("#si-retry").classList.toggle("hidden", !e.retry); }
}
async function answer(yes) {
  $("#si-yes").disabled = $("#si-no").disabled = true;
  try { draw(await post("answer", { yes })); $("#si-title").focus(); } catch (e) { $("#si-msg").textContent = e.message; }
  $("#si-yes").disabled = $("#si-no").disabled = false;
}
$("#si-yes").addEventListener("click", () => answer(true));
$("#si-no").addEventListener("click", () => answer(false));
$("#si-retry button").addEventListener("click", look);
window.addEventListener("hashchange", () => location.reload());
look();
