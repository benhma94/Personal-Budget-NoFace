/* Ctrl+K command bar: jump to any tab or Journal step, open one account's
 * transactions, or search transactions, from the keyboard. It opens from
 * anywhere, text fields included (Ctrl+K types nothing there). Navigation
 * goes through the top bar's own buttons, so the Budget tab's unsaved-changes
 * guard still applies. Journal results go through window.HubJournal
 * (journal.js). Everything is local: the list is built from the page.
 */
(() => {
  const dialog = document.getElementById('hub-cmd');
  const input = document.getElementById('hub-cmd-input');
  const list = document.getElementById('hub-cmd-list');
  const NAV = document.getElementById('hub-nav');
  const MAX_RESULTS = 8;
  if (!dialog || !input || !list || !NAV) return;

  let results = [];
  let active = 0;
  let returnFocus = null;

  const esc = v => String(v ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#039;'}[c]));

  // Wait for the hash route to settle, then report whether the view is showing
  // (false when the Budget tab's "Discard unsaved changes?" was cancelled).
  function settle() { return new Promise(resolve => setTimeout(resolve, 0)); }
  async function showView(view) {
    const button = NAV.querySelector(`button[data-view="${view}"]`);
    if (!button) return false;
    button.click();
    await settle();
    const section = document.getElementById('view-' + view);
    return !!section && section.classList.contains('active');
  }
  async function inJournal(run) {
    if (!window.HubJournal) return;
    if (await showView('journal')) await run(window.HubJournal);
  }

  function commands(query) {
    const items = [];
    NAV.querySelectorAll('button[data-view]').forEach(button => {
      const label = button.textContent.trim();
      items.push({label: `Go to ${label}`, kind: 'Tab', run: () => showView(button.dataset.view)});
    });
    const journal = window.HubJournal;
    if (journal) {
      journal.tabs().forEach(({tab, label}) => items.push({
        label: `Journal: ${label}`, kind: 'Journal step', run: () => inJournal(j => j.openTab(tab)),
      }));
    }
    const settings = document.getElementById('hub-settings-open');
    if (settings) items.push({label: 'Open Settings', kind: 'Settings', run: () => settings.click()});
    const asOf = document.getElementById('hub-asof');
    if (asOf) items.push({label: 'Change the as of date', kind: 'Date', run: () => asOf.focus()});
    if (journal) {
      journal.accounts().forEach(account => items.push({
        label: `Transactions in ${account}`, kind: 'Account', match: account,
        run: () => inJournal(j => j.findTransactions({account})),
      }));
    }
    const text = query.trim();
    const shown = rank(items, text);
    if (text && journal) {
      shown.push({
        label: `Find transactions: ${text}`, kind: 'Search',
        run: () => inJournal(j => j.findTransactions({q: text})),
      });
    }
    return shown;
  }

  // Every word of the query must appear in the label; labels whose words
  // start with the query come first, then shorter labels.
  function rank(items, text) {
    const words = text.toLowerCase().split(/\s+/).filter(Boolean);
    if (!words.length) return items.filter(item => item.kind !== 'Account').slice(0, MAX_RESULTS);
    const scored = [];
    items.forEach(item => {
      const hay = (item.match || item.label).toLowerCase();
      const full = item.label.toLowerCase();
      if (!words.every(word => hay.includes(word) || full.includes(word))) return;
      const starts = words.every(word => new RegExp(`(^|\\W)${word.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')}`).test(hay));
      scored.push({item, score: (starts ? 0 : 1000) + hay.length});
    });
    scored.sort((a, b) => a.score - b.score);
    return scored.slice(0, MAX_RESULTS).map(entry => entry.item);
  }

  function paint() {
    results = commands(input.value);
    if (active >= results.length) active = Math.max(0, results.length - 1);
    list.innerHTML = results.length
      ? results.map((item, i) => `<li class="hub-cmd-item${i === active ? ' active' : ''}" id="hub-cmd-item-${i}" role="option" aria-selected="${i === active}" data-i="${i}"><span class="hub-cmd-label">${esc(item.label)}</span><span class="hub-cmd-kind">${esc(item.kind)}</span></li>`).join('')
      : '<li class="hub-cmd-empty" role="presentation">Nothing matches. Try a tab name or an account.</li>';
    if (results.length) input.setAttribute('aria-activedescendant', `hub-cmd-item-${active}`);
    else input.removeAttribute('aria-activedescendant');
    const current = list.querySelector('.hub-cmd-item.active');
    if (current) current.scrollIntoView({block: 'nearest'});
  }

  function open() {
    if (dialog.open) { input.select(); return; }
    returnFocus = document.activeElement;
    input.value = '';
    active = 0;
    paint();
    dialog.showModal();
    input.focus();
  }

  function close() {
    if (dialog.open) dialog.close();
  }

  async function runActive() {
    const item = results[active];
    if (!item) return;
    returnFocus = null;  // the command decides where focus goes
    close();
    await item.run();
  }

  document.addEventListener('keydown', event => {
    if (event.key.toLowerCase() !== 'k' || !(event.ctrlKey || event.metaKey) || event.altKey || event.shiftKey) return;
    event.preventDefault();
    if (dialog.open) close(); else open();
  });

  input.addEventListener('input', () => { active = 0; paint(); });
  input.addEventListener('keydown', event => {
    if (event.key === 'ArrowDown' || event.key === 'ArrowUp') {
      event.preventDefault();
      if (!results.length) return;
      active = (active + (event.key === 'ArrowDown' ? 1 : -1) + results.length) % results.length;
      paint();
    } else if (event.key === 'Enter') {
      event.preventDefault();
      runActive();
    }
  });
  list.addEventListener('mousemove', event => {
    const row = event.target.closest('.hub-cmd-item');
    if (row && +row.dataset.i !== active) { active = +row.dataset.i; paint(); }
  });
  list.addEventListener('click', event => {
    const row = event.target.closest('.hub-cmd-item');
    if (!row) return;
    active = +row.dataset.i;
    runActive();
  });
  // A click on the dimmed page around the box closes it.
  dialog.addEventListener('click', event => { if (event.target === dialog) close(); });
  dialog.addEventListener('close', () => {
    if (returnFocus && typeof returnFocus.focus === 'function' && document.contains(returnFocus)) returnFocus.focus();
    returnFocus = null;
  });

  window.HubCommandBar = {open, close, commands};
})();
