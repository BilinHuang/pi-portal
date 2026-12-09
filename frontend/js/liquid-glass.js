/**
 * liquid-glass.js — Physical refractive Liquid Glass optics engine for the web.
 * Adapted from liquidglass.dev (MIT License) with iOS 27 optical presets and
 * adaptive map-resolution clamping for mobile & desktop Safari/Chromium/Firefox.
 *
 * Renders identical Snell's-law meniscus refraction across Chromium (Blink),
 * WebKit (macOS Safari & all iOS browsers), and Gecko (Firefox) via runtime
 * RGB+A SVG feDisplacementMap generation (R/G = X/Y bend, B = directional rim
 * specular highlight, A = anti-aliased lens coverage).
 */

const NS = "http://www.w3.org/2000/svg";
const XLINK = "http://www.w3.org/1999/xlink";
const NEUTRAL = 128;
const MAP_CACHE_SIZE = 64;
const MAX_MAP_TEXELS = 960;

export const DEFAULTS = Object.freeze({
  x: 0,
  y: 0,
  width: 120,
  height: 64,
  radius: 24,
  refraction: 22,
  bezel: 0.3,
  curvature: 4,
  ior: 1.5,
  invert: false,
  chroma: 0.1,
  blur: 2.5,
  specular: 0.6,
  specularWidth: 2,
  lightAngle: -120,
  mapScale: 0,
});

/**
 * Official Apple iOS 27 Liquid Glass (.regular) calibrated material preset,
 * plus .clear and high-dispersion prism presets.
 */
export const IOS27_DEFAULTS = Object.freeze({
  radius: 24,
  refraction: 22,
  bezel: 0.3,
  curvature: 4,
  chroma: 0.1,
  blur: 2.5,
  specular: 0.6,
  tint: 0.14,
});

export const PRESETS = Object.freeze({
  ios27: IOS27_DEFAULTS,
  clear: Object.freeze({
    radius: 24,
    refraction: 28,
    bezel: 0.35,
    curvature: 4,
    chroma: 0.14,
    blur: 0.5,
    specular: 0.75,
    tint: 0.05,
  }),
  prism: Object.freeze({
    radius: 30,
    refraction: 40,
    bezel: 0.65,
    curvature: 3.5,
    chroma: 0.24,
    blur: 0,
    specular: 0.85,
    tint: 0.08,
  }),
});

const MAP_KEYS = [
  "width",
  "height",
  "radius",
  "bezel",
  "curvature",
  "ior",
  "invert",
  "specular",
  "specularWidth",
  "lightAngle",
];

export const engine = detectEngine();

