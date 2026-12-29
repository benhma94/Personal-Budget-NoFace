// Runs command-bar.js against stub elements and prints, as JSON, the results
// it offers for each query read from stdin, and what Ctrl+K and Enter did.
// Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const queries = JSON.parse(fs.readFileSync(0, 'utf8'));
const log = [];
const views = ['budget', 'budget-plan', 'portfolio', 'retirement', 'tax-year', 'journal'];
const labels = ['Report', 'Budget', 'Portfolio', 'Retirement', 'Taxes', 'Journal'];
let shown = 'budget';
const sections = {};
views.forEach(v => { sections['view-' + v] = {classList: {contains: c => c === 'active' && shown === v}}; });
const buttons = views.map((view, i) => ({dataset: {view}, textContent: labels[i], click() { log.push('nav:' + view); shown = view; }}));
function el(extra = {}) {
  return {listeners: {}, value: '', innerHTML: '', open: false, addEventListener(t, f) { this.listeners[t] = f; },
    setAttribute() {}, removeAttribute() {}, focus() {}, select() {}, querySelector: () => null, ...extra};
}
const dialog = el({showModal() { this.open = true; log.push('open'); }, close() { this.open = false; log.push('close'); }});
const input = el();
const list = el();
const nav = el({querySelectorAll: () => buttons, querySelector: sel => buttons.find(b => sel.includes(`"${b.dataset.view}"`)) || null});
const settings = el({click() { log.push('settings'); }});
const ids = {'hub-cmd': dialog, 'hub-cmd-input': input, 'hub-cmd-list': list, 'hub-nav': nav, 'hub-settings-open': settings, ...sections};
const docListeners = [];
Object.assign(globalThis, {
  window: globalThis,
  document: {getElementById: id => ids[id] || null, addEventListener: (t, f) => docListeners.push(f), activeElement: null, contains: () => true},
  HubJournal: {
    tabs: () => [{tab: 'import', label: 'Import'}, {tab: 'review', label: 'Review'}],
    accounts: () => ['Cash', 'Groceries', 'Taxes Payable'],
    openTab: tab => log.push('journal-tab:' + tab),
    findTransactions: f => log.push('find:' + JSON.stringify(f)),
  },
});

(async () => {
  new Function(source)();
  const out = {results: {}};
  for (const q of queries) out.results[q] = window.HubCommandBar.commands(q).map(r => `${r.kind}|${r.label}`);
  const key = (k, extra = {}) => { let prevented = false; docListeners.forEach(f => f({key: k, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, preventDefault() { prevented = true; }, ...extra})); return prevented; };
  out.plainK = key('k');
  out.ctrlK = key('k', {ctrlKey: true});
  out.openAfterCtrlK = dialog.open;
  input.value = 'groc';
  input.listeners.input();
  input.listeners.keydown({key: 'Enter', preventDefault() {}});
  await new Promise(r => setTimeout(r, 5));
  key('K', {metaKey: true});
  input.value = 'dentist';
  input.listeners.input();
  input.listeners.keydown({key: 'ArrowUp', preventDefault() {}});
  input.listeners.keydown({key: 'Enter', preventDefault() {}});
  await new Promise(r => setTimeout(r, 5));
  key('k', {ctrlKey: true});
  input.value = 'tax';
  input.listeners.input();
  input.listeners.keydown({key: 'Enter', preventDefault() {}});
  await new Promise(r => setTimeout(r, 5));
  out.log = log;
  process.stdout.write(JSON.stringify(out));
})();
