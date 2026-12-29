// Runs as-of.js against stub elements with a fixed clock, and prints, as
// JSON, what the top-bar date reads after each step and which changes fired
// `noface:asof`. Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const RealDate = Date;
class FixedDate extends RealDate {
  constructor(...args) { super(...(args.length ? args : ['2026-12-26T15:00:00'])); }
  static now() { return new RealDate('2026-12-26T15:00:00').getTime(); }
}
const store = {};
const timers = [];
function el() {
  return {hidden: false, value: '', max: '', listeners: {}, addEventListener(t, f) { this.listeners[t] = f; }, focus() {}};
}
const input = el(), today = el();
const fired = [];
Object.assign(globalThis, {
  Date: FixedDate,
  window: globalThis,
  document: {
    getElementById: id => ({'hub-asof': input, 'hub-asof-today': today}[id] || null),
    dispatchEvent: event => fired.push(event.detail),
  },
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init.detail; } },
  sessionStorage: {
    getItem: k => (k in store ? store[k] : null),
    setItem: (k, v) => { store[k] = String(v); },
    removeItem: k => { delete store[k]; },
  },
  setTimeout: fn => { timers.push(fn); return timers.length; },
  clearTimeout: () => { timers.length = 0; },
});

new Function(source)();
const steps = [];
function snap(label) {
  steps.push({label, get: window.HubAsOf.get(), isToday: window.HubAsOf.isToday(), input: input.value,
    max: input.max, todayHidden: today.hidden, stored: store['noface.asOf'] ?? null, fired: fired.length});
}
function type(value) { input.value = value; input.listeners.change(); }
function settle() { const run = timers.splice(0); run.forEach(fn => fn()); }

snap('start');
type('0002-06-30'); settle(); snap('typed year 2');   // an early digit: ignored
type('2025-06-30'); snap('typed, not settled');
settle(); snap('settled');
type('2025-06-30'); settle(); snap('same date again');
type('2027-01-01'); settle(); snap('future');
type('2024-03-31'); settle(); snap('past again');
today.listeners.click(); snap('today button');
store['noface.asOf'] = 'not-a-date'; snap('bad stored value');
process.stdout.write(JSON.stringify({steps, fired}));
