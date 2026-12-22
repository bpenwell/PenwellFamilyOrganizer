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
const CHOICE = "handdowndrive-choice";   // the order someone started, kept in this tab until thanks.html sees it paid
const price = (cents) => money(cents, currency);
const tierOf = (id) => tiers.find((t) => t.id === id) || null;
const driveOf = (id) => (shop && (shop.options || []).find((d) => d.id === id)) || null;

// What someone can order is a drive, a key, or both. The price is always worked out here from /api/tiers.
function orderCents(drive, tier) {
  if (!drive) return tier.price_cents;
  return drive.price_cents + (tier ? tier.price_cents - (shop.bundle_discount_cents || 0) : 0) + (shop.shipping_cents || 0);
}
const orderName = (drive, tier) => [drive && drive.name, tier && `${tier.name} key`].filter(Boolean).join(" + ");

// One button for every order: buys once sales are open, joins the waitlist for exactly that choice before.
function orderButton(cls, label, drive, tier) {
  const ids = `data-drive="${esc(drive ? drive.id : "")}" data-tier="${esc(tier ? tier.id : "")}"`;
  if (selling && drive && drive.sold_out) return `<button class="${cls}" type="button" disabled>Sold out right now</button>`;
  if (selling) return `<button class="${cls}" type="button" data-order ${ids}>${label}</button>`;
  return `<button class="${cls}" type="button" data-waitlist="windows" data-where="${drive ? "drives" : "pricing"}" data-want="${esc([drive && drive.id, tier && tier.id].filter(Boolean).join(","))}"`
    + ` data-want-name="${esc(orderName(drive, tier))}">${label}</button>`;
}

function viewerStrip(v) {
  return `
    <div><h3>${esc(v.name || "Viewer")}: free</h3><p>${esc(v.blurb || "")}</p>
    ${selling ? '<p class="fine">Windows will warn you, because the app is new and not signed yet. Click "More info", then "Run anyway".</p>' : ""}</div>
    ${selling ? `<a class="btn ghost" href="${esc(v.download_url)}" rel="noopener" data-track="download_clicked" data-track-where="pricing">Download free for Windows</a>`
    : `<button class="btn ghost" type="button" data-waitlist="windows" data-where="viewer" data-want="viewer" data-want-name="free ${esc(v.name || "Viewer")}">Email me when it opens</button>`}`;
}

function tierCard(t, presale) {
  const was = t.list_price_cents > t.price_cents ? `<span class="was">${esc(price(t.list_price_cents))}</span>` : "";
  return `
    <div class="tier${t.featured ? " featured" : ""}">
      ${t.featured ? '<span class="flag">For the family</span>' : ""}
      <h3>${esc(t.name)} key</h3>
      <div class="price">${esc(price(t.price_cents))}${was}</div>
      <div class="once">${presale ? "launch price · once" : "once · no subscription"}</div>
      <span class="seats">${t.seats === 1 ? "1 key" : `${t.seats} keys: you + ${t.invites} family`}</span>
      <p>${esc(t.blurb || "")}</p>
      <ul>${(t.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      ${orderButton(`btn${t.featured ? "" : " ghost"}`, selling ? `${presale ? "Pre-order" : "Buy"} ${esc(t.name)} · ${esc(price(t.price_cents))}` : "Email me when it opens", null, t)}
      <p class="under">Full refund within 30 days</p>
    </div>`;
}

async function getTiers() {
  const r = await fetch("/api/tiers");
  if (!r.ok) throw new Error("prices " + r.status);
  return r.json();
}

async function loadTiers() {
  let data;
  try {
    data = await getTiers().catch(() => new Promise((ok) => setTimeout(ok, 1500)).then(getTiers));   // one more try
  } catch (e) {
    $("#tiers").innerHTML = '<p class="msg bad">Prices could not load. Refresh the page to try again.</p>';
    $("#drive-cards").innerHTML = '<p class="msg bad">Drives could not load. Refresh the page to try again.</p>';
    kTrack("prices_failed", {});
    return;
  }
  selling = data.sales_open === true;
  document.documentElement.classList.toggle("on-sale", selling);
  tiers = data.tiers; currency = data.currency; viewer = data.viewer; shop = data.drives;
  showDrives();
  $("#tiers").innerHTML = tiers.map((t) => tierCard(t, data.presale)).join("");
  if (viewer) $("#free").innerHTML = viewerStrip(viewer); else $("#free").classList.add("hidden");
  $("#choose-key").textContent = `From ${price(Math.min(...tiers.map((t) => t.price_cents)))}, once`;
  showReceipt();
  showUnfinished();
  const unfinished = !$("#unfinished").classList.contains("hidden");
  addStructuredData(data);
  watchPricing();
  // someone who came to a part of the page below the prices was pushed away from it when the cards appeared
  const back = unfinished && ["#drives", "#pricing"].includes(location.hash);   // where the payment page's Cancel leads
  const here = back ? $("#unfinished") : location.hash.length > 1 && document.getElementById(location.hash.slice(1));
  if (here && !moved) here.scrollIntoView({ behavior: "instant" });
}
let moved = false;
for (const ev of ["wheel", "touchmove", "keydown", "pointerdown"]) addEventListener(ev, () => { moved = true; }, { once: true, passive: true });

