// Runs tax-year.js against stub DOM elements, draws one /api/tax-year/payload
// read from stdin, and prints, as JSON, the HTML of the room and lifetime
// tables. Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const body = JSON.parse(fs.readFileSync(0, 'utf8'));
const elements = {};
function element(id) {
  if (!elements[id]) {
    elements[id] = {
      id, hidden: false, textContent: '', innerHTML: '', disabled: false, dataset: {},
      setAttribute() {}, removeAttribute() {}, addEventListener() {}, focus() {},
      querySelector() { return null; }, querySelectorAll() { return []; },
    };
  }
  return elements[id];
}
const stored = {'noface.taxYear': String(body.year)};
Object.assign(globalThis, {
  window: {},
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
  process.stdout.write(JSON.stringify({
    room: element('ty-room-body').innerHTML,
    lifetime: element('ty-lifetime-body').innerHTML,
  }));
})().catch(error => { console.error(error); process.exit(1); });
