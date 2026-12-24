'use strict';

// Local-only extension to the original authenticated desk. It never reads an
// external chart. Quotes, evidence and private acknowledgements stay separate.
window.goalDesk = (() => {
  const mount=document.createElement('div');
  mount.id='g1';
  // Keep the iframe connected during quote polling, filters and sorting.
  // Reparenting a live frame would reset TradingView's zoom and tools.
  const before=document.createElement('div'), after=document.createElement('div');
  const columns=document.createElement('div'), side=document.createElement('div');
  const card=document.createElement('section');
  columns.className='g-columns g-pair';
  card.className='g-quote g-chart';
  card.innerHTML='<div class="g-line g-chart-head"></div><div class="g-tv"></div><div class="g-chart-data"></div>';
  const tv=card.querySelector('.g-tv');
  const stream=document.createElement('div');
  stream.className='m-view';stream.hidden=true;card.prepend(stream);
  const isMorning=()=>!!window.morning?.active();
  columns.append(side,card);
  mount.append(before,columns,after);
  document.getElementById('workspace').before(mount);
  const g=()=>board.g1, q=()=>g().quotes;
  const money=(n,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:d,minimumFractionDigits:d}):'—';
  const signed=n=>Number.isFinite(n)?(n>0?'+':'')+money(n):'—';
  const pct=n=>Number.isFinite(n)?signed(n)+'%':'—';
  const num=n=>Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:6}):'—';
  const tone=n=>Number.isFinite(n)?n>0?'g-up':n<0?'g-down':'':'';
  const stamp=t=>t?new Date(t).toISOString().slice(0,16).replace('T',' ')+' UTC':'尚未检查';
  const localDate=(add=0)=>dateLocal(Date.now()+86400000*add).slice(0,10);
  const name=s=>({'NASDAQ:MU':'美光','NASDAQ:NVDA':'英伟达','NASDAQ:AMD':'AMD','NASDAQ:QQQ':'纳指 100 ETF','NYSE:SPY':'标普 500 ETF','NASDAQ:SOXX':'半导体 ETF','OKX:BTC-USDT':'比特币','OKX:ETH-USDT':'以太坊'})[s]||s;
  const ticker=s=>s.split(':').pop();
  const state={watching:'等待条件',triggered:'需要复核',expired:'已到期',lot_closed:'批次已退出',cancelled:'已停止',stale:'行情滞后',gap:'缺行情',pending:'等待检查',wait:'继续等待',ack:'已确认',dismiss:'已忽略'};
  const quality={ok:'已收盘',stale:'滞后',error:'取数失败',pending:'待取数'};
  const kind={todo:'待办',review:'复核',earnings:'财报',macro:'宏观',event:'事件'};
  const conditions={touch_below:'最低价 ≤',touch_above:'最高价 ≥',close_above:'收盘价 >',close_below:'收盘价 <'};
  const periodName={'1d':'日线','1w':'周线','1mo':'月线'};
  const axes={conviction:'确定性 · 支持与反证',margin:'安全边际 · 保守估值',reward:'计划盈亏比 · 成本与损失',timing:'择时与持有期',exposure:'仓位管理 · 风险预算',alternative:'机会成本 · 对照方案'};
  const inactive=p=>['cancelled','expired','lot_closed'].includes(p.state);
  const shortcut=(key,label,attrs='',cls='link')=>'<button type="button" class="'+cls+'" data-g1="'+key+'" '+attrs+'>'+e(label)+'</button>';
  const go=(page,label)=>askButton('nav',label,'next','link',attr('key',page));
  const taskBy=id=>board.items.find(t=>t.task_id===id);
  const taskLink=(id,label='进入研究')=>taskBy(id)?askButton('record',label,'next','link',attr('id',id)):'';
  const headingLine=(text,extra='')=>'<div class="g-line"><h2>'+e(text)+'</h2>'+extra+'</div>';
  const section=(title,body,extra='')=>'<section class="g-section">'+headingLine(title,extra)+body+'</section>';
  const dim=txt=>'<p class="g-dim">'+e(txt)+'</p>';
  const metric=(label,val,v)=>'<div><small>'+e(label)+'</small><b class="'+tone(v)+'">'+e(val)+'</b></div>';
  const lines=(title,content,open=false)=>'<details class="g-fold" '+(open?'open':'')+'><summary>'+e(title)+'</summary>'+content+'</details>';
  const researchLabel=t=>t?.target?.question||t?.instrument||'';
  const alerts=()=>g().plan.triggers.filter(x=>!x.action&&!x.corrected&&g().plan.plans.some(p=>p.plan_id===x.plan_id&&!['cancelled','lot_closed'].includes(p.state)));
  const due=()=>g().agenda.items.filter(x=>!x.done&&x.due<=localDate());
  const pending=()=>(board.g4?g4Book.alerts().length:0)+(board.g3?window.g3Study.dueCount():0)+due().length+alerts().length+board.day.due.length+(board.day.brief?.items||[]).filter(x=>['review','due','gap'].includes(x.status)).length;
  let symbol='NASDAQ:MU',period='1d',filterMode='all',sortKey='default',timer,chartKey='',ownerKey='';
  const intervals={'1h':'60','1d':'D','1w':'W','1mo':'M'};
  function clearView(){
    mount.hidden=true;
    stream.replaceChildren();stream.hidden=true;window.morning?.clear();
    delete stream.dataset.context;
    before.replaceChildren();side.replaceChildren();after.replaceChildren();
    card.querySelector('.g-chart-head').replaceChildren();
    card.querySelector('.g-chart-data').replaceChildren();
    tv.replaceChildren();chartKey='';
  }
  let planFilter='',watchGroup='';
  function clearFilter(){planFilter='';window.g4Book?.clear();}
  function clear(){
    clearFilter();
    watchGroup='';
    clearTimeout(timer);
    clearView();
    ownerKey='';symbol='NASDAQ:MU';period='1d';filterMode='all';sortKey='default';
  }
  function chart(quote){
    const hourly=period==='1h'&&quote.hourly;
    const current=hourly||quote;
    const m=hourly?hourly.indicators:quote.indicators[period];
    const info=(hourly?hourly.bars:quote.periods[period]).at(-1);
    const choices=quote.hourly?{'1h':'小时',...periodName}:periodName;
    const controls=Object.entries(choices).map(([k,v])=>shortcut('period',v,attr('key',k)+' aria-pressed="'+(k===period)+'"','g-switch')).join('');
    card.querySelector('.g-chart-head').innerHTML='<h2>'+e(symbol)+'</h2><div class="g-buttons">'+controls+'</div>';
    showTV();
    const last=info?.ends_at.slice(0,hourly?16:10).replace('T',' ');
    const local=info?
      '<div class="g-line g-source"><span>本地'+choices[period]+(current.status==='ok'?'收盘':'上次收盘')+'　<b>'+money(info.close)+' '+e(quote.currency)+'</b>　<span class="'+tone(m.change_pct)+'">'+pct(m.change_pct)+'</span></span><span>'+e(last)+' UTC</span></div>'+
      '<div class="g-kpi">'+metric('MA20',money(m.sma20))+metric('EMA20',money(m.ema20))+metric('RSI 14',money(m.rsi14))+metric('MACD',money(m.macd),m.macd)+'</div>':
      dim('本地尚无完整周期，等待核对。');
    card.querySelector('.g-chart-data').innerHTML=local+
      (current.reason?dim(current.reason):'')+(hourly?dim('小时线仅供观察，个人提醒仍按日、周、月确认。'):'')+
      '<div class="g-buttons">'+shortcut('detail','指标与来源',attr('symbol',symbol))+
      askButton('hub-entity','个股研究','next','link',attr('symbol',symbol))+
      (board.g3?shortcut('plansFor','组合计划',attr('symbol',symbol)):shortcut('plan','＋ 设条件',attr('symbol',symbol)))+'</div>';
  }
  function showTV(){
    if(mount.hidden||columns.hidden||!board?.g1||independent||tv.hidden)return;
    const resolved=marketChart.resolve(symbol);
    if(!marketChart.permitted()||!navigator.onLine||!resolved){
      chartKey='';
      tv.innerHTML=dim(!resolved?'此标的尚无可用的 TradingView 图表。':
        !marketChart.permitted()?'离线模式 · 仅显示本地收盘数据。':'网络已断开，联网后将重新加载 TradingView。');
      return;
    }
    const url=marketChart.chartURL(resolved,intervals[period]);
    if(url===chartKey)return;
    chartKey=url;
    tv.innerHTML='<iframe title="TradingView · '+e(resolved)+'" referrerpolicy="no-referrer" sandbox="allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox" allowfullscreen src="'+e(url)+'"></iframe>'+
      '<div class="g-line"><a class="link" rel="noopener noreferrer" target="_blank" href="https://www.tradingview.com/chart/?symbol='+encodeURIComponent(resolved)+'" aria-label="在 TradingView 打开">TradingView ↗</a>'+
      '<small>行情可能延迟<span> · 画线不写入计划</span></small>'+shortcut('reloadChart','重新加载')+'</div>';
  }
  new MutationObserver(showTV).observe(document.documentElement,{attributes:true,attributeFilter:['data-paper-theme']});
  window.addEventListener('online',showTV);
  window.addEventListener('offline',showTV);
  function strip(){
    return '<div class="g-tape">'+['NYSE:SPY','NASDAQ:QQQ','NASDAQ:SOXX','OKX:BTC-USDT'].map(sym=>{
      const row=q()[sym];
      if(!row)return '';
      const val=row.status==='ok'?pct(row.change_pct):quality[row.status];
      return shortcut('pick',ticker(sym)+'   '+val,attr('symbol',sym)+' aria-pressed="'+(sym===symbol)+'"','g-market '+(row.status==='ok'?tone(row.change_pct):''));
    }).join('')+'</div>';
  }
  function compare(a,b) {
    if(sortKey==='default')return 0;
    const val=s=>q()[s]?.status==='ok'?q()[s].change_pct:null;
    return val(a)==null?(val(b)==null?0:1):val(b)==null?-1:(val(b)-val(a))*(sortKey==='asc'?-1:1);
  }
  function tracked(){
    const positions=g().book.positions.filter(r=>!r.is_cash),held=positions.map(r=>r.instrument);
    const groups=[...new Set(board.watchlist.map(w=>w.group_name))];
    if(!groups.includes(watchGroup))watchGroup='';
    const grouped=board.g3&&filterMode==='watch';
    const watches=new Map(board.watchlist.map(w=>[board.g3?workspace.norm(w.instrument):w.instrument,w]));
    const watch=[...watches.keys()].filter(s=>!grouped||!watchGroup||watches.get(s).group_name===watchGroup);
    const items=Array.from(new Set(filterMode==='held'?held:filterMode==='watch'?watch:[...held,...watch])).sort(compare);
    const buttons=[['all','全部'],['held','持仓'],['watch','自选']].map(([k,label])=>shortcut('filter',label,attr('key',k)+' aria-pressed="'+(filterMode===k)+'"','g-switch')).join('');
    const groupFilter=grouped&&groups.length?'<select id="g-watch-group" aria-label="自选分组"><option value="">全部分组</option>'+
      groups.map(group=>'<option value="'+e(group)+'"'+(group===watchGroup?' selected':'')+'>'+e(group)+'</option>').join('')+'</select>':'';
    if(isMorning()){
      symbol=morning.selection(symbol,items);
      const add=askButton('watch','添加自选','plus','m-add','aria-label="添加自选" '+(grouped?attr('group',watchGroup):''));
      return morning.holdings(items,held,watches,filterMode,groupFilter,buttons,
        shortcut('sort','涨跌 '+(sortKey==='asc'?'↑':sortKey==='desc'?'↓':'↕'),'', 'm-sort'),add,positions);
    }
    const rows=items.map(sym=>{
      const quote=q()[sym],open=held.includes(sym),fresh=quote?.status==='ok';
      const same=g().plan.plans.filter(p=>p.instrument===sym&&!inactive(p));
      const gap=same.filter(p=>Number.isFinite(p.distance_pct)).sort((a,b)=>Math.abs(a.distance_pct)-Math.abs(b.distance_pct))[0];
      const w=watches.get(sym);
      const label=board.g3?w?.label||name(sym):quote?name(sym):'行情未覆盖';
      const row='<button class="g-watch" data-g1="'+(quote?'pick':'uncovered')+'" '+attr('symbol',sym)+' aria-pressed="'+(sym===symbol)+'"><span><b>'+e(ticker(sym))+'</b><small>'+e((open?'持仓':'自选')+' · '+label)+'</small></span><span><b>'+money(quote?.price)+'</b><small class="'+(fresh?tone(quote.change_pct):'')+'">'+e(fresh?pct(quote.change_pct):quality[quote?.status]||'未配置')+'</small></span><span>'+e(same.some(p=>p.state==='triggered')?'待复核':gap?pct(gap.distance_pct):same.length?'待核':'—')+'</span></button>';
      if(!board.g3)return row;
      const tools=askButton('hub-entity','个股研究','','link',attr('symbol',sym))+
        (w?askButton('watch','编辑','','link',attr('symbol',w.instrument))+askButton('unwatch','移出','','link',attr('symbol',w.instrument)):'');
      return '<div class="g-track">'+row+'<div class="g-line"><small>'+e(sym)+(w?' · '+e(w.group_name):'')+'</small><div class="g-buttons">'+tools+'</div></div></div>';
    }).join('');
    return headingLine('持仓与自选',askButton('watch','添加自选','plus','link',grouped?attr('group',watchGroup):''))+
    '<div class="g-line g-controls"><div class="g-buttons">'+buttons+'</div>'+shortcut('sort',sortKey==='asc'?'涨跌 ↑':sortKey==='desc'?'涨跌 ↓':'按涨跌排序')+'</div>'+
    groupFilter+
    '<div class="g-watch g-sub"><span>标的</span><span>日收盘 / 涨跌</span><span>距条件</span></div>'+
    (board.g3?'<div class="g-tracks">'+(rows||dim('该分组暂无标的。'))+'</div>':rows||dim('该分组暂无标的。'))+
    dim('距离按目标价相对最近日收盘计算。多个计划取最近一条。');
  }
  function valueCards(){
    if(!g().book.totals.length)return dim('没有模拟持仓。前往组合记录仓位或添加自选观察。');
    return '<div class="g-totals">'+g().book.totals.map(t=>'<section><div class="g-line"><h3>'+e(t.currency)+' 组合</h3><small>'+(t.complete?'模拟持仓':'估值未覆盖')+'</small></div><div class="g-values">'+
      metric('市值含现金',money(t.market_value))+metric('当日估算',signed(t.daily_pnl),t.daily_pnl)+metric('当日变化',pct(t.daily_pct),t.daily_pct)+metric('浮动盈亏',signed(t.unrealized_pnl),t.unrealized_pnl)+'</div>'+
      (t.quantity_changed?dim('当日仓位有变，日收益待对账。'):'')+'</section>').join('')+'</div>';
  }
  function planName(p){return ticker(p.instrument)+' · '+periodName[p.period]+conditions[p.relation]+' '+p.threshold+' '+(p.currency||'')}
  function planLines(){
    const rows=g().plan.plans.filter(p=>!planFilter||p.instrument===planFilter);
    const item=p=>{
      const desc=Object.entries(axes).filter(([k])=>!board.g4||p.dimensions?.[k]).map(([k,axis])=>'<div><small>'+axis+'</small><p>'+e(p.dimensions?.[k]||'待研究')+'</p></div>').join('');
      const body='<div class="g-line"><h3>'+e(planName(p))+'</h3><b class="g-signal">'+e(state[p.state])+'</b></div>'+
        '<p>'+e(p.thesis)+'</p><small>'+e(p.lot||'观察计划')+'　·　至 '+stamp(p.expires_at)+'　·　距离 '+pct(p.distance_pct)+'</small>'+
        dim(p.reason)+lines('失效条件与决策依据','<p>失效条件　'+e(p.invalidation)+'</p><div class="g-axes">'+desc+'</div><small>设定于 '+stamp(p.created_at)+' · '+e(p.source||'行情未配置')+'</small>')+
        '<p>下一步　'+e(p.next_question)+'</p><div class="g-buttons">'+taskLink(p.task_id)+shortcut('todo','加到待办',attr('plan',p.plan_id))+
        (board.g4&&!inactive(p)?'<button type="button" data-p="fromPrice" '+attr('price',p.plan_id)+' class="p-link">记录这笔决定</button>':'')+
        (inactive(p)?'':shortcut('cancel','停止跟踪',attr('id',p.plan_id)))+'</div>';
      return '<div class="g-item">'+body+'</div>';
    };
    const old=rows.filter(inactive);
    const heading=planFilter?'交易计划 · '+planFilter:'交易计划';
    const actions=(planFilter?shortcut('showAll','全部计划'):'')+
      (Object.hasOwn(q(),planFilter||symbol)?shortcut('plan','＋ 新建计划',attr('symbol',planFilter||symbol),'btn primary'):'');
    return '<div id="g-plans">'+section(heading,rows.filter(p=>!inactive(p)).map(item).join('')+(old.length?lines('已结束的计划 · '+old.length,old.map(item).join('')):'')+
      (!rows.length?dim('创建研究事项后可设定监控条件。'):''),
      '<div class="g-buttons">'+actions+'</div>')+'</div>';
  }
  function triggers(){
    const filter=screen==='log'&&board.g3?planFilter:'';
    const all=g().plan.triggers.filter(t=>!filter||g().plan.plans.some(p=>p.plan_id===t.plan_id&&p.instrument===filter));
    const hot=alerts().filter(t=>all.includes(t));
    const row=t=>{
      const p=g().plan.plans.find(r=>r.plan_id===t.plan_id);
      const pending=hot.includes(t);
      const label=t.corrected?'源数据已更正，原命中无效':t.action?state[t.action]:pending?
        t.still_met==null?'曾触发，当前待核':t.still_met?'已触发，条件仍满足':'曾触发，现已离开条件区间':'历史触发';
      return '<div class="g-item"><div class="g-line"><h3>'+e(planName(p))+'</h3><b class="g-signal">'+e(label)+'</b></div>'+
        '<p>'+e(t.source)+' · '+e(({close:'收盘',high:'最高',low:'最低'})[t.field]||t.field)+' '+num(t.value)+'　·　'+e(t.lot||p.lot||'观察')+'</p>'+
        '<small>收盘 '+stamp(t.ends_at)+' · 收到 '+stamp(t.available_at)+' · 版本 '+e(t.revision)+'</small>'+(t.correction?dim('修订版本 '+t.correction.revision+' · '+num(t.correction.value)+' · '+stamp(t.correction.available_at)):'')+
        dim(t.note||p.next_question)+'<div class="g-buttons">'+taskLink(t.task_id)+
        (board.g3&&screen!=='log'?shortcut('reviewFor','去组合复核',attr('symbol',p.instrument)):
        pending?['ack','wait','dismiss'].map(k=>shortcut('resolve',state[k]==='已确认'?'确认':k==='wait'?'继续等待':'忽略本次',attr('id',t.trigger_id)+' '+attr('action',k),'btn')).join(''):'')+'</div></div>';
    };
    const rest=all.filter(t=>!hot.includes(t));
    const content=section(filter?'信号复核 · '+filter:'信号复核',hot.map(row).join('')+(!hot.length?dim(g().issue||'尚无待处理的触发。确认收盘后检查，不发送交易指令。'):'')+
      (rest.length?lines('处理记录与更正 · '+rest.length,rest.map(row).join('')):''),board.g3?shortcut('showAll','全部计划'):go('log','全部计划'));
    return board.g3?'<div id="g-review">'+content+'</div>':content;
  }
  function agenda(){
    const items=g().agenda.items, day=localDate();
    const item=a=>'<div class="g-task"><button class="g-check" type="button" data-g1="done" '+attr('id',a.item_id)+' aria-label="'+(a.done?'重新打开':'完成')+e(a.title)+'" aria-pressed="'+a.done+'">'+(a.done?'✓':'')+'</button><div><h3>'+e(a.title)+'</h3><small class="'+(a.due<day&&!a.done?'g-down':'')+'">'+e(kind[a.kind])+' · '+(a.due===day?'今天':a.due)+(a.due<day&&!a.done?' · 已到期':'')+'</small><div class="g-buttons">'+
      (a.task_id?taskLink(a.task_id):'')+(!a.done?shortcut('move','改期',attr('id',a.item_id)):'')+
      (a.history.length>1?shortcut('history','记录',attr('id',a.item_id)):'')+'</div></div></div>';
    const next=items.filter(a=>!a.done&&a.due>day), done=items.filter(a=>a.done);
    const timed=board.g3?window.g3Study.dueRows():'';
    return section('今日待办',((timed+due().map(item).join(''))||dim('今日待办已清。'))+
      (next.length?lines('稍后 · '+next.length,next.map(item).join('')):'')+
      (done.length?lines('已完成 · '+done.length,done.map(item).join('')):''),
      shortcut('todo','＋ 添加待办'));
  }
  function calendar(){
    const events=g().calendar.events.concat(g().agenda.items.filter(a=>!a.done&&a.kind!=='todo').map(a=>({...a,date:a.due,source:'本人记录',status:kind[a.kind]})))
      .sort((a,b)=>a.date.localeCompare(b.date));
    const item=a=>'<div class="g-date"><b>'+a.date+'</b><div><h3>'+e(a.title)+'</h3><small>'+e(a.status)+' · '+(a.url?'<a target="_blank" rel="noreferrer" href="'+e(a.url)+'">'+e(a.source)+' ↗</a> · '+e(a.timezone):e(a.source))+'</small></div>'+
      (a.url?shortcut('event','排入待办',attr('id',g().calendar.events.indexOf(a))):shortcut('move','改期',attr('id',a.item_id)))+'</div>';
    const changes=(g().calendar.history||[]).slice(-12).reverse();
    const prior=changes.length>1?lines('财报日期核查记录 · 最近 '+changes.length+' 版',changes.map(c=>dim(stamp(c.at)+' · '+Object.entries(c.rows).map(([s,x])=>s+' '+(({error:'检查失败',tba:'待公布',unknown:'未提供日期',past:'已过去'})[x]||x)).join('　'))).join('')):'';
    return section('事件日历',events.slice(0,3).map(item).join('')+(events.length>3?lines('全部后续事件',events.slice(3).map(item).join('')):'')+dim(g().calendar.status)+prior,shortcut('event','＋ 个人日程'));
  }
  const quoteRows=()=>Object.entries(q()).filter(([,row])=>row);
  const hint=(_symbol,values)=>'<div class="g-kpi">'+values.map(([label,val,v])=>metric(label,val,v)).join('')+'</div>';
  function indicators(sym){
    const x=q()[sym];
    const h=x.hourly;
    return (h?'<div class="g-item"><h3>小时线 · '+e(quality[h.status])+'</h3>'+dim(h.source+' · '+stamp(h.as_of)+' · '+h.count+' 根')+
      hint(sym,[['收盘',money(h.price)],['MA20',money(h.indicators.sma20)],['RSI14',money(h.indicators.rsi14)],['MACD',money(h.indicators.macd)]])+(h.reason?dim(h.reason):'')+'</div>':'')+
      Object.entries(periodName).map(([p,label])=>{
      const m=x.indicators[p],r=x.periods[p].at(-1);
      return '<div class="g-item"><div class="g-line"><h3>'+label+'</h3><small>'+e(stamp(r?.ends_at))+' · '+e(m.sample_count)+' 根连续样本</small></div>'+
        hint(sym,[['收盘',money(m.close)],['MA20',money(m.sma20)],['MA100',money(m.sma100)],['EMA20',money(m.ema20)],['RSI14',money(m.rsi14)],['MACD',money(m.macd)],['信号线',money(m.signal)],['柱值',money(m.histogram)],['成交量',num(m.volume)],['量比 20',money(m.volume_ratio)],['较 SPY / 点',signed(m.relative_spy_pct)],['较 SOXX / 点',signed(m.relative_soxx_pct)]])+'</div>';
    }).join('')+dim(x.source+' · '+x.currency+' · 成交量单位 '+x.volume_unit+' · '+x.adjustment)+
      dim('最近检查 '+stamp(x.checked_at)+'。只比较同一周期、同一收盘时点，价差用百分点。— 表示无可比数据。')+
      (x.reason?dim(x.reason):'');
  }
  function detailed(sym){
    modal(ticker(sym)+' · 本地指标',indicators(sym),'',null);
  }
  function positions(){
    if(board.g4)return g4Book.paint(planFilter)+(g4Book.focused()?'':triggers()+planLines());
    const b=g().book;
    const cells=b.positions.map(p=>{
      const quote=q()[p.instrument],qty=e(p.quantity);
      const actions=shortcut('position','编辑快照',attr('id',p.lot_id))+
        (quote?shortcut('plan','设条件',attr('symbol',p.instrument)+' '+attr('lot',p.lot_id)):'')+
        (p.is_cash?'':askButton('hub-entity','研究','next','link',attr('symbol',p.instrument)));
      return '<div class="g-item"><div class="g-line"><div><h3>'+e(p.label)+'　'+e(p.lot)+'</h3><small>'+e(p.instrument)+'　·　'+qty+' 单位　·　'+e(p.currency)+'　·　批次 #'+p.lot_id+'</small></div><div class="g-buttons">'+actions+'</div></div>'+
        hint(p.instrument,[['成本价',num(p.cost_price)],['日收盘',money(p.price)],['市值',money(p.market_value)],['同币种权重',money(p.weight_pct)+(p.weight_pct==null?'':'%')],['浮动盈亏',signed(p.unrealized_pnl),p.unrealized_pnl],['浮动收益率',pct(p.unrealized_pct),p.unrealized_pct],['当日估算',signed(p.daily_pnl),p.daily_pnl],['贡献 / 百分点',signed(p.contribution_pct),p.contribution_pct]])+
        '<small>申报 '+stamp(p.as_of)+'　·　'+e(({csv:'CSV 导入',json:'JSON 快照',manual:'手工',okx:'OKX 模拟报文',usmart:'盈立模拟报文',portfolio:'个人快照'})[p.source]||p.source)+(p.is_cash?'':'　·　行情 '+e(quote?.source||'未覆盖')+'　'+stamp(p.price_as_of))+'</small>'+
        (p.reason?dim(p.reason):'')+'</div>';
    }).join('');
    const history=b.history.slice().reverse().map(d=>'<div class="g-item"><div class="g-line"><small>'+stamp(d.as_of)+'</small><b>'+d.totals.map(t=>e(t.currency)+' '+money(t.market_value)).join('　')+'</b></div></div>').join('');
    return valueCards()+
      section('模拟持仓 · '+b.positions.length,dim(b.daily_method+'。不含实际成交、费用和跨币种换算。空缺值未计入确定总额。')+
        (cells||dim('当前没有持仓。'))+lines('每日快照 · '+b.history.length+' 天',history||dim('暂无资产估值。')),
        shortcut('import','导入模拟快照','','btn'))+
      triggers()+planLines();
  }
  function strategy(){
    const u=g().universe;
    const rows=quoteRows().map(([s,row])=>{
      const m=period==='1h'?row.hourly?.indicators:row.indicators[period],ok=(period==='1h'?row.hourly:row)?.status==='ok';
      return '<tr><th scope="row">'+shortcut('pick',ticker(s),attr('symbol',s)+' aria-pressed="'+(s===symbol)+'"')+'<small>'+e(period==='1h'?(quality[row.hourly?.status]||'未覆盖'):quality[row.status])+'</small></th>'+
        [money(m?.close),pct(m?.change_pct),money(m?.sma20),money(m?.sma100),money(m?.rsi14),money(m?.macd),money(m?.volume_ratio)].map(v=>'<td>'+e(ok?v:'—')+'</td>').join('')+
        '<td>'+shortcut('detail','核对',attr('symbol',s))+'</td></tr>';
    }).join('');
    const ref=g().reference;
    const changes=ref?lines('历史成分与公司行动 · '+ref.events.length+' 条样例',dim(ref.status)+
      ref.events.map(r=>'<div class="g-item"><div class="g-line"><h3>'+e(r.kind)+'　'+e(r.title)+'</h3><a class="link" href="'+e(r.url)+'" target="_blank" rel="noreferrer">'+e(r.source)+' ↗</a></div>'+
        dim((r.kind==='ETF 持仓'?'报告日 ':'生效日 ')+r.effective_on+' · 披露 '+r.published_on+' · 可用 '+stamp(r.available_at))+'</div>').join('')):'';
    const group=u.members.map(row=>'<div class="g-line g-member"><b>'+e(row.instrument)+'</b><span>'+e(row.industry||'')+'</span><span>'+e(row.above_sma100==null?'资料不足':row.above_sma100?'高于 MA100':'未高于 MA100')+'</span></div>').join('');
    const broad=section('样本广度　'+(u.complete?money(u.br100_pct)+'%':'待核对'),
        '<p>'+e(u.status)+'。行情覆盖 '+e(u.coverage)+'，其中 '+u.above+' 只高于 100 日均线。</p>'+
        lines('样本与排除依据',group+dim(u.universe)+dim(u.instructions)+
          (u.effective_on?dim('生效日 '+u.effective_on+'　·　可用 '+stamp(u.available_at)+'　·　版本 '+u.revision):'')+
          (Object.keys(u.excluded).length?dim('排除 '+JSON.stringify(u.excluded)):'')+
          (Object.keys(u.industry_exposure).length?dim('ETF 行业穿透 '+JSON.stringify(u.industry_exposure)):'')+
          (u.incomplete_etfs.length?dim('持仓不完整 '+u.incomplete_etfs.join('、')):''))+changes);
    const watch=board.g3?'':board.watchlist.map(w=>'<div class="g-line g-member"><span>'+e(w.instrument)+'　'+e(w.label)+'　<small>'+e(w.group_name)+'</small></span>'+
      '<div class="g-buttons">'+askButton('watch','编辑','','link',attr('symbol',w.instrument))+askButton('unwatch','移出','','link',attr('symbol',w.instrument))+'</div></div>').join('');
    const table=section('收盘指标 · '+(periodName[period]||'小时线'),'<div class="g-scroll"><table><thead><tr>'+['交易工具','收盘','涨跌','MA20','MA100','RSI14','MACD','量比','依据'].map(v=>'<th>'+v+'</th>').join('')+'</tr></thead><tbody>'+rows+'</tbody></table></div>'+
        dim(board.g3?'此表展示本地行情覆盖的标的，缺失值留空。策略股票池单独配置。':'仅展示已配置的 8 个公开标的，未运行全市场选股、P2b 或收益回测。缺失值保留为空。'),
        '<div class="g-buttons">'+Object.entries(periodName).map(([k,v])=>shortcut('period',v,attr('key',k)+' aria-pressed="'+(k===period)+'"','g-switch')).join('')+'</div>');
    before.innerHTML=summary()+table;
    side.innerHTML=broad+(board.g3?'':section('我的自选',watch||dim('还没有自选。'),askButton('watch','＋ 添加','','link')));
    after.innerHTML=board.g3?'':triggers()+planLines();
  }
  function summary(){
    const open=g().plan.plans.filter(p=>!inactive(p)), stale=open.filter(p=>['gap','pending','stale'].includes(p.state));
    const ready=quoteRows().filter(([,v])=>v.status==='ok').length;
    const plans=board.g3&&screen==='watch'?'':'　·　'+open.length+' 条计划，'+alerts().length+' 条价格提醒'+(stale.length?'，'+stale.length+' 条检查未完成':'');
    const text=(g().offline?'离线缓存':g().updating?'正在更新':'收盘巡检')+'　'+ready+'/'+quoteRows().length+' 行情可用'+plans;
    const check=shortcut('check',g().updating?'更新中…':'补查行情',g().updating?'disabled':'','link');
    if(board.g4&&screen==='log'){
      const heading=board.g4.exercise||board.g4b?.exercise?'合成演练':g().offline?'离线缓存':'本机组合';
      return '<div class="g-bar"><span>'+heading+'　·　'+board.g4.items.length+' 项决定　·　'+g4Book.alerts().length+
        ' 项待核　·　'+open.length+' 条价格计划　·　'+alerts().length+' 条价格提醒</span>'+
        shortcut('status','检查范围')+'</div>';
    }
    const coverage=quoteRows().filter(([,v])=>v.status!=='ok'||v.reason).map(([s,x])=>ticker(s)+' · '+(x.reason||quality[x.status])).join('　');
    const reviews=board.day.brief?.items.filter(i=>['review','due','gap'].includes(i.status)).length||0;
    return '<div class="g-bar"><span>'+e(text)+(reviews?'　·　'+shortcut('filings',reviews+' 条公告待核'):'')+'</span><div class="g-buttons">'+shortcut('status','检查范围')+(g().offline?'':check)+'</div></div>'+
      (g().issue?'<div class="g-warning">'+e(g().issue)+'</div>':'')+
      (coverage&&ready<quoteRows().length?'<div class="g-warning">'+e(coverage)+'</div>':'');
  }
  function plansOverview(){
    const active=g().plan.plans.filter(p=>!inactive(p));
    return section('计划距离',active.map(p=>'<div class="g-item"><div class="g-line"><h3>'+e(planName(p))+'</h3><b class="g-signal">'+(p.distance_pct==null?'—':pct(p.distance_pct))+'</b></div>'+
      '<small>'+e(p.lot||'观察')+' · '+e(state[p.state])+' · '+e(p.reason)+'</small><div class="g-buttons">'+taskLink(p.task_id)+shortcut('todo','安排研究',attr('plan',p.plan_id))+
      (board.g3?shortcut('plansFor','组合计划',attr('symbol',p.instrument)):'')+'</div></div>').join('')||dim('尚未建立跟踪条件。'),board.g3?shortcut('showAll','全部计划'):go('log','查看组合'));
  }
  function home(){
    if(isMorning()){
      before.innerHTML=morning.tape()+morning.notices(alerts());
    }else before.innerHTML=summary()+strip()+valueCards()+(alerts().length?triggers():'');
    const offset=side.querySelector('.g-tracks')?.scrollTop;
    side.innerHTML=tracked();
    if(offset)side.querySelector('.g-tracks').scrollTop=offset;
    const groups=side.querySelector('#g-watch-group');
    if(groups)groups.onchange=()=>{
      watchGroup=groups.value;
      if(isMorning())morning.scope(filterMode);
      side.querySelector('.g-tracks').scrollTop=0;
      render();
      side.querySelector('#g-watch-group').focus({preventScroll:true});
    };
    if(isMorning()){
      $('#view-heading').innerHTML=morning.header(symbol);
      after.innerHTML='<div class="m-pair">'+morningQueue.render()+'</div>'+morning.footer(summary());
      return;
    }
    const plans=$('#view-heading [data-g1=plansFor]');
    if(plans){
      plans.dataset.symbol=symbol;
      plans.textContent=ticker(symbol)+' · 组合计划';
    }
    after.innerHTML='<div class="g-columns"><div>'+plansOverview()+'</div><div>'+agenda()+'</div></div>'+calendar();
  }
  function render(){
    const daily=isMorning();
    mount.classList.toggle('m-home',daily);
    document.getElementById('main').classList.toggle('m-today',daily);
    if(!daily)window.morning?.clear();
    const expanded=[...mount.querySelectorAll('details.m-row-tools[open]')].map(x=>x.dataset.row);
    const detailsOpen=new Set([...mount.querySelectorAll('details[id][open]')].map(el=>el.id));
    const showMore=!!stream.querySelector('.m-more[open]');
    const oldStream=stream.querySelector('.m-stream')?.scrollTop;
    const previousView=stream.dataset.context;
    const open=new Set([...mount.querySelectorAll('details[open]:not(.m-row-tools,.m-more,[id])')].map(x=>x.querySelector('summary')?.textContent));
    columns.hidden=screen==='log';
    if(columns.hidden){
      tv.replaceChildren();chartKey='';
      before.innerHTML=summary()+positions();
      side.replaceChildren();after.replaceChildren();
    }else{
      const today=screen==='today';
      side.classList.toggle('g-quote',today);
      columns.classList.toggle('g-today',today);
      if(today && columns.firstChild!==side)columns.prepend(side);
      if(!today && columns.lastChild!==side)columns.append(side);
      if(today)home();else strategy();
      const graph=!daily||morning.panel()==='chart';
      stream.hidden=!daily;
      if(daily){
        stream.innerHTML=morning.viewer();
        stream.dataset.context=symbol+'|'+morning.panel()+'|'+filterMode+'|'+watchGroup;
        if(previousView===stream.dataset.context&&showMore){
          const more=stream.querySelector('.m-more');
          if(more)more.open=true;
          if(oldStream)stream.querySelector('.m-stream').scrollTop=oldStream;
        }
      }else stream.replaceChildren();
      const chartHeader=card.querySelector('.g-chart-head'),data=card.querySelector('.g-chart-data');
      tv.hidden=!graph;chartHeader.hidden=!graph;data.hidden=!graph;
      if(period==='1h'&&!q()[symbol]?.hourly)period='1d';
      if(graph&&Object.hasOwn(q(),symbol)&&q()[symbol]){
        chart(q()[symbol]);
      }else if(graph && symbol && marketChart.resolve(symbol) && marketChart.permitted()){
        period='1d';
        chartHeader.innerHTML='<h2>'+e(symbol)+'</h2>';
        showTV();
        data.innerHTML=dim('外部图表仅供查看，尚无本地日线和指标。')+
          askButton('hub-entity','个股研究','next','link',attr('symbol',symbol));
      }else{
        tv.replaceChildren();chartKey='';chartHeader.replaceChildren();data.replaceChildren();
        if(graph)data.innerHTML=dim(window.memberDesk && marketChart.resolve(symbol)?
          '可在「组合与自选」中启用 TradingView 查看图表。':'该标的尚无可用的行情映射。')+
          (symbol?askButton('hub-entity','个股研究','next','link',attr('symbol',symbol)):'');
      }
    }
    if(board.g2)window.goalTwo?.render(before,after,screen);
    mount.querySelectorAll('details').forEach(x=>{
      if(x.classList.contains('m-row-tools'))x.open=expanded.includes(x.dataset.row);
      else if(x.id)x.open=detailsOpen.has(x.id);
      else if(!x.classList.contains('m-more')&&open.has(x.querySelector('summary')?.textContent))x.open=true;
    });
  }
  function prepareOwner(){if(actor!==ownerKey){clear();ownerKey=actor;}}
  function paint(){
    clearTimeout(timer);
    if(!board?.g1||independent||screen==='tasks'||(mobileDetail&&screen==='today')){
      clearView();return false;
    }
    prepareOwner();
    if(!isMorning()&&!Object.hasOwn(q(),symbol))symbol=Object.keys(q())[0];
    mount.hidden=false;
    const title=$('#view-heading .heading p');
    if(title)title.textContent=({today:'公开日线与模拟持仓 · 分币种估算，不含交易费用。',watch:board.g3?'配置策略股票池，核对筛选条件、历史表现与收盘指标。':'已收盘指标与小样本广度，可核对每条计划的判断依据。',log:'按交易工具和持仓批次记账。真实账户未连接，仓位仅由本机申报更新。'})[screen];
    if(board.g4&&screen==='log'){
      if(title)title.textContent=board.g4b?.exercise?'BTC 演练 · 全部价格、持仓与回报均为模拟。':board.g4.exercise?'双批演练 · 全部行情、持仓与公告均为模拟。':'按批次查看为什么持有、等什么，以及什么会改变判断。';
      $('#view-heading .actions').insertAdjacentHTML('beforeend','<button type="button" data-p="start" class="btn">＋ 独立观察</button>');
    }
    if(screen==='today'&&!isMorning())$('#view-heading .actions').insertAdjacentHTML('beforeend',board.g3?
      shortcut('plansFor','组合计划',attr('symbol',symbol),'btn'):shortcut('plan','＋ 设条件','','btn'));
    render();
    if(screen!=='today'){
      const recheck=()=>{
        if(!board?.g1||!['watch','log'].includes(screen)||independent)return;
        if(dlg.open||busy||document.hidden){timer=setTimeout(recheck,3000);return;}
        run(()=>refresh());
      };
      timer=setTimeout(recheck,g().updating?2600:60000);
    }
    if(screen!=='watch')return false;
    marketChart.hide();
    $('#workspace').replaceChildren();$('#workspace').hidden=true;$('#desk-layout').hidden=true;
    return true;
  }
  function select(name,label,values,selected){
    return '<label>'+e(label)+'<select name="'+name+'">'+values.map(([id,text])=>'<option value="'+e(id)+'"'+(String(selected)===String(id)?' selected':'')+'>'+e(text)+'</option>').join('')+'</select></label>';
  }
  async function commit(route,body,msg){
    await req('/g1/'+route,{...body,request_id:formKey});
    if(board.g3&&planFilter&&route==='plan'&&body.action==='create')planFilter=body.instrument;
    dlg.close();await refresh();notify(msg);
  }
  function position(existing){
    const version=g().book.version;
    const pos=existing&&g().book.positions.find(p=>p.instrument===existing.instrument&&p.lot===existing.lot);
    const readonly=existing?' readonly':'';
    const s=existing?.instrument||symbol;
    const curr=existing?.currency||q()[s]?.currency||'USD';
    modal(existing?'更新模拟快照':'记录模拟持仓','<p class="tip">填写本批次的总数量。填 0 退出，重开须另设条件。现金使用 CASH:USD 等代码。</p>'+
      '<datalist id="g-symbols">'+[...Object.keys(q()),'CASH:USD','CASH:USDT'].map(s=>'<option value="'+e(s)+'"></option>').join('')+'</datalist>'+
      field('交易工具', 'instrument',s,'text','required maxlength="96" list="g-symbols"'+readonly)+
      duo(field('名称','label',existing?.label||name(s),'text','required maxlength="100"'),field('批次','lot',existing?.lot||'底仓','text','required maxlength="64"'+readonly))+
      duo(field('总数量','quantity',existing?.quantity||'','text','required inputmode="decimal"'),field('计价币种','currency',curr,'text','required maxlength="12"'+readonly))+
      field('单位成本 · 未知可留空','cost_price',pos?.cost_price??'','text','inputmode="decimal"')+
      field('截至时间 · 本地时区','as_of',dateLocal(Date.now()),'datetime-local','required step="1"'),
      '保存快照',async f=>{
        const day=new Date(f.as_of);
        if(!Number.isFinite(+day)||day>Date.now())throw Error('请核对快照时间');
        if(existing&&day<=new Date(existing.as_of)&&f.as_of===dateLocal(Date.now()))day.setTime(Date.now());
        f.as_of=day.toISOString();
        const expected=q()[f.instrument.toUpperCase()]?.currency;
        if(expected&&expected!==f.currency.toUpperCase())throw Error('该工具计价币种为 '+expected);
        return commit('portfolio',{expected_version:version,format:'manual',content:JSON.stringify(f)},'已记录模拟持仓');
      });
    if(!existing)dlg.querySelector('[name=instrument]').onchange=ev=>{
      const v=ev.target.value.toUpperCase();
      dlg.querySelector('[name=currency]').value=q()[v]?.currency||(v.startsWith('CASH:')?ticker(v):'USD');
      dlg.querySelector('[name=label]').value=name(v);
    };
  }
  function importForm(){
    const version=g().book.version;
    const samples={
      csv:['instrument,label,lot,quantity,currency,cost_price','NASDAQ:AMD,AMD,试验仓,3,USD,120'].join('\n'),
      json:JSON.stringify([{instrument:'NASDAQ:NVDA',label:'英伟达',lot:'试验仓',quantity:'2',currency:'USD',cost_price:'100'}],null,2),
      okx:JSON.stringify({code:'0',data:[{details:[{ccy:'BTC',cashBal:'0.02'},{ccy:'USDT',cashBal:'1500'}]}]},null,2),
      usmart:JSON.stringify({code:0,data:{assetSingleInfoRespVOS:[{multiAssetBusinessType:21,moneyType:1,cashBalance:'200',holdInfos:[{code:'MU',exchangeType:5,curHoldNum:'12',costPrice:'88'}]}]}},null,2)
    };
    modal('导入模拟快照','<p class="tip">仅用脱敏演练数据。相同工具和批次按总数量更新，未列出的批次保留。整批校验通过才写入。不可粘贴令牌或账户凭据。</p>'+
      select('format','数据类型',[['csv','CSV 表格'],['json','JSON 数组'],['okx','OKX 现货模拟响应'],['usmart','盈立港美股模拟响应']],'csv')+
      '<label>选择本机文件（可选）<input type="file" accept=".csv,.json,.txt" id="g-file"></label>'+
      '<label>快照内容<textarea name="content" maxlength="262144" rows="6" required></textarea></label>'+
      '<button type="button" class="link" id="g-sample">填入所选格式示例</button>',
      '校验并导入',f=>commit('portfolio',{...f,expected_version:version},'已导入模拟快照'));
    const area=dlg.querySelector('textarea');
    $('#g-sample').onclick=()=>{area.value=samples[dlg.querySelector('[name=format]').value]};
    $('#g-file').onchange=async ev=>{
      const file=ev.target.files[0];if(!file)return;
      if(file.size>262144){area.value='';notify('文件不能超过 256 KB');return;}
      area.value=await file.text();
    };
  }
  function planForm(sym,lot){
    const version=g().plan.version,make=uid();
    const area=(key,label)=>'<label>'+e(label)+'<textarea name="'+key+'" rows="2" maxlength="2000" '+(board.g4?'placeholder="可留空"':'required')+'></textarea></label>';
    const extra=board.g4?field('备选方案','alternative','','text','maxlength="2000" placeholder="可选"'):Object.entries(axes).map(([key,title])=>field(title,key,'','text','maxlength="2000" placeholder="待研究"')).join('');
    modal('设定价格条件','<p class="tip">只检查设定后的完整收盘记录。触及按日线高低价盘后复核，日内建计划的首日只看收盘。不会自动交易。</p>'+
      select('instrument','交易工具',quoteRows().map(([k,x])=>[k,k+' · '+x.currency]),sym)+
      '<div id="g-choice"></div><div class="note" id="g-current"></div>'+
      duo(select('relation','判定条件',Object.entries(conditions),'close_above'),select('period','确认周期',Object.entries(periodName),'1d'))+
      duo(field('目标价','threshold','','text','required inputmode="decimal" placeholder="输入正数"'),field('有效至 · 本机时间','expires_at',dateLocal(Date.now()+30*86400000),'datetime-local'))+
      (board.g4?lines('补充依据与备选方案 · 可选',
        area('thesis','这笔交易的假设')+area('invalidation','什么会推翻它？')+area('next_question','下一步需要研究什么？')+extra):
        area('thesis','这笔交易的假设')+area('invalidation','什么会推翻它？')+area('next_question','下一步需要研究什么？')+
        lines('六维判断 · 可选',extra)),
      '保存计划',async f=>{
        const threshold=f.threshold.trim();
        if(!/^(0|[1-9][0-9]{0,15})(\.[0-9]{1,12})?$/.test(threshold)||!(Number(threshold)>0))throw Error('目标价应为正数。');
        const expiry=new Date(f.expires_at);
        if(!(expiry>Date.now()))throw Error('请选择未来的复查期限');
        if(board.g4){
          f.thesis=f.thesis.trim()||'仅设置价格提醒，未记录交易假设。';
          f.invalidation=f.invalidation.trim()||'未指定失效条件';
          f.next_question=f.next_question.trim()||'到达价格条件时复核';
        }
        if(![f.thesis,f.invalidation,f.next_question].every(x=>x.trim()))throw Error('请补充假设、失效条件和待查问题');
        if(!f.task_id){
          f.create_topic=true;
          f.task_id=make;
        }
        const dimensions=Object.fromEntries(Object.keys(axes).map(k=>[k,f[k]]));
        await commit('plan',{action:'create',expected_version:version,instrument:f.instrument,threshold,create_topic:!!f.create_topic,
          period:f.period||'1d',relation:f.relation,lot_id:f.lot_id?Number(f.lot_id):null,task_id:f.task_id,
          thesis:f.thesis,invalidation:f.invalidation,next_question:f.next_question,expires_at:expiry.toISOString(),dimensions},'已保存计划，等待新的收盘记录');
      });
    const form=$('#action-form'),at=k=>form.elements.namedItem(k);
    function pickTask(){
      const t=taskBy(at('task_id').value);
      const ctx=t?board.day.contexts[t.task_id]:null;
      const bound=t?.lot_id;
      at('lot_id').disabled=false;
      if(at('lot_id').selectedOptions[0]?.textContent==='原绑定批次已退出')at('lot_id').value='';
      if(bound!=null){
        if(!Array.from(at('lot_id').options).some(o=>o.value===String(bound))){
          at('lot_id').insertAdjacentHTML('beforeend','<option value="'+bound+'">原绑定批次已退出</option>');
        }
        at('lot_id').value=String(bound);
        at('lot_id').disabled=true;
      }
      at('thesis').value=ctx?.judgment||'';
      at('invalidation').value=ctx?.disproof||'';
      at('next_question').value=ctx?.waiting_for||researchLabel(t)||'';
    }
    function change(){
      const instrument=at('instrument').value,quote=q()[instrument];
      const positions=g().book.positions.filter(p=>p.instrument===instrument);
      const tasks=board.items.filter(t=>t.instrument===instrument&&t.status!=='cancelled'&&
        (!t.lot_id||positions.some(p=>p.lot_id===t.lot_id))&&(!lot||!t.lot_id||t.lot_id===Number(lot)));
      const selected=board.g4?'':tasks[0]?.task_id||'';
      $('#g-choice').innerHTML=select('task_id','研究问题',[...tasks.map(t=>[t.task_id,researchLabel(t)]),['','＋ 同时建立新课题']],selected)+
        select('lot_id','关联批次',[['','独立观察 · 不关联仓位'],...positions.map(p=>[p.lot_id,p.lot+' · '+p.quantity+' '+p.currency])],lot||'');
      $('#g-current').textContent='最近日收盘 '+money(quote.price)+' '+quote.currency+' · '+quality[quote.status]+'。距离按日收盘估算。';
      at('task_id').onchange=pickTask;
      pickTask();
    }
    at('instrument').onchange=()=>{lot='';change()};
    at('relation').onchange=()=>{
      at('period').disabled=at('relation').value.startsWith('touch');
      if(at('period').disabled)at('period').value='1d';
    };
    change();
  }
  function newTodo(data,event){
    const version=g().agenda.version;
    const p=g().plan.plans.find(row=>row.plan_id===Number(data.plan));
    const origin=event?g().calendar.events[Number(data.id)]:null;
    const selected=p?.task_id||data.task||'';
    const tasks=board.items.filter(t=>t.status!=='cancelled');
    modal(event?'加入日程':'新增研究待办',
      select('task_id','关联研究事项',[['','独立事项'],...tasks.map(t=>[t.task_id,ticker(t.instrument)+' · '+researchLabel(t)])],selected)+
      field('具体动作','title',p?.next_question?.slice(0,500)||origin?.title||(data.kind==='review'?researchLabel(taskBy(selected)):''),'text','required maxlength="500"')+
      duo(select('kind','类型',Object.entries(kind),origin?.kind||(event?'event':data.kind==='review'?'review':'todo')),field('日期 · 本机日历','due',origin?.date||localDate(),'date'))+
      dim('到期出现在今日待办。完成待办只勾选这项动作，原计划及判断不变。'),
      '保存',f=>commit('agenda',{action:'add',expected_version:version,...f,task_id:f.task_id||null,...(origin?.calendar_key?{calendar_key:origin.calendar_key}:{})},'已加入日程'));
  }
  async function click(b){
    const d=b.dataset,id=Number(d.id),sym=d.symbol,op=d.g1;
    const current=g().agenda.items.find(x=>x.item_id===id);
    const version=g().agenda.version;
    if(op==='manageWatch'){
      filterMode='watch';watchGroup='';window.morning?.scope(filterMode);
      if(screen!=='today'||mobileDetail)await act(document.querySelector('nav [data-key=today]'));
      else render();
      side.scrollIntoView({block:'start'});
      return;
    }
    if(op==='plansFor'||op==='reviewFor'||op==='showAll'){
      window.g4Book?.clear();planFilter=op==='showAll'?'':sym;
      if(screen!=='log'){workspace.reset();screen='log';showNotes=mobileDetail=false;}
      await refresh(false);
      $(op==='reviewFor'?'#g-review':'#g-plans')?.scrollIntoView({block:'start'});
      return;
    }
    if(op==='filings'){
      if(screen!=='today')await act(document.querySelector('nav [data-key=today]'));
      const filings=document.getElementById('m-filings');if(filings)filings.open=true;
      document.getElementById('brief-zone')?.scrollIntoView();
      return;
    }
    if(op==='pick'){
      symbol=sym;
      if(isMorning())morning.choose(sym,!!b.closest('.g-tape'));
      render();
      if(window.innerWidth<=990)card.scrollIntoView({block:'center'});
      return;
    }
    if(op==='period'){period=d.key;render();return;}
    if(op==='filter'||op==='sort'){
      if(op==='filter'){filterMode=d.key;if(isMorning())morning.scope(filterMode);}
      else sortKey=sortKey==='default'?'desc':sortKey==='desc'?'asc':'default';
      side.querySelector('.g-tracks')?.scrollTo(0,0);
      render();return;
    }
    if(op==='detail')return detailed(sym);
    if(op==='status'){
      return modal('公开行情检查范围',dim('本机服务开启时每 30 分钟更新。美股至少在收盘 30 分钟后核验，OKX 使用 UTC 日线。仅检查已完成的周期。')+
        dim('最近一次巡检 '+stamp(g().last_cycle))+
        quoteRows().map(([s,x])=>'<div class="g-item"><div class="g-line"><h3>'+e(s)+'</h3><b>'+e(quality[x.status])+'</b></div>'+
         dim(x.source+' · 收盘 '+stamp(x.as_of)+' · 检查 '+stamp(x.checked_at))+(x.reason?dim(x.reason):'')+(x.hourly?dim('小时线 · '+quality[x.hourly.status]+' · '+stamp(x.hourly.as_of)+' '+x.hourly.reason):'')+'</div>').join(''),'');
    }
    if(op==='uncovered')return modal(sym,dim('该工具暂未接入行情。自选和研究可以继续，未执行价格检查。')+
      askButton('hub-entity','查看标的','next','link',attr('symbol',sym)),'');
    if(op==='reloadChart'){chartKey='';showTV();return;}
    if(op==='check'){
      const res=await req('/g1/check',{});
      await refresh();notify(res.reason||'已提交后台补查');
      setTimeout(()=>{if(!busy&&!dlg.open&&board?.g1&&['watch','log','today'].includes(screen))run(()=>refresh())},1200);
      return;
    }
    if(op==='position')return position(g().book.positions.find(p=>p.lot_id===id));
    if(op==='import')return importForm();
    if(op==='plan')return planForm(sym||symbol,d.lot);
    if(op==='cancel'){
      const pv=g().plan.version, p=g().plan.plans.find(x=>x.plan_id===id);
      return modal('停止跟踪',dim(planName(p)) + dim('停止后保留提醒记录。不会改变持仓。'),'停止跟踪',
        ()=>commit('plan',{expected_version:pv,action:'cancel',plan_id:id},'计划已停止'));
    }
    if(op==='resolve'){
      const pv=g().plan.version;
      return modal('处理本次提醒',dim('保留原条件。持续满足期间不重复提醒，解除后再次满足时重新提醒。')+
        note('备注或下次等待的依据'),({ack:'确认',wait:'继续等待',dismiss:'忽略本次'})[d.action],
        f=>commit('plan',{expected_version:pv,action:d.action,trigger_id:id,note:f.note},'已保存个人处置'));
    }
    if(op==='todo'||op==='event')return newTodo(d,op==='event');
    if(op==='move')return modal('修改日期',dim(current.title)+field('新日期','due',current.due,'date'),'保存',f=>
      commit('agenda',{action:'move',item_id:id,expected_version:version,due:f.due},'已更新日期'));
    if(op==='history')return modal('日程记录',dim(current.title)+current.history.map(rec=>dim(stamp(rec.at)+' · '+({add:'建立',move:'改期',done:'完成',reopen:'重开'})[rec.action]+' · '+rec.due)).join(''),'');
    if(op==='done'){
      await req('/g1/agenda',{action:current.done?'reopen':'done',item_id:id,request_id:uid(),expected_version:version});
      await refresh();notify(current.done?'已重新打开':'已完成待办');
    }
  }
  document.addEventListener('click',ev=>{
    const dailyControl=ev.target.closest('button[data-m],button[data-m-view]');
    if(dailyControl&&isMorning()){run(()=>morning.action(dailyControl,render));return;}
    const b=ev.target.closest('button[data-g1]');
    if(b&&board?.g1&&!independent)run(()=>click(b));
  });
  document.addEventListener('visibilitychange',()=>{
    if(!document.hidden&&!busy&&!dlg.open&&board?.g1&&!independent&&!mobileDetail&&screen!=='tasks')run(()=>refresh());
  });
  function openWatch(sym,group){
    symbol=sym;
    if(filterMode==='held')filterMode='all';
    if(filterMode==='watch'&&watchGroup&&group&&watchGroup!==group)watchGroup=group;
    window.morning?.choose(sym);
  }
  return {paint,prepareOwner,clear,clearFilter,position,pending,name,openWatch,offline:()=>board?.g1?.offline};
})();
