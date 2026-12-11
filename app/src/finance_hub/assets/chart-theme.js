// Chart colours and defaults, read from tokens.css so no view script names a
// colour. Chart.js derives hover shades by parsing colours itself and cannot
// parse oklch(), so each token is resolved to rgb() by painting it once.
(function () {
  const root = document.documentElement;
  const cache = new Map();
  const probe = document.createElement('canvas').getContext('2d', { willReadFrequently: true });

  function token(name) {
    return getComputedStyle(root).getPropertyValue(name).trim();
  }

  function rgb(name) {
    if (cache.has(name)) return cache.get(name);
    const value = token(name);
    probe.clearRect(0, 0, 1, 1);
    probe.fillStyle = value || 'transparent';
    probe.fillRect(0, 0, 1, 1);
    const [r, g, b] = probe.getImageData(0, 0, 1, 1).data;
    const resolved = { r, g, b };
    cache.set(name, resolved);
    return resolved;
  }

  // Roles: 'gain', 'loss', 'warn', 'accent', 'ink', 'ink-2', 'muted', 'rule',
  // 'paper-2', 'paper-3' (from --color-*) and 'grid', 'prior', 'other',
  // '1'..'8' (from --chart-*).
  function varFor(role) {
    const name = String(role);
    if (/^\d+$/.test(name) || ['grid', 'prior', 'other', 'scrim'].includes(name)) return `--chart-${name}`;
    return `--color-${name}`;
  }

  function color(role, alpha) {
    const { r, g, b } = rgb(varFor(role));
    return alpha == null ? `rgb(${r}, ${g}, ${b})` : `rgba(${r}, ${g}, ${b}, ${alpha})`;
  }

  const SLOTS = 8;
  // Fixed order, never cycled: past the eighth series everything is "other".
  function categorical(index) {
    return index >= 0 && index < SLOTS ? color(String(index + 1)) : color('other');
  }

  function applyDefaults() {
    if (!window.Chart) return;
    const d = window.Chart.defaults;
    d.font.family = token('--font-body');
    d.font.size = 12.5;
    d.color = color('muted');
    d.borderColor = color('grid');
    d.scale.grid.color = color('grid');
    d.plugins.legend.labels.boxWidth = 10;
    d.plugins.legend.labels.boxHeight = 10;
    d.plugins.legend.labels.color = color('ink-2');
    d.plugins.tooltip.backgroundColor = color('paper-3');
    d.plugins.tooltip.borderColor = color('rule');
    d.plugins.tooltip.borderWidth = 1;
    d.plugins.tooltip.titleColor = color('ink');
    d.plugins.tooltip.bodyColor = color('ink-2');
    d.plugins.tooltip.padding = 10;
    d.plugins.tooltip.cornerRadius = 6;
    d.plugins.tooltip.boxPadding = 4;
    d.elements.line.borderWidth = 2;
    d.elements.point.radius = 0;
    d.elements.point.hoverRadius = 4;
    d.elements.bar.borderRadius = 4;
    d.elements.arc.borderColor = color('paper-2');
    d.elements.arc.borderWidth = 2;
  }

  applyDefaults();
  window.NFChart = { color, categorical, token, slots: SLOTS, applyDefaults };
})();