function detectEngine() {
  if (typeof navigator === "undefined") return "unknown";
  const brands = navigator.userAgentData?.brands;
  if (brands?.some((b) => /Chromium/.test(b.brand))) return "blink";
  const ua = navigator.userAgent;
  if (/Firefox\//.test(ua)) return "gecko";
  // Every iOS browser runs on WebKit (CriOS/FxiOS/EdgiOS/Safari).
  if (/AppleWebKit\//.test(ua) && !/Chrome\/|Chromium\/|Edg\//.test(ua)) return "webkit";
  return /Chrome\//.test(ua) ? "blink" : "unknown";
}

/* ------------------------------------------------------------------------------------------------ */
/* Displacement map                                                                                 */
/* ------------------------------------------------------------------------------------------------ */

const profileCache = new Map();

// Normalised Snell's-law lateral bend m(s) for s = inset / bezel in [0, 1].
// Surface height profile: h(s) = (1 - (1 - s)^k)^(1/k).
function profileTable(curvature, ior) {
  const key = `${curvature}|${ior}`;
  let table = profileCache.get(key);
  if (table) return table;
  const N = 512;
  table = new Float32Array(N + 1);
  let max = 0;
  for (let i = 0; i <= N; i++) {
    const s = Math.min(i / N, 1 - 1e-6);
    const a = Math.pow(1 - s, curvature);
    const slope =
      Math.pow(1 - s, curvature - 1) *
      Math.pow(Math.max(1 - a, 1e-9), 1 / curvature - 1);
    const theta = Math.atan(slope);
    const refracted = Math.asin(Math.sin(theta) / ior);
    const bend = Math.tan(theta - refracted);
    table[i] = bend;
    if (bend > max) max = bend;
  }
  for (let i = 0; i <= N; i++) table[i] /= max || 1;
  table[N] = 0;
  profileCache.set(key, table);
  return table;
}

/**
 * Paint the RGB+A displacement map for a lens shape into a canvas.
 * R = horizontal bend, G = vertical bend, B = directional rim specular, A = mask.
 */
export function renderLensMap(options = {}, scale = 1) {
  const p = { ...DEFAULTS, ...options };
  const w = Math.max(2, Math.round(p.width * scale));
  const h = Math.max(2, Math.round(p.height * scale));
  const canvas = document.createElement("canvas");
  canvas.width = w;
  canvas.height = h;
  const ctx = canvas.getContext("2d");
  const image = ctx.createImageData(w, h);
  const px = image.data;

  const sx = p.width / w;
  const sy = p.height / h;
  const hw = p.width / 2;
  const hh = p.height / 2;
  const r = Math.max(0, Math.min(p.radius, hw, hh));
  const bezel = Math.max(0.5, p.bezel * Math.min(hw, hh));
  const table = profileTable(p.curvature, p.ior);
  const N = table.length - 1;
  const rimWidth = Math.max(0.5, p.specularWidth);
  const aa = Math.max(sx, sy);
  const angle = (p.lightAngle * Math.PI) / 180;
  const lx = Math.cos(angle);
  const ly = Math.sin(angle);
  const dir = p.invert ? -1 : 1;

  // Compute top-left quadrant only and mirror across both symmetry axes.
  const qw = Math.ceil(w / 2);
  const qh = Math.ceil(h / 2);
  for (let j = 0; j < qh; j++) {
    const y = (j + 0.5) * sy - hh;
    for (let i = 0; i < qw; i++) {
      const x = (i + 0.5) * sx - hw;
      const qx = -x - (hw - r);
      const qy = -y - (hh - r);
      const ox = Math.max(qx, 0);
      const oy = Math.max(qy, 0);
      const corner = Math.hypot(ox, oy);
      const dist = corner + Math.min(Math.max(qx, qy), 0) - r;
      const alpha = Math.min(1, Math.max(0, 0.5 - dist / aa));
      if (alpha <= 0) continue;

      let nx;
      let ny;
      if (qx > 0 && qy > 0) {
        nx = ox / corner;
        ny = oy / corner;
      } else if (qx > qy) {
        nx = 1;
        ny = 0;
      } else {
        nx = 0;
        ny = 1;
      }

      const inset = Math.max(0, -dist);
      const s = inset / bezel;
      const m = s >= 1 ? 0 : table[Math.min(N, Math.round(s * N))];
      const bx = Math.round(127 * m * nx * dir);
      const by = Math.round(127 * m * ny * dir);

      const crisp = Math.max(0, 1 - inset / rimWidth);
      const glow = Math.max(0, 1 - inset / (rimWidth * 5));
      const rim = p.specular * (crisp * crisp + 0.32 * glow * glow);
      const a = Math.round(alpha * 255);

      const i2 = w - 1 - i;
      const j2 = h - 1 - j;
      write(px, (j * w + i) * 4, NEUTRAL + bx, NEUTRAL + by, rimLight(rim, -nx * lx - ny * ly), a);
      if (i2 !== i) {
        write(px, (j * w + i2) * 4, NEUTRAL - bx, NEUTRAL + by, rimLight(rim, nx * lx - ny * ly), a);
      }
      if (j2 !== j) {
        write(px, (j2 * w + i) * 4, NEUTRAL + bx, NEUTRAL - by, rimLight(rim, -nx * lx + ny * ly), a);
      }
      if (i2 !== i && j2 !== j) {
        write(px, (j2 * w + i2) * 4, NEUTRAL - bx, NEUTRAL - by, rimLight(rim, nx * lx + ny * ly), a);
      }
    }
  }
  ctx.putImageData(image, 0, 0);
  return { canvas, width: w, height: h, scale };
}

function rimLight(rim, facing) {
  const shade = 0.12 + 0.88 * (facing > 0 ? facing : -0.42 * facing);
  return NEUTRAL + Math.round(127 * Math.min(1, rim * shade));
}

function write(px, o, r, g, b, a) {
  px[o] = r;
  px[o + 1] = g;
  px[o + 2] = b;
  px[o + 3] = a;
}

const mapCache = new Map();

function mapKeyOf(p, scale) {
  return MAP_KEYS.map((k) => p[k]).join("|") + "|" + scale.toFixed(3);
}

function lensMap(p, scale, key) {
  let entry = mapCache.get(key);
  if (entry) {
    mapCache.delete(key);
  } else {
    const url = renderLensMap(p, scale).canvas.toDataURL("image/png");
    entry = { key, url, decoded: false, ready: null };
    const img = new Image();
    img.src = url;
    entry.ready = img
      .decode()
      .catch(() => {})
      .then(() => {
        entry.decoded = true;
      });
    if (mapCache.size >= MAP_CACHE_SIZE) {
      mapCache.delete(mapCache.keys().next().value);
    }
  }
  mapCache.set(key, entry);
  return entry;
}

/* ------------------------------------------------------------------------------------------------ */
/* SVG filter                                                                                       */
/* ------------------------------------------------------------------------------------------------ */

let svgRoot = null;

function defsNode() {
  if (svgRoot?.isConnected) return svgRoot.firstChild;
  svgRoot = document.createElementNS(NS, "svg");
  svgRoot.setAttribute("aria-hidden", "true");
  svgRoot.setAttribute("width", "0");
  svgRoot.setAttribute("height", "0");
  svgRoot.style.cssText =
    "position:absolute;width:0;height:0;overflow:hidden;pointer-events:none";
  svgRoot.appendChild(document.createElementNS(NS, "defs"));
  (document.body || document.documentElement).appendChild(svgRoot);
  return svgRoot.firstChild;
}

function node(name, attrs) {
  const n = document.createElementNS(NS, name);
  for (const k in attrs) n.setAttribute(k, attrs[k]);
  return n;
}

const CHANNELS = [
  "1 0 0 0 0  0 0 0 0 0  0 0 0 0 0  0 0 0 1 0",
  "0 0 0 0 0  0 1 0 0 0  0 0 0 0 0  0 0 0 1 0",
  "0 0 0 0 0  0 0 0 0 0  0 0 1 0 0  0 0 0 1 0",
];

function buildGraph(filter, p) {
  filter.replaceChildren();
  const lensRect = [];
  const add = (name, attrs, inLens) => {
    const n = node(name, attrs);
    filter.appendChild(n);
    if (inLens) lensRect.push(n);
    return n;
  };

  add(
    "feFlood",
    { "flood-color": "rgb(128,128,128)", "flood-opacity": "1", result: "neutral" },
    true
  );
  const image = add(
    "feImage",
    { preserveAspectRatio: "none", result: "lensShape" },
    true
  );
  add(
    "feComposite",
    { in: "lensShape", in2: "neutral", operator: "over", result: "map" },
    true
  );
  const aspect =
    engine === "webkit"
      ? add("feColorMatrix", { in: "map", type: "matrix", result: "bend" }, true)
      : null;
  const bendMap = aspect ? "bend" : "map";

  let source = "SourceGraphic";
  let blur = null;
  if (p.blur > 0) {
    blur = add("feGaussianBlur", { in: "SourceGraphic", result: "frosted" });
    source = "frosted";
  }

  const displace = [];
  if (p.chroma > 0) {
    CHANNELS.forEach((values, i) => {
      displace.push(
        add(
          "feDisplacementMap",
          { in: source, in2: bendMap, xChannelSelector: "R", yChannelSelector: "G" },
          true
        )
      );
      add("feColorMatrix", { type: "matrix", values, result: `ch${i}` }, true);
    });
    add(
      "feComposite",
      {
        in: "ch0",
        in2: "ch1",
        operator: "arithmetic",
        k1: 0,
        k2: 1,
        k3: 1,
        k4: 0,
        result: "rg",
      },
      true
    );
    add(
      "feComposite",
      {
        in: "rg",
        in2: "ch2",
        operator: "arithmetic",
        k1: 0,
        k2: 1,
        k3: 1,
        k4: 0,
        result: "refracted",
      },
      true
    );
  } else {
    displace.push(
      add(
        "feDisplacementMap",
        {
          in: source,
          in2: bendMap,
          xChannelSelector: "R",
          yChannelSelector: "G",
          result: "refracted",
        },
        true
      )
    );
  }

  let lit = "refracted";
  if (p.specular > 0) {
    add(
      "feColorMatrix",
      {
        in: "map",
        type: "matrix",
        values: `0 0 0 0 1  0 0 0 0 1  0 0 0 0 1  0 0 2 0 ${-(2 * NEUTRAL) / 255}`,
        result: "rim",
      },
      true
    );
    add(
      "feComposite",
      {
        in: "rim",
        in2: "refracted",
        operator: "arithmetic",
        k1: 0,
        k2: 1,
        k3: 1,
        k4: 0,
        result: "lit",
      },
      true
    );
    lit = "lit";
  }

  add(
    "feComposite",
    { in: lit, in2: "lensShape", operator: "in", result: "lens" },
    true
  );
  add("feComposite", {
    in: "SourceGraphic",
    in2: "lensShape",
    operator: "out",
    result: "outside",
  });
  add("feComposite", { in: "lens", in2: "outside", operator: "over" });
  return { image, aspect, blur, displace, lensRect };
}

function bendScale(px, w, h) {
  if (engine === "webkit") {
    const m = Math.min(w, h);
    return { scale: (2 * px) / m, kx: m / w, ky: m / h };
  }
  if (engine === "gecko") {
    return {
      scale: (2 * px) / Math.sqrt((w * w + h * h) / 2),
      kx: 1,
      ky: 1,
    };
  }
  return { scale: (2 * px) / w, kx: 1, ky: 1 };
}

function setRect(n, x, y, w, h) {
  n.setAttribute("x", x);
  n.setAttribute("y", y);
  n.setAttribute("width", w);
  n.setAttribute("height", h);
}

/* ------------------------------------------------------------------------------------------------ */
/* Controller                                                                                       */
/* ------------------------------------------------------------------------------------------------ */

let uid = 0;

export function createGlass(target, options = {}) {
  const base = `lg${++uid}`;
  const mode = options.mode ?? "content";
  const fallback = options.fallback ?? "blur(16px) saturate(1.8)";
  const p = { ...DEFAULTS, ...pick(options) };
  const flags = {
    fit: !!options.fit,
    clip: !!options.clip,
    sync: !!options.sync,
    hidden: !!options.hidden,
  };
  const useBackdropURL = mode === "backdrop" && engine === "blink";
  const active = mode !== "backdrop" || useBackdropURL;

  if (!active) {
    target.style.backdropFilter = fallback;
    target.style.webkitBackdropFilter = fallback;
  }

  const filter = node("filter", {
    filterUnits: "objectBoundingBox",
    x: 0,
    y: 0,
    width: 1,
    height: 1,
    primitiveUnits: "objectBoundingBox",
    "color-interpolation-filters": "sRGB",
  });
  if (active) defsNode().appendChild(filter);

  let graph = null;
  let structure = "";
  let wanted = "";
  let requested = 0;
  let shown = { key: "", seq: -1 };
  let version = 0;
  let frame = 0;
  let settleTimers = [];
  let destroyed = false;
  let box = { width: target.offsetWidth, height: target.offsetHeight };

  const observer = active
    ? new ResizeObserver(() => {
        box = { width: target.offsetWidth, height: target.offsetHeight };
        schedule();
      })
    : null;
  observer?.observe(target);

  function settle() {
    settleTimers.forEach(clearTimeout);
    settleTimers = [60, 240].map((ms) => setTimeout(schedule, ms));
  }

  function show(entry, seq) {
    if (seq <= shown.seq || !graph) return false;
    graph.image.setAttribute("href", entry.url);
    graph.image.setAttributeNS(XLINK, "xlink:href", entry.url);
    shown = { key: entry.key, seq };
    settle();
    return true;
  }

  function flush() {
    frame = 0;
    if (destroyed || !active) return;
    if (flags.hidden) {
      if (useBackdropURL) {
        target.style.backdropFilter = "";
        target.style.webkitBackdropFilter = "";
      } else {
        target.style.filter = "";
      }
      if (flags.clip) target.style.clipPath = "inset(50%)";
      return;
    }
    const W = box.width || target.offsetWidth;
    const H = box.height || target.offsetHeight;
    if (W < 2 || H < 2) return;
    if (flags.fit) {
      p.x = 0;
      p.y = 0;
      p.width = W;
      p.height = H;
    }
    if (p.width < 2 || p.height < 2) return;

    const s = `${p.chroma > 0}|${p.blur > 0}|${p.specular > 0}`;
    if (s !== structure) {
      graph = buildGraph(filter, p);
      structure = s;
      shown = { key: "", seq: -1 };
      wanted = "";
    }

    const dpr = window.devicePixelRatio || 1;
    let scale = p.mapScale > 0 ? p.mapScale : Math.min(dpr, 2);
    const maxSide = Math.max(p.width, p.height);
    if (maxSide * scale > MAX_MAP_TEXELS) {
      scale = Math.max(0.3, MAX_MAP_TEXELS / maxSide);
    }

    const snap = (v) => Math.round(v * dpr) / dpr;
    const x = snap(p.x);
    const y = snap(p.y);
    const w = snap(p.width);
    const h = snap(p.height);

    const key = mapKeyOf({ ...p, width: w, height: h }, scale);
    if (wanted !== key) {
      wanted = key;
      const entry = lensMap({ ...p, width: w, height: h }, scale, key);
      const seq = ++requested;
      if (entry.decoded) show(entry, seq);
      else entry.ready.then(() => !destroyed && show(entry, seq) && schedule());
    }
    if (flags.clip) {
      const r = Math.min(p.radius, w / 2, h / 2);
      target.style.clipPath = `inset(${y}px ${W - x - w}px ${H - y - h}px ${x}px round ${r}px)`;
    }
    if (!shown.key) return;

    for (const n of graph.lensRect) setRect(n, x / W, y / H, w / W, h / H);
    const { scale: k, kx, ky } = bendScale(p.refraction, W, H);
    const scales =
      graph.displace.length === 3
        ? [k, k * (1 + p.chroma / 2), k * (1 + p.chroma)]
        : [k];
    graph.displace.forEach((n, i) => n.setAttribute("scale", scales[i]));
    if (graph.aspect) {
      graph.aspect.setAttribute(
        "values",
        `${kx} 0 0 0 ${(1 - kx) / 2}  0 ${ky} 0 0 ${(1 - ky) / 2}  0 0 1 0 0  0 0 0 1 0`
      );
    }
    if (graph.blur) {
      graph.blur.setAttribute("stdDeviation", `${p.blur / W} ${p.blur / H}`);
      const pad = Math.ceil(p.refraction * (1 + p.chroma) + 3 * p.blur);
      setRect(
        graph.blur,
        (x - pad) / W,
        (y - pad) / H,
        (w + 2 * pad) / W,
        (h + 2 * pad) / H
      );
    }

    filter.id = `${base}-v${++version}`;
    const ref = `url(#${filter.id})`;
    if (useBackdropURL) {
      target.style.backdropFilter = ref;
      target.style.webkitBackdropFilter = ref;
    } else {
      target.style.filter = ref;
    }
  }

  function schedule() {
    if (flags.sync) flush();
    else if (!frame) frame = requestAnimationFrame(flush);
  }

  schedule();

  return {
    update(next = {}) {
      const changes = pick(next);
      const hidden = next.hidden === undefined ? flags.hidden : !!next.hidden;
      if (
        hidden === flags.hidden &&
        Object.keys(changes).every((k) => changes[k] === p[k])
      ) {
        return;
      }
      Object.assign(p, changes);
      flags.hidden = hidden;
      schedule();
    },
    flush() {
      if (frame) cancelAnimationFrame(frame);
      flush();
    },
    get params() {
      return { ...p };
    },
    get filterId() {
      return filter.id;
    },
    destroy() {
      destroyed = true;
      if (frame) cancelAnimationFrame(frame);
      settleTimers.forEach(clearTimeout);
      observer?.disconnect();
      filter.remove();
      target.style.filter = "";
      target.style.backdropFilter = "";
      target.style.webkitBackdropFilter = "";
      if (flags.clip) target.style.clipPath = "";
    },
  };
}

function pick(o) {
  const out = {};
  for (const k in DEFAULTS) if (o[k] !== undefined) out[k] = o[k];
  return out;
}

/* ------------------------------------------------------------------------------------------------ */
/* Spring physics                                                                                   */
/* ------------------------------------------------------------------------------------------------ */

export const reducedMotion =
  typeof matchMedia === "function"
    ? matchMedia("(prefers-reduced-motion: reduce)")
    : { matches: false };

export function createSpring(
  initial,
  onUpdate,
  { stiffness = 520, damping = 38, mass = 1 } = {}
) {
  let value = initial;
  let velocity = 0;
  let target = initial;
  let frame = 0;
  let last = 0;

  function step(now) {
    let remaining = Math.min(0.1, (now - last) / 1000 || 1 / 60);
    last = now;
    while (remaining > 1e-6) {
      const dt = Math.min(1 / 120, remaining);
      const force = -stiffness * (value - target) - damping * velocity;
      velocity += (force / mass) * dt;
      value += velocity * dt;
      remaining -= dt;
    }
    if (Math.abs(velocity) < 0.01 && Math.abs(value - target) < 0.01) {
      value = target;
      velocity = 0;
      frame = 0;
      onUpdate(value, 0);
      return;
    }
    onUpdate(value, velocity);
    frame = requestAnimationFrame(step);
  }

  return {
    set(next, { immediate = false } = {}) {
      target = next;
      if (immediate || reducedMotion.matches) {
        if (frame) cancelAnimationFrame(frame);
        frame = 0;
        value = next;
        velocity = 0;
        onUpdate(value, 0);
        return;
      }
      if (!frame) {
        last = performance.now();
        frame = requestAnimationFrame(step);
      }
    },
    get value() {
      return value;
    },
    get target() {
      return target;
    },
    stop() {
      if (frame) cancelAnimationFrame(frame);
      frame = 0;
    },
  };
}
