/* Portfolio view controller. The portfolio pipeline is slow and needs LSEG
 * Workspace, so this view never blocks on it: it renders whatever the last
 * pipeline run cached (see portfolio_tracker/cli.py's _write_payload_cache)
 * and offers a Refresh button that reruns the pipeline on a background
 * thread (see finance_hub/portfolio_api.py), polling /api/portfolio/status
 * until it finishes.
 */
window.HubPortfolio = (() => {
  const CAD = new Intl.NumberFormat('en-CA', {style:'currency',currency:'CAD',maximumFractionDigits:0});
  const CAD2 = new Intl.NumberFormat('en-CA', {style:'currency',currency:'CAD',minimumFractionDigits:2,maximumFractionDigits:2});
  const UNITS = new Intl.NumberFormat('en-CA', {minimumFractionDigits:2,maximumFractionDigits:2});
  // Figures show a true zero as a dash; prose and chart axes keep $0.
  const isZero = v => !(Math.abs(Number(v)) >= 0.005);
  const cad = v => isZero(v) ? '—' : CAD.format(v);
  const cad2 = v => isZero(v) ? '—' : CAD2.format(v);
  const pct = v => (v >= 0 ? '+' : '') + (v * 100).toFixed(2) + '%';
  const pctOrDash = v => Number.isFinite(v) ? pct(v) : '—';
  // Gains carry a '+' so the gain/loss colour is never the only signal.
  const signedCad = v => isZero(v) ? '—' : (v > 0 ? '+' : '') + CAD.format(v);
  // Every chart colour comes from tokens.css through chart-theme.js (NFChart).
  const ALLOC_SLOTS = NFChart.slots;
  const $ = id => document.getElementById(id);
  function gainClass(v) { return !Number.isFinite(v) ? '' : v >= 0 ? 'nf-gain' : 'nf-loss'; }

  let D = null;
  let wired = false;
  let pollTimer = null;
  let returnWindowChart = null, valueChart = null, allocChart = null, accountChart = null;
  let sortCol = 'value_cad', sortAsc = false;
  // Holdings pagination; the chosen page size is remembered in this browser.
  const PAGE_SIZE_KEY = 'pf-holdings-page-size';
  let pageSize = localStorage.getItem(PAGE_SIZE_KEY) || '20', page = 0;
  let dailyReturnRows = [];
  let overrides = [];      // manual CAD prices from the workbook's PriceOverrides sheet
  let overrideDraft = null; // editable copy while the panel is open
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));

  // ---- rendering (ported from the standalone portfolio_dashboard.html) ----

  function renderHeader() {
    $('total-value').textContent = cad(D.total_value_cad);
    $('as-of').textContent = 'As of ' + D.as_of_date;
    const gainAmt = D.total_value_cad - D.total_cost_base;
    const gainPct = D.total_cost_base > 0 ? gainAmt / D.total_cost_base : 0;
    const badge = $('gain-badge');
    badge.textContent = signedCad(gainAmt) + ' ' + pct(gainPct);
    badge.className = 'nf-stat-value ' + gainClass(gainAmt);
  }

  function setPerfCard(id, horizonKey, field) {
    const row = (D.performance || []).find(r => r.Horizon === horizonKey);
    const el = $(id);
    const value = row == null ? null : row[field];
    if (Number.isFinite(value)) {
      el.textContent = pct(value);
      el.className = 'nf-stat-value ' + gainClass(value);
    } else { el.textContent = 'N/A'; el.className = 'nf-stat-value'; }
  }

  function renderCards() {
    setPerfCard('card-total-return', 'Since-inception', 'Portfolio Return');
    setPerfCard('card-one-year', '1Y', 'Portfolio Return');
    setPerfCard('card-ytd', 'YTD', 'Portfolio Return');
    const sharpeEl = $('card-sharpe');
    const sh = D.risk && D.risk['Sharpe'] != null ? D.risk['Sharpe'] : null;
    // A ratio has no sign convention worth colouring; it stays ink.
    sharpeEl.textContent = sh != null ? sh.toFixed(2) : 'N/A';
    $('card-cost-base').textContent = cad(D.total_cost_base);
  }

  function renderBenchmarkMethod() {
    const blendText = ((D.benchmark && D.benchmark.blend) || [])
      .map(item => (item.label || item.ticker) + ' ' + (item.weight * 100).toFixed(1) + '%')
      .join(' · ');
    const comparisonNotes = ((D.benchmark && D.benchmark.comparability_notes) || []).join(' ');
    $('benchmark-method').textContent =
      'Contributions and withdrawals are excluded from both the portfolio and the daily-rebalanced allocation blend.' +
      (blendText ? ' Current blend: ' + blendText + '.' : '') +
      (comparisonNotes ? ' Comparability notes: ' + comparisonNotes : '');
  }

  function renderPerformanceTable() {
    const performanceBody = $('performance-body');
    performanceBody.innerHTML = '';
    for (const row of (D.performance || [])) {
      const difference = row.Difference;
      const tr = document.createElement('tr');
      tr.innerHTML =
        '<th scope="row">' + esc(row.Horizon) + '</th>' +
        '<td class="basis">' + esc(row['Return Basis']) + '</td>' +
        '<td class="num ' + gainClass(row['Portfolio TWR']) + '">' + pctOrDash(row['Portfolio TWR']) + '</td>' +
        '<td class="num ' + gainClass(row['Benchmark TWR']) + '">' + pctOrDash(row['Benchmark TWR']) + '</td>' +
        '<td class="num ' + gainClass(difference) + '">' + pctOrDash(difference) + '</td>';
      performanceBody.appendChild(tr);
    }
  }

  const riskDefinitions = [
    ['Annualized volatility', 'Annualized Volatility', 'pct', 'Annualized standard deviation of daily portfolio returns.'],
    ['Sharpe ratio', 'Sharpe', 'ratio', 'Excess annual return per unit of total volatility.'],
    ['Beta', 'Beta', 'ratio', 'Sensitivity to the blended benchmark; 1.00 moves in line with it.'],
    ['Correlation', 'Correlation', 'ratio', 'Direction and strength of co-movement with the benchmark.'],
    ['Information ratio', 'Information Ratio', 'ratio', 'Active return per unit of tracking error.'],
    ['Treynor ratio', 'Treynor', 'pct', 'Annual excess return per unit of benchmark beta.'],
    ["Jensen's alpha", "Jensen's Alpha", 'pct', 'Annual return above the CAPM-implied return.'],
    ['Probability of loss', 'Probability of Loss', 'pct', 'Parametric probability of a negative annual return.'],
    ['95% VaR return threshold', 'VaR 95% (%)', 'pct', 'Estimated lower-tail annual return at 95% confidence.'],
    ['95% VaR (CAD)', 'VaR 95% ($)', 'cad', 'Current-value equivalent of the 95% return threshold.'],
    ['99% VaR return threshold', 'VaR 99% (%)', 'pct', 'Estimated lower-tail annual return at 99% confidence.'],
    ['99% VaR (CAD)', 'VaR 99% ($)', 'cad', 'Current-value equivalent of the 99% return threshold.'],
  ];
  function formatRisk(value, format) {
    if (!Number.isFinite(value)) return 'N/A';
    if (format === 'pct') return pct(value);
    if (format === 'cad') return cad(value);
    return value.toFixed(2);
  }
  function renderRiskGrid() {
    const riskGrid = $('risk-grid');
    riskGrid.innerHTML = '';
    for (const [label, key, format, help] of riskDefinitions) {
      const value = D.risk ? D.risk[key] : null;
      // One <div> per term keeps each dt with its dd pair inside the <dl> grid.
      const stat = document.createElement('div');
      stat.className = 'stat';
      stat.innerHTML = '<dt class="stat-label">' + label + '</dt>' +
        '<dd class="stat-value">' + formatRisk(value, format) + '</dd>' +
        '<dd class="stat-help">' + help + '</dd>';
      riskGrid.appendChild(stat);
    }
  }

  function setReturnValue(id, value) {
    const el = $(id);
    if (!Number.isFinite(value)) { el.textContent = 'N/A'; el.className = 'nf-stat-value'; return; }
    el.textContent = pct(value);
    el.className = 'nf-stat-value ' + gainClass(value);
  }

  function timeWeightedReturn(start, end, field) {
    let factor = 1, observations = 0;
    for (const row of dailyReturnRows) {
      if (row.date <= start || row.date > end || !Number.isFinite(row[field])) continue;
      factor *= 1 + row[field];
      observations += 1;
    }
    return observations ? factor - 1 : NaN;
  }
  function annualizedTwr(periodReturn, start, end) {
    if (!Number.isFinite(periodReturn) || periodReturn < -1) return NaN;
    const days = Math.max(0, (new Date(end + 'T00:00:00Z') - new Date(start + 'T00:00:00Z')) / 86400000);
    if (days === 0) return 0;
    return Math.expm1(Math.log1p(periodReturn) * 365 / days);
  }
  function shiftYears(dateText, years) {
    const d = new Date(dateText + 'T00:00:00Z');
    d.setUTCFullYear(d.getUTCFullYear() - years);
    return d.toISOString().slice(0, 10);
  }

  function renderValueWindow(start, end) {
    const points = (D.daily_values || []).filter(d => d.date >= start && d.date <= end);
    const step = Math.max(1, Math.floor(points.length / 500));
    const plotted = points.filter((_, i) => i % step === 0 || i === points.length - 1);
    const flows = (D.external_flows || []).slice().sort((a, b) => a.date < b.date ? -1 : 1);
    let fi = 0, net = 0;
    const contributed = plotted.map(d => { while (fi < flows.length && flows[fi].date <= d.date) net += flows[fi++].flow_cad; return net; });
    if (valueChart) valueChart.destroy();
    // Value is the net figure (accent, as on Report's net worth); contributions
    // are the reference line, so they take the dashed prior colour.
    const valueColor = NFChart.color('accent'), contribColor = NFChart.color('prior'), ring = NFChart.color('ink');
    valueChart = new Chart($('value-chart'), {
      type: 'line',
      data: { labels: plotted.map(d => d.date), datasets: [{
        label: 'Portfolio value', data: plotted.map(d => d.value_cad),
        borderColor: valueColor, backgroundColor: NFChart.color('accent', .12),
        borderWidth: 2, pointRadius: 0, pointHitRadius: 24,
        pointHoverRadius: 7, pointHoverBorderWidth: 2,
        pointHoverBackgroundColor: valueColor, pointHoverBorderColor: ring,
        fill: true, tension: 0.3,
      }, {
        // Drawn transparent (not hidden) so the y-axis doesn't rescale when it appears on hover.
        label: 'Net contributions', data: contributed, borderColor: 'transparent', borderWidth: 1.5, borderDash: [6, 4],
        pointRadius: 0, pointHoverRadius: 7, pointHoverBorderWidth: 2,
        pointHoverBackgroundColor: contribColor, pointHoverBorderColor: ring,
        fill: false, stepped: true,
      }]},
      // afterEvent, not options.onHover: Chart.js skips onHover for mouseout, so the line never hid.
      plugins: [{ id: 'contribHover', afterEvent: chart => {
        const line = chart.data.datasets[1], color = chart.getActiveElements().length ? contribColor : 'transparent';
        if (line.borderColor !== color) { line.borderColor = color; chart.update('none'); }
      } }],
      options: {
        responsive: true, maintainAspectRatio: false,
        interaction: { mode:'index', axis:'x', intersect:false },
        plugins: { legend: {display:false}, tooltip: { mode:'index', intersect:false, callbacks: {
          label: ctx => ctx.dataset.label + ': ' + cad2(ctx.parsed.y),
          // Fixed swatches: the contributions line's own colour is transparent until hover.
          labelColor: ctx => { const c = ctx.datasetIndex ? contribColor : valueColor; return { borderColor: c, backgroundColor: c }; },
        } } },
        scales: {
          x: { ticks: { maxTicksLimit: 8 }, grid: { color: NFChart.color('grid') } },
          y: { ticks: { callback: v => CAD.format(v) }, grid: { color: NFChart.color('grid') } },
        }
      }
    });
  }

  function renderReturnWindow() {
    updateAsOfFollow();
    const start = $('window-start').value, end = $('window-end').value;
    const error = $('pf-window-error');
    if (!start || !end || start > end) { error.textContent = 'Choose a valid start date on or before the end date.'; return; }
    const rows = dailyReturnRows.filter(r => r.date > start && r.date <= end);
    if (!rows.length) { error.textContent = 'No return data is available for this window.'; return; }
    error.textContent = '';
    const portfolioPeriod = timeWeightedReturn(start, end, 'portfolio');
    const benchmarkPeriod = timeWeightedReturn(start, end, 'benchmark');
    const portfolioAnnualized = annualizedTwr(portfolioPeriod, start, end);
    const benchmarkAnnualized = annualizedTwr(benchmarkPeriod, start, end);
    setReturnValue('window-portfolio', portfolioAnnualized);
    setReturnValue('window-benchmark', benchmarkAnnualized);
    setReturnValue('window-difference', portfolioAnnualized - benchmarkAnnualized);
    setReturnValue('window-period', portfolioPeriod);
    renderValueWindow(start, end);

    const step = Math.max(1, Math.floor(rows.length / 200));
    let portfolioFactor = 1, benchmarkFactor = 1;
    const plotted = [{date:start, portfolio:0, benchmark:0}];
    rows.forEach((row, i) => {
      if (Number.isFinite(row.portfolio)) portfolioFactor *= 1 + row.portfolio;
      if (Number.isFinite(row.benchmark)) benchmarkFactor *= 1 + row.benchmark;
      if (i % step === 0 || i === rows.length - 1) {
        plotted.push({ date: row.date, portfolio: portfolioFactor - 1, benchmark: benchmarkFactor - 1 });
      }
    });
    if (returnWindowChart) returnWindowChart.destroy();
    returnWindowChart = new Chart($('return-window-chart'), {
      type: 'line',
      data: { labels: plotted.map(p => p.date), datasets: [
        {label:'Portfolio cumulative return', data:plotted.map(p => Number.isFinite(p.portfolio) ? p.portfolio * 100 : null), borderColor:NFChart.color('accent'), backgroundColor:NFChart.color('accent'), borderWidth:2, pointRadius:0, pointHitRadius:24, pointHoverRadius:5, tension:.2},
        // The benchmark is the reference series: prior colour, dashed.
        {label:'Benchmark cumulative return', data:plotted.map(p => Number.isFinite(p.benchmark) ? p.benchmark * 100 : null), borderColor:NFChart.color('prior'), backgroundColor:NFChart.color('prior'), borderDash:[6, 4], borderWidth:2, pointRadius:0, pointHitRadius:24, pointHoverRadius:5, tension:.2},
      ]},
      options: {
        responsive:true, maintainAspectRatio:false,
        interaction:{mode:'index',axis:'x',intersect:false},
        plugins:{legend:{align:'end'},tooltip:{mode:'index',intersect:false,callbacks:{label:ctx => ctx.dataset.label + ': ' + ctx.parsed.y.toFixed(2) + '%'}}},
        scales:{
          x:{ticks:{maxTicksLimit:8},grid:{color:NFChart.color('grid')}},
          y:{ticks:{callback:v => v.toFixed(0) + '%'},grid:{color:NFChart.color('grid')}}
        }
      }
    });
  }

  // Show which quick range produced the current window (none after a typed date).
  function markRange(range) {
    document.querySelectorAll('#view-portfolio [data-range]').forEach(button => {
      button.setAttribute('aria-pressed', String(button.dataset.range === range));
    });
  }

  // The last return date on or before the top bar's "as of" date (the first
  // date when it is earlier than all of them). The window ends there.
  function asOfEnd() {
    if (!dailyReturnRows.length) return '';
    const wanted = window.HubAsOf ? window.HubAsOf.get() : dailyReturnRows[dailyReturnRows.length - 1].date;
    let end = dailyReturnRows[0].date;
    for (const row of dailyReturnRows) { if (row.date <= wanted) end = row.date; else break; }
    return end;
  }

  function rangeStart(range, end) {
    const minDate = $('window-start').min;
    let nextStart = minDate;
    if (range === 'ytd') nextStart = end.slice(0, 4) + '-01-01';
    if (range === '1y') nextStart = shiftYears(end, 1);
    if (range === '3y') nextStart = shiftYears(end, 3);
    if (range === '5y') nextStart = shiftYears(end, 5);
    return nextStart < minDate ? minDate : nextStart;
  }

  // The window's own end date is an override until the top-bar date changes.
  function updateAsOfFollow() {
    $('pf-asof-follow').hidden = !dailyReturnRows.length || $('window-end').value === asOfEnd();
    const end = $('window-end').value;
    $('as-of').textContent = end && end < D.as_of_date
      ? `Holdings and returns as of ${D.as_of_date} · Return window and value to ${end}`
      : 'As of ' + D.as_of_date;
  }

  function setupReturnWindow() {
    dailyReturnRows = (D.daily_returns || []).filter(r => r.date).sort((a,b) => a.date.localeCompare(b.date));
    if (!dailyReturnRows.length) return;
    const minDate = dailyReturnRows[0].date, maxDate = dailyReturnRows[dailyReturnRows.length - 1].date;
    const startInput = $('window-start'), endInput = $('window-end');
    startInput.min = minDate; startInput.max = maxDate; startInput.value = minDate;
    endInput.min = minDate; endInput.max = maxDate; endInput.value = asOfEnd();
    markRange('all');
    renderReturnWindow();
  }

  const EXCLUDED_ALLOCATION_LABELS = new Set(['unknown', 'other']);
  function isExcludedAllocationBucket(name) {
    return EXCLUDED_ALLOCATION_LABELS.has(name) || name.startsWith('not classified');
  }
  function normalizedAllocationItems(key) {
    const classified = ((D.exposure || {})[key] || []).filter(item => {
      const name = String(item.bucket || '').trim().toLowerCase();
      return !isExcludedAllocationBucket(name) && Number(item.weight || 0) > 0;
    });
    const total = classified.reduce((sum, item) => sum + Number(item.weight || 0), 0);
    if (total <= 0) return [];
    // Total is computed across every classified bucket before any are folded,
    // so displayed shares aren't inflated by buckets left out of the slots.
    const items = classified.map(item => ({...item, normalizedWeight: Number(item.weight || 0) / total}));
    // Eight colour slots in fixed order; buckets past the eighth fold into one
    // slice in the --chart-other colour instead of cycling the palette.
    if (items.length <= ALLOC_SLOTS) return items;
    const rest = items.slice(ALLOC_SLOTS - 1);
    return [...items.slice(0, ALLOC_SLOTS - 1), {
      bucket: rest.length + ' more buckets',
      normalizedWeight: rest.reduce((sum, item) => sum + item.normalizedWeight, 0),
      folded: true,
    }];
  }
  function renderAlloc(key) {
    const items = normalizedAllocationItems(key);
    if (allocChart) { allocChart.destroy(); allocChart = null; }
    $('alloc-empty').hidden = items.length > 0;
    $('alloc-chart-wrap').hidden = !items.length;
    if (!items.length) return;
    const narrow = $('alloc-chart-wrap').clientWidth < 420;
    allocChart = new Chart($('alloc-chart'), {
      type: 'doughnut',
      data: { labels: items.map(d => d.bucket), datasets: [{
        data: items.map(d => +(d.normalizedWeight * 100).toFixed(4)),
        backgroundColor: items.map((d, i) => d.folded ? NFChart.color('other') : NFChart.categorical(i)),
      }] },
      options: {
        responsive: true, maintainAspectRatio: false,
        plugins: {
          legend: { position: narrow ? 'bottom' : 'right', labels: { padding: 8 } },
          tooltip: { callbacks: { label: ctx => ctx.label + ': ' + ctx.parsed.toFixed(1) + '%' } }
        }
      }
    });
  }

  function renderAccountChart() {
    // Chart.js 4 throws if a canvas is reused without destroy(); that aborted
    // renderAll() after a Refresh, before the holdings table was redrawn.
    if (accountChart) { accountChart.destroy(); accountChart = null; }
    const hasAccounts = !!(D.account_breakdown && D.account_breakdown.length);
    $('account-empty').hidden = hasAccounts;
    $('account-chart-wrap').hidden = !hasAccounts;
    if (hasAccounts) {
      // Accounts are named on the axis, so one series colour is enough.
      accountChart = new Chart($('account-chart'), {
        type: 'bar',
        data: { labels: D.account_breakdown.map(d => d.account_type), datasets: [{ data: D.account_breakdown.map(d => d.value_cad), backgroundColor: NFChart.categorical(0) }] },
        options: {
          responsive: true, maintainAspectRatio: false,
          plugins: { legend:{display:false}, tooltip:{ callbacks:{ label: ctx => cad(ctx.parsed.y) } } },
          scales: {
            x: { grid:{display:false} },
            // Pinned at $0: one account below $0 would otherwise drop the axis a whole tick (e.g. -$20k).
            y: { min: 0, ticks:{ callback: v => CAD.format(v) }, grid:{ color: NFChart.color('grid') } }
          }
        }
      });
    }
  }

  function renderTable() {
    const accountFilter = $('account-filter');
    const selectedAccount = accountFilter.value;
    const sourceRows = selectedAccount
      ? (D.account_positions || []).filter(p => p.account_type === selectedAccount)
      : (D.positions || []);
    const rows = [...sourceRows].sort((a, b) => {
      const va = a[sortCol] ?? '', vb = b[sortCol] ?? '';
      if (typeof va === 'string') return sortAsc ? va.localeCompare(vb) : vb.localeCompare(va);
      return sortAsc ? va - vb : vb - va;
    });
    const displayedValue = rows.reduce((total, p) => total + p.value_cad, 0);
    const selectedAccountTotal = selectedAccount
      ? ((D.account_breakdown || []).find(a => a.account_type === selectedAccount) || {}).value_cad
      : D.total_value_cad;
    const weightBase = selectedAccountTotal || displayedValue;
    $('holdings-summary').textContent = rows.length + (rows.length === 1 ? ' holding, ' : ' holdings, ') + CAD.format(displayedValue);
    const size = pageSize === 'all' ? rows.length || 1 : Number(pageSize);
    const pages = Math.max(1, Math.ceil(rows.length / size));
    page = Math.min(page, pages - 1);
    const first = page * size;
    const pageRows = rows.slice(first, first + size);
    $('holdings-pager').hidden = pages <= 1;
    $('holdings-page-info').textContent =
      `${first + 1}–${first + pageRows.length} of ${rows.length}, page ${page + 1} of ${pages}`;
    $('holdings-prev').disabled = page === 0;
    $('holdings-next').disabled = page >= pages - 1;
    document.querySelectorAll('#holdings-table thead th[data-col]').forEach(th => {
      th.setAttribute('aria-sort', th.dataset.col !== sortCol ? 'none' : sortAsc ? 'ascending' : 'descending');
    });
    const tbody = $('holdings-body');
    tbody.innerHTML = '';
    for (const p of pageRows) {
      const gc = gainClass(p.accrued_gain_cad);
      const tr = document.createElement('tr');
      tr.innerHTML =
        '<th scope="row"><span class="ticker-badge">' + esc(p.ticker) + '</span>' +
          (overrides.some(o => o.ticker === p.ticker) ? '<span class="manual-tag nf-badge" title="Manual price from Manual prices">Manual</span>' : '') + '</th>' +
        '<td><span class="name-cell" title="' + esc(p.name) + '">' + esc(p.name) + '</span></td>' +
        '<td class="num">' + UNITS.format(p.units) + '</td>' +
        '<td class="num">' + cad2(p.price_cad) + '</td>' +
        '<td class="num">' + cad(p.value_cad) + '</td>' +
        '<td class="num">' + cad(p.total_acb) + '</td>' +
        '<td class="num ' + gc + '">' + signedCad(p.accrued_gain_cad) + '</td>' +
        '<td class="num ' + gc + '">' + pct(p.accrued_gain_pct) + '</td>' +
        '<td class="num">' + (weightBase ? p.value_cad / weightBase * 100 : 0).toFixed(1) + '%</td>';
      tbody.appendChild(tr);
    }
  }

  function renderHoldings() {
    const accountFilter = $('account-filter');
    const selected = accountFilter.value;
    accountFilter.innerHTML = '<option value="">All accounts</option>';
    const accountTypes = [...new Set([
      ...(D.account_positions || []).map(p => p.account_type),
      ...(D.account_breakdown || []).map(p => p.account_type),
    ])].sort();
    for (const accountType of accountTypes) {
      const option = document.createElement('option');
      option.value = accountType; option.textContent = accountType;
      accountFilter.appendChild(option);
    }
    accountFilter.value = accountTypes.includes(selected) ? selected : '';
    renderTable();
  }

  function renderAll() {
    renderHeader();
    renderCards();
    renderBenchmarkMethod();
    renderPerformanceTable();
    renderRiskGrid();
    setupReturnWindow();
    renderAlloc(document.querySelector('#exp-tabs .tab.active')?.dataset.key || 'asset_class');
    renderAccountChart();
    renderHoldings();
  }

  // ---- one-time event wiring ----
  // Total value, cost base and accrued gain each open the holdings behind
  // them in the drill-down drawer, sorted by that figure. The rows add up to
  // the card; the total value card comes from the daily value series, so any
  // gap to the holdings' sum is shown as its own row rather than hidden.
  const DRILLS = {
    value: {title: 'Total portfolio value', field: 'value_cad'},
    cost: {title: 'Total cost base', field: 'total_acb'},
    gain: {title: 'Accrued gain', field: 'accrued_gain_cad'},
  };

  function openHoldingsDrill(key) {
    const drill = DRILLS[key];
    if (!drill || !D || !window.HubDrill) return;
    const rows = [...(D.positions || [])].sort((a, b) => (b[drill.field] || 0) - (a[drill.field] || 0));
    const sum = field => rows.reduce((total, p) => total + (Number(p[field]) || 0), 0);
    const value = sum('value_cad'), cost = sum('total_acb');
    const gap = D.total_value_cad - value;
    const gainCell = v => ({text: signedCad(v), tone: !Number.isFinite(v) || Math.abs(v) < 0.005 ? '' : v >= 0 ? 'gain' : 'loss'});
    const body = rows.map(p => [p.ticker, cad(p.value_cad), cad(p.total_acb), gainCell(p.accrued_gain_cad)]);
    if (Math.abs(gap) >= 0.5) body.push(['Not in a holding', signedCad(gap), '—', gainCell(gap)]);
    const asOf = window.HubAsOf ? window.HubAsOf.get() : '';
    const notes = [];
    if (Math.abs(gap) >= 0.5) notes.push(`The holdings add up to ${CAD.format(value)}; the total comes from the daily value series, so the difference has its own row.`);
    if (asOf && asOf < D.as_of_date) notes.push(`NOFACE keeps no past holdings, so these are as of the last refresh, not the top-bar date.`);
    window.HubDrill.open({
      title: drill.title,
      summary: `Holdings as of ${D.as_of_date} · ${rows.length} holding${rows.length === 1 ? '' : 's'}`,
      sections: [{
        columns: [{label: 'Holding'}, {label: 'Value', num: true}, {label: 'Cost base', num: true}, {label: 'Accrued gain', num: true}],
        rows: body,
        totals: [['Total', cad(D.total_value_cad), cad(D.total_cost_base), gainCell(D.total_value_cad - D.total_cost_base)]],
        empty: 'No holdings in the last refresh.',
      }],
      note: notes.join(' '),
    });
  }

  function wire() {
    document.querySelector('#view-portfolio .pf-summary').addEventListener('click', event => {
      const button = event.target.closest('[data-pf-drill]');
      if (button) openHoldingsDrill(button.dataset.pfDrill);
    });
    // A typed date no longer matches any quick range, so none stays pressed.
    $('window-start').addEventListener('change', () => { markRange(null); renderReturnWindow(); });
    $('window-end').addEventListener('change', () => { markRange(null); renderReturnWindow(); });
    document.querySelectorAll('#view-portfolio [data-range]').forEach(button => button.addEventListener('click', () => {
      // Quick ranges end on the top-bar date, not the newest price.
      const range = button.dataset.range, end = asOfEnd();
      $('window-start').value = rangeStart(range, end);
      $('window-end').value = end;
      markRange(range);
      renderReturnWindow();
    }));
    $('pf-asof-follow').addEventListener('click', () => {
      const pressed = document.querySelector('#view-portfolio [data-range][aria-pressed="true"]');
      const end = asOfEnd();
      $('window-end').value = end;
      if (pressed) $('window-start').value = rangeStart(pressed.dataset.range, end);
      else if ($('window-start').value > end) $('window-start').value = $('window-start').min;
      renderReturnWindow();
      $('window-end').focus();
    });
    $('exp-tabs').addEventListener('click', e => {
      const tab = e.target.closest('[data-key]');
      if (!tab) return;
      document.querySelectorAll('#exp-tabs .tab').forEach(t => { t.classList.remove('active'); t.setAttribute('aria-pressed', 'false'); });
      tab.classList.add('active');
      tab.setAttribute('aria-pressed', 'true');
      renderAlloc(tab.dataset.key);
    });
    $('account-filter').addEventListener('change', () => { page = 0; renderTable(); });
    document.querySelector('#holdings-table thead').addEventListener('click', e => {
      const th = e.target.closest('[data-col]');
      if (!th) return;
      const col = th.dataset.col;
      if (sortCol === col) sortAsc = !sortAsc; else { sortCol = col; sortAsc = false; }
      page = 0;
      renderTable();
    });
    const sizeSelect = $('holdings-page-size');
    if (![...sizeSelect.options].some(o => o.value === pageSize)) pageSize = '20';
    sizeSelect.value = pageSize;
    sizeSelect.addEventListener('change', () => {
      pageSize = sizeSelect.value;
      localStorage.setItem(PAGE_SIZE_KEY, pageSize);
      page = 0;
      renderTable();
    });
    $('holdings-prev').addEventListener('click', () => { page -= 1; renderTable(); });
    $('holdings-next').addEventListener('click', () => { page += 1; renderTable(); });
    $('pf-refresh').addEventListener('click', startRefresh);
    $('pf-retry').addEventListener('click', load);
    $('pf-overrides-toggle').addEventListener('click', () => {
      if (overrideDraft) closeOverrides(); else openOverrides();
    });
    const panel = $('pf-overrides');
    panel.addEventListener('input', e => {
      const tr = e.target.closest('tr[data-i]');
      if (tr && e.target.dataset.key) overrideDraft[+tr.dataset.i][e.target.dataset.key] = e.target.value;
    });
    panel.addEventListener('click', e => {
      const btn = e.target.closest('button[data-action]');
      if (!btn) return;
      const action = btn.dataset.action;
      if (action === 'remove') { overrideDraft.splice(+btn.closest('tr').dataset.i, 1); renderOverrides(); }
      else if (action === 'add') { overrideDraft.push({ticker:'', price:'', note:'', updated:''}); renderOverrides(); }
      else if (action === 'cancel') closeOverrides();
      else if (action === 'save') saveOverrides();
    });
  }

  // ---- manual prices (PriceOverrides sheet) ----
  async function loadOverrides() {
    try {
      const res = await fetch('/api/portfolio/price-overrides');
      const data = await res.json();
      overrides = res.ok ? data.overrides || [] : [];
    } catch (e) { overrides = []; }
    $('pf-overrides-toggle').textContent = `Manual prices (${overrides.length})`;
  }

  function openOverrides() {
    overrideDraft = overrides.map(o => ({...o, price: String(o.price)}));
    if (!overrideDraft.length) overrideDraft.push({ticker:'', price:'', note:'', updated:''});
    $('pf-overrides').hidden = false;
    $('pf-overrides-toggle').setAttribute('aria-expanded', 'true');
    renderOverrides();
  }

  function closeOverrides(message) {
    overrideDraft = null;
    $('pf-overrides').hidden = !message;
    $('pf-overrides-toggle').setAttribute('aria-expanded', 'false');
    $('pf-overrides').innerHTML = message ? '<p class="nf-note overrides-msg" role="status">' + esc(message) + '</p>' : '';
  }

  function renderOverrides(error) {
    $('pf-overrides').innerHTML =
      '<p class="nf-note overrides-help">Holdings no provider can price use these CAD prices. Changes apply on the next Refresh.</p>' +
      '<div class="nf-table-wrap"><table class="nf-table overrides-table"><thead><tr><th scope="col">Ticker</th><th scope="col" class="num">Price (CAD)</th><th scope="col">Note</th><th scope="col">Updated</th><th scope="col"><span class="visually-hidden">Remove</span></th></tr></thead><tbody>' +
      overrideDraft.map((o, i) =>
        '<tr data-i="' + i + '">' +
        '<td><input class="nf-input" data-key="ticker" value="' + esc(o.ticker) + '" size="8" aria-label="Ticker"></td>' +
        '<td class="num"><input class="nf-input num" data-key="price" value="' + esc(o.price) + '" inputmode="decimal" size="9" aria-label="Price in CAD"></td>' +
        '<td><input class="nf-input" data-key="note" value="' + esc(o.note) + '" size="22" aria-label="Note"></td>' +
        '<td class="muted">' + esc(o.updated || '—') + '</td>' +
        '<td><button type="button" class="nf-btn nf-btn--icon nf-btn--text overrides-link" data-action="remove" title="Remove" aria-label="Remove ' + esc(o.ticker || 'this row') + '"><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg></button></td></tr>'
      ).join('') +
      '</tbody></table></div>' +
      '<div class="overrides-actions">' +
      '<button type="button" class="nf-btn nf-btn--sm overrides-link" data-action="add">Add a price</button>' +
      '<span class="overrides-error" role="alert">' + esc(error || '') + '</span>' +
      '<button type="button" class="nf-btn nf-btn--sm nf-btn--text overrides-link" data-action="cancel">Cancel</button>' +
      '<button type="button" class="nf-btn nf-btn--sm nf-btn--primary overrides-save" data-action="save">Save</button></div>';
  }

  async function saveOverrides() {
    const rows = overrideDraft
      .filter(o => o.ticker.trim() || String(o.price).trim())
      .map(o => ({ticker: o.ticker.trim(), price: Number(String(o.price).replace(/[$,\s]/g, '')), note: o.note || ''}));
    try {
      const res = await fetch('/api/portfolio/price-overrides', {
        method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({overrides: rows}),
      });
      const data = await res.json();
      if (!res.ok) { renderOverrides(data.error || 'Couldn\'t save manual prices. Try again.'); return; }
      overrides = data.overrides || [];
      $('pf-overrides-toggle').textContent = `Manual prices (${overrides.length})`;
      closeOverrides('Saved. Press Refresh from LSEG to revalue.');
      if (D) renderTable();
    } catch (e) {
      renderOverrides('Lost contact with the server: ' + e.message);
    }
  }

  // ---- refresh action ----
  // Disabled while the pipeline runs; aria-busy draws the shared nf-btn spinner.
  function setRefreshing(on) {
    const button = $('pf-refresh');
    button.disabled = on;
    if (on) button.setAttribute('aria-busy', 'true'); else button.removeAttribute('aria-busy');
  }

  async function startRefresh() {
    setRefreshing(true);
    $('pf-refresh-status').textContent = 'Starting…';
    try {
      const res = await fetch('/api/portfolio/refresh', {method:'POST'});
      const data = await res.json();
      if (!res.ok) {
        $('pf-refresh-status').textContent = data.error || 'Couldn\'t start the refresh. Check that LSEG Workspace is open.';
        setRefreshing(false);
        return;
      }
    } catch (e) {
      $('pf-refresh-status').textContent = 'Couldn\'t start the refresh: ' + e.message;
      setRefreshing(false);
      return;
    }
    pollStatus();
  }

  function pollStatus() {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(async () => {
      try {
        const status = await (await fetch('/api/portfolio/status')).json();
        // The log lives in a disclosure: shown once there is a log, opened on failure.
        const logPanel = $('pf-refresh-log-panel');
        logPanel.hidden = !(status.log && status.log.length);
        $('pf-refresh-log').textContent = (status.log || []).join('\n');
        if (status.state === 'running') {
          $('pf-refresh-status').textContent = 'Running…';
          pollStatus();
        } else {
          setRefreshing(false);
          if (status.state === 'error' && !logPanel.hidden) logPanel.open = true;
          $('pf-refresh-status').textContent = status.state === 'error'
            ? 'Failed: ' + (status.error || 'see log below')
            : 'Refreshed.';
          if (status.state !== 'error') load();
        }
      } catch (e) {
        setRefreshing(false);
        $('pf-refresh-status').textContent = 'Lost contact with the server: ' + e.message;
      }
    }, 1500);
  }

  // ---- entry point ----
  // Exactly one of loading / error / empty / content is shown at a time.
  function showState(which) {
    $('pf-loading').hidden = which !== 'loading';
    $('pf-load-error').hidden = which !== 'error';
    $('pf-empty').hidden = which !== 'empty';
    $('pf-content').hidden = which !== 'content';
  }

  async function load() {
    if (!wired) { wire(); wired = true; }
    if (!D) showState('loading');
    let data;
    try {
      const res = await fetch('/api/portfolio/payload');
      data = await res.json();
      if (!res.ok) throw new Error(data.error || 'The server answered ' + res.status + '.');
    } catch (e) {
      $('pf-load-error-text').textContent = 'Couldn\'t read the cached portfolio (' + e.message +
        '). Check that NOFACE is still open, then try again.';
      showState('error');
      return;
    }
    await loadOverrides();
    if (!data.payload) {
      showState('empty');
      return;
    }
    D = data.payload;
    showState('content');
    renderAll();
    const staleness = data.stale_days;
    $('pf-refresh-status').textContent = data.generated_at
      ? `Last refreshed ${new Date(data.generated_at).toLocaleString()}` + (staleness != null && staleness >= 1 ? ` (${staleness.toFixed(1)} days ago)` : '')
      : '';
  }

  async function init() {
    // Pick up a refresh that's already running from a previous tab visit.
    try {
      const status = await (await fetch('/api/portfolio/status')).json();
      if (status.state === 'running') {
        if (!wired) { wire(); wired = true; }
        setRefreshing(true);
        pollStatus();
      }
    } catch (e) { /* server not reachable yet; load() below will surface it */ }
    await load();
  }

  return {init};
})();
