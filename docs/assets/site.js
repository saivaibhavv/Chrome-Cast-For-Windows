// Chromecast Audio site: header, menu, reveal, accordion, settings tabs, the app preview, recommended download.
(() => {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => [...el.querySelectorAll(s)];
  const root = document.documentElement;

  // Motion follows the OS setting; ?motion=off / ?motion=on overrides it for testing.
  const reduced = () =>
    root.classList.contains("motion-off") ||
    (!root.classList.contains("motion-on") && matchMedia("(prefers-reduced-motion: reduce)").matches);

  // ---------- Header and mobile menu ----------
  const nav = $(".nav");
  const onScroll = () => nav.classList.toggle("scrolled", window.scrollY > 8);
  onScroll();
  window.addEventListener("scroll", onScroll, { passive: true });

  const menu = $(".menu-btn");
  const links = $(".nav-links");
  const narrow = matchMedia("(max-width: 860px)");
  // a closed phone menu leaves the tab order at once, while it is still fading out
  const syncMenu = () => { links.inert = narrow.matches && !nav.classList.contains("open"); };
  const setMenu = (open) => {
    nav.classList.toggle("open", open);
    menu.setAttribute("aria-expanded", String(open));
    syncMenu();
  };
  narrow.addEventListener("change", syncMenu);
  syncMenu();
  menu.addEventListener("click", () => setMenu(!nav.classList.contains("open")));
  $$(".nav-links a").forEach((a) => a.addEventListener("click", () => setMenu(false)));
  document.addEventListener("keydown", (e) => {
    if (e.key === "Escape" && nav.classList.contains("open")) { setMenu(false); menu.focus(); }
  });
  document.addEventListener("pointerdown", (e) => {
    if (nav.classList.contains("open") && !nav.contains(e.target)) setMenu(false);
  });

  // ---------- Reveal on scroll (stagger of 55 ms, the whole spread within 240 ms) ----------
  const reveal = $$(".reveal");
  if ("IntersectionObserver" in window) {
    const io = new IntersectionObserver((entries) => {
      entries.filter((e) => e.isIntersecting).forEach((e, i) => {
        e.target.style.setProperty("--delay", `${Math.min(i * 55, 220)}ms`);
        e.target.classList.add("in");
        io.unobserve(e.target);
      });
    }, { rootMargin: "0px 0px -6% 0px", threshold: 0.05 });
    reveal.forEach((el) => io.observe(el));
  } else {
    reveal.forEach((el) => el.classList.add("in"));
  }

  // ---------- Accordion: glide open, quick close, and it can turn around mid-way ----------
  const css = getComputedStyle(root);
  const token = (name) => css.getPropertyValue(name).trim();
  $$("details.acc").forEach((d) => {
    const summary = $("summary", d);
    const body = $(".acc-body", d);
    let anim = null;
    summary.addEventListener("click", (e) => {
      if (reduced() || !body.animate) {                     // the browser's own instant toggle
        anim?.cancel();                                     // settle anything still moving first
        anim = null;
        if (d.classList.contains("closing")) { d.classList.remove("closing"); d.open = false; }
        return;
      }
      e.preventDefault();
      const opening = !d.open || d.classList.contains("closing");
      const from = d.open ? body.getBoundingClientRect().height : 0;
      anim?.cancel();
      d.open = true;
      d.classList.toggle("closing", !opening);
      const to = opening ? body.scrollHeight : 0;
      const run = (easing) => body.animate(
        [{ height: `${from}px`, opacity: opening ? 0.4 : 1 }, { height: `${to}px`, opacity: opening ? 1 : 0 }],
        { duration: opening ? 410 : 120, easing, fill: opening ? "none" : "forwards" });
      try { anim = run(token(opening ? "--ease-glide" : "--ease-out")); }
      catch { anim = run("ease-out"); }                     // no linear() easing in this browser
      anim.onfinish = () => {
        if (!opening) { d.open = false; d.classList.remove("closing"); }
        anim.cancel();
        anim = null;
      };
    });
  });

  // ---------- Settings tabs ----------
  const tablist = $('[role="tablist"]');
  const tabs = $$('[role="tab"]', tablist);
  const select = (i, focus) => {
    tabs.forEach((t, k) => {
      const on = k === i;
      const panel = document.getElementById(t.getAttribute("aria-controls"));
      const was = !panel.hidden;
      t.setAttribute("aria-selected", String(on));
      t.tabIndex = on ? 0 : -1;
      panel.hidden = !on;
      panel.classList.toggle("entering", on && !was);
    });
    tablist.style.setProperty("--tab", i);
    if (focus) tabs[i].focus();
  };
  tabs.forEach((t, i) => {
    t.addEventListener("click", () => select(i));
    t.addEventListener("keydown", (e) => {
      const next = { ArrowRight: i + 1, ArrowLeft: i - 1, Home: 0, End: tabs.length - 1 }[e.key];
      if (next === undefined) return;
      e.preventDefault();
      select((next + tabs.length) % tabs.length, true);
    });
  });

  // ---------- Sliders ----------
  const fill = (range) => {
    const span = range.max - range.min || 1;
    range.style.setProperty("--fill", `${((range.value - range.min) / span) * 100}%`);
  };
  $$('input[type="range"]').forEach((r) => { fill(r); r.addEventListener("input", () => fill(r)); });

  const QUALITY = [["Very weak Wi-Fi", 32], ["Weak Wi-Fi", 64], ["Standard", 128], ["High", 192], ["Best", 256], ["Extreme", 320]];
  const quality = $("#quality");
  const showQuality = () => {
    const [name, kbps] = QUALITY[quality.value];
    $("#quality-name").textContent = name;
    $("#quality-rate").textContent = `${kbps} kbps`;
    quality.setAttribute("aria-valuetext", `${name}, ${kbps} kbps`);
  };
  quality.addEventListener("input", showQuality);
  showQuality();

  // ---------- The app preview (sample data, nothing is cast) ----------
  const demo = $(".demo");
  const toggle = $("#demo-toggle");
  const badge = $("#demo-badge");
  const title = $("#demo-title");
  const sub = $("#demo-sub");
  const timer = $("#demo-timer");
  const volume = $("#demo-volume");
  volume.addEventListener("input", () => { $("#demo-volume-out").textContent = `${volume.value}%`; });

  // waveform bars, shaded from the speaker's first hue to its second
  const wave = $(".wave");
  const BARS = matchMedia("(max-width: 560px)").matches ? 40 : 60;
  const bars = Array.from({ length: BARS }, (_, i) => {
    const bar = document.createElement("i");
    const t = i / (BARS - 1);
    bar.style.setProperty("--c", `color-mix(in srgb, color-mix(in srgb, var(--hue-2) ${Math.round(t * 100)}%, var(--hue-1)) ${Math.round(45 + t * 55)}%, transparent)`);
    wave.append(bar);
    return bar;
  });
  const wiggle = () => bars.forEach((b, i) => {
    const swell = 0.55 + 0.45 * Math.sin(i / 4.5 + performance.now() / 700);
    b.style.transform = `scaleY(${(0.1 + Math.random() * 0.9 * Math.max(0.2, swell)).toFixed(2)})`;
  });

  // three small live charts
  const walk = (last, lo, hi, step) => Math.min(hi, Math.max(lo, last + (Math.random() - 0.5) * step));
  const seed = (n, start, lo, hi, step) => {
    const out = [start];
    while (out.length < n) out.push(walk(out[out.length - 1], lo, hi, step));
    return out.reverse();                               // ends on `start`
  };
  const charts = $$(".chart").map((el) => {
    const kind = el.dataset.kind;
    const cfg = {
      latency: { lo: 28, hi: 52, step: 7, min: 18, max: 60, start: 38, label: (v) => `${Math.round(v)} ms` },
      level: { lo: -30, hi: -12, step: 11, min: -40, max: -6, start: -21, label: (v) => `−${Math.round(-v)} dB` },
      loss: { label: (v) => (v ? `${v} resent` : "Steady") },
    }[kind];
    const data = kind === "loss"
      ? Array.from({ length: 36 }, (_, i) => (i === 21 ? 2 : i === 29 ? 3 : 0))
      : seed(36, cfg.start, cfg.lo, cfg.hi, cfg.step);
    return { el, kind, cfg, data, at: null, value: $("b", el.parentElement), end: $(".end", el), cross: $(".cross", el) };
  });

  const draw = (c) => {
    const W = 100, H = 56, n = c.data.length;
    const svg = $("svg", c.el);
    if (c.kind === "loss") {
      $(".bars", svg).setAttribute("d", c.data.map((v, i) =>
        `M${((i + 0.5) * W) / n} ${H - 2}v${-(v ? 14 + v * 8 : 1)}`).join(""));
    } else {
      const y = (v) => H - 4 - ((v - c.cfg.min) / (c.cfg.max - c.cfg.min)) * (H - 10);
      const pts = c.data.map((v, i) => `${((i / (n - 1)) * W).toFixed(2)} ${y(v).toFixed(2)}`);
      $(".line", svg).setAttribute("d", `M${pts.join("L")}`);
      $(".area", svg).setAttribute("d", `M${pts.join("L")}L${W} ${H}L0 ${H}Z`);
      const i = c.at ?? n - 1;
      c.end.style.left = `${(i / (n - 1)) * 100}%`;
      c.end.style.top = `${(y(c.data[i]) / H) * 100}%`;
    }
    c.value.textContent = c.cfg.label(c.data[c.at ?? n - 1]);
  };

  charts.forEach((c) => {
    c.el.addEventListener("pointermove", (e) => {
      const box = c.el.getBoundingClientRect();
      const t = Math.min(1, Math.max(0, (e.clientX - box.left) / box.width));
      c.at = Math.round(t * (c.data.length - 1));
      c.cross.style.left = `${(c.at / (c.data.length - 1)) * 100}%`;
      c.el.classList.add("hover");
      draw(c);
    });
    c.el.addEventListener("pointerleave", () => { c.at = null; c.el.classList.remove("hover"); draw(c); });
    draw(c);
  });

  let state = "live";
  let seconds = 12 * 60 + 34;
  let connecting = 0;
  const clock = () => `${String(Math.floor(seconds / 60)).padStart(2, "0")}:${String(seconds % 60).padStart(2, "0")}`;
  const VIEW = {
    live: { badge: ["badge badge-ok", "Live"], title: "Casting to Living Room speaker", sub: "Living Room speaker · High · 192 kbps",
            button: ["btn btn-destructive", '<svg class="i" viewBox="0 0 16 16" aria-hidden="true"><rect x="3.5" y="3.5" width="9" height="9" rx="1.5"/></svg>Stop casting'] },
    idle: { badge: ["badge", "Ready"], title: "Ready to cast", sub: "Everything this PC plays will come out of the speaker.",
            button: ["btn btn-primary", '<svg class="i" viewBox="0 0 16 16" aria-hidden="true"><path d="M5 3.4v9.2a.6.6 0 0 0 .9.5l7.2-4.6a.6.6 0 0 0 0-1L5.9 2.9a.6.6 0 0 0-.9.5z"/></svg>Start casting'] },
    connecting: { badge: ["badge badge-info", "Connecting"], title: "Connecting…", sub: "Living Room speaker",
                  button: ["btn btn-secondary", '<span class="spinner" aria-hidden="true"></span>Cancel'] },
  };
  const show = (next) => {
    state = next;
    const v = VIEW[next];
    demo.dataset.state = next;
    badge.className = v.badge[0];
    badge.innerHTML = `<span class="dot"></span>${v.badge[1]}`;
    title.textContent = v.title;
    sub.textContent = v.sub;
    toggle.className = v.button[0];
    toggle.innerHTML = v.button[1];
    timer.hidden = next !== "live";
    timer.textContent = clock();
  };
  toggle.addEventListener("click", () => {
    clearTimeout(connecting);
    if (state !== "idle") return show("idle");
    show("connecting");
    connecting = setTimeout(() => { seconds = 0; show("live"); if (!reduced()) wiggle(); }, 1400);
  });

  // still frame first; it only moves while it is on screen and motion is allowed
  wiggle();
  let visible = true;
  if ("IntersectionObserver" in window) {
    new IntersectionObserver(([e]) => { visible = e.isIntersecting; }).observe(demo);
  }
  setInterval(() => { if (state === "live") { seconds += 1; timer.textContent = clock(); } }, 1000);
  setInterval(() => { if (state === "live" && visible && !document.hidden && !reduced()) wiggle(); }, 180);
  setInterval(() => {
    if (state !== "live" || !visible || document.hidden || reduced()) return;
    charts.forEach((c) => {
      c.data.shift();
      c.data.push(c.kind === "loss"
        ? (Math.random() < 0.04 ? 1 + Math.floor(Math.random() * 3) : 0)
        : walk(c.data[c.data.length - 1], c.cfg.lo, c.cfg.hi, c.cfg.step));
      draw(c);
    });
  }, 1000);

  // ---------- Highlight the right download for this PC (Chromium exposes the CPU architecture) ----------
  const pick = (arch) => {
    const card = $(`.dl[data-arch="${arch}"]`);
    if (!card) return;
    card.classList.add("recommended");
    $("[data-picked]").hidden = false;
  };
  if (navigator.userAgentData?.getHighEntropyValues) {
    navigator.userAgentData.getHighEntropyValues(["architecture", "bitness"])
      .then((v) => pick(v.architecture === "arm" ? "arm64" : "x64"))
      .catch(() => pick("x64"));
  } else {
    pick(/ARM64|aarch64/i.test(navigator.userAgent) ? "arm64" : "x64");
  }

  $$("[data-year]").forEach((el) => (el.textContent = new Date().getFullYear()));
})();
