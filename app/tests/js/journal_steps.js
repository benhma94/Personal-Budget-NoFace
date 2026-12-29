// Runs journal.js against a stub DOM and a stub /api, opens Journal steps,
// and prints, as JSON, what the step bar shows at each one: each step's
// state, note, mark, whether it's current and whether its line is filled.
// Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const path = require('path');
const source = fs.readFileSync(process.argv[2], 'utf8');
// journal.js checks typed fields with the hub's field-check.js, loaded first as in shell.html.
const checkSource = fs.readFileSync(path.join(path.dirname(process.argv[2]), 'field-check.js'), 'utf8');
function stub(extra = {}) {
  const attrs = {};
  return Object.assign({
    innerHTML: '', textContent: '', value: '', hidden: false, className: '', dataset: {}, attrs,
    classList: {toggle() {}, add() {}, remove() {}, contains: () => true},
    addEventListener() {}, insertAdjacentHTML() {}, focus() {}, contains: () => false,
    scrollIntoView() {}, setSelectionRange() {},
    setAttribute(k, v) { attrs[k] = v; }, getAttribute: k => attrs[k] ?? null, removeAttribute(k) { delete attrs[k]; },
    querySelector: () => stub(), querySelectorAll: () => [], closest: () => stub(),
  }, extra);
}
const elements = {};
const element = key => (elements[key] ||= stub());

const TABS = ['import', 'transfers', 'review', 'close', 'post'];
const steps = TABS.map(tab => {
  const parts = {button: stub({dataset: {tab, label: tab[0].toUpperCase() + tab.slice(1)}}),
    '.jn-step-note': stub(), '.jn-step-mark': stub()};
  return stub({dataset: {step: tab}, parts, querySelector: sel => parts[sel]});
});
const setup = ['rules', 'accounts'].map(tab => stub({dataset: {tab, label: tab[0].toUpperCase() + tab.slice(1)}}));

const transactions = [
  {fingerprint: 'a', txn_date: '2026-12-01', account: 'Cash', description: 'EXAMPLE MARKET', amount: -50, category: 'Food', note: '', status: 'new', confidence: 0.92},
  {fingerprint: 'b', txn_date: '2026-12-02', account: 'Cash', description: 'NEW PLACE', amount: -12, category: null, note: '', status: 'new', confidence: null},
  {fingerprint: 'c', txn_date: '2026-12-03', account: 'Cash', description: 'METRO', amount: -3, category: 'Transit', note: '', status: 'categorized'},
  {fingerprint: 'd', txn_date: '2026-12-04', account: 'Cash', description: 'TO SAVINGS', amount: -100, category: null, note: '', status: 'transfer'},
  {fingerprint: 'e', txn_date: '2026-12-04', account: 'Savings', description: 'FROM CASH', amount: 100, category: null, note: '', status: 'transfer'},
];
let suggested = [{outgoing: {}, incoming: {}}];

function respond(path) {
  if (path === '/api/accounts') return {accounts: ['Cash', 'Savings', 'Food', 'Transit'], kinds: {}};
  if (path === '/api/transactions') return transactions;
  if (path === '/api/transfers/suggested') return suggested;
  if (path === '/api/batches') return [];
  if (path.startsWith('/api/month-close')) return {reconciliations: {investment: {}, transit: {}}, closing_date: '2026-12-31'};
  return [];
}

Object.assign(globalThis, {
  document: {
    querySelector: element,
    querySelectorAll: sel => sel === '#tabs .jn-step' ? steps
      : sel === '#tabs .jn-setup-btn' ? setup
      : sel === '#tabs button' ? [...steps.map(s => s.parts.button), ...setup] : [],
    getElementById: element,
    addEventListener() {},
    body: element('body'),
    activeElement: null,
  },
  window: globalThis,
  fetch: path => Promise.resolve({ok: true, json: () => Promise.resolve(respond(path))}),
});

const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const snap = at => ({
  at,
  steps: steps.map(s => ({
    tab: s.dataset.step,
    state: s.dataset.state,
    passed: 'passed' in s.dataset,
    current: s.parts.button.attrs['aria-current'] || null,
    note: s.parts['.jn-step-note'].textContent,
    mark: s.parts['.jn-step-mark'].innerHTML.startsWith('<svg') ? 'check' : s.parts['.jn-step-mark'].innerHTML,
  })),
  setup: setup.map(b => b.attrs['aria-current'] || null),
});

(async () => {
  new Function(checkSource)();
  new Function(source)();
  for (let i = 0; i < 5; i++) await flush();
  const out = {tabs: window.HubJournal.tabs(), snaps: [snap('import')]};
  await window.HubJournal.openTab('review'); await flush();
  out.snaps.push(snap('review'));
  transactions.forEach(t => { if (t.status === 'new') t.status = 'categorized'; });
  suggested = [];
  await window.HubJournal.openTab('transfers'); await flush();
  out.snaps.push(snap('transfers'));
  await window.HubJournal.openTab('post'); await flush();
  out.snaps.push(snap('post'));
  await window.HubJournal.openTab('rules'); await flush();
  out.snaps.push(snap('rules'));
  process.stdout.write(JSON.stringify(out));
})();
