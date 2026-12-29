/* Top-level hub shell: switches between the Report (budget) / Budget
 * (budget-plan) / Portfolio / Retirement / Taxes (tax-year) / Journal views.
 * Each data view is loaded when it is shown so a Journal post or Portfolio
 * refresh is reflected when the user returns.
 */
(() => {
  const NAV = document.getElementById('hub-nav');
  const VIEWS = ['budget', 'budget-plan', 'portfolio', 'retirement', 'tax-year', 'journal'];
  const HEARTBEAT_INTERVAL_MS = 15000;
  let activeView = null;

  setInterval(() => {
    fetch('/api/heartbeat', {method: 'POST', keepalive: true}).catch(() => {});
  }, HEARTBEAT_INTERVAL_MS);

  function activate(view) {
    activeView = view;
    NAV.querySelectorAll('button').forEach(button => {
      const isActive = button.dataset.view === view;
      button.classList.toggle('active', isActive);
      if (isActive) button.setAttribute('aria-current', 'page');
      else button.removeAttribute('aria-current');
    });
    VIEWS.forEach(candidate => {
      const section = document.getElementById('view-' + candidate);
      if (section) section.classList.toggle('active', candidate === view);
    });
    localStorage.setItem('financeHub.tab', view);
    if (view === 'budget') window.HubBudget.init();
    else if (view === 'budget-plan') window.HubBudgetPlan.init();
    else if (view === 'portfolio') window.HubPortfolio.init();
    else if (view === 'retirement') window.HubRetirement.init();
    else if (view === 'tax-year') window.HubTaxYear.init();
  }

  // A new "as of" date redraws the open tab if it follows that date; the
  // others pick it up the next time they open (each init() reads it).
  const FOLLOWS_AS_OF = {
    'budget': () => window.HubBudget, 'portfolio': () => window.HubPortfolio,
    'retirement': () => window.HubRetirement, 'tax-year': () => window.HubTaxYear,
  };
  document.addEventListener('noface:asof', () => {
    const controller = FOLLOWS_AS_OF[activeView] && FOLLOWS_AS_OF[activeView]();
    if (controller) controller.init();
  });

  function canLeaveBudgetPlan(nextView) {
    if (activeView !== 'budget-plan' || nextView === 'budget-plan') return true;
    const controller = window.HubBudgetPlan;
    if (controller && typeof controller.isSaving === 'function' && controller.isSaving()) {
      return false;
    }
    if (!controller || !controller.hasUnsavedChanges()) return true;
    if (!confirm('Discard unsaved budget changes?')) return false;
    // Confirmation must discard the in-memory edits before navigation. This
    // also invalidates any late save response from an abandoned edit session.
    if (typeof controller.discardChanges === 'function') controller.discardChanges();
    return true;
  }

  function tryNavigate(view) {
    if (!canLeaveBudgetPlan(view)) return;
    if (location.hash.replace('#', '') === view) {
      activate(view);
    } else {
      location.hash = view;
    }
  }

  NAV.querySelectorAll('button').forEach(button => {
    button.addEventListener('click', () => tryNavigate(button.dataset.view));
  });

  window.addEventListener('hashchange', () => {
    const view = location.hash.replace('#', '');
    if (!VIEWS.includes(view)) return;
    if (activeView && view !== activeView && !canLeaveBudgetPlan(view)) {
      // Replace the hash without another hashchange event, preserving the
      // visible tab when the user cancels browser back/forward navigation.
      history.replaceState(null, '', '#' + activeView);
      return;
    }
    activate(view);
  });

  // ------------------------------------------------------------ updates --
  // The installed app checks GitHub Releases at start and once a day. A newer
  // version is announced here as soon as it is found, with its download
  // progress, and once downloaded it installs on restart or on close.
  // Dev runs report {enabled: false} and show none of this.
  const UPDATE_POLL_MS = 10 * 60 * 1000;
  const UPDATE_BUSY_POLL_MS = 2000;
  const LATER_KEY = 'noface.updateLater';
  const banner = document.getElementById('hub-update');
  const foot = document.getElementById('hub-foot');
  const checkButton = document.getElementById('hub-update-check');
  const restartButton = document.getElementById('hub-update-restart');
  const laterButton = document.getElementById('hub-update-later');
  const notesLink = document.getElementById('hub-update-notes');
  const updateTitle = document.getElementById('hub-update-title');
  const updateDetail = document.getElementById('hub-update-detail');
  const versionLabel = document.getElementById('hub-version');
  const stateLabel = document.getElementById('hub-update-state');
  let updatePoll = null;
  let restarting = false;
  let bannerKey = null;  // what "Later" hides: '<version>' or '<version>:downloading'

  function progressText(status) {
    const percent = Number(status.progress);
    return Number.isFinite(percent) && percent > 0 ? ` (${Math.round(percent)}%)` : '';
  }

  function checkedTime(iso) {
    if (!iso) return '';
    const when = new Date(iso);
    return Number.isNaN(when.getTime()) ? '' : when.toLocaleTimeString([], {hour: 'numeric', minute: '2-digit'});
  }

  function stateText(status) {
    const checked = checkedTime(status.checked_at);
    switch (status.state) {
      case 'checking': return 'Checking for updates…';
      case 'downloading': return status.available_version
        ? `Downloading NOFACE ${status.available_version}${progressText(status)}…`
        : 'Downloading an update…';
      case 'ready': return `NOFACE ${status.available_version} is ready to install`;
      case 'current': return checked ? `Up to date, checked at ${checked}` : 'Up to date';
      case 'error': return "Couldn't check for updates. Check your connection and try again.";
      default: return '';
    }
  }

  function renderUpdate(status) {
    // The Settings panel (settings.js) mirrors the same status.
    document.dispatchEvent(new CustomEvent('noface:update', {detail: {status, text: status ? stateText(status) : ''}}));
    if (!status || !status.enabled) return;
    // 'idle' means the first check hasn't started yet: look again soon.
    const busy = ['idle', 'checking', 'downloading'].includes(status.state);
    foot.hidden = false;
    versionLabel.textContent = status.current_version ? `NOFACE ${status.current_version}` : 'NOFACE';
    stateLabel.textContent = stateText(status);
    stateLabel.title = status.state === 'error' && status.error ? status.error : '';
    checkButton.hidden = status.state === 'ready';
    checkButton.disabled = busy || restarting;
    checkButton.setAttribute('aria-busy', busy ? 'true' : 'false');
    const offered = status.available_version
      && (status.state === 'ready' || status.state === 'downloading');
    if (offered && !restarting) {
      const ready = status.state === 'ready';
      updateTitle.textContent = ready
        ? `NOFACE ${status.available_version} is ready.`
        : `NOFACE ${status.available_version} is available.`;
      updateDetail.textContent = ready
        ? 'It installs when you close NOFACE, or restart now to update.'
        : `Downloading it now${progressText(status)}. Keep NOFACE open until it's ready.`;
      restartButton.hidden = !ready;
      if (status.release_url && /^https:\/\//.test(status.release_url)) {
        notesLink.href = status.release_url;
        notesLink.hidden = false;
      }
      bannerKey = ready ? status.available_version : `${status.available_version}:downloading`;
      banner.hidden = sessionStorage.getItem(LATER_KEY) === bannerKey;
    } else if (!restarting) {
      banner.hidden = true;
    }
    clearTimeout(updatePoll);
    updatePoll = setTimeout(loadUpdate, busy ? UPDATE_BUSY_POLL_MS : UPDATE_POLL_MS);
  }

  function loadUpdate() {
    if (restarting) return Promise.resolve();
    return fetch('/api/update').then(r => r.json()).then(renderUpdate).catch(() => {});
  }

  function checkForUpdates() {
    sessionStorage.removeItem(LATER_KEY);
    checkButton.disabled = true;
    checkButton.setAttribute('aria-busy', 'true');
    return fetch('/api/update/check', {method: 'POST'})
      .then(r => r.json()).then(renderUpdate)
      .catch(() => renderUpdate({enabled: true, state: 'error'}));
  }

  checkButton.addEventListener('click', checkForUpdates);
  window.HubUpdates = {check: checkForUpdates, load: loadUpdate};

  laterButton.addEventListener('click', () => {
    if (bannerKey) sessionStorage.setItem(LATER_KEY, bannerKey);
    banner.hidden = true;
  });

  restartButton.addEventListener('click', () => {
    const plan = window.HubBudgetPlan;
    if (plan && typeof plan.isSaving === 'function' && plan.isSaving()) return;
    if (plan && plan.hasUnsavedChanges && plan.hasUnsavedChanges()
        && !confirm('Discard unsaved budget changes and restart to update?')) return;
    restarting = true;
    restartButton.disabled = laterButton.disabled = checkButton.disabled = true;
    restartButton.setAttribute('aria-busy', 'true');
    fetch('/api/update/restart', {method: 'POST'})
      .then(r => r.json().then(body => ({ok: r.ok, body})))
      .then(({ok, body}) => {
        if (!ok) throw new Error(body.error || 'Couldn\'t restart. Close NOFACE and open it again to update.');
        updateTitle.textContent = 'Restarting to update…';
        updateDetail.textContent = 'NOFACE reopens in a new tab in a moment. You can close this one.';
        restartButton.hidden = laterButton.hidden = true;
      })
      .catch(error => {
        restarting = false;
        restartButton.disabled = laterButton.disabled = false;
        restartButton.setAttribute('aria-busy', 'false');
        updateDetail.textContent = error.message;
      });
  });

  loadUpdate();

  const requested = location.hash.replace('#', '') || localStorage.getItem('financeHub.tab') || 'budget';
  const initial = VIEWS.includes(requested) ? requested : 'budget';
  if (location.hash.replace('#', '') === initial) activate(initial);
  else location.hash = initial;
})();
