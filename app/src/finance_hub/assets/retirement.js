/* Retirement planner controller: live defaults, v3 browser persistence,
 * scheduled cash flows, reproducible Monte Carlo ranges, and fixed stress cases. */
window.HubRetirement = (() => {
  const STORAGE_KEY = 'financeHub.retirement.v3';
  const LEGACY_STORAGE_KEY = 'financeHub.retirement.v2';
  const CAD = new Intl.NumberFormat('en-CA', {style:'currency', currency:'CAD', maximumFractionDigits:0});
  const MONEY_INPUT = new Intl.NumberFormat('en-CA', {minimumFractionDigits:2, maximumFractionDigits:2});
  const $ = id => document.getElementById(id);
  // Figures show a true zero as a dash; prose and chart axes keep $0.
  const isZero = value => !(Math.abs(Number(value)) >= 0.005);
  const moneyText = value => CAD.format(Number(value) || 0);
  const money = value => isZero(value) ? '—' : moneyText(value);
  const perUnit = (value, unit) => isZero(value) ? '—' : money(value) + unit;
  // A tiny negative rounds to "-0.0"; show it as plain zero.
  const percent = value => value == null ? '—' : (Number(value) * 100).toFixed(1).replace(/^-0\.0$/, '0.0') + '%';
  const FIELDS = {
    starting_portfolio: 'rt-portfolio',
    annual_spending: 'rt-spending',
    annual_retirement_income: 'rt-income',
    annual_contribution: 'rt-contribution',
    nominal_return: 'rt-return',
    annual_volatility: 'rt-volatility',
    inflation_rate: 'rt-inflation',
    effective_tax_rate: 'rt-tax',
  };
  const RATE_FIELDS = new Set(['nominal_return', 'annual_volatility', 'inflation_rate', 'effective_tax_rate']);
  const MONEY_FIELDS = new Set(['starting_portfolio', 'annual_spending', 'annual_retirement_income', 'annual_contribution']);
  const SCHEDULE_NAME_LABELS = {income:'Income name', spending:'Spending phase name', event:'Event name'};
  const SCHEDULES = {
    income: {key:'income_streams', container:'rt-income-streams', empty:'rt-income-empty', amount:'annual_amount'},
    spending: {key:'spending_phases', container:'rt-spending-phases', empty:'rt-spending-empty', amount:'annual_amount'},
    event: {key:'one_time_events', container:'rt-one-time-events', empty:'rt-event-empty', amount:'amount'},
  };

  let live = null;
  let wired = false;
  let chart = null;
  let sourcesChart = null;
  let debounceTimer = null;
  let requestSequence = 0;
  let scheduleValues = {income:[], spending:[], event:[]};
  let benefitOverrides = {cppBasis:false, cppStart:false, oasBasis:false, oasStart:false};
  let lastForecastData = null;
  const TAX_ACCOUNT_FIELDS = {
    registered:'rt-acct-registered',
    tfsa:'rt-acct-tfsa',
    non_registered:'rt-acct-nonreg',
    non_registered_cost_base:'rt-acct-cost',
  };
  // Whole years chosen on the zoom slider; null means show the full plan.
  let chartZoomYears = null;

  function formatDate(value, includeTime=false) {
    if (!value) return 'Unavailable';
    const parsed = new Date(includeTime ? value : value + 'T00:00:00');
    return includeTime
      ? parsed.toLocaleString('en-CA', {dateStyle:'medium', timeStyle:'short'})
      : parsed.toLocaleDateString('en-CA', {year:'numeric', month:'short', day:'numeric'});
  }

  function storedValue(key) {
    try {
      const value = JSON.parse(localStorage.getItem(key));
      return value && typeof value === 'object' ? value : null;
    } catch (e) {
      return null;
    }
  }

  function loadSaved() {
    const current = storedValue(STORAGE_KEY);
    if (current) return current;
    const legacy = storedValue(LEGACY_STORAGE_KEY);
    if (!legacy) return null;
    const migrated = {
      ...legacy,
      annual_contribution: 0,
      date_of_birth: null,
      plan_through_age: 95,
      income_streams: [],
      spending_phases: [],
      one_time_events: [],
    };
    try {
      localStorage.setItem(STORAGE_KEY, JSON.stringify(migrated));
      localStorage.removeItem(LEGACY_STORAGE_KEY);
    } catch (e) { /* persistence is optional */ }
    return migrated;
  }

  function saveInputs(inputs) {
    const saved = {
      annual_retirement_income: inputs.annual_retirement_income,
      annual_contribution: inputs.annual_contribution,
      inflation_rate: inputs.inflation_rate,
      effective_tax_rate: inputs.effective_tax_rate,
      date_of_birth: inputs.date_of_birth,
      plan_through_age: inputs.plan_through_age,
      income_streams: inputs.income_streams,
      spending_phases: inputs.spending_phases,
      one_time_events: inputs.one_time_events,
    };
    if (!live || inputs.retirement_start_date !== live.defaults.retirement_start_date) {
      saved.retirement_start_date = inputs.retirement_start_date;
    }
    for (const name of ['starting_portfolio', 'annual_spending', 'nominal_return', 'annual_volatility']) {
      const tolerance = MONEY_FIELDS.has(name) ? .005 : .00005;
      if (!live || differs(inputs[name], live.defaults[name], tolerance)) saved[name] = inputs[name];
    }
    if (inputs.tax) {
      saved.tax = {province:inputs.tax.province, withdrawal_order:inputs.tax.withdrawal_order};
      const liveAccounts = live?.defaults.tax?.accounts || {};
      if (Object.keys(TAX_ACCOUNT_FIELDS).some(key => differs(inputs.tax.accounts[key], liveAccounts[key], .005))) {
        saved.tax.accounts = inputs.tax.accounts;
      }
    }
    if (benefitOverrides.cppBasis && $('rt-cpp-basis').value.trim()) saved.cpp_basis_monthly = inputNumber($('rt-cpp-basis'));
    if (benefitOverrides.cppStart && $('rt-cpp-start').value) saved.cpp_start_date = $('rt-cpp-start').value;
    if (benefitOverrides.oasBasis && $('rt-oas-basis').value.trim()) saved.oas_basis_monthly = inputNumber($('rt-oas-basis'));
    if (benefitOverrides.oasStart && $('rt-oas-start').value) saved.oas_start_date = $('rt-oas-start').value;
    try { localStorage.setItem(STORAGE_KEY, JSON.stringify(saved)); } catch (e) { /* optional */ }
  }

  function setInputs(values) {
    Object.entries(FIELDS).forEach(([name, id]) => {
      const value = values[name];
      $(id).value = value == null || !Number.isFinite(Number(value))
        ? ''
        : (RATE_FIELDS.has(name)
          ? (Number(value) * 100).toFixed(2)
          : MONEY_INPUT.format(Number(value)));
    });
    setTaxInputs(values.tax);
    $('rt-birth-date').value = values.date_of_birth || '';
    $('rt-start-date').value = values.retirement_start_date || '';
    $('rt-plan-age').value = values.plan_through_age == null ? 95 : values.plan_through_age;
    benefitOverrides = {
      cppBasis:Object.prototype.hasOwnProperty.call(values, 'cpp_basis_monthly'),
      cppStart:Object.prototype.hasOwnProperty.call(values, 'cpp_start_date'),
      oasBasis:Object.prototype.hasOwnProperty.call(values, 'oas_basis_monthly'),
      oasStart:Object.prototype.hasOwnProperty.call(values, 'oas_start_date'),
    };
    const incomeBasis = live?.sources.retirement_income_basis;
    $('rt-cpp-basis').value = MONEY_INPUT.format(
      benefitOverrides.cppBasis ? values.cpp_basis_monthly : incomeBasis.cpp_average_monthly_at_65,
    );
    $('rt-oas-basis').value = MONEY_INPUT.format(
      benefitOverrides.oasBasis ? values.oas_basis_monthly : incomeBasis.oas_max_monthly_65_to_74,
    );
    $('rt-cpp-start').value = benefitOverrides.cppStart ? values.cpp_start_date : '';
    $('rt-oas-start').value = benefitOverrides.oasStart ? values.oas_start_date : '';
    setSchedules({
      income: values.income_streams || [],
      spending: values.spending_phases || [],
      event: values.one_time_events || [],
    });
  }

  function setTaxInputs(saved) {
    const defaults = live?.defaults.tax || {};
    const tax = {...defaults, ...(saved || {})};
    const accounts = {...(defaults.accounts || {}), ...((saved && saved.accounts) || {})};
    if (tax.province) $('rt-province').value = tax.province;
    $('rt-withdrawal-order').value = tax.withdrawal_order || 'auto';
    Object.entries(TAX_ACCOUNT_FIELDS).forEach(([key, id]) => {
      const value = Number(accounts[key]);
      $(id).value = Number.isFinite(value) ? MONEY_INPUT.format(value) : MONEY_INPUT.format(0);
    });
  }

  function renderTaxOptions() {
    const options = live.tax_options;
    if (!options) return;
    $('rt-province').replaceChildren(...options.provinces.map(item => new Option(item.name, item.code)));
    $('rt-withdrawal-order').replaceChildren(...options.withdrawal_orders.map(item => new Option(item.label, item.key)));
    $('rt-tax-year').textContent = options.tax_year;
  }

  function readTaxInputs() {
    const accounts = {};
    Object.entries(TAX_ACCOUNT_FIELDS).forEach(([key, id]) => {
      const raw = $(id).value.trim();
      const value = raw === '' ? 0 : inputNumber($(id));
      if (!Number.isFinite(value) || value < 0) throw new Error('Account balances must be non-negative numbers.');
      accounts[key] = value;
    });
    if (accounts.non_registered_cost_base > accounts.non_registered) {
      throw new Error('Non-registered cost base cannot be more than the non-registered balance.');
    }
    return {
      province:$('rt-province').value || 'ON',
      withdrawal_order:$('rt-withdrawal-order').value || 'auto',
      accounts,
    };
  }

  function renderTaxMode() {
    const taxAware = Boolean($('rt-birth-date').value);
    $('rt-flat-tax-field').hidden = taxAware;
    $('rt-tax').disabled = taxAware;
    document.querySelectorAll('[data-tax-field]').forEach(input => { input.disabled = !taxAware; });
    $('rt-tax-mode-note').textContent = taxAware
      ? 'Each account is taxed separately each year, with CPP and OAS taxed as income.'
      : 'Add a date of birth to tax each account separately. Until then a flat rate applies.';
    const option = live?.tax_options?.provinces.find(item => item.code === $('rt-province').value);
    const notes = option ? option.notes : [];
    let mix = '';
    try {
      const tax = readTaxInputs();
      const total = tax.accounts.registered + tax.accounts.tfsa + tax.accounts.non_registered;
      const portfolio = inputNumber($('rt-portfolio'));
      if (total > 0 && Number.isFinite(portfolio) && differs(total, portfolio, 1)) {
        mix = `Accounts add up to ${moneyText(total)}; the mix is scaled to the ${moneyText(portfolio)} starting portfolio.`;
      } else if (total <= 0) {
        mix = 'No account balances entered: the portfolio is treated as non-registered at cost.';
      }
    } catch (e) { /* readInputs reports it */ }
    $('rt-tax-mix-note').textContent = taxAware ? [mix, ...notes].filter(Boolean).join(' ') : '';
  }

  function inputNumber(input) {
    return Number(input.value.trim().replace(/,/g, ''));
  }

  function formatMoneyInput(input) {
    const value = inputNumber(input);
    if (Number.isFinite(value)) input.value = MONEY_INPUT.format(value);
  }

  function readInputs() {
    const result = {};
    Object.entries(FIELDS).forEach(([name, id]) => {
      const raw = $(id).value.trim();
      const value = MONEY_FIELDS.has(name) ? inputNumber($(id)) : Number(raw);
      if (raw === '' || !Number.isFinite(value)) throw new Error('Complete every assumption with a valid number.');
      result[name] = value / (RATE_FIELDS.has(name) ? 100 : 1);
    });
    result.date_of_birth = $('rt-birth-date').value || null;
    result.retirement_start_date = $('rt-start-date').value;
    if (!result.retirement_start_date) throw new Error('Choose a retirement start date.');
    const planAge = Number($('rt-plan-age').value);
    if (!Number.isInteger(planAge) || planAge < 1 || planAge > 120) {
      throw new Error('Plan-through age must be a whole number from 1 to 120.');
    }
    result.plan_through_age = planAge;
    if (result.starting_portfolio < 0 || result.annual_spending < 0 ||
        result.annual_retirement_income < 0 || result.annual_contribution < 0) {
      throw new Error('Portfolio, spending, income, and contributions cannot be negative.');
    }
    if (result.inflation_rate < 0) throw new Error('Inflation cannot be negative in this forecast.');
    if (result.annual_volatility < 0) throw new Error('Volatility cannot be negative.');
    if (result.effective_tax_rate < 0 || result.effective_tax_rate >= 1) {
      throw new Error('Effective tax must be at least 0% and less than 100%.');
    }
    if (result.nominal_return - .02 <= -1) throw new Error('The conservative return must remain above -100%.');
    result.tax = result.date_of_birth ? readTaxInputs() : null;
    if (!result.tax) delete result.tax;
    result.income_streams = readSchedule('income');
    result.spending_phases = readSchedule('spending');
    result.one_time_events = readSchedule('event');
    return result;
  }

  function differs(left, right, tolerance=1e-9) {
    if (left == null || right == null) return left !== right;
    return Math.abs(Number(left) - Number(right)) > tolerance;
  }

  function setSchedules(values) {
    for (const type of Object.keys(SCHEDULES)) {
      scheduleValues[type] = Array.isArray(values[type]) ? values[type].map(row => ({...row})) : [];
      renderSchedule(type);
    }
  }

  function addInput(fields, type, index, name, value, options={}) {
    const field = document.createElement('label');
    field.className = 'nf-field';
    const caption = document.createElement('span');
    caption.className = 'nf-field-label schedule-field-label';
    caption.textContent = options.label || name;
    const input = document.createElement('input');
    input.className = 'nf-input';
    input.dataset.field = name;
    input.setAttribute('aria-label', options.label || name);
    input.placeholder = options.placeholder || '';
    if (options.date) {
      input.type = 'date';
      input.value = value || '';
    } else if (options.money) {
      input.type = 'text';
      input.inputMode = 'decimal';
      const parsedValue = Number(String(value == null ? '' : value).replace(/,/g, ''));
      input.value = value === '' || value == null || !Number.isFinite(parsedValue)
        ? '' : MONEY_INPUT.format(parsedValue);
      input.addEventListener('blur', () => {
        formatMoneyInput(input);
        scheduleValues[type][index][name] = inputNumber(input);
      });
    } else {
      input.type = 'text';
      input.value = value || '';
    }
    if (options.wide) field.classList.add('wide');
    input.addEventListener('input', () => {
      scheduleValues[type][index][name] = input.value;
      scheduleForecast();
    });
    field.append(caption, input);
    fields.appendChild(field);
  }

  function renderSchedule(type) {
    const config = SCHEDULES[type];
    const container = $(config.container);
    container.replaceChildren();
    scheduleValues[type].forEach((row, index) => {
      const wrapper = document.createElement('div');
      wrapper.className = 'schedule-row';
      const fields = document.createElement('div');
      fields.className = 'schedule-fields';
      addInput(fields, type, index, 'name', row.name, {wide:true, label:SCHEDULE_NAME_LABELS[type], placeholder:'Name'});
      addInput(fields, type, index, config.amount, row[config.amount], {
        wide:type !== 'event', money:true, label:type === 'event' ? 'Signed event amount' : 'Annual amount', placeholder:'Amount',
      });
      if (type === 'event') {
        addInput(fields, type, index, 'date', row.date, {date:true, label:'Event date'});
      } else {
        addInput(fields, type, index, 'start_date', row.start_date, {date:true, label:'Start date'});
        addInput(fields, type, index, 'end_date', row.end_date, {date:true, label:'End date (optional)'});
      }
      const remove = document.createElement('button');
      remove.type = 'button';
      remove.className = 'nf-btn nf-btn--icon schedule-remove';
      remove.setAttribute('aria-label', `Remove ${type} row`);
      remove.append(removeIcon());
      remove.addEventListener('click', () => {
        scheduleValues[type].splice(index, 1);
        renderSchedule(type);
        scheduleForecast();
      });
      wrapper.append(fields, remove);
      container.appendChild(wrapper);
    });
    const count = scheduleValues[type].length;
    $(config.empty).hidden = count > 0;
    const badge = container.closest('.schedule-card')?.querySelector('.schedule-count');
    if (badge) {
      badge.hidden = count === 0;
      badge.textContent = `${count} ${count === 1 ? 'row' : 'rows'}`;
    }
  }

  function removeIcon() {
    const ns = 'http://www.w3.org/2000/svg';
    const svg = document.createElementNS(ns, 'svg');
    svg.setAttribute('viewBox', '0 0 16 16');
    svg.setAttribute('aria-hidden', 'true');
    const path = document.createElementNS(ns, 'path');
    path.setAttribute('d', 'M4 4l8 8M12 4l-8 8');
    path.setAttribute('fill', 'none');
    path.setAttribute('stroke', 'currentColor');
    path.setAttribute('stroke-width', '1.5');
    path.setAttribute('stroke-linecap', 'round');
    svg.append(path);
    return svg;
  }

  function addSchedule(type) {
    const start = $('rt-start-date').value || (live && live.defaults.retirement_start_date) || '';
    if (type === 'income') {
      scheduleValues.income.push({name:'Income stream', annual_amount:inputNumber($('rt-income')) || 0, start_date:start, end_date:null});
    } else if (type === 'spending') {
      scheduleValues.spending.push({name:'Spending phase', annual_amount:inputNumber($('rt-spending')) || 0, start_date:start, end_date:null});
    } else {
      scheduleValues.event.push({name:'One-time event', amount:0, date:start});
    }
    renderSchedule(type);
    const rows = $(SCHEDULES[type].container).querySelectorAll('.schedule-row');
    rows[rows.length - 1]?.querySelector('input')?.focus();
    scheduleForecast();
  }

  function readSchedule(type) {
    const config = SCHEDULES[type];
    return [...$(config.container).querySelectorAll('.schedule-row')].map((row, index) => {
      const get = name => row.querySelector(`[data-field="${name}"]`).value.trim();
      const amountRaw = get(config.amount);
      const amount = Number(amountRaw.replace(/,/g, ''));
      const label = `${type} row ${index + 1}`;
      if (!Number.isFinite(amount)) throw new Error(`${label} needs a valid amount.`);
      if (type !== 'event' && amount < 0) throw new Error(`${label} amount cannot be negative.`);
      const result = {name:get('name') || `${type} ${index + 1}`, [config.amount]:amount};
      if (scheduleValues[type][index]?.kind) result.kind = scheduleValues[type][index].kind;
      if (scheduleValues[type][index]?.tax_treatment) result.tax_treatment = scheduleValues[type][index].tax_treatment;
      if (type === 'event') {
        result.date = get('date');
        if (!result.date) throw new Error(`${label} needs a date.`);
      } else {
        result.start_date = get('start_date');
        result.end_date = get('end_date') || null;
        if (!result.start_date) throw new Error(`${label} needs a start date.`);
        if (result.end_date && result.end_date <= result.start_date) {
          throw new Error(`${label} end date must be after its start date.`);
        }
      }
      return result;
    });
  }

  function dateAtAge(dateOfBirth, age) {
    const [year, month, day] = dateOfBirth.split('-').map(Number);
    const targetYear = year + age;
    const lastDay = new Date(Date.UTC(targetYear, month, 0)).getUTCDate();
    return `${targetYear}-${String(month).padStart(2, '0')}-${String(Math.min(day, lastDay)).padStart(2, '0')}`;
  }

  function clampBenefitStart(retirementStartDate, dateOfBirth, minimumAge, maximumAge) {
    const minimumDate = dateAtAge(dateOfBirth, minimumAge);
    const maximumDate = dateAtAge(dateOfBirth, maximumAge);
    if (retirementStartDate < minimumDate) return minimumDate;
    if (retirementStartDate > maximumDate) return maximumDate;
    return retirementStartDate;
  }

  function adjustmentMonths(dateOfBirth, startDate, standardAge) {
    const [birthYear, birthMonth, birthDay] = dateOfBirth.split('-').map(Number);
    const [startYear, startMonth, startDay] = startDate.split('-').map(Number);
    let elapsedMonths = (startYear - birthYear) * 12 + startMonth - birthMonth;
    const anniversaryDay = Math.min(
      birthDay, new Date(Date.UTC(startYear, startMonth, 0)).getUTCDate(),
    );
    if (startDay < anniversaryDay) elapsedMonths -= 1;
    return elapsedMonths - standardAge * 12;
  }

  function monthCount(value) {
    const absolute = Math.abs(value);
    return Number.isInteger(absolute) ? absolute.toFixed(0) : absolute.toFixed(1);
  }

  function ageAtDate(dateOfBirth, value) {
    if (!dateOfBirth || !isIsoDate(value) || value < dateOfBirth) return null;
    return adjustmentMonths(dateOfBirth, value, 0) / 12;
  }

  function renderAgeNote(id, dateOfBirth, value, label) {
    const age = ageAtDate(dateOfBirth, value);
    $(id).textContent = age == null ? '' : `${label}: ${age.toFixed(1)}`;
  }

  function isIsoDate(value) {
    const match = /^(\d{4})-(\d{2})-(\d{2})$/.exec(value || '');
    if (!match) return false;
    const year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
    const parsed = new Date(Date.UTC(year, month - 1, day));
    return parsed.getUTCFullYear() === year
      && parsed.getUTCMonth() === month - 1
      && parsed.getUTCDate() === day;
  }

  function timingAdjustment(months, earlyRate, deferralRate) {
    if (Math.abs(months) < .001) return 'None (standard age)';
    if (months < 0) return `${monthCount(months)} mo early × −${percent(earlyRate)}/mo`;
    return `${monthCount(months)} mo deferred × +${percent(deferralRate)}/mo`;
  }

  function renderSourceStatus() {
    if (!live) return;
    renderIncomeSource();
    const messages = [];
    const source = live.sources;
    if (live.defaults.starting_portfolio == null) {
      messages.push('No cached portfolio is available; enter a starting value or refresh the Portfolio tab.');
    } else if (source.portfolio_stale_days != null && source.portfolio_stale_days >= 1) {
      messages.push(`The portfolio cache is ${source.portfolio_stale_days.toFixed(1)} days old.`);
    }
    try {
      const current = readInputs();
      if (differs(current.starting_portfolio, live.defaults.starting_portfolio, .005) ||
          differs(current.annual_spending, live.defaults.annual_spending, .005)) {
        messages.push('Using your edited portfolio and spending. Live values are shown above.');
      }
      if (differs(current.nominal_return, live.defaults.nominal_return, .00005)) {
        messages.push(`Growth rate is your own value. Enter ${percent(live.defaults.nominal_return)} to go back to the default.`);
      }
      if (differs(current.annual_volatility, live.defaults.annual_volatility, .00005)) {
        messages.push('Volatility is your own value. Clear it to use the portfolio default.');
      }
      if (!current.date_of_birth) {
        messages.push('Add a date of birth to use the plan-through age. Until then the plan runs 60 years.');
      }
      if (current.retirement_start_date !== live.defaults.retirement_start_date) {
        messages.push(`Retirement withdrawals are delayed until ${formatDate(current.retirement_start_date)}.`);
      }
    } catch (e) { /* forecast validation reports incomplete inputs */ }
    $('rt-source-status').textContent = messages.join(' ');
    $('rt-open-portfolio').hidden =
      !(live.defaults.starting_portfolio == null || (source.portfolio_stale_days != null && source.portfolio_stale_days >= 1));
  }

  function cppOasEstimate(dateOfBirth, cppStartDate, oasStartDate, cppBasis, oasBasis, basis) {
    const cppMonths = adjustmentMonths(dateOfBirth, cppStartDate, basis.cpp_standard_age);
    const cppRate = cppMonths < 0 ? basis.cpp_early_reduction_per_month : basis.cpp_deferral_increase_per_month;
    const cppMonthly = cppBasis * (1 + cppMonths * cppRate);
    const oasMonths = adjustmentMonths(dateOfBirth, oasStartDate, basis.oas_standard_age);
    const oasMonthly = oasBasis * (1 + oasMonths * basis.oas_deferral_increase_per_month);
    return {
      cppBasis, cppStartDate, cppMonths, cppRate, cppMonthly,
      oasBasis, oasStartDate, oasMonths, oasMonthly,
      annual:(cppMonthly + oasMonthly) * 12,
    };
  }

  function removeDuplicatedCppOasBaseIncome() {
    const generated = scheduleValues.income.filter(row => row.kind === 'cpp_oas_estimate');
    const duplicatedAnnual = generated.length
      ? generated.reduce((total, row) => total + Number(row.annual_amount || 0), 0)
      : Number(live?.defaults.annual_retirement_income);
    const baseAnnual = inputNumber($('rt-income'));
    if (Number.isFinite(duplicatedAnnual) && Number.isFinite(baseAnnual)
        && !differs(baseAnnual, duplicatedAnnual, .005)) {
      $('rt-income').value = MONEY_INPUT.format(0);
    }
  }

  function applyCppOasEstimate(estimate) {
    // Older saved values and live defaults put the same CPP/OAS estimate in the
    // undated base field. Remove that duplicate before adding the dated streams.
    removeDuplicatedCppOasBaseIncome();
    const otherIncome = scheduleValues.income.filter(row => row.kind !== 'cpp_oas_estimate');
    scheduleValues.income = [
      ...otherIncome,
      {
        kind:'cpp_oas_estimate', tax_treatment:'cpp', name:'CPP estimate', annual_amount:estimate.cppMonthly * 12,
        start_date:estimate.cppStartDate, end_date:null,
      },
      {
        kind:'cpp_oas_estimate', tax_treatment:'oas', name:'OAS estimate', annual_amount:estimate.oasMonthly * 12,
        start_date:estimate.oasStartDate, end_date:null,
      },
    ];
    renderSchedule('income');
    scheduleForecast();
  }

  function clearBenefitOutputs() {
    for (const id of ['rt-cpp-adjustment', 'rt-cpp-monthly', 'rt-oas-adjustment', 'rt-oas-monthly', 'rt-benefit-annual']) {
      $(id).textContent = '—';
    }
  }

  function renderIncomeSource() {
    const basis = live.sources.retirement_income_basis;
    const dateOfBirth = $('rt-birth-date').value || null;
    const retirementStartDate = $('rt-start-date').value || null;
    const cppBasisRaw = $('rt-cpp-basis').value.trim();
    const oasBasisRaw = $('rt-oas-basis').value.trim();
    const cppBasis = inputNumber($('rt-cpp-basis'));
    const oasBasis = inputNumber($('rt-oas-basis'));
    renderAgeNote('rt-retirement-age-note', dateOfBirth, retirementStartDate, 'Retirement age');
    if (!dateOfBirth || !retirementStartDate || retirementStartDate < dateOfBirth) {
      if (!benefitOverrides.cppStart) $('rt-cpp-start').value = '';
      if (!benefitOverrides.oasStart) $('rt-oas-start').value = '';
      $('rt-cpp-start-age').textContent = '';
      $('rt-oas-start-age').textContent = '';
      $('rt-income-source').textContent = 'Add a date of birth to calculate benefit timing and adjustments.';
      clearBenefitOutputs();
      return null;
    }

    const cppMinimum = dateAtAge(dateOfBirth, basis.cpp_min_start_age);
    const cppMaximum = dateAtAge(dateOfBirth, basis.cpp_max_start_age);
    const oasMinimum = dateAtAge(dateOfBirth, basis.oas_standard_age);
    const oasMaximum = dateAtAge(dateOfBirth, basis.oas_max_start_age);
    if (!benefitOverrides.cppStart) {
      $('rt-cpp-start').value = clampBenefitStart(
        retirementStartDate, dateOfBirth, basis.cpp_min_start_age, basis.cpp_max_start_age,
      );
    }
    if (!benefitOverrides.oasStart) {
      $('rt-oas-start').value = clampBenefitStart(
        retirementStartDate, dateOfBirth, basis.oas_standard_age, basis.oas_max_start_age,
      );
    }
    const cppStartDate = $('rt-cpp-start').value;
    const oasStartDate = $('rt-oas-start').value;
    renderAgeNote('rt-cpp-start-age', dateOfBirth, cppStartDate, 'Payout age');
    renderAgeNote('rt-oas-start-age', dateOfBirth, oasStartDate, 'Payout age');
    if (!cppBasisRaw || !oasBasisRaw || !Number.isFinite(cppBasis) || cppBasis < 0 || !Number.isFinite(oasBasis) || oasBasis < 0) {
      $('rt-income-source').textContent = 'Enter non-negative monthly basis amounts for CPP and OAS.';
      clearBenefitOutputs();
      return null;
    }
    if (!isIsoDate(cppStartDate) || !isIsoDate(oasStartDate)) {
      $('rt-income-source').textContent = 'Enter benefit start dates as YYYY-MM-DD.';
      clearBenefitOutputs();
      return null;
    }
    if (cppStartDate < cppMinimum || cppStartDate > cppMaximum) {
      $('rt-income-source').textContent = 'CPP must start between the 60th and 70th birthdays.';
      clearBenefitOutputs();
      return null;
    }
    if (oasStartDate < oasMinimum || oasStartDate > oasMaximum) {
      $('rt-income-source').textContent = 'OAS must start between the 65th and 70th birthdays.';
      clearBenefitOutputs();
      return null;
    }

    const estimate = cppOasEstimate(
      dateOfBirth, cppStartDate, oasStartDate, cppBasis, oasBasis, basis,
    );
    $('rt-income-source').textContent = 'Adjust the monthly bases or start dates; dated income streams update automatically.';
    $('rt-cpp-adjustment').textContent = timingAdjustment(
      estimate.cppMonths, basis.cpp_early_reduction_per_month, basis.cpp_deferral_increase_per_month,
    );
    $('rt-cpp-monthly').textContent = perUnit(estimate.cppMonthly, '/mo');
    $('rt-oas-adjustment').textContent = timingAdjustment(
      estimate.oasMonths, 0, basis.oas_deferral_increase_per_month,
    );
    $('rt-oas-monthly').textContent = perUnit(estimate.oasMonthly, '/mo');
    $('rt-benefit-annual').textContent = perUnit(estimate.annual, '/yr');
    return estimate;
  }

  function syncCppOasForecast() {
    const estimate = renderIncomeSource();
    if (estimate) {
      applyCppOasEstimate(estimate);
      return;
    }
    if (!$('rt-birth-date').value) {
      const retained = scheduleValues.income.filter(row => row.kind !== 'cpp_oas_estimate');
      if (retained.length !== scheduleValues.income.length) {
        scheduleValues.income = retained;
        renderSchedule('income');
      }
    }
    scheduleForecast();
  }

  function renderContributionSource() {
    const defaults = live.defaults, source = live.sources;
    if (source.average_savings_rate == null) {
      $('rt-contribution-source').textContent =
        'No income history is available yet, so pre-retirement contributions default to $0.';
      return;
    }
    const months = source.savings_rate_window_months;
    $('rt-contribution-source').textContent =
      `Defaults to a ${percent(source.average_savings_rate)} average savings rate over the last `
      + `${months} month${months === 1 ? '' : 's'} × ${moneyText(source.annualized_income)} annualized income `
      + `= ${moneyText(defaults.annual_contribution)}/yr.`;
  }

  function renderSources() {
    const defaults = live.defaults, source = live.sources;
    const taxExempt = live.tax_exempt_portfolio;
    $('rt-source-portfolio').textContent = defaults.starting_portfolio == null ? '—' : money(defaults.starting_portfolio);
    $('rt-source-ytd').textContent = money(source.ytd_spending);
    $('rt-source-annualized').textContent = money(defaults.annual_spending);
    $('rt-portfolio-asof').textContent = source.portfolio_as_of
      ? `As of ${formatDate(source.portfolio_as_of)}`
      : (source.as_of ? `No portfolio value on or before ${formatDate(source.as_of)}` : 'No portfolio cache found');
    if (source.portfolio_generated_at) $('rt-portfolio-asof').title = `Generated ${formatDate(source.portfolio_generated_at, true)}`;
    $('rt-budget-asof').textContent = `Through ${formatDate(source.budget_as_of)}`;
    $('rt-annualization-note').textContent = `${source.elapsed_days} of ${source.days_in_year} calendar days`;
    $('rt-start-date').min = defaults.retirement_start_date;
    $('rt-birth-date').max = defaults.retirement_start_date;
    const historicalReturn = source.portfolio_historical_return;
    $('rt-growth-source').textContent =
      `Expected growth defaults to ${percent(defaults.nominal_return)}, a long-run planning assumption.`
      + (historicalReturn == null ? ''
        : ` For reference, your portfolio's since-inception money-weighted return is ${percent(historicalReturn)} `
          + (source.portfolio_historical_return_annualized ? 'a year.' : 'in total (under a year of history).'));
    $('rt-volatility-source').textContent = source.volatility_source.startsWith('portfolio')
      ? `Volatility defaults to ${percent(defaults.annual_volatility)} from Portfolio risk data.`
      : `Portfolio volatility is unavailable, so volatility defaults to ${percent(defaults.annual_volatility)}.`;
    $('rt-tax-exempt-total').textContent = taxExempt.total_value == null ? '—' : money(taxExempt.total_value);
    $('rt-tax-exempt-share').textContent = taxExempt.total_value == null
      ? 'No portfolio cache found'
      : `${percent(taxExempt.share_of_portfolio)} of portfolio · TFSA + non-registered cost base`;
    $('rt-tax-exempt-card').title = taxExempt.total_value == null ? ''
      : `TFSA ${moneyText(taxExempt.tfsa_value)} + non-registered cost base ${moneyText(taxExempt.non_registered_cost_base)}. Informational only; this does not change the forecast tax assumption.`;
    renderContributionSource();
    renderSourceStatus();
  }

  function runwayText(months, data) {
    if (months == null) {
      return data.plan_through_age == null
        ? `${Math.round(data.horizon_years)}+ years`
        : `Through age ${data.plan_through_age}`;
    }
    if (months === 0) return '0 months';
    const years = Math.floor(months / 12), remainder = months % 12;
    if (!years) return `${remainder} month${remainder === 1 ? '' : 's'}`;
    if (!remainder) return `${years} year${years === 1 ? '' : 's'}`;
    return `${years}y ${remainder}m`;
  }

  function renderScenario(scenario, data) {
    const prefix = 'rt-' + scenario.key;
    $(prefix + '-runway').textContent = runwayText(scenario.depletion_months, data);
    $(prefix + '-return').textContent = `${percent(scenario.nominal_return)} nominal · ${percent(scenario.real_return)} real`;
    $(prefix + '-note').textContent = scenario.depletion_months == null
      ? `${moneyText(scenario.retirement_start_balance)} at retirement · ${moneyText(scenario.ending_balance)} remains on ${formatDate(data.plan_end_date)}`
      : `${moneyText(scenario.retirement_start_balance)} at retirement · reaches zero around ${formatDate(scenario.depletion_date)}`;
  }

  function elapsedYears(start, end) {
    return (new Date(end + 'T00:00:00') - new Date(start + 'T00:00:00')) / (365.2425 * 86400000);
  }

  const retirementMarkerPlugin = {
    id:'retirementMarker',
    afterDatasetsDraw(chartInstance, args, options) {
      if (!Number.isFinite(options.xValue)) return;
      const {ctx, chartArea, scales} = chartInstance;
      const x = scales.x.getPixelForValue(options.xValue);
      if (x < chartArea.left || x > chartArea.right) return;
      ctx.save();
      ctx.strokeStyle = options.color;
      ctx.lineWidth = 2;
      ctx.lineCap = 'round';
      ctx.setLineDash([2, 5]);
      ctx.beginPath();
      ctx.moveTo(x, chartArea.top);
      ctx.lineTo(x, chartArea.bottom);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.font = `600 12px ${Chart.defaults.font.family}`;
      ctx.textBaseline = 'top';
      const padding = 5;
      const labelWidth = ctx.measureText(options.label).width + padding * 2;
      const labelX = Math.min(Math.max(x + 6, chartArea.left), chartArea.right - labelWidth);
      const labelY = chartArea.top + 6;
      ctx.fillStyle = NFChart.color('paper-2', .92);
      ctx.fillRect(labelX, labelY, labelWidth, 21);
      ctx.fillStyle = options.color;
      ctx.fillText(options.label, labelX + padding, labelY + 4);
      ctx.restore();
    },
  };

  function renderZoomLabel(horizonYears, fullHorizonYears) {
    $('rt-chart-zoom-label').textContent = horizonYears >= fullHorizonYears
      ? `Full · ${Math.round(fullHorizonYears)}y`
      : `First ${Math.round(horizonYears)}y`;
  }

  function nearestBalanceRow(rows, startDate, targetYears) {
    let best = rows[0];
    let bestDiff = Infinity;
    for (const row of rows) {
      const diff = Math.abs(elapsedYears(startDate, row.date) - targetYears);
      if (diff < bestDiff) { bestDiff = diff; best = row; }
    }
    return best;
  }

  function updateEndingBalance(data, targetYears) {
    const rows = data.probabilistic.balance_percentiles;
    if (!rows.length) return;
    const row = nearestBalanceRow(rows, data.start_date, targetYears);
    renderPercentiles('rt-ending', row, money);
    $('rt-ending-note').textContent =
      `As of ${formatDate(row.date)}${row.age == null ? '' : ' · age ' + row.age.toFixed(1)}`;
  }

  function renderChart(data) {
    if (chart) chart.destroy();
    const rows = data.probabilistic.balance_percentiles;
    const fullHorizonYears = rows.length ? elapsedYears(data.start_date, rows[rows.length - 1].date) : 0;
    const zoomSlider = $('rt-chart-zoom');
    zoomSlider.max = Math.max(2, Math.ceil(fullHorizonYears));
    const chartHorizonYears = chartZoomYears == null ? fullHorizonYears : Math.min(chartZoomYears, fullHorizonYears);
    zoomSlider.value = chartZoomYears == null ? zoomSlider.max : chartHorizonYears;
    renderZoomLabel(chartHorizonYears, fullHorizonYears);
    updateEndingBalance(data, chartHorizonYears);
    const retirementOffset = elapsedYears(data.start_date, data.retirement_start_date);
    const retirementAge = ageAtDate($('rt-birth-date').value, data.retirement_start_date);
    const retirementLabel = `Retirement · ${formatDate(data.retirement_start_date)}`
      + (retirementAge == null ? '' : ` (Age: ${Math.round(retirementAge)})`);
    const markerColor = NFChart.color('ink-2');
    const baseAge = rows.length ? rows[0].age : null;
    const definitions = [
      {key:'p10', label:'P10', color:NFChart.color('warn'), dash:[6, 4]},
      {key:'p50', label:'Median', color:NFChart.color('accent'), dash:[]},
      {key:'p90', label:'P90', color:NFChart.color('gain'), dash:[6, 4]},
    ];
    chart = new Chart($('rt-chart'), {
      type:'line',
      data:{datasets:definitions.map(definition => ({
        label:definition.label,
        data:rows.map(row => ({
          x:elapsedYears(data.start_date, row.date), y:row[definition.key], date:row.date, age:row.age,
        })),
        borderColor:definition.color,
        backgroundColor:definition.color,
        borderDash:definition.dash,
        borderWidth:definition.key === 'p50' ? 3 : 2,
        pointRadius:0, pointHitRadius:20, pointHoverRadius:5, tension:.18, parsing:false,
      }))},
      plugins:[retirementMarkerPlugin],
      options:{
        responsive:true, maintainAspectRatio:false,
        interaction:{mode:'nearest', axis:'x', intersect:false},
        plugins:{
          retirementMarker:{xValue:retirementOffset, label:retirementLabel, color:markerColor},
          tooltip:{callbacks:{
            title:items => {
              if (!items.length) return '';
              const raw = items[0].raw;
              return raw.age == null ? formatDate(raw.date) : `${formatDate(raw.date)} · age ${raw.age.toFixed(1)}`;
            },
            label:context => `${context.dataset.label}: ${money(context.parsed.y)}`,
          }},
        },
        scales:{
          x:{
            type:'linear', min:0, max:chartHorizonYears,
            title:{display:true, text: baseAge == null ? 'Years from forecast start' : 'Age'},
            grid:{display:false},
            ticks:{callback:value => baseAge == null ? Math.round(value) + 'y' : Math.round(baseAge + value)},
          },
          y:{beginAtZero:true, grid:{color:NFChart.color('grid')}, ticks:{callback:value => moneyText(value)}},
        },
      },
    });
    $('rt-chart').setAttribute(
      'aria-label',
      `Monte Carlo portfolio range: P10, median and P90 balance paths. A dotted line marks retirement on ${formatDate(data.retirement_start_date)}.`,
    );
    $('rt-chart').closest('.retirement-chart').classList.add('is-ready');
  }

  function renderPercentiles(prefix, values, formatter) {
    for (const key of ['p10', 'p50', 'p90']) {
      $(prefix + '-' + key).textContent = values == null ? '—' : formatter(values[key]);
    }
  }

  function renderForecast(data) {
    lastForecastData = data;
    const spending = data.summary.annual_spending_at_retirement;
    const income = data.summary.annual_income_at_retirement;
    $('rt-withdrawal-basis').textContent = spending != null && income != null
      ? `At retirement (${formatDate(data.retirement_start_date)}): ${moneyText(spending)}/yr spending minus ${moneyText(income)}/yr income, including CPP/OAS payable by that date. Benefits starting later reduce future draws from their start dates.`
      : `At retirement (${formatDate(data.retirement_start_date)}), using income active on that date. Restart NOFACE to see the spending and income breakdown.`;
    $('rt-net-gap').textContent = money(data.summary.net_spending_gap);
    $('rt-gross-draw').textContent = money(data.summary.gross_annual_draw);
    $('rt-withdrawal-rate').textContent = percent(data.summary.initial_withdrawal_rate);
    renderTaxResults(data);
    const results = data.probabilistic;
    $('rt-success-probability').textContent = percent(results.success_probability);
    $('rt-success-note').textContent = `${results.simulations.toLocaleString('en-CA')} paths · positive through ${formatDate(data.plan_end_date)}`;
    renderPercentiles('rt-depletion', results.depletion_age_percentiles, value => Number(value).toFixed(1));
    $('rt-depletion-note').textContent = results.depletion_age_percentiles == null
      ? (data.plan_through_age == null ? 'Add date of birth to calculate depletion ages.' : 'No paths depleted before the plan horizon.')
      : 'Calculated only among paths that depleted.';
    $('rt-chart-note').textContent =
      `Through ${formatDate(data.plan_end_date)} · retirement ${formatDate(data.retirement_start_date)} · today's CAD`;
    data.scenarios.forEach(scenario => renderScenario(scenario, data));
    renderChart(data);
  }

  function lastsText(row, data) {
    if (row.lasts_full_plan) {
      return data.plan_through_age == null ? 'Full plan' : `Past age ${data.plan_through_age}`;
    }
    return row.depletion_age == null ? formatDate(row.depletion_date) : `To age ${row.depletion_age.toFixed(1)}`;
  }

  function cell(text, className='num') {
    const td = document.createElement('td');
    td.className = className;
    td.textContent = text;
    return td;
  }

  // Colour slots stay fixed per source even when an unused source is left out.
  const MONEY_SOURCES = [
    {label:'Non-registered', value:row => row.withdrawals.non_registered},
    {label:'RRSP / RRIF', value:row => row.withdrawals.registered},
    {label:'TFSA', value:row => row.withdrawals.tfsa},
    {label:'CPP + OAS', value:row => row.cpp + row.oas},
    {label:'Other income', value:row => row.other_taxable_income + row.after_tax_income},
  ];
  const isPartYear = row => row.fraction < .999;
  const ageLabel = row => row.age + (isPartYear(row) ? '*' : '');

  // The years and order last drawn, so a bar or a Tax by year row can open
  // that year in the drill-down drawer without another forecast.
  let drillYears = [], drillOrder = '';

  // One year in the drill-down drawer: each source of money (they add up to
  // the bar), where it went (spending, tax, reinvested RRIF minimum), any
  // part the savings did not cover, and the balances left at year end.
  function openYearDrill(index) {
    const row = drillYears[index];
    if (!row || !window.HubDrill) return;
    const nonZero = item => Math.abs(item[1]) >= .5;
    const sources = [
      ['Non-registered', row.withdrawals.non_registered],
      ['RRSP / RRIF', row.withdrawals.registered],
      ['TFSA', row.withdrawals.tfsa],
      ['CPP', row.cpp],
      ['OAS', row.oas],
      ['Other taxable income', row.other_taxable_income],
      ['After-tax income', row.after_tax_income],
    ];
    const used = [
      ['Spending', row.spending],
      [`Tax (${percent(row.average_tax_rate)} average, ${percent(row.marginal_rate)} marginal)`, row.tax],
      ['Reinvested RRIF minimum', row.reinvested],
    ];
    const sourceTotal = sources.reduce((sum, item) => sum + item[1], 0);
    const usedTotal = used.reduce((sum, item) => sum + item[1], 0);
    const gap = usedTotal - sourceTotal;
    const sourceRows = sources.filter(nonZero);
    if (gap >= .5) sourceRows.push(['Not covered by savings', gap]);
    const balances = [
      ['RRSP / RRIF', row.balances.registered],
      ['Non-registered', row.balances.non_registered],
      ['TFSA', row.balances.tfsa],
    ];
    const balanceTotal = balances.reduce((sum, item) => sum + item[1], 0);
    const columns = [{label:'Item'}, {label:'Amount', num:true}];
    const asCells = item => [item[0], moneyText(item[1])];
    window.HubDrill.open({
      title: `Age ${row.age}`,
      summary: `From ${formatDate(row.date)}${isPartYear(row) ? ' · part year' : ''} · base return, ${drillOrder}`,
      sections: [
        {heading:'Where the money comes from', columns, rows:sourceRows.map(asCells),
          totals:[['Total', moneyText(sourceTotal + Math.max(gap, 0))]]},
        {heading:'Where it goes', columns, rows:used.filter(nonZero).map(asCells), totals:[['Total', moneyText(usedTotal)]]},
        {heading:'Balances at year end', columns, rows:balances.map(asCells),
          totals:[['Total', row.shortfall ? 'Runs out' : moneyText(balanceTotal)]]},
      ],
      note: gap >= .5 ? 'Savings run short this year, so part of the spending and tax is not covered.' : '',
    });
  }

  function renderSourcesChart(tax, orderLabel) {
    if (sourcesChart) sourcesChart.destroy();
    sourcesChart = null;
    const years = tax ? tax.years : [];
    drillYears = years; drillOrder = orderLabel;
    $('rt-sources').hidden = !years.length;
    if (!years.length) return;
    // One 16px row per year, plus room for the legend and the dollar axis.
    $('rt-sources-wrap').style.height = `${years.length * 16 + 80}px`;
    const datasets = MONEY_SOURCES
      .map((source, slot) => ({
        label:source.label, data:years.map(source.value),
        backgroundColor:NFChart.categorical(slot), borderRadius:0, barPercentage:.8, categoryPercentage:1,
      }))
      .filter(dataset => dataset.data.some(value => value >= .5));
    sourcesChart = new Chart($('rt-sources-chart'), {
      type:'bar',
      data:{labels:years.map(ageLabel), datasets},
      options:{
        indexAxis:'y', responsive:true, maintainAspectRatio:false, animation:false,
        interaction:{mode:'index', axis:'y', intersect:false},
        onClick:(_event, elements) => { if (elements.length) openYearDrill(elements[0].index); },
        onHover:(event, elements) => { if (event.native) event.native.target.style.cursor = elements.length ? 'pointer' : ''; },
        plugins:{
          legend:{position:'top', align:'start'},
          tooltip:{
            filter:item => item.raw >= .5,
            callbacks:{
              title:items => items.length
                ? `Age ${years[items[0].dataIndex].age} · from ${formatDate(years[items[0].dataIndex].date)}` : '',
              label:context => `${context.dataset.label}: ${money(context.raw)}`,
            },
          },
        },
        scales:{
          x:{stacked:true, beginAtZero:true, grid:{color:NFChart.color('grid')}, ticks:{maxTicksLimit:6, callback:value => moneyText(value)}},
          y:{stacked:true, grid:{display:false}, ticks:{autoSkip:false}},
        },
      },
    });
    $('rt-sources-chart').setAttribute(
      'aria-label', `Money used each year by source, for the order ${orderLabel}. The Tax by year table lists the same figures.`,
    );
  }

  function renderTaxResults(data) {
    const tax = data.tax;
    $('rt-order-panel').hidden = !tax;
    $('rt-first-tax-card').hidden = !tax;
    $('rt-gross-draw').previousElementSibling.textContent = tax ? 'First-year withdrawals' : 'Gross portfolio draw';
    if (!tax) {
      renderSourcesChart(null, '');
      return;
    }
    $('rt-first-tax').textContent = money(data.summary.first_year_tax);
    const chosen = tax.strategies.find(row => row.selected);
    $('rt-order-note').textContent = tax.withdrawal_order === 'auto'
      ? `Each order runs on the base return in ${tax.province_name}. The one that lasts longest is used above; ties go to the larger after-tax estate.`
      : `You chose "${(chosen?.short_label || "")}". Switch to "Pick the order that lasts longest" to let NOFACE choose.`;
    $('rt-order-rows').replaceChildren(...tax.strategies.map(row => {
      const tr = document.createElement('tr');
      if (row.selected) tr.classList.add('is-selected');
      const name = document.createElement('th');
      name.scope = 'row';
      name.textContent = row.short_label;
      if (row.selected) {
        const badge = document.createElement('span');
        badge.className = 'nf-badge rt-order-badge';
        badge.textContent = 'In use';
        name.append(' ', badge);
      } else if (row.best) {
        const badge = document.createElement('span');
        badge.className = 'nf-badge rt-order-badge';
        badge.textContent = 'Lasts longest';
        name.append(' ', badge);
      }
      tr.append(name, cell(lastsText(row, data)), cell(money(row.lifetime_tax)), cell(money(row.after_tax_estate)));
      return tr;
    }));
    $('rt-years-note').textContent = `· base return, ${(chosen?.short_label || "")}`;
    renderSourcesChart(tax, chosen?.short_label || '');
    const partYears = tax.years.filter(isPartYear);
    $('rt-years-partial').hidden = !partYears.length;
    $('rt-years-partial').textContent = partYears.length
      ? `* Part year: ${partYears.map(row => `${row.age} from ${formatDate(row.date)}`).join('; ')}.` : '';
    $('rt-years-rows').replaceChildren(...tax.years.map((row, index) => {
      const tr = document.createElement('tr');
      const age = document.createElement('th');
      age.scope = 'row';
      // The age opens the year in the drill-down drawer.
      const open = document.createElement('button');
      open.type = 'button';
      open.className = 'nf-drill';
      open.dataset.rtYear = String(index);
      open.textContent = ageLabel(row);
      open.setAttribute('aria-label', `Age ${row.age}: show where the money comes from`);
      age.append(open);
      const balance = row.balances.registered + row.balances.non_registered + row.balances.tfsa;
      const taxCell = cell(money(row.tax));
      const rates = document.createElement('span');
      rates.className = 'rt-years-rates';
      rates.textContent = `${percent(row.average_tax_rate)} / ${percent(row.marginal_rate)}`;
      taxCell.append(rates);
      const figures = [
        ['Spending', cell(money(row.spending))],
        ['CPP + OAS', cell(money(row.cpp + row.oas))],
        ['RRSP / RRIF', cell(money(row.withdrawals.registered))],
        ['Non-reg', cell(money(row.withdrawals.non_registered))],
        ['TFSA', cell(money(row.withdrawals.tfsa))],
        ['Tax, avg / marginal', taxCell],
        ['Balance', cell(row.shortfall ? 'Runs out' : money(balance))],
      ];
      // The narrow layout hides the header row and labels each figure instead.
      figures.forEach(([label, td]) => { td.dataset.label = label; });
      tr.append(age, ...figures.map(([, td]) => td));
      return tr;
    }));
  }

  async function forecast() {
    clearTimeout(debounceTimer);
    let inputs;
    try {
      inputs = readInputs();
    } catch (e) {
      $('rt-error').textContent = e.message;
      renderSourceStatus();
      return;
    }
    saveInputs(inputs);
    renderSourceStatus();
    renderTaxMode();
    const sequence = ++requestSequence;
    try {
      const response = await fetch('/api/retirement/forecast', {
        method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify(inputs),
      });
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Couldn\'t calculate the forecast. Check the inputs, then reload the page.');
      if (!data.probabilistic) {
        throw new Error('This forecast needs a fresh start: restart NOFACE, then reload this page.');
      }
      if (sequence !== requestSequence) return;
      $('rt-error').textContent = '';
      renderForecast(data);
      if (window.HubScenarios) window.HubScenarios.refresh(inputs);
    } catch (e) {
      if (sequence === requestSequence) $('rt-error').textContent = e.message;
    }
  }

  function scheduleForecast() {
    clearTimeout(debounceTimer);
    debounceTimer = setTimeout(forecast, 180);
  }

  function wire() {
    $('rt-years-rows').addEventListener('click', event => {
      const button = event.target.closest('[data-rt-year]');
      if (button) openYearDrill(Number(button.dataset.rtYear));
    });
    $('rt-form').addEventListener('submit', event => event.preventDefault());
    $('rt-form').querySelectorAll('input').forEach(input => input.addEventListener('input', scheduleForecast));
    $('rt-form').querySelectorAll('select').forEach(input => input.addEventListener('change', () => {
      renderTaxMode();
      scheduleForecast();
    }));
    $('rt-birth-date').addEventListener('input', renderTaxMode);
    for (const id of ['rt-birth-date', 'rt-start-date']) {
      $(id).addEventListener('input', syncCppOasForecast);
    }
    $('rt-form').querySelectorAll('input[data-money]').forEach(input => {
      input.addEventListener('blur', () => formatMoneyInput(input));
    });
    document.querySelectorAll('[data-benefit-field]').forEach(input => {
      const field = input.dataset.benefitField;
      if (field.endsWith('Start')) {
        input.addEventListener('change', () => {
          benefitOverrides[field] = true;
          syncCppOasForecast();
        });
        input.addEventListener('blur', () => {
          if (!input.value) benefitOverrides[field] = false;
          syncCppOasForecast();
        });
        return;
      }
      input.addEventListener('input', () => {
        benefitOverrides[field] = true;
        syncCppOasForecast();
      });
    });
    for (const id of ['rt-cpp-basis', 'rt-oas-basis']) {
      $(id).addEventListener('blur', () => formatMoneyInput($(id)));
    }
    document.querySelectorAll('[data-add-schedule]').forEach(button => {
      button.addEventListener('click', () => addSchedule(button.dataset.addSchedule));
    });
    $('rt-reset').addEventListener('click', () => {
      if (!live) return;
      try {
        localStorage.removeItem(STORAGE_KEY);
        localStorage.removeItem(LEGACY_STORAGE_KEY);
      } catch (e) { /* optional */ }
      setInputs(live.defaults);
      renderSourceStatus();
      syncCppOasForecast();
    });
    $('rt-open-portfolio').addEventListener('click', () => { location.hash = 'portfolio'; });
    $('rt-chart-zoom').addEventListener('input', event => {
      const slider = event.target;
      chartZoomYears = Number(slider.value) >= Number(slider.max) ? null : Number(slider.value);
      if (lastForecastData) renderChart(lastForecastData);
    });
  }

  async function init() {
    if (!wired) { wire(); wired = true; }
    try {
      // The sources follow the top bar's "as of" date when it is in the past.
      const asOf = window.HubAsOf && !window.HubAsOf.isToday() ? window.HubAsOf.get() : null;
      const response = await fetch('/api/retirement/defaults' + (asOf ? `?as_of=${encodeURIComponent(asOf)}` : ''));
      const data = await response.json();
      if (!response.ok) throw new Error(data.error || 'Couldn\'t load retirement data. Reload the page to try again.');
      if (data.defaults.annual_volatility == null) {
        throw new Error('This tab needs a fresh start: restart NOFACE, then reload this page.');
      }
      live = data;
      $('rt-error').textContent = '';
      renderTaxOptions();
      renderSources();
      const saved = loadSaved() || {};
      if (saved.retirement_start_date && saved.retirement_start_date < data.defaults.retirement_start_date) {
        delete saved.retirement_start_date;
      }
      setInputs({...data.defaults, ...saved});
      renderTaxMode();
      renderSourceStatus();
      syncCppOasForecast();
    } catch (e) {
      $('rt-error').textContent = e.message;
    }
  }

  return {init};
})();
