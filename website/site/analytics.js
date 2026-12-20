// Site analytics (PostHog), cookieless. Nothing loads unless the site has a PostHog key (/api/config),
// and nothing at all is sent for visitors whose browser asks not to be tracked (Do Not Track or Global Privacy Control).
// No cookies, no local storage, no session recording, no autocapture: page views, a few named events, and the
// page address with its #fragment and private query values taken off (keys-page links carry a sign-in token there).
// Pages call kTrack("event_name", {props}); elements with data-track="event_name" (and data-track-x="…" props)
// are tracked when clicked. Event names are listed in website/README.md (Analytics).
(() => {
  const queue = [];
  let ph = null, off = false;
  window.kTrack = (event, props) => {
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

  const nav = navigator;
  if (nav.globalPrivacyControl || nav.doNotTrack === "1" || window.doNotTrack === "1") { off = true; return; }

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
