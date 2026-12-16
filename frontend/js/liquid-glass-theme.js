/**
 * liquid-glass-theme.js — System-wide Apple iOS 27 Liquid Glass renderer &
 * interactive optics playground controller for Pi 5 Portal.
 *
 * Supports both Mobile (iOS Safari / Android Chrome) and Desktop (Safari,
 * Chrome, Edge, Firefox) with zero external runtime dependencies.
 */

import {
  IOS27_DEFAULTS,
  PRESETS,
  createGlass,
  createSpring,
  engine,
  reducedMotion,
  renderLensMap,
} from "./liquid-glass.js?v=1.0";

export const OPTICS_STORAGE_KEY = "pi_portal_lg_optics";

export const SLIDER_SPECS = [
  { key: "radius", label: "圆角半径", en: "Corner radius", min: 0, max: 44, step: 1, decimals: 0 },
  { key: "refraction", label: "边缘折射", en: "Refraction", min: 0, max: 60, step: 1, decimals: 0 },
  { key: "bezel", label: "曲面倒角", en: "Bezel", min: 0.1, max: 1, step: 0.05, decimals: 2 },
  { key: "curvature", label: "表面曲率", en: "Curvature", min: 1.5, max: 8, step: 0.5, decimals: 1 },
  { key: "chroma", label: "光谱色散", en: "Chroma", min: 0, max: 0.5, step: 0.01, decimals: 2 },
  { key: "blur", label: "磨砂雾度", en: "Frost", min: 0, max: 8, step: 0.5, decimals: 1 },
  { key: "specular", label: "镜面高光", en: "Highlight", min: 0, max: 1, step: 0.05, decimals: 2 },
  { key: "tint", label: "材质浓度", en: "Tint", min: 0, max: 0.6, step: 0.02, decimals: 2 },
];

// Primary grouped surfaces refract the aligned spatial backdrop across ALL browsers (including iOS Safari).
const CARD_SELECTOR = [
  ".clock-card",
  ".service-card",
  ".admin-switch-panel",
  ".wxbot-panel",
  ".card",
  ".subapp-card",
  ".list-group",
  ".tier-col",
  ".resume-banner",
  ".studio-config-bar",
  ".back-link",
].join(",");

// Floating overlays sit over live scrolling DOM content.
const OVERLAY_SELECTOR = [
  ".top-nav",
  ".user-dropdown-menu",
  ".modal-card",
  ".cal-pop",
  ".player-dock",
  ".toast",
].join(",");

const INTERACTIVE_PRESS_SELECTOR =
  ".service-card:not(.service-card-unavailable), .back-link, .identity-capsule";

// WebKit SVG filter buffer safe bounds (prevents 4096px texture tiling on ultra-tall lists).
const MAX_SVG_FILTER_SIDE = 1280;
const MAX_SVG_FILTER_AREA = 980000;

const clamp = (v, lo, hi) => Math.min(hi, Math.max(lo, v));

export function loadSavedOptics() {
  const out = { ...IOS27_DEFAULTS };
  try {
    const raw = localStorage.getItem(OPTICS_STORAGE_KEY);
    if (raw) {
      const parsed = JSON.parse(raw);
      for (const spec of SLIDER_SPECS) {
        const val = Number(parsed?.[spec.key]);
        if (!Number.isNaN(val)) {
          out[spec.key] = clamp(val, spec.min, spec.max);
        }
      }
    }
  } catch (_) {}
  return out;
}

export function saveOptics(optics) {
  try {
    localStorage.setItem(OPTICS_STORAGE_KEY, JSON.stringify(optics));
  } catch (_) {}
}

export function applyOpticsCssVars(optics) {
  const root = document.documentElement;
  root.style.setProperty("--lg-radius", `${optics.radius}px`);
  root.style.setProperty("--lg-refraction", `${optics.refraction}px`);
  root.style.setProperty("--lg-bezel", String(optics.bezel));
  root.style.setProperty("--lg-curvature", String(optics.curvature));
  root.style.setProperty("--lg-chroma", String(optics.chroma));
  root.style.setProperty("--lg-frost", `${optics.blur}px`);
  root.style.setProperty("--lg-specular", String(optics.specular));
  root.style.setProperty("--lg-tint-alpha", String(optics.tint));
}

function isLightResolved() {
  const theme = document.documentElement.dataset.theme || "auto";
  if (theme === "light") return true;
  if (theme === "dark") return false;
  return window.matchMedia?.("(prefers-color-scheme: light)")?.matches ?? false;
}

/* ------------------------------------------------------------------------------------------------ */
/* Apple iOS 27 Spatial Silk-Arch Ambient Wallpaper                                                 */
/* ------------------------------------------------------------------------------------------------ */

let wallpaperUrl = "";
let wallpaperThemeKey = "";

/**
 * Generates an Apple iOS 27 layered translucent glass-arch spatial wallpaper
 * onto an offscreen canvas and encodes a shared Blob/Data URL. Crisp luminous
 * arch folds make Snell's-law rim refraction & chromatic dispersion clearly
 * visible on both stationary and scrolling cards across mobile and desktop.
 */
