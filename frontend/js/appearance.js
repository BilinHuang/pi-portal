(function () {
  try {
    var style = localStorage.getItem("pi_portal_style") || "ios";
    var theme = localStorage.getItem("pi_portal_theme") || "auto";
    document.documentElement.dataset.style = style;
    document.documentElement.dataset.theme = theme;
  } catch (_) {}
})();
