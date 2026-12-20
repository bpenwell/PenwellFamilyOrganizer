// Pricing and checkout. Prices come from /api/tiers (backend/tiers.json), so changing a price needs no HTML edit.
const $ = (s) => document.querySelector(s);
const money = (cents, cur) => new Intl.NumberFormat("en-US", { style: "currency", currency: cur.toUpperCase(),
  minimumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let tiers = [], currency = "usd", chosen = null;

async function loadTiers() {
  const box = $("#tiers");
  try {
    const r = await fetch("/api/tiers");
    const data = await r.json();
    tiers = data.tiers; currency = data.currency;
  } catch (e) {
    box.innerHTML = '<p class="msg bad">Prices could not load. Refresh the page to try again.</p>';
    return;
  }
  box.innerHTML = tiers.map((t) => `
    <div class="tier${t.featured ? " featured" : ""}">
      ${t.featured ? '<span class="flag">Most families</span>' : ""}
      <h3>${esc(t.name)}</h3>
      <div class="price">${esc(money(t.price_cents, currency))}</div>
      <div class="once">once · no subscription</div>
      <span class="seats">${t.seats === 1 ? "1 person" : `You + ${t.invites} invites`}</span>
      <p>${esc(t.blurb || "")}</p>
      <ul>${(t.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      <button class="btn${t.featured ? "" : " ghost"}" data-tier="${esc(t.id)}">Buy ${esc(t.name)}</button>
    </div>`).join("");
  const cheapest = Math.min(...tiers.map((t) => t.price_cents));
  if ($("#receipt-price")) $("#receipt-price").textContent = "from " + money(cheapest, currency);
}

function openBuy(id) {
  chosen = tiers.find((t) => t.id === id);
  if (!chosen) return;
  $("#buy-tier").textContent = `${chosen.name} · ${money(chosen.price_cents, currency)} once`;
  $("#buy-msg").textContent = "";
  $("#buy-msg").className = "msg";
  $("#buy").showModal();
  $("#buy-email").focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tier]");
  if (b) openBuy(b.dataset.tier);
  if (e.target.closest("[data-close]")) $("#buy").close();
});

$("#buy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const go = $("#buy-go"), msg = $("#buy-msg");
  go.disabled = true; msg.className = "msg"; msg.textContent = "Opening payment…";
  try {
    const r = await fetch("/api/checkout", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: chosen.id, email: $("#buy-email").value }) });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || "Something went wrong");
    location.href = data.url;
  } catch (err) {
    msg.className = "msg bad"; msg.textContent = err.message;
    go.disabled = false;
  }
});

loadTiers();