function generateSpatialWallpaperUrl(isLight) {
  const key = isLight ? "light" : "dark";
  if (wallpaperUrl && wallpaperThemeKey === key) return wallpaperUrl;

  const W = 1440;
  const H = 960;
  const canvas = document.createElement("canvas");
  canvas.width = W;
  canvas.height = H;
  const ctx = canvas.getContext("2d");

  // 1. Base spatial atmosphere gradient
  const base = ctx.createLinearGradient(0, 0, W, H);
  if (isLight) {
    base.addColorStop(0, "#e9f2fe");
    base.addColorStop(0.48, "#eef2fb");
    base.addColorStop(1, "#f5eefb");
  } else {
    base.addColorStop(0, "#040814");
    base.addColorStop(0.5, "#071024");
    base.addColorStop(1, "#090718");
  }
  ctx.fillStyle = base;
  ctx.fillRect(0, 0, W, H);

  // 2. Volumetric ambient color fields
  const blobs = isLight
    ? [
        { x: W * 0.16, y: H * 0.18, r: W * 0.48, c0: "rgba(56, 189, 248, 0.36)", c1: "rgba(56, 189, 248, 0)" },
        { x: W * 0.84, y: H * 0.24, r: W * 0.46, c0: "rgba(129, 140, 248, 0.32)", c1: "rgba(129, 140, 248, 0)" },
        { x: W * 0.28, y: H * 0.84, r: W * 0.5, c0: "rgba(45, 212, 191, 0.24)", c1: "rgba(45, 212, 191, 0)" },
        { x: W * 0.78, y: H * 0.78, r: W * 0.44, c0: "rgba(244, 114, 182, 0.22)", c1: "rgba(244, 114, 182, 0)" },
      ]
    : [
        { x: W * 0.16, y: H * 0.16, r: W * 0.5, c0: "rgba(10, 132, 255, 0.34)", c1: "rgba(10, 132, 255, 0)" },
        { x: W * 0.85, y: H * 0.25, r: W * 0.48, c0: "rgba(99, 102, 241, 0.30)", c1: "rgba(99, 102, 241, 0)" },
        { x: W * 0.24, y: H * 0.85, r: W * 0.52, c0: "rgba(6, 182, 212, 0.25)", c1: "rgba(6, 182, 212, 0)" },
        { x: W * 0.8, y: H * 0.8, r: W * 0.45, c0: "rgba(217, 70, 239, 0.18)", c1: "rgba(217, 70, 239, 0)" },
      ];

  for (const b of blobs) {
    const g = ctx.createRadialGradient(b.x, b.y, 0, b.x, b.y, b.r);
    g.addColorStop(0, b.c0);
    g.addColorStop(1, b.c1);
    ctx.fillStyle = g;
    ctx.fillRect(0, 0, W, H);
  }

  // 3. iOS 27 signature layered translucent silk glass arches with crisp caustic rims
  const arches = isLight
    ? [
        {
          y0: H * 0.28,
          cp1: [W * 0.28, H * -0.06],
          cp2: [W * 0.68, H * 0.52],
          y1: H * 0.18,
          fillTop: "rgba(255, 255, 255, 0.62)",
          fillBot: "rgba(186, 230, 253, 0.08)",
          rim: "rgba(255, 255, 255, 0.92)",
          accentRim: "rgba(14, 165, 233, 0.28)",
        },
        {
          y0: H * 0.54,
          cp1: [W * 0.34, H * 0.2],
          cp2: [W * 0.72, H * 0.82],
          y1: H * 0.42,
          fillTop: "rgba(224, 231, 255, 0.55)",
          fillBot: "rgba(255, 255, 255, 0.05)",
          rim: "rgba(255, 255, 255, 0.88)",
          accentRim: "rgba(99, 102, 241, 0.25)",
        },
        {
          y0: H * 0.78,
          cp1: [W * 0.25, H * 0.48],
          cp2: [W * 0.66, H * 1.02],
          y1: H * 0.68,
          fillTop: "rgba(255, 255, 255, 0.58)",
          fillBot: "rgba(251, 207, 232, 0.06)",
          rim: "rgba(255, 255, 255, 0.9)",
          accentRim: "rgba(236, 72, 153, 0.2)",
        },
        {
          y0: H * 0.12,
          cp1: [W * 0.48, H * 0.42],
          cp2: [W * 0.82, H * -0.05],
          y1: H * 0.34,
          fillTop: "rgba(191, 219, 254, 0.38)",
          fillBot: "rgba(255, 255, 255, 0)",
          rim: "rgba(255, 255, 255, 0.78)",
          accentRim: "rgba(59, 130, 246, 0.22)",
        },
      ]
    : [
        {
          y0: H * 0.26,
          cp1: [W * 0.28, H * -0.06],
          cp2: [W * 0.68, H * 0.54],
          y1: H * 0.16,
          fillTop: "rgba(56, 189, 248, 0.16)",
          fillBot: "rgba(10, 132, 255, 0.01)",
          rim: "rgba(125, 211, 252, 0.42)",
          accentRim: "rgba(56, 189, 248, 0.22)",
        },
        {
          y0: H * 0.52,
          cp1: [W * 0.35, H * 0.18],
          cp2: [W * 0.72, H * 0.84],
          y1: H * 0.4,
          fillTop: "rgba(129, 140, 248, 0.15)",
          fillBot: "rgba(79, 70, 229, 0.01)",
          rim: "rgba(196, 181, 253, 0.38)",
          accentRim: "rgba(99, 102, 241, 0.22)",
        },
        {
          y0: H * 0.78,
          cp1: [W * 0.24, H * 0.48],
          cp2: [W * 0.66, H * 1.04],
          y1: H * 0.66,
          fillTop: "rgba(34, 211, 238, 0.13)",
          fillBot: "rgba(217, 70, 239, 0.02)",
          rim: "rgba(165, 243, 252, 0.34)",
          accentRim: "rgba(232, 121, 249, 0.2)",
        },
        {
          y0: H * 0.14,
          cp1: [W * 0.48, H * 0.44],
          cp2: [W * 0.84, H * -0.04],
          y1: H * 0.34,
          fillTop: "rgba(96, 165, 250, 0.12)",
          fillBot: "rgba(15, 23, 42, 0)",
          rim: "rgba(186, 230, 253, 0.3)",
          accentRim: "rgba(59, 130, 246, 0.18)",
        },
      ];

  for (const a of arches) {
    ctx.save();
    ctx.beginPath();
    ctx.moveTo(-40, a.y0);
    ctx.bezierCurveTo(a.cp1[0], a.cp1[1], a.cp2[0], a.cp2[1], W + 40, a.y1);
    ctx.lineTo(W + 40, H + 40);
    ctx.lineTo(-40, H + 40);
    ctx.closePath();
    const fg = ctx.createLinearGradient(0, Math.min(a.y0, a.y1) - 60, 0, H);
    fg.addColorStop(0, a.fillTop);
    fg.addColorStop(0.55, a.fillBot);
    fg.addColorStop(1, "rgba(0,0,0,0)");
    ctx.fillStyle = fg;
    ctx.fill();

    // Crisp luminous fold edge for physical lens refraction
    ctx.beginPath();
    ctx.moveTo(-40, a.y0);
    ctx.bezierCurveTo(a.cp1[0], a.cp1[1], a.cp2[0], a.cp2[1], W + 40, a.y1);
    ctx.strokeStyle = a.accentRim;
    ctx.lineWidth = 5;
    ctx.stroke();

    ctx.beginPath();
    ctx.moveTo(-40, a.y0);
    ctx.bezierCurveTo(a.cp1[0], a.cp1[1], a.cp2[0], a.cp2[1], W + 40, a.y1);
    ctx.strokeStyle = a.rim;
    ctx.lineWidth = 1.6;
    ctx.stroke();
    ctx.restore();
  }

  wallpaperThemeKey = key;
  wallpaperUrl = canvas.toDataURL("image/jpeg", 0.92);
  return wallpaperUrl;
}

