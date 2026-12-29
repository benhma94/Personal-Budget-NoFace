// Runs hold-confirm.js against a stub DOM with a fake clock, presses and
// holds a button in each of the ways a person can, and prints, as JSON, what
// happened after each step. Used by test_hub_assets.py; needs only Node.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');

let clock = 0;
let timers = [];
let nextId = 1;
function setTimeoutFake(fn, ms) { const id = nextId++; timers.push({id, at: clock + (ms || 0), fn}); return id; }
function clearTimeoutFake(id) { timers = timers.filter(t => t.id !== id); }
function advance(ms) {
  const end = clock + ms;
  for (;;) {
    timers.sort((a, b) => a.at - b.at || a.id - b.id);
    const next = timers[0];
    if (!next || next.at > end) break;
    timers.shift();
    clock = next.at;
    next.fn();
  }
  clock = end;
}

function makeButton(text, attrs) {
  const attributes = {...attrs};
  const button = {
    textContent: text,
    disabled: false,
    get dataset() { return {hold: attributes['data-hold']}; },
    getAttribute: name => (name in attributes ? attributes[name] : null),
    setAttribute: (name, value) => { attributes[name] = String(value); },
    removeAttribute: name => { delete attributes[name]; },
    hasAttribute: name => name in attributes,
    closest: selector => (selector === '[data-hold]' && 'data-hold' in attributes ? button : null),
    contains: node => node === button,
    events: [],
    refuse: false,
    dispatchEvent: event => {
      button.events.push(event.type);
      if (event.type === 'hold-check' && button.refuse) event.preventDefault();
      return !event.defaultPrevented;
    },
    attributes,
  };
  return button;
}

const listeners = {};
const live = {className: '', textContent: '', attrs: {}, setAttribute(n, v) { this.attrs[n] = v; }};
Object.assign(globalThis, {
  window: globalThis,
  setTimeout: setTimeoutFake,
  clearTimeout: clearTimeoutFake,
  getComputedStyle: () => ({getPropertyValue: name => (name === '--dur-hold' ? ' 800ms' : '')}),
  CustomEvent: class {
    constructor(type, init) { this.type = type; this.bubbles = !!(init && init.bubbles); this.cancelable = !!(init && init.cancelable); this.defaultPrevented = false; }
    preventDefault() { if (this.cancelable) this.defaultPrevented = true; }
  },
  document: {
    documentElement: {},
    body: {appendChild: node => { globalThis.liveAppended = node === live; }},
    createElement: () => live,
    addEventListener: (type, fn, capture) => { listeners[type] = {fn, capture}; },
  },
});
Date.now = () => clock;

eval(source); // eslint-disable-line no-eval

function fire(type, button, extra) {
  const event = {
    type, target: button, button: 0, isPrimary: true, key: '', repeat: false, relatedTarget: null,
    defaultPrevented: false, stopped: false,
    preventDefault() { this.defaultPrevented = true; },
    stopPropagation() { this.stopped = true; },
    stopImmediatePropagation() { this.stopped = true; },
    ...extra,
  };
  listeners[type].fn(event);
  return event;
}

const out = {captureAll: Object.values(listeners).every(l => l.capture === true)};
function snap(name, button, extra) {
  advance(50); // let the live region's text land
  out[name] = {
    text: button.textContent,
    label: button.getAttribute('aria-label'),
    armed: button.hasAttribute('data-armed'),
    holding: button.hasAttribute('data-holding'),
    confirms: button.events.filter(e => e === 'hold-confirm').length,
    live: live.textContent,
    ...extra,
  };
}

// 1. One press arms; a double-click's second press doesn't confirm.
const del = makeButton('Delete', {'data-hold': 'delete', 'aria-label': 'Delete scenario Plan A'});
const firstClick = fire('click', del);
snap('armed', del, {stopped: firstClick.stopped});
advance(100);
fire('click', del); // 150ms after the first press: a double-click
snap('doubleClick', del);
// 2. A second press after the guard confirms and restores the button.
advance(500);
fire('click', del);
snap('secondPress', del);

// 3. Arming times out after ARM_MS; the next press only arms again.
const rule = makeButton('Delete', {'data-hold': 'delete'});
fire('click', rule);
advance(4100);
snap('expired', rule);
fire('click', rule);
snap('rearmed', rule);
// 4. Escape puts an armed button back.
const esc = fire('keydown', rule, {key: 'Escape'});
snap('escaped', rule, {escapeHandled: esc.defaultPrevented && esc.stopped});

// 5. Holding for the full time confirms once; the click that follows is swallowed.
const post = makeButton('Post to workbook', {'data-hold': 'post'});
fire('pointerdown', post);
advance(400);
snap('midHold', post);
advance(400);
fire('pointerup', post);
fire('click', post);
snap('held', post);

// 6. Releasing early does nothing; its click then arms.
const write = makeButton('Write to workbook', {'data-hold': 'write'});
fire('pointerdown', write);
advance(300);
fire('pointerup', write);
advance(1000);
snap('releasedEarly', write);
fire('click', write);
snap('earlyThenClick', write);
fire('focusout', write, {relatedTarget: null});
snap('blurred', write);

// 7. Sliding off the button cancels the hold.
const slide = makeButton('Delete', {'data-hold': 'delete'});
fire('pointerdown', slide);
advance(200);
fire('pointerout', slide, {relatedTarget: {}});
advance(1000);
snap('slidOff', slide);

// 8. A disabled button is left alone; a held-down Enter doesn't repeat clicks.
const off = makeButton('Post to workbook', {'data-hold': 'post'});
off.disabled = true;
const offClick = fire('click', off);
fire('pointerdown', off);
advance(1000);
snap('disabled', off, {stopped: offClick.stopped});
// 9. A form with problems refuses 'hold-check': no hold, no arming, no confirm.
const blocked = makeButton('Write to workbook', {'data-hold': 'write'});
blocked.refuse = true;
fire('pointerdown', blocked);
advance(1000);
fire('click', blocked);
snap('refused', blocked, {checks: blocked.events.filter(e => e === 'hold-check').length});
// ...and a press after the problems are fixed arms as usual.
blocked.refuse = false;
fire('click', blocked);
snap('fixedThenPress', blocked);
const repeat = fire('keydown', del, {key: 'Enter', repeat: true});
const firstEnter = fire('keydown', del, {key: 'Enter', repeat: false});
out.enterRepeatBlocked = repeat.defaultPrevented && !firstEnter.defaultPrevented;
out.liveRegion = {appended: globalThis.liveAppended === true, role: live.attrs.role, ariaLive: live.attrs['aria-live'], className: live.className};

process.stdout.write(JSON.stringify(out));
