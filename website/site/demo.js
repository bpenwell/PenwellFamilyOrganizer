"use strict";
/* The demo videos: each is fetched and plays when it comes into view, and rests while it's out of view.
   Someone who asked for less motion, or paused one, starts it themselves. */
if (window.IntersectionObserver && !matchMedia("(prefers-reduced-motion: reduce)").matches) {
  const resting = new WeakSet();   // paused here, not by the visitor
  const io = new IntersectionObserver((seen) => seen.forEach(({ target: v, isIntersecting }) => {
    if (isIntersecting && (!v.played.length || resting.has(v))) { resting.delete(v); v.play().catch(() => {}); }
    else if (!isIntersecting && !v.paused) { resting.add(v); v.pause(); }
  }), { threshold: 0.3 });
  document.querySelectorAll("video.demo").forEach((v) => io.observe(v));
}
