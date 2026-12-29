// Runs tax-year.js with a stub top-bar "as of" date and prints, as JSON, the
// payload URLs it asked for and whether "Use the top-bar date" shows, for
// each date read from stdin. Used by test_hub_assets.py; needs only Node.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const {payload, dates} = JSON.parse(fs.readFileSync(0, 'utf8'));
const tick = () => new Promise(resolve => setImmediate(resolve));

(async () => {
  const out = [];
  for (const asOf of dates) {
    const elements = {};
    const element = id => (elements[id] ||= {
      id, hidden: false, textContent: '', innerHTML: '', disabled: false, value: '', dataset: {}, listeners: {},
      setAttribute() {}, removeAttribute() {}, focus() {}, addEventListener(t, f) { this.listeners[t] = f; },
      querySelector() { return null; }, querySelectorAll() { return []; },
    });
    const urls = [];
    Object.assign(globalThis, {
      window: {HubAsOf: {get: () => asOf, isToday: () => false}},
      document: {getElementById: element, querySelector: () => element('view-tax-year'), querySelectorAll: () => []},
      localStorage: {getItem: () => null, setItem() {}},
      setTimeout: () => 0,
      clearTimeout() {},
      fetch: url => {
        urls.push(url);
        const match = /year=(\d{4})/.exec(url);
        const body = {...payload, year: match ? Number(match[1]) : payload.year};
        return Promise.resolve({ok: true, status: 200, json: () => Promise.resolve(body)});
      },
    });
    new Function(source)();
    window.HubTaxYear.init();
    for (let i = 0; i < 6; i += 1) await tick();
    const first = {asOf, urls: urls.slice(), follow: !element('ty-asof-follow').hidden};
    // Picking another year makes it an override until the button is pressed.
    element('ty-year').listeners.change({target: {value: String(payload.years[payload.years.length - 1])}});
    for (let i = 0; i < 6; i += 1) await tick();
    first.followAfterPick = !element('ty-asof-follow').hidden;
    element('ty-asof-follow').listeners.click();
    for (let i = 0; i < 6; i += 1) await tick();
    first.followAfterReset = !element('ty-asof-follow').hidden;
    first.lastUrl = urls[urls.length - 1];
    out.push(first);
  }
  process.stdout.write(JSON.stringify(out));
})();
