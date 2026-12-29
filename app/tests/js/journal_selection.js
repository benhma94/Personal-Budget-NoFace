// Runs journal.js against a stub DOM and a stub /api, selects Review rows
// from the keyboard and the selection toolbar, and prints, as JSON, what
// each step posted, which rows the table marks selected and what the
// toolbar shows. Used by test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const elements = {};
function element(key) {
  if (!elements[key]) {
    elements[key] = {
      key, innerHTML: '', textContent: '', value: '', hidden: false, className: '', dataset: {},
      classList: {toggle() {}, add() {}, remove() {}, contains: () => true},
      handlers: {}, addEventListener(type, fn) { (this.handlers[type] = this.handlers[type] || []).push(fn); },
      setAttribute() {}, removeAttribute() {}, insertAdjacentHTML() {},
      focus() { globalThis.focused = key; }, contains: () => false, scrollIntoView() {}, setSelectionRange() {},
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
const tableHtml = () => element('#rv-table-wrap').innerHTML;
const activeRow = () => {
  const match = tableHtml().match(/<tr data-fp="(\w+)" class="rv-active[ "]/);
  return match ? match[1] : null;
};
const selectedRowsDrawn = () => [...tableHtml().matchAll(/<tr data-fp="(\w+)" class="[^"]*\brv-selected\b/g)].map(m => m[1]);
const bar = () => {
  const html = element('#rv-selbar-summary').innerHTML;
  const text = re => { const m = html.match(re); return m ? m[1] : null; };
  return {
    hidden: element('#rv-selbar').hidden,
    count: text(/rv-selbar-n">([^<]+)</),
    total: text(/rv-selbar-total[^"]*">([^<]+)</),
    top: text(/rv-stack-card--top[^"]*" data-depth="0">([^<]*)</),
    cards: (html.match(/rv-stack-card[ "]/g) || []).length,
    dropped: html.includes('rv-stack-card--new'),
    unignoreHidden: element('#rv-unignore').hidden,
  };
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
  return snapshot({key, prevented});
}
function snapshot(extra) {
  const out = {...extra, calls: calls.slice(), active: activeRow(), selected: selectedRowsDrawn(), bar: bar(), focused: globalThis.focused || null};
  globalThis.focused = null;
  return out;
}
async function click(sel) {
  calls.length = 0;
  for (const fn of element(sel).handlers.click || []) await fn({target: element(sel)});
  for (let i = 0; i < 5; i++) await flush();
  return snapshot({click: sel});
}

(async () => {
  new Function(source)();
  await flush(); await flush();
  await window.HubJournal.openTab('review');
  await flush();
  const shift = {shiftKey: true};
  const steps = [];
  steps.push(snapshot({start: true}));                              // 0 nothing selected: bar hidden
  steps.push(await press('j'));                                      // 1 cursor on a
  steps.push(await press('x'));                                      // 2 select a
  steps.push(await press('J', element('body'), shift));              // 3 Shift+J: b joins
  steps.push(await press('J', element('body'), shift));              // 4 Shift+J: c joins
  steps.push(await press('x'));                                      // 5 x on c lets it go
  steps.push(await press('x', {tagName: 'INPUT', type: 'text'}));    // 6 typing: ignored
  steps.push(await press('c'));                                      // 7 C: category box
  steps.push(await press('Escape'));                                 // 8 Esc clears the selection, keeps the cursor
  steps.push(await press('Escape'));                                 // 9 Esc again stops
  steps.push(await press('c'));                                      // 10 nothing selected: C does nothing
  steps.push(await press('j'));                                      // 11 cursor on a
  steps.push(await press('K', element('body'), shift));              // 12 Shift+K at the top: a only
  steps.push(await press('j'));                                      // 13 plain j moves without selecting
  steps.push(await press('x'));                                      // 14 select b
  element('#rv-bulk-category').value = 'Nowhere';
  steps.push(await click('#rv-apply'));                              // 15 not an account: nothing posted
  element('#rv-bulk-category').value = 'Dining';
  steps.push(await click('#rv-apply'));                              // 16 apply to a and b
  steps.push(await press('j'));                                      // 17 cursor to c
  steps.push(await press('x'));                                      // 18 select c
  steps.push(await click('#rv-ignore'));                             // 19 ignore c
  process.stdout.write(JSON.stringify(steps));
})();
