// Runs field-check.js against a stub input and message slot, and prints, as
// JSON, what each rule says for sample entries and what the field shows as
// it is typed in, left and fixed. Used by test_hub_assets.py; needs only Node.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
const RealDate = Date;
class FixedDate extends RealDate {
  constructor(...args) { super(...(args.length ? args : ['2026-12-27T10:00:00'])); }
  static now() { return new RealDate('2026-12-27T10:00:00').getTime(); }
}
const slot = {textContent: '', hidden: true};
const input = {
  value: '', attrs: {'aria-describedby': 'err-1'}, listeners: {}, focused: false,
  getAttribute(name) { return this.attrs[name] ?? null; },
  setAttribute(name, value) { this.attrs[name] = String(value); },
  addEventListener(type, fn) { (this.listeners[type] = this.listeners[type] || []).push(fn); },
  focus() { this.focused = true; },
};
Object.assign(globalThis, {
  Date: FixedDate,
  window: globalThis,
  document: {getElementById: id => (id === 'err-1' ? slot : null)},
});
new Function(source)();
const F = window.HubFieldCheck;

const rules = {
  amount: ['', '84.20', '1,234.5', '$12', '12..5', '84.205', '0', '-3', 'abc', '.5'].map(v => [v, F.amount(v)]),
  amountZero: ['0', '-0.01', ''].map(v => [v, F.amount(v, {min: 'zero'})]),
  amountOptional: ['', '-250', 'x'].map(v => [v, F.amount(v, {min: 'any', optional: true})]),
  parse: ['1,234.50', '$84.2', '12..5', '', '-3'].map(v => [v, F.parseAmount(v)]),
  date: ['', '2026-12-27', '1899-12-31', '2027-12-27', '2027-12-28', '20262-01-01'].map(v => [v, F.date(v)]),
  account: [
    ['', F.account('', ['Cash', 'Food'])],
    ['Fod', F.account('Fod', ['Cash', 'Food'])],
    ['Food', F.account('Food', ['Cash', 'Food'])],
    ['same', F.account('Cash', ['Cash', 'Food'], {other: 'Cash'})],
    ['category', F.account('', ['Cash'], {noun: 'category'})],
  ],
  name: ['', 'cash', 'Savings'].map(v => [v, F.newAccountName(v, ['Cash', 'Food'])]),
  pattern: [
    ['', 'contains'], ['COSTCO (', 'contains'], ['COSTCO (', 'regex'],
    ['(?i)costco\\s+(?P<n>\\d+)\\Z', 'regex'], ['[abc', 'regex'],
  ].map(([v, t]) => [v, t, F.pattern(v, t)]),
  toFix: [F.toFix(1), F.toFix(3)],
};

const shown = () => ({invalid: input.attrs['aria-invalid'], message: slot.hidden ? '' : slot.textContent});
const fire = type => (input.listeners[type] || []).forEach(fn => fn());
const steps = [];
const w = F.watch(input, v => F.amount(v));
steps.push(['drawn', shown()]);
input.value = '12.'; fire('input'); steps.push(['typing', shown()]);
input.value = '12..'; fire('input'); steps.push(['typing a slip', shown()]);
fire('blur'); steps.push(['left', shown()]);
input.value = '12.5'; fire('input'); steps.push(['fixed', shown()]);
input.value = ''; fire('input'); steps.push(['cleared', shown()]);
const fresh = {...input, value: 'x', attrs: {'aria-describedby': 'none'}, listeners: {}, focused: false};
const w2 = F.watch(fresh, v => F.amount(v));
const bad = F.checkAll([w, w2]);
process.stdout.write(JSON.stringify({rules, steps, bad, focusedFirst: input.focused, secondInvalid: fresh.attrs['aria-invalid']}));
