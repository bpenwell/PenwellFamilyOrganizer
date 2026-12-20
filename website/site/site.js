// Pricing and checkout. Prices come from /api/tiers (backend/tiers.json), so changing a price needs no HTML edit.
// In production checkout is Paddle's overlay (Paddle.js, loaded only when someone buys); locally it's a pretend card page.
const $ = (s) => document.querySelector(s);
const money = (cents, cur) => new Intl.NumberFormat("en-US", { style: "currency", currency: cur.toUpperCase(),
  minimumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

let tiers = [], currency = "usd", chosen = null, viewer = null;

function viewerCard(v) {
  return `
    <div class="tier free">
      <h3>${esc(v.name || "Viewer")}</h3>
      <div class="price">Free</div>
      <div class="once">for everyone with a copy</div>
      <span class="seats">No key needed</span>
      <p>${esc(v.blurb || "")}</p>
      <ul>${(v.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      <a class="btn ghost" href="${esc(v.download_url)}" rel="noopener" data-track="download_clicked" data-track-where="pricing">Download for Windows</a>
    </div>`;
}

function tierCard(t, presale) {
  const was = t.list_price_cents > t.price_cents ? `<span class="was">${esc(money(t.list_price_cents, currency))}</span>` : "";
  return `
    <div class="tier${t.featured ? " featured" : ""}">
      ${t.featured ? '<span class="flag">For the family</span>' : ""}
      <h3>${esc(t.name)}</h3>
      <div class="price">${esc(money(t.price_cents, currency))}${was}</div>
      <div class="once">${presale ? "launch price · once" : "once · no subscription"}</div>
      <span class="seats">${t.seats === 1 ? "1 key" : `${t.seats} keys: you + ${t.invites} family`}</span>
      <p>${esc(t.blurb || "")}</p>
      <ul>${(t.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      <button class="btn${t.featured ? "" : " ghost"}" data-tier="${esc(t.id)}">${presale ? "Pre-order" : "Buy"} ${esc(t.name)}</button>
    </div>`;
}

async function loadTiers() {
  const box = $("#tiers");
  let data;
  try {
    data = await (await fetch("/api/tiers")).json();
  } catch (e) {
    box.innerHTML = '<p class="msg bad">Prices could not load. Refresh the page to try again.</p>';
    return;
  }
  tiers = data.tiers; currency = data.currency; viewer = data.viewer;
  if (!data.presale && $("#presale")) $("#presale").classList.add("hidden");
  box.innerHTML = (viewer ? viewerCard(viewer) : "") + tiers.map((t) => tierCard(t, data.presale)).join("");
  const cheapest = Math.min(...tiers.map((t) => t.price_cents));
  if ($("#receipt-price")) $("#receipt-price").textContent = money(cheapest, currency);
  if ($("#receipt-total") && $("#receipt-drive")) {
    const drive = Number($("#receipt-drive").textContent) * 100;
    $("#receipt-total").textContent = "~" + money(cheapest + drive, currency);
  }
  document.querySelectorAll("[data-viewer]").forEach((a) => { if (viewer) a.href = viewer.download_url; });
  addStructuredData(data);
  watchPricing();
}

// Analytics (analytics.js): pricing seen once per page view, and which questions people open
function watchPricing() {
  const el = $("#pricing");
  if (!el || !window.IntersectionObserver) return;
  const io = new IntersectionObserver((seen) => {
    if (seen.some((s) => s.isIntersecting)) { io.disconnect(); kTrack("pricing_viewed", { presale: !!$("#presale:not(.hidden)") }); }
  }, { threshold: 0.35 });
  io.observe(el);
}
document.querySelectorAll("#faq details").forEach((d) => d.addEventListener("toggle", () => {
  if (d.open) kTrack("faq_opened", { question: d.querySelector("summary").textContent.trim().slice(0, 80) });
}));

// Search engines read these: what Kinshelf is and costs (from the same /api/tiers answer) and the questions below.
function addStructuredData(data) {
  const offers = [];
  if (data.viewer) offers.push({ "@type": "Offer", name: data.viewer.name, price: "0", priceCurrency: data.currency.toUpperCase() });
  for (const t of data.tiers) {
    offers.push({ "@type": "Offer", name: t.name, price: (t.price_cents / 100).toFixed(2), priceCurrency: data.currency.toUpperCase(),
      availability: data.presale ? "https://schema.org/PreOrder" : "https://schema.org/InStock" });
  }
  const faq = [...document.querySelectorAll("#faq details")].map((d) => ({
    "@type": "Question", name: d.querySelector("summary").textContent.trim(),
    acceptedAnswer: { "@type": "Answer", text: d.querySelector("p").textContent.trim() },
  }));
  const blocks = [
    { "@context": "https://schema.org", "@type": "SoftwareApplication", name: "Kinshelf",
      operatingSystem: "Windows 10, Windows 11", applicationCategory: "MultimediaApplication",
      description: document.querySelector('meta[name="description"]').content, offers },
    { "@context": "https://schema.org", "@type": "FAQPage", mainEntity: faq },
  ];
  for (const b of blocks) {
    const el = document.createElement("script");
    el.type = "application/ld+json"; el.textContent = JSON.stringify(b);
    document.head.appendChild(el);
  }
}

function openBuy(id) {
  chosen = tiers.find((t) => t.id === id);
  if (!chosen) return;
  $("#buy-tier").textContent = `${chosen.name} · ${money(chosen.price_cents, currency)} once`;
  $("#buy-msg").textContent = "";
  $("#buy-msg").className = "msg";
  $("#buy-go").disabled = false;
  $("#buy").showModal();
  kTrack("checkout_opened", { tier: chosen.id, value: chosen.price_cents / 100, currency: currency.toUpperCase() });
  $("#buy-email").focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tier]");
  if (b) openBuy(b.dataset.tier);
  if (e.target.closest("[data-close]")) $("#buy").close();
});