/* ------------------------------------------------------------------------------------------------ */
/* Adaptive Glass Surface                                                                           */
/* ------------------------------------------------------------------------------------------------ */

const activeSurfaces = new Set();
const hostSurfaceMap = new WeakMap();
let syncRaf = 0;

function requestAlignSync() {
  if (syncRaf) return;
  syncRaf = requestAnimationFrame(() => {
    syncRaf = 0;
    for (const s of activeSurfaces) {
      if (s.inView) s.align();
    }
  });
}

let viewportObserver = null;
function getViewportObserver() {
  if (viewportObserver || typeof IntersectionObserver === "undefined") {
    return viewportObserver;
  }
  viewportObserver = new IntersectionObserver(
    (entries) => {
      for (const entry of entries) {
        const surf = hostSurfaceMap.get(entry.target);
        if (!surf) continue;
        surf.inView = entry.isIntersecting;
        if (entry.isIntersecting) {
          surf.update();
        }
      }
    },
    { rootMargin: "220px 0px 220px 0px" }
  );
  return viewportObserver;
}

class AdaptiveGlassSurface {
  constructor(host, kind, getOptics, getBackdropImg) {
    this.host = host;
    this.kind = kind; // 'card' | 'overlay'
    this.getOptics = getOptics;
    this.getBackdropImg = getBackdropImg;
    this.bleed = kind === "overlay" ? 18 : 14;
    this.delta = { x: 0, y: 0, w: 0, h: 0 };
    this.inView = true;
    this.mode = null;
    this.glass = null;
    this.copy = null;
    this.lastKey = "";
    this.alignKey = "";

    this.root = document.createElement("span");
    this.root.className = `lg-surface lg-surface--${kind}`;
    this.root.setAttribute("aria-hidden", "true");
    this.root.style.setProperty("--lg-bleed", `${this.bleed}px`);

    this.shadow = document.createElement("span");
    this.shadow.className = "lg-surface__shadow";

    this.layer = document.createElement("span");
    this.layer.className = "lg-surface__glass";

    this.tint = document.createElement("span");
    this.tint.className = "lg-surface__tint";

    this.rim = document.createElement("span");
    this.rim.className = "lg-surface__rim";

    this.root.append(this.shadow, this.layer, this.tint, this.rim);
  }

  mount() {
    if (this.mounted) return;
    this.mounted = true;
    this.host.setAttribute("data-lg-mounted", this.kind);
    this.host.prepend(this.root);

    this.resizeObserver = new ResizeObserver(() => this.update());
    this.resizeObserver.observe(this.host);
    getViewportObserver()?.observe(this.host);

    if (this.host.matches(INTERACTIVE_PRESS_SELECTOR)) {
      this.attachPressSpring();
    }

    activeSurfaces.add(this);
    this.configureMode();
    this.update();
  }

