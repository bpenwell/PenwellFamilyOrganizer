"use strict";
/* try.html: first a drawn family with the answer prepared, then the visitor's own photos, grouped by person inside the browser (try-faces.js,
   loaded only after a yes). Photos, names and faces never leave the page: what is counted is that a button was pressed, and nothing else. */
{
  const $ = (s) => document.getElementById(s), MOST = 60;
  const SAMPLE = [[1957, "wedding", 1], [1979, "snow"], [1963, "christmas", 1], [1987, "pumpkins"], [1969, "roadtrip", 1], [1988, "beach"], [1974, "lake", 1], [1993, "roadtrip"],
    [1988, "birthday", 1], [1995, "birthday"], [1994, "lake", 1], [1996, "snow", 1], [1997, "school"], [2000, "sofa", 1], [2002, "snow"], [2008, "christmas", 1]];   // a 1: he's in it
  const album = $("album"), list = album.querySelector("ul"), say = (cta) => window.kTrack && kTrack("cta_clicked", { cta });
  const calm = matchMedia("(prefers-reduced-motion: reduce)").matches, wait = (ms) => new Promise((r) => setTimeout(r, calm ? 0 : ms));
  const show = (...ids) => ["start", "next", "work", "yours", "end"].forEach((id) => $(id).classList.toggle("hidden", !ids.includes(id)));
  const tile = (pic, words) => { const li = document.createElement("li"), s = document.createElement("span"); s.textContent = words; li.append(pic, s); return li; };
  const plural = (n, one) => `${n} ${one}${n === 1 ? "" : "s"}`;
  const named = (box, other) => box.value.trim().replace(/\s+/g, " ") || other;

  list.replaceChildren(...SAMPLE.map(([year, what, his]) => {
    const li = tile(Object.assign(new Image(480, 360), { src: `assets/try/${year}-${what}.jpg`, alt: `A drawn family photo: ${what === "roadtrip" ? "road trip" : what}, ${year}` }), year);
    li.className = his ? "yes" : "no";
    return li;
  }));

  $("ask").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = named($("who"), "Grandpa Walt"), his = SAMPLE.filter((s) => s[2]);
    say("try_name");
    e.target.querySelector("button").disabled = true;
    album.classList.add("looking");
    $("count").textContent = `Looking for ${name}…`;
    await wait(1400);
    album.classList.replace("looking", "found");
    $("count").textContent = `${his.length} photos of ${name}, ${his[0][0]} to ${his[his.length - 1][0]}`;
    $("next").querySelector("h2").firstChild.textContent = `There's ${name}. `;
    if (!("DecompressionStream" in window && "createImageBitmap" in window && "WebAssembly" in window)) {   // an old browser: straight to the app
      $("next").querySelector("h2 span").textContent = "Now see your own family.";
      $("next").querySelector(".say").textContent = "The app does this with the photos on your computer.";
      $("mine").remove(); $("stay").remove();
    }
    show("next");
    $("next").querySelector("h2").focus({ preventScroll: true });
    if (innerWidth <= 900) album.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
  });

  const agree = (on) => { $("agree").classList.toggle("hidden", !on); $("offer").classList.toggle("hidden", on); $("stay").classList.toggle("hidden", on); };
  $("mine").addEventListener("click", () => { agree(true); $("yes").focus(); });
  $("no").addEventListener("click", () => agree(false));
  $("yes").addEventListener("click", () => $("files").click());

  let groups = [], photos = [], now = 0;
  const bar = (x, words) => { $("work").querySelector("i").style.width = Math.round(x * 100) + "%"; $("step").textContent = words; };
  const small = (pic, x, y, w, h, W, H) => { const c = Object.assign(document.createElement("canvas"), { width: W, height: H }); c.getContext("2d").drawImage(pic, x, y, w, h, 0, 0, W, H); return c; };
  function faceOf(pic, f) {
    const side = Math.max(f.w, f.h) * 1.6;
    return small(pic, f.x + f.w / 2 - side / 2, f.y + f.h / 2 - side / 2, side, side, 172, 172);
  }
  function stuck(words) {   // back to the offer, with what happened
    show("next"); agree(false);
    $("next").querySelector("h2").firstChild.textContent = "";
    $("next").querySelector("h2 span").textContent = "Try some other photos?";
    $("next").querySelector(".say").textContent = words;
  }
  $("files").addEventListener("change", async () => {
    const files = [...$("files").files].slice(0, MOST);
    $("files").value = "";
    if (!files.length) return;
    show("work"); bar(0, "Getting ready…");
    try {
      if (!window.TryFaces) await new Promise((ok, no) => document.head.append(Object.assign(document.createElement("script"), { src: "/try-faces.js", onload: ok, onerror: no })));
      await TryFaces.load((x) => bar(x * 0.3, "Getting ready…"));
    } catch (e) { return stuck("That part of the page didn't load. Check your connection and try again."); }
    photos = [];
    let closed = 0;
    for (const [i, file] of files.entries()) {
      bar(0.3 + 0.7 * i / files.length, `Photo ${i + 1} of ${files.length}`);
      await new Promise((r) => setTimeout(r));   // the page stays awake
      try {
        const { pic, faces } = await TryFaces.look(file), k = Math.max(480 / pic.width, 360 / pic.height), w = 480 / k, h = 360 / k;
        const mid = faces.length ? faces.reduce((s, f) => s + f.y + f.h / 2, 0) / faces.length : pic.height / 2;   // the people stay in the picture
        photos.push({ faces: faces.map((f) => ({ ...f, pic: faceOf(pic, f) })), pic: small(pic, (pic.width - w) / 2, Math.max(0, Math.min(pic.height - h, mid - h / 2)), w, h, 480, 360) });
      } catch (e) { closed++; }   // a HEIC photo, which most browsers can't open, or not a photo
    }
    groups = TryFaces.group(photos);
    say("try_done");
    if (!groups.length) return stuck(closed === files.length ? "This browser can't open those photos. Choose JPG photos. The app on your computer opens iPhone photos (HEIC) too."
      : "We didn't see the same person twice in those. Choose a few more photos of somebody, with their face in view.");
    list.replaceChildren(...photos.map((p) => tile(p.pic, "")));
    album.className = "album" + (photos.length > 12 ? " many" : "");
    $("count").textContent = `Your ${plural(photos.length, "photo")}` + (closed ? `. ${plural(closed, "file")} couldn't be opened here` : "");
    pick(0);
  });
  function pick(n) {
    now = n;
    $("face").getContext("2d").drawImage(groups[n][0].f.pic, 0, 0);
    $("who2").value = "";
    $("rest").classList.toggle("hidden", groups.length < 2);
    $("others").replaceChildren(...groups.slice(0, 8).map((g, i) => {
      const b = Object.assign(document.createElement("button"), { type: "button", hidden: i === n, onclick: () => pick(i) });
      b.setAttribute("aria-label", `Somebody in ${plural(g.length, "photo")}`);
      b.append(small(g[0].f.pic, 0, 0, 172, 172, 172, 172));
      return b;
    }));
    show("yours");
    $("who2").focus({ preventScroll: true });
  }
  $("ask2").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = named($("who2"), "them"), theirs = new Set(groups[now].map((x) => x.n));
    say("try_found");
    [...list.children].forEach((li, i) => { li.className = theirs.has(i) ? "yes" : "no"; });
    const many = album.classList.contains("many");
    album.className = "album looking" + (many ? " many" : "");
    await wait(1100);
    album.className = "album found" + (theirs.size > 9 ? " many" : "");
    $("count").textContent = `${plural(theirs.size, "photo")} of ${name}`;
    $("endsays").textContent = `That's ${name}, in ${plural(theirs.size, "photo")} out of ${photos.length}.`;
    $("endmore").textContent = "The app looks through all the photos on your computer or hard drive. It gets some wrong, so you check them. Then you search by name, year or place.";
    show("end");
    $("endsays").focus({ preventScroll: true });
    if (innerWidth <= 900) album.scrollIntoView({ behavior: calm ? "auto" : "smooth", block: "start" });
  });
  $("again").addEventListener("click", () => {
    album.className = "album" + (photos.length > 12 ? " many" : "");
    $("count").textContent = `Your ${plural(photos.length, "photo")}`;
    pick((now + 1) % groups.length);
  });
}
