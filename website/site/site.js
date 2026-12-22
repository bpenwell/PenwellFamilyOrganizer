// Pricing and checkout. Prices come from /api/tiers (backend/tiers.json), so changing a price needs no HTML edit.
// In production checkout is Stripe's own hosted page (no Stripe script on this site); locally it's a pretend card page.
const $ = (s) => document.querySelector(s);
const money = (cents, cur) => new Intl.NumberFormat("en-US", { style: "currency", currency: cur.toUpperCase(),
  minimumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Until tiers.json says "sales_open": true the page only takes waitlist sign-ups (waitlist.js). The HTML starts that way;
// .on-sale on <html> swaps every .when-wait part for its .when-sale one (styles.css).
let selling = false;
let tiers = [], currency = "usd", chosen = null, viewer = null, shop = null, chosenDrive = null;

function waitButton(cls, want, name) {
  return `<button class="btn ${cls}" type="button" data-waitlist="windows" data-want="${esc(want)}" data-want-name="${esc(name)}">Join the waitlist</button>`;
}

function viewerCard(v) {
  return `
    <div class="tier free">
      <h3>${esc(v.name || "Viewer")}</h3>
      <div class="price">Free</div>
      <div class="once">for everyone with a copy</div>
      <span class="seats">No key needed</span>
      <p>${esc(v.blurb || "")}</p>
      <ul>${(v.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      ${selling ? `<a class="btn ghost" href="${esc(v.download_url)}" rel="noopener" data-track="download_clicked" data-track-where="pricing">Download for Windows</a>`
    : waitButton("ghost", "viewer", v.name || "Viewer")}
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
      ${selling ? `<button class="btn${t.featured ? "" : " ghost"}" data-tier="${esc(t.id)}">${presale ? "Pre-order" : "Buy"} ${esc(t.name)}</button>`
    : waitButton(t.featured ? "" : "ghost", t.id, t.name)}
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
  selling = data.sales_open === true;
  document.documentElement.classList.toggle("on-sale", selling);
  tiers = data.tiers; currency = data.currency; viewer = data.viewer; shop = data.drives;
  showDrives(data);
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
    if (seen.some((s) => s.isIntersecting)) { io.disconnect(); kTrack("pricing_viewed", { presale: selling && !!$("#presale:not(.hidden)"), waitlist: !selling }); }
  }, { threshold: 0.35 });
  io.observe(el);
}
document.querySelectorAll("#faq details").forEach((d) => d.addEventListener("toggle", () => {
  if (d.open) kTrack("faq_opened", { question: d.querySelector("summary").textContent.trim().slice(0, 80) });
}));

// Search engines read these: what Hand-Down Drive is and costs (from the same /api/tiers answer) and the questions below.
function addStructuredData(data) {
  const offers = [];
  if (data.viewer) offers.push({ "@type": "Offer", name: data.viewer.name, price: "0", priceCurrency: data.currency.toUpperCase() });
  for (const t of data.tiers) {
    offers.push({ "@type": "Offer", name: t.name, price: (t.price_cents / 100).toFixed(2), priceCurrency: data.currency.toUpperCase(),
      availability: data.presale ? "https://schema.org/PreOrder" : "https://schema.org/InStock" });
  }
  for (const d of (data.drives && data.drives.options) || []) {
    offers.push({ "@type": "Offer", name: `Hand-Down Drive ${d.name}`, price: (d.price_cents / 100).toFixed(2),
      priceCurrency: data.currency.toUpperCase(), availability: "https://schema.org/InStock" });
  }
  const faq = [...document.querySelectorAll(`#faq details:not(.${selling ? "when-wait" : "when-sale"})`)].map((d) => ({
    "@type": "Question", name: d.querySelector("summary").textContent.trim(),
    acceptedAnswer: { "@type": "Answer", text: d.querySelector("p").textContent.trim() },
  }));
  const blocks = [
    { "@context": "https://schema.org", "@type": "SoftwareApplication", name: "Hand-Down Drive",
      operatingSystem: "Windows 10, Windows 11", applicationCategory: "MultimediaApplication",
      description: document.querySelector('meta[name="description"]').content,
      ...(selling ? { offers } : {}) },   // nothing is for sale before launch, so no offers in search results
    { "@context": "https://schema.org", "@type": "FAQPage", mainEntity: faq },
  ];
  for (const b of blocks) {
    const el = document.createElement("script");
    el.type = "application/ld+json"; el.textContent = JSON.stringify(b);
    document.head.appendChild(el);
  }
}

// Drives we set up and ship (tiers.json "drives"): each card picks the software that goes with it.
function drivePrice(d, tierId) {
  const t = tiers.find((x) => x.id === tierId);
  return d.price_cents + (t ? t.price_cents - (shop.bundle_discount_cents || 0) : 0) + (shop.shipping_cents || 0);
}

