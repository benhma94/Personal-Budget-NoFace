// Runs motion.js against stub elements and prints, as JSON, what each effect
// did: which swaps settled an empty state, how many burst dots were drawn,
// and how far each wheel step stretched a list. Used by test_hub_assets.py;
// needs only Node, no browser.
const fs = require('fs');

const source = fs.readFileSync(process.argv[2], 'utf8');
let reduce = false;
const timers = [];
const animations = [];
const tokens = {'--dur-short': '160ms', '--dur-long': '280ms', '--dur-burst': '520ms', '--ease-out': 'cubic-bezier(0.16, 1, 0.3, 1)',
  '--color-gain': 'g', '--color-accent': 'a', '--color-warn': 'w'};

function node(props = {}) {
  const classes = new Set();
  const vars = {};
  const n = {
    children: [], parentElement: null, style: {setProperty(k, v) { vars[k] = v; }, removeProperty(k) { delete vars[k]; }},
    vars, attrs: {}, computed: {overflowY: 'visible', overscrollBehaviorY: 'auto', position: 'static'},
    classList: {add: (...c) => c.forEach(x => classes.add(x)), remove: (...c) => c.forEach(x => classes.delete(x)), contains: c => classes.has(c)},
    classes, matchesElastic: false, scrollTop: 0, scrollHeight: 0, clientHeight: 0, removed: false,
    setAttribute(k, v) { this.attrs[k] = v; }, appendChild(c) { this.children.push(c); c.parentElement = this; },
    remove() { this.removed = true; },
    animate(frames, opts) { animations.push(opts.duration); return {opts}; },
    closest() { let e = this; while (e && !e.matchesElastic) e = e.parentElement; return e || null; },
    ...props,
  };
  return n;
}

// A region whose innerHTML holds either rows or an empty state.
function region(html) {
  const r = node();
  let markup = '';
  Object.defineProperty(r, 'innerHTML', {get: () => markup, set(v) { markup = v; this.emptyNode = /class="[^"]*\bempty\b/.test(v) ? node() : null; this.children = v ? [node()] : []; }});
  r.querySelector = () => r.emptyNode;
  r.innerHTML = html;
  return r;
}

const page = node({scrollTop: 0, scrollHeight: 800, clientHeight: 800});
const body = node();
Object.assign(globalThis, {
  window: globalThis,
  matchMedia: () => ({matches: reduce}),
  getComputedStyle: el => (el === page ? {getPropertyValue: () => ''} : Object.assign({getPropertyValue: k => tokens[k] || ''}, el.computed || {})),
  document: {
    documentElement: page, scrollingElement: page, body,
    createElement: () => node(),
    addEventListener() {},
  },
  setTimeout: fn => { timers.push(fn); return timers.length; },
  clearTimeout: () => {},
});

new Function(source)();
const M = window.NFMotion;
const out = {};
const flush = () => { while (timers.length) timers.shift()(); };

out.rubber = [0, 24, -24, 1e6].map(v => +M.rubber(v).toFixed(2));

const rows = '<tr><td>Grocer</td></tr>', empty = '<tr><td colspan="8" class="empty">No transactions match this filter</td></tr>';
const loading = '<tr><td colspan="8" class="empty">Loading transactions…</td></tr>';
out.swap = {
  rowsToEmpty: M.swap(region(rows), empty),
  emptyToEmpty: M.swap(region(empty), empty),
  loadingToEmpty: M.swap(region(loading), empty),
  rowsToRows: M.swap(region(rows), rows),
  firstDraw: M.swap(region(''), empty),
};
out.settleDuration = animations[0];
reduce = true; out.swap.reducedRowsToEmpty = M.swap(region(rows), empty); reduce = false;

const anchor = node({getBoundingClientRect: () => ({left: 100, top: 40, width: 30, height: 20})});
out.burst = {dots: M.burst(anchor), layers: body.children.length, hidden: body.children[0].attrs['aria-hidden'],
  left: body.children[0].style.left, startLeft: (M.burst(anchor, 'start'), body.children[1].style.left)};
flush();
out.burst.cleared = body.children.every(c => c.removed);
out.burst.zeroSize = M.burst(node({getBoundingClientRect: () => ({left: 0, top: 0, width: 0, height: 0})}));
out.burst.none = M.burst(null);
reduce = true; out.burst.reduced = M.burst(anchor); reduce = false;

// A list scrolled to its end, inside a panel, on a page that cannot scroll.
function list() {
  const panel = node();
  const l = node({matchesElastic: true, scrollTop: 440, scrollHeight: 1000, clientHeight: 560, computed: {overflowY: 'auto', overscrollBehaviorY: 'auto', position: 'static'}});
  panel.appendChild(l);
  const row = node(); l.appendChild(row);
  return {l, row};
}
const wheel = (target, deltaY, extra = {}) => M.onWheel({target, deltaY, deltaX: 0, deltaMode: 0, ctrlKey: false, ...extra});

let {l, row} = list();
const steps = [wheel(row, 40), wheel(row, 40), wheel(row, 400), wheel(row, 4000)].map(v => +v.toFixed(1));
out.wheel = {pastEnd: steps, stretching: l.classList.contains('nf-stretching'), cssVar: l.vars['--nf-stretch']};
flush();
out.wheel.afterRelease = {stretching: l.classList.contains('nf-stretching'), cssVar: l.vars['--nf-stretch'] ?? null};
out.wheel.upAtBottom = wheel(row, -40);
out.wheel.lines = +wheel(row, 3, {deltaMode: 1}).toFixed(1);
flush();
out.wheel.ctrl = wheel(row, 40, {ctrlKey: true});
reduce = true; out.wheel.reduced = wheel(row, 40); reduce = false;

({l, row} = list()); l.scrollTop = 100;
out.wheel.midList = wheel(row, 40);
({l, row} = list()); l.scrollTop = 0;
out.wheel.pastTop = +wheel(row, -40).toFixed(1);
flush();

// The page can still scroll down: the step belongs to the page.
page.scrollHeight = 2000;
({l, row} = list());
out.wheel.pageScrolls = wheel(row, 40);
l.computed.overscrollBehaviorY = 'contain';
out.wheel.pageScrollsButContained = +wheel(row, 40).toFixed(1);
flush();
page.scrollHeight = 800;

const plain = node(); plain.appendChild(node());
out.wheel.notAList = wheel(plain.children[0], 40);

process.stdout.write(JSON.stringify(out));
