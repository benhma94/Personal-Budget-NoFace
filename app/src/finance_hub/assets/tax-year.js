/* Taxes view (#view-tax-year): RRSP, TFSA and FHSA room for one tax year.
 * Draws GET /api/tax-year/payload (docs/contracts/tax-year-payload.md) and
 * saves the Edit room form to POST /api/tax-year/inputs. The form keeps a
 * draft of the whole inputs object, so switching years while it is open
 * keeps what was typed for each year until Save or Cancel. */
window.HubTaxYear = (() => {
  const KINDS = ['rrsp', 'tfsa', 'fhsa'];
  const KIND_LABELS = {rrsp: 'RRSP', tfsa: 'TFSA', fhsa: 'FHSA'};
  const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const WHOLE = new Intl.NumberFormat('en-CA', {style: 'currency', currency: 'CAD', maximumFractionDigits: 0});
  const CENTS = new Intl.NumberFormat('en-CA', {style: 'currency', currency: 'CAD', minimumFractionDigits: 2, maximumFractionDigits: 2});
  const MONEY_INPUT = new Intl.NumberFormat('en-CA', {maximumFractionDigits: 2});
  const $ = id => document.getElementById(id);

  let wired = false;
  let payload = null;     // the last payload drawn
  let year = null;        // the year chosen (drawn or being loaded)
  let years = null;       // payload.years from the last good load
  let sequence = 0;       // ignores late answers to superseded loads
  let form = null;        // {draft, invalid, saving} while the form is open

  // ------------------------------------------------------------ formats --
  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  // In prose: "$0 left". Missing values still show a dash.
  function moneyText(value) {
    if (value == null || !Number.isFinite(Number(value))) return '—';
    const number = Number(value);
    return (Number.isInteger(Math.round(number * 100) / 100) ? WHOLE : CENTS).format(number);
  }

  // As a figure, a true zero shows as a dash, like a missing value.
  function money(value) {
    return Math.abs(Number(value)) >= 0.005 ? moneyText(value) : '—';
  }

  // "2026-12-24" -> "Dec 24, 2026", read as a calendar date (no time zone).
  function isoDate(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(String(value || ''));
    if (!match) return '—';
    return `${MONTHS[Number(match[2]) - 1]} ${Number(match[3])}, ${match[1]}`;
  }

  function thisYear() { return new Date().getFullYear(); }

  // ------------------------------------------------------------- toast --
  function toast(message, ok) {
    const element = $('toast');
    element.textContent = message;
    element.className = 'toast ' + (ok ? 'ok' : 'error');
    element.hidden = false;
    clearTimeout(toast._timer);
    toast._timer = setTimeout(() => { element.hidden = true; }, ok ? 3500 : 6000);
  }

  function networkMessage(error) {
    return error instanceof TypeError
      ? "NOFACE didn't answer. Check that it is still running, then try again."
      : error.message;
  }

  // ------------------------------------------------------- year choice --
  // The tax year of the top bar's "as of" date, or the last year offered
  // before it; the first year offered when the date is before all of them.
  function asOfYear() {
    return window.HubAsOf ? Number(window.HubAsOf.get().slice(0, 4)) : thisYear();
  }

  function preferredYear(available) {
    const list = (available || []).map(Number).filter(Number.isInteger);
    if (!list.length) return null;
    const wanted = asOfYear();
    if (list.includes(wanted)) return wanted;
    const earlier = list.filter(y => y <= wanted);
    return earlier.length ? Math.max(...earlier) : Math.min(...list);
  }

  // A year picked here is an override until the top-bar date changes.
  function drawAsOfFollow() {
    const wanted = preferredYear(years);
    $('ty-asof-follow').hidden = wanted == null || year == null || wanted === year;
  }

  // ------------------------------------------------------------ loading --
  function load(requested, {first = false} = {}) {
    const mine = ++sequence;
    const sameYear = payload && requested === payload.year;
    if (requested != null) year = requested;
    showLoading(!sameYear);
    const url = '/api/tax-year/payload' + (requested != null ? `?year=${encodeURIComponent(requested)}` : '');
    return fetch(url)
      .then(response => response.json().catch(() => null).then(body => ({response, body})))
      .then(({response, body}) => {
        if (mine !== sequence) return;
        if (!response.ok || !body || body.error) {
          throw new Error((body && body.error) || `The hub answered ${response.status}.`);
        }
        if (first) {
          const wanted = preferredYear(body.years);
          if (wanted != null && wanted !== body.year) {
            years = body.years;
            return load(wanted);
          }
        }
        draw(body);
      })
      .catch(error => {
        if (mine !== sequence) return;
        showError(networkMessage(error));
      });
  }

  function showLoading(skeleton) {
    $('ty-error').hidden = true;
    $('ty-edit').disabled = !payload;
    if (!skeleton) {
      $('ty-stats').setAttribute('aria-busy', 'true');
      $('ty-room').setAttribute('aria-busy', 'true');
      $('ty-lifetime').setAttribute('aria-busy', 'true');
      return;
    }
    $('ty-lifetime').hidden = true;
    $('ty-empty').hidden = true;
    $('ty-disclaimer').hidden = true;
    $('ty-stats').hidden = false;
    $('ty-room').hidden = false;
    $('ty-status').textContent = year != null ? `Loading your ${year} tax room…` : 'Loading your tax room…';
    $('ty-stats').innerHTML = '<div class="nf-stat ty-stat-skel"><span class="nf-skel ty-skel-label"></span><span class="nf-skel ty-skel-figure"></span><span class="nf-skel ty-skel-note"></span></div>'.repeat(4);
    $('ty-room-body').innerHTML = `<div class="nf-state ty-room-skel" role="status"><span class="visually-hidden">Loading your tax room…</span>${'<span class="nf-skel ty-skel-row"></span>'.repeat(3)}<span class="nf-skel ty-skel-row ty-skel-short"></span></div>`;
    drawYears();
  }

  function showError(message) {
    $('ty-stats').removeAttribute('aria-busy');
    $('ty-room').removeAttribute('aria-busy');
    $('ty-lifetime').removeAttribute('aria-busy');
    $('ty-stats').hidden = true;
    $('ty-room').hidden = true;
    $('ty-lifetime').hidden = true;
    $('ty-empty').hidden = true;
    $('ty-disclaimer').hidden = true;
    $('ty-error').hidden = false;
    $('ty-error-text').textContent = message;
    $('ty-status').textContent = year != null ? `${year} room is not loaded.` : 'Your tax room is not loaded.';
    $('ty-edit').disabled = !payload;
    drawYears();
  }

  // --------------------------------------------------------------- draw --
  function draw(data) {
    payload = data;
    year = data.year;
    years = data.years;
    $('ty-stats').removeAttribute('aria-busy');
    $('ty-room').removeAttribute('aria-busy');
    $('ty-lifetime').removeAttribute('aria-busy');
    $('ty-error').hidden = true;
    $('ty-edit').disabled = false;
    drawYears();
    drawStatus(data);
    const accounts = data.accounts || [];
    const needs = new Set(data.needs_inputs || []);
    const empty = KINDS.every(kind => needs.has(kind))
      && accounts.every(account => !(account.flows || []).length);
    $('ty-empty-text').textContent = `Enter the room CRA shows for ${data.year} to see what is left.`;
    $('ty-empty').hidden = !empty || Boolean(form);
    $('ty-stats').hidden = empty;
    $('ty-room').hidden = empty;
    if (!empty) {
      drawStats(data.stats || []);
      drawRoom(data);
    }
    drawLifetime(data.lifetime, empty);
    $('ty-disclaimer').textContent = data.disclaimer || '';
    $('ty-disclaimer').hidden = !data.disclaimer;
    if (form) drawForm();
  }

  function drawYears() {
    const group = $('ty-years');
    const list = years || [];
    group.hidden = list.length < 2;
    // One option per year from the first Portfolio year, in the payload's order.
    $('ty-year').innerHTML = list.map(value =>
      `<option value="${esc(value)}"${value === year ? ' selected' : ''}>${esc(value)}</option>`
    ).join('');    drawAsOfFollow();
  }

  function drawStatus(data) {
    const parts = [data.data_date
      ? `${data.year} room from what you entered and your transactions through ${isoDate(data.data_date)}. Not tax advice.`
      : `${data.year} room from what you entered. Not tax advice.`];
    const rules = data.rules || {};
    if (rules.fallback && rules.note) parts.push(rules.note);
    // Name the year whose file is in use: after a fallback that is the
    // earlier year, and its limits are the ones still announced.
    if (rules.status === 'announced') parts.push(`${rules.year != null ? rules.year : data.year} limits are announced, not final.`);
    $('ty-status').textContent = parts.join(' ');
  }

  function drawStats(stats) {
    $('ty-stats').innerHTML = stats.map(stat => {
      const warn = stat.tone === 'warn';
      let value;
      let detail = stat.detail || '';
      if (stat.value == null && stat.unit === 'dollars') {
        const kind = (stat.key || '').split('_')[0];
        value = `<span class="nf-stat-value ty-stat-enter"><button type="button" class="nf-btn nf-btn--text" data-enter-room="${esc(kind)}">Enter your room</button></span>`;
        if (detail === 'Enter your room') detail = '';
      } else {
        const text = stat.unit === 'date' ? (stat.value ? isoDate(stat.value) : '—') : money(stat.value);
        // Room left opens the contributions and withdrawals behind it.
        const kind = /^(rrsp|tfsa|fhsa)_left$/.exec(stat.key || '');
        const figure = kind
          ? `<button type="button" class="nf-drill" data-ty-drill="${esc(kind[1])}" aria-label="${esc(`${stat.label} ${text}: show the transactions counted`)}">${esc(text)}</button>`
          : esc(text);
        value = `<span class="nf-stat-value${warn ? ' nf-warn' : ''}">${figure}</span>`;
      }
      return `<div class="nf-stat" data-stat="${esc(stat.key)}"><span class="nf-stat-label">${esc(stat.label)}</span>${value}${detail ? `<span class="nf-stat-note${warn ? ' nf-warn' : ''}">${esc(detail)}</span>` : ''}</div>`;
    }).join('');
  }

  function enterButton(kind) {
    return `<button type="button" class="nf-btn nf-btn--text nf-btn--sm ty-enter" data-enter-room="${esc(kind)}">Enter room</button>`;
  }

  function stateRule(account) {
    if (account.rule) return account.rule;
    if (account.state === 'not_open') return 'No FHSA opened yet';
    if (account.state === 'closed') return 'The participation period has ended';
    return '';
  }

  function roomRow(account) {
    const needsInput = account.state === 'needs_input';
    const over = account.left != null && Number(account.left) < 0;
    let room;
    if (needsInput) {
      room = enterButton(account.kind);
    } else {
      const badge = account.state === 'estimated' ? '<span class="nf-badge ty-estimated">Estimated</span> ' : '';
      room = `<span class="ty-figure">${badge}${esc(money(account.room))}</span>`;
    }
    if (account.room_note) room += `<span class="ty-cell-note">${esc(account.room_note)}</span>`;
    const check = account.check;
    if (check && Number(check.differs_by)) {
      room += `<span class="ty-cell-note">Your history gives ${esc(moneyText(check.room))}, ${esc(moneyText(Math.abs(Number(check.differs_by))))} different</span>`;
    }
    const withdrawn = money(account.withdrawn);
    const left = needsInput
      ? enterButton(account.kind)
      : `<span class="ty-figure${over ? ' nf-warn' : ''}">${esc(money(account.left))}</span>`;
    const warning = account.warning && account.warning.text
      ? `<span class="ty-warning nf-warn">${esc(account.warning.text)}</span>` : '';
    const rule = stateRule(account);
    return `<tr data-kind="${esc(account.kind)}" data-state="${esc(account.state)}">
      <th scope="row">${esc(account.label || KIND_LABELS[account.kind] || account.kind)}</th>
      <td class="num">${room}</td>
      <td class="num"><span class="ty-figure">${esc(money(account.contributed))}</span></td>
      <td class="num"><span class="ty-figure">${esc(withdrawn)}</span></td>
      <td class="num${over ? ' is-over' : ''}">${left}</td>
      <td class="ty-rule">${warning}${rule ? `<span>${esc(rule)}</span>` : ''}</td>
    </tr>`;
  }

  // One table of dated contributions and withdrawals; labelOf names the
  // account a flow came from.
  function flowsTable(flows, labelOf) {
    return `<table class="nf-table ty-flows-table"><thead><tr><th scope="col">Date</th><th scope="col">Type</th><th scope="col" class="num">Amount</th><th scope="col">From</th></tr></thead><tbody>${flows.map(flow => `<tr>
          <td class="ty-flow-date">${esc(isoDate(flow.date))}</td>
          <td class="ty-flow-type">${flow.direction === 'out' ? 'Withdrawal' : 'Contribution'}</td>
          <td class="num ty-flow-amount">${esc(money(flow.amount))}</td>
          <td class="ty-flow-source">${esc(labelOf(flow))}</td>
        </tr>`).join('')}</tbody></table>`;
  }

  function flowsBlock(account) {
    const flows = account.flows || [];
    const labels = {};
    (account.sources || []).forEach(source => { labels[source.account] = source.label; });
    const name = account.label || KIND_LABELS[account.kind] || account.kind;
    const body = flows.length
      ? flowsTable(flows, flow => labels[flow.account] || flow.account || '')
      : `<p class="ty-flows-none">No transactions count toward ${esc(name)} room for ${esc(payload.year)}.</p>`;
    return `<details class="nf-disclosure ty-flows" data-kind="${esc(account.kind)}">
      <summary>${esc(name)} transactions counted (${flows.length})</summary>
      <div class="nf-disclosure-body">${body}</div>
    </details>`;
  }

  // The drawer for one account's room left: every flow counted this year,
  // their totals (which are the account's own Contributed and Withdrawn),
  // and the room less what was contributed.
  function openRoomDrill(kind) {
    const account = ((payload && payload.accounts) || []).find(item => item.kind === kind);
    if (!account || !window.HubDrill) return;
    const name = account.label || KIND_LABELS[kind] || kind;
    const flows = account.flows || [];
    const labels = {};
    (account.sources || []).forEach(source => { labels[source.account] = source.label; });
    const sum = direction => flows.filter(flow => flow.direction === direction)
      .reduce((total, flow) => total + Number(flow.amount || 0), 0);
    const totals = [['Contributed', '', '', moneyText(sum('in'))]];
    if (sum('out')) totals.push(['Withdrawn', '', '', moneyText(sum('out'))]);
    const sections = [{
      heading: 'Transactions counted',
      columns: [{label: 'Date'}, {label: 'Type'}, {label: 'From'}, {label: 'Amount', num: true}],
      rows: flows.map(flow => [isoDate(flow.date), flow.direction === 'out' ? 'Withdrawal' : 'Contribution',
        labels[flow.account] || flow.account || '', moneyText(flow.amount)]),
      totals,
      empty: `No transactions count toward ${name} room for ${payload.year}.`,
    }];
    // Shown only when it adds up, so the drawer never states a sum the
    // figure doesn't follow (FHSA's lifetime cap can set left lower).
    const addsUp = account.room != null && account.left != null
      && Math.abs(Number(account.room) - Number(account.contributed || 0) - Number(account.left)) < 0.005;
    if (addsUp) {
      sections.push({
        heading: 'Room left',
        columns: [{label: 'Step'}, {label: 'Amount', num: true}],
        rows: [[`Room for ${payload.year}`, moneyText(account.room)], ['Less contributed', moneyText(-Number(account.contributed || 0))]],
        totals: [['Left', moneyText(account.left)]],
      });
    }
    const notes = [];
    if (kind === 'tfsa' && account.withdrawn) notes.push(`${moneyText(account.withdrawn)} withdrawn comes back as room on Jan 1.`);
    if (account.rule) notes.push(account.rule);
    window.HubDrill.open({
      title: `${name} room left`,
      summary: `${payload.year} · ${flows.length} transaction${flows.length === 1 ? '' : 's'} counted`,
      sections,
      note: notes.join(' '),
    });
  }

  function drawRoom(data) {
    const accounts = data.accounts || [];
    const open = new Set([...document.querySelectorAll('#ty-room-body details[open]')].map(node => node.dataset.kind));
    const warnings = (data.warnings || []).filter(Boolean);
    $('ty-room-body').innerHTML = `
      <div class="nf-table-wrap ty-room-wrap">
        <table class="nf-table ty-room-table">
          <thead><tr>
            <th scope="col">Account</th>
            <th scope="col" class="num">Room this year</th>
            <th scope="col" class="num">Contributed</th>
            <th scope="col" class="num">Withdrawn</th>
            <th scope="col" class="num">Left</th>
            <th scope="col">Rule applied</th>
          </tr></thead>
          <tbody>${accounts.map(roomRow).join('')}</tbody>
        </table>
      </div>
      <div class="ty-flows-list">${accounts.map(flowsBlock).join('')}</div>
      ${warnings.length ? `<ul class="ty-warnings" aria-label="Data warnings">${warnings.map(text => `<li>${esc(text)}</li>`).join('')}</ul>` : ''}`;
    document.querySelectorAll('#ty-room-body details').forEach(node => { if (open.has(node.dataset.kind)) node.open = true; });
  }

  // ----------------------------------------------------------- lifetime --
  // All-time totals per account through Dec 31 of the year shown, from the
  // same transactions as the room table. Only the FHSA has a lifetime limit.
  function lifetimeRow(row) {
    const name = row.label || KIND_LABELS[row.kind] || row.kind;
    const since = row.first_year != null ? `<span class="ty-cell-note ty-life-since">Since ${esc(row.first_year)}</span>` : '';
    const withdrawn = money(row.withdrawn);
    let limit;
    if (row.limit == null) {
      limit = '<span class="ty-figure ty-life-none">No lifetime limit</span>';
    } else {
      limit = `<span class="ty-figure">${esc(money(row.limit))}</span><span class="ty-cell-note">${esc(moneyText(row.left))} left</span>`;
    }
    return `<tr data-kind="${esc(row.kind)}">
      <th scope="row">${esc(name)}${since}</th>
      <td class="num"><span class="ty-figure">${esc(money(row.contributed))}</span></td>
      <td class="num"><span class="ty-figure">${esc(withdrawn)}</span></td>
      <td class="num"><span class="ty-figure">${esc(money(row.net))}</span></td>
      <td class="num">${limit}</td>
    </tr>`;
  }

  // Every transaction behind a row's totals, oldest first, one disclosure per
  // account under the lifetime table (the same shape as the room panel's).
  function lifetimeFlowsBlock(row, through) {
    const flows = row.flows || [];
    const name = row.label || KIND_LABELS[row.kind] || row.kind;
    const body = flows.length
      ? flowsTable(flows, flow => flow.label || flow.account || '')
      : `<p class="ty-flows-none">No ${esc(name)} transactions through ${esc(isoDate(through))}.</p>`;
    return `<details class="nf-disclosure ty-flows" data-kind="${esc(row.kind)}">
      <summary>${esc(name)} transactions, all years (${flows.length})</summary>
      <div class="nf-disclosure-body">${body}</div>
    </details>`;
  }

  function drawLifetime(lifetime, empty) {
    const panel = $('ty-lifetime');
    const rows = (lifetime && lifetime.rows) || [];
    if (!rows.length || (empty && rows.every(row => !row.count))) {
      panel.hidden = true;
      return;
    }
    panel.hidden = false;
    const open = new Set([...document.querySelectorAll('#ty-lifetime-body details[open]')].map(node => node.dataset.kind));
    $('ty-lifetime-note').textContent = `All years, through ${isoDate(lifetime.through)}. RRSP withdrawals don't add back room; taxable FHSA withdrawals do, outside the FHSA lifetime limit.`;
    $('ty-lifetime-body').innerHTML = rows.every(row => !row.count)
      ? '<p class="ty-flows-none">No contributions to an RRSP, TFSA or FHSA found yet.</p>'
      : `<div class="nf-table-wrap ty-life-wrap">
        <table class="nf-table ty-life-table">
          <thead><tr>
            <th scope="col">Account</th>
            <th scope="col" class="num">Contributed</th>
            <th scope="col" class="num">Withdrawn</th>
            <th scope="col" class="num">Net in</th>
            <th scope="col" class="num">Lifetime limit</th>
          </tr></thead>
          <tbody>${rows.map(lifetimeRow).join('')}</tbody>
        </table>
      </div>
      <div class="ty-flows-list">${rows.map(row => lifetimeFlowsBlock(row, lifetime.through)).join('')}</div>`;
    document.querySelectorAll('#ty-lifetime-body details').forEach(node => { if (open.has(node.dataset.kind)) node.open = true; });
  }

  // --------------------------------------------------------------- form --
  const YEAR_FIELDS = [
    {kind: 'rrsp', key: 'deduction_limit', label: 'RRSP deduction limit',
      help: y => `On your ${y - 1} notice of assessment, as your ${y} RRSP deduction limit.`},
    {kind: 'rrsp', key: 'unused_contributions', label: 'RRSP unused contributions',
      help: () => 'On the same notice: contributions made but not yet deducted. Enter 0 if none.'},
    {kind: 'tfsa', key: 'jan1_room', label: 'TFSA room on Jan 1',
      help: y => `CRA My Account shows your TFSA contribution room on Jan 1, ${y}.`},
    {kind: 'fhsa', key: 'participation_room', label: 'FHSA participation room',
      help: y => `CRA My Account shows your ${y} FHSA participation room.`},
  ];
  const LIFE_FIELDS = [
    {path: ['birth_year'], id: 'ty-in-birth', label: 'Birth year', type: 'birth',
      help: 'Turns on the TFSA check from your history and the FHSA age limit.'},
    {path: ['fhsa', 'opened_year'], id: 'ty-in-fhsa-open', label: 'FHSA opening year', type: 'year',
      help: 'The year your first FHSA opened, from your account statement.'},
    {path: ['fhsa', 'first_qualifying_withdrawal_year'], id: 'ty-in-fhsa-withdrawal', label: 'Year of first qualifying FHSA withdrawal', type: 'year',
      help: 'Leave empty if you have not bought a home with it. Your FHSA closes Dec 31 of the next year.'},
  ];

  function clone(value) { return JSON.parse(JSON.stringify(value == null ? {} : value)); }

  function getPath(object, path) {
    return path.reduce((node, key) => (node && typeof node === 'object' ? node[key] : undefined), object);
  }

  function setPath(object, path, value) {
    let node = object;
    path.slice(0, -1).forEach(key => {
      if (!node[key] || typeof node[key] !== 'object') node[key] = {};
      node = node[key];
    });
    node[path[path.length - 1]] = value;
  }

  // Remove a key, then any object it leaves empty on the way up.
  function deletePath(object, path) {
    const trail = [object];
    for (const key of path.slice(0, -1)) {
      const next = trail[trail.length - 1][key];
      if (!next || typeof next !== 'object') return;
      trail.push(next);
    }
    delete trail[trail.length - 1][path[path.length - 1]];
    for (let index = path.length - 2; index >= 0; index -= 1) {
      const child = trail[index + 1];
      if (Object.keys(child).length) break;
      delete trail[index][path[index]];
    }
  }

  function yearPath(field) { return ['years', String(year), field.kind, field.key]; }

  function displayValue(path, type, fallback) {
    const raw = form.invalid[path.join('.')];
    if (raw != null) return raw;
    const value = getPath(form.draft, path);
    if (value == null) return fallback == null ? '' : String(fallback);
    return type === 'money' ? MONEY_INPUT.format(Number(value)) : String(value);
  }

  // -> {value} for a good entry, {empty: true} for a blank one, {error} otherwise.
  function parseEntry(raw, type) {
    const text = String(raw).trim();
    if (!text) return {empty: true};
    if (type === 'money') {
      const cleaned = text.replace(/[\s,$]/g, '');
      if (!/^-?\d+(\.\d{1,2})?$/.test(cleaned) && !/^-?\.\d{1,2}$/.test(cleaned)) return {error: 'Enter an amount in dollars, like 20,000.'};
      const value = Number(cleaned);
      if (!Number.isFinite(value) || value < 0) return {error: 'Enter an amount of 0 or more.'};
      return {value};
    }
    if (!/^\d{4}$/.test(text)) return {error: 'Enter a four-digit year.'};
    const value = Number(text);
    if (value < 1900) return {error: 'Enter a year from 1900 on.'};
    if (type === 'birth' && value > thisYear()) return {error: `Enter a year up to ${thisYear()}.`};
    return {value};
  }

  function fieldHtml({id, path, type, label, help, fallback}) {
    const value = displayValue(path, type, fallback);
    const invalid = form.invalid[path.join('.')] != null;
    const error = invalid ? parseEntry(form.invalid[path.join('.')], type).error : '';
    return `<div class="nf-field ty-field">
      <label for="${id}">${esc(label)}</label>
      <input class="nf-input${type === 'money' ? ' num' : ''}" id="${id}" type="text" inputmode="${type === 'money' ? 'decimal' : 'numeric'}" autocomplete="off" spellcheck="false"
        data-path="${esc(path.join('.'))}" data-type="${type}" value="${esc(value)}" aria-invalid="${invalid}" aria-describedby="${id}-help ${id}-error">
      <span class="ty-field-help" id="${id}-help">${esc(help)}</span>
      <span class="ty-field-error" id="${id}-error"${invalid ? '' : ' hidden'}>${esc(error)}</span>
    </div>`;
  }

  // The FHSA opening year starts out as the year of the first FHSA
  // contribution in the Portfolio export (payload.defaults); typing a year
  // replaces it, and clearing the box goes back to it.
  function withDefault(field) {
    if (field.id !== 'ty-in-fhsa-open') return field;
    const fhsa = (payload.defaults && payload.defaults.fhsa) || {};
    if (fhsa.opened_year == null) return field;
    return {...field, fallback: fhsa.opened_year,
      help: `Filled in from your first FHSA contribution, on ${isoDate(fhsa.first_contribution)}. Change it if your FHSA opened in an earlier year.`};
  }

  function drawForm() {
    const element = $('ty-form');
    const yearFields = YEAR_FIELDS.map(field => fieldHtml({
      id: `ty-in-${field.kind}-${field.key.replace(/_/g, '-')}`, path: yearPath(field), type: 'money',
      label: field.label, help: field.help(year),
    })).join('');
    const lifeFields = LIFE_FIELDS.map(field => fieldHtml(withDefault(field))).join('');
    element.innerHTML = `
      <div class="nf-panel-head">
        <div>
          <h2 class="nf-panel-title" id="ty-form-title">Edit room for ${esc(year)}</h2>
          <p class="nf-note ty-panel-note">Copy these from CRA. Leave a box empty if you don't have the figure; NOFACE works out what it can.</p>
        </div>
      </div>
      <fieldset class="ty-group">
        <legend class="ty-group-title">From CRA for ${esc(year)}</legend>
        <div class="ty-fields ty-fields--four">${yearFields}</div>
      </fieldset>
      <fieldset class="ty-group">
        <legend class="ty-group-title">For every year</legend>
        <div class="ty-fields">${lifeFields}</div>
      </fieldset>
      <div class="ty-form-actions">
        <button type="submit" class="nf-btn nf-btn--primary" id="ty-save">Save</button>
        <button type="button" class="nf-btn" id="ty-cancel">Cancel</button>
        <p class="ty-form-error" id="ty-form-error" role="alert" hidden></p>
      </div>`;
  }

  function openForm(kind) {
    if (!payload) return;
    if (!form) {
      const draft = clone(payload.inputs);
      draft.schema_version = 1;
      form = {draft, invalid: {}, saving: false};
      drawForm();
    }
    const element = $('ty-form');
    element.hidden = false;
    $('ty-empty').hidden = true;
    $('ty-edit').setAttribute('aria-expanded', 'true');
    const target = (kind && element.querySelector(`[data-path^="years.${year}.${kind}."]`))
      || element.querySelector('input, select');
    element.scrollIntoView({block: 'nearest'});
    if (target) target.focus({preventScroll: true});
  }

  function closeForm() {
    form = null;
    const element = $('ty-form');
    element.hidden = true;
    element.innerHTML = '';
    $('ty-edit').setAttribute('aria-expanded', 'false');
    if (payload) draw(payload);
  }

  function onFormInput(event) {
    const input = event.target;
    if (!form) return;
    if (input.dataset && input.dataset.path) {
      const path = input.dataset.path.split('.');
      const key = input.dataset.path;
      const parsed = parseEntry(input.value, input.dataset.type);
      const error = $(input.id + '-error');
      if (parsed.error) {
        form.invalid[key] = input.value;
        input.setAttribute('aria-invalid', 'true');
        error.textContent = parsed.error;
        error.hidden = false;
        return;
      }
      delete form.invalid[key];
      input.setAttribute('aria-invalid', 'false');
      error.hidden = true;
      if (parsed.empty) deletePath(form.draft, path);
      else setPath(form.draft, path, parsed.value);
    }
  }

  function setSaving(saving) {
    form.saving = saving;
    const save = $('ty-save');
    save.disabled = saving;
    save.setAttribute('aria-busy', saving ? 'true' : 'false');
    save.textContent = saving ? 'Saving…' : 'Save';
    $('ty-cancel').disabled = saving;
  }

  function showFormError(message) {
    const element = $('ty-form-error');
    element.textContent = message;
    element.hidden = !message;
  }

  function save(event) {
    event.preventDefault();
    if (!form || form.saving) return;
    const invalidKeys = Object.keys(form.invalid);
    if (invalidKeys.length) {
      const onScreen = $('ty-form').querySelector('[aria-invalid="true"]');
      const other = invalidKeys.find(key => key.startsWith('years.'));
      showFormError(onScreen || !other
        ? 'Fix the highlighted boxes, then save.'
        : `A box for ${other.split('.')[1]} needs fixing. Switch to ${other.split('.')[1]} to fix it.`);
      if (onScreen) onScreen.focus();
      return;
    }
    showFormError('');
    const body = clone(form.draft);
    body.schema_version = 1;
    setSaving(true);
    fetch('/api/tax-year/inputs', {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    })
      .then(response => response.json().catch(() => null).then(data => ({response, data})))
      .then(({response, data}) => {
        if (!response.ok || !data || data.error) {
          throw new Error((data && data.error) || `Couldn't save (the hub answered ${response.status}).`);
        }
        closeForm();
        toast('Room saved.', true);
        load(year);
      })
      .catch(error => {
        if (!form) return;
        setSaving(false);
        showFormError(networkMessage(error));
      });
  }

  // ------------------------------------------------------------- wiring --
  function wire() {
    wired = true;
    $('ty-year').addEventListener('change', event => {
      const chosen = Number(event.target.value);
      if (!Number.isFinite(chosen)) return;
      if (chosen === year && payload && payload.year === chosen) return;
      load(chosen);
    });
    $('ty-asof-follow').addEventListener('click', () => {
      const wanted = preferredYear(years);
      if (wanted != null) load(wanted);
      $('ty-year').focus();
    });
    $('ty-edit').addEventListener('click', () => openForm());
    $('ty-retry').addEventListener('click', () => load(year, {first: !years}));
    document.querySelector('.view-tax-year').addEventListener('click', event => {
      const button = event.target.closest('[data-enter-room]');
      if (button) openForm(button.dataset.enterRoom || null);
      const drill = event.target.closest('[data-ty-drill]');
      if (drill) openRoomDrill(drill.dataset.tyDrill);
    });
    const element = $('ty-form');
    element.addEventListener('input', onFormInput);
    element.addEventListener('change', onFormInput);
    element.addEventListener('submit', save);
    element.addEventListener('click', event => {
      if (event.target.closest('#ty-cancel') && form && !form.saving) {
        closeForm();
        $('ty-edit').focus();
      }
    });
  }

  // Each visit starts from the top bar's "as of" date.
  function init() {
    if (!wired) wire();
    const wanted = years ? preferredYear(years) : null;
    if (wanted != null) load(wanted);
    else load(null, {first: true});
  }

  return {init};
})();