  attachPressSpring() {
    const isPill =
      this.host.classList.contains("back-link") ||
      this.host.classList.contains("identity-capsule");
    const ampX = isPill ? 4 : 2.5;
    const ampY = isPill ? 1.8 : 1.2;
    this.pressSpring = createSpring(
      0,
      (p) => {
        this.delta.x = -ampX * p;
        this.delta.y = ampY * p;
        this.delta.w = ampX * 2 * p;
        this.delta.h = -ampY * 2 * p;
        this.update();
      },
      { stiffness: 560, damping: 34 }
    );
    this._onDown = () => this.pressSpring.set(1);
    this._onUp = () => this.pressSpring.set(0);
    this.host.addEventListener("pointerdown", this._onDown, { passive: true });
    this.host.addEventListener("pointerup", this._onUp, { passive: true });
    this.host.addEventListener("pointercancel", this._onUp, { passive: true });
    this.host.addEventListener("pointerleave", this._onUp, { passive: true });
  }

  computeOpticsForHost(W, H) {
    const base = this.getOptics();
    const isSmallPill = Math.min(W, H) <= 52;
    return {
      refraction: isSmallPill ? Math.round(base.refraction * 0.68) : base.refraction,
      bezel: isSmallPill ? clamp(base.bezel * 1.85, 0.25, 0.92) : base.bezel,
      curvature: base.curvature,
      chroma: base.chroma,
      blur: this.kind === "overlay" ? Math.max(base.blur, 1.5) : base.blur,
      specular: base.specular,
      specularWidth: isSmallPill ? 1.6 : 2.1,
      lightAngle: -120,
    };
  }

  configureMode(forceOversized = false) {
    this.glass?.destroy();
    this.glass = null;
    this.layer.className = "lg-surface__glass";
    this.layer.removeAttribute("style");
    this.layer.replaceChildren();
    this.copy = null;
    this.lastKey = "";
    this.alignKey = "";

    if (forceOversized) {
      this.mode = "frosted-tier";
      this.layer.classList.add("lg-surface__glass--frosted");
      return;
    }

    const backdropImg = this.getBackdropImg();
    if (this.kind === "overlay") {
      if (engine === "blink") {
        // Chromium refracts live scrolling DOM content directly via SVG backdrop-filter.
        this.mode = "backdrop";
        this.glass = createGlass(this.layer, {
          ...this.computeOpticsForHost(240, 80),
          mode: "backdrop",
          clip: true,
        });
      } else if (backdropImg) {
        // Safari / iOS & Firefox: combine live WebKit backdrop blur over scrolling DOM
        // with a translucent physical SVG-refracted meniscus rim layer.
        this.mode = "hybrid-overlay";
        this.layer.classList.add("lg-surface__glass--hybrid");
        this.copy = this.cloneImage(backdropImg);
        this.layer.appendChild(this.copy);
        this.glass = createGlass(this.layer, {
          ...this.computeOpticsForHost(240, 80),
          clip: true,
        });
      } else {
        this.mode = "frosted-tier";
        this.layer.classList.add("lg-surface__glass--frosted");
      }
    } else if (backdropImg) {
      // Primary cards refract an aligned copy of the spatial wallpaper identically in ALL engines.
      this.mode = "copy";
      this.copy = this.cloneImage(backdropImg);
      this.layer.appendChild(this.copy);
      this.glass = createGlass(this.layer, {
        ...this.computeOpticsForHost(280, 110),
        clip: true,
      });
    } else if (engine === "blink") {
      this.mode = "backdrop";
      this.glass = createGlass(this.layer, {
        ...this.computeOpticsForHost(280, 110),
        mode: "backdrop",
        clip: true,
      });
    } else {
      this.mode = "frosted-tier";
      this.layer.classList.add("lg-surface__glass--frosted");
    }
  }

  cloneImage(sourceImg) {
    const copy = sourceImg.cloneNode(false);
    copy.removeAttribute("id");
    copy.className = "lg-surface__copy";
    copy.alt = "";
    copy.style.objectFit = "cover";
    copy.setAttribute("aria-hidden", "true");
    return copy;
  }

  refreshBackdropImage() {
    if (!this.copy) return;
    const srcImg = this.getBackdropImg();
    if (srcImg && this.copy.src !== srcImg.src) {
      this.copy.src = srcImg.src;
      this.alignKey = "";
      this.align();
    }
  }

  placeBox(el, x, y, w, h, r) {
    el.style.width = `${w}px`;
    el.style.height = `${h}px`;
    el.style.borderRadius = `${r}px`;
    el.style.transform = `translate3d(${x}px, ${y}px, 0)`;
  }

