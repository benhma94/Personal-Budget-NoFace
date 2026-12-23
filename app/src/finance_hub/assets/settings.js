/* Settings drawer: where NOFACE loads its data from, and the app version.
 *
 * GET /api/settings describes the folder in use and whether it can be changed
 * here (only the installed app can; dev runs show it read-only). A new folder
 * is checked as it is typed, saved with POST /api/settings/data-folder and
 * used after POST /api/settings/restart, which reopens NOFACE in a new tab.
 * Update status comes from hub.js through the 'noface:update' event.
 */
(() => {
  const $ = id => document.getElementById(id);
  const drawer = $('hub-settings');
  const backdrop = $('hub-settings-backdrop');
  const openButton = $('hub-settings-open');
  const closeButton = $('hub-settings-close');
  const loading = $('hub-settings-loading');
  const errorBox = $('hub-settings-error');
  const current = $('hub-settings-current');
  const filesList = $('hub-settings-files');
  const locked = $('hub-settings-locked');
  const form = $('hub-settings-form');
  const folderInput = $('hub-settings-folder');
  const browseButton = $('hub-settings-browse');
  const checkLine = $('hub-settings-check');
  const examplesRow = $('hub-settings-examples-row');
  const examplesBox = $('hub-settings-examples');
  const saveButton = $('hub-settings-save');
  const versionLabel = $('hub-settings-version');
  const updateState = $('hub-settings-update-state');
  const updateCheck = $('hub-settings-update-check');
  const CHECK_DELAY_MS = 350;
  let settings = null;
  let lastCheck = null;
  let checkTimer = null;
  let checkSeq = 0;
  let busy = false;
  let returnFocus = null;

  function postJson(url, body) {
    return fetch(url, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body || {}),
    }).then(r => r.json().then(data => {
      if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
      return data;
    }));
  }

  // ------------------------------------------------------------- drawer --
  function isOpen() { return drawer.classList.contains('open'); }

  function open() {
    if (isOpen()) return;
    returnFocus = document.activeElement;
    drawer.hidden = false;
    void drawer.offsetWidth;  // start the slide from the closed position
    drawer.classList.add('open');
    backdrop.classList.add('open');
    openButton.setAttribute('aria-expanded', 'true');
    closeButton.focus();
    load();
  }

  function close() {
    if (!isOpen()) return;
    drawer.classList.remove('open');
    backdrop.classList.remove('open');
    openButton.setAttribute('aria-expanded', 'false');
    setTimeout(() => { if (!isOpen()) drawer.hidden = true; }, 250);
    if (returnFocus && typeof returnFocus.focus === 'function') returnFocus.focus();
  }

  openButton.addEventListener('click', open);
  closeButton.addEventListener('click', close);
  backdrop.addEventListener('click', close);
  document.addEventListener('keydown', event => {
    if (event.key === 'Escape' && isOpen()) close();
  });

  // --------------------------------------------------------------- load --
  function showState(state) {
    loading.hidden = state !== 'loading';
    errorBox.hidden = state !== 'error';
    current.hidden = filesList.hidden = state !== 'full';
  }

  function load() {
    showState('loading');
    return fetch('/api/settings')
      .then(r => r.json().then(data => {
        if (!r.ok) throw new Error(data.error || `Request failed (${r.status})`);
        return data;
      }))
      .then(render)
      .catch(error => {
        $('hub-settings-error-text').textContent = `${error.message}. Try again, or restart NOFACE.`;
        showState('error');
      });
  }

  function fileRow(file) {
    const li = document.createElement('li');
    const label = document.createElement('span');
    label.className = 'hub-settings-file-label';
    label.textContent = file.label;
    const state = document.createElement('span');
    state.className = 'hub-settings-file-state' + (file.exists ? '' : ' is-missing');
    state.textContent = file.exists ? 'Found' : 'Not found';
    const path = document.createElement('span');
    path.className = 'hub-settings-file-path';
    path.textContent = file.path;
    li.append(label, state, path);
    return li;
  }

  function render(data) {
    settings = data;
    const info = data.data || {};
    versionLabel.textContent = data.version ? `NOFACE ${data.version}` : 'Unknown';
    current.textContent = info.folder || '';
    filesList.replaceChildren(...(info.files || []).map(fileRow));
    showState('full');
    locked.hidden = !!info.editable;
    locked.textContent = info.editable ? '' : `${info.locked_reason || ''} It can be changed here in the installed app.`.trim();
    form.hidden = !info.editable;
    if (!info.editable) return;
    browseButton.hidden = !info.can_browse;
    if (info.restarting) {
      setBusy(true);
      showCheck('Restarting… NOFACE reopens in a new tab in a moment.', '');
      return;
    }
    if (!folderInput.value) folderInput.value = info.next_folder || info.folder || '';
    checkFolder();
  }

  // ---------------------------------------------------- folder checking --
  function showCheck(text, tone) {
    checkLine.textContent = text;
    checkLine.className = 'hub-settings-check' + (tone ? ` is-${tone}` : '');
  }

  function workbookName() {
    return (settings && settings.data && settings.data.workbook_name) || 'Personal Budget.xlsx';
  }

  function updateSave() {
    const result = lastCheck;
    const usable = !!result && !result.is_current
      && (result.has_workbook || examplesBox.checked);
    saveButton.disabled = busy || !usable;
  }

  function renderCheck(result) {
    lastCheck = result;
    examplesRow.hidden = true;
    folderInput.removeAttribute('aria-invalid');
    if (result.is_current) {
      showCheck('This is the folder NOFACE is using now.', '');
    } else if (result.has_workbook) {
      showCheck(`Found ${workbookName()}. NOFACE will load this folder after it restarts.`, 'ok');
    } else {
      showCheck(result.exists
        ? `${workbookName()} isn't in this folder.`
        : "This folder doesn't exist yet.", 'warn');
      examplesRow.hidden = false;
    }
    updateSave();
  }

  function checkFolder() {
    clearTimeout(checkTimer);
    const folder = folderInput.value.trim();
    lastCheck = null;
    updateSave();
    if (!folder) {
      examplesRow.hidden = true;
      showCheck('Enter the full path of the folder that holds your workbooks.', '');
      return;
    }
    const seq = ++checkSeq;
    postJson('/api/settings/data-folder/check', {folder})
      .then(result => { if (seq === checkSeq) renderCheck(result); })
      .catch(error => {
        if (seq !== checkSeq) return;
        examplesRow.hidden = true;
        folderInput.setAttribute('aria-invalid', 'true');
        showCheck(error.message, 'error');
      });
  }

  folderInput.addEventListener('input', () => {
    clearTimeout(checkTimer);
    checkTimer = setTimeout(checkFolder, CHECK_DELAY_MS);
  });
  examplesBox.addEventListener('change', updateSave);

  browseButton.addEventListener('click', () => {
    browseButton.disabled = true;
    browseButton.setAttribute('aria-busy', 'true');
    showCheck('Choose a folder in the window that opened. It may be behind this browser.', '');
    postJson('/api/settings/data-folder/browse')
      .then(result => {
        if (!result.folder) { checkFolder(); return; }
        folderInput.value = result.folder;
        renderCheck(result);
      })
      .catch(error => showCheck(error.message, 'error'))
      .finally(() => {
        browseButton.disabled = busy;
        browseButton.setAttribute('aria-busy', 'false');
      });
  });

  // ------------------------------------------------------ save + restart --
  function setBusy(value) {
    busy = value;
    folderInput.disabled = browseButton.disabled = examplesBox.disabled = value;
    updateSave();
  }

  form.addEventListener('submit', event => {
    event.preventDefault();
    if (saveButton.disabled) return;
    const plan = window.HubBudgetPlan;
    if (plan && typeof plan.isSaving === 'function' && plan.isSaving()) {
      showCheck('A budget save is still running. Try again in a moment.', 'warn');
      return;
    }
    if (plan && plan.hasUnsavedChanges && plan.hasUnsavedChanges()
        && !confirm('Discard unsaved budget changes and restart NOFACE?')) return;
    setBusy(true);
    saveButton.setAttribute('aria-busy', 'true');
    postJson('/api/settings/data-folder', {
      folder: folderInput.value.trim(),
      use_examples: !lastCheck.has_workbook && examplesBox.checked,
    })
      .then(() => postJson('/api/settings/restart'))
      .then(() => {
        showCheck('Saved. Restarting… NOFACE reopens in a new tab in a moment. You can close this one.', 'ok');
      })
      .catch(error => {
        setBusy(false);
        saveButton.setAttribute('aria-busy', 'false');
        showCheck(error.message, 'error');
      });
  });

  $('hub-settings-retry').addEventListener('click', load);

  // ------------------------------------------------------------ updates --
  document.addEventListener('noface:update', event => {
    const {status, text} = event.detail || {};
    if (!status || !status.enabled) {
      updateState.textContent = 'Only checked in the installed app';
      updateCheck.hidden = true;
      return;
    }
    const checking = status.state === 'checking' || status.state === 'downloading';
    updateState.textContent = text || 'Not checked yet';
    updateState.title = status.state === 'error' && status.error ? status.error : '';
    if (status.current_version && versionLabel.textContent === 'Unknown') {
      versionLabel.textContent = `NOFACE ${status.current_version}`;
    }
    updateCheck.hidden = status.state === 'ready';
    updateCheck.disabled = checking;
    updateCheck.setAttribute('aria-busy', checking ? 'true' : 'false');
  });

  updateCheck.addEventListener('click', () => {
    if (window.HubUpdates) window.HubUpdates.check();
  });
})();
