// Runs field-check.js and journal.js against a stub DOM, opens Post, types
// into Manual entry and presses Write, and prints, as JSON, the messages each
// field shows, the to-fix line and the API calls made. Used by
// test_hub_assets.py; needs only Node, no browser.
const fs = require('fs');

const [checkSource, journalSource] = [fs.readFileSync(process.argv[2], 'utf8'), fs.readFileSync(process.argv[3], 'utf8')];
const elements = {};
function stub(key, extra = {}) {
  return Object.assign({
    key, innerHTML: '', textContent: '', value: '', hidden: false, className: '', dataset: {}, attrs: {}, listeners: {},
    classList: {toggle() {}, add() {}, remove() {}, contains: () => true},
    addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
    setAttribute(name, value) { this.attrs[name] = String(value); },
    getAttribute(name) { return this.attrs[name] ?? null; },
    removeAttribute(name) { delete this.attrs[name]; },
    insertAdjacentHTML() {}, focus() { globalThis.focused = this.key; }, contains: () => false,
    scrollIntoView() {}, setSelectionRange() {}, closest: () => panel,
  }, extra);
}
function element(key) { return elements[key] || (elements[key] = stub(key)); }
const panel = stub('panel');
const rows = {};

// The Manual entry inputs, read back out of the drawn markup.
let parsedFrom = null, fields = [];
function manualFields() {
  const html = element('#view').innerHTML;
  if (html === parsedFrom) return fields;
  parsedFrom = html;
  fields = [];
  const re = /<tr data-i="(\d+)">([\s\S]*?)<\/tr>/g;
  let row;
  while ((row = re.exec(html))) {
    const i = row[1];
    const tr = rows[i] || (rows[i] = {dataset: {i}});
    for (const input of row[2].matchAll(/<input[^>]*class="mn-field[^"]*"[^>]*>/g)) {
      const tag = input[0];
      const key = tag.match(/data-key="(\w+)"/)[1];
      const errId = tag.match(/aria-describedby="([^"]+)"/)[1];
      const value = (tag.match(/value="([^"]*)"/) || [, ''])[1];
      const el = stub(`${i}.${key}`, {value, dataset: {key}, closest: sel => (sel === 'tr' ? tr : panel)});
      el.attrs['aria-describedby'] = errId;
      element(errId).hidden = true;
      fields.push(el);
    }
  }
  return fields;
}

const calls = [];
function respond(method, path) {
  if (path === '/api/accounts') return {accounts: ['Cash', 'Food', 'Chequing'], kinds: {}};
  if (path === '/api/transactions' || path === '/api/rules' || path === '/api/batches') return [];
  if (path === '/api/journal/manual') return {line_count: 1, first_row: 10, last_row: 10};
  return {};
}
Object.assign(globalThis, {
  window: globalThis,
  document: {
    querySelector: sel => element(sel),
    querySelectorAll: sel => (sel === '.mn-field' ? manualFields() : []),
    getElementById: id => element(id),
    addEventListener() {},
    body: element('body'),
    activeElement: null,
  },
  confirm: () => true,
  fetch: (path, opts) => {
    const method = (opts && opts.method) || 'GET';
    const body = opts && opts.body ? JSON.parse(opts.body) : undefined;
    if (method !== 'GET') calls.push({path, body});
    return Promise.resolve({ok: true, json: () => Promise.resolve(respond(method, path, body))});
  },
});

const flush = () => new Promise(resolve => setTimeout(resolve, 0));
const field = key => manualFields().find(f => f.dataset.key === key);
const fire = (el, type) => (el.listeners[type] || []).forEach(fn => fn());
// Write is hold-to-confirm (hold-confirm.js): a finished hold or second press
// first asks 'hold-check', then sends 'hold-confirm' unless that was refused.
function press(el) {
  const check = {defaultPrevented: false, preventDefault() { this.defaultPrevented = true; }};
  (el.listeners['hold-check'] || []).forEach(fn => fn(check));
  if (!check.defaultPrevented) (el.listeners['hold-confirm'] || []).forEach(fn => fn({}));
}
function type(key, value) { const el = field(key); el.value = value; fire(el, 'input'); fire(panel, 'input'); }
function leave(key) { fire(field(key), 'blur'); fire(panel, 'focusout'); }
function snap(label) {
  const shown = {};
  for (const f of manualFields()) {
    const slot = element(f.attrs['aria-describedby']);
    if (!slot.hidden) shown[f.dataset.key] = slot.textContent;
  }
  return {label, shown, toFix: element('#mn-to-fix').textContent, calls: calls.map(c => c.path)};
}

(async () => {
  new Function(checkSource)();
  new Function(journalSource)();
  await flush(); await flush();
  await window.HubJournal.openTab('post');
  await flush();
  const steps = [snap('opened')];
  type('debit', 'Fod'); steps.push(snap('typing an account'));
  leave('debit'); steps.push(snap('left the account'));
  type('debit', 'Food'); steps.push(snap('fixed the account'));
  type('credit', 'Food'); leave('credit'); steps.push(snap('same account both sides'));
  type('credit', 'Chequing'); type('amount', '12..5'); leave('amount'); steps.push(snap('bad amount'));
  press(element('#mn-write')); await flush();
  steps.push({...snap('pressed write with problems'), focused: globalThis.focused});
  type('amount', '1,084.20'); type('note', 'Market'); steps.push(snap('all fixed'));
  press(element('#mn-write')); await flush(); await flush();
  steps.push({...snap('pressed write'), body: calls.length ? calls[calls.length - 1].body : null});
  process.stdout.write(JSON.stringify(steps));
})();
