// Runs hub.js's update code against stub DOM elements and prints, as JSON, what
// the banner and the foot show for each /api/update status read from stdin.
// Used by test_hub_updates.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const statuses = JSON.parse(fs.readFileSync(0, 'utf8'));
const elements = {};
function element(id) {
  if (!elements[id]) {
    elements[id] = {
      id, hidden: id === 'hub-update' || id === 'hub-foot', textContent: '', title: '',
      disabled: false, href: '', dataset: {}, attributes: {},
      setAttribute(name, value) { this.attributes[name] = value; },
      removeAttribute(name) { delete this.attributes[name]; },
      addEventListener() {}, classList: {toggle() {}}, querySelectorAll() { return []; },
    };
  }
  return elements[id];
}
const stored = {};
const storage = {
  getItem: key => (key in stored ? stored[key] : null),
  setItem: (key, value) => { stored[key] = String(value); },
  removeItem: key => { delete stored[key]; },
};
const polls = [];
let reply = statuses[0];
Object.assign(globalThis, {
  document: {getElementById: element, dispatchEvent() {}, addEventListener() {}},
  CustomEvent: class { constructor(name, options) { this.detail = options.detail; } },
  window: {HubBudget: {init() {}}, HubBudgetPlan: {init() {}}, addEventListener() {}},
  location: {hash: '#budget'},
  localStorage: storage,
  sessionStorage: storage,
  setTimeout: (_fn, ms) => { polls.push(ms); return polls.length; },
  clearTimeout() {},
  setInterval: () => 0,
  fetch: () => Promise.resolve({json: () => Promise.resolve(reply)}),
  confirm: () => true,
});

(async () => {
  new Function(source)();
  const seen = [];
  for (const status of statuses) {
    reply = status;
    await window.HubUpdates.load();
    await new Promise(resolve => setImmediate(resolve));
    seen.push({
      state: status.state,
      banner: !element('hub-update').hidden,
      title: element('hub-update-title').textContent,
      detail: element('hub-update-detail').textContent,
      restart: !element('hub-update-restart').hidden,
      foot: element('hub-update-state').textContent,
      next_poll_ms: polls[polls.length - 1],
    });
  }
  process.stdout.write(JSON.stringify(seen));
})().catch(error => { console.error(error); process.exit(1); });
