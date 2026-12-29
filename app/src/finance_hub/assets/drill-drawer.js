/* Drill-down drawer shared by Taxes, Retirement and Portfolio: a figure on
 * those tabs opens the rows behind it here. It uses the same side sheet as
 * Report's transaction drawer (.nf-drawer), with read-only tables.
 *
 * HubDrill.open({title, summary, sections, note}) where each section is
 * {heading?, columns: [{label, num?}], rows: [[cell, ...]], totals?: [[cell, ...]]}.
 * Cells are plain text; a cell may be {text, tone} with tone 'gain' or 'loss'.
 * Every figure is worked out by the caller from data the tab already holds,
 * so opening the drawer never asks the server for anything.
 */
window.HubDrill = (() => {
  const $ = id => document.getElementById(id);
  let trigger = null;
  let wired = false;

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function cell(tag, value, column, scope) {
    const item = value && typeof value === 'object' ? value : {text: value};
    const classes = [column && column.num ? 'num' : '', item.tone ? `nf-${item.tone}` : ''].filter(Boolean).join(' ');
    return `<${tag}${scope ? ` scope="${scope}"` : ''}${classes ? ` class="${classes}"` : ''}>${esc(item.text)}</${tag}>`;
  }

  function sectionHtml(section) {
    const columns = section.columns || [];
    const head = `<thead><tr>${columns.map(column => `<th scope="col"${column.num ? ' class="num"' : ''}>${esc(column.label)}</th>`).join('')}</tr></thead>`;
    const row = (cells, totalRow) => `<tr${totalRow ? ' class="hub-drill-total"' : ''}>${cells.map((value, index) => (
      index === 0 ? cell('th', value, columns[0], 'row') : cell('td', value, columns[index])
    )).join('')}</tr>`;
    const rows = section.rows || [];
    const body = rows.length
      ? rows.map(cells => row(cells, false)).join('')
      : `<tr><td colspan="${columns.length || 1}" class="empty">${esc(section.empty || 'No rows')}</td></tr>`;
    const totals = (section.totals || []).map(cells => row(cells, true)).join('');
    return `<section class="hub-drill-section">${section.heading ? `<h3 class="hub-drill-heading">${esc(section.heading)}</h3>` : ''}
      <div class="nf-table-wrap"><table class="nf-table hub-drill-table">${head}<tbody>${body}</tbody>${totals ? `<tfoot>${totals}</tfoot>` : ''}</table></div>
    </section>`;
  }

  function isOpen() { return $('hub-drill').classList.contains('open'); }

  function open({title, summary = '', sections = [], note = ''}) {
    wire();
    $('hub-drill-title').textContent = title;
    $('hub-drill-summary').textContent = summary;
    $('hub-drill-body').innerHTML = sections.map(sectionHtml).join('');
    $('hub-drill-note').textContent = note;
    $('hub-drill-note').hidden = !note;
    if (!isOpen()) trigger = document.activeElement;
    // Unhide first so the slide-in transition has a starting frame.
    $('hub-drill').hidden = false;
    void $('hub-drill').offsetWidth;
    $('hub-drill-backdrop').classList.add('open');
    $('hub-drill').classList.add('open');
    document.body.style.overflow = 'hidden';
    $('hub-drill-close').focus();
  }

  function close() {
    $('hub-drill-backdrop').classList.remove('open');
    $('hub-drill').classList.remove('open');
    document.body.style.overflow = '';
    setTimeout(() => { if (!isOpen()) $('hub-drill').hidden = true; }, 250);
    // Hand focus back to the figure that opened the drawer, if still there.
    if (trigger && document.contains(trigger)) trigger.focus();
    trigger = null;
  }

  function wire() {
    if (wired) return;
    wired = true;
    $('hub-drill-close').addEventListener('click', close);
    $('hub-drill-backdrop').addEventListener('click', close);
    document.addEventListener('keydown', event => {
      if (event.key === 'Escape' && isOpen()) { event.preventDefault(); close(); }
    });
  }

  return {open, close, isOpen};
})();
