/* Budget view controller — fetches the payload from the hub API and renders
 * the same Chart.js dashboard the standalone budget_dashboard.html used to
 * embed inline as a global data object. init() is safe to call every time
 * the Budget tab is activated: DOM event listeners are wired once (wire()),
 * while data and charts refresh on every call, so a Journal post is
 * reflected as soon as you switch back to this tab.
 */
window.HubBudget = (() => {
  const CAD = new Intl.NumberFormat('en-CA', {style:'currency',currency:'CAD',maximumFractionDigits:0});
  const BALANCE_CAD = new Intl.NumberFormat('en-CA', {style:'currency',currency:'CAD',minimumFractionDigits:2,maximumFractionDigits:2});
  const MONTHS = ['January','February','March','April','May','June','July','August','September','October','November','December'];
  const $ = id => document.getElementById(id);
  // Figures show a true zero as a dash; prose and chart axes keep $0.
  const isZero = v => !(Math.abs(Number(v)) >= 0.005);
  const moneyText = v => CAD.format(v||0);
  const money = v => isZero(v) ? '—' : moneyText(v);
  const signedText = v => (v>=0?'+':'')+moneyText(v);
  const signed = v => isZero(v) ? '—' : signedText(v);
  const centsText = v => BALANCE_CAD.format(v||0);
  const cents = v => isZero(v) ? '—' : centsText(v);
  const signedCents = v => isZero(v) ? '—' : (v>=0?'+':'')+centsText(v);
  const color = v => v>=0?'nf-gain':'nf-loss';
  const TX_PAGE_SIZE = 100;

  let D = null, period = null, mode = 'monthly', yoyBasis = 'monthly', kind = 'expense';
  let charts = {}, viewData = null, comparisonData = null, activeKeys = [], comparisonKeys = [];
  let categorySort = 'actual', categorySortDirection = 'desc';
  let drill = {title:'Transactions',start:'',end:'',category:'',account:'',kind:'',q:'',offset:0,total:0,totalImpact:null,request:0};
  let drillSearchTimer = null, drillTrigger = null;
  // txEdit is the raw Journal row (from /api/journal/row) being edited in the
  // drawer; the drill rows themselves are normalized and can't serve as the
  // conflict-check `expected` values.
  let drillItems = [], txEdit = null, txSaving = false, txAccounts = null;
  let wired = false;

  function aggregate(keys){
    const first=D.monthly[keys[0]];
    const categories=first.categories.map(row=>({
      category:row.category,kind:row.kind,actual:0,
      budget:row.budget==null?null:0,variance:row.variance==null?null:0
    }));
    const byName=Object.fromEntries(categories.map(row=>[row.category,row]));
    let income=0,income_budget=0,spending=0,spending_budget=0,savings=0,investment_income=0;
    keys.forEach(key=>{
      const value=D.monthly[key];
      income+=value.income; income_budget+=value.income_budget;
      spending+=value.spending; spending_budget+=value.spending_budget;
      savings+=value.savings; investment_income+=value.investment_income;
      value.categories.forEach(row=>{
        byName[row.category].actual+=row.actual;
        if(row.budget!=null)byName[row.category].budget+=row.budget;
      });
    });
    categories.forEach(row=>{
      if(row.kind!=='investment')row.variance=row.kind==='income'?row.actual-row.budget:row.budget-row.actual;
    });
    return {income,income_budget,spending,spending_budget,surplus:income-spending,
      surplus_budget:income_budget-spending_budget,savings,
      savings_rate:income?savings/income:null,investment_income,categories};
  }

  function selectView(){
    $('window-error').textContent='';
    comparisonData=null; comparisonKeys=[];
    if(mode==='monthly'){activeKeys=[period];return D.monthly[period]}
    if(mode==='ytd'){
      activeKeys=D.periods.filter(key=>key.slice(0,4)===period.slice(0,4)&&key<=period);
      return D.ytd[period];
    }
    if(mode==='yoy'){
      const prior=`${+period.slice(0,4)-1}${period.slice(4)}`;
      if(yoyBasis==='ytd'){
        activeKeys=D.periods.filter(key=>key.slice(0,4)===period.slice(0,4)&&key<=period);
        comparisonKeys=D.periods.filter(key=>key.slice(0,4)===prior.slice(0,4)&&key<=prior);
        if(D.ytd[prior])comparisonData=D.ytd[prior];
      } else {
        activeKeys=[period];comparisonKeys=[prior];
        if(D.monthly[prior])comparisonData=D.monthly[prior];
      }
      if(!comparisonData) {
        comparisonKeys=[];
        $('window-error').textContent=`No data is available through ${MONTHS[+period.slice(5)-1]} ${+period.slice(0,4)-1}.`;
      }
      return yoyBasis==='ytd'?D.ytd[period]:D.monthly[period];
    }
    const start=$('custom-start').value,end=$('custom-end').value;
    activeKeys=D.periods.filter(key=>key>=start&&key<=end);
    if(!start||!end||start>end||!activeKeys.length){$('window-error').textContent='Choose a valid start and end month.';return null}
    return aggregate(activeKeys);
  }

  function setCard(id,value,comparison,goodWhenPositive=true){
    const el=$(id);el.textContent=money(value);el.className='nf-stat-value value '+(goodWhenPositive?(value>=0?'nf-gain':'nf-loss'):'');
    const compare=$(id+'-cmp');compare.textContent=comparison.text;compare.className='nf-stat-note compare '+(comparison.value==null?'':color(comparison.value));
  }

  function yoyComparison(current,prior,goodWhenPositive=true){
    if(prior==null)return {text:'Prior-year comparison unavailable',value:null};
    const delta=current-prior,pct=prior?Math.abs(delta/prior)*100:null;
    return {text:`${signedText(delta)}${pct==null?'':` (${pct.toFixed(1)}%)`} vs prior year`,value:goodWhenPositive?delta:-delta};
  }

  function investmentContext(value,operatingIncome){
    const combined=value+operatingIncome;
    if(value>0&&combined>0)return {text:`${(value/combined*100).toFixed(1)}% of income incl. investment gain / loss`,value:null};
    if(value<0&&operatingIncome>0)return {text:`Offsets ${(Math.abs(value/operatingIncome)*100).toFixed(1)}% of operating income`,value:null};
    if(value===0)return {text:'No investment gain or loss',value:null};
    return {text:'Investment result for the selected period',value:null};
  }

  // The month the top bar's "as of" date falls in, or the last month with
  // data before it; the first month when the date is before all data.
  function asOfPeriod(){
    const month=window.HubAsOf?window.HubAsOf.get().slice(0,7):D.latest_period;
    const earlier=D.periods.filter(key=>key<=month);
    return earlier.length?earlier[earlier.length-1]:D.periods[0];
  }

  // Report's own month or range is an override until the top-bar date
  // changes; the text button brings it back to that date.
  function updateAsOfFollow(){
    const anchor=asOfPeriod();
    const differs=mode==='custom'
      ?($('custom-end').value!==anchor||$('custom-start').value!==anchor.slice(0,4)+'-01')
      :period!==anchor;
    $('report-asof-follow').hidden=!differs;
  }

  function applyAsOf(){
    period=asOfPeriod();
    $('period').value=period;
    $('custom-start').value=period.slice(0,4)+'-01';
    $('custom-end').value=period;
  }

  function render(){
    updateAsOfFollow();
    viewData=selectView(); if(!viewData)return;
    const end=activeKeys[activeKeys.length-1],B=D.balances[end],label=`${MONTHS[+end.slice(5)-1]} ${end.slice(0,4)}`;
    const yoy=mode==='yoy';
    setCard('income',viewData.income,yoy?yoyComparison(viewData.income,comparisonData?.income):{text:`${signedText(viewData.income-viewData.income_budget)} vs ${moneyText(viewData.income_budget)} budget`,value:viewData.income-viewData.income_budget});
    setCard('investment-income',viewData.investment_income,yoy?yoyComparison(viewData.investment_income,comparisonData?.investment_income):investmentContext(viewData.investment_income,viewData.income));
    $('investment-income').className='nf-stat-value value '+(viewData.investment_income>=0?'nf-gain':'nf-loss');
    const combinedIncome=viewData.income+viewData.investment_income;
    $('income-combined').textContent=money(combinedIncome);
    $('income-combined').className=combinedIncome>=0?'nf-gain':'nf-loss';
    setCard('spending',viewData.spending,yoy?yoyComparison(viewData.spending,comparisonData?.spending,false):{text:`${signedText(viewData.spending_budget-viewData.spending)} remaining of ${moneyText(viewData.spending_budget)}`,value:viewData.spending_budget-viewData.spending},false);
    setCard('surplus',viewData.surplus,yoy?yoyComparison(viewData.surplus,comparisonData?.surplus):{text:`${signedText(viewData.surplus-viewData.surplus_budget)} vs plan`,value:viewData.surplus-viewData.surplus_budget});
    $('saving-rate').textContent=viewData.savings_rate==null?'—':(viewData.savings_rate*100).toFixed(1)+'%';
    $('saving-rate').className='nf-stat-value value '+(viewData.savings_rate!=null&&viewData.savings_rate>=0?'nf-gain':'nf-loss');
    if(yoy&&comparisonData&&viewData.savings_rate!=null&&comparisonData.savings_rate!=null){const delta=viewData.savings_rate-comparisonData.savings_rate;$('saving-cmp').textContent=`${delta>=0?'+':''}${(delta*100).toFixed(1)} pts vs prior year`;$('saving-cmp').className='nf-stat-note compare '+color(delta)}
    else {$('saving-cmp').textContent=yoy?'Prior-year comparison unavailable':`${moneyText(viewData.savings)} tagged savings`;$('saving-cmp').className='nf-stat-note compare'}
    $('networth').textContent=money(B.net_worth);
    const priorDec=`${+end.slice(0,4)-1}-12`,ytd=mode==='ytd';
    const previous=yoy?comparisonKeys[comparisonKeys.length-1]:ytd?(D.balances[priorDec]?priorDec:null):D.periods[D.periods.indexOf(end)-1],delta=previous?B.net_worth-D.balances[previous].net_worth:null;
    $('networth-cmp').textContent=delta==null?(yoy?'Prior-year comparison unavailable':ytd?`No balance for Dec ${priorDec.slice(0,4)}`:label):`${signedText(delta)} from ${yoy?'prior year':ytd?`Dec ${priorDec.slice(0,4)}`:'prior month'}`;
    $('networth-cmp').className='nf-stat-note compare '+(delta==null?'':color(delta));
    renderTrend();renderSpending();renderCategories();renderBalance();
  }

  function chart(id,config){if(charts[id])charts[id].destroy();charts[id]=new Chart($(id),config)}
  // Gridlines, fonts and legend boxes come from Chart.defaults (chart-theme.js);
  // options are built per render so NFChart has resolved the tokens.
  const commonOptions=()=>({responsive:true,maintainAspectRatio:false,plugins:{legend:{labels:{usePointStyle:false}}},scales:{x:{grid:{display:false}},y:{ticks:{callback:v=>moneyText(v)}}}});

  function renderTrend(){
    const common=commonOptions(),gain=NFChart.color('gain'),loss=NFChart.color('loss'),priorColor=NFChart.color('prior'),accent=NFChart.color('accent');
    const end=activeKeys[activeKeys.length-1];
    if(mode==='yoy'){
      const year=end.slice(0,4),prior=String(+year-1),month=+end.slice(5);
      const currentKeys=Array.from({length:month},(_,i)=>`${year}-${String(i+1).padStart(2,'0')}`);
      const priorKeys=Array.from({length:month},(_,i)=>`${prior}-${String(i+1).padStart(2,'0')}`);
      const source=yoyBasis==='ytd'?D.ytd:D.monthly,value=(key,field)=>source[key]?.[field]??null,basisLabel=yoyBasis==='ytd'?'YTD ':'';
      $('trend-title').textContent=yoyBasis==='ytd'?'Cumulative cash flow year over year':'Monthly cash flow year over year';$('trend-note').textContent=`${year} compared with ${prior} · ${yoyBasis==='ytd'?'Year to date':'Monthly'}`;
      chart('trend-chart',{type:'line',data:{labels:currentKeys.map(key=>MONTHS[+key.slice(5)-1].slice(0,3)),datasets:[
        {label:`${basisLabel}Income ${year}`,data:currentKeys.map(key=>value(key,'income')),borderColor:gain,backgroundColor:gain,tension:.3,pointRadius:3,pointHitRadius:24},
        {label:`${basisLabel}Income ${prior}`,data:priorKeys.map(key=>value(key,'income')),borderColor:priorColor,backgroundColor:priorColor,borderDash:[5,4],tension:.3,pointRadius:2,pointHitRadius:24},
        {label:`${basisLabel}Spending ${year}`,data:currentKeys.map(key=>value(key,'spending')),borderColor:loss,backgroundColor:loss,tension:.3,pointRadius:3,pointHitRadius:24},
        {label:`${basisLabel}Spending ${prior}`,data:priorKeys.map(key=>value(key,'spending')),borderColor:priorColor,backgroundColor:priorColor,borderDash:[2,3],tension:.3,pointRadius:2,pointHitRadius:24}
      ]},options:{...common,interaction:{mode:'index',axis:'x',intersect:false},plugins:{...common.plugins,tooltip:{mode:'index',intersect:false}}}});return;
    }
    $('trend-title').textContent='Monthly cash flow';$('trend-note').textContent='Actual operating income and spending';
    const keys=mode==='custom'?activeKeys:D.periods.filter(key=>key.slice(0,4)===end.slice(0,4)&&key<=end);
    const labels=keys.map(key=>MONTHS[+key.slice(5)-1].slice(0,3)+(keys.length>12?' '+key.slice(2,4):''));
    chart('trend-chart',{type:'line',data:{labels,datasets:[
      {label:'Income',data:keys.map(key=>D.monthly[key].income),borderColor:gain,backgroundColor:gain,tension:.3,pointRadius:3,pointHitRadius:24,pointHoverRadius:6},
      {label:'Spending',data:keys.map(key=>D.monthly[key].spending),borderColor:loss,backgroundColor:loss,tension:.3,pointRadius:3,pointHitRadius:24,pointHoverRadius:6},
      {type:'bar',label:'Surplus',data:keys.map(key=>D.monthly[key].surplus),borderColor:accent,backgroundColor:NFChart.color('accent',.45),borderWidth:1,borderRadius:4}
    ]},options:{...common,interaction:{mode:'index',axis:'x',intersect:false},plugins:{...common.plugins,tooltip:{mode:'index',intersect:false}}}});
  }

  function renderSpending(){
    // Colours follow rank by amount (ties by name): the eight largest categories
    // take chart slots 1-8 in order and every smaller one shares the neutral
    // "other" slot, so a colour is never reused for a different category.
    const rows=viewData.categories.filter(row=>row.kind==='expense'&&row.actual>0).sort((a,b)=>b.actual-a.actual||a.category.localeCompare(b.category));
    const total=rows.reduce((sum,row)=>sum+row.actual,0),colors=rows.map((_row,index)=>NFChart.categorical(index));
    // A doughnut can't draw negative slices, so categories whose refunds exceed
    // their charges are left out of the chart and listed separately; the header
    // nets them back so it ties to the Spending card.
    const creditRows=viewData.categories.filter(row=>row.kind==='expense'&&row.actual<0).sort((a,b)=>a.actual-b.actual);
    const credits=creditRows.reduce((sum,row)=>sum+row.actual,0);
    $('spend-total').textContent=credits<0?`${moneyText(total)} gross · ${moneyText(credits)} net credits = ${moneyText(total+credits)}`:money(total);
    const legendItem=(row,index,share)=>`<button type="button" class="legend-item" data-drill-category="${escapeHtml(row.category)}"><span class="legend-swatch${index<0?' credit':''}" data-swatch="${index}"></span><span>${escapeHtml(row.category)}</span><span class="legend-value">${money(row.actual)}</span><span class="legend-share">${share}</span></button>`;
    $('spending-legend').innerHTML=(rows.map((row,index)=>legendItem(row,index,total?`${(row.actual/total*100).toFixed(0)}%`:'')).join('')||'<div class="empty">No positive spending this period. Post expenses in Journal to see them here.</div>')
      +creditRows.map(row=>legendItem(row,-1,'')).join('');
    $('spending-legend').querySelectorAll('[data-swatch]').forEach(el=>{const index=+el.dataset.swatch;if(index>=0)el.style.setProperty('--swatch',colors[index])});
    chart('spending-chart',{type:'doughnut',data:{labels:rows.map(row=>row.category),datasets:[{data:rows.map(row=>row.actual),backgroundColor:colors}]},options:{responsive:true,maintainAspectRatio:false,cutout:'62%',onClick:(_event,elements)=>{if(elements.length)openCategoryDrill(rows[elements[0].index].category,activeKeys)},plugins:{legend:{display:false},tooltip:{callbacks:{label:context=>{const share=total?context.parsed/total*100:0;return `${context.label}: ${money(context.parsed)} (${share.toFixed(1)}%)`}}}}}});
  }

  function categoryLegendLabels(chartInstance){
    return Chart.defaults.plugins.legend.labels.generateLabels(chartInstance).map(item=>item.datasetIndex===0
      ?{...item,fillStyle:NFChart.color('accent'),strokeStyle:NFChart.color('accent')}
      :item);
  }

  function renderCategories(){
    if(!viewData)return;
    const common=commonOptions();
    const matchesKind=row=>kind==='income'?(row.kind==='income'||row.kind==='investment'):row.kind===kind;
    const rows=viewData.categories.filter(row=>matchesKind(row)&&Math.abs(row.actual)+Math.abs(row.budget||0)>0);
    const yoy=mode==='yoy',priorYear=String(+period.slice(0,4)-1),currentYear=period.slice(0,4),yoySuffix=yoyBasis==='ytd'?' YTD':'';
    const priorByName=comparisonData?Object.fromEntries(comparisonData.categories.map(row=>[row.category,row])):{};
    const shownRows=yoy?viewData.categories.filter(row=>matchesKind(row)&&(Math.abs(row.actual)+Math.abs(priorByName[row.category]?.actual||0)>0)):rows;
    const sortedRows=shownRows.map(row=>{
      const compare=yoy?(priorByName[row.category]?.actual??0):row.budget;
      const delta=yoy?(kind==='income'?row.actual-compare:compare-row.actual):row.variance;
      return {row,compare,delta,ratio:Number.isFinite(compare)&&compare>0?row.actual/compare:0};
    }).sort((a,b)=>{
      const value=item=>categorySort==='actual'?item.row.actual:item[categorySort];
      let result=categorySort==='category'?a.row.category.localeCompare(b.row.category):(value(a)??0)-(value(b)??0);
      if(!result)result=a.row.category.localeCompare(b.row.category);
      return categorySortDirection==='asc'?result:-result;
    });
    $('category-title').textContent=yoy?(yoyBasis==='ytd'?'Category YTD year over year':'Category monthly year over year'):(kind==='income'?'Income sources: budget vs actual':'Budget vs actual');
    $('category-note').textContent=yoy?'Positive change is favourable':(kind==='income'?'Investment gain / loss is unbudgeted':'Positive variance is favourable');
    $('detail-current').textContent=yoy?currentYear+yoySuffix:'Actual';$('detail-compare').textContent=yoy?priorYear+yoySuffix:'Budget';$('detail-delta').textContent=yoy?'Change':'Variance';$('detail-of').textContent=yoy?`Of ${priorYear}${yoySuffix}`:'Of budget';
    document.querySelectorAll('#view-budget [data-detail-sort]').forEach(button=>button.closest('th').setAttribute('aria-sort',button.dataset.detailSort===categorySort?(categorySortDirection==='asc'?'ascending':'descending'):'none'));
    chart('category-chart',{
      type:'bar',
      data:{
        labels:sortedRows.map(item=>item.row.kind==='investment'?'Investment gain / loss':item.row.category),
        datasets:[
          {label:yoy?currentYear+yoySuffix:'Actual',data:sortedRows.map(item=>item.row.actual),backgroundColor:context=>{
            const item=sortedRows[context.dataIndex];
            return item?.row.kind==='investment'?NFChart.color(item.row.actual>=0?'gain':'loss'):NFChart.color('accent');
          },borderRadius:4},
          {label:yoy?priorYear+yoySuffix:'Budget',data:sortedRows.map(item=>yoy?(priorByName[item.row.category]?.actual??null):item.compare),backgroundColor:NFChart.color('prior'),borderRadius:4}
        ]
      },
      options:{
        ...common,indexAxis:'y',
        onClick:(_event,elements)=>{
          if(!elements.length)return;
          const point=elements[0],item=sortedRows[point.index];
          if(point.datasetIndex===0)openCategoryDrill(item.row.category,activeKeys);
          else if(yoy&&comparisonKeys.length)openCategoryDrill(item.row.category,comparisonKeys);
        },
        plugins:{...common.plugins,legend:{...common.plugins.legend,labels:{...common.plugins.legend.labels,generateLabels:categoryLegendLabels}}},
        scales:{
          x:{ticks:{callback:value=>moneyText(value)}},
          y:{grid:{display:false}}
        }
      }
    });
    $('category-body').innerHTML=sortedRows.map(({row,compare,delta,ratio})=>{
      const investment=row.kind==='investment',hasComparison=yoy?Boolean(comparisonData):compare!=null;
      const label=investment?'Investment gain / loss':row.category;
      const info=investment?'<span class="info-badge" title="Month-end portfolio reconciliation result. Excluded from operating income, surplus, and savings rate." aria-label="Investment gain or loss methodology">i</span>':'';
      const progressClass=hasComparison?(delta>0?'positive':delta<0?'negative':''):'';
      const progress=investment?'':`<div class="progress"><span class="${progressClass}" data-ratio="${Math.min(100,Math.max(0,ratio*100))}"></span></div>`;
      const actualClass=investment?(row.actual>=0?'nf-gain':'nf-loss'):'';
      const current=`<button type="button" class="drill-link" data-drill-category="${escapeHtml(row.category)}" data-drill-period="current">${money(row.actual)}</button>`;
      const compared=yoy&&hasComparison?`<button type="button" class="drill-link" data-drill-category="${escapeHtml(row.category)}" data-drill-period="comparison">${money(compare)}</button>`:(hasComparison?money(compare):'—');
      return `<tr class="${investment?'investment-row':''}"><th scope="row"><button type="button" class="drill-link" data-drill-category="${escapeHtml(row.category)}" data-drill-period="current">${escapeHtml(label)}</button>${info}</th><td class="right num ${actualClass}">${current}</td><td class="right num">${compared}</td><td class="right num ${hasComparison?color(delta):''}">${hasComparison?signed(delta):'—'}</td><td class="of-budget">${progress}</td></tr>`;
    }).join('')||'<tr><td colspan="5" class="empty">No activity for this view. Pick another month or view, or post transactions in Journal.</td></tr>';
    $('category-body').querySelectorAll('[data-ratio]').forEach(el=>el.style.setProperty('--ratio',el.dataset.ratio));
  }

  function renderBalance(){
    const common=commonOptions();
    const end=activeKeys[activeKeys.length-1],B=D.balances[end];
    $('balance-date').textContent='As at '+MONTHS[+end.slice(5)-1]+' '+end.slice(0,4);
    $('asset-total').textContent=cents(B.total_assets);$('liability-total').textContent=cents(B.total_liabilities);
    const rows=items=>items.filter(item=>Math.abs(item.balance)>.005).sort((a,b)=>b.balance-a.balance).map(item=>`<div class="account-row"><button type="button" class="drill-link" data-drill-account="${escapeHtml(item.account)}">${escapeHtml(item.account)}</button><strong>${cents(item.balance)}</strong></div>`).join('')||'<div class="empty">No balances</div>';
    $('assets').innerHTML=rows(B.assets);$('liabilities').innerHTML=rows(B.liabilities);
    const keys=D.periods.filter(key=>key<=end),step=Math.max(1,Math.floor(keys.length/60)),shown=keys.filter((_,index)=>index%step===0||index===keys.length-1);
    chart('networth-chart',{type:'line',data:{labels:shown,datasets:[{label:'Net worth',data:shown.map(key=>D.balances[key].net_worth),borderColor:NFChart.color('accent'),backgroundColor:NFChart.color('accent',.12),fill:true,tension:.25,pointRadius:0,pointHitRadius:24,pointHoverRadius:5}]},options:{...common,interaction:{mode:'index',axis:'x',intersect:false},plugins:{...common.plugins,legend:{display:false},tooltip:{mode:'index',intersect:false}}}});
  }

  function escapeHtml(value){return String(value).replace(/[&<>"']/g,char=>({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#039;'}[char]))}

  function monthRange(keys){
    if(!keys.length)return null;
    const first=keys[0],last=keys[keys.length-1],[year,month]=last.split('-').map(Number);
    const lastDay=new Date(Date.UTC(year,month,0)).getUTCDate();
    return {start:`${first}-01`,end:`${last}-${String(lastDay).padStart(2,'0')}`};
  }

  function periodLabel(keys){
    const range=monthRange(keys);
    if(!range)return '';
    return range.start.slice(0,7)===range.end.slice(0,7)?range.start.slice(0,7):`${range.start.slice(0,7)} to ${range.end.slice(0,7)}`;
  }

  function openCategoryDrill(category,keys){
    openDrill({title:category,category,keys});
  }

  function openDrill({title,keys,category='',account='',kind=''}){
    const range=monthRange(keys);
    if(!range)return;
    drill={...drill,title,start:range.start,end:range.end,category,account,kind,q:'',offset:0,total:0,totalImpact:null};
    txEdit=null;
    $('tx-title').textContent=title;
    $('tx-start').value=drill.start;$('tx-end').value=drill.end;$('tx-search').value='';
    $('tx-category').value=category||(kind?`__${kind}`:'');
    $('tx-account').value=account;
    if(!drillIsOpen())drillTrigger=document.activeElement;
    // Unhide first so the slide-in transition has a starting frame.
    $('tx-drawer').hidden=false;void $('tx-drawer').offsetWidth;
    $('tx-backdrop').classList.add('open');$('tx-drawer').classList.add('open');
    document.body.style.overflow='hidden';
    $('tx-close').focus();
    loadDrill();
  }

  function closeDrill(){
    txEdit=null;
    $('tx-backdrop').classList.remove('open');$('tx-drawer').classList.remove('open');
    document.body.style.overflow='';
    setTimeout(()=>{if(!drillIsOpen())$('tx-drawer').hidden=true},250);
    // Hand focus back to whatever opened the sheet, if it is still on the page.
    if(drillTrigger&&document.contains(drillTrigger))drillTrigger.focus();
    drillTrigger=null;
  }

  function drillIsOpen(){return $('tx-drawer').classList.contains('open')}

  async function loadDrill(){
    const sequence=++drill.request;
    $('tx-error').textContent='';
    $('tx-body').innerHTML='<tr><td colspan="8" class="empty">Loading transactions…</td></tr>';
    const params=new URLSearchParams({start:drill.start,end:drill.end,limit:String(TX_PAGE_SIZE),offset:String(drill.offset)});
    if(drill.category)params.set('category',drill.category);
    if(drill.account)params.set('account',drill.account);
    if(drill.kind)params.set('kind',drill.kind);
    if(drill.q)params.set('q',drill.q);
    try{
      const response=await fetch('/api/budget/transactions?'+params);
      const data=await response.json();
      if(!response.ok)throw new Error(data.error||'Couldn\'t load transactions. Try again.');
      if(sequence!==drill.request)return;
      drill.total=data.total;
      drill.totalImpact=data.total_impact;
      renderDrill(data.items);
    }catch(error){
      if(sequence!==drill.request)return;
      $('tx-error').textContent=error.message;
      $('tx-body').innerHTML='<tr><td colspan="8" class="empty">Transactions unavailable</td></tr>';
    }
  }

  // Text box + datalist (drawn by combobox.js) so the suggestions narrow as
  // the user types. The box starts with the row's own name, even one the
  // Ledger doesn't list (a hand-typed Excel row), so opening the form doesn't
  // silently change it.
  function accountInput(cls,value){
    return `<input type="text" class="${cls}" data-combo="tx-account-list" autocomplete="off" placeholder="Type to search accounts" value="${escapeHtml(value||'')}">`;
  }

  function drillRowHtml(row){
    if(!txEdit||txEdit.row_number!==row.row_number){
      return `<tr><td>${row.row_number}</td><td>${escapeHtml(row.date)}</td><td>${escapeHtml(row.debit)}</td><td>${escapeHtml(row.credit)}</td><td class="right num">${cents(row.amount)}</td><td class="right num">${signedCents(row.impact_cad)}</td><td class="tx-note" title="${escapeHtml(row.note)}">${escapeHtml(row.note)||'—'}</td><td><button type="button" class="nf-btn nf-btn--sm tx-action" data-tx-edit="${row.row_number}">Edit</button></td></tr>`;
    }
    const hint=txEdit.is_formula?'<tr><td colspan="8" class="tx-hint">This line sums multiple imported transactions — saving replaces it with a single fixed amount.</td></tr>':'';
    return `<tr class="tx-edit"><td>${row.row_number}</td>
      <td><input type="date" class="tx-edit-date" value="${escapeHtml(txEdit.posting_date||'')}"></td>
      <td>${accountInput('tx-edit-debit',txEdit.debit)}</td>
      <td>${accountInput('tx-edit-credit',txEdit.credit)}<datalist id="tx-account-list">${txAccounts.map(name=>`<option value="${escapeHtml(name)}">`).join('')}</datalist></td>
      <td class="right num"><input type="number" step="0.01" class="tx-edit-amount" value="${txEdit.amount??''}"></td>
      <td></td>
      <td class="tx-note"><input type="text" class="tx-edit-note" value="${escapeHtml(txEdit.note||'')}"></td>
      <td><div class="tx-edit-actions"><button type="button" class="nf-btn nf-btn--sm nf-btn--primary tx-action" data-tx-save>Save</button><button type="button" class="nf-btn nf-btn--sm tx-action" data-tx-cancel>Cancel</button><button type="button" class="nf-btn nf-btn--sm nf-btn--danger nf-hold tx-action" data-tx-delete data-hold="delete" title="Hold to delete, or press twice">Delete</button></div></td>
    </tr>${hint}`;
  }

  function renderDrill(items){
    drillItems=items;
    const totalImpact=items.reduce((sum,row)=>sum+row.impact_cad,0);
    // The total covers every matching row, so it ties to the figure that
    // opened the drawer; the page sum is shown only when rows run past a page.
    const matched=Number.isFinite(drill.totalImpact)?drill.totalImpact:totalImpact;
    const pageNote=drill.total>items.length?` · ${centsText(totalImpact)} on this page`:'';
    $('tx-summary').textContent=`${periodLabel([drill.start.slice(0,7),drill.end.slice(0,7)])} · ${drill.total} matching row${drill.total===1?'':'s'} · ${centsText(matched)} in all${pageNote}`;
    $('tx-body').innerHTML=items.map(drillRowHtml).join('')||'<tr><td colspan="8" class="empty">No transactions match these filters</td></tr>';
    const first=drill.total?drill.offset+1:0,last=Math.min(drill.offset+TX_PAGE_SIZE,drill.total);
    $('tx-page-summary').textContent=`Showing ${first}–${last} of ${drill.total}`;
    $('tx-prev').disabled=drill.offset===0;
    $('tx-next').disabled=drill.offset+TX_PAGE_SIZE>=drill.total;
  }

  function populateDrillFilters(){
    const categories=D.monthly[D.latest_period].categories.map(row=>row.category).sort();
    $('tx-category').innerHTML=['<option value="">All categories</option>','<option value="__expense">All expenses</option>','<option value="__income">All operating income</option>','<option value="__operating">Operating income and spending</option>','<option value="__investment">Investment gain / loss</option>',...categories.map(value=>`<option value="${escapeHtml(value)}">${escapeHtml(value)}</option>`)].join('');
    const balance=D.balances[D.latest_period],accounts=[...balance.assets,...balance.liabilities].map(row=>row.account).sort();
    $('tx-filter-account-list').innerHTML=accounts.map(value=>`<option value="${escapeHtml(value)}">`).join('');
  }

  async function requestJson(url,options){
    const response=await fetch(url,options);
    const data=await response.json().catch(()=>({}));
    if(!response.ok)throw new Error(data.error||`Request failed (${response.status})`);
    return data;
  }

  async function startEdit(rowNumber){
    $('tx-error').textContent='';
    try{
      const [row,accounts]=await Promise.all([
        requestJson('/api/journal/row?row='+rowNumber),
        txAccounts?Promise.resolve(null):requestJson('/api/accounts'),
      ]);
      if(accounts)txAccounts=accounts.accounts;
      txEdit=row;
      renderDrill(drillItems);
      const input=$('tx-body').querySelector('.tx-edit-date');
      if(input)input.focus();
    }catch(error){$('tx-error').textContent=error.message}
  }

  function cancelEdit(){
    txEdit=null;
    renderDrill(drillItems);
  }

  // Save and Delete share one write path, mirroring the Journal tab: a row is
  // never removed (that would shift every later row), so Delete saves amount 0
  // with the note tagged. Any Journal row may be edited, not only app-posted ones.
  async function saveEdit(fields){
    if(txSaving||!txEdit)return;
    if(!fields.posting_date){$('tx-error').textContent='Enter a date.';return}
    if(!Number.isFinite(fields.amount)){$('tx-error').textContent='Enter a valid amount.';return}
    const original=txEdit;
    const unknown=[[fields.debit,original.debit],[fields.credit,original.credit]].find(([value,was])=>value!==was&&!txAccounts.includes(value));
    if(unknown){$('tx-error').textContent=`"${unknown[0]}" is not an account in the Ledger.`;return}
    txSaving=true;
    $('tx-body').querySelectorAll('.tx-edit button').forEach(button=>{button.disabled=true});
    let error='';
    try{
      await requestJson('/api/journal/row',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({
        row_number:original.row_number,...fields,any_row:true,
        expected:{posting_date:original.posting_date,debit:original.debit,credit:original.credit,amount:original.amount,note:original.note},
      })});
    }catch(e){error=e.message}
    txSaving=false;
    txEdit=null;
    await refreshAfterEdit();
    if(error)$('tx-error').textContent=error;
  }

  function editFields(){
    const row=$('tx-body').querySelector('.tx-edit');
    return {
      posting_date:row.querySelector('.tx-edit-date').value,
      debit:row.querySelector('.tx-edit-debit').value,
      credit:row.querySelector('.tx-edit-credit').value,
      amount:parseFloat(row.querySelector('.tx-edit-amount').value),
      note:row.querySelector('.tx-edit-note').value,
    };
  }

  // The edit can move totals, months, or categories, so refresh the dashboard
  // too -- keeping the selected period/mode -- before reloading the drawer.
  async function refreshAfterEdit(){
    try{
      D=await requestJson('/api/budget/payload');
      if(!D.monthly[period]){period=D.latest_period;$('period').value=period}
      setPeriodBounds();
      $('asof').textContent=`Journal through ${D.latest_transaction_date} · ${D.workbook}`;
      populateDrillFilters();
      $('tx-category').value=drill.category||(drill.kind?`__${drill.kind}`:'');
      $('tx-account').value=drill.account;
      render();
    }catch(error){$('tx-error').textContent=error.message}
    await loadDrill();
  }

  function setPeriodBounds(){
    const first=D.periods[0],last=D.periods[D.periods.length-1];
    ['period','custom-start','custom-end'].forEach(id=>{$(id).min=first;$(id).max=last});
  }

  function wire(){
    $('period').addEventListener('change',()=>{if(D.monthly[$('period').value]){period=$('period').value;render()}});
    $('custom-start').addEventListener('change',render);
    $('custom-end').addEventListener('change',render);
    $('report-asof-follow').addEventListener('click',()=>{applyAsOf();render();$('period').focus()});
    document.querySelectorAll('#view-budget [data-mode]').forEach(button=>button.addEventListener('click',()=>{
      mode=button.dataset.mode;
      document.querySelectorAll('#view-budget [data-mode]').forEach(x=>x.classList.toggle('active',x===button));
      $('custom-controls').classList.toggle('visible',mode==='custom');
      $('yoy-controls').classList.toggle('visible',mode==='yoy');
      $('period-control').hidden=mode==='custom';
      render();
    }));
    document.querySelectorAll('#view-budget [data-yoy-basis]').forEach(button=>button.addEventListener('click',()=>{
      yoyBasis=button.dataset.yoyBasis;
      document.querySelectorAll('#view-budget [data-yoy-basis]').forEach(x=>x.classList.toggle('active',x===button));
      render();
    }));
    document.querySelectorAll('#view-budget [data-kind]').forEach(button=>button.addEventListener('click',()=>{
      kind=button.dataset.kind;
      document.querySelectorAll('#view-budget [data-kind]').forEach(x=>x.classList.toggle('active',x===button));
      renderCategories();
    }));
    document.querySelectorAll('#view-budget [data-detail-sort]').forEach(button=>button.addEventListener('click',()=>{
      const nextSort=button.dataset.detailSort;
      categorySortDirection=categorySort===nextSort?(categorySortDirection==='asc'?'desc':'asc'):(nextSort==='category'?'asc':'desc');
      categorySort=nextSort;
      renderCategories();
    }));
    $('income-drill').addEventListener('click',event=>openDrill({title:'Operating income',kind:'income',keys:mode==='yoy'&&event.target.id==='income-cmp'?comparisonKeys:activeKeys}));
    $('investment-income-drill').addEventListener('click',event=>openDrill({title:'Investment gain / loss',kind:'investment',keys:mode==='yoy'&&event.target.id==='investment-income-cmp'?comparisonKeys:activeKeys}));
    $('surplus-drill').addEventListener('click',event=>openDrill({title:'Operating surplus / deficit',kind:'operating',keys:mode==='yoy'&&event.target.id==='surplus-cmp'?comparisonKeys:activeKeys}));
    $('spending-drill').addEventListener('click',event=>openDrill({title:'Spending',kind:'expense',keys:mode==='yoy'&&event.target.id==='spending-cmp'?comparisonKeys:activeKeys}));
    $('view-budget').addEventListener('click',event=>{
      const categoryButton=event.target.closest('[data-drill-category]');
      if(categoryButton){
        const keys=categoryButton.dataset.drillPeriod==='comparison'?comparisonKeys:activeKeys;
        openCategoryDrill(categoryButton.dataset.drillCategory,keys);
        return;
      }
      const accountButton=event.target.closest('[data-drill-account]');
      if(accountButton){
        const end=activeKeys[activeKeys.length-1],keys=D.periods.filter(key=>key<=end);
        openDrill({title:accountButton.dataset.drillAccount,account:accountButton.dataset.drillAccount,keys});
      }
    });
    $('tx-close').addEventListener('click',closeDrill);
    $('tx-backdrop').addEventListener('click',event=>{if(event.target===$('tx-backdrop'))closeDrill()});
    document.addEventListener('keydown',event=>{
      if(event.key!=='Escape'||!drillIsOpen())return;
      if(txEdit){if(!txSaving)cancelEdit()}else closeDrill();
    });
    $('tx-body').addEventListener('click',event=>{
      const editButton=event.target.closest('[data-tx-edit]');
      if(editButton){if(!txSaving)startEdit(+editButton.dataset.txEdit);return}
      if(event.target.closest('[data-tx-cancel]')){cancelEdit();return}
      if(event.target.closest('[data-tx-save]')){saveEdit(editFields());return}
    });
    // Delete is hold-to-confirm (hold-confirm.js): it fires 'hold-confirm',
    // not 'click'. The row stays in the Journal with amount 0 so later rows
    // keep their positions.
    $('tx-body').addEventListener('hold-confirm',event=>{
      if(!event.target.closest('[data-tx-delete]')||!txEdit||txSaving)return;
      const note=txEdit.note||'';
      saveEdit({
        posting_date:txEdit.posting_date,debit:txEdit.debit,credit:txEdit.credit,
        amount:0,note:note.startsWith('[deleted]')?note:`[deleted] ${note}`.trim(),
      });
    });
    for(const id of ['tx-start','tx-end'])$(id).addEventListener('change',()=>{drill[id==='tx-start'?'start':'end']=$(id).value;drill.offset=0;loadDrill()});
    $('tx-category').addEventListener('change',event=>{
      const value=event.target.value;
      drill.category=value.startsWith('__')?'':value;drill.kind=value.startsWith('__')?value.slice(2):'';
      if(value){drill.account='';$('tx-account').value=''}
      drill.offset=0;loadDrill();
    });
    $('tx-account').addEventListener('change',event=>{
      // Empty means all accounts; half-typed text reverts rather than filtering to nothing.
      const value=event.target.value.trim();
      if(value&&!Array.from($('tx-filter-account-list').options,option=>option.value).includes(value)){event.target.value=drill.account;return}
      drill.account=value;
      if(drill.account){drill.category='';drill.kind='';$('tx-category').value=''}
      drill.offset=0;loadDrill();
    });
    $('tx-search').addEventListener('input',event=>{
      drill.q=event.target.value.trim();drill.offset=0;clearTimeout(drillSearchTimer);drillSearchTimer=setTimeout(loadDrill,250);
    });
    $('tx-prev').addEventListener('click',()=>{drill.offset=Math.max(0,drill.offset-TX_PAGE_SIZE);loadDrill()});
    $('tx-next').addEventListener('click',()=>{drill.offset+=TX_PAGE_SIZE;loadDrill()});
  }

  async function init(){
    const res=await fetch('/api/budget/payload');
    if(!res.ok){const err=await res.json().catch(()=>({}));$('asof').textContent='Couldn\'t load budget data: '+(err.error||res.status);return}
    D=await res.json();
    setPeriodBounds();
    applyAsOf();
    populateDrillFilters();
    if(!wired){wire();wired=true}
    $('asof').textContent=`Journal through ${D.latest_transaction_date} · ${D.workbook}`;
    $('footer').textContent=`Generated ${new Date(D.generated_at).toLocaleString()}. Values use the formulas Excel last cached.`;
    render();
  }

  return {init};
})();