// The drive and key that lead the page: the featured ones in tiers.json
const leadDrive = () => (shop && (shop.options || []).find((d) => d.featured)) || (shop && (shop.options || [])[0]) || null;
const leadTier = () => tiers.find((t) => t.featured) || tiers[0];

// Five years of cloud against our own drive with a key. The cloud row is a 2 TB plan, so only a 2 TB drive is compared.
function showReceipt() {
  const d = driveOf("drive-2tb"), t = leadTier();
  if (!d || !t) { $("#receipt").classList.add("hidden"); $("#cloud-line").parentElement.classList.add("hidden"); return; }
  const all = orderCents(d, t);
  $("#receipt-drive").textContent = price(d.price_cents + (shop.shipping_cents || 0));
  $("#receipt-key").textContent = price(all - d.price_cents - (shop.shipping_cents || 0));
  $("#receipt-total").textContent = price(all);
  $("#receipt-own").textContent = `Already have a drive? Then it's just a key: ${tiers.map((x) => price(x.price_cents)).join(" or ")}.`;
  $("#receipt").setAttribute("aria-label", `Five years of a 2 terabyte cloud plan costs about 600 dollars. Our 2 terabyte drive with a ${t.name} key costs ${price(all)}, once.`);
  $("#cloud-line").textContent = `Our 2 TB drive with a ${t.name} key is ${price(all)} once, what about ${Math.round(all / 999)} months of a 2 TB cloud plan costs.`;
}

