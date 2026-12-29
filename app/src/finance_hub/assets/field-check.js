/* Live field checks (window.HubFieldCheck), so a bad entry is caught while it
 * is typed rather than after a write is refused. Each rule takes the field's
 * text and returns '' when it is fine or one plain sentence saying what to
 * enter. watch() ties a rule to an <input>: it re-checks on every keystroke,
 * shows the message once the field has been left (or once the form tries to
 * save) and clears it the moment the entry is fixed. The message sits in the
 * field's .nf-field-error element (see check()), named in aria-describedby.
 */
(() => {
  const MONEY = /^-?(\d+(\.\d*)?|\.\d+)$/;

  // -> a number for a well-formed amount ("1,234.50", "$84.2"), else null.
  function parseAmount(text) {
    const cleaned = String(text ?? '').trim().replace(/[\s,$]/g, '');
    if (!MONEY.test(cleaned)) return null;
    const value = Number(cleaned);
    return Number.isFinite(value) ? value : null;
  }

  // opts.min: 'positive' (more than 0), 'zero' (0 or more) or 'any'.
  // opts.optional: a blank box is fine (the caller reads it as 0).
  function amount(text, opts = {}) {
    const {min = 'positive', optional = false} = opts;
    const raw = String(text ?? '').trim();
    if (!raw) return optional ? '' : 'Enter an amount.';
    const cleaned = raw.replace(/[\s,$]/g, '');
    if (/^-?\d*\.\d{3,}$/.test(cleaned)) return 'Use at most two decimal places.';
    const value = parseAmount(raw);
    if (value == null) return 'Enter an amount like 84.20.';
    if (min === 'positive' && !(value > 0)) return 'Enter an amount more than 0.';
    if (min === 'zero' && value < 0) return 'Enter an amount of 0 or more.';
    return '';
  }

  const isoToday = () => {
    const now = new Date();
    return `${now.getFullYear()}-${String(now.getMonth() + 1).padStart(2, '0')}-${String(now.getDate()).padStart(2, '0')}`;
  };

  // A date box's value is '' until it holds a whole, real date. Years are
  // kept to 1900 through a year from today, which catches a slipped digit.
  function date(text) {
    const value = String(text ?? '').trim();
    if (!value) return 'Pick a date.';
    const match = /^(\d{4,6})-(\d{2})-(\d{2})$/.exec(value);
    if (!match) return 'Pick a date.';
    const year = Number(match[1]);
    if (year < 1900) return 'Pick a date from 1900 on.';
    const today = isoToday();
    const limit = `${Number(today.slice(0, 4)) + 1}${today.slice(4)}`;
    if (value.length > 10 || value > limit) return 'Pick a date no more than a year from today.';
    return '';
  }

  // opts.other: the account picked on the other side of the same line.
  // opts.noun: 'category' where the box names a category.
  function account(name, accounts, opts = {}) {
    const value = String(name ?? '');
    const what = opts.noun === 'category' ? 'a category' : 'an account';
    if (!value.trim()) return `Pick ${what}.`;
    if (!accounts.includes(value)) return `Pick ${what} from the list.`;
    if (opts.other != null && value === opts.other) return 'Pick a different account from the other side.';
    return '';
  }

  const required = (text, message) => (String(text ?? '').trim() ? '' : message);

  function newAccountName(name, accounts) {
    const value = String(name ?? '').trim();
    if (!value) return 'Enter a name.';
    const folded = value.toLowerCase();
    if (accounts.some(a => String(a).toLowerCase() === folded)) return 'That name is already an account or category.';
    return '';
  }

  // Rules run as Python regexes (re.search, ignoring case). Spellings that
  // only Python reads are turned into their JavaScript form before the try,
  // so a pattern Python accepts isn't flagged.
  function pattern(text, matchType) {
    const value = String(text ?? '').trim();
    if (!value) return 'Enter a pattern.';
    if (matchType !== 'regex') return '';
    const js = value
      .replace(/^\(\?[aiLmsux]+\)/, '')
      .replace(/\(\?P</g, '(?<')
      .replace(/\(\?P=(\w+)\)/g, '\\k<$1>')
      .replace(/\\A/g, '^')
      .replace(/\\Z/g, '$');
    try {
      new RegExp(js);
    } catch (e) {
      return 'Check the pattern: a bracket or symbol is out of place.';
    }
    return '';
  }

  // Markup for a checked field: the input followed by its message slot.
  // inputHtml must carry aria-describedby="<id>".
  function check(inputHtml, id) {
    return `<span class="nf-check">${inputHtml}<span class="nf-field-error" id="${id}" hidden></span></span>`;
  }

  function slot(input) {
    const id = (input.getAttribute('aria-describedby') || '').split(/\s+/).find(Boolean);
    return id ? document.getElementById(id) : null;
  }

  function paint(input, message) {
    input.setAttribute('aria-invalid', message ? 'true' : 'false');
    const el = slot(input);
    if (!el) return;
    el.textContent = message;
    el.hidden = !message;
  }

  // Ties rule() to input. state (optional) keeps "has been left" across a
  // redraw: pass the same object each time the field is drawn.
  // -> {check(force): message, input}
  function watch(input, rule, state = {}) {
    const run = force => {
      if (force) state.touched = true;
      const message = rule(input.value);
      paint(input, state.touched ? message : '');
      return message;
    };
    input.addEventListener('input', () => run(false));
    input.addEventListener('change', () => run(false));
    input.addEventListener('blur', () => run(true));
    run(false);
    return {check: run, input};
  }

  // Checks every watched field as a save would; focuses the first bad one.
  // -> the number of fields that need fixing.
  function checkAll(watched) {
    const bad = watched.filter(w => w.check(true));
    if (bad.length && bad[0].input.focus) bad[0].input.focus();
    return bad.length;
  }

  const toFix = count => `${count} ${count === 1 ? 'entry' : 'entries'} to fix`;

  window.HubFieldCheck = {parseAmount, amount, date, account, required, newAccountName, pattern, check, paint, watch, checkAll, toFix};
})();
