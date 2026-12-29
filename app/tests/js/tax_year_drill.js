// Draws one /api/tax-year/payload (stdin) with tax-year.js against stub DOM
// elements, presses each "room left" figure, and prints, as JSON, what each
// press handed the drill-down drawer. Used by test_hub_assets.py; Node only.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const body = JSON.parse(fs.readFileSync(0, 'utf8'));
const elements = {};
const listeners = [];
function element(id) {
  if (!elements[id]) {
    elements[id] = {
      id, hidden: false, textContent: '', innerHTML: '', disabled: false, dataset: {},
      setAttribute() {}, removeAttribute() {}, focus() {},
      addEventListener(type, handler) { if (id === 'view-tax-year' && type === 'click') listeners.push(handler); },
      querySelector() { return null; }, querySelectorAll() { return []; },
    };
  }
  return elements[id];
}
const stored = {'noface.taxYear': String(body.year)};
const opened = [];
Object.assign(globalThis, {
  window: {HubDrill: {open: args => opened.push(args)}},
  document: {
    getElementById: element,
    querySelector: () => element('view-tax-year'),
    querySelectorAll: () => [],
  },
  localStorage: {
    getItem: key => (key in stored ? stored[key] : null),
    setItem: (key, value) => { stored[key] = String(value); },
  },
  setTimeout: () => 0,
  clearTimeout() {},
  fetch: () => Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(body)}),
});

(async () => {
  new Function(source)();
  window.HubTaxYear.init();
  for (let i = 0; i < 5; i += 1) await new Promise(resolve => setImmediate(resolve));
  const stats = element('ty-stats').innerHTML;
  const kinds = [...stats.matchAll(/data-ty-drill="(\w+)"/g)].map(match => match[1]);
  for (const kind of kinds) {
    const target = {closest: selector => (selector === '[data-ty-drill]' ? {dataset: {tyDrill: kind}} : null)};
    listeners.forEach(handler => handler({target}));
  }
  process.stdout.write(JSON.stringify({kinds, opened}));
})().catch(error => { console.error(error); process.exit(1); });