  update(forceOptics = false) {
    if (!this.mounted || !this.host.isConnected) return;
    const W = this.host.offsetWidth;
    const H = this.host.offsetHeight;
    if (W < 2 || H < 2) return;

    const oversized =
      W > MAX_SVG_FILTER_SIDE ||
      H > MAX_SVG_FILTER_SIDE ||
      W * H > MAX_SVG_FILTER_AREA;
    if (oversized && this.mode !== "frosted-tier") {
      this.configureMode(true);
    } else if (!oversized && this.mode === "frosted-tier") {
      this.configureMode(false);
    }

    const d = this.delta;
    const x = this.bleed + d.x;
    const y = this.bleed + d.y;
    const w = Math.max(2, W + d.w);
    const h = Math.max(2, H + d.h);

    const cs = getComputedStyle(this.host);
    const cssRadius = parseFloat(cs.borderTopLeftRadius);
    const rawR = Number.isFinite(cssRadius) ? cssRadius : this.getOptics().radius;
    const r = Math.min(rawR, w / 2, h / 2);

    const optics = this.computeOpticsForHost(w, h);
    const key = `${x.toFixed(1)}|${y.toFixed(1)}|${w.toFixed(1)}|${h.toFixed(1)}|${r.toFixed(1)}|${optics.refraction}|${optics.bezel}|${optics.curvature}|${optics.chroma}|${optics.blur}|${optics.specular}`;

    if (forceOptics || key !== this.lastKey) {
      this.lastKey = key;
      this.placeBox(this.shadow, x, y, w, h, r);
      this.placeBox(this.tint, x, y, w, h, r);
      this.placeBox(this.rim, x, y, w, h, r);
      if (this.mode === "frosted-tier") {
        this.placeBox(this.layer, x, y, w, h, r);
      } else {
        this.glass?.update({
          x,
          y,
          width: w,
          height: h,
          radius: r,
          ...optics,
        });
      }
    }

    if (this.copy) {
      this.align();
    }
  }

  align() {
    if (!this.copy || !this.mounted) return;
    const src = this.getBackdropImg();
    if (!src) return;
    const lr = this.layer.getBoundingClientRect();
    if (!lr.width || !lr.height) return;
    const sw = window.innerWidth;
    const sh = window.innerHeight;
    const dx = -lr.left;
    const dy = -lr.top;
    const key = `${sw}|${sh}|${dx.toFixed(1)}|${dy.toFixed(1)}`;
    if (key === this.alignKey) return;
    this.alignKey = key;
    this.copy.style.width = `${sw}px`;
    this.copy.style.height = `${sh}px`;
    this.copy.style.transform = `translate3d(${dx}px, ${dy}px, 0)`;
  }

  destroy() {
    if (!this.mounted) return;
    this.mounted = false;
    this.pressSpring?.stop();
    if (this._onDown) {
      this.host.removeEventListener("pointerdown", this._onDown);
      this.host.removeEventListener("pointerup", this._onUp);
      this.host.removeEventListener("pointercancel", this._onUp);
      this.host.removeEventListener("pointerleave", this._onUp);
    }
    this.resizeObserver?.disconnect();
    getViewportObserver()?.unobserve(this.host);
    this.glass?.destroy();
    this.glass = null;
    this.root.remove();
    this.host.removeAttribute("data-lg-mounted");
    activeSurfaces.delete(this);
    hostSurfaceMap.delete(this.host);
  }
}

/* ------------------------------------------------------------------------------------------------ */
/* Global Theme Lifecycle & Playground Studio Controller                                            */
/* ------------------------------------------------------------------------------------------------ */

