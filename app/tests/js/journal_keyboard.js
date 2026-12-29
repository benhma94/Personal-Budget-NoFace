// Runs journal.js against a stub DOM and a stub /api, presses review keys,
// and prints, as JSON, the API calls each key made and the rows the Review
// table drew. Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const elements = {};
function element(key) {
  if (!elements[key]) {
    elements[key] = {
      key, innerHTML: '', textContent: '', value: '', hidden: false, className: '', dataset: {},
      classList: {toggle() {}, add() {}, remove() {}, contains: () => true},
      addEventListener() {}, setAttribute() {}, removeAttribute() {}, insertAdjacentHTML() {},
      focus() {}, contains: () => false, scrollIntoView() {}, setSelectionRange() {},
    };
  }
  return elements[key];
}
const OVERLAY = 'dialog[open]';
const listeners = [];
const calls = [];
const transactions = [
  {fingerprint: 'a', txn_date: '2026-12-01', account: 'Cash', description: 'EXAMPLE MARKET', amount: -50, category: 'Food', note: 'Groceries', status: 'new', confidence: 0.92, suggest_reason: '5 of 5 past matches'},
  {fingerprint: 'b', txn_date: '2026-12-02', account: 'Cash', description: 'NEW PLACE', amount: -12, category: null, note: '', status: 'new', confidence: null},
  {fingerprint: 'c', txn_date: '2026-12-03', account: 'Cash', description: 'METRO TRANSIT', amount: -3.35, category: 'Transit', note: '', status: 'new', confidence: 0.6},
];
const candidates = {
  a: [{category: 'Food', source: 'history', confidence: 0.92}, {category: 'Dining', source: 'history', confidence: null}],
  b: [{category: 'Dining', source: 'model', confidence: null}, {category: 'Retired account', source: 'common', confidence: null}, {category: 'Food', source: 'common', confidence: null}],
  c: [{category: 'Transit', source: 'rule', confidence: 0.6}],
};

function respond(method, path, body) {
  if (path === '/api/accounts') return {accounts: ['Cash', 'Food', 'Dining', 'Transit'], kinds: {}};
  if (path === '/api/transactions') return transactions;
  if (path === '/api/rules') return [];
  if (path === '/api/transactions/candidates') return {fingerprint: body.fingerprint, candidates: candidates[body.fingerprint]};
  if (path === '/api/transactions/categorize') {
    body.fingerprints.forEach(fp => {
      const t = transactions.find(x => x.fingerprint === fp);
      Object.assign(t, {category: body.category, note: body.note, status: 'categorized'});
    });
    return {ok: true};
  }
  return {};
}

Object.assign(globalThis, {
  document: {
    querySelector: sel => (sel.includes(OVERLAY) ? (globalThis.overlay ? element('overlay') : null) : element(sel)),
    querySelectorAll: () => [],
    getElementById: element,
    addEventListener: (type, fn) => { if (type === 'keydown') listeners.push(fn); },
    body: element('body'),
    activeElement: null,
  },
  window: globalThis,
  fetch: (path, opts) => {
    const body = opts && opts.body ? JSON.parse(opts.body) : undefined;
    const method = (opts && opts.method) || 'GET';
    if (method !== 'GET') calls.push({path, body});
    return Promise.resolve({ok: true, json: () => Promise.resolve(respond(method, path, body))});
  },
});

const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const activeRow = () => {
  const html = element('#rv-table-wrap').innerHTML;
  const match = html.match(/<tr data-fp="(\w+)" class="rv-active"/);
  return match ? match[1] : null;
};
const picksRow = () => {
  const html = element('#rv-table-wrap').innerHTML;
  const match = html.match(/<tr class="rv-picks"[\s\S]*?<\/tr>/);
  return match ? (match[0].match(/rv-pick-name">([^<]+)</g) || []).map(s => s.slice(14, -1)) : null;
};

async function press(key, target = element('body'), extra = {}) {
  let prevented = false;
  const event = {key, target, ctrlKey: false, metaKey: false, altKey: false, defaultPrevented: false,
    preventDefault() { prevented = true; }, ...extra};
  calls.length = 0;
  for (const fn of listeners) await fn(event);
  for (let i = 0; i < 5; i++) await flush();
  return {key, prevented, calls: calls.slice(), active: activeRow(), picks: picksRow()};
}

(async () => {
  new Function(source)();
  await flush(); await flush();
  await window.HubJournal.openTab('review');
  await flush();
  const steps = [];
  steps.push(await press('j'));                                   // first row: a
  steps.push(await press('j', {tagName: 'INPUT', type: 'text'})); // typing: ignored
  steps.push(await press('j', element('body'), {ctrlKey: true})); // Ctrl+J: ignored
  globalThis.overlay = true;
  steps.push(await press('j'));                                   // dialog open: ignored
  globalThis.overlay = false;
  steps.push(await press('Enter'));                               // accept a's guess, move to b
  steps.push(await press('Enter'));                               // b has no guess: nothing posted
  steps.push(await press('2'));                                   // b: "Retired account" isn't an account, so 2 is Food
  steps.push(await press('k'));                                   // back up to b
  steps.push(await press('9'));                                   // out of range
  steps.push(await press('Escape'));                              // clears the cursor
  steps.push(await press('1'));                                   // no cursor: nothing
  process.stdout.write(JSON.stringify(steps));
})();