let paddleReady = null;
function loadPaddle(p) {
  // Paddle.js comes from Paddle's own CDN, as Paddle requires; it isn't loaded until someone buys
  paddleReady = paddleReady || new Promise((ok, fail) => {
    const s = document.createElement("script");
    s.src = "https://cdn.paddle.com/paddle/v2/paddle.js";
    s.onload = () => {
      if (p.environment === "sandbox") window.Paddle.Environment.set("sandbox");
      window.Paddle.Initialize({ token: p.token });
      ok(window.Paddle);
    };
    s.onerror = () => { paddleReady = null; fail(new Error("The payment page couldn't load. Check your connection and try again.")); };
    document.head.appendChild(s);
  });
  return paddleReady;
}

$("#buy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const go = $("#buy-go"), msg = $("#buy-msg");
  go.disabled = true; msg.className = "msg"; msg.textContent = "Opening payment…";
  try {
    const r = await fetch("/api/checkout", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: chosen.id, email: $("#buy-email").value }) });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
    kTrack("checkout_started", { tier: chosen.id, value: chosen.price_cents / 100, currency: currency.toUpperCase(),
      payments: data.paddle ? "paddle" : data.url ? "redirect" : "other" });
    if (data.paddle) {
      const p = data.paddle;
      const Paddle = await loadPaddle(p);
      $("#buy").close();
      Paddle.Checkout.open({
        items: [{ priceId: p.priceId, quantity: 1 }],
        customer: { email: p.email },
        customData: { order: p.order },
        settings: { displayMode: "overlay", successUrl: p.successUrl },
      });
    } else {
      location.href = data.url;
    }
  } catch (err) {
    msg.className = "msg bad"; msg.textContent = err.message;
    kTrack("checkout_failed", { tier: chosen && chosen.id, error: String(err.message).slice(0, 120) });
    go.disabled = false;
  }
});

loadTiers();
