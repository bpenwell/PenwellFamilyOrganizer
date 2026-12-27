// Pricing and checkout. Prices come from /api/tiers (backend/tiers.json), so changing a price needs no HTML edit.
// In production checkout is Stripe's own hosted page (no Stripe script on this site); locally it's a pretend card page.
const $ = (s) => document.querySelector(s);
const money = (cents, cur) => new Intl.NumberFormat("en-US", { style: "currency", currency: cur.toUpperCase(),
  minimumFractionDigits: cents % 100 ? 2 : 0 }).format(cents / 100);
const esc = (s) => String(s).replace(/[&<>"']/g, (c) => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

// Until tiers.json says "sales_open": true the page only takes waitlist sign-ups (waitlist.js). The HTML starts that way;
// .on-sale on <html> swaps every .when-wait part for its .when-sale one (styles.css).
let selling = false;
let tiers = [], currency = "usd", chosen = null, shop = null, chosenDrive = null;
const CHOICE = "handdowndrive-choice";   // the order someone started, kept in this tab until they come back from paying
const price = (cents) => money(cents, currency);
const tierOf = (id) => tiers.find((t) => t.id === id) || null;
const driveOf = (id) => (shop && (shop.options || []).find((d) => d.id === id)) || null;

// What someone can order is a key, or our drive with a key. The price is always worked out here from /api/tiers.
function orderCents(drive, tier) {
  if (!drive) return tier.price_cents;
  return drive.price_cents + (tier ? tier.price_cents - (shop.bundle_discount_cents || 0) : 0) + (shop.shipping_cents || 0);
}
const orderName = (drive, tier) => [drive && drive.name, tier && `${tier.name} key`].filter(Boolean).join(" + ");

// One button for every order: buys once sales are open, joins the waitlist for exactly that choice before.
function orderButton(cls, label, drive, tier, gift) {
  const ids = `data-drive="${esc(drive ? drive.id : "")}" data-tier="${esc(tier ? tier.id : "")}"${gift ? " data-gift" : ""}`;
  if (selling && drive && drive.sold_out) return `<button class="${cls}" type="button" disabled>Sold out right now</button>`;
  if (selling) return `<button class="${cls}" type="button" data-order ${ids}>${label}</button>`;
  return `<button class="${cls}" type="button" data-waitlist="" data-where="${drive ? "drives" : "pricing"}" data-want="${esc([drive && drive.id, tier && tier.id].filter(Boolean).join(","))}"`
    + ` data-want-name="${esc(orderName(drive, tier))}">${label}</button>`;
}

// A price for a while (tiers.json "deal"): the server takes it off by itself, and always says what it costs after
const dealLine = (t) => `${t.deal.name} through ${t.deal.last_day}, then ${price(t.deal.then_cents)}`;
function showDeal() {
  const t = selling && tiers.find((x) => x.deal), box = $("#deal");
  box.classList.toggle("hidden", !t);
  if (!t) return;
  $("#deal-text").textContent = `${t.deal.name}: the ${t.name} key is ${price(t.price_cents)} through ${t.deal.last_day}, then ${price(t.deal.then_cents)}. `
    + `For you and ${t.invites} relatives, paid once.`;
}

function tierCard(t, presale) {
  const was = !t.deal && t.list_price_cents > t.price_cents ? `<span class="was">${esc(price(t.list_price_cents))}</span>` : "";
  return `
    <div class="tier${t.featured ? " featured" : ""}">
      ${t.featured ? '<span class="flag">For the family</span>' : ""}
      <h3>${esc(t.name)} key</h3>
      <div class="price">${esc(price(t.price_cents))}${was}</div>
      <div class="once">${t.deal ? `${esc(dealLine(t))}. Paid once` : presale ? "Launch price, paid once" : "Paid once, no subscription"}</div>
      <span class="seats">${t.seats === 1 ? "1 key" : `${t.seats} keys: you + ${t.invites} relatives`}</span>
      <p>${esc(t.blurb || "")}</p>
      <ul>${(t.features || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
      ${orderButton(`btn${t.featured ? "" : " ghost"}`, selling ? `${presale ? "Pre-order" : "Buy"} ${esc(t.name)} · ${esc(price(t.price_cents))}` : "Tell me when I can buy it", null, t)}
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
  tiers = data.tiers; currency = data.currency; shop = data.drives;
  showDeal();
  showDrives();
  $("#tiers").innerHTML = tiers.map((t) => tierCard(t, data.presale)).join("");
  $("#gift-buttons").innerHTML = tiers.map((t) => orderButton("btn ghost", `Give ${esc(t.name)} · ${esc(price(t.price_cents))}`, null, t, true)).join("");
  $("#hero-key").textContent = `${selling ? "" : "planned at "}${price(leadTier().price_cents)} once`;
  $("#key-cost").textContent = `From ${price(Math.min(...tiers.map((t) => t.price_cents)))}, paid once`;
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

// The drive that leads the page, and the key it is priced with first: the cheapest way to get everything (the bigger key when both cost the same)
const leadDrive = () => (shop && (shop.options || []).find((d) => d.featured)) || (shop && (shop.options || [])[0]) || null;
const leadTier = () => tiers.reduce((a, b) => (b.price_cents <= a.price_cents ? b : a));

// Five years of cloud against our own drive with a key. The cloud row is a 2 TB plan, so only a 2 TB drive is compared.
function showReceipt() {
  const d = driveOf("drive-2tb"), t = leadTier();
  if (!d || !t) { $("#receipt").classList.add("hidden"); $("#cloud-line").parentElement.classList.add("hidden"); return; }
  const all = orderCents(d, t), second = Number($("#receipt-second").dataset.cents), both = `about ${price(Math.round((all + second) / 100) * 100)}`;
  $("#receipt-what").textContent = `Our 2 TB drive, the app and a ${t.name} key`;
  $("#receipt-ours").textContent = price(all);
  $("#receipt-second").textContent = `about ${price(second)}`;   // one drive is not a backup, so the fair total has two
  $("#receipt-total").textContent = both;
  $("#receipt-own").textContent = `Already have two drives? Then you only need a key: ${[...new Set(tiers.map((x) => price(x.price_cents)))].join(" or ")}.`;
  $("#receipt").setAttribute("aria-label", `Five years of a 2 terabyte cloud plan costs about 600 dollars. Our 2 terabyte drive with a ${t.name} key costs ${price(all)}, and another drive for the second copy about ${price(second)}: ${both} in all, once.`);
  $("#cloud-line").textContent = `We sell one with a key. With another drive for the second copy, it costs as much as about ${Math.round((all + second) / 999)} months of a 2 TB cloud plan.`;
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
  if (data.viewer) offers.push({ "@type": "Offer", name: "Free version (the app without a key)", price: "0", priceCurrency: data.currency.toUpperCase() });
  for (const t of data.tiers) {
    offers.push({ "@type": "Offer", name: t.name, price: (t.price_cents / 100).toFixed(2), priceCurrency: data.currency.toUpperCase(),
      availability: data.presale ? "https://schema.org/PreOrder" : "https://schema.org/InStock" });
  }
  for (const d of (data.drives && data.drives.options) || []) for (const t of data.tiers) {
    offers.push({ "@type": "Offer", name: `Hand-Down Drive ${orderName(d, t)}`, price: (orderCents(d, t) / 100).toFixed(2),
      priceCurrency: data.currency.toUpperCase(), availability: `https://schema.org/${d.sold_out ? "OutOfStock" : "InStock"}` });
  }
  const faq = [...document.querySelectorAll(`#faq details:not(.${selling ? "when-wait" : "when-sale"})`)].map((d) => ({
    "@type": "Question", name: d.querySelector("summary").textContent.trim(),
    acceptedAnswer: { "@type": "Answer", text: [...d.querySelector("p").childNodes]
      .filter((n) => !(n.classList && n.classList.contains(selling ? "when-wait" : "when-sale"))).map((n) => n.textContent).join("").trim() },
  }));
  const blocks = [
    { "@context": "https://schema.org", "@type": "SoftwareApplication", name: "Hand-Down Drive",
      operatingSystem: "Windows 10, Windows 11, macOS 15, Linux", applicationCategory: "MultimediaApplication",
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

// The drive we set up and ship (tiers.json "drives"): named exactly, then one card per key it can come with. Each card has one
// price and says everything it covers.
function driveFacts(d) {
  if (!d.model) return "";
  return `<h4>The drive we send: ${esc(d.model)}</h4>
    <p class="model">Model ${esc(d.model_number)}</p>
    <ul>${(d.features || []).concat(d.holds || []).map((f) => `<li>${esc(f)}</li>`).join("")}</ul>
    <p>If we ever have to use a different drive, we'll name it here before you order.</p>`;
}
function driveCard(d, t) {
  const lead = t === leadTier(), total = price(orderCents(d, t));
  const covers = [`The ${d.model || d.name}, new`, "The app already on it, set up and checked",
    t.seats === 1 ? `A ${t.name} key, so one person can bring in phone photos and add names and stories`
      : `${t.seats} keys: one for you and ${t.invites} for relatives who want to add names and stories too`,
    shop.shipping_cents ? "Shipping in the United States" : "Free shipping in the United States"];
  return `
    <div class="tier drive${lead ? " featured" : ""}">
      <span class="flag">Drive + ${t.seats === 1 ? "1 key" : `${t.seats} keys`}</span>
      <h3>${esc(orderName(d, t))}</h3>
      <div class="price">${esc(total)}</div>
      <div class="once">Paid once</div>
      <p><b>What you get:</b></p>
      <ul>${covers.map((c) => `<li>${esc(c)}</li>`).join("")}</ul>
      ${orderButton(`btn${lead ? "" : " ghost"}`, selling ? `Order drive + ${esc(t.name)} key` : "Tell me when I can order it", d, t)}
      <p class="under">30-day returns</p>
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
  const first = leadTier();
  $("#drive-facts").innerHTML = driveFacts(lead);
  $("#drive-facts").classList.toggle("hidden", !lead.model);
  $("#drive-cards").innerHTML = [first, ...tiers.filter((t) => t !== first)].map((t) => driveCard(lead, t)).join("");
  $("#choose-drive").textContent = `${price(orderCents(lead, first))} for the drive, the app and a ${first.name} key${shop.shipping_cents ? "" : ", shipped free"}`;
  const places = (shop.ship_to || []).join(", ");
  $("#drives-fine").textContent = `${shop.ships_in || "Ships within about a week"}${places ? `, to ${places === "US" ? "addresses in the United States" : places}` : ""}.`;
}

// The ?ref= name of the link that brought them. The payment page's Cancel comes back without it, so it's kept with the choice.
function cameFrom() {
  try { return (window.kRef && kRef()) || (JSON.parse(sessionStorage.getItem(CHOICE)) || {}).ref || ""; } catch (e) { return ""; }
}

// Back from the payment page without paying: offer the same order again instead of making them pick it twice.
function savedChoice() {
  try {
    const c = JSON.parse(sessionStorage.getItem(CHOICE)) || {};
    const d = driveOf(c.drive), t = tierOf(c.tier);
    return t && (c.drive ? d && !d.sold_out : true) ? [d, t, c.gift === true] : null;
  } catch (e) { return null; }
}
function showUnfinished() {
  const c = selling && savedChoice(), box = $("#unfinished");
  box.classList.toggle("hidden", !c);
  if (!c) return;
  box.innerHTML = `<p><b>Your choice is still here:</b> ${esc(orderName(...c))}${c[2] ? ", as a gift" : ""}, ${esc(price(orderCents(...c)))}</p>
    ${orderButton("btn", "Continue to payment", ...c)}<button class="linkish" type="button" data-forget>Never mind</button>`;
}

// What the order box says: where the key goes, or for a gift, that only the buyer hears from us.
function sayGift() {
  const gift = $("#buy-gift").checked, d = chosenDrive;
  $("#buy-title").textContent = gift ? "Where should we send the gift card?" : "Where should we send your key?";
  $("#buy-note").textContent = gift
    ? "After you pay, we email you a card to print, with room for a note. We don't write to the other person. You give them the card when you like."
      + (d ? " The next page asks where to ship the drive: your address, or theirs." : "")
    : "Check it's right: your key goes to this address after you pay." + (d ? " The next page asks where to ship the drive." : "");
  $("#buy-refund").textContent = !gift ? "Full refund within 30 days."
    : `Full refund within 30 days. For the key, they start the day you pay, not the day the gift is opened.${d ? " For the drive, they start the day it arrives." : ""}`;
  $("#buy-needs").classList.toggle("hidden", !gift);
  $("#buy-try").classList.toggle("hidden", gift);
}
$("#buy-gift").addEventListener("change", sayGift);

function openBuy(id, driveId, gift) {
  chosen = tierOf(id); chosenDrive = driveOf(driveId);
  if (!chosen) return;
  if (chosen.deal && Date.now() / 1000 >= chosen.deal.ends) { location.reload(); return; }   // left open since before the deal ended
  const cents = orderCents(chosenDrive, chosen);
  $("#buy-tier").textContent = `${orderName(chosenDrive, chosen)} · ${price(cents)} once`;
  $("#buy-gift").checked = !!gift;
  sayGift();
  $("#buy-msg").textContent = "";
  $("#buy-msg").className = "msg";
  $("#buy-go").disabled = false;
  $("#buy").showModal();
  kTrack("checkout_opened", { tier: chosen.id, drive: chosenDrive ? chosenDrive.id : null, value: cents / 100, currency: currency.toUpperCase() });
  $("#buy-email").focus();
}

document.addEventListener("click", (e) => {
  const b = e.target.closest("[data-order]");
  if (b) openBuy(b.dataset.tier, b.dataset.drive, "gift" in b.dataset);
  if (e.target.closest("[data-forget]")) { sessionStorage.setItem(CHOICE, JSON.stringify({ ref: cameFrom() })); showUnfinished(); }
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
    const ref = cameFrom(), gift = $("#buy-gift").checked;
    const data = await post("/api/checkout", { tier: chosen.id, drive: chosenDrive ? chosenDrive.id : null, email: $("#buy-email").value, ref, gift });
    const cents = orderCents(chosenDrive, chosen);
    try { sessionStorage.setItem(CHOICE, JSON.stringify({ drive: chosenDrive && chosenDrive.id, tier: chosen && chosen.id, ref, gift })); } catch (e) { /* no storage: nothing to come back to */ }
    kTrack("checkout_started", { gift, tier: chosen.id, drive: chosenDrive ? chosenDrive.id : null, value: cents / 100, currency: currency.toUpperCase(),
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

loadTiers();
