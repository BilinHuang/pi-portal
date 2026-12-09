(function () {
  var IOS27 = {
    radius: 24,
    refraction: 22,
    bezel: 0.3,
    curvature: 4,
    chroma: 0.1,
    blur: 2.5,
    specular: 0.6,
    tint: 0.14,
  };

  function applyEarlyVars() {
    var root = document.documentElement;
    var style = "ios";
    var theme = "auto";
    var optics = {};
    try {
      style = localStorage.getItem("pi_portal_style") || "ios";
      theme = localStorage.getItem("pi_portal_theme") || "auto";
      var raw = localStorage.getItem("pi_portal_lg_optics");
      if (raw) optics = JSON.parse(raw) || {};
    } catch (_) {}

    root.dataset.style = style;
    root.dataset.theme = theme;

    var r = Number.isFinite(Number(optics.radius)) ? Number(optics.radius) : IOS27.radius;
    var blur = Number.isFinite(Number(optics.blur)) ? Number(optics.blur) : IOS27.blur;
    var spec = Number.isFinite(Number(optics.specular)) ? Number(optics.specular) : IOS27.specular;
    var tint = Number.isFinite(Number(optics.tint)) ? Number(optics.tint) : IOS27.tint;

    root.style.setProperty("--lg-radius", r + "px");
    root.style.setProperty("--lg-frost", blur + "px");
    root.style.setProperty("--lg-specular", String(spec));
    root.style.setProperty("--lg-tint-alpha", String(tint));
    return style;
  }

  var moduleLoaded = false;
  function ensureLiquidGlassModule() {
    if (moduleLoaded) return;
    moduleLoaded = true;
    var s = document.createElement("script");
    s.type = "module";
    s.src = "/static/js/liquid-glass-theme.js?v=1.0";
    (document.head || document.documentElement).appendChild(s);
  }

  window.ensureLiquidGlassModule = ensureLiquidGlassModule;
  var initialStyle = applyEarlyVars();

  if (initialStyle === "liquid-glass") {
    ensureLiquidGlassModule();
  } else {
    document.addEventListener(
      "DOMContentLoaded",
      function () {
        if (
          document.documentElement.dataset.style === "liquid-glass" ||
          document.getElementById("modal-appearance")
        ) {
          ensureLiquidGlassModule();
        }
      },
      { once: true }
    );
  }
})();