// Analytics (analytics.js): pricing seen once per page view, and which questions people open
function watchPricing() {
  const el = $(".chooser");   // small enough to be fully seen on a phone
  if (!el || !window.IntersectionObserver) return;
  const io = new IntersectionObserver((seen) => {
    if (seen.some((s) => s.isIntersecting)) { io.disconnect(); kTrack("pricing_viewed", { waitlist: !selling }); }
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
      priceCurrency: data.currency.toUpperCase(), availability: `https://schema.org/${d.sold_out ? "OutOfStock" : "InStock"}` });
  }
  const faq = [...document.querySelectorAll(`#faq details:not(.${selling ? "when-wait" : "when-sale"})`)].map((d) => ({
    "@type": "Question", name: d.querySelector("summary").textContent.trim(),
    acceptedAnswer: { "@type": "Answer", text: [...d.querySelector("p").childNodes]
      .filter((n) => !(n.classList && n.classList.contains(selling ? "when-wait" : "when-sale"))).map((n) => n.textContent).join("").trim() },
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

// Drives we set up and ship (tiers.json "drives"). Each card leads with the drive plus the Family key; the same drive with a
// smaller key or none is a plain button on the same card, with its own price.
function driveCard(d) {
  const lead = leadTier(), save = shop.bundle_discount_cents || 0;
  const others = tiers.filter((t) => t !== lead).map((t) => [`With a ${t.name} key`, t]).concat([["Drive only, just looking", null]]);
  return `
    <div class="tier drive${d.featured ? " featured" : ""}">
      <span class="flag">${d.featured ? `Drive + ${lead.seats} keys` : "Room to grow"}</span>
      <h3>${esc(orderName(d, lead))}</h3>
      <div class="price">${esc(price(orderCents(d, lead)))}</div>
      <div class="once">once · ${shop.shipping_cents ? "shipping included" : "free shipping"}</div>
      ${save ? `<p class="saving"><b>${esc(price(save))} less</b> than buying them separately: drive ${esc(price(d.price_cents))}, key ${esc(price(lead.price_cents))}</p>` : ""}
      <ul><li>${lead.seats === 1 ? "1 key to organize" : `${lead.seats} keys: you and ${lead.invites} family members can organize`}</li>
        <li>${esc(d.holds || d.capacity)}</li>${(d.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      ${orderButton(`btn${d.featured ? "" : " ghost"}`, selling ? `Order drive + ${esc(lead.name)} key` : "Email me when it opens", d, lead)}
      <p class="under">30-day returns</p>
      <div class="less"><b>Need less?</b>${others.map(([label, t]) =>
    orderButton("option", `<span>${esc(label)}</span><span>${esc(price(orderCents(d, t)))}</span>`, d, t)).join("")}</div>
    </div>`;
}

function showDrives() {
  if (!shop || !(shop.options || []).length) {
    $("#drives").classList.add("hidden");
    document.querySelector('.chooser a[href="#drives"]').classList.add("hidden");
    return;
  }
  if (shop.blurb) $("#drives-blurb").textContent = shop.blurb;
  const lead = leadDrive();
  $("#drive-cards").innerHTML = [lead, ...shop.options.filter((d) => d !== lead)].map(driveCard).join("");
  $("#choose-drive").textContent = `${price(orderCents(lead, leadTier()))} with a ${leadTier().name} key, ${price(orderCents(lead, null))} without`;
  const places = (shop.ship_to || []).join(", ");
  $("#drives-fine").textContent = `${shop.ships_in || "Ships in a few business days"}${places ? `, to ${places === "US" ? "addresses in the United States" : places}` : ""}.`
    + " Already have a key? Choose the drive only.";
}

// Back from the payment page without paying: offer the same order again instead of making them pick it twice.
function savedChoice() {
  try {
    const c = JSON.parse(sessionStorage.getItem(CHOICE)) || {};
    const d = driveOf(c.drive), t = tierOf(c.tier);
    return (d && !d.sold_out) || (t && !c.drive) ? [d, t] : null;
  } catch (e) { return null; }
}
function showUnfinished() {
  const c = selling && savedChoice(), box = $("#unfinished");
  box.classList.toggle("hidden", !c);
  if (!c) return;
  box.innerHTML = `<p><b>Your choice is still here:</b> ${esc(orderName(...c))}, ${esc(price(orderCents(...c)))}</p>
    ${orderButton("btn", "Continue to payment", ...c)}<button class="linkish" type="button" data-forget>Never mind</button>`;
}

function openBuy(id, driveId) {
  chosen = tierOf(id); chosenDrive = driveOf(driveId);
  if (!chosen && !chosenDrive) return;
  const cents = orderCents(chosenDrive, chosen);
  $("#buy-tier").textContent = `${orderName(chosenDrive, chosen)} · ${price(cents)} once`;
  $("#buy-title").textContent = chosen ? "Where should we send your key?" : "Where should we send updates?";
  $("#buy-note").textContent = (chosen ? "Check it's right: your key goes to this address after you pay." : "Check it's right: we'll write when the drive ships.")
    + (chosenDrive ? `${chosen ? " The tracking number follows when the drive ships." : ""} The next page asks where to ship it.` : "");
  $("#buy-licence").classList.toggle("hidden", !chosen);
  $("#buy-msg").textContent = "";
  $("#buy-msg").className = "msg";
  $("#buy-go").disabled = false;
  $("#buy").showModal();
  kTrack("checkout_opened", { tier: chosen ? chosen.id : null, drive: chosenDrive ? chosenDrive.id : null, value: cents / 100, currency: currency.toUpperCase() });
  $("#buy-email").focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-order]");
  if (b) openBuy(b.dataset.tier, b.dataset.drive);
  if (e.target.closest("[data-forget]")) { sessionStorage.removeItem(CHOICE); showUnfinished(); }
  if (e.target.closest("[data-close]")) $("#buy").close();
});

// Sends a form and gives back the answer, or throws words a visitor can read (never the browser's own error text).
async function post(url, body) {
  let r;
  try {
    r = await fetch(url, { method: "POST", headers: { "Content-Type": "application/json" }, body: JSON.stringify(body) });
  } catch (e) {
    throw new Error("We couldn't reach the website. Check your internet connection and try again.");
  }
  const data = await r.json().catch(() => ({}));
  if (!r.ok || !Object.keys(data).length) throw new Error(data.error || "Something went wrong on our side. Please try again in a minute.");
  return data;
}

$("#buy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const go = $("#buy-go"), msg = $("#buy-msg");
  go.disabled = true; msg.className = "msg"; msg.textContent = "Opening payment…";
  try {
    const data = await post("/api/checkout", { tier: chosen ? chosen.id : null, drive: chosenDrive ? chosenDrive.id : null, email: $("#buy-email").value, ref: window.kRef ? kRef() : "" });
    const cents = orderCents(chosenDrive, chosen);
    try { sessionStorage.setItem(CHOICE, JSON.stringify({ drive: chosenDrive && chosenDrive.id, tier: chosen && chosen.id })); } catch (e) { /* no storage: nothing to come back to */ }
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
  if (e.persisted) { $("#buy-go").disabled = false; $("#buy-msg").textContent = ""; showUnfinished(); }
});

// The demo is fetched and plays when it comes into view. Someone who asked for less motion starts it themselves.
if (window.IntersectionObserver && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const io = new IntersectionObserver((seen) => seen.forEach((s) => {
    if (s.isIntersecting) { io.unobserve(s.target); s.target.play().catch(() => {}); }
  }), { threshold: 0.3 });
  document.querySelectorAll("video.demo").forEach((v) => io.observe(v));
}

loadTiers();
