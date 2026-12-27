// Two counts of visits, both cookieless: our own daily totals (POST /api/hit, kept in our own database, no ids) and PostHog.
// PostHog: nothing loads unless the site has a PostHog key (/api/config),
// and nothing at all is sent for visitors whose browser asks not to be tracked (Do Not Track or Global Privacy Control).
// or for the owner's own devices and our own checks of the site: signing in on /numbers or opening any page with
// ?internal=1 marks that browser (?internal=0 takes it back), and a check's User-Agent says HandDownDrive-check.
// No cookies, nothing stored on anybody else's device, no session recording, no autocapture: page views, a few named events, and the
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
  function count(event) {
    if (asked || mine) return;
    fetch("/api/hit", { method: "POST", keepalive: true, headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ event, ref: window.kRef() }) }).catch(() => {});
  }
  // A visit starts on a public page, from outside: moving between our own pages isn't another one.
  const inside = document.referrer.startsWith(location.origin + "/");
  if (!inside && !/^\/(account|thanks|gift-card|mock-checkout)(\.html)?$/.test(location.pathname)) count("visit");

  window.kTrack = (event, props) => {
    if (COUNTED[event]) count(COUNTED[event]);
    if (off) return;
    if (ph) ph.capture(event, props || {});
    else if (queue.length < 50) queue.push([event, props || {}]);
  };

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
    if (!el) return;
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
