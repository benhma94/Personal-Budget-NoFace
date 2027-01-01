/* Journal view controller. Imports, review, transfers, month close, posting,
 * and learned rules all stay in this local single-page workflow. The Budget
 * tab is live, so switching to it after a post shows the new numbers directly
 * (finance_hub/server.py invalidates the budget payload cache on post).
 */
(()=>{
const $=(sel,root=document)=>root.querySelector(sel);
const $$=(sel,root=document)=>Array.from(root.querySelectorAll(sel));
const CAD=new Intl.NumberFormat('en-CA',{style:'currency',currency:'CAD'});
// Figures show a true zero as a dash; prose keeps $0.
const isZero=v=>!(Math.abs(Number(v))>=0.005);
const moneyText=v=>CAD.format(v||0);
const money=v=>isZero(v)?'—':moneyText(v);
const moneyOrDash=v=>v==null?'—':moneyText(v);
function esc(v){return String(v??'').replace(/[&<>"']/g,c=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[c]))}

// Sign shown beside a gain colour, so meaning never rests on colour alone.
const signedMoney=v=>isZero(v)?'—':(v>0?'+':'')+moneyText(v);
const signClass=v=>v<0?'nf-loss':v>0?'nf-gain':'';
// Chevron drawn apart from any text (design.md § Arrows); CSS turns it.
const CHEVRON='<svg viewBox="0 0 16 16" aria-hidden="true"><path d="M10 3 5 8l5 5" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>';
function emptyState(title,body){
  return `<div class="nf-state nf-state--empty empty"><div class="nf-state-title">${title}</div>${body?`<p>${body}</p>`:''}</div>`;
}

function currentMonth(){
  const now=new Date();
  return `${now.getFullYear()}-${String(now.getMonth()+1).padStart(2,'0')}`;
}
function moneyInput(v){return v==null?'':Number(v).toFixed(2)}

// Plain-language labels for the strptime codes journal_entry/csv_import.py
// tries when guessing a date format (_DATE_FORMAT_CANDIDATES, same order).
// Each example renders a day of 31 so day and month are never confusable
// with each other, letting a user pattern-match against their own file
// without ever reading a %-code.
const DATE_FORMAT_PRESETS=[
  {fmt:'%Y-%m-%d', label:'Year-Month-Day', example:'2026-12-31'},
  {fmt:'%m/%d/%Y', label:'Month/Day/Year', example:'12/31/2026'},
  {fmt:'%d/%m/%Y', label:'Day/Month/Year', example:'31/12/2026'},
  {fmt:'%m/%d/%y', label:'Month/Day/Year (2-digit year)', example:'12/31/26'},
  {fmt:'%d/%m/%y', label:'Day/Month/Year (2-digit year)', example:'31/12/26'},
  {fmt:'%m-%d-%Y', label:'Month-Day-Year', example:'12-31-2026'},
  {fmt:'%d-%m-%Y', label:'Day-Month-Year', example:'31-12-2026'},
  {fmt:'%b %d, %Y', label:'Month Day, Year', example:'Dec 31, 2026'},
  {fmt:'%d %b %Y', label:'Day Month Year', example:'31 Dec 2026'},
];
const DATE_FORMAT_CUSTOM='__custom__';
// motion.js loads first; the stand-in keeps this file working without it.
const motion=globalThis.NFMotion||{swap(el,html){el.innerHTML=html;return false},burst:()=>0};
function toast(msg,ok){const el=$('#toast');el.textContent=msg;el.className='toast '+(ok?'ok':'error');el.hidden=false;clearTimeout(toast._t);toast._t=setTimeout(()=>el.hidden=true,ok?3500:6000)}

async function api(method,path,body){
  const opts={method,headers:{}};
  if(body!==undefined){opts.headers['Content-Type']='application/json';opts.body=JSON.stringify(body)}
  const res=await fetch(path,opts);
  let data=null;
  try{data=await res.json()}catch(e){/* empty body */}
  if(!res.ok){throw new Error((data&&data.error)||`${method} ${path} failed (${res.status})`)}
  return data;
}

// render() rebuilds a whole tab with innerHTML, destroying the .table-wrap
// scroller (journal.css: overflow:auto; max-height:560px) and whatever input
// had focus. Capture both before a swap, put them back after, so an edit
// inside a long list doesn't throw the user back to the top.
let lastRenderedTab=null;

function captureViewPosition(){
  const view=$('#view');
  if(!view)return null;
  const pos={tab:lastRenderedTab, scrolls:$$('#view .table-wrap').map(w=>w.scrollTop), focus:null};
  const el=document.activeElement;
  if(el&&el!==document.body&&view.contains(el)){
    const cls=(el.className||'').split(/\s+/).filter(Boolean)[0]||'';
    const tr=el.closest('tr');
    const f={id:el.id||'', cls, fp:tr?(tr.dataset.fp||''):''};
    if(cls)f.index=$$('#view .'+cls).indexOf(el);
    try{f.start=el.selectionStart;f.end=el.selectionEnd}catch(e){/* input type has no caret */}
    pos.focus=f;
  }
  return pos;
}

function restoreViewPosition(pos){
  if(!pos||pos.tab!==State.tab)return; // switching tabs should start at the top
  const view=$('#view'); if(!view)return;
  const f=pos.focus;
  if(f){
    let el=null;
    if(f.id){const byId=document.getElementById(f.id); if(byId&&view.contains(byId))el=byId}
    if(!el&&f.fp&&f.cls){
      const tr=$$('#view tr[data-fp]').find(r=>r.dataset.fp===f.fp);
      if(tr)el=$('.'+f.cls,tr);
    }
    if(!el&&f.cls&&f.index>=0)el=$$('#view .'+f.cls)[f.index]||null;
    if(el){
      el.focus({preventScroll:true});
      if(f.start!=null){try{el.setSelectionRange(f.start,f.end)}catch(e){/* no caret */}}
    }
  }
  $$('#view .table-wrap').forEach((w,i)=>{if(pos.scrolls[i]!=null)w.scrollTop=pos.scrolls[i]});
}

const State={
  tab:'import', accounts:[], kinds:{}, transactions:[], rules:[], suggestedTransfers:[], transfersLoaded:false,
  reviewSort:{col:'txn_date',dir:1}, reviewSelection:new Set(), reviewFilter:{status:'open',account:'',q:''}, reviewBar:0.85,
  // Keyboard review: the row J/K move to, and each row's ranked picks for
  // 1 to 9 (fetched when the row becomes active; cleared on every reload,
  // since each confirmation retrains the categorizer).
  reviewCursor:null, picks:new Map(),
  // Multi-select: the row a Shift-click range starts from, and whether the
  // last change added a row, so only an add drops a new card on the stack.
  selAnchor:null, selAdded:false,
  pendingMapping:null, importLog:[], postingDate:new Date().toISOString().slice(0,10), preview:null,
  closeMonth:currentMonth(), closeData:null, closeInputs:null, closeDirty:false,
  batches:[], expandedBatch:null, batchLines:null, editingRow:null,
  manualLines:[blankManualLine()],
};

function blankManualLine(){
  return {posting_date:new Date().toISOString().slice(0,10), debit:'', credit:'', amount:'', note:''};
}

async function loadAccounts(){
  const data=await api('GET','/api/accounts');
  State.accounts=data.accounts; State.kinds=data.kinds;
}
async function loadTransactions(){
  State.transactions=await api('GET','/api/transactions');
  State.picks.clear();
  const live=new Set(State.transactions.map(t=>t.fingerprint));
  [...State.reviewSelection].forEach(fp=>{if(!live.has(fp))State.reviewSelection.delete(fp)});
}
async function loadRules(){
  State.rules=await api('GET','/api/rules');
}
async function loadBatches(){
  State.batches=await api('GET','/api/batches');
}

// Account pickers are text boxes that combobox.js ties to one shared
// <datalist> (appended to every view by render()), so the suggestion list
// narrows as the user types. A typed name isn't guaranteed to be an account;
// callers check isAccount().
function accountInput(attrs,value){
  return `<input type="text" ${attrs} data-combo="jn-account-list" autocomplete="off" placeholder="Type to search accounts" value="${esc(value)}">`;
}
function accountDatalist(){
  return `<datalist id="jn-account-list">${State.accounts.map(a=>`<option value="${esc(a)}">`).join('')}</datalist>`;
}
const isAccount=name=>State.accounts.includes(name);
// Live field checks (field-check.js): looked up when a view is drawn, so
// this file still loads on its own.
const FC=()=>window.HubFieldCheck;
const checked=(inputHtml,id)=>FC().check(inputHtml,id);
// The count of fields showing a message, beside a form's save button.
function showToFix(id,watched){
  const el=$(`#${id}`); if(!el)return;
  const count=watched.filter(w=>w.state.touched&&w.check(false)).length;
  el.textContent=count?FC().toFix(count):'';
}
function watchField(input,rule,state={}){
  const w=FC().watch(input,rule,state);
  w.state=state;
  return w;
}

// ---------------------------------------------------------------- Import --
function renderImport(){
  return `
  <div class="nf-grid">
    <section class="nf-panel nf-span-6">
      <div class="nf-panel-head"><h2 class="nf-panel-title">Import a CSV</h2></div>
      <div class="dropzone" id="dropzone"><button type="button" class="nf-btn nf-btn--sm">Choose a file</button><span>or drop a bank CSV here</span></div>
      <input type="file" id="file-input" accept=".csv,text/csv" hidden>
      <div id="mapping-area"></div>
    </section>
    <section class="nf-panel nf-span-6">
      <div class="nf-panel-head"><h2 class="nf-panel-title">Portfolio transactions</h2></div>
      <div class="dropzone" id="pi-dropzone"><button type="button" class="nf-btn nf-btn--sm">Choose a file</button><span>or drop a Wealthsimple activities export here</span></div>
      <input type="file" id="pi-file-input" accept=".csv,text/csv" hidden>
      <div class="hint nf-note">Saved for the Portfolio tab — not added to the journal. Press Refresh on the Portfolio tab afterwards.</div>
      <div id="pi-area"></div>
    </section>
  </div>
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">This session</h2></div>
    <div class="import-log" id="import-log">${State.importLog.length?'':emptyState('Nothing imported yet.','Drop a bank CSV above and its rows land on the Review tab.')}
      ${State.importLog.map((item,i)=>`<div class="item">
        <div>${esc(item.summary)}</div>
        <div class="row il-actions">${item.fingerprints.length?`<button type="button" class="il-undo nf-btn nf-btn--sm" data-i="${i}">Undo (delete ${item.fingerprints.length} new row${item.fingerprints.length===1?'':'s'})</button>`:''}${item.portfolio?'':`<button type="button" class="il-edit nf-btn nf-btn--sm" data-i="${i}">Edit layout</button>`}</div>
      </div>`).join('')}
    </div>
  </section>`;
}

function wireDropzone(dz,input,onFile){
  // The button inside is the keyboard path; a click anywhere on the area opens the picker too.
  dz.addEventListener('click',()=>input.click());
  ['dragenter','dragover'].forEach(ev=>dz.addEventListener(ev,e=>{e.preventDefault();dz.classList.add('drag')}));
  ['dragleave','drop'].forEach(ev=>dz.addEventListener(ev,e=>{e.preventDefault();dz.classList.remove('drag')}));
  dz.addEventListener('drop',e=>{const f=e.dataTransfer.files[0];if(f)onFile(f)});
  input.addEventListener('change',()=>{const f=input.files[0];if(f)onFile(f);input.value=''});
}

function wireImport(){
  wireDropzone($('#dropzone'),$('#file-input'),handleFile);
  wireDropzone($('#pi-dropzone'),$('#pi-file-input'),handlePortfolioFile);
  $$('.il-undo').forEach(btn=>btn.addEventListener('click',()=>undoImport(+btn.dataset.i)));
  $$('.il-edit').forEach(btn=>btn.addEventListener('click',()=>editLayout(+btn.dataset.i)));
}

async function handleFile(file){
  const text=await file.text();
  try{
    const sniff=await api('POST','/api/import/sniff',{text,filename:file.name});
    if(sniff.known_source){
      const src=sniff.known_source;
      let note='';
      // The bank changed its columns but a saved layout still fits: register
      // this header set against it so the next import matches exactly.
      if(sniff.matched_from){
        await api('POST','/api/import/mapping',{
          header_signature:sniff.header_signature, label:src.label, default_account:src.default_account,
          mapping:src.mapping, date_format:src.date_format, headers:sniff.headers, filename:file.name,
        });
        note=`Recognised as ${src.label} → ${src.default_account} (columns changed). `;
      }
      const ok=await commitImport(text,{header_signature:sniff.header_signature},{filename:file.name,sniff,note});
      // A saved-but-broken mapping (e.g. an unparseable date_format) would
      // otherwise fail forever with no way back to the form. Reopen it.
      if(!ok)showMappingForm(file.name,text,sniff,sniff.known_source);
    } else {
      showMappingForm(file.name,text,sniff);
    }
  }catch(e){toast(e.message,false)}
}

function showMappingForm(filename,text,sniff,existing){
  const headers=sniff.headers;
  const opt=(h,selected)=>`<option value="${esc(h)}" ${h===selected?'selected':''}>${esc(h)}</option>`;
  const mapping=existing?existing.mapping:null;
  const isSplit=!!(mapping&&mapping.out_col);
  const dateCol=mapping?mapping.date_col:(sniff.guessed_date_col||'');
  const dateFormat=existing?existing.date_format:(sniff.guessed_date_format||'%Y-%m-%d');
  const guessedHint=!existing&&sniff.guessed_date_format?'<div class="hint nf-note">Auto-detected from the file — please verify.</div>':'';
  const presetFormat=DATE_FORMAT_PRESETS.some(p=>p.fmt===dateFormat);
  $('#mapping-area').innerHTML=`
    <div class="jn-subform">
      <h3 class="jn-subhead">${existing?'Edit layout':'New format detected'} — ${esc(filename)}</h3>
      <div class="hint nf-note">Headers: ${headers.map(esc).join(', ')}</div>
      <div class="mapping-grid">
        <div class="field nf-field"><label for="m-account">This file is for</label><input type="text" id="m-account" class="nf-input" data-combo="m-account-list" autocomplete="off" placeholder="Type to search accounts" value="${esc(existing?existing.default_account:'')}">
          <datalist id="m-account-list">${State.accounts.map(a=>`<option value="${esc(a)}">`).join('')}</datalist></div>
        <div class="field nf-field"><label for="m-date">Date column</label><select id="m-date" class="nf-input">${headers.map(h=>opt(h,dateCol)).join('')}</select></div>
        <div class="field nf-field"><label for="m-dateformat-preset">Date format</label>
          <select id="m-dateformat-preset" class="nf-input">${
            DATE_FORMAT_PRESETS.map(p=>`<option value="${esc(p.fmt)}" ${p.fmt===dateFormat?'selected':''}>${esc(p.label)} — e.g. ${esc(p.example)}</option>`).join('')
          }<option value="${DATE_FORMAT_CUSTOM}" ${presetFormat?'':'selected'}>Custom format…</option></select>
          <input type="text" id="m-dateformat" class="nf-input" aria-label="Custom date format" value="${esc(dateFormat)}" ${presetFormat?'hidden':''}>${guessedHint}
          <div id="m-dateformat-preview" class="date-preview" aria-live="polite"></div></div>
        <div class="field nf-field"><label for="m-desc">Description column</label><select id="m-desc" class="nf-input">${headers.map(h=>opt(h,mapping?mapping.desc_col:'')).join('')}</select></div>
        <div class="field nf-field"><label for="m-style">Amount style</label>
          <select id="m-style" class="nf-input"><option value="single" ${!isSplit?'selected':''}>Single amount column</option><option value="split" ${isSplit?'selected':''}>Separate out/in columns</option></select></div>
        <div class="field nf-field" id="m-amount-field"><label for="m-amount">Amount column</label><select id="m-amount" class="nf-input">${headers.map(h=>opt(h,mapping&&!isSplit?mapping.amount_col:'')).join('')}</select></div>
        <div class="field nf-field" id="m-sign-field"><label for="m-sign">Sign convention</label>
          <select id="m-sign" class="nf-input"><option value="1" ${!mapping||mapping.sign!==-1?'selected':''}>Negative = money out</option><option value="-1" ${mapping&&mapping.sign===-1?'selected':''}>Positive = money out</option></select></div>
        <div class="field nf-field" id="m-out-field" hidden><label for="m-out">Money-out column</label><select id="m-out" class="nf-input">${headers.map(h=>opt(h,mapping&&isSplit?mapping.out_col:'')).join('')}</select></div>
        <div class="field nf-field" id="m-in-field" hidden><label for="m-in">Money-in column</label><select id="m-in" class="nf-input">${headers.map(h=>opt(h,mapping&&isSplit?mapping.in_col:'')).join('')}</select></div>
        <div class="field nf-field"><label for="m-label">Label</label><input type="text" id="m-label" class="nf-input" value="${esc(existing?existing.label:filename)}"></div>
      </div>
      <div class="row"><button type="button" class="nf-btn nf-btn--primary" id="m-save">Save layout & import</button>
        <button type="button" class="nf-btn" id="m-cancel">Cancel</button></div>
    </div>`;
  $('#m-style').addEventListener('change',e=>{
    const split=e.target.value==='split';
    $('#m-amount-field').hidden=split;
    $('#m-sign-field').hidden=split;
    $('#m-out-field').hidden=!split;
    $('#m-in-field').hidden=!split;
  });
  if(isSplit)$('#m-style').dispatchEvent(new Event('change'));

  // Live preview of how the typed date format parses real sample values from
  // this file — the field takes a Python strptime code, which is otherwise
  // impossible to verify without waiting for import to fail.
  let previewToken=0, previewTimer=null;
  async function updateDatePreview(){
    const dateCol=$('#m-date').value, dateFormat=$('#m-dateformat').value;
    const el=$('#m-dateformat-preview');
    if(!dateCol||!dateFormat){el.innerHTML='';return}
    const token=++previewToken;
    try{
      const res=await api('POST','/api/import/preview-dates',{text,date_col:dateCol,date_format:dateFormat});
      if(token!==previewToken)return;
      if(!res.samples.length){el.innerHTML='<div class="hint nf-note">No sample values found in this column.</div>';return}
      el.innerHTML=res.samples.map(s=>
        `<div class="date-preview-row ${s.parsed?'ok':'bad'}">${esc(s.raw)} → ${s.parsed?esc(s.parsed):'no match'}</div>`
      ).join('');
    }catch(e){if(token===previewToken)el.innerHTML='<div class="hint nf-note">Couldn\'t preview dates</div>'}
  }
  const scheduleDatePreview=()=>{clearTimeout(previewTimer);previewTimer=setTimeout(updateDatePreview,300)};
  $('#m-date').addEventListener('change',scheduleDatePreview);
  $('#m-dateformat').addEventListener('input',scheduleDatePreview);
  $('#m-dateformat-preset').addEventListener('change',e=>{
    const custom=e.target.value===DATE_FORMAT_CUSTOM;
    $('#m-dateformat').hidden=!custom;
    if(!custom){$('#m-dateformat').value=e.target.value;scheduleDatePreview()}
  });
  updateDatePreview();

  $('#m-cancel').addEventListener('click',()=>{$('#mapping-area').innerHTML=''});
  $('#m-save').addEventListener('click',async()=>{
    const split=$('#m-style').value==='split';
    const newMapping=split
      ? {date_col:$('#m-date').value, desc_col:$('#m-desc').value, out_col:$('#m-out').value, in_col:$('#m-in').value}
      : {date_col:$('#m-date').value, desc_col:$('#m-desc').value, amount_col:$('#m-amount').value, sign:+$('#m-sign').value};
    const account=$('#m-account').value, dateFormat=$('#m-dateformat').value, label=$('#m-label').value;
    if(!account){toast('Choose which account this file belongs to',false);return}
    if(!State.accounts.includes(account)){toast('Pick an account from the list',false);return}
    try{
      await api('POST','/api/import/mapping',{
        header_signature:sniff.header_signature, label, default_account:account, mapping:newMapping, date_format:dateFormat,
        headers:sniff.headers, filename,
      });
      $('#mapping-area').innerHTML='';
      const ok=await commitImport(text,{header_signature:sniff.header_signature},{filename,sniff});
      // The mapping saved fine but the import failed (e.g. a date_format that
      // does not parse this file). Reopen the form pre-filled with what was
      // just saved so the user can correct it without re-dropping the file.
      if(!ok)showMappingForm(filename,text,sniff,{label, default_account:account, mapping:newMapping, date_format:dateFormat});
    }catch(e){toast(e.message,false)}
  });
}

// Returns true on success, false on failure (errors are toasted here, not
// thrown, so callers can react to a failure without double-toasting).
async function commitImport(text,ref,meta){
  try{
    const result=await api('POST','/api/import/commit',{text,...ref});
    // Deduped: two identical rows in one file share a fingerprint, and both
    // are flagged duplicate:false ("duplicate" means "already in the DB").
    const fingerprints=[...new Set(result.rows.filter(r=>!r.duplicate).map(r=>r.fingerprint))];
    State.importLog.unshift({
      summary:`${result.read} rows read · ${result.new} new · ${result.duplicate} already imported`,
      fingerprints, filename:meta.filename, text, sniff:meta.sniff,
    });
    await loadTransactions();
    toast(`${meta.note||''}Imported ${result.new} new ${result.new===1?'transaction':'transactions'}`,true);
    render();
    refreshStepCounts();
    return true;
  }catch(e){toast(e.message,false);return false}
}

async function undoImport(i){
  const item=State.importLog[i];
  if(!item||!item.fingerprints.length)return;
  try{
    const result=await api('POST','/api/import/undo',{fingerprints:item.fingerprints});
    item.fingerprints=[];
    item.summary+=` — undone (${result.deleted} removed${result.kept?`, ${result.kept} already reviewed`:''})`;
    await loadTransactions();
    toast(`Removed ${result.deleted} row(s)`,true);
    render();
    refreshStepCounts();
  }catch(e){toast(e.message,false)}
}

// Re-sniffs from the server rather than trusting the log entry's cached
// sniff: the server is the single source of truth for the mapping currently
// saved against this header signature, so editing an older log entry can no
// longer reopen (and re-save) a mapping that has since been corrected.
async function editLayout(i){
  const item=State.importLog[i];
  if(!item)return;
  try{
    const sniff=await api('POST','/api/import/sniff',{text:item.text});
    showMappingForm(item.filename,item.text,sniff,sniff.known_source);
  }catch(e){toast(e.message,false)}
}

// Portfolio exports skip the journal entirely: the server saves the file
// where the portfolio pipeline auto-detects it (finance_hub/portfolio_api.py).
async function handlePortfolioFile(file){
  const text=await file.text();
  let s;
  try{s=await api('POST','/api/portfolio/import/preview',{text})}
  catch(e){toast(e.message,false);return}
  const types=Object.entries(s.by_type).map(([t,n])=>`${esc(t)} ${n}`).join(' · ')||'none';
  $('#pi-area').innerHTML=`
    <div class="jn-subform">
      <h3 class="jn-subhead">Wealthsimple activities export — ${esc(file.name)}</h3>
      <div>${s.rows} activities${s.rows?` from ${esc(s.first_date)} to ${esc(s.last_date)}`:''}${s.new_rows!=null?` — <b>${s.new_rows} new</b> since earlier imports`:''}</div>
      <div class="hint nf-note">${types}</div>
      ${s.skipped?`<div class="hint nf-note">${s.skipped} row${s.skipped===1?'':'s'} skipped:</div>
        <ul class="hint nf-note">${s.warnings.map(w=>`<li>${esc(w)}</li>`).join('')}${s.skipped>s.warnings.length?'<li>…</li>':''}</ul>`:''}
      <div class="row"><button type="button" class="nf-btn nf-btn--primary" id="pi-save">Save to Portfolio</button>
        <button type="button" class="nf-btn" id="pi-cancel">Cancel</button></div>
    </div>`;
  $('#pi-cancel').addEventListener('click',()=>{$('#pi-area').innerHTML=''});
  $('#pi-save').addEventListener('click',async()=>{
    try{
      const result=await api('POST','/api/portfolio/import',{text});
      State.importLog.unshift({
        summary:`Portfolio: saved ${result.saved_as}, ${result.new_rows ?? result.rows} new of ${result.rows} activities. Press Refresh on the Portfolio tab.`,
        fingerprints:[], filename:file.name, portfolio:true,
      });
      toast(`Saved ${result.saved_as}`,true);
      render();
    }catch(e){toast(e.message,false)}
  });
}

// ---------------------------------------------------------------- Review --
function reviewRows(){
  const f=State.reviewFilter;
  return State.transactions.filter(t=>{
    if(f.status==='open'&&!['new','categorized'].includes(t.status))return false;
    if(f.status==='confident'&&!isConfidentGuess(t))return false;
    if(!['open','confident'].includes(f.status)&&f.status&&t.status!==f.status)return false;
    if(f.account&&t.account!==f.account)return false;
    if(f.q&&!(`${t.description} ${t.note||''}`.toLowerCase().includes(f.q.toLowerCase())))return false;
    return true;
  }).sort((a,b)=>{
    const {col,dir}=State.reviewSort;
    // Status sorts by guess confidence; confirmed and unguessed rows sink.
    const key=t=>col==='confidence'?(isGuess(t)?t.confidence:-1):t[col];
    const av=key(a),bv=key(b);
    if(av===bv)return 0; return (av>bv?1:-1)*dir;
  });
}

// Filters/bulk-actions panel and the scrollable table are rendered and wired
// separately: an edit inside the table (sort, select, categorize, ignore)
// only needs to repaint the table via repaintReviewTable(), so the search
// box and other filter inputs are never destroyed and recreated mid-use.
// A guess is a category the categorizer pre-filled on a row still awaiting
// review; its confidence (0-1) decides whether the queue offers it for bulk accept.
function isGuess(t){return t.status==='new'&&!!t.category}
function isConfidentGuess(t){return isGuess(t)&&(t.confidence||0)>=State.reviewBar}
const pct=v=>`${Math.round((v||0)*100)}%`;
function confidenceLevel(v){return v>=0.85?'high':v>=0.7?'medium':'low'}

// "To review" when the Review table last drew, so clearing the queue by hand
// earns the success burst and simply opening an empty queue does not.
let lastToReview=null;
const toReviewCount=()=>State.transactions.filter(t=>t.status==='new').length;

function renderReview(){
  lastToReview=toReviewCount();
  return `<section class="nf-stats" id="rv-stats" aria-label="Review summary">${reviewStatsHtml()}</section>
  <section class="nf-panel">
    ${renderReviewFilters()}
    <div class="table-wrap nf-table-wrap" id="rv-table-wrap">${reviewTableHtml()}</div>
    ${renderSelectionBar()}
  </section>`;
}

// Counts across every loaded transaction (not just the filtered rows), so
// the summary doesn't jump while the user narrows the table.
function reviewStatsHtml(){
  const fresh=State.transactions.filter(t=>t.status==='new');
  const guessed=fresh.filter(t=>t.category).length;
  const confident=fresh.filter(isConfidentGuess).length;
  const pairs=Math.floor(State.transactions.filter(t=>t.status==='transfer').length/2);
  const stat=(label,value,note)=>`<div class="nf-stat"><div class="nf-stat-label">${label}</div><div class="nf-stat-value">${value}</div>${note?`<div class="nf-stat-note">${note}</div>`:''}</div>`;
  return stat('To review',fresh.length,'')
    +stat('Confident guesses',confident,`${pct(State.reviewBar)} or higher, ready to accept`)
    +stat('Matched transfers',pairs,'Confirmed pairs')
    +stat('No guess yet',fresh.length-guessed,'Categorize one and similar rows learn from it');
}

function renderReviewFilters(){
  return `
    <div class="nf-panel-head">
      <h2 class="nf-panel-title">Imported lines</h2>
      <div class="rv-filters">
        <select id="rv-status" class="nf-input" aria-label="Status">
          <option value="open" ${State.reviewFilter.status==='open'?'selected':''}>New + suggested</option>
          <option value="confident" ${State.reviewFilter.status==='confident'?'selected':''}>Confident guesses</option>
          <option value="categorized" ${State.reviewFilter.status==='categorized'?'selected':''}>Confirmed</option>
          <option value="ignored" ${State.reviewFilter.status==='ignored'?'selected':''}>Ignored</option>
          <option value="posted" ${State.reviewFilter.status==='posted'?'selected':''}>Posted</option>
          <option value="" ${State.reviewFilter.status===''?'selected':''}>All</option>
        </select>
        <input type="text" id="rv-account" class="nf-input" aria-label="Account" data-combo="jn-account-list" autocomplete="off" placeholder="All accounts" value="${esc(State.reviewFilter.account)}">
        <input type="search" id="rv-search" class="nf-input" aria-label="Search" placeholder="Search description or note" value="${esc(State.reviewFilter.q)}">
      </div>
    </div>
    <div class="rv-queue" id="rv-queue">${reviewQueueHtml()}</div>
    <p class="rv-keys" id="rv-keys" aria-label="Keyboard shortcuts"><span><kbd>J</kbd> and <kbd>K</kbd> move</span><span><kbd>Enter</kbd> accept the guess</span><span><kbd>1</kbd> to <kbd>9</kbd> pick</span><span><kbd>X</kbd> select</span><span><kbd>Shift</kbd>+<kbd>J</kbd> or <kbd>K</kbd> select while moving</span><span><kbd>C</kbd> category for the selection</span><span><kbd>Esc</kbd> clear the selection, then stop</span><span><kbd>Ctrl</kbd>+<kbd>K</kbd> go to anything</span></p>`;
}

// ------------------------------------------------------ Selection toolbar --
// Selected rows stack into a toolbar that rises from the foot of the table
// while anything is selected, and goes away when the selection empties. Its
// inputs are drawn once per render; only the summary (the stack, the count
// and the total) is repainted as the selection changes, so a half-typed
// category survives ticking another row.
function renderSelectionBar(){
  return `<div class="rv-selbar" id="rv-selbar" role="region" aria-label="Selected rows" hidden>
    <div class="rv-selbar-summary" id="rv-selbar-summary" aria-live="polite" aria-atomic="true"></div>
    <div class="rv-selbar-actions">
      ${accountInput('id="rv-bulk-category" class="nf-input rv-selbar-category" aria-label="Category for selected rows"','')}
      <input type="text" id="rv-bulk-note" class="nf-input jn-note-input" aria-label="Note for selected rows" placeholder="Note">
      <button type="button" class="nf-btn nf-btn--primary" id="rv-apply">Apply</button>
      <button type="button" class="nf-btn" id="rv-ignore">Ignore</button>
      <button type="button" class="nf-btn" id="rv-unignore" hidden>Unignore</button>
      <button type="button" class="nf-btn nf-btn--text" id="rv-clear">Clear</button>
    </div>
  </div>`;
}

function selectedRows(){
  const byFp=new Map(State.transactions.map(t=>[t.fingerprint,t]));
  return [...State.reviewSelection].map(fp=>byFp.get(fp)).filter(Boolean);
}

// The stack: one card per selected row, up to three, the latest on top.
function selectionSummaryHtml(){
  const rows=selectedRows();
  const n=rows.length;
  if(!n)return '';
  const total=rows.reduce((sum,t)=>sum+(Number(t.amount)||0),0);
  const shown=new Set(reviewRows().map(t=>t.fingerprint));
  const hidden=rows.filter(t=>!shown.has(t.fingerprint)).length;
  const top=rows[n-1];
  const depth=Math.min(3,n);
  const cards=[];
  for(let i=depth-1;i>=0;i--){
    const front=i===0;
    cards.push(`<span class="rv-stack-card${front?' rv-stack-card--top':''}${front&&State.selAdded?' rv-stack-card--new':''}" data-depth="${i}">${front?esc(top.description):''}</span>`);
  }
  return `<span class="rv-stack" aria-hidden="true">${cards.join('')}</span>
    <span class="rv-selbar-count"><span class="rv-selbar-n">${n} selected</span><span class="rv-selbar-total ${signClass(total)}">${signedMoney(total)}</span>${hidden?`<span class="rv-selbar-hidden nf-note">${hidden} not in this view</span>`:''}</span>`;
}

function updateSelectionBar(){
  const bar=$('#rv-selbar');
  if(!bar)return;
  const rows=selectedRows();
  const summary=$('#rv-selbar-summary');
  if(summary)summary.innerHTML=selectionSummaryHtml();
  bar.hidden=!rows.length;
  const unignore=$('#rv-unignore');
  if(unignore)unignore.hidden=!rows.some(t=>t.status==='ignored');
  State.selAdded=false;
  syncSelectAll();
}

// The heading box reads checked when every row in view is selected and
// mixed when some are.
function syncSelectAll(){
  const box=$('#rv-select-all');
  if(!box)return;
  const rows=reviewRows();
  const on=rows.filter(t=>State.reviewSelection.has(t.fingerprint)).length;
  box.checked=!!rows.length&&on===rows.length;
  box.indeterminate=on>0&&on<rows.length;
}

function setSelected(fp,on){
  if(on){
    // Re-adding moves the row to the top of the stack.
    State.reviewSelection.delete(fp);
    State.reviewSelection.add(fp);
    State.selAdded=true;
  } else State.reviewSelection.delete(fp);
}

// Mark the rows already on screen without redrawing the table, so the
// checkbox that was just clicked keeps its focus.
function markSelectedRows(){
  $$('#view tr[data-fp]').forEach(tr=>{
    const on=State.reviewSelection.has(tr.dataset.fp);
    tr.classList.toggle('rv-selected',on);
    const cb=$('.rv-row-select',tr);
    if(cb)cb.checked=on;
  });
}

function clearSelection(){
  State.reviewSelection.clear();
  State.selAnchor=null;
  repaintReviewTable();
}

// A bulk button shows that it is working and can't be pressed twice.
async function runBulk(btn,busyLabel,work){
  if(!btn||btn.disabled)return;
  const label=btn.textContent;
  btn.disabled=true; btn.setAttribute('aria-busy','true'); btn.textContent=busyLabel;
  try{await work()}
  catch(e){toast(e.message,false)}
  finally{btn.disabled=false; btn.removeAttribute('aria-busy'); btn.textContent=label}
}

function wireSelectionBar(){
  const applyBtn=$('#rv-apply');
  if(applyBtn)applyBtn.addEventListener('click',()=>runBulk(applyBtn,'Applying…',async()=>{
    const category=$('#rv-bulk-category').value, note=$('#rv-bulk-note').value;
    if(!category){toast('Choose a category first',false);return}
    if(!isAccount(category)){toast('Pick a category from the list',false);return}
    if(!State.reviewSelection.size){toast('Select at least one row',false);return}
    const n=State.reviewSelection.size;
    await categorizeRows(Array.from(State.reviewSelection),category,note);
    clearSelection();
    $('#rv-bulk-note').value='';
    toast(`Categorized ${n} ${n===1?'row':'rows'} as ${category}`,true);
  }));
  const setStatus=(btn,busy,status,done)=>btn&&btn.addEventListener('click',()=>runBulk(btn,busy,async()=>{
    if(!State.reviewSelection.size){toast('Select at least one row',false);return}
    const n=State.reviewSelection.size;
    await api('POST','/api/transactions/status',{fingerprints:Array.from(State.reviewSelection),status});
    State.reviewSelection.clear(); State.selAnchor=null;
    await loadTransactions(); await loadRules(); repaintReviewTable();
    toast(`${done} ${n} ${n===1?'row':'rows'}`,true);
  }));
  setStatus($('#rv-ignore'),'Ignoring…','ignored','Ignored');
  setStatus($('#rv-unignore'),'Restoring…','new','Restored');
  const clearBtn=$('#rv-clear');
  if(clearBtn)clearBtn.addEventListener('click',clearSelection);
}

// The review queue: every guess at or above the bar, among the rows the
// filters show, accepted in one step. Each row keeps its own category.
function queueRows(){return reviewRows().filter(isConfidentGuess)}
function reviewQueueHtml(){
  const n=queueRows().length;
  const seg=[[0.85,'85%+'],[0.7,'70%+']].map(([v,l])=>`<button type="button" data-bar="${v}" aria-pressed="${State.reviewBar===v}">${l}</button>`).join('');
  return `<div class="rv-queue-text"><span class="nf-label">Review queue</span>
      <span class="nf-note">${n?`${n} ${n===1?'guess is':'guesses are'} at ${pct(State.reviewBar)} confidence or higher. Each keeps its own category.`:`No guesses at ${pct(State.reviewBar)} or higher in this view.`}</span></div>
    <div class="nf-seg" role="group" aria-label="Confidence bar">${seg}</div>
    <button type="button" class="nf-btn nf-btn--primary" id="rv-accept" ${n?'':'disabled'}>${n?`Accept ${n}`:'Accept'}</button>`;
}

const STATUS_LABELS={new:'New',categorized:'Categorized',ignored:'Ignored',posted:'Posted',transfer:'Transfer'};
const STATUS_BADGES={categorized:' nf-badge--gain'};

function reviewTableHtml(){
  const rows=reviewRows();
  const cols=[['txn_date','Date'],['account','Account'],['description','Description'],['amount','Amount'],['category','Category'],['note','Note']];
  const sortAttr=c=>State.reviewSort.col===c?(State.reviewSort.dir>0?'ascending':'descending'):'none';
  return `
    <table class="nf-table">
      <thead><tr><th class="jn-check-col"><input type="checkbox" id="rv-select-all" aria-label="Select all rows"></th>
        ${cols.map(([c,l])=>`<th data-col="${c}" aria-sort="${sortAttr(c)}"${c==='amount'?' class="num"':''}><button type="button" class="jn-sort">${l}</button></th>`).join('')}
        <th data-col="confidence" aria-sort="${sortAttr('confidence')}"><button type="button" class="jn-sort">Status</button></th></tr></thead>
      <tbody>${rows.length?rows.map(t=>rowHtml(t)+(t.fingerprint===State.reviewCursor?picksRowHtml(t):'')).join(''):'<tr><td colspan="8" class="empty">No transactions match this filter</td></tr>'}</tbody>
    </table>`;
}

function rowHtml(t){
  const suggested=isGuess(t);
  const badge=suggested?`<span class="nf-badge nf-badge--warn">Guess</span><span class="rv-conf">${pct(t.confidence)} ${confidenceLevel(t.confidence||0)}</span>`:`<span class="nf-badge${STATUS_BADGES[t.status]||''}">${esc(STATUS_LABELS[t.status]||t.status)}</span>`;
  const checked=State.reviewSelection.has(t.fingerprint)?'checked':'';
  const active=t.fingerprint===State.reviewCursor;
  const cls=[active?'rv-active':'',checked?'rv-selected':''].filter(Boolean).join(' ');
  return `<tr data-fp="${esc(t.fingerprint)}"${cls?` class="${cls}"`:''}${active?' tabindex="-1" aria-current="true"':''}>
    <td><input type="checkbox" class="rv-row-select" aria-label="Select ${esc(t.description)}" ${checked}></td>
    <td>${esc(t.txn_date)}</td>
    <td>${esc(t.account)}</td>
    <td class="wrap rv-desc">${esc(t.description)}</td>
    <td class="num ${t.amount>0?'nf-gain':''}">${signedMoney(t.amount)}</td>
    <td>${accountInput(`class="rv-category nf-input" aria-label="Category for ${esc(t.description)}"`,t.category)}</td>
    <td><input type="text" class="rv-note nf-input" aria-label="Note for ${esc(t.description)}" value="${esc(t.note||'')}"></td>
    <td><div class="rv-status-cell">${badge}${suggested?'<button type="button" class="rv-confirm nf-btn nf-btn--sm">Confirm</button>':''}</div>${suggested&&t.suggest_reason?`<div class="rv-reason nf-note">${esc(t.suggest_reason)}</div>`:''}</td>
  </tr>`;
}

// Repaints just the Review table (used by every in-table action) instead of
// the full render(), so scroll position and focus are captured/restored
// around a much smaller swap. Falls back to a full render() if the table
// wrapper isn't there for some reason (e.g. tab changed underneath us).
function repaintReviewTable(){
  const wrap=$('#rv-table-wrap');
  if(!wrap){render();return}
  const pos=captureViewPosition();
  motion.swap(wrap,reviewTableHtml());
  const stats=$('#rv-stats');
  if(stats)stats.innerHTML=reviewStatsHtml();
  const toReview=toReviewCount();
  if(lastToReview>0&&toReview===0&&stats)motion.burst(stats.querySelector('.nf-stat-value'));
  lastToReview=toReview;
  const queue=$('#rv-queue');
  if(queue)queue.innerHTML=reviewQueueHtml();
  wireReviewTable();
  updateSelectionBar();
  restoreViewPosition(pos);
  paintSteps();
}

function wireReview(){
  wireReviewFilters();
  wireSelectionBar();
  wireReviewTable();
  updateSelectionBar();
}

function wireReviewFilters(){
  // Delegated: the queue row is repainted with the table.
  $('#rv-queue').addEventListener('click',async e=>{
    const bar=e.target.closest('[data-bar]');
    if(bar){State.reviewBar=+bar.dataset.bar;repaintReviewTable();return}
    const btn=e.target.closest('#rv-accept');
    if(!btn||btn.disabled)return;
    const fingerprints=queueRows().map(t=>t.fingerprint);
    btn.disabled=true; btn.textContent='Accepting…';
    try{
      const res=await api('POST','/api/transactions/accept-suggestions',{min_confidence:State.reviewBar,fingerprints});
      fingerprints.forEach(fp=>State.reviewSelection.delete(fp));
      await loadTransactions(); await loadRules();
      toast(`Accepted ${res.accepted} ${res.accepted===1?'guess':'guesses'}. The rest of the queue has been re-guessed.`,true);
    }catch(err){toast(err.message,false)}
    repaintReviewTable();
  });
  $('#rv-status').addEventListener('change',e=>{State.reviewFilter.status=e.target.value;repaintReviewTable()});
  // Empty means all accounts; half-typed text reverts rather than filtering to nothing.
  $('#rv-account').addEventListener('change',e=>{
    const v=e.target.value.trim();
    if(v&&!isAccount(v)){e.target.value=State.reviewFilter.account;return}
    State.reviewFilter.account=v;repaintReviewTable();
  });
  $('#rv-search').addEventListener('input',e=>{State.reviewFilter.q=e.target.value;repaintReviewTable()});
}

function wireReviewTable(){
  // A click on a row's plain cells makes it the keyboard row too.
  $$('#view tr[data-fp]').forEach(tr=>tr.addEventListener('click',e=>{
    if(e.target.closest('input,button,select,a,label'))return;
    if(tr.dataset.fp!==State.reviewCursor)setCursor(tr.dataset.fp);
  }));
  wirePicks();
  $$('#view th[data-col]').forEach(th=>th.addEventListener('click',()=>{
    const col=th.dataset.col;
    if(State.reviewSort.col===col)State.reviewSort.dir*=-1; else State.reviewSort={col,dir:1};
    repaintReviewTable();
  }));
  const selectAll=$('#rv-select-all');
  if(selectAll)selectAll.addEventListener('change',e=>{
    const on=e.target.checked;
    reviewRows().forEach(t=>on?(State.reviewSelection.has(t.fingerprint)||setSelected(t.fingerprint,true)):setSelected(t.fingerprint,false));
    markSelectedRows();
    updateSelectionBar();
  });
  // Shift-click selects (or clears) every row between the last box clicked
  // and this one, in the order the table shows them.
  $$('.rv-row-select').forEach(cb=>cb.addEventListener('click',e=>{
    const fp=e.target.closest('tr').dataset.fp;
    const on=e.target.checked;
    const rows=reviewRows().map(t=>t.fingerprint);
    const from=e.shiftKey&&State.selAnchor?rows.indexOf(State.selAnchor):-1;
    const to=rows.indexOf(fp);
    if(from>=0&&to>=0){
      const [lo,hi]=from<to?[from,to]:[to,from];
      const span=rows.slice(lo,hi+1);
      // Add from the anchor outwards, so the clicked row lands on top.
      (from<to?span:span.reverse()).forEach(x=>{if(!on)setSelected(x,false);else if(x===fp||!State.reviewSelection.has(x))setSelected(x,true)});
    } else setSelected(fp,on);
    State.selAnchor=fp;
    markSelectedRows();
    updateSelectionBar();
  }));
  $$('.rv-confirm').forEach(btn=>btn.addEventListener('click',async()=>{
    const tr=btn.closest('tr'), fp=tr.dataset.fp;
    const t=State.transactions.find(x=>x.fingerprint===fp);
    await categorizeRows([fp],t.category,t.note||'');
  }));
  $$('.rv-category,.rv-note').forEach(el=>el.addEventListener('change',async e=>{
    const tr=e.target.closest('tr'), fp=tr.dataset.fp;
    const category=$('.rv-category',tr).value, note=$('.rv-note',tr).value;
    if(!category)return;
    if(!isAccount(category)){
      toast('Pick a category from the list',false);
      $('.rv-category',tr).value=State.transactions.find(x=>x.fingerprint===fp).category||'';
      return;
    }
    await categorizeRows([fp],category,note);
  }));
}

// ------------------------------------------------------ Keyboard review --
// J and K move a cursor through the Review table, Enter confirms the active
// row's guess and 1 to 9 pick from its ranked categories (the categorizer's
// guess first, then the merchant's other past categories, then the ones used
// most). None of these fire while the focus is in a text field, a list or a
// button, or while a dialog is open, so typing a category or a note is never
// taken for a shortcut. Ctrl+K belongs to the hub's command bar.
const PICK_SOURCES={history:'past rows',rule:'rule',model:'similar rows',common:'used often'};

function picksFor(fp){
  const list=State.picks.get(fp);
  return list?list.filter(c=>isAccount(c.category)):null;
}

function picksRowHtml(t){
  const list=picksFor(t.fingerprint);
  let body;
  if(!list)body='<span class="nf-note" role="status">Finding categories…</span>';
  else if(!list.length)body='<span class="nf-note">No categories to offer yet. Type one in the Category box.</span>';
  else body=list.map((c,i)=>`<button type="button" class="rv-pick${i===0&&isGuess(t)&&c.category===t.category?' rv-pick--guess':''}" data-pick="${i+1}" tabindex="-1"><kbd>${i+1}</kbd><span class="rv-pick-name">${esc(c.category)}</span>${c.confidence!=null?`<span class="rv-pick-note">${pct(c.confidence)}</span>`:`<span class="rv-pick-note">${esc(PICK_SOURCES[c.source]||'')}</span>`}</button>`).join('');
  return `<tr class="rv-picks" data-picks-for="${esc(t.fingerprint)}"><td></td><td colspan="7"><div class="rv-picks-list" aria-label="Categories for ${esc(t.description)}">${body}</div></td></tr>`;
}

// Text fields, lists and buttons keep their own keys.
function isTypingTarget(el){
  if(!el||el===document.body)return false;
  if(el.isContentEditable)return true;
  const tag=el.tagName;
  if(tag==='TEXTAREA'||tag==='SELECT')return true;
  if(tag==='INPUT')return !['checkbox','radio','button','submit','reset'].includes((el.type||'').toLowerCase());
  return false;
}
function keepsEnter(el){
  return !!el&&(['BUTTON','A','SUMMARY','INPUT'].includes(el.tagName));
}
function overlayOpen(){
  return !!document.querySelector('dialog[open], .nf-drawer.open, .combo-menu:not([hidden])');
}

function reviewKeysActive(){
  const section=document.getElementById('view-journal');
  return State.tab==='review'&&!!section&&section.classList.contains('active');
}

function cursorIndex(rows){return rows.findIndex(t=>t.fingerprint===State.reviewCursor)}

function setCursor(fp,{focus=true}={}){
  State.reviewCursor=fp;
  repaintReviewTable();
  const tr=fp?$$('#view tr.rv-active')[0]:null;
  if(tr){
    if(focus)tr.focus({preventScroll:true});
    tr.scrollIntoView({block:'nearest'});
    const pick=$$('#view tr.rv-picks')[0];
    if(pick)pick.scrollIntoView({block:'nearest'});
  }
  if(fp&&!State.picks.has(fp))loadPicks(fp);
}

async function loadPicks(fp){
  try{
    const res=await api('POST','/api/transactions/candidates',{fingerprint:fp});
    State.picks.set(fp,res.candidates||[]);
  }catch(e){State.picks.set(fp,[]);toast(e.message,false)}
  if(State.reviewCursor!==fp)return;
  const tr=$$('#view tr.rv-picks').find(r=>r.dataset.picksFor===fp);
  const t=State.transactions.find(x=>x.fingerprint===fp);
  if(tr&&t){tr.outerHTML=picksRowHtml(t);wirePicks()}
  else repaintReviewTable();
}

function moveCursor(step){
  const rows=reviewRows();
  if(!rows.length)return;
  const i=cursorIndex(rows);
  const next=i<0?0:Math.min(rows.length-1,Math.max(0,i+step));
  setCursor(rows[next].fingerprint);
}

// After a row is confirmed, move on to the row that followed it.
function nextAfter(fp){
  const rows=reviewRows(), i=rows.findIndex(t=>t.fingerprint===fp);
  return i>=0&&i+1<rows.length?rows[i+1].fingerprint:null;
}
async function confirmAndAdvance(t,category,note){
  const next=nextAfter(t.fingerprint);
  await categorizeRows([t.fingerprint],category,note);
  const rows=reviewRows();
  const target=next&&rows.some(r=>r.fingerprint===next)?next
    :(rows.some(r=>r.fingerprint===t.fingerprint)?t.fingerprint:(rows[0]||{}).fingerprint||null);
  setCursor(target);
}

async function acceptActive(){
  const t=State.transactions.find(x=>x.fingerprint===State.reviewCursor);
  if(!t)return;
  if(!isGuess(t)){toast('This row has no guess to accept. Pick a category with 1 to 9.',false);return}
  if(!isAccount(t.category)){toast('The guess is not in your account list. Pick a category with 1 to 9.',false);return}
  await confirmAndAdvance(t,t.category,t.note||'');
}

async function pickActive(n){
  const t=State.transactions.find(x=>x.fingerprint===State.reviewCursor);
  if(!t)return;
  const list=picksFor(t.fingerprint);
  if(!list){toast('Still finding categories for this row',false);return}
  const c=list[n-1];
  if(!c){toast(list.length?`Pick 1 to ${list.length} for this row`:'No categories to offer for this row',false);return}
  // A guess's note belongs to the guessed category; keep the row's own note otherwise.
  const note=(!isGuess(t)||c.category===t.category)?(t.note||''):'';
  await confirmAndAdvance(t,c.category,note);
}

// X selects the keyboard row; Shift+J and Shift+K select it and the row
// they move to, so a run of rows is picked up without the mouse. C jumps to
// the toolbar's category box, and Esc lets go of the selection before it
// lets go of the keyboard row.
function toggleActiveSelection(){
  const fp=State.reviewCursor;
  if(!fp)return;
  setSelected(fp,!State.reviewSelection.has(fp));
  State.selAnchor=fp;
  repaintReviewTable();
}
function extendSelection(step){
  if(State.reviewCursor&&!State.reviewSelection.has(State.reviewCursor))setSelected(State.reviewCursor,true);
  moveCursor(step);
  const fp=State.reviewCursor;
  if(fp){
    if(!State.reviewSelection.has(fp))setSelected(fp,true);
    State.selAnchor=fp;
    repaintReviewTable();
  }
}

let reviewBusy=false;
async function onReviewKey(e){
  if(!reviewKeysActive()||e.ctrlKey||e.metaKey||e.altKey||e.defaultPrevented)return;
  if(isTypingTarget(e.target)||overlayOpen())return;
  const key=e.key;
  if((key==='j'||key==='J')&&e.shiftKey){e.preventDefault();extendSelection(1);return}
  if((key==='k'||key==='K')&&e.shiftKey){e.preventDefault();extendSelection(-1);return}
  if(key==='j'||key==='J'){e.preventDefault();moveCursor(1);return}
  if(key==='k'||key==='K'){e.preventDefault();moveCursor(-1);return}
  if(key==='x'||key==='X'){if(State.reviewCursor){e.preventDefault();toggleActiveSelection()}return}
  if((key==='c'||key==='C')&&State.reviewSelection.size){
    const box=$('#rv-bulk-category');
    if(box){e.preventDefault();box.focus()}
    return;
  }
  if(key==='Escape'&&State.reviewSelection.size){e.preventDefault();clearSelection();return}
  if(key==='Escape'&&State.reviewCursor){e.preventDefault();setCursor(null,{focus:false});return}
  if(!State.reviewCursor)return;
  const isPick=/^[1-9]$/.test(key);
  if(key!=='Enter'&&!isPick)return;
  if(key==='Enter'&&keepsEnter(e.target))return;
  e.preventDefault();
  if(reviewBusy)return;
  reviewBusy=true;
  try{if(isPick)await pickActive(+key); else await acceptActive()}
  finally{reviewBusy=false}
}
document.addEventListener('keydown',onReviewKey);

function wirePicks(){
  $$('#view .rv-pick').forEach(btn=>btn.addEventListener('click',async()=>{
    if(reviewBusy)return;
    reviewBusy=true;
    try{await pickActive(+btn.dataset.pick)}finally{reviewBusy=false}
  }));
}

async function categorizeRows(fingerprints,category,note){
  try{
    await api('POST','/api/transactions/categorize',{fingerprints,category,note,learn:true});
    await loadTransactions(); await loadRules();
    repaintReviewTable();
  }catch(e){toast(e.message,false)}
}

// ------------------------------------------------------------- Transfers --
function renderTransfers(){
  const confirmed=State.transactions.filter(t=>t.status==='transfer');
  const seen=new Set(); const pairs=[];
  for(const t of confirmed){
    if(seen.has(t.fingerprint))continue;
    const peer=confirmed.find(p=>p.fingerprint===t.transfer_peer);
    if(!peer)continue;
    seen.add(t.fingerprint);seen.add(peer.fingerprint);
    pairs.push(t.amount<0?[t,peer]:[peer,t]);
  }
  return `
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Suggested transfers</h2></div>
    ${State.suggestedTransfers.length?`<div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr>
      <th>Date</th><th>From</th><th>To</th><th class="num">Amount</th><th><span class="visually-hidden">Actions</span></th></tr></thead><tbody>
      ${State.suggestedTransfers.map((m,i)=>`<tr>
        <td>${esc(m.outgoing.txn_date)}</td><td>${esc(m.outgoing.account)}</td><td>${esc(m.incoming.account)}</td>
        <td class="num">${money(m.amount)}</td>
        <td><div class="jn-cell-actions"><button type="button" class="tr-confirm nf-btn nf-btn--sm" data-i="${i}">Confirm</button>
        <button type="button" class="tr-dismiss nf-btn nf-btn--sm" data-i="${i}">Dismiss</button></div></td>
      </tr>`).join('')}</tbody></table></div>`
      : emptyState('No matching pairs found in the current import.','Import the statements on both sides of a transfer and matching pairs show here.')}
  </section>
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Confirmed transfers</h2></div>
    ${pairs.length?`<div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr>
      <th>Date</th><th>From</th><th>To</th><th class="num">Amount</th><th>Note</th><th><span class="visually-hidden">Actions</span></th></tr></thead><tbody>
      ${pairs.map(([out,inc])=>`<tr>
        <td>${esc(out.txn_date)}</td><td>${esc(out.account)}</td><td>${esc(inc.account)}</td>
        <td class="num">${money(-out.amount)}</td><td class="wrap">${esc(out.note||'')}</td>
        <td><button type="button" class="tr-unlink nf-btn nf-btn--sm" data-fp="${esc(out.fingerprint)}">Unlink</button></td>
      </tr>`).join('')}</tbody></table></div>`
      : emptyState('None confirmed yet.','Confirm a suggested pair above and it moves here.')}
  </section>`;
}

function wireTransfers(){
  $$('.tr-confirm').forEach(btn=>btn.addEventListener('click',async()=>{
    const m=State.suggestedTransfers[+btn.dataset.i];
    try{
      await api('POST','/api/transfers/confirm',{
        outgoing_fingerprint:m.outgoing.fingerprint, incoming_fingerprint:m.incoming.fingerprint, note:'Pay Bill',
      });
      await loadTransactions(); await refreshSuggestedTransfers(); render();
    }catch(e){toast(e.message,false)}
  }));
  $$('.tr-dismiss').forEach(btn=>btn.addEventListener('click',()=>{
    State.suggestedTransfers.splice(+btn.dataset.i,1); render();
  }));
  $$('.tr-unlink').forEach(btn=>btn.addEventListener('click',async()=>{
    await api('POST','/api/transfers/unlink',{fingerprint:btn.dataset.fp});
    await loadTransactions(); await refreshSuggestedTransfers(); render();
  }));
}

async function refreshSuggestedTransfers(){
  State.suggestedTransfers=await api('GET','/api/transfers/suggested');
  State.transfersLoaded=true;
}

// ----------------------------------------------------------- Month close --
function setCloseInputsFromData(){
  State.closeInputs={};
  for(const kind of ['investment','transit']){
    const row=State.closeData.reconciliations[kind];
    State.closeInputs[kind]={enabled:row.enabled,ending_balance:moneyInput(row.ending_balance)};
  }
  State.closeDirty=false;
}

async function loadMonthClose(){
  State.closeData=await api('GET',`/api/month-close?month=${encodeURIComponent(State.closeMonth)}`);
  setCloseInputsFromData();
}

function renderCloseCard(kind){
  const row=State.closeData.reconciliations[kind], input=State.closeInputs[kind];
  const isInvestment=kind==='investment';
  const inputLabel=isInvestment?'Ending portfolio balance':`Ending ${esc(row.account)} balance`;
  const source=isInvestment?State.closeData.portfolio_cache:null;
  const sourceText=source
    ?`Cached Portfolio: ${moneyOrDash(source.total_value_cad)} · as of ${esc(source.as_of_date||'unknown')} · generated ${esc(source.generated_at||'unknown')}`
    :`Enter the balance remaining in ${esc(row.account)} at month-end.`;
  let entryText='This reconciliation is not included.';
  if(input.enabled&&row.adjustment===0)entryText='No journal entry is needed; the projected and ending balances match.';
  else if(input.enabled&&row.amount!=null)entryText=`Debit ${esc(row.debit)} · Credit ${esc(row.credit)} · ${moneyText(row.amount)} · ${esc(row.note)}`;
  const stat=(label,value,cls)=>`<div class="nf-stat"><div class="nf-stat-label">${label}</div><div class="nf-stat-value ${cls||''}">${value}</div></div>`;
  return `<section class="close-card nf-panel">
    <div class="close-card-head">
      <div><h2 class="nf-panel-title">${esc(row.label)}</h2><div class="hint nf-note">${sourceText}</div></div>
      <label class="close-toggle"><input type="checkbox" id="close-${kind}-enabled" ${input.enabled?'checked':''}> Include</label>
    </div>
    <div class="field nf-field close-target"><label for="close-${kind}-balance">${inputLabel}</label>
      ${checked(`<input type="text" inputmode="decimal" autocomplete="off" id="close-${kind}-balance" class="nf-input num" aria-describedby="close-err-${kind}" value="${esc(input.ending_balance)}" ${input.enabled?'':'disabled'}>`,`close-err-${kind}`)}
    </div>
    <div class="nf-stats nf-stats--inset close-summary">
      ${stat('Workbook balance',money(row.workbook_balance))}
      ${stat('Pending activity',signedMoney(row.pending_effect),signClass(row.pending_effect))}
      ${stat('Projected before plug',money(row.projected_balance))}
      ${stat('Ending balance',money(row.ending_balance))}
      ${stat('Adjustment',row.adjustment==null?money(row.adjustment):signedMoney(row.adjustment),signClass(row.adjustment))}
    </div>
    <div class="close-entry ${input.enabled?'':'muted'}">${entryText}${row.staged?` <span class="nf-badge nf-badge--gain">Staged</span> <button type="button" class="close-remove nf-btn nf-btn--sm" data-kind="${kind}" aria-label="Remove the staged ${esc(row.label)} adjustment">Remove</button>`:''}</div>
  </section>`;
}

function renderClose(){
  if(!State.closeData||!State.closeInputs)return `<section class="nf-panel" aria-label="Loading month close"><div class="nf-state empty" role="status"><span class="visually-hidden">Loading month close…</span><span class="nf-skel jn-skel-wide"></span><span class="nf-skel jn-skel-mid"></span></div></section>`;
  const warnings=State.closeData.warnings||[], blockers=State.closeData.blockers||[];
  return `<section class="nf-panel">
    <div class="close-toolbar nf-panel-head">
      <div><h2 class="nf-panel-title">Month-end closing assistant</h2><div class="hint nf-note">Reconcile the workbook and pending Post queue to actual ending balances.</div></div>
      <div class="field nf-field"><label for="close-month">Month to close</label><input type="month" id="close-month" class="nf-input" value="${esc(State.closeMonth)}"></div>
    </div>
    ${warnings.map(message=>`<div class="close-alert warning">${esc(message)}</div>`).join('')}
    ${blockers.map(message=>`<div class="close-alert blocker">${esc(message)}</div>`).join('')}
  </section>
  ${renderCloseCard('investment')}${renderCloseCard('transit')}
  <section class="nf-panel">
    <div class="row row-center">
      <button type="button" class="nf-btn" id="close-calculate">Calculate preview</button>
      <button type="button" class="nf-btn nf-btn--primary" id="close-stage" ${State.closeData.can_stage&&!State.closeDirty?'':'disabled'}>Stage adjustments</button>
      <span class="hint nf-note" id="close-preview-state" role="status">${State.closeDirty?'Inputs changed. Calculate a new preview before staging.':`Entries will be dated ${esc(State.closeData.closing_date)}.`}</span>
    </div>
  </section>`;
}

function readClosePayload(){
  const payload={month:State.closeMonth};
  for(const kind of ['investment','transit']){
    const enabled=$(`#close-${kind}-enabled`).checked;
    const raw=$(`#close-${kind}-balance`).value;
    let endingBalance=null;
    if(enabled){
      endingBalance=FC().parseAmount(raw);
      if(endingBalance==null||endingBalance<0){
        throw new Error(`${State.closeData.reconciliations[kind].label} ending balance must be a non-negative amount.`);
      }
    }
    payload[kind]={enabled,ending_balance:endingBalance};
  }
  return payload;
}

function markCloseDirty(){
  State.closeDirty=true;
  const stage=$('#close-stage'), state=$('#close-preview-state');
  if(stage)stage.disabled=true;
  if(state)state.textContent='Inputs changed. Calculate a new preview before staging.';
}

function wireClose(){
  $('#close-month').addEventListener('change',async e=>{
    State.closeMonth=e.target.value;
    try{await loadMonthClose();await render()}catch(error){toast(error.message,false)}
  });
  const watched=[];
  for(const kind of ['investment','transit']){
    const checkbox=$(`#close-${kind}-enabled`), input=$(`#close-${kind}-balance`);
    const w=watchField(input,v=>checkbox.checked?FC().amount(v,{min:'zero'}):'');
    watched.push(w);
    checkbox.addEventListener('change',()=>{input.disabled=!checkbox.checked;w.check(false);markCloseDirty()});
    input.addEventListener('input',markCloseDirty);
  }
  $('#close-calculate').addEventListener('click',async()=>{
    if(FC().checkAll(watched))return;
    try{
      const payload=readClosePayload();
      State.closeData=await api('POST','/api/month-close/preview',payload);
      setCloseInputsFromData();
      await render();
    }catch(error){toast(error.message,false)}
  });
  // Removing drops only the staged (unposted) row, so it works even while blockers stop staging.
  $$('.close-remove').forEach(btn=>btn.addEventListener('click',async()=>{
    const kind=btn.dataset.kind, label=State.closeData.reconciliations[kind].label;
    try{
      State.closeData=await api('POST','/api/month-close/remove',{month:State.closeMonth,kind});
      setCloseInputsFromData();
      State.preview=null;
      await loadTransactions();
      await render();
      toast(`Removed the staged ${label} adjustment`,true);
    }catch(error){toast(error.message,false)}
  }));
  $('#close-stage').addEventListener('click',async()=>{
    try{
      const payload=readClosePayload();
      const result=await api('POST','/api/month-close/stage',payload);
      await loadTransactions();
      State.postingDate=result.closing_date;
      State.preview=await api('GET',`/api/post/preview?posting_date=${encodeURIComponent(State.postingDate)}`);
      State.tab='post';
      await render();
      toast(`Staged ${result.staged_count} month-close ${result.staged_count===1?'adjustment':'adjustments'}`,true);
    }catch(error){toast(error.message,false)}
  });
}

// ------------------------------------------------------------------ Post --
// Hand-typed lines are written straight to the workbook (each on its own
// date) and recorded as a batch, so they can be corrected under Recent batches.
function renderManual(){
  return `
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Manual entry</h2></div>
    <div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr><th>Date</th><th>Debit</th><th>Credit</th><th class="num">Amount</th><th>Note</th><th><span class="visually-hidden">Remove</span></th></tr></thead><tbody>
      ${State.manualLines.map((l,i)=>`<tr data-i="${i}">
        <td>${checked(`<input type="date" class="mn-field nf-input" data-key="posting_date" aria-label="Date, line ${i+1}" aria-describedby="mn-err-${i}-posting_date" value="${esc(l.posting_date)}">`,`mn-err-${i}-posting_date`)}</td>
        <td>${checked(accountInput(`class="mn-field nf-input" data-key="debit" aria-label="Debit account, line ${i+1}" aria-describedby="mn-err-${i}-debit"`,l.debit),`mn-err-${i}-debit`)}</td>
        <td>${checked(accountInput(`class="mn-field nf-input" data-key="credit" aria-label="Credit account, line ${i+1}" aria-describedby="mn-err-${i}-credit"`,l.credit),`mn-err-${i}-credit`)}</td>
        <td class="num">${checked(`<input type="text" inputmode="decimal" autocomplete="off" class="mn-field nf-input num jn-amount-input" data-key="amount" aria-label="Amount, line ${i+1}" aria-describedby="mn-err-${i}-amount" value="${esc(l.amount)}">`,`mn-err-${i}-amount`)}</td>
        <td>${checked(`<input type="text" class="mn-field nf-input" data-key="note" aria-label="Note, line ${i+1}" aria-describedby="mn-err-${i}-note" value="${esc(l.note)}" placeholder="Note">`,`mn-err-${i}-note`)}</td>
        <td><button type="button" class="mn-remove nf-btn nf-btn--icon" title="Remove line" aria-label="Remove line ${i+1}" ${State.manualLines.length>1?'':'disabled'}><svg viewBox="0 0 16 16" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round"/></svg></button></td>
      </tr>`).join('')}
    </tbody></table></div>
    <div class="row row-center jn-actions">
      <button type="button" class="nf-btn" id="mn-add">Add line</button>
      <button type="button" class="nf-btn nf-btn--primary nf-hold" id="mn-write" data-hold="write" title="Hold to write, or press twice">Write to workbook</button>
      <span class="jn-to-fix" id="mn-to-fix" aria-live="polite"></span>
    </div>
  </section>`;
}

// Each line keeps which of its fields have been left (line.checks), so a
// message stays up across the redraw that Add line or Remove makes.
const MANUAL_RULES={
  posting_date:()=>v=>FC().date(v),
  debit:()=>v=>FC().account(v,State.accounts),
  credit:line=>v=>FC().account(v,State.accounts,{other:line.debit}),
  amount:()=>v=>FC().amount(v),
  note:()=>v=>FC().required(v,'Add a note.'),
};

function wireManual(){
  const watched=[];
  $$('.mn-field').forEach(el=>{
    const line=State.manualLines[+el.closest('tr').dataset.i];
    const key=el.dataset.key;
    const sync=()=>{line[key]=el.value};
    el.addEventListener('input',sync); el.addEventListener('change',sync);
    line.checks=line.checks||{};
    const w=watchField(el,MANUAL_RULES[key](line),line.checks[key]=line.checks[key]||{});
    w.line=line; w.key=key;
    watched.push(w);
  });
  // The credit check reads the debit, so a debit change re-checks its credit.
  watched.filter(w=>w.key==='debit').forEach(w=>{
    const credit=watched.find(c=>c.line===w.line&&c.key==='credit');
    const recheck=()=>credit&&credit.check(false);
    w.input.addEventListener('input',recheck); w.input.addEventListener('change',recheck);
  });
  const panel=$('#mn-write').closest('section');
  const summary=()=>showToFix('mn-to-fix',watched);
  ['input','change','focusout'].forEach(type=>panel.addEventListener(type,summary));
  summary();
  $$('.mn-remove').forEach(btn=>btn.addEventListener('click',()=>{
    State.manualLines.splice(+btn.closest('tr').dataset.i,1); render();
  }));
  $('#mn-add').addEventListener('click',()=>{
    const last=State.manualLines[State.manualLines.length-1];
    State.manualLines.push({...blankManualLine(),posting_date:last?last.posting_date:blankManualLine().posting_date});
    render();
  });
  // Write is hold-to-confirm: a press with problems shows them instead of arming.
  $('#mn-write').addEventListener('hold-check',event=>{
    if(FC().checkAll(watched)){summary();event.preventDefault()}
  });
  $('#mn-write').addEventListener('hold-confirm',async()=>{
    if(FC().checkAll(watched)){summary();return}
    const lines=State.manualLines.map(({checks,...l})=>({...l,amount:FC().parseAmount(l.amount),note:l.note.trim()}));
    try{
      const result=await api('POST','/api/journal/manual',{lines});
      toast(`Wrote ${result.line_count} line(s): rows ${result.first_row}–${result.last_row}`,true);
      State.manualLines=[blankManualLine()];
      await loadBatches();
      render();
    }catch(e){toast(e.message,false)}
  });
}

function renderPost(){
  const p=State.preview;
  return renderManual()+`
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Post to the Journal</h2></div>
    <div class="row">
      <div class="field nf-field"><label for="post-date">Posting date</label><input type="date" id="post-date" class="nf-input" value="${State.postingDate}"></div>
      <button type="button" class="nf-btn" id="post-preview-btn">Preview</button>
      <button type="button" class="nf-btn nf-btn--primary nf-hold" id="post-btn" data-hold="post" title="Hold to post, or press twice" ${p&&p.lines.length?'':'disabled'}>Post to workbook</button>
    </div>
  </section>
  ${p?`<section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Preview — ${p.lines.length} line(s)</h2></div>
    ${p.skipped.length?`<div class="hint nf-note">${p.skipped.length} categorized row(s) skipped (no category or zero amount) — check the Review tab.</div>`:''}
    ${p.lines.length?`<div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr><th>Debit</th><th>Credit</th><th class="num">Amount</th><th>Note</th><th class="num">Components</th></tr></thead><tbody>
      ${p.lines.map(l=>`<tr><td>${esc(l.debit)}</td><td>${esc(l.credit)}</td><td class="num">${money(l.amount)}</td><td class="wrap">${esc(l.note)}</td><td class="num muted">${l.components.length}</td></tr>`).join('')}
    </tbody></table></div>`:emptyState('Nothing to post yet. Categorize transactions on Review first.','')}
  </section>`:''}
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Recent batches</h2></div>
    ${State.batches.length?`<div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr><th class="jn-check-col"><span class="visually-hidden">Show lines</span></th><th>Posted</th><th>Posting date</th><th class="num">Lines</th><th>Rows</th></tr></thead><tbody>
      ${State.batches.map(batchRowsHtml).join('')}
    </tbody></table></div>`:emptyState('No batches posted yet.','Preview and post categorized transactions above; each post becomes a batch you can correct here.')}
  </section>`;
}

function batchRowsHtml(b){
  const expanded=State.expandedBatch===b.batch_id;
  const header=`<tr><td><button type="button" class="batch-toggle nf-btn nf-btn--icon nf-btn--text" data-batch="${esc(b.batch_id)}" aria-expanded="${expanded}" aria-label="${expanded?'Hide':'Show'} lines of the batch posted ${esc(b.posted_at)}">${CHEVRON}</button></td>
    <td>${esc(b.posted_at)}</td><td>${esc(b.posting_date)}</td><td class="num">${b.line_count}</td><td>${b.first_row}–${b.last_row}</td></tr>`;
  if(!expanded)return header;
  return header+`<tr><td></td><td colspan="4">${batchLinesHtml()}</td></tr>`;
}

function batchLinesHtml(){
  if(State.batchLines===null)return '<div class="nf-state" role="status"><span class="muted">Loading…</span></div>';
  if(!State.batchLines.length)return emptyState('No lines found for this batch.','');
  return `<table class="nf-table jn-subtable"><thead><tr><th>Date</th><th>Debit</th><th>Credit</th><th class="num">Amount</th><th>Note</th><th><span class="visually-hidden">Actions</span></th></tr></thead><tbody>
    ${State.batchLines.map(lineHtml).join('')}
  </tbody></table>`;
}

function lineHtml(l){
  if(State.editingRow!==l.row_number){
    return `<tr data-row="${l.row_number}"${l.amount===0?' class="muted"':''}>
      <td>${esc(l.posting_date)}</td><td>${esc(l.debit)}</td><td>${esc(l.credit)}</td>
      <td class="num">${money(l.amount)}</td>
      <td class="wrap">${esc(l.note)}</td>
      <td><button type="button" class="ln-edit nf-btn nf-btn--sm" data-row="${l.row_number}">Edit</button></td>
    </tr>`;
  }
  const hint=l.is_formula?`<tr><td colspan="6" class="hint nf-note jn-hint-cell">This line sums multiple imported transactions — saving replaces it with a single fixed amount.</td></tr>`:'';
  return `<tr data-row="${l.row_number}">
    <td>${checked(`<input type="date" class="ln-date nf-input" aria-label="Date" aria-describedby="ln-err-date" value="${esc(l.posting_date)}">`,'ln-err-date')}</td>
    <td>${checked(accountInput('class="ln-debit nf-input" aria-label="Debit account" aria-describedby="ln-err-debit"',l.debit),'ln-err-debit')}</td>
    <td>${checked(accountInput('class="ln-credit nf-input" aria-label="Credit account" aria-describedby="ln-err-credit"',l.credit),'ln-err-credit')}</td>
    <td class="num">${checked(`<input type="text" inputmode="decimal" autocomplete="off" class="ln-amount nf-input num jn-amount-input" aria-label="Amount" aria-describedby="ln-err-amount" value="${esc(l.amount)}">`,'ln-err-amount')}</td>
    <td><input type="text" class="ln-note nf-input" aria-label="Note" value="${esc(l.note)}"></td>
    <td><div class="jn-cell-actions"><button type="button" class="ln-save nf-btn nf-btn--sm nf-btn--primary" data-row="${l.row_number}">Save</button><button type="button" class="ln-cancel nf-btn nf-btn--sm">Cancel</button><button type="button" class="ln-delete nf-btn nf-btn--sm nf-btn--danger nf-hold" data-row="${l.row_number}" data-hold="delete" title="Hold to delete, or press twice">Delete</button></div></td>
  </tr>${hint}`;
}

async function wirePost(){
  wireManual();
  $('#post-date').addEventListener('change',e=>{State.postingDate=e.target.value});
  $('#post-preview-btn').addEventListener('click',async()=>{
    try{
      State.preview=await api('GET',`/api/post/preview?posting_date=${encodeURIComponent(State.postingDate)}`);
      render();
    }catch(e){toast(e.message,false)}
  });
  const postBtn=$('#post-btn');
  if(postBtn)postBtn.addEventListener('hold-confirm',async()=>{
    try{
      const result=await api('POST','/api/post',{posting_date:State.postingDate});
      toast(`Posted ${result.line_count} line(s): rows ${result.first_row}–${result.last_row}`,true);
      State.preview=null;
      await loadTransactions(); await loadBatches();
      render();
      motion.burst($('#toast'),'start');
    }catch(e){toast(e.message,false)}
  });
  $$('.batch-toggle').forEach(btn=>btn.addEventListener('click',async()=>{
    const batchId=btn.dataset.batch;
    if(State.expandedBatch===batchId){
      State.expandedBatch=null; State.batchLines=null; State.editingRow=null;
      render();
      return;
    }
    State.expandedBatch=batchId; State.batchLines=null; State.editingRow=null;
    render();
    try{
      State.batchLines=await api('GET',`/api/batches/${encodeURIComponent(batchId)}/lines`);
    }catch(e){toast(e.message,false);State.batchLines=[]}
    render();
  }));
  $$('.ln-edit').forEach(btn=>btn.addEventListener('click',()=>{
    State.editingRow=+btn.dataset.row; render();
  }));
  $$('.ln-cancel').forEach(btn=>btn.addEventListener('click',()=>{
    State.editingRow=null; render();
  }));
  // Save and Delete share one write path: a posted row is never removed
  // (that would shift every later row out of its batch range), so Delete is
  // just a save of amount 0 with the note tagged.
  const saveLine=async(rowNumber,fields,okMessage)=>{
    const original=State.batchLines.find(l=>l.row_number===rowNumber);
    const body={
      row_number:rowNumber, ...fields,
      expected:{
        posting_date:original.posting_date, debit:original.debit, credit:original.credit,
        amount:original.amount, note:original.note,
      },
    };
    try{
      await api('POST','/api/journal/row',body);
      toast(okMessage,true);
      State.editingRow=null;
      State.batchLines=await api('GET',`/api/batches/${encodeURIComponent(State.expandedBatch)}/lines`);
      render();
    }catch(e){
      toast(e.message,false);
      State.editingRow=null;
      try{State.batchLines=await api('GET',`/api/batches/${encodeURIComponent(State.expandedBatch)}/lines`)}catch(_e){/* keep stale lines */}
      render();
    }
  };
  $$('.ln-save').forEach(btn=>{
    const tr=btn.closest('tr');
    const original=State.batchLines.find(l=>l.row_number===+btn.dataset.row);
    // A hand-typed Excel row may name an account the Ledger doesn't list;
    // leaving it unchanged mustn't block saving the other fields.
    const accountRule=(key,otherKey)=>v=>{
      if(v===original[key]&&$(`.ln-${otherKey}`,tr).value===original[otherKey])return '';
      if(v!==original[key]){const message=FC().account(v,State.accounts);if(message)return message}
      return v===$(`.ln-${otherKey}`,tr).value?'Pick a different account from the other side.':'';
    };
    const watched=[
      watchField($('.ln-date',tr),v=>FC().date(v)),
      watchField($('.ln-debit',tr),accountRule('debit','credit')),
      watchField($('.ln-credit',tr),accountRule('credit','debit')),
      watchField($('.ln-amount',tr),v=>FC().amount(v,{min:'zero'})),
    ];
    // Each account check reads the other side, so a change re-checks both.
    [watched[1],watched[2]].forEach(w=>['input','change'].forEach(type=>w.input.addEventListener(type,()=>{watched[1].check(false);watched[2].check(false)})));
    btn.addEventListener('click',()=>{
      if(FC().checkAll(watched))return;
      saveLine(+btn.dataset.row,{
        posting_date:$('.ln-date',tr).value,
        debit:$('.ln-debit',tr).value,
        credit:$('.ln-credit',tr).value,
        amount:FC().parseAmount($('.ln-amount',tr).value),
        note:$('.ln-note',tr).value,
      },'Row updated');
    });
  });
  // Delete keeps the row with amount 0 so later rows keep their positions.
  $$('.ln-delete').forEach(btn=>btn.addEventListener('hold-confirm',()=>{
    const rowNumber=+btn.dataset.row;
    const original=State.batchLines.find(l=>l.row_number===rowNumber);
    const note=original.note||'';
    saveLine(rowNumber,{
      posting_date:original.posting_date, debit:original.debit, credit:original.credit,
      amount:0, note:note.startsWith('[deleted]')?note:`[deleted] ${note}`.trim(),
    },'Row deleted (zeroed)');
  }));
}

// ----------------------------------------------------------------- Rules --
function renderRules(){
  return `
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Add a rule</h2></div>
    <div class="row row-center">
      ${checked('<input type="text" id="ru-pattern" class="nf-input" aria-label="Pattern" aria-describedby="ru-err-pattern" placeholder="Pattern, e.g. EXAMPLE MARKET">','ru-err-pattern')}
      <select id="ru-match" class="nf-input" aria-label="Match type"><option value="contains">Contains</option><option value="regex">Regex</option></select>
      ${checked(accountInput('id="ru-category" class="nf-input" aria-label="Category" aria-describedby="ru-err-category"',''),'ru-err-category')}
      <input type="text" id="ru-note" class="nf-input" aria-label="Note" placeholder="Note">
      <button type="button" class="nf-btn nf-btn--primary" id="ru-add">Add rule</button>
      <span class="jn-to-fix" id="ru-to-fix" aria-live="polite"></span>
    </div>
  </section>
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Learned rules (${State.rules.length})</h2></div>
    ${State.rules.length?`<div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr><th>Pattern</th><th>Type</th><th>Category</th><th>Note</th><th class="num">Hits</th><th><span class="visually-hidden">Actions</span></th></tr></thead><tbody>
      ${State.rules.map(r=>`<tr><td>${esc(r.pattern)}</td><td>${esc(r.match_type)}</td><td>${esc(r.category)}</td><td class="wrap">${esc(r.note||'')}</td>
        <td class="num">${r.hits}</td><td><button type="button" class="ru-delete nf-btn nf-btn--sm nf-btn--danger nf-hold" data-id="${r.id}" data-hold="delete" title="Hold to delete, or press twice" aria-label="Delete rule ${esc(r.pattern)}">Delete</button></td></tr>`).join('')}
    </tbody></table></div>`:emptyState('No rules yet.','Add one above, or categorize a row on the Review tab and a rule is learned from it.')}
  </section>`;
}

function wireRules(){
  const watched=[
    watchField($('#ru-pattern'),v=>FC().pattern(v,$('#ru-match').value)),
    watchField($('#ru-category'),v=>FC().account(v,State.accounts,{noun:'category'})),
  ];
  const summary=()=>showToFix('ru-to-fix',watched);
  $('#ru-match').addEventListener('change',()=>watched[0].check(false));
  ['input','change','focusout'].forEach(type=>$('#ru-add').closest('section').addEventListener(type,summary));
  $('#ru-add').addEventListener('click',async()=>{
    if(FC().checkAll(watched)){summary();return}
    const pattern=$('#ru-pattern').value.trim(), category=$('#ru-category').value, note=$('#ru-note').value;
    const match_type=$('#ru-match').value;
    try{
      await api('POST','/api/rules',{pattern,category,note,match_type});
      await loadRules(); render();
    }catch(e){toast(e.message,false)}
  });
  $$('.ru-delete').forEach(btn=>btn.addEventListener('hold-confirm',async()=>{
    try{
      await api('DELETE',`/api/rules/${btn.dataset.id}`);
      await loadRules(); render();
    }catch(e){toast(e.message,false)}
  }));
}

// --------------------------------------------------------------- Accounts --
const KIND_LABELS={asset:'Asset',liability:'Liability',income:'Income',expense:'Expense',other:'Other'};

function renderAccounts(){
  return `
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Add an account</h2></div>
    <div class="row row-center">
      ${checked('<input type="text" id="ac-name" class="nf-input" aria-label="Account name" aria-describedby="ac-err-name" placeholder="Account name, e.g. High-Interest Savings">','ac-err-name')}
      <select id="ac-kind" class="nf-input" aria-label="Account type"><option value="asset">Asset</option><option value="liability">Liability</option></select>
      ${checked('<input type="text" inputmode="decimal" autocomplete="off" id="ac-balance" class="nf-input num" value="0" title="Opening balance" aria-label="Opening balance" aria-describedby="ac-err-balance" placeholder="Opening balance">','ac-err-balance')}
      <button type="button" class="nf-btn nf-btn--primary" id="ac-add">Add account</button>
      <span class="jn-to-fix" id="ac-to-fix" aria-live="polite"></span>
    </div>
    <div class="hint nf-note">Adds a row to the workbook's Ledger sheet and to your profile, so the account shows in the account lists and on the Report balance sheet. Close the workbook in Excel first.</div>
  </section>
  <section class="nf-panel">
    <div class="nf-panel-head"><h2 class="nf-panel-title">Accounts and categories (${State.accounts.length})</h2></div>
    <div class="table-wrap nf-table-wrap"><table class="nf-table"><thead><tr><th>Name</th><th>Type</th></tr></thead><tbody>
      ${State.accounts.map(a=>`<tr><td>${esc(a)}</td><td>${esc(KIND_LABELS[State.kinds[a]]||'Other')}</td></tr>`).join('')}
    </tbody></table></div>
  </section>`;
}

function wireAccounts(){
  const watched=[
    watchField($('#ac-name'),v=>FC().newAccountName(v,State.accounts)),
    watchField($('#ac-balance'),v=>FC().amount(v,{min:'any',optional:true})),
  ];
  const summary=()=>showToFix('ac-to-fix',watched);
  ['input','change','focusout'].forEach(type=>$('#ac-add').closest('section').addEventListener(type,summary));
  $('#ac-add').addEventListener('click',async()=>{
    if(FC().checkAll(watched)){summary();return}
    const name=$('#ac-name').value.trim(), kind=$('#ac-kind').value;
    const opening_balance=FC().parseAmount($('#ac-balance').value)??0;
    const btn=$('#ac-add'); btn.disabled=true;
    try{
      const data=await api('POST','/api/accounts',{name,kind,opening_balance});
      State.accounts=data.accounts; State.kinds=data.kinds;
      $('#workbook-status').textContent=`${State.accounts.length} accounts loaded from Ledger`;
      toast(`Added ${name}`,true);
      render();
    }catch(e){toast(e.message,false); btn.disabled=false}
  });
}

// ------------------------------------------------------------------- Tabs --
// Step bar (shell.html #tabs): Import to Post are linked steps, each with a
// note on what waits there; Rules and Accounts are setup tabs beside them.
const STEP_TABS=['import','transfers','review','close','post'];
const STEP_CHECK='<svg viewBox="0 0 16 16" aria-hidden="true"><path d="m3.5 8.5 3 3 6-7" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const plural=(n,one,many)=>`${n} ${n===1?one:many}`;

// What each step's note says, and whether work waits there ('waiting'),
// nothing does ('clear') or the step has no queue (''). Counts come only
// from data already loaded; a step whose data isn't loaded yet says nothing.
function stepStatus(tab){
  const txs=State.transactions;
  if(tab==='import'){
    const rows=State.importLog.reduce((n,item)=>n+item.fingerprints.length,0);
    return rows?{note:`${plural(rows,'new row','new rows')} this session`,state:''}
      :{note:txs.length?'':'Add a bank CSV',state:''};
  }
  if(tab==='transfers'){
    if(!State.transfersLoaded)return {note:'',state:''};
    const n=State.suggestedTransfers.length;
    return n?{note:`${plural(n,'pair','pairs')} suggested`,state:'waiting'}:{note:'None to match',state:'clear'};
  }
  if(tab==='review'){
    if(!txs.length)return {note:'',state:''};
    const n=txs.filter(t=>t.status==='new').length;
    return n?{note:`${n} to review`,state:'waiting'}:{note:'All reviewed',state:'clear'};
  }
  if(tab==='close'){
    const [y,m]=State.closeMonth.split('-').map(Number);
    return {note:new Date(y,m-1,1).toLocaleString('en-CA',{month:'long',year:'numeric'}),state:''};
  }
  if(tab==='post'){
    if(!txs.length)return {note:'',state:''};
    const n=txs.filter(t=>t.status==='categorized').length
      +Math.floor(txs.filter(t=>t.status==='transfer').length/2);
    return n?{note:`${n} ready to post`,state:'waiting'}:{note:'Nothing to post',state:'clear'};
  }
  return {note:'',state:''};
}

// The Transfers step's count, fetched after a paint so nothing waits on it;
// a failure just leaves that note as it was.
function refreshStepCounts(){
  return refreshSuggestedTransfers().then(paintSteps,()=>{});
}

function paintSteps(){
  const at=STEP_TABS.indexOf(State.tab);
  $$('#tabs .jn-step').forEach(li=>{
    const tab=li.dataset.step, i=STEP_TABS.indexOf(tab), btn=$('button',li);
    const on=tab===State.tab, st=stepStatus(tab);
    btn.classList.toggle('active',on);
    if(on)btn.setAttribute('aria-current','step'); else btn.removeAttribute('aria-current');
    li.dataset.state=st.state;
    // The line after a step fills once the open step is further along.
    if(at>i)li.dataset.passed=''; else delete li.dataset.passed;
    $('.jn-step-note',li).textContent=st.note;
    $('.jn-step-mark',li).innerHTML=st.state==='clear'&&!on?STEP_CHECK:String(i+1);
  });
  $$('#tabs .jn-setup-btn').forEach(b=>{
    const on=b.dataset.tab===State.tab;
    b.classList.toggle('active',on);
    if(on)b.setAttribute('aria-current','page'); else b.removeAttribute('aria-current');
  });
}

async function render(){
  paintSteps();
  const pos=captureViewPosition();
  const view=$('#view');
  if(State.tab==='import'){view.innerHTML=renderImport();wireImport()}
  else if(State.tab==='review'){view.innerHTML=renderReview();wireReview()}
  else if(State.tab==='transfers'){view.innerHTML=renderTransfers();wireTransfers()}
  else if(State.tab==='close'){view.innerHTML=renderClose();wireClose()}
  else if(State.tab==='post'){view.innerHTML=renderPost();await wirePost()}
  else if(State.tab==='rules'){view.innerHTML=renderRules();wireRules()}
  else if(State.tab==='accounts'){view.innerHTML=renderAccounts();wireAccounts()}
  view.insertAdjacentHTML('beforeend',accountDatalist());
  restoreViewPosition(pos);
  lastRenderedTab=State.tab;
}

async function setTab(tab){
  State.tab=tab;
  if(tab==='review')await loadTransactions();
  if(tab==='transfers'){await loadTransactions();await refreshSuggestedTransfers()}
  if(tab==='close')await loadMonthClose();
  if(tab==='rules')await loadRules();
  if(tab==='post'){
    State.preview=null; State.expandedBatch=null; State.batchLines=null; State.editingRow=null;
    await loadBatches();
  }
  await render();
}

$$('#tabs button').forEach(b=>b.addEventListener('click',()=>setTab(b.dataset.tab)));

// Used by the hub's Ctrl+K command bar (command-bar.js).
window.HubJournal={
  tabs:()=>$$('#tabs button').map(b=>({tab:b.dataset.tab,label:b.dataset.label||b.textContent.trim()})),
  accounts:()=>State.accounts.slice(),
  openTab:tab=>setTab(tab),
  // Review filtered to one account, or searched for some text, across every status.
  findTransactions:async({account='',q=''}={})=>{
    State.reviewFilter={status:'',account,q};
    State.reviewCursor=null;
    await setTab('review');
    const box=q?$('#rv-search'):null;
    if(box){box.focus();box.setSelectionRange(box.value.length,box.value.length)}
  },
};

(async()=>{
  try{
    await loadAccounts(); await loadTransactions(); await loadRules();
    $('#workbook-status').textContent=`${State.accounts.length} accounts loaded from Ledger`;
    await render();
    refreshStepCounts();
  }catch(e){
    $('#workbook-status').textContent='Couldn\'t load the journal. Close the workbook in Excel, then reload.';
    $('#view').innerHTML=`<section class="nf-panel"><div class="nf-state nf-state--error" role="alert"><div class="nf-state-title">Couldn't load the journal</div><p>${esc(e.message)}</p><p>Close the workbook in Excel if it is open, then reload the page.</p></div></section>`;
    toast(e.message,false);
  }
})();
})();
