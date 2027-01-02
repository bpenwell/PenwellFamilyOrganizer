// The owner's numbers page. Opened from a signed link (#link=..., from deploy.py numbers or by email), swapped for a
// 30-day session kept on this device. The lasting link (#view=...) never runs out and only shows the numbers; it stays in
// the address, so a bookmark works, and on this device, so the page still opens when the session has run out. All sums are made by the API (backend numbers.py), which sends totals only.
const $ = (s) => document.querySelector(s);
const KEY = "handdowndrive-numbers";
const MINE = "handdowndrive-mine";   // "1": analytics.js counts nothing on this device. "0": counted again, by choice
const ownDevice = (v) => { try { if (v) localStorage.setItem(MINE, v); return localStorage.getItem(MINE); } catch (e) { return null; } };
const VIEW = "handdowndrive-numbers-view";
const RANGE = "handdowndrive-numbers-days", RANGES = [1, 7, 30, 90];
let token = null, view = null, days = 30, data = null, asked = 0;
let pathOf = null;   // the link whose steps are shown, null for all of them: kept while other days are looked at
try { token = localStorage.getItem(KEY); view = localStorage.getItem(VIEW); const d = Number(localStorage.getItem(RANGE)); if (RANGES.includes(d)) days = d; } catch (e) { /* a private window: signed in until it closes */ }

// Everything is built from text nodes, so a name in the data can never become part of the page's code.
function el(tag, attrs, ...kids) {
  const svg = ["svg", "g", "rect", "line", "path", "text", "tspan"].includes(tag);
  const n = svg ? document.createElementNS("http://www.w3.org/2000/svg", tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (k.startsWith("on")) n.addEventListener(k.slice(2), v);
    else if (v !== null && v !== false && v !== undefined) n.setAttribute(k, v === true ? "" : v);
  }
  n.append(...kids.flat().filter((k) => k !== null && k !== undefined && k !== false));
  return n;
}
const num = (n) => Number(n).toLocaleString("en-US");
const usd = (c) => (c < 0 ? "−" : "") + "$" + (Math.abs(c) / 100).toLocaleString("en-US", { minimumFractionDigits: Math.abs(c) % 100 ? 2 : 0, maximumFractionDigits: 2 });
const pct = (x) => `${(x * 100).toFixed(1)}%`;
const day = (d) => { const [y, m, n] = d.split("-").map(Number); return new Date(y, m - 1, n).toLocaleDateString("en-US", { month: "short", day: "numeric" }); };
// a day ("2026-12-30"), or an hour of the last 24 ("2026-12-31T05", in UTC), in the time of whoever looks
const hourOf = (s) => new Date(s + ":00:00Z");
const clock = (s) => hourOf(s).toLocaleTimeString("en-US", { hour: "numeric" });
const slot = (s) => s.includes("T") ? `${hourOf(s).toLocaleDateString("en-US", { month: "short", day: "numeric" })}, ${clock(s)}` : day(s);
const span = (d) => d === 1 ? "24 hours" : `${d} days`;
const plural = (n, one, many) => `${num(n)} ${n === 1 ? one : many || one + "s"}`;

async function api(path, body) {
  const headers = { "Content-Type": "application/json" };
  const used = token || view;
  if (used) headers.Authorization = "Bearer " + used;
  let r;
  try { r = await fetch("/api/" + path, body === undefined ? { headers } : { method: "POST", headers, body: JSON.stringify(body) }); }
  catch (e) { throw new Error("The site can't be reached. Check your connection and try again."); }
  const out = await r.json().catch(() => ({}));
  if (r.status === 401) {
    if (used === token && view && path !== "numbers/session") {   // the session ran out: the numbers still show
      keep(null);
      if (body === undefined) return api(path);
      setTimeout(load);
      throw new Error("Your sign-in ran out. Sign in again to change things.");
    }
    signOut(out.error); throw new Error(out.error);
  }
  if (!r.ok) throw new Error(out.error || "Something went wrong on our side. Please try again in a minute.");
  return out;
}
function keep(t) { token = t; try { t ? localStorage.setItem(KEY, t) : localStorage.removeItem(KEY); } catch (e) { /* see above */ } }
function keepView(v) { view = v; try { v ? localStorage.setItem(VIEW, v) : localStorage.removeItem(VIEW); } catch (e) { /* see above */ } }
const viewLink = () => `${location.origin}/numbers#view=${view}`;
function say(where, text, bad) { $(where).textContent = text || ""; $(where).className = "msg" + (bad ? " bad" : ""); }
function signOut(why) {
  keep(null); keepView(null);
  if (location.hash) history.replaceState(null, "", location.pathname);
  $("#page").classList.add("hidden"); $("#in").classList.add("hidden"); $("#out").classList.add("hidden"); $("#ask").classList.remove("hidden");
  say("#ask-msg", why, !!why);
}

// ---- charts ----
function tipOn(e, value, label) {
  const t = $("#tip"), box = e.currentTarget.getBoundingClientRect();
  t.replaceChildren(el("b", {}, value), label);
  t.classList.remove("hidden");
  const x = e.clientX || box.left + box.width / 2, y = e.clientX ? e.clientY : box.top;
  t.style.left = Math.max(6, Math.min(x + 12, innerWidth - t.offsetWidth - 8)) + "px";
  t.style.top = Math.max(6, y - t.offsetHeight - 10) + "px";
}
const tipOff = () => $("#tip").classList.add("hidden");
function hot(value, label, hit, mark) {
  const show = (e) => tipOn(e, value, label);
  return el("g", { class: "hot", tabindex: 0, role: "img", "aria-label": `${label}: ${value}`, onpointermove: show, onfocus: show, onpointerleave: tipOff, onblur: tipOff },
    el("rect", { ...hit, class: "hit" }), mark);
}
const topRound = (x, y, w, h) => { const r = Math.min(4, w / 2, h); return `M${x} ${y + h}V${y + r}Q${x} ${y} ${x + r} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h}Z`; };
const endRound = (x, y, w, h) => { const r = Math.min(4, w); return `M${x} ${y}H${x + w - r}Q${x + w} ${y} ${x + w} ${y + r}V${y + h - r}Q${x + w} ${y + h} ${x + w - r} ${y + h}H${x}Z`; };

