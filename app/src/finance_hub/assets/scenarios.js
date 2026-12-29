/* Budget scenarios table on the Retirement tab. Scenarios are saved from the
 * Budget tab; each is measured against the plan currently on this page.
 * Comparing re-runs the forecast several times per scenario, so it waits for
 * the form to settle and drops answers that a newer request has replaced. */
window.HubScenarios = (() => {
  const $ = id => document.getElementById(id);
  const SIGNED_MONEY = new Intl.NumberFormat('en-CA', {style: 'currency', currency: 'CAD', maximumFractionDigits: 0, signDisplay: 'exceptZero'});
  // A true zero shows as a dash, like every other figure.
  const signedMoney = value => !(Math.abs(Number(value)) >= 0.005) ? '—' : SIGNED_MONEY.format(value);
  let timer = null;
  let sequence = 0;
  let lastInputs = null;

  function escapeHtml(value) {
    return String(value).replace(/[&<>"']/g, character => ({
      '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'
    }[character]));
  }

  function monthYear(value) {
    if (!value) return 'Beyond 45 yrs';
    return new Date(value + 'T00:00:00').toLocaleDateString('en-CA', {year: 'numeric', month: 'short'});
  }

  function pct(value) {
    return value == null ? '—' : (value * 100).toFixed(1) + '%';
  }

  function signedSpan(text, value) {
    if (!value) return `<span class="rt-scenario-delta">${text}</span>`;
    return `<span class="rt-scenario-delta ${value > 0 ? 'nf-gain' : 'nf-loss'}">${text}</span>`;
  }

  function successDelta(delta) {
    if (Math.abs(delta) < 0.0005) return signedSpan('no change', 0);
    return signedSpan(`${delta > 0 ? '+' : '−'}${Math.abs(delta * 100).toFixed(1)} pts`, delta);
  }

  function readyDelta(months) {
    if (months == null) return '';
    if (months === 0) return signedSpan('no change', 0);
    const size = Math.abs(months);
    const span = size >= 12 ? `${Math.floor(size / 12)} yr${size % 12 ? ` ${size % 12} mo` : ''}` : `${size} mo`;
    return signedSpan(`${span} ${months < 0 ? 'sooner' : 'later'}`, -months);
  }

  function message(text) {
    $('rt-scenario-body').innerHTML = `<tr><td colspan="4" class="empty">${escapeHtml(text)}</td></tr>`;
  }

  function render(data) {
    const target = Math.round(data.target_success * 100);
    $('rt-scenarios-ready-head').textContent = `Ready at ${target}%`;
    const base = data.baseline;
    const baseRow = `<tr class="rt-scenario-base"><th scope="row">Current plan</th><td class="num">—</td><td class="num">${pct(base.success_probability)}</td><td class="num">${monthYear(base.ready_date)}</td></tr>`;
    if (!data.scenarios.length) {
      $('rt-scenario-body').innerHTML = baseRow +
        '<tr><td colspan="4" class="empty">No saved scenarios yet. Edit the Budget tab, then choose Save as scenario.</td></tr>';
      return;
    }
    const rows = data.scenarios.map(row => {
      const name = escapeHtml(row.name);
      const actions = `<button type="button" class="nf-btn nf-btn--text nf-btn--sm" data-open-scenario="${name}">Open in Budget</button>` +
        `<button type="button" class="nf-btn nf-btn--text nf-btn--sm nf-btn--danger nf-hold" data-delete-scenario="${name}" data-hold="delete" title="Hold to delete, or press twice" aria-label="Delete scenario ${name}">Delete</button>`;
      if (row.error) {
        return `<tr><th scope="row">${name}<span class="rt-scenario-actions">${actions}</span></th><td colspan="3" class="nf-warn">${escapeHtml(row.error)}</td></tr>`;
      }
      const savings = row.changes.annual_savings_change;
      const carry = row.carry_into_retirement ? '' : '<span class="nf-note rt-scenario-tag">pre-retirement only</span>';
      return `<tr><th scope="row">${name}${row.year ? ` <span class="nf-note">${row.year}</span>` : ''}${carry}<span class="rt-scenario-actions">${actions}</span></th>` +
        `<td class="num">${signedSpan(signedMoney(savings), savings)}</td>` +
        `<td class="num">${pct(row.result.success_probability)}${successDelta(row.delta.success_probability)}</td>` +
        `<td class="num">${monthYear(row.result.ready_date)}${readyDelta(row.delta.ready_months)}</td></tr>`;
    }).join('');
    $('rt-scenario-body').innerHTML = baseRow + rows;
  }

  async function compare() {
    clearTimeout(timer);
    if (!lastInputs) return;
    const current = ++sequence;
    $('rt-scenario-body').closest('.rt-scenarios').setAttribute('aria-busy', 'true');
    try {
      const response = await fetch('/api/scenarios/compare', {
        method: 'POST',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({inputs: lastInputs}),
      });
      const data = await response.json().catch(() => ({}));
      if (current !== sequence) return;
      if (!response.ok) throw new Error(data.error || 'Couldn\'t compare scenarios. Reload the page to try again.');
      render(data);
    } catch (error) {
      if (current === sequence) message(error.message);
    } finally {
      if (current === sequence) $('rt-scenario-body').closest('.rt-scenarios').removeAttribute('aria-busy');
    }
  }

  // Called by the Retirement view after each successful forecast.
  function refresh(inputs) {
    lastInputs = inputs;
    clearTimeout(timer);
    timer = setTimeout(compare, 900);
  }

  async function remove(name) {
    try {
      const response = await fetch('/api/scenarios/' + encodeURIComponent(name), {method: 'DELETE'});
      const data = await response.json().catch(() => ({}));
      if (!response.ok) throw new Error(data.error || 'Couldn\'t delete the scenario. Try again.');
      compare();
    } catch (error) {
      message(error.message);
    }
  }

  // Delete is hold-to-confirm (hold-confirm.js): it fires 'hold-confirm', not 'click'.
  document.addEventListener('hold-confirm', event => {
    const del = event.target.closest('[data-delete-scenario]');
    if (del) remove(del.dataset.deleteScenario);
  });

  document.addEventListener('click', event => {
    const open = event.target.closest('[data-open-scenario]');
    if (open) {
      sessionStorage.setItem('financeHub.openScenario', open.dataset.openScenario);
      location.hash = 'budget-plan';
    }
  });

  return {refresh};
})();
