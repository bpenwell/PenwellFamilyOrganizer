"use strict";
// From a button to Stripe's payment page in one press (the owner asked for this). Stripe asks for the email; the key goes there.
// Used by the prices (site.js) and by every <a data-buy> on the home and phone pages. Without this file, or before the prices are here, those are
// ordinary links to the prices, so a button is never dead.
const CHOICE = "handdowndrive-choice";   // the order someone started, kept in this tab until they come back from paying
const START_TIME = 25000;                // ms: then we say that it didn't open

// The ?ref= name of the link that brought them. The payment page's Cancel comes back without it, so it's kept with the choice.
function cameFrom() {
  try { return (window.kRef && kRef()) || (JSON.parse(sessionStorage.getItem(CHOICE)) || {}).ref || ""; } catch (e) { return ""; }
}

// Sends a form and gives back the answer, or throws words a visitor can read (never the browser's own error text).
// `safe` is what to know first when it goes wrong: "Nothing was charged. "
async function post(url, body, safe = "") {
  let r;
  try {
    r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body), signal: AbortSignal.timeout(START_TIME) });
  } catch (e) {
    throw new Error(`We couldn't reach the website. ${safe}Check your internet connection and try again.`);
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok || !Object.keys(data).length) throw new Error(data.error || `Something went wrong on our side. ${safe}Please try again in a minute.`);
  return data;
}

let opening = null;   // the button that was pressed: one order at a time, however often it's pressed
function rest() {
  if (!opening) return;
  const { button, label, slow } = opening;
  clearTimeout(slow);
  button.innerHTML = label;
  button.removeAttribute("aria-disabled");
  opening = null;
}
// What we say about a button goes right under it
function underButton(button) {
  let p = button.nextElementSibling;
  if (!p || !p.classList.contains("buy-msg")) {
    p = document.createElement("p");
    p.setAttribute("role", "status");
    button.after(p);
  }
  p.className = "msg buy-msg";
  p.textContent = "";
  return p;
}

// `order`: {tier, drive, gift} as ids, `cents` what it costs without tax, `ends` when a price for a while is over (seconds)
async function startOrder(button, order, cents, currency, ends) {
  if (opening) return;
  if (ends && Date.now() / 1000 >= ends) { location.reload(); return; }   // left open since before the price went back up
  const said = underButton(button), { tier, drive = null, gift = false } = order;
  opening = { button, label: button.innerHTML, slow: setTimeout(() => { said.textContent = "Still opening. It can take a few seconds."; }, 4000) };
  button.style.minWidth = button.offsetWidth + "px";   // the button keeps its size while it says something else
  button.setAttribute("aria-disabled", "true");
  button.textContent = "Opening payment…";
  const about = { tier, drive, gift, value: cents / 100, currency: currency.toUpperCase() };
  window.kTrack("checkout_opened", about);
  try {
    const ref = cameFrom();
    const data = await post("/api/checkout", { tier, drive, ref, gift }, "Nothing was charged. ");
    try { sessionStorage.setItem(CHOICE, JSON.stringify({ drive, tier, ref, gift })); } catch (e) { /* no storage: nothing to come back to */ }
    window.kTrack("checkout_started", { ...about, payments: data.url.startsWith("https://checkout.stripe.com") ? "stripe" : "mock" });
    location.href = data.url;   // Stripe's checkout page (locally: the pretend card page). The button waits until this page is gone
  } catch (err) {
    rest();
    said.className = "msg bad buy-msg"; said.textContent = err.message;
    window.kTrack("checkout_failed", { tier, drive, error: String(err.message).slice(0, 120) });
  }
}
// Back from Stripe's page: the browser may bring this page back as it was left, with the button still waiting.
window.addEventListener("pageshow", (e) => {
  if (!e.persisted) return;
  rest();
  document.querySelectorAll(".buy-msg").forEach((p) => { p.textContent = ""; });
});

// The home and phone pages: "Get the full app" sells the key that gives the most for the lowest price, and the line with it says which one that is.
async function readyToBuy(links) {
  const data = await fetch("/api/tiers").then((r) => r.json());
  if (data.sales_open !== true) return;
  const price = (cents) => "$" + (cents % 100 ? (cents / 100).toFixed(2) : cents / 100);
  const t = data.tiers.reduce((a, b) => (b.price_cents < a.price_cents || (b.price_cents === a.price_cents && b.seats > a.seats) ? b : a));
  const what = `The full app for ${t.seats === 1 ? `1 person, on ${t.pcs} computers` : `${t.seats} people: you and ${t.invites} relatives`}.`;
  document.querySelectorAll("[data-key-what]").forEach((p) => {
    p.textContent = what + (t.deal ? ` ${price(t.price_cents)} through ${t.deal.last_day}, then ${price(t.deal.then_cents)}.` : "");
  });
  document.querySelectorAll("[data-price]").forEach((x) => { x.textContent = price(t.price_cents); });
  for (const a of links) a.addEventListener("click", (e) => {
    if (e.ctrlKey || e.metaKey || e.shiftKey || e.altKey) return;   // a new tab: the prices
    e.preventDefault();
    startOrder(a, { tier: t.id }, t.price_cents, data.currency, t.deal && t.deal.ends);
  });
}
{
  const links = document.querySelectorAll("a[data-buy]");
  if (links.length) readyToBuy(links).catch(() => { /* they stay links to the prices */ });
}
