/* Motion polish: three small effects, each off under reduced motion.
 *
 *  - NFMotion.swap(el, html): replaces a region's content. When rows give way
 *    to an empty state (the last row was categorized, a search matched
 *    nothing), the empty line settles in: opacity and a 4px rise over
 *    --dur-short. A region that was already empty, or still loading, swaps
 *    at once, so nothing reveals on load.
 *  - NFMotion.burst(anchor, origin): a small burst of dots from a figure or
 *    the toast, the success signal when the review queue clears or a batch
 *    posts. The toast still says what happened; the burst only marks it.
 *  - Elastic list ends: a scroller in ELASTIC that the wheel pushes past its
 *    end stretches up to 24px and springs back. It stretches only when nothing
 *    else would scroll instead, so page scrolling never changes.
 *
 * Transform and opacity only. Colours and timings come from tokens.css.
 */
(() => {
  const EMPTY = '.nf-state--empty, td.empty, div.empty';
  const ELASTIC = '.table-wrap, .spending-legend, .hub-drill-body, .hub-settings-body, .hub-cmd-list, .combo-menu';
  const MAX_STRETCH = 24;   // px, the furthest a list end gives
  const PULL = 0.5;         // share of each wheel step that becomes stretch
  const RELEASE_MS = 120;   // the wheel has stopped: spring back
  const DOTS = 12;
  const stretch = new WeakMap();

  const reduced = () => Boolean(window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches);
  const token = name => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
  const ms = (name, fallback) => { const v = parseFloat(token(name)); return Number.isFinite(v) ? v : fallback; };

  // Damped stretch: grows quickly at first, never past `max`.
  function rubber(raw, max = MAX_STRETCH) {
    if (!raw) return 0;
    return Math.sign(raw) * max * (1 - 1 / (Math.abs(raw) / max + 1));
  }

  function hasData(el) { return el.children.length > 0 && !el.querySelector(EMPTY); }

  function settle(node) {
    if (!node || reduced() || typeof node.animate !== 'function') return null;
    return node.animate(
      [{opacity: 0, transform: 'translateY(4px)'}, {opacity: 1, transform: 'none'}],
      {duration: ms('--dur-short', 160), easing: token('--ease-out') || 'ease-out'});
  }

  // Returns true when the empty state settled in.
  function swap(el, html) {
    const had = hasData(el);
    el.innerHTML = html;
    const empty = had ? el.querySelector(EMPTY) : null;
    return Boolean(empty && settle(empty));
  }

  // Returns the number of dots drawn (0 when skipped).
  function burst(anchor, origin = 'center') {
    if (!anchor || reduced() || typeof anchor.getBoundingClientRect !== 'function') return 0;
    const r = anchor.getBoundingClientRect();
    if (!r.width && !r.height) return 0;
    const layer = document.createElement('div');
    layer.className = 'nf-burst';
    layer.setAttribute('aria-hidden', 'true');
    layer.style.left = `${origin === 'start' ? r.left : r.left + r.width / 2}px`;
    layer.style.top = `${r.top + r.height / 2}px`;
    const colours = ['--color-gain', '--color-accent', '--color-warn'].map(token);
    const duration = ms('--dur-burst', 520);
    let drawn = 0;
    for (let i = 0; i < DOTS; i++) {
      const dot = document.createElement('span');
      dot.className = 'nf-burst-dot';
      dot.style.background = colours[i % colours.length];
      layer.appendChild(dot);
      if (typeof dot.animate !== 'function') continue;
      const angle = (i / DOTS) * 2 * Math.PI;
      const dist = 24 + (i % 3) * 9;
      dot.animate(
        [{opacity: 1, transform: 'translate(0, 0) scale(1)'},
         {opacity: 0, transform: `translate(${(Math.cos(angle) * dist).toFixed(1)}px, ${(Math.sin(angle) * dist).toFixed(1)}px) scale(.4)`}],
        {duration, easing: token('--ease-out') || 'ease-out'});
      drawn++;
    }
    if (!drawn) return 0;
    document.body.appendChild(layer);
    setTimeout(() => layer.remove(), duration + 60);
    return drawn;
  }

  // ----------------------------------------------------- elastic list ends --
  const scrollsY = el => el.scrollHeight > el.clientHeight + 1;
  const atEdge = (el, dy) => (dy < 0 ? el.scrollTop <= 0 : el.scrollTop + el.clientHeight >= el.scrollHeight - 1);

  // Would the browser hand this wheel step to something behind the list?
  function chains(el, dy) {
    const behaviour = getComputedStyle(el).overscrollBehaviorY;
    if (behaviour === 'contain' || behaviour === 'none') return false;
    for (let p = el.parentElement; p && p !== document.body && p !== document.documentElement; p = p.parentElement) {
      const style = getComputedStyle(p);
      if ((style.overflowY === 'auto' || style.overflowY === 'scroll') && scrollsY(p) && !atEdge(p, dy)) return true;
      if (style.position === 'fixed') return false;
    }
    const page = document.scrollingElement || document.documentElement;
    return scrollsY(page) && !atEdge(page, dy);
  }

  function scrollerFor(target) {
    let el = target && target.closest ? target.closest(ELASTIC) : null;
    while (el && !scrollsY(el)) el = el.parentElement ? el.parentElement.closest(ELASTIC) : null;
    return el;
  }

  function release(el) {
    const s = stretch.get(el);
    if (!s) return;
    s.raw = 0;
    el.classList.add('nf-stretch-release');
    el.style.setProperty('--nf-stretch', '0px');
    s.timer = setTimeout(() => {
      if (s.raw) return;
      el.classList.remove('nf-stretching', 'nf-stretch-release');
      el.style.removeProperty('--nf-stretch');
    }, ms('--dur-long', 280));
  }

  // Returns the stretch applied in px (0 when the step was left alone).
  function onWheel(event) {
    if (event.ctrlKey || reduced()) return 0;  // Ctrl+wheel zooms
    const unit = event.deltaMode === 1 ? 16 : event.deltaMode === 2 ? 400 : 1;
    const dy = event.deltaY * unit;
    if (!dy || Math.abs(event.deltaX || 0) > Math.abs(event.deltaY)) return 0;
    const el = scrollerFor(event.target);
    if (!el || !atEdge(el, dy) || chains(el, dy)) return 0;
    const s = stretch.get(el) || {raw: 0, timer: 0};
    clearTimeout(s.timer);
    s.raw -= dy * PULL;  // pushing past the bottom lifts the rows
    const shown = rubber(s.raw);
    el.classList.remove('nf-stretch-release');
    el.classList.add('nf-stretching');
    el.style.setProperty('--nf-stretch', `${shown.toFixed(1)}px`);
    s.timer = setTimeout(() => release(el), RELEASE_MS);
    stretch.set(el, s);
    return shown;
  }

  document.addEventListener('wheel', onWheel, {passive: true, capture: true});

  window.NFMotion = {swap, settle, burst, rubber, onWheel, MAX_STRETCH};
})();