const LiquidGlassManager = {
  active: false,
  optics: loadSavedOptics(),
  ambientStage: null,
  ambientImg: null,
  domObserver: null,
  previewGlass: null,
  previewLensState: null,
  settingsInitialized: false,
  opticsRaf: 0,

  init() {
    applyOpticsCssVars(this.optics);
    this.bindGlobalListeners();
    this.initSettingsPanel();
    this.syncWithDocumentStyle();
  },

  syncWithDocumentStyle() {
    const isLg = document.documentElement.dataset.style === "liquid-glass";
    const panel = document.getElementById("lg-settings-panel");
    const modalCard = document.querySelector("#modal-appearance .modal-card");
    if (panel) panel.classList.toggle("hidden", !isLg);
    if (modalCard) modalCard.classList.toggle("modal-appearance-wide", isLg);

    if (isLg) {
      this.activate();
      this.refreshPreviewAndSliders();
    } else {
      this.deactivate();
    }
  },

  ensureBackdrop() {
    const url = generateSpatialWallpaperUrl(isLightResolved());
    if (!this.ambientStage || !this.ambientStage.isConnected) {
      this.ambientStage = document.createElement("div");
      this.ambientStage.id = "lg-ambient-stage";
      this.ambientStage.setAttribute("aria-hidden", "true");
      this.ambientImg = document.createElement("img");
      this.ambientImg.id = "lg-ambient-img";
      this.ambientImg.alt = "";
      this.ambientStage.appendChild(this.ambientImg);
      document.body.prepend(this.ambientStage);
    }
    if (this.ambientImg.src !== url) {
      this.ambientImg.src = url;
      const previewBg = document.getElementById("lg-preview-bg");
      if (previewBg) previewBg.src = url;
      for (const s of activeSurfaces) s.refreshBackdropImage();
    }
  },

  activate() {
    if (!document.body) return;
    applyOpticsCssVars(this.optics);
    this.ensureBackdrop();

    if (!this.active) {
      this.active = true;
      this.scanAndMount(document.body);
      this.startDomObserver();
    } else {
      this.scanAndMount(document.body);
      for (const s of activeSurfaces) s.update(true);
    }
  },

  deactivate() {
    if (!this.active) return;
    this.active = false;
    this.domObserver?.disconnect();
    this.domObserver = null;
    for (const s of [...activeSurfaces]) {
      s.destroy();
    }
    this.ambientStage?.remove();
    this.ambientStage = null;
    this.ambientImg = null;
  },

  shouldMountCard(el) {
    // Follow Apple WWDC Liquid Glass HIG: never stack glass-on-glass inside an already-mounted glass card.
    const parentGlass = el.parentElement?.closest("[data-lg-mounted]");
    if (parentGlass) return false;
    // Skip Novel Reader main pane when user picked explicit Sepia / OLED reading paper.
    if (
      (document.body.classList.contains("theme-sepia") ||
        document.body.classList.contains("theme-oled")) &&
      el.classList.contains("reader-content-card")
    ) {
      return false;
    }
    return true;
  },

  mountElement(el, kind) {
    if (!this.active || hostSurfaceMap.has(el)) return;
    if (kind === "card" && !this.shouldMountCard(el)) return;
    const surf = new AdaptiveGlassSurface(
      el,
      kind,
      () => this.optics,
      () => this.ambientImg
    );
    hostSurfaceMap.set(el, surf);
    surf.mount();
  },

  scanAndMount(root) {
    if (!this.active || !(root instanceof Element || root instanceof Document)) return;
    if (root instanceof Element) {
      if (root.matches(OVERLAY_SELECTOR)) this.mountElement(root, "overlay");
      else if (root.matches(CARD_SELECTOR)) this.mountElement(root, "card");
    }
    root.querySelectorAll?.(OVERLAY_SELECTOR).forEach((el) => this.mountElement(el, "overlay"));
    root.querySelectorAll?.(CARD_SELECTOR).forEach((el) => this.mountElement(el, "card"));

    // Prune detached surfaces cleanly
    for (const s of [...activeSurfaces]) {
      if (!s.host.isConnected) s.destroy();
    }
  },

  startDomObserver() {
    if (this.domObserver) return;
    let pendingScan = false;
    this.domObserver = new MutationObserver((mutations) => {
      if (!this.active) return;
      let needsScan = false;
      for (const m of mutations) {
        if (m.type === "childList") {
          for (const n of m.addedNodes) {
            if (
              n instanceof Element &&
              !n.classList.contains("lg-surface") &&
              n.id !== "lg-ambient-stage" &&
              n.tagName !== "svg"
            ) {
              needsScan = true;
              break;
            }
          }
        } else if (m.type === "attributes" && m.target instanceof Element) {
          const surf = hostSurfaceMap.get(m.target);
          if (surf) requestAnimationFrame(() => surf.update());
        }
        if (needsScan) break;
      }
      if (needsScan && !pendingScan) {
        pendingScan = true;
        requestAnimationFrame(() => {
          pendingScan = false;
          this.scanAndMount(document.body);
        });
      }
    });
    this.domObserver.observe(document.body, {
      childList: true,
      subtree: true,
      attributes: true,
      attributeFilter: ["class"],
    });
  },

  setOptics(next, { persist = true } = {}) {
    for (const spec of SLIDER_SPECS) {
      if (next[spec.key] !== undefined) {
        const v = Number(next[spec.key]);
        if (!Number.isNaN(v)) {
          this.optics[spec.key] = clamp(v, spec.min, spec.max);
        }
      }
    }
    applyOpticsCssVars(this.optics);
    if (persist) saveOptics(this.optics);

    if (!this.opticsRaf) {
      this.opticsRaf = requestAnimationFrame(() => {
        this.opticsRaf = 0;
        for (const s of activeSurfaces) {
          if (s.inView) s.update(true);
        }
        this.updatePlaygroundPreview();
        this.updatePresetButtonsState();
      });
    }
  },

  /* ---------------------------------------------------------------------------------------------- */
  /* Interactive Settings Playground (Sliders + Draggable Lens + Live Displacement Map)             */
  /* ---------------------------------------------------------------------------------------------- */

  initSettingsPanel() {
    if (this.settingsInitialized) return;
    const panel = document.getElementById("lg-settings-panel");
    if (!panel) return;
    this.settingsInitialized = true;

    // 1. Build 8 optical sliders
    const grid = document.getElementById("lg-sliders-grid");
    if (grid) {
      grid.replaceChildren();
      for (const spec of SLIDER_SPECS) {
        const item = document.createElement("div");
        item.className = "lg-param-item";
        const id = `lg-slider-${spec.key}`;
        item.innerHTML = `
          <div class="lg-param-head">
            <label for="${id}">
              <span class="lg-param-zh">${spec.label}</span>
              <span class="lg-param-en">${spec.en}</span>
            </label>
            <output id="lg-out-${spec.key}" for="${id}"></output>
          </div>
          <div class="lg-range-wrap">
            <input
              type="range"
              id="${id}"
              class="lg-range-input"
              data-lg-key="${spec.key}"
              min="${spec.min}"
              max="${spec.max}"
              step="${spec.step}"
            />
          </div>
        `;
        grid.appendChild(item);

        const input = item.querySelector("input");
        input.addEventListener("input", () => {
          const val = Number(input.value);
          this.syncSingleSliderVisual(spec, input, val);
          this.setOptics({ [spec.key]: val });
        });
      }
    }

    // 2. Bind preset buttons & reset button
    panel.querySelectorAll("[data-lg-preset]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const presetName = btn.getAttribute("data-lg-preset");
        const preset = PRESETS[presetName] || IOS27_DEFAULTS;
        this.setOptics(preset);
        this.syncSlidersFromOptics();
      });
    });

    document.getElementById("lg-btn-reset")?.addEventListener("click", () => {
      this.setOptics(IOS27_DEFAULTS);
      this.syncSlidersFromOptics();
    });

    // 3. Setup interactive draggable preview stage + live displacement map canvas
    const stage = document.getElementById("lg-preview-stage");
    const content = document.getElementById("lg-preview-content");
    const outline = document.getElementById("lg-preview-outline");
    const previewBg = document.getElementById("lg-preview-bg");
    const mapCanvas = document.getElementById("lg-displacement-map");

    if (previewBg) {
      previewBg.src = generateSpatialWallpaperUrl(isLightResolved());
    }

    if (stage && content && outline) {
      const state = { x: 0, y: 0, w: 148, h: 92, press: 0, ready: false };
      this.previewLensState = state;

      const renderLensPos = () => {
        if (!this.previewGlass) return;
        const sw = stage.clientWidth;
        const sh = stage.clientHeight;
        if (!sw || !sh) return;
        state.w = clamp(Math.round(sw * 0.56), 112, 176);
        state.h = clamp(Math.round(sh * 0.64), 74, 98);
        const w = state.w * (1 + 0.06 * state.press);
        const h = state.h * (1 - 0.04 * state.press);
        const cx = clamp(state.x, w / 2 + 6, sw - w / 2 - 6);
        const cy = clamp(state.y, h / 2 + 6, sh - h / 2 - 6);
        const x = cx - w / 2;
        const y = cy - h / 2;
        const r = Math.min(this.optics.radius, w / 2, h / 2);

        this.previewGlass.update({
          x,
          y,
          width: w,
          height: h,
          radius: r,
          refraction: this.optics.refraction,
          bezel: this.optics.bezel,
          curvature: this.optics.curvature,
          chroma: this.optics.chroma,
          blur: this.optics.blur,
          specular: this.optics.specular,
          specularWidth: 2,
          lightAngle: -120,
        });
        outline.style.width = `${w}px`;
        outline.style.height = `${h}px`;
        outline.style.borderRadius = `${r}px`;
        outline.style.transform = `translate3d(${x}px, ${y}px, 0)`;
      };

      const sx = createSpring(0, (v) => {
        state.x = v;
        renderLensPos();
      }, { stiffness: 320, damping: 28 });
      const sy = createSpring(0, (v) => {
        state.y = v;
        renderLensPos();
      }, { stiffness: 320, damping: 28 });
      const sp = createSpring(0, (v) => {
        state.press = v;
        renderLensPos();
      }, { stiffness: 580, damping: 34 });

      state.center = (immediate = false) => {
        const sw = stage.clientWidth;
        const sh = stage.clientHeight;
        if (!sw || !sh) return;
        sx.set(sw * 0.5, { immediate });
        sy.set(sh * 0.5, { immediate });
      };
      state.render = renderLensPos;

      this.previewGlass = createGlass(content, {
        width: state.w,
        height: state.h,
        radius: this.optics.radius,
        refraction: this.optics.refraction,
        bezel: this.optics.bezel,
        curvature: this.optics.curvature,
        chroma: this.optics.chroma,
        blur: this.optics.blur,
        specular: this.optics.specular,
        specularWidth: 2,
      });

      const movePointer = (e) => {
        const rect = stage.getBoundingClientRect();
        sx.set(e.clientX - rect.left);
        sy.set(e.clientY - rect.top);
      };

      stage.addEventListener("pointerdown", (e) => {
        sp.set(1);
        movePointer(e);
      });
      stage.addEventListener("pointermove", (e) => {
        if (e.pointerType === "mouse" || e.buttons > 0) {
          movePointer(e);
        }
      });
      stage.addEventListener("pointerup", () => sp.set(0));
      stage.addEventListener("pointercancel", () => sp.set(0));
      stage.addEventListener("pointerleave", () => {
        sp.set(0);
        state.center(false);
      });

      new ResizeObserver(() => {
        if (!state.ready && stage.clientWidth > 0) {
          state.ready = true;
          state.center(true);
        } else {
          renderLensPos();
        }
      }).observe(stage);
    }

    if (mapCanvas) {
      new ResizeObserver(() => this.drawDisplacementMap()).observe(mapCanvas);
    }

    this.syncSlidersFromOptics();
    this.updatePresetButtonsState();
  },

  syncSingleSliderVisual(spec, input, val) {
    const out = document.getElementById(`lg-out-${spec.key}`);
    if (out) {
      out.textContent =
        spec.decimals === 0
          ? String(Math.round(val))
          : Number(val.toFixed(spec.decimals)).toString();
    }
    const pct = ((val - spec.min) / (spec.max - spec.min || 1)) * 100;
    input.style.setProperty("--lg-fill-pct", `${clamp(pct, 0, 100).toFixed(2)}%`);
  },

  syncSlidersFromOptics() {
    for (const spec of SLIDER_SPECS) {
      const input = document.getElementById(`lg-slider-${spec.key}`);
      if (!input) continue;
      const val = this.optics[spec.key];
      input.value = String(val);
      this.syncSingleSliderVisual(spec, input, val);
    }
  },

  updatePresetButtonsState() {
    const panel = document.getElementById("lg-settings-panel");
    if (!panel) return;
    panel.querySelectorAll("[data-lg-preset]").forEach((btn) => {
      const name = btn.getAttribute("data-lg-preset");
      const preset = PRESETS[name];
      if (!preset) return;
      const matches = SLIDER_SPECS.every(
        (s) => Math.abs((this.optics[s.key] ?? 0) - (preset[s.key] ?? 0)) < 1e-4
      );
      btn.classList.toggle("active", matches);
    });
  },

  drawDisplacementMap() {
    const map = document.getElementById("lg-displacement-map");
    if (!map || !map.clientWidth || !map.clientHeight) return;
    const dpr = Math.min(window.devicePixelRatio || 1, 2);
    const W = Math.round(map.clientWidth * dpr);
    const H = Math.round(map.clientHeight * dpr);
    if (map.width !== W) map.width = W;
    if (map.height !== H) map.height = H;

    const ctx = map.getContext("2d");
    ctx.fillStyle = "rgb(128, 128, 128)";
    ctx.fillRect(0, 0, W, H);

    const lensW = 200;
    const lensH = 128;
    const scaledR = Math.min(
      Math.round(this.optics.radius * 1.45),
      lensW / 2,
      lensH / 2
    );
    const { canvas } = renderLensMap(
      {
        width: lensW,
        height: lensH,
        radius: scaledR,
        refraction: this.optics.refraction,
        bezel: this.optics.bezel,
        curvature: this.optics.curvature,
        chroma: this.optics.chroma,
        blur: this.optics.blur,
        specular: this.optics.specular,
        specularWidth: 2.2,
        lightAngle: -120,
      },
      1
    );

    const s = Math.min(W / canvas.width, H / canvas.height) * 0.84;
    ctx.imageSmoothingEnabled = true;
    ctx.imageSmoothingQuality = "high";
    ctx.drawImage(
      canvas,
      (W - canvas.width * s) / 2,
      (H - canvas.height * s) / 2,
      canvas.width * s,
      canvas.height * s
    );
  },

  updatePlaygroundPreview() {
    this.drawDisplacementMap();
    if (this.previewLensState?.render) {
      this.previewLensState.render();
    }
  },

  refreshPreviewAndSliders() {
    this.initSettingsPanel();
    this.syncSlidersFromOptics();
    this.updatePresetButtonsState();
    requestAnimationFrame(() => {
      if (this.previewLensState && !this.previewLensState.ready) {
        this.previewLensState.ready = true;
        this.previewLensState.center?.(true);
      }
      this.updatePlaygroundPreview();
    });
  },

  bindGlobalListeners() {
    if (this._bound) return;
    this._bound = true;

    window.addEventListener("scroll", requestAlignSync, {
      capture: true,
      passive: true,
    });
    window.addEventListener("resize", () => {
      requestAlignSync();
      for (const s of activeSurfaces) {
        if (s.inView) s.update();
      }
    });
    document.addEventListener("animationend", requestAlignSync, { passive: true });
    document.addEventListener("transitionend", requestAlignSync, { passive: true });

    // Subtle Apple iOS 27 directional specular tracking on pointer / device tilt
    if (!reducedMotion.matches) {
      let sheenRaf = 0;
      window.addEventListener(
        "pointermove",
        (e) => {
          if (!this.active || sheenRaf) return;
          sheenRaf = requestAnimationFrame(() => {
            sheenRaf = 0;
            const nx = e.clientX / (window.innerWidth || 1) - 0.5;
            const ny = e.clientY / (window.innerHeight || 1) - 0.5;
            const angle = Math.round(135 + nx * 28 - ny * 18);
            document.documentElement.style.setProperty("--lg-rim-angle", `${angle}deg`);
          });
        },
        { passive: true }
      );

      window.addEventListener(
        "deviceorientation",
        (e) => {
          if (!this.active || e.gamma == null || sheenRaf) return;
          sheenRaf = requestAnimationFrame(() => {
            sheenRaf = 0;
            const tilt = clamp(e.gamma, -35, 35);
            const angle = Math.round(135 + tilt * 0.75);
            document.documentElement.style.setProperty("--lg-rim-angle", `${angle}deg`);
          });
        },
        { passive: true }
      );
    }

    // Watch <html data-style / data-theme> changes across any page
    new MutationObserver((mutations) => {
      for (const m of mutations) {
        if (m.attributeName === "data-style") {
          this.syncWithDocumentStyle();
        } else if (m.attributeName === "data-theme" && this.active) {
          this.ensureBackdrop();
        }
      }
    }).observe(document.documentElement, {
      attributes: true,
      attributeFilter: ["data-style", "data-theme"],
    });

    // OS dark/light scheme change when data-theme="auto"
    window
      .matchMedia?.("(prefers-color-scheme: light)")
      ?.addEventListener?.("change", () => {
        if (this.active) this.ensureBackdrop();
      });

    // Cross-tab optics & style sync
    window.addEventListener("storage", (e) => {
      if (e.key === OPTICS_STORAGE_KEY) {
        this.optics = loadSavedOptics();
        this.setOptics(this.optics, { persist: false });
        this.syncSlidersFromOptics();
      } else if (e.key === "pi_portal_style" && e.newValue) {
        document.documentElement.dataset.style = e.newValue;
      } else if (e.key === "pi_portal_theme" && e.newValue) {
        document.documentElement.dataset.theme = e.newValue;
      }
    });
  },
};

if (document.readyState === "loading") {
  document.addEventListener("DOMContentLoaded", () => LiquidGlassManager.init(), {
    once: true,
  });
} else {
  LiquidGlassManager.init();
}

window.PiLiquidGlass = LiquidGlassManager;
export default LiquidGlassManager;
