// Two counts of visits, both cookieless: our own daily totals (POST /api/hit, kept in our own database, no ids) and PostHog.
// Our own also say how each page did: opened, how far down, how long, which parts, buttons and questions (the end of this file).
// PostHog: nothing loads unless the site has a PostHog key (/api/config),
// and nothing at all is sent for visitors whose browser asks not to be tracked (Do Not Track or Global Privacy Control).
// or for the owner's own devices and our own checks of the site: signing in on /numbers or opening any page with
// ?internal=1 marks that browser (?internal=0 takes it back), and a check's User-Agent says HandDownDrive-check.
// Those browsers also keep a cookie that says so (the server sets it: Safari forgets what a page stores after a week away).
// For everybody else: no cookies, nothing stored on their device, no session recording, no autocapture: page views, a few named events, and the
// page address with its #fragment and private query values taken off (keys-page links carry a sign-in token there).
// Pages call kTrack("event_name", {props}); elements with data-track="event_name" (and data-track-x="…" props)
// are tracked when clicked. Event names are listed in website/README.md (Analytics).
(() => {
  const queue = [];
  let ph = null, off = false;
  const nav = navigator;
  const asked = nav.globalPrivacyControl || nav.doNotTrack === "1" || window.doNotTrack === "1";   // asked not to be tracked
  const said = { 1: "1", 0: "0" }[new URLSearchParams(location.search).get("internal")];
  let mine = said === "1";   // ours: never counted
  try {
    if (said) localStorage.setItem("handdowndrive-mine", said);
    mine = localStorage.getItem("handdowndrive-mine") === "1";
  } catch (e) { /* storage is off: this page only */ }
  const kept = /(^|; )handdowndrive_mine=1/.test(document.cookie);
  if (said ? mine !== kept : mine && !kept)
    fetch("/api/numbers/device", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" }, body: JSON.stringify({ mine }) }).catch(() => {});
  if (kept && said !== "0") mine = true;
  if (nav.webdriver || /HandDownDrive-\S*check/i.test(nav.userAgent)) mine = true;   // a browser run by a program

  // Our own totals for the numbers page (backend numbers.py): "one more visit today", and the ?ref= name of the link.
  const COUNTED = { pricing_viewed: "pricing", checkout_opened: "buy", waitlist_opened: "waitbox", download_clicked: "download", video_watched: "video", sent_to_pc: "sent" };
  window.kRef = () => {
    if (mine) return "mine";   // goes with a sign-up or an order, so the numbers page can leave it out
    if (asked) return "";
    const q = new URLSearchParams(location.search);
    const name = (q.get("ref") || q.get("utm_source") || "").trim().toLowerCase();
    return /^[a-z0-9-]{1,20}$/.test(name) && name !== "mine" ? name : "";
  };
  // Links to our other pages carry the name along, so the page that takes the order still has it. Nothing is stored.
  const carry = (e) => {
    if (mine) return;
    const a = e.target.closest("a[href]"), ref = window.kRef();
    if (!ref || !a || a.origin !== location.origin || a.getAttribute("href").startsWith("#")) return;
    const url = new URL(a.href);
    if (!url.searchParams.has("ref")) { url.searchParams.set("ref", ref); a.href = url.href; }
  };
  document.addEventListener("click", carry);
  document.addEventListener("auxclick", carry);
  const touch = /Macintosh/.test(nav.userAgent) && nav.maxTouchPoints > 1;   // an iPad says it's a Mac; the app doesn't run on it
  const ONCE = new Set(["download", "buy", "pricing"]);   // a second press on the same page is the same person
  const here = () => location.pathname.replace(/^\/|\.html$/g, "") || "home";
  function count(event) {
    if (asked || mine || ONCE.has(event + "!")) return;
    if (ONCE.has(event)) ONCE.add(event + "!");
    fetch("/api/hit", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event, touch, page: here(), ref: window.kRef() }) }).catch(() => {});
  }
  // A visit starts on a public page, from outside: moving between our own pages isn't another one.
  // Nor is reloading a page, going back to it, or coming back from paying.
  const how = (performance.getEntriesByType("navigation")[0] || {}).type, paying = document.referrer.startsWith("https://checkout.stripe.com/");
  const inside = document.referrer.startsWith(location.origin + "/") || paying || how === "reload" || how === "back_forward";
  if (paying) ONCE.add("pricing!");
  if (!inside && !/^\/(account|thanks|gift-card|mock-checkout)(\.html)?$/.test(location.pathname)) count("visit");

  window.kTrack = (event, props) => {
    if (COUNTED[event]) count(COUNTED[event]);
    const pressed = { download_clicked: "b-download", checkout_opened: "b-order", checkout_started: "b-pay", sent_to_pc: "b-send-link", video_watched: "video" }[event]
      || (event === "cta_clicked" && props && "b-" + String(props.cta).replace(/^blog_.*/, "page-download").replace(/^guide_.*/, "page-how").replace(/_/g, "-"));
    if (pressed) step(pressed);
    if (off) return;
    if (ph) ph.capture(event, props || {});
    else if (queue.length < 50) queue.push([event, props || {}]);
  };

  // How this page did, for the numbers page. Each step counts once for each time the page is opened, and they go together when
  // the page is left or put away. Totals for the day only: nothing says that two steps came from the same person.
  const done = new Set(), ready = [];
  function step(name) {
    if (asked || mine || done.has(name)) return;
    done.add(name); ready.push(name);
  }
  function send() {
    if (!ready.length) return;
    fetch("/api/hit", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ page: here(), steps: ready.splice(0), touch, ref: window.kRef() }) }).catch(() => {});
  }
  function watch() {
    step("open");
    const far = () => {
      const all = document.documentElement.scrollHeight, seen = (scrollY + innerHeight) / all;
      for (const n of [25, 50, 75, 100]) if (seen >= n / 100 - .01) step("s" + n);
      if (seen >= .99) document.querySelectorAll("[data-part]").forEach((p) => p.offsetParent && step("at-" + p.dataset.part));   // a last part too short to reach the line below
    };
    // somebody is there: a page opened by a link checker is never touched
    for (const ev of ["pointermove", "pointerdown", "touchmove", "wheel", "keydown"]) addEventListener(ev, () => step("did"), { once: true, passive: true });
    addEventListener("scroll", far, { passive: true });
    addEventListener("load", () => setTimeout(far, 500));
    let seconds = 0;
    setInterval(() => {
      if (document.visibilityState !== "visible") return;
      seconds++;
      if ([10, 30, 60, 180].includes(seconds)) { step("t" + seconds); send(); }
    }, 1000);
    if (window.IntersectionObserver) {
      const io = new IntersectionObserver((seen) => seen.forEach((s) => { if (s.isIntersecting) { io.unobserve(s.target); step("at-" + s.target.dataset.part); } }),
        { rootMargin: "0px 0px -35% 0px" });   // its top is well into the window, not only peeking in
      document.querySelectorAll("[data-part]").forEach((p) => io.observe(p));
    }
    document.querySelectorAll("details[data-ask]").forEach((d) => d.addEventListener("toggle", () => {
      if (!d.open) return;
      step("q-" + d.dataset.ask);
      window.kTrack("faq_opened", { question: d.querySelector("summary").textContent.trim().slice(0, 80) });
    }));
    document.addEventListener("visibilitychange", () => { if (document.visibilityState === "hidden") send(); });
    addEventListener("pagehide", send);
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", watch); else watch();

  const KEEP = /^(utm_[a-z]+|gclid|gbraid|wbraid|fbclid|msclkid|ref|tier)$/;
  function clean(u) {
    if (!/^https?:\/\//.test(u)) return u;   // "$direct" and other non-addresses stay as they are
    try {
      const url = new URL(u);
      if (url.origin !== location.origin) return u;
      const q = new URLSearchParams();
      for (const [k, v] of url.searchParams) if (KEEP.test(k)) q.append(k, v);
      return url.origin + url.pathname + (q.toString() ? "?" + q : "");
    } catch (e) { return u; }
  }
  function scrub(props) {
    for (const k of Object.keys(props || {})) {
      if (typeof props[k] === "string" && /url|href|referrer/i.test(k)) props[k] = clean(props[k]);
    }
  }

  document.addEventListener("click", (e) => {
    const el = e.target.closest("[data-track]");
    if (!el || (el.tagName === "A" && !el.hasAttribute("href"))) return;   // a download link that has no address yet
    const props = {};
    for (const [k, v] of Object.entries(el.dataset)) {
      if (k.startsWith("track") && k !== "track") props[k.slice(5).replace(/^./, (c) => c.toLowerCase())] = v;
    }
    window.kTrack(el.dataset.track, props);
  });

  if (asked || mine) { off = true; return; }

  fetch("/api/config").then((r) => r.json()).then((cfg) => {
    const p = cfg && cfg.posthog;
    if (!p || !p.key) { off = true; queue.length = 0; return; }
    const host = p.host.replace(/\/$/, "");
    const assets = host.replace(/^https:\/\/(us|eu)\.i\.posthog\.com$/, "https://$1-assets.i.posthog.com");
    const s = document.createElement("script");
    s.src = assets + "/static/array.js";
    s.async = true;
    s.onload = () => {
      ph = window.posthog;
      ph.init(p.key, {
        api_host: host,
        cookieless_mode: "always",          // no cookies or storage; PostHog counts visitors with a daily hash
        person_profiles: "identified_only", // we never identify anyone, so no person profiles
        autocapture: false,
        capture_pageview: true,
        capture_pageleave: true,
        disable_session_recording: true,
        disable_surveys: true,
        capture_heatmaps: false,
        capture_dead_clicks: false,
        capture_performance: false,
        capture_exceptions: false,
        advanced_disable_flags: true,
        disable_external_dependency_loading: true,
        respect_dnt: true,
        before_send: (ev) => {
          if (!ev) return ev;
          scrub(ev.properties);
          scrub(ev.$set); scrub(ev.$set_once);
          return ev;
        },
      });
      for (const [event, props] of queue.splice(0)) ph.capture(event, props);
    };
    s.onerror = () => { off = true; queue.length = 0; };   // blocked or offline: the site works the same
    document.head.appendChild(s);
  }).catch(() => { off = true; });
})();
