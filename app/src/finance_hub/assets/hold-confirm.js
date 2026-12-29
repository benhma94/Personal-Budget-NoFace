/* Hold to confirm, for actions that can't be undone (deleting a Journal row,
 * a rule or a scenario; writing lines to the workbook). It replaces the
 * browser's confirm() pop-up.
 *
 * Markup: <button class="nf-btn nf-hold" data-hold="delete">Delete</button>
 * data-hold is the verb used in "Press again to delete".
 *
 * Two ways to confirm, both deliberate:
 *  - press and hold for --dur-hold (800ms); the button fills while held and
 *    releasing early does nothing;
 *  - press once (mouse, Enter, Space or a screen reader's click): the label
 *    becomes "Press again to delete" and a polite live region says so; a
 *    second press within ARM_MS confirms. A second press sooner than
 *    DOUBLE_MS (a double-click) doesn't count. Escape, leaving the button or
 *    the timeout puts it back.
 * On confirm the button gets a bubbling 'hold-confirm' event; listen for that
 * instead of 'click'. Clicks on a hold button never reach other handlers.
 * Before a hold starts or the button arms, it gets a cancelable 'hold-check'
 * event: a form whose fields have problems calls preventDefault() to show
 * them instead, so nobody holds or presses twice for a write that can't go.
 */
window.HubHold = (() => {
  const ARM_MS = 4000;
  const DOUBLE_MS = 400;
  const SELECTOR = '[data-hold]';
  const now = () => Date.now();
  let live = null;
  let holding = null;      // {button, timer}
  let swallowClick = null; // the button whose next click follows a finished hold
  const armed = new Map(); // button -> {at, timer, text, label}

  function holdMs() {
    const value = parseFloat(getComputedStyle(document.documentElement).getPropertyValue('--dur-hold'));
    return Number.isFinite(value) && value > 0 ? value : 800;
  }

  function verb(button) {
    return (button.dataset.hold || 'confirm').trim().toLowerCase();
  }

  function announce(text) {
    if (!live) {
      live = document.createElement('div');
      live.className = 'visually-hidden';
      live.setAttribute('role', 'status');
      live.setAttribute('aria-live', 'polite');
      document.body.appendChild(live);
    }
    live.textContent = '';
    // A fresh text node makes screen readers repeat the same message.
    setTimeout(() => { live.textContent = text; }, 20);
  }

  function disarm(button) {
    const entry = armed.get(button);
    if (!entry) return;
    clearTimeout(entry.timer);
    armed.delete(button);
    if (live) live.textContent = '';
    button.removeAttribute('data-armed');
    button.textContent = entry.text;
    if (entry.label === null) button.removeAttribute('aria-label');
    else button.setAttribute('aria-label', entry.label);
  }

  function arm(button) {
    const again = `Press again to ${verb(button)}`;
    const label = button.getAttribute('aria-label');
    armed.set(button, {
      at: now(), text: button.textContent, label,
      timer: setTimeout(() => disarm(button), ARM_MS),
    });
    button.setAttribute('data-armed', '');
    button.textContent = again;
    button.setAttribute('aria-label', label ? `${again}: ${label}` : again);
    announce(`${again}. This can't be undone.`);
  }

  function allowed(button) {
    const event = new CustomEvent('hold-check', {bubbles: true, cancelable: true});
    return button.dispatchEvent(event) !== false && !event.defaultPrevented;
  }

  function confirm(button) {
    disarm(button);
    button.dispatchEvent(new CustomEvent('hold-confirm', {bubbles: true}));
  }

  function stopHold() {
    if (!holding) return;
    clearTimeout(holding.timer);
    holding.button.removeAttribute('data-holding');
    holding = null;
  }

  function target(event) {
    const button = event.target && event.target.closest ? event.target.closest(SELECTOR) : null;
    return button && !button.disabled && button.getAttribute('aria-disabled') !== 'true' ? button : null;
  }

  function onPointerDown(event) {
    if (event.button !== 0 || event.isPrimary === false) return;
    const button = target(event);
    if (!button) return;
    stopHold();
    if (!allowed(button)) return;
    button.setAttribute('data-holding', '');
    holding = {
      button,
      timer: setTimeout(() => {
        stopHold();
        swallowClick = button;
        setTimeout(() => { if (swallowClick === button) swallowClick = null; }, 1000);
        confirm(button);
      }, holdMs()),
    };
  }

  function onPointerEnd(event) {
    if (!holding) return;
    if (event.type === 'pointerout' && holding.button.contains(event.relatedTarget)) return;
    stopHold();
  }

  function onClick(event) {
    const button = target(event);
    if (!button) return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (swallowClick === button) { swallowClick = null; return; }
    const entry = armed.get(button);
    if (!entry) { if (allowed(button)) arm(button); return; }
    if (now() - entry.at < DOUBLE_MS) return;
    if (allowed(button)) confirm(button);
    else disarm(button);
  }

  function onKeyDown(event) {
    const button = target(event);
    if (!button) return;
    // Holding Enter repeats clicks; only the first keydown counts as a press.
    if ((event.key === 'Enter' || event.key === ' ') && event.repeat) event.preventDefault();
    if (event.key === 'Escape' && armed.has(button)) {
      event.preventDefault();
      event.stopPropagation();
      disarm(button);
    }
  }

  function onFocusOut(event) {
    const button = target(event);
    if (button && armed.has(button) && !button.contains(event.relatedTarget)) disarm(button);
  }

  document.addEventListener('pointerdown', onPointerDown, true);
  document.addEventListener('pointerup', onPointerEnd, true);
  document.addEventListener('pointercancel', onPointerEnd, true);
  document.addEventListener('pointerout', onPointerEnd, true);
  document.addEventListener('click', onClick, true);
  document.addEventListener('keydown', onKeyDown, true);
  document.addEventListener('focusout', onFocusOut, true);

  return {ARM_MS, DOUBLE_MS, holdMs};
})();