function columns(series, key, one) {
  const hours = series[0].day.includes("T"), W = Math.max(240, Math.min(520, innerWidth - 70)), H = 170, L = 30, B = 24, T = 16, most = Math.max(...series.map((d) => d[key]));
  const nice = [4, 8, 20, 40, 80, 200, 400, 800, 2000, 4000, 8000, 20000, 1e5, 1e6].find((n) => n >= most) || most;
  const step = (W - L) / series.length, w = Math.min(24, Math.max(1.5, step - 2)), y = (v) => T + (H - T - B) * (1 - v / nice);
  const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "group", "aria-label": `${one}s per ${hours ? "hour" : "day"}` });
  for (const v of [nice / 2, nice]) svg.append(el("line", { x1: L, x2: W, y1: y(v), y2: y(v), class: "grid" }), el("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, num(v)));
  const peak = series.findIndex((d) => d[key] === most);
  series.forEach((d, i) => {
    const x = L + i * step + (step - w) / 2;
    svg.append(hot(plural(d[key], one), slot(d.day), { x: L + i * step, y: T, width: step, height: H - T - B },
      d[key] ? el("path", { d: topRound(x, y(d[key]), w, H - B - y(d[key])), class: "mark" }) : null));
    if (i === peak && most) svg.append(el("text", { x: Math.max(L + 8, Math.min(W - 8, x + w / 2)), y: y(most) - 5, "text-anchor": "middle", class: "strong" }, num(most)));
  });
  svg.append(el("line", { x1: L, x2: W, y1: H - B, y2: H - B, class: "axis" }));
  const last = series.length - 1, marks = last < 8 ? series.map((_, i) => i) : hours ? [0, 6, 12, 18, last] : [0, 1, 2, 3, 4].map((i) => Math.round(i * last / 4));
  const wide = series.length < 8 && step < 50;   // seven days on a small phone: every other name
  for (const i of marks) if (!wide || i % 2 === 0) { const end = last >= 8 && i === last, start = last >= 8 && !i;
    svg.append(el("text", { x: start ? L : end ? W : L + (i + .5) * step, y: H - 6, "text-anchor": start ? "start" : end ? "end" : "middle" }, hours ? (end ? "Now" : clock(series[i].day)) : day(series[i].day))); }
  return svg;
}

// Sideways bars: rows of {name, value, label, share, tip}; rules are dashed lines at a value, with their name on top.
function bars(rows, { max, rules = [], what }) {
  const W = Math.max(240, Math.min(1040, innerWidth - 70)), narrow = W < 600, L = narrow ? 0 : 228, R = rows.some((r) => r.share) ? 100 : 64, H = narrow ? 48 : 34, T = rules.length ? 24 : 4;
  const x = (v) => L + (W - L - R) * Math.max(0, v) / (max || 1), height = T + rows.length * H + 4;
  const svg = el("svg", { viewBox: `0 0 ${W} ${height}`, role: "group", "aria-label": what });
  const spot = (r, i) => { const top = T + i * H; return { top, by: top + (narrow ? 22 : 8), w: Math.max(0, x(r.value) - L) }; };
  rows.forEach((r, i) => { const { top, by, w } = spot(r, i);
    svg.append(hot(r.tip || r.label, r.name, { x: 0, y: top, width: W, height: H }, w ? el("path", { d: endRound(L, by, w, 18), class: "mark" }) : null)); });
  const along = narrow ? rows.map((r, i) => [T + i * H + 19, T + i * H + 43]) : [[T - 4, height]];   // on a phone only beside the bars, never through the names above them
  rules.forEach((r, i) => svg.append(...along.map(([y1, y2]) => el("line", { x1: x(r.value), x2: x(r.value), y1, y2, class: "rule" })),
    el("text", { x: x(r.value) + (i ? 2 : -2), y: 12, "text-anchor": i ? "start" : "end" }, narrow ? pct(r.value).replace(".0", "") : r.name)));
  rows.forEach((r, i) => { const { top, by, w } = spot(r, i);   // the words last, so no line runs through them
    svg.append(el("text", { x: narrow ? 0 : L - 12, y: narrow ? top + 15 : by + 13, "text-anchor": narrow ? "start" : "end" }, r.name),
      el("text", { x: L + w + 8, y: by + 13, class: "strong" }, r.label, r.share ? el("tspan", { class: "share", dx: 7 }, r.share) : null)); });
  if (!narrow) svg.append(el("line", { x1: L, x2: L, y1: T, y2: height, class: "axis" }));
  return svg;
}

function table(heads, rows) {   // heads starting with # are numbers, set right
  return el("div", { class: "scroll" }, el("table", {}, el("thead", {}, el("tr", {}, heads.map((h) => el("th", { class: h[0] === "#" ? "n" : null, scope: "col" }, h.replace("#", ""))))),
    el("tbody", {}, rows.map((r) => el("tr", {}, r.map((c, i) => el("td", { class: heads[i][0] === "#" ? (c === "0" || c === "$0" ? "n zero" : "n") : null }, c)))))));
}
// A wide table without the columns that hold nothing but zeros, and their names in a line below.
function lean(heads, rows) {
  if (!rows.length) return hint("Nobody yet.");
  const empty = heads.map((h, i) => h[0] === "#" && i > 1 && rows.every((r) => r[i] === "0" || r[i] === "$0"));
  const names = heads.filter((_, i) => empty[i]).map((h) => h.slice(1).toLowerCase());
  return [table(heads.filter((_, i) => !empty[i]), rows.map((r) => r.filter((_, i) => !empty[i]))), names.length ? hint(`Nobody yet: ${names.join(", ")}.`) : null];
}
const more = (name, ...kids) => el("details", {}, el("summary", {}, name), kids);
const asTable = (t) => el("details", {}, el("summary", {}, "Show as a table"), t);
const box = (title, sub, ...kids) => el("section", { class: "box" }, el("h3", {}, title), sub ? el("p", { class: "sub" }, sub) : null, kids);
const tile = (label, value, ...rest) => el("div", { class: "tile" }, el("div", { class: "label" }, label), el("div", { class: "value" }, value), rest);
const hint = (t) => el("div", { class: "aside" }, t);   // not "hint": that is the yellow note on the shop's pages (styles.css)
const of = (n, all) => [num(n), el("small", {}, ` of ${num(all)}`)];
const part = (id, name, d) => el("div", { class: "part", id }, el("h2", {}, name), el("span", { class: "aside" }, `Last ${span(d.days)}`));
// how a number compares with the same number of days before: words and an arrow, and no color, because more isn't always better
function than(d, now, was, show) {
  if (!d.before) return null;
  const then = { 1: "the day before", 7: "the week before" }[d.days] || `the ${span(d.days)} before`;
  return el("div", { class: "than" }, now === was ? "Same as " + then : [el("b", {}, `${now > was ? "▲" : "▼"} ${show(Math.abs(now - was))}`), ` ${now > was ? "more" : show === usd ? "less" : "fewer"} than ${then}`]);
}
const state = (ok, t) => el("div", { class: "state " + (ok ? "good" : "bad") }, (ok ? "✓ " : "! ") + t);

// ---- the page ----
function rate(n, of, few) { return of < few ? "too few visits to judge" : pct(n / of); }

function drawNow(d) {
  const g = d.goal, late = d.to_ship.oldest > d.to_ship.promise, soon = d.to_ship.oldest >= 3;
  const goal = el("section", { class: "box goal" + (g.first_order ? " done" : "") }, el("div", {}, el("div", { class: "label" }, `Goal: a first order by ${day(g.by)}`),
      el("div", { class: "hero-n" }, g.first_order ? "Done" : g.days_left > 0 ? `${plural(g.days_left, "day")} left` : g.days_left === 0 ? "Today" : `${plural(-g.days_left, "day")} past`)),
    el("div", {}, g.first_order ? state(true, `First order on ${day(g.first_order)}`) : hint("No real order yet."),
      hint(d.sales_open ? "The site is on sale, taking real money." : `The site only takes waitlist sign-ups. Payments are ${d.payments === "live" ? "set up for real money" : "in test mode"}.`)));
  $("#now").replaceChildren(goal, el("div", { class: "row fifths" },
    tile("On the waitlist", d.waitlist.readable ? num(d.waitlist.total) : "Can't read it", hint(d.waitlist.lists.filter((l) => l.count).map((l) => `${l.name} ${num(l.count)}`).join(" · ") || "Nobody yet")),
    tile("Free accounts", d.accounts.readable ? num(d.accounts.total) : "Can't read it", hint("People who signed in with their email, counted from January 2, 2027")),
    tile("Drives to ship", num(d.to_ship.count), d.to_ship.count ? state(!late && !soon, `Oldest: ${plural(d.to_ship.oldest, "business day")}. ${late ? "Late: email the buyer" : soon ? "Send it now" : "On time"}`) : null, hint(`Promised within about a week (${d.to_ship.promise} business days)`)),
    tile("Family keys in use", num(d.family_keys), hint("Sent by Family buyers")),
    tile("AWS this month", d.aws.cents === null ? "Not entered" : usd(d.aws.cents), d.aws.cents === null ? hint(`Limit ${usd(d.aws.limit)}. Type it in under Your log`) : state(d.aws.cents <= d.aws.limit, `${d.aws.cents <= d.aws.limit ? "Under" : "Over"} the ${usd(d.aws.limit)} limit`))));
}

const NOTE = { question: "Someone had a question", import_ok: "Phone import worked", import_failed: "Phone import failed",
  own_press: "Your own press, left out", windows_blocked: "The computer blocked the app", refund_ask: "Asked for a refund", other: "Something else", ads: "Spent on ads", aws: "AWS bill" };

function drawSlice(d) {
  const t = d.totals, s = d.sales, out = [];
  const was = d.before || {}, hourly = d.days === 1;
  out.push(part("visits", "Visits and orders", d));
  if (d.hours_since) out.push(el("div", { class: "box soft" }, hint(`Visits are counted by the hour since ${slot(d.hours_since)}, so this isn't a full 24 hours yet. Orders and sign-ups are all here.`)));
  out.push(el("div", { class: "row fifths" },
    tile("Visits", num(t.visit), than(d, t.visit, was.visit, num) || hint("Someone who comes back counts again")),
    tile("Free app downloads", num(t.download), than(d, t.download, was.download, num) || hint("Presses of the button"), hint(`${plural(t.accounts, "person", "people")} signed in with a new account`)),
    tile("Joined the waitlist", of(t.waitlist, t.visit), than(d, t.waitlist, was.waitlist, num) || hint(rate(t.waitlist, t.visit, d.few))),
    tile("Ordered", of(s.orders, t.visit), than(d, s.orders, was.orders, num) || hint(rate(s.orders, t.visit, d.few))),
    tile("Money in", usd(s.revenue), hint(`${plural(s.orders, "order")}${s.upgrades ? ` and ${plural(s.upgrades, "move")} to Family` : ""}, without sales tax`), s.revenue === was.revenue ? null : than(d, s.revenue, was.revenue, usd))));
  out.push(path(d));
  out.push(pressed(d));
  const daily = asTable(table([hourly ? "Hour" : "Day", "#Visits", "#Sign-ups", "#Downloads", "#New accounts", "#Went to pay", "#Orders"], d.series.slice().reverse().map((x) => [slot(x.day), num(x.visit), num(x.waitlist), num(x.download), num(x.accounts), num(x.checkouts), num(x.orders)])));
  daily.querySelector("summary").textContent = `Show every ${hourly ? "hour" : "day"} as a table`;
  out.push(el("section", { class: "box" }, el("div", { class: "pair" }, el("div", {}, el("h3", {}, hourly ? "Visits per hour" : "Visits per day"), columns(d.series, "visit", "visit")),
    el("div", {}, el("h3", {}, hourly ? "Downloads per hour" : "Downloads per day"), columns(d.series, "download", "download"))), daily));
  out.push(el("section", { class: "box links" }, el("h3", {}, "Where people came from"),
    el("p", { class: "sub" }, "The ?ref= name in each link you post, and how far people from it got. The app needs a computer, so compare links on that column. A phone visitor may still have one at home."),
    d.refs.length ? lean(["Link", "#Visits", "#On a computer", "#On a phone or tablet", "#Of those, a tablet", "#Sent to a computer", "#Watched a video", "#Saw the prices", "#Opened the box", "#Pressed download", "#Joined", "#Joined for opening day", "#Orders", "#Money in"],
      d.refs.map((r) => [r.ref || "No name in the link", num(r.visits), num(r.computer), num(r.phone), num(r.tablet), num(r.sent), num(r.video), num(r.pricing), num(r.opened), num(r.download), num(r.waitlist), num(r.waitlist_windows), num(r.orders), usd(r.revenue)])) : hint("Nobody yet."),
    more("About these counts", hint("\"The box\" is the waitlist box, and until January 1, 2027 the order box. Since then one press on a buy button goes straight to the payment page, so more people \"went to pay\" than before. Devices, videos and boxes are counted by link from December 24, 2026, and \"Sent to a computer\" from December 25. Until January 1, 2027 that was the phone's own share menu; since then it is the download link we email. When they open it there, that is one more visit from the same link. Since then \"Download it free\" also starts the download by itself, so more people \"pressed download\" than before."))));
  out.push(el("div", { class: "row thirds" },
    box("What visitors were on", "Each visit counts once.", table(["Device", "#Visits"], [["Windows computer", num(t["on-windows"])], ["Phone or tablet", num(t["on-phone"])], ["Of those, a tablet", num(t["on-tablet"])], ["Mac", num(t["on-mac"])], ["Something else", num(t["on-other"])], ["Watched a video for 10 seconds", num(t.video)], ["Asked for the download link on a phone", num(t.sent)]].filter((r) => r[1] !== "0"))),
    box("What the waitlist wants", "Everyone waiting, whenever they joined. One person can select several.", d.waitlist.wants.length ? table(["Selected", "#People"], d.waitlist.wants.map((w) => [w.name, num(w.count)])) : hint("Nobody has selected anything yet.")),
    box("The app out there", "Rough counts. None says who.", table(["What", "#Count"], [["Download pressed on the site", num(t.download)], ["Weekly check-ins from computers with a key", num(t.app)], ["Downloads from GitHub, all time", el("span", { id: "gh" }, "…")]]),
      hint("GitHub's count also includes updates and our own tests."))));

  // money: the 20% floor each drive has to keep, and the 30% rule once ads are paid for
  const any = s.orders || s.upgrades || s.upgrades_back || s.refunded || s.disputed;
  const after = s.left - d.ads, margin = s.revenue ? after / s.revenue : null, ok = margin !== null && margin >= d.rules.after_ads;
  if ((d.experiments || []).length) out.push(el("div", { class: "part", id: "experiments" }, el("h2", {}, "Experiments"), el("span", { class: "aside" }, "Since each one started")), ...d.experiments.map(drawExperiment));
  out.push(part("pages", "How each page did", d), ...drawPages(d.pages || []));
  out.push(part("money", "Money", d));
  if (!any && !d.ads) out.push(box("What's left after costs", null, hint("No orders and no ad costs in these days. Once there are, this shows what is left of the money."), s.test_orders ? hint(`${plural(s.test_orders, "test order")} not counted.`) : null));
  else out.push(el("section", { class: "box" }, el("h3", {}, "What's left after costs"),
    el("p", { class: "sub" }, "After the drive, postage, packing, Stripe's fee, a reserve for returns, and ads you logged. Before your taxes and your time."),
    el("div", { class: "row flat" },
      tile("Left before ads", usd(s.left), hint(`${plural(s.refunded, "refund")}, ${plural(s.disputed, "lost dispute")} taken off`)),
      tile("Spent on ads", usd(d.ads), hint("From your log below")),
      tile("Left after ads", usd(after), margin === null ? hint("No orders yet") : hint(`${pct(margin)} of the money in`)),
      tile(`The ${Math.round(d.rules.after_ads * 100)}% rule`, margin === null ? "No orders yet" : ok ? "Kept" : "Broken", margin === null ? null : state(ok, ok ? "Ads still leave enough" : d.ads ? "Spend nothing more on ads" : "Leaves no room for ads"))),
    s.cost_unknown ? state(false, `${plural(s.cost_unknown, "order")} left out: that drive has no cost in costs.json`) : null,
    s.test_orders ? hint(`${plural(s.test_orders, "test order")} not counted.`) : null));
  const kinds = d.kinds.filter((k) => k.left !== null);
  out.push(el("section", { class: "box" }, el("h3", {}, "What one sale of each kind leaves"),
    el("p", { class: "sub" }, "Share of today's price left after costs, before ads. A drive has to stay right of 20%; only what's right of 30% has room for ads."),
    bars(kinds.map((k) => ({ name: k.name, value: k.left / k.price, label: pct(k.left / k.price), tip: `${usd(k.left)} of ${usd(k.price)}` })), { max: 1, what: "Share left per kind of sale",
      rules: [{ value: d.rules.drive, name: `Drives ${d.rules.drive * 100}%` }, { value: d.rules.after_ads, name: `Ads ${Math.round(d.rules.after_ads * 100)}%` }] }),
    asTable(table(["Sale", "#Price", "#Left", "#Most for ads", "#Sold", "#Left from those"], kinds.map((k) => { const room = Math.floor(k.left - k.price * d.rules.after_ads);
      return [k.name, usd(k.price), usd(k.left), room > 0 ? usd(room) : "none", num(k.sold), usd(k.sold_left)]; })))));

  const fact = (name, n) => el("div", { class: "fact" }, el("b", { class: n ? null : "zero" }, num(n)), el("span", {}, name));
  if (any) out.push(box("Orders", "Real ones only, in these days. Part refunds made in Stripe don't show here.", el("div", { class: "facts-row" }, fact("With a key", s.with_key), fact("With a drive", s.with_drive),
    fact("Moved from Personal to Family (same customer)", s.upgrades), fact("Moves to Family paid back", s.upgrades_back), fact("Refunded in full", s.refunded), fact("Disputes lost", s.disputed))));

  out.push(part("log", "Your log", d));
  out.push(el("div", { class: "row two" },
    box("What people tell you", !token ? null : "Press a button when it happens. The app reports nothing back, so this is the only way to know if phone imports work. Don't type names anywhere here.",
      el("div", { class: "log" }, Object.keys(d.log).map((k) => el("button", { type: "button", disabled: !token, onclick: () => add(k) }, el("span", {}, (token ? "+ " : "") + NOTE[k]), el("b", {}, num(d.log[k]))))),
      hint(importLine(d.log)), token ? el("div", { class: "spent" }, money("ads", "Spent on ads, $"), money("aws", "AWS bill this month, $")) : null),
    box("Latest in the log", null, d.notes.length ? el("ul", { class: "notes" }, d.notes.slice(0, 8).map((n) => el("li", {}, el("span", { class: "line" }, el("span", { class: "when" }, day(n.day)), `${NOTE[n.kind]}${n.cents === null ? "" : " " + usd(n.cents)}${n.press ? ` (${slot(n.press)})` : ""}`),
      !token ? null : el("button", { type: "button", "aria-label": `Undo ${NOTE[n.kind]}`, onclick: () => act(() => api("numbers/undo", { id: n.id })) }, "Undo")))) : hint("Nothing logged yet."))));
  $("#slice").replaceChildren(...out);
  $("#yours").replaceChildren(yours(d));
  github(d.download_url);
}

// An experiment: visitors from an ad are split between versions of a page (backend experiments.py). The rule for calling it was set before it started.
function drawExperiment(x) {
  const first = x.versions[0], won = x.versions.find((v) => v.id === x.winner), sure = (v) => v.chance === null ? "" : v.computer < x.enough ? "too early" : `${Math.round(v.chance * 100)}%`;
  const verdict = { waiting: () => hint(`Too early to say. Every version needs ${num(x.enough)} visits on a computer, and the one with the fewest has ${num(x.to_go)} to go.`),
    won: () => state(true, `${won.name} won. It's ${Math.round(won.chance * 100)}% sure to beat ${first.name}.`), today_won: () => state(true, `${first.name} did better than the rest. Keep it.`),
    close: () => hint(`Close. Look again as visits come in, for at most ${num(x.to_go)} more on a computer for each version.`), no_winner: () => state(true, `No clear winner. ${first.name} stays, and the next idea gets its turn.`) }[x.verdict]();
  const row = (name, c, v) => [name, num(c.visits), num(c.computer), num(c.stayed_computer), num(c.downloads_computer), ...(v ? [v.rate === null ? "" : `${pct(v.rate)} (${pct(v.low)} to ${pct(v.high)})`, sure(v)] : []), num(c.sent), num(c.pricing), num(c.checkouts), num(c.orders)];
  const heads = ["#Visits", "#On a computer", "#Stayed 10 seconds", "#Downloaded"], tail = ["#Link sent from a phone", "#Saw the prices", "#Went to pay", "#Paid"];
  return el("section", { class: "box links" }, el("h3", {}, x.name),
    el("p", { class: "sub" }, `${x.running ? "Running since" : "Not splitting visitors now. Started"} ${day(x.started)}, for links that start with ${x.links.join(" or ")}. What decides: how many visits on a computer press download.`), verdict,
    x.uneven ? state(false, "The visits aren't split the way they should be. Something may be broken.") : null,
    bars(x.versions.map((v) => ({ name: v.name, value: v.rate || 0, label: v.rate === null ? "No visits yet" : pct(v.rate), tip: `${num(v.downloads_computer)} of ${num(v.computer)} visits on a computer` })), { max: Math.max(.05, ...x.versions.map((v) => v.rate || 0)), what: "Visits on a computer that pressed download" }),
    table(["Version", ...heads, "#Of visits on a computer", "#Chance it beats the first", ...tail], x.versions.map((v) => row(`${v.name} (${v.share}%)`, v, v))),
    more("Each ad by itself", table(["Link", "Version", ...heads, ...tail], x.versions.flatMap((v) => v.links.map((l) => { const r = row(l.link, l); return [r[0], v.name, ...r.slice(1)]; })))),
    more("About these counts", hint("\"Stayed 10 seconds\" and \"Downloaded\" are of visits on a computer, because the app needs one. The range is where the real share lies 95 times in 100."),
      hint(`The first version is the page as it was. A version wins when it's ${(x.win * 100).toFixed(1)}% sure to beat it, and every version has ${num(x.enough)} visits on a computer. Without a winner at ${num(x.stop)}, the first one stays. When it's decided, the rest is cleaned up: issue ${x.issue} on GitHub.`)));
}

// How each page did, on computers (the app needs one): the landing pages first, then one line for each link.
const PAGE = { home: "Home page", "phone-photos": "Phone photos page", prices: "Prices page", download: "Download page", blog: "Blog", guides: "Guides", other: "Other pages" };
const PART = { top: "The top", how: "How it works", what: "What it does", safe: "Photos stay with you, and Ben", price: "Free or $39", questions: "Questions", keys: "The keys", drives: "The drives",
  steps: "How to open it", trouble: "If it won't open", end: "The end" };
const ORDER = { home: ["top", "how", "what", "safe", "price", "questions"], "phone-photos": ["top", "how", "safe", "questions"], prices: ["top", "keys", "drives", "questions", "end"], download: ["top", "steps", "trouble"] };
const words = (s) => (s.charAt(0).toUpperCase() + s.slice(1)).replace(/-/g, " ");
function drawPages(rows) {
  const pcs = rows.filter((r) => r.device === "pc"), out = [];
  if (!pcs.length) return [box("How each page did", "Counted from January 1, 2027.", hint("Nothing yet."))];
  for (const r of pcs.filter((x) => x.ref === null && ORDER[x.page])) {
    const n = (k) => r.steps[k] || 0, of = (k) => n("open") ? `${num(n(k))} · ${Math.round(100 * n(k) / n("open"))}%` : num(n(k));
    const line = (name, k) => ({ name, value: n(k), label: num(n(k)), share: k !== "open" && n(k) && n("open") ? `${Math.round(100 * n(k) / n("open"))}%` : null, tip: of(k) }), named = (start) => Object.keys(r.steps).filter((k) => k.startsWith(start)).sort((a, b) => n(b) - n(a));
    const far = [line("Opened it", "open"), line("Moved or scrolled", "did"), ...ORDER[r.page].map((p) => line("Saw: " + PART[p], "at-" + p)), line("Stayed 10 seconds", "t10"), line("Stayed 30 seconds", "t30"), line("Stayed 1 minute", "t60"), line("Stayed 3 minutes", "t180")];
    out.push(el("section", { class: "box" }, el("h3", {}, PAGE[r.page] + ", on computers"), bars(far, { max: n("open"), what: "How far people got on this page" }),
      el("div", { class: "pair" }, el("div", {}, named("b-").length ? table(["Button pressed", "#Times opened"], named("b-").map((k) => [words(k.slice(2)), of(k)])) : hint("No button pressed yet.")),
        el("div", {}, named("q-").length ? table(["Question opened", "#Times opened"], named("q-").map((k) => [words(k.slice(2)), of(k)])) : hint("No question opened yet.")))));
  }
  const all = rows.filter((r) => r.ref !== null), v = (r, k) => num(r.steps[k] || 0);
  out.push(el("section", { class: "box links" }, el("h3", {}, "Each link, page by page"),
    el("p", { class: "sub" }, "Counted from January 1, 2027. \"Moved or scrolled\" shows that somebody was there: programs that check links open a page and do nothing. \"Pressed download\" on any page but Download means they went on to that page."),
    lean(["Link", "Page", "On", "#Opened", "#Moved or scrolled", "#Half way down", "#To the end", "#30 seconds", "#Pressed download"],
      all.map((r) => [r.ref, PAGE[r.page], r.device === "pc" ? "Computer" : "Phone", v(r, "open"), v(r, "did"), v(r, "s50"), v(r, "s100"), v(r, "t30"),
        num(r.page === "download" ? r.steps["b-download"] || 0 : ["hero-download", "price-download", "end-download", "page-download", "try-first", "try-first-order"].reduce((s, k) => s + (r.steps["b-" + k] || 0), 0))]))));   // every link here was opened
  return out;
}

// From visit to order, for everybody or for one link. A free account can't be told apart by link: the app doesn't know which one brought somebody.
function path(d) {
  const t = d.totals, all = [["Visits", t.visit], ["Saw the prices", t.pricing], ["Pressed download", t.download], ["Made a free account", t.accounts], ["Pressed a buy or waitlist button", t.buy + t.waitbox],
    ["Joined the waitlist", t.waitlist], ["Went to pay", t.checkouts], ["Paid", d.sales.orders]];
  const one = (r) => [["Visits", r.visits], ["Saw the prices", r.pricing], ["Pressed download", r.download], ["Pressed a buy or waitlist button", r.opened], ["Joined the waitlist", r.waitlist], ["Went to pay", r.checkouts], ["Paid", r.orders]];
  const links = d.refs.filter((r) => r.visits).sort((a, b) => b.visits - a.visits), body = el("div", {});
  const draw = (row) => {
    const steps = row ? one(row) : all, visits = steps[0][1], enough = visits >= d.few, share = (n) => enough ? pct(n / visits) : "too few to judge";
    body.replaceChildren(el("p", { class: "sub" }, enough ? `The share beside each step is of ${row ? "this link's" : "all"} visits.` : `Shares show from ${d.few} visits.`),
      bars(steps.map(([name, value], i) => ({ name, value, label: num(value), share: i && enough ? share(value) : null, tip: i ? `${num(value)} · ${share(value)}` : num(value) })), { max: Math.max(...steps.map((x) => x[1])), what: "Steps from visit to order" }),
      row ? hint("New free accounts aren't here: the app doesn't know which link brought somebody.") : "",
      asTable(table(["Step", "#Count", "#Of visits"], steps.map(([n, v], i) => [n, num(v), i ? share(v) : ""]))));
  };
  const found = links.find((r) => r.ref === pathOf);
  const pick = el("select", { "aria-label": "Link", onchange: (e) => { pathOf = e.target.value === "all" ? null : e.target.value.slice(1); draw(links.find((r) => r.ref === pathOf)); } },
    el("option", { value: "all" }, "All links"), links.map((r) => el("option", { value: "=" + r.ref, selected: r === found }, `${r.ref || "No name in the link"} (${plural(r.visits, "visit")})`)));
  draw(found);
  return el("section", { class: "box path" }, el("div", { class: "path-top" }, el("h3", {}, "From visit to order"), links.length ? pick : null), body,
    more("About these counts", hint("Visits are counted, not people: someone who comes back counts again. People whose browser asks not to be tracked aren't counted as visits, so the shares can look a little high. A download is a press of the button. Opening the app shows as a new free account, once somebody signs in. Your own visits are left out, see the end of this page.")));
}

// Each press of a buy or waitlist button by itself, so the owner can tell their own from a visitor's.
const PRESSED = { buy: "Buy button", waitbox: "Waitlist button" }, ON = { windows: "a Windows computer", phone: "a phone", mac: "a Mac", other: "another computer" };
function pressed(d) {
  const row = (p) => el("li", {}, el("span", { class: "line" }, el("span", { class: "when" }, p.at ? slot(p.at) : day(p.day)),
      el("span", {}, el("b", {}, PRESSED[p.event] + (p.count > 1 ? `, ${num(p.count)} times` : "")), " ", el("span", { class: "aside" }, [p.device ? `on ${ON[p.device]}, ${(PAGE[p.page] || PAGE.other).toLowerCase()}` : "hour and device not kept then", p.ref ? `link "${p.ref}"` : "no name in the link"].join(", ")))),
    token ? el("button", { type: "button", onclick: () => act(() => api("numbers/press", { id: p.id })) }, "That was me") : null);
  return box("Who pressed a buy or waitlist button", d.days < 7 ? "The last 7 days, newest first." : "Newest first.",
    d.presses.length ? el("ul", { class: "notes presses" }, d.presses.slice(0, 5).map(row)) : hint("Nobody in these days."),
    d.presses.length > 5 ? more(`Show ${num(d.presses.length - 5)} more`, el("ul", { class: "notes presses" }, d.presses.slice(5).map(row))) : null,
    token && d.presses.length ? hint("\"That was me\" takes one out of every count on this page. You can undo it under Your log.") : null);
}

function yours(d) {
  const here = ownDevice() === "1", n = d.network, own = [];
  const row = (name, text, label, onclick) => el("li", {}, el("span", {}, el("b", {}, name + ": "), text), el("button", { type: "button", onclick }, label));
  if (d.own.waitlist) own.push(plural(d.own.waitlist, "sign-up"));
  if (d.own.orders) own.push(plural(d.own.orders, "order"));
  return box("Your own visits", "Left out here and in PostHog. Opening this page leaves this browser out. Do the same on your phone and other computers, once in every browser: open your link to this page, or handdowndrive.com/?internal=1. Facebook and Instagram open links in a browser of their own, so send yourself that address in a message there and press it once.",
    el("ul", { class: "notes" },
      row("This device", here ? "left out" : "counted", here ? "Count it" : "Leave it out", () => { ownDevice(here ? "0" : "1"); tellDevice(!here); draw(); }),
      token && n.known ? row("This network", n.out ? "left out, with everyone on it" : "counted", n.out ? "Count it" : "Leave it out", () => act(() => api("numbers/network", { out: !n.out }))) : null,
      token && n.others ? row("Other networks", `${num(n.others)} left out`, "Count them", () => act(() => api("numbers/network", { others: true }))) : null),
    token && hint("Leave a network out only at home. A home can have two addresses and they can change, so leaving each browser out is what counts. Changes take a minute."),
    own.length ? hint(`Of yours, not counted: ${own.join(" and ")}.`) : null);
}

function importLine(log) {
  const n = log.import_ok + log.import_failed;
  return n ? `Phone imports: ${num(log.import_ok)} of ${num(n)} you heard about worked.` : "No word on phone imports yet.";
}

function money(kind, label) {
  const input = el("input", { type: "text", inputmode: "decimal", placeholder: "0.00" });
  return el("form", { class: "money", onsubmit: (e) => { e.preventDefault(); const v = input.value.trim().replace("$", "");
    if (!/^\d+(\.\d{1,2})?$/.test(v)) return say("#msg", "Type an amount in dollars, like 12.50", true);
    add(kind, Math.round(Number(v) * 100)); } }, el("label", {}, label, input), el("button", { class: "quiet" }, "Add"));
}
const add = (kind, cents) => act(() => api("numbers/note", cents === undefined ? { kind } : { kind, cents }));
async function act(fn) {
  try { await fn(); await load(); } catch (e) { if (token || view) say("#msg", e.message, true); }
}

// The server's own mark on this browser: it outlives what a page can keep, and works on every network.
const tellDevice = (mine) => api("numbers/device", { mine }).catch(() => {});

let downloads = null;
async function github(url) {
  const m = /github\.com\/([^/]+\/[^/]+)\//.exec(url || "");
  const show = (t) => { if ($("#gh")) $("#gh").textContent = t; };
  try {
    if (downloads === null) {
      const r = await fetch(`https://api.github.com/repos/${m[1]}/releases?per_page=100`);
      if (!r.ok) throw new Error();
      downloads = (await r.json()).flatMap((x) => x.assets).filter((a) => /\.(exe|dmg|AppImage)$/.test(a.name)).reduce((n, a) => n + a.download_count, 0);
    }
    show(num(downloads));
  } catch (e) { show("GitHub didn't answer"); }
}

let told = false;
async function load() {
  const mine = ++asked;
  $("#slice").classList.add("stale");
  document.querySelectorAll("[data-days]").forEach((b) => b.setAttribute("aria-pressed", Number(b.dataset.days) === days));
  try {
    const got = await api("numbers?days=" + days);
    if (mine !== asked) return;
    data = got;
    if (got.view) keepView(got.view);
    if (ownDevice() === null) ownDevice("1");   // whoever may read this page is the owner
    if (ownDevice() !== "0" && !told) { told = true; tellDevice(true); }
    say("#msg", "");
    draw();
  } catch (e) { if (token || view) say("#msg", e.message, true); }
  $("#slice").classList.remove("stale");
}
function draw() {
  document.body.classList.toggle("viewing", !token);
  $("#in").classList.toggle("hidden", !!token);
  $("#buy-how").textContent = data.payments === "live" ? "You pay $0." : "Payments are in test mode, so no money moves. Pay with card 4242 4242 4242 4242, any later date and any 3 digits.";
  $("#fresh").textContent = `Updated ${new Date(data.made_at * 1000).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit" })}`;
  drawNow(data); drawSlice(data);
  $("#ask").classList.add("hidden"); $("#page").classList.remove("hidden"); $("#out").classList.remove("hidden");
}

document.querySelectorAll("[data-days]").forEach((b) => b.addEventListener("click", () => { days = Number(b.dataset.days);
  try { localStorage.setItem(RANGE, days); } catch (e) { /* this visit only */ }
  load(); }));
$("#fresh").addEventListener("click", () => load());
// back to this tab after a while: look again, unless something is being typed
document.addEventListener("visibilitychange", () => {
  const typing = [...document.querySelectorAll("#slice input")].some((i) => i.value);
  if (document.visibilityState === "visible" && data && !typing && Date.now() - data.made_at * 1000 > 120000) load();
});
$("#out").addEventListener("click", () => signOut());
document.querySelectorAll(".stick nav a").forEach((a) => a.addEventListener("click", (e) => { e.preventDefault(); $(a.getAttribute("href")).scrollIntoView(); }));   // the address keeps the lasting link
$("#in").addEventListener("click", () => { $("#ask").classList.remove("hidden"); $("#ask-email").focus(); });
async function copyLink(done) {
  const box = $("#lasting-link");
  box.value = viewLink();
  try { await navigator.clipboard.writeText(box.value); say("#lasting-msg", done + "Copied."); }
  catch (e) { box.classList.remove("hidden"); box.select(); say("#lasting-msg", done + "Copy the link above."); }   // no clipboard in this browser
}
$("#lasting-go").addEventListener("click", () => copyLink(""));
$("#lasting-new").addEventListener("click", async () => {
  if (!confirm("Replace the link? The one you have now stops working everywhere.")) return;
  const go = $("#lasting-new");
  go.disabled = true;
  try { keepView((await api("numbers/view", {})).view); await copyLink("The old link no longer works. "); }
  catch (err) { say("#lasting-msg", err.message, true); }
  go.disabled = false;
});
$("#ask-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  try { await api("numbers/link", { email: $("#ask-email").value }); say("#ask-msg", "If that's the owner's address, an email is on its way. It has a link to these numbers that doesn't run out."); }
  catch (err) { say("#ask-msg", err.message, true); }
});
$("#buy-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  $("#buy-go").disabled = true;
  say("#buy-msg", "Opening the payment page…");
  try { location.href = (await api("numbers/buy", { email: $("#buy-email").value, tier: $("#buy-tier").value })).url; }
  catch (err) { say("#buy-msg", err.message, true); $("#buy-go").disabled = false; }
});
addEventListener("pageshow", () => { $("#buy-go").disabled = false; say("#buy-msg", ""); });   // back from the payment page
$("#give-form").addEventListener("submit", async (e) => {
  e.preventDefault();
  const go = $("#give-go");
  go.disabled = true;
  say("#give-msg", "Making the key…");
  try {
    const r = await api("numbers/give", { email: $("#give-email").value, tier: $("#give-tier").value, pcs: Number($("#give-pcs").value) });
    say("#give-msg", r.sent ? `Done. The key is on its way to ${r.email}.`
      : `The key is made, but the email to ${r.email} didn't go out. Ask for a link on the keys page to see the key.`, !r.sent);
    $("#give-email").value = "";
  } catch (err) { say("#give-msg", err.message, true); }
  go.disabled = false;
});
$("#reader-go").addEventListener("click", async () => {
  const go = $("#reader-go"), code = $("#reader-code");
  go.disabled = true;
  try {
    const r = await api("numbers/reader", {});
    code.value = r.token;
    try { await navigator.clipboard.writeText(r.token); say("#reader-msg", `Copied. It works for ${r.days} days.`); }
    catch (e) { code.classList.remove("hidden"); code.select(); say("#reader-msg", `Copy the code above. It works for ${r.days} days.`); }   // no clipboard in this browser
  } catch (err) { say("#reader-msg", err.message, true); }
  go.disabled = false;
});
let width = innerWidth;
addEventListener("resize", () => { if (data && Math.abs(innerWidth - width) > 40) { width = innerWidth; draw(); } });

async function start() {
  const hash = new URLSearchParams(location.hash.slice(1)), link = hash.get("link");
  if (hash.get("view")) keepView(hash.get("view"));
  if (link) {
    history.replaceState(null, "", location.pathname);
    keep(null);
    try { keep((await api("numbers/session", { link })).token); } catch (e) { return signOut(e.message); }
  }
  if (!token && !view) return signOut();
  $("#page").classList.remove("hidden");
  await load();
}
addEventListener("hashchange", start);
start();
