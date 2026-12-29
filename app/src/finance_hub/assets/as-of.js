/* The top bar's "as of" date. Report, Portfolio, Taxes and Retirement start
 * from it each time they open, and move when it changes, so the figures
 * compared across tabs line up. Each tab keeps its own date control as an
 * override until the top-bar date changes or the tab is opened again.
 *
 * Empty or today means the newest data. A past date lasts for this NOFACE
 * window only (sessionStorage), so the next start opens on today again.
 * Changes fire `noface:asof` on document; hub.js redraws the open tab.
 */
(() => {
  const KEY = 'noface.asOf';
  const ISO = /^\d{4}-\d{2}-\d{2}$/;
  const SETTLE_MS = 400;  // a typed year fires change on every digit
  const input = document.getElementById('hub-asof');
  const todayButton = document.getElementById('hub-asof-today');
  let timer = null;

  function today() {
    const now = new Date();
    const pad = n => String(n).padStart(2, '0');
    return `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())}`;
  }

  function usable(value) {
    return typeof value === 'string' && ISO.test(value) && value >= '1900-01-01'
      && !Number.isNaN(new Date(value + 'T00:00:00').getTime());
  }

  function stored() {
    try {
      const value = sessionStorage.getItem(KEY);
      return usable(value) ? value : null;
    } catch (e) { return null; }
  }

  // The date every tab follows, as YYYY-MM-DD; never later than today.
  function get() {
    const value = stored(), now = today();
    return value && value < now ? value : now;
  }

  function isToday() { return get() === today(); }

  function sync() {
    if (!input) return;
    input.max = today();
    input.value = get();
    if (todayButton) todayButton.hidden = isToday();
  }

  function set(value) {
    const before = get();
    const next = usable(value) && value < today() ? value : null;
    try {
      if (next) sessionStorage.setItem(KEY, next);
      else sessionStorage.removeItem(KEY);
    } catch (e) { /* optional */ }
    sync();
    if (get() !== before) {
      document.dispatchEvent(new CustomEvent('noface:asof', {detail: {date: get(), today: isToday()}}));
    }
  }

  if (input) {
    input.addEventListener('change', () => {
      clearTimeout(timer);
      const value = input.value;
      // A half-typed or cleared date waits; an empty field means today.
      if (value && !usable(value)) return;
      timer = setTimeout(() => set(value), SETTLE_MS);
    });
    input.addEventListener('blur', () => {
      if (timer) { clearTimeout(timer); timer = null; set(input.value); }
    });
  }
  if (todayButton) todayButton.addEventListener('click', () => { clearTimeout(timer); set(null); input && input.focus(); });

  sync();
  window.HubAsOf = {get, set, isToday, today};
})();