function driveCard(d) {
  const opts = [`<option value="">Free Viewer only (add a key any time)</option>`]
    .concat(tiers.map((t) => `<option value="${esc(t.id)}">With a ${esc(t.name)} key: +${esc(money(t.price_cents - (shop.bundle_discount_cents || 0), currency))}</option>`));
  return `
    <div class="tier drive${d.featured ? " featured" : ""}" data-drive-card="${esc(d.id)}">
      ${d.featured ? '<span class="flag">Room to grow</span>' : ""}
      <h3>${esc(d.name)}</h3>
      <div class="price" data-drive-price>${esc(money(drivePrice(d, ""), currency))}</div>
      <div class="once">${shop.shipping_cents ? "plus shipping" : "free shipping"} · once</div>
      <span class="seats">${esc(d.holds || d.capacity)}</span>
      <ul>${(d.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      <label class="drive-sw">Software on it
        <select data-drive-tier aria-label="Software on the ${esc(d.name)}">${opts.join("")}</select></label>
      ${selling ? `<button class="btn${d.featured ? "" : " ghost"}" data-drive="${esc(d.id)}">Order the ${esc(d.capacity)} drive</button>`
    : waitButton(d.featured ? "" : "ghost", d.id, d.name)}
    </div>`;
}

function showDrives(data) {
  const box = $("#drive-cards");
  if (!box) return;
  if (!shop || !(shop.options || []).length) { $("#drives").classList.add("hidden"); return; }
  if (shop.blurb && $("#drives-blurb")) $("#drives-blurb").textContent = shop.blurb;
  box.innerHTML = shop.options.map(driveCard).join("");
  const places = (shop.ship_to || []).join(", ");
  if ($("#drives-fine")) {
    $("#drives-fine").textContent = `${shop.ships_in || "Ships in a few business days"}${places ? ` · ships to ${places === "US" ? "the US" : places}` : ""}`
      + ` · 30-day returns · a drive with a key saves ${money(shop.bundle_discount_cents || 0, currency)}`;
  }
  box.addEventListener("change", (e) => {
    const card = e.target.closest("[data-drive-card]");
    if (!card) return;
    const d = shop.options.find((x) => x.id === card.dataset.driveCard);
    card.querySelector("[data-drive-price]").textContent = money(drivePrice(d, e.target.value), currency);
  });
}

function openBuy(id, driveId) {
  chosen = id ? tiers.find((t) => t.id === id) : null;
  chosenDrive = driveId && shop ? shop.options.find((d) => d.id === driveId) : null;
  if (!chosen && !chosenDrive) return;
  const cents = chosenDrive ? drivePrice(chosenDrive, chosen ? chosen.id : "") : chosen.price_cents;
  const what = [chosenDrive && chosenDrive.name, chosen && `${chosen.name} key`].filter(Boolean).join(" + ");
  $("#buy-tier").textContent = `${what} · ${money(cents, currency)} once`;
  $("#buy-note").textContent = chosenDrive
    ? (chosen ? "We'll email the key right after payment, and the tracking number when the drive ships. Stripe asks for the shipping address."
      : "We'll email you when the drive ships. Stripe asks for the shipping address.")
    : "We'll email your product key to this address after payment. You can change it at checkout.";
  $("#buy-msg").textContent = "";
  $("#buy-msg").className = "msg";
  $("#buy-go").disabled = false;
  $("#buy").showModal();
  kTrack("checkout_opened", { tier: chosen ? chosen.id : null, drive: chosenDrive ? chosenDrive.id : null, value: cents / 100, currency: currency.toUpperCase() });
  $("#buy-email").focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-tier]");
  if (b) openBuy(b.dataset.tier);
  const dv = e.target.closest("[data-drive]");
  if (dv) openBuy(dv.closest("[data-drive-card]").querySelector("[data-drive-tier]").value || null, dv.dataset.drive);
  if (e.target.closest("[data-close]")) $("#buy").close();
});

$("#buy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const go = $("#buy-go"), msg = $("#buy-msg");
  go.disabled = true; msg.className = "msg"; msg.textContent = "Opening payment…";
  try {
    const r = await fetch("/api/checkout", { method: "POST", headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ tier: chosen ? chosen.id : null, drive: chosenDrive ? chosenDrive.id : null, email: $("#buy-email").value, ref: window.kRef ? kRef() : "" }) });
    const data = await r.json();
    if (!r.ok) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
    const cents = chosenDrive ? drivePrice(chosenDrive, chosen ? chosen.id : "") : chosen.price_cents;
    kTrack("checkout_started", { tier: chosen ? chosen.id : null, drive: chosenDrive ? chosenDrive.id : null, value: cents / 100, currency: currency.toUpperCase(),
      payments: data.url && data.url.startsWith("https://checkout.stripe.com") ? "stripe" : "mock" });
    location.href = data.url;   // Stripe's checkout page (locally: the pretend card page)
  } catch (err) {
    msg.className = "msg bad"; msg.textContent = err.message;
    kTrack("checkout_failed", { tier: chosen && chosen.id, drive: chosenDrive && chosenDrive.id, error: String(err.message).slice(0, 120) });
    go.disabled = false;
  }
});

// Back from Stripe's page: the browser may bring this page back as it was left, with the button still off.
window.addEventListener("pageshow", (e) => {
  if (e.persisted) { $("#buy-go").disabled = false; $("#buy-msg").textContent = ""; }
});

// Someone who asked for less motion starts the demo themselves.
if (matchMedia("(prefers-reduced-motion: reduce)").matches) document.querySelectorAll("video.demo").forEach((v) => { v.autoplay = false; v.pause(); });

loadTiers();
