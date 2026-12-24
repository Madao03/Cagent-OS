'use strict';

// A lot ID distinguishes two independent plans on the same traded instrument.
// Review actions and source references are always round-tripped by the local API.
window.g4Book=(()=>{
  const choices={hold:'继续持有',wait:'等待条件',watch:'空仓观察',add:'考虑增加',reduce:'考虑减少',replace:'考虑替换',study:'只研究',skip:'跳过',reject:'否决',abandon:'放弃计划'};
  const states={initial:'待本人确认',scheduled:'等到期复查',record:'仅作记录',watching:'等待披露',quiet:'未触发',review:'需要复核',gap:'待核口径',pending:'研究补证中',ready:'补证已返回',due:'到期复查',exited:'批次已退出',...choices};
  const urgent=p=>['review','gap','ready','due'].includes(p.state);
  const ended=p=>['skip','study','reject','abandon','exited'].includes(p.state);
  const plans=()=>board.g4.items;
  const book=()=>board.g1.book;
  const portfolio=()=>book().positions;
  const pricePlans=()=>board.g1.plan.plans.filter(p=>!['expired','cancelled','lot_closed'].includes(p.state));
  const lotOf=p=>portfolio().find(x=>x.lot_id===p.lot_id&&x.instrument===p.instrument);
  const find=id=>plans().find(p=>p.id===Number(id));
  const title=p=>code(p.instrument)+' · '+p.lot;
  const stamp=d=>d?d.slice(0,16).replace('T',' ')+' UTC':'未标时点';
  const num=(n,d=2)=>n==null||!Number.isFinite(Number(n))?'—':Number(n).toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d});
  const signed=n=>n==null?'—':(n>0?'+':'')+num(n);
  const pct=n=>n==null?'—':num(n)+'%';
  const tone=n=>n>0?'g-up':n<0?'g-down':'';
  const section=(a,b)=>'<div class="p-line">'+a+b+'</div>';
  const group=x=>'<div class="p-tools">'+x+'</div>';
  const caption=x=>'<span class="p-caption">'+e(x)+'</span>';
  const hint=x=>'<p class="p-hint">'+e(x)+'</p>';
  const head=(a,b='')=>section('<h2>'+e(a)+'</h2>',b);
  const btn=(a,t,attrs='',cls='p-link')=>'<button type="button" class="'+cls+'" data-p="'+a+'" '+attrs+'>'+e(t)+'</button>';
  const sym=s=>attr('symbol',s);
  const pid=p=>attr('plan',p.id);
  const gbtn=(a,t,attrs='',cls='p-link')=>'<button type="button" class="'+cls+'" data-g1="'+a+'" '+attrs+'>'+e(t)+'</button>';
  const chip=p=>'<span class="p-chip '+(urgent(p)?'p-hot':'')+'">'+e(states[p.state])+'</span>';
  const metric=(name,value,cls='')=>'<div><small>'+e(name)+'</small><b class="'+cls+'">'+e(value)+'</b></div>';
  const fold=(label,body,cls='')=>'<details class="p-fold '+cls+'"><summary>'+e(label)+'</summary>'+body+'</details>';
  const question=t=>t.rule?t.rule.quarter+' · Non-GAAP 毛利率指引中点低于 '+t.rule.threshold+'%':t.waiting_for||'未写明可核对的条件';
  const research=(id,label='打开研究课题')=>askButton('record',label,'next','p-link',attr('id',id));
  const company=s=>askButton('hub-entity','个股研究','next','p-link',sym(s));
  const pos=(id)=>portfolio().find(x=>x.lot_id===Number(id));
  const flag=p=>p.initial.origin?.synthetic?'合成策略 · ':board.g4.exercise?'合成演练 · ':'';
  let focus=0;
  function clear(){focus=0;window.executionDesk?.clear();}
  function alerts(){return board?.g4?.items.filter(urgent)||[];}
  function change(p){
    if(p.state==='ready')return '补证已返回 · '+p.proposal.proposed;
    if(p.state==='pending')return '等待补证 · '+p.request.question;
    if(p.state==='due')return '已到复核日 · '+question(p.active.terms);
    if(p.fact)return p.fact.reason.replace(/^模拟 MU · /,'');
    if(p.state==='initial')return '初判已保存，尚未确认计划';
    if(ended(p))return states[p.state];
    const t=p.active.terms;
    return t.waiting_for||question(t);
  }
  function open(p,text='查看这一笔',cls='p-link'){return btn('open',text,pid(p),cls);}
  function assets(){
    return '<div class="p-currencies">'+(book().totals.map(c=>{
      const invested=c.market_value==null?null:c.market_value-c.cash;
      const weight=c.market_value?invested*100/c.market_value:null;
      return '<section class="p-asset">'+section(caption(c.currency+' / 总资产'),'<span>'+e(c.complete?'含现金':'部分市值待核')+'</span>')+
        '<strong>'+num(c.market_value)+'</strong><div class="p-metrics">'+
        metric('持仓占比',pct(weight))+metric('可见现金',num(c.cash))+metric('持仓浮盈亏',signed(c.unrealized_pnl),tone(c.unrealized_pnl))+
        metric('当日估算',signed(c.daily_pnl),tone(c.daily_pnl))+'</div>'+
        (weight==null?hint('缺少完整估值，暂不计算敞口。'):'<progress max="100" value="'+e(weight)+'" aria-label="'+e(c.currency)+' 持仓占比"></progress>')+'</section>';
    }).join('')||'<section class="p-panel">'+head('当前空仓')+hint('可以先保留一条判断，等到期复查或核对下一次披露。')+'</section>')+'</div>';
  }
  function concentrations(){
    return book().totals.map(c=>{
      const totals=new Map();
      for(const p of portfolio().filter(x=>!x.is_cash&&x.currency===c.currency)){
        totals.set(p.instrument,(totals.get(p.instrument)||0)+(p.market_value||0));
      }
      if(!totals.size)return '';
      return '<div class="p-currency">'+caption(c.currency+' · 按工具合并各批次')+
        [...totals].sort((a,b)=>b[1]-a[1]).map(([s,v])=>{
          const w=c.market_value?v/c.market_value*100:null;
          return '<div class="p-exposure"><b>'+e(code(s))+'</b>'+
            (w==null?hint('待补收盘价'):'<progress max="100" value="'+w+'" aria-label="'+e(s)+' 直接敞口"></progress>')+'<span>'+pct(w)+'</span></div>';
        }).join('')+'</div>';
    }).join('')+hint('按同币种资产计算直接敞口。ETF 穿透和相关性待核。');
  }
  function holding(x){
    const matching=plans().filter(p=>p.instrument===x.instrument&&p.lot_id===x.lot_id&&!ended(p));
    const price=pricePlans().find(p=>p.instrument===x.instrument&&p.lot_id===x.lot_id);
    const row=matching.sort((a,b)=>Number(urgent(b))-Number(urgent(a))||b.id-a.id)[0];
    const terms=(row?.active||row?.initial)?.terms;
    const action=row?open(row,urgent(row)?'复核这一批 →':'看原依据 →'):btn('start','记录理由',sym(x.instrument)+' '+attr('lot',x.lot_id));
    const name=x.label+' · '+x.lot;
    const label=x.is_cash?e(name):row?btn('lot',name,pid(row),'p-name'):btn('start',name,sym(x.instrument)+' '+attr('lot',x.lot_id),'p-name');
    const body=section('<div><h3>'+label+'</h3><small>'+e(x.instrument)+' · '+e(x.quantity)+' 单位 · '+e(x.currency)+' · #'+x.lot_id+'</small></div>',
      x.is_cash?caption(x.currency+' 现金'):row?chip(row):caption(price?'价格提醒':'待记录'))+
      '<div class="p-metrics">'+metric('成本价',x.cost_price??'—')+metric('收盘价',num(x.price))+
      metric('市值 · '+x.currency,num(x.market_value))+metric('浮动盈亏',signed(x.unrealized_pnl),tone(x.unrealized_pnl))+'</div>';
    return '<div class="g-item p-lot '+(row&&urgent(row)?'p-urgent':'')+'" '+attr('lot',x.lot_id)+'>'+body+
      (x.is_cash?'':'<div class="p-copy"><p>'+e(terms?.thesis||price?.thesis||'这批还没有单独保存持有理由。')+'</p>'+
        hint(row&&urgent(row)?change(row):terms?question(terms):price?'等待价格条件 · '+price.threshold+' '+(price.currency||''):'可以先记录想等的变化。')+'</div>')+
      group((x.is_cash?'':action+matching.slice(1).map(p=>open(p,'另一笔 #'+p.id)).join('')+
        (row?btn('start','另记判断',sym(x.instrument)+' '+attr('lot',x.lot_id)):'')+
        (board.g1.quotes[x.instrument]?gbtn('plan','价格提醒',sym(x.instrument)+' '+attr('lot',x.lot_id)):'')+company(x.instrument))+
        gbtn('position','编辑快照',attr('id',x.lot_id)))+
      fold('持仓明细',hint('成本总额 '+num(x.cost_value)+' · 同币种权重 '+pct(x.weight_pct)+' · 浮动收益 '+pct(x.unrealized_pct))+
        hint('当日估算 '+signed(x.daily_pnl)+' · 对组合贡献 '+(x.contribution_pct==null?'待核':signed(x.contribution_pct)+' 个百分点'))+
        hint('申报 '+stamp(x.as_of)+' · '+x.source+' · '+(x.price_source||'未覆盖')+' · '+stamp(x.price_as_of))+
        (x.reason?hint(x.reason):''))+'</div>';
  }
  function pending(){
    const hot=alerts();
    const pending=plans().filter(p=>['pending','initial'].includes(p.state));
    const prices=board.g1.plan.triggers.filter(t=>!t.action&&!t.corrected&&pricePlans().some(p=>p.plan_id===t.plan_id));
    const rows=hot.concat(pending).map(p=>'<div class="p-change">'+section('<b>'+e(title(p))+'</b>',chip(p))+
      '<p>'+e(change(p))+'</p>'+open(p,urgent(p)?'复核这一批 →':'接着处理 →')+'</div>').join('');
    const reminders=prices.map(t=>{
      const plan=pricePlans().find(p=>p.plan_id===t.plan_id);
      return '<div class="p-change">'+section('<b>'+e(code(plan.instrument)+' · '+(plan.lot||'观察'))+'</b>',
        gbtn('reviewFor','复核价格提醒',sym(plan.instrument)))+hint(plan.reason)+'</div>';
    }).join('');
    return '<section class="p-panel">'+head('需要处理的变化',caption(hot.length+pending.length+prices.length+' 项'))+
      (rows||reminders?rows+reminders:hint('暂无待处理变化。仍可逐批查看依据和等待条件。'))+
      (board.g4.problem?hint('本次指引检查未完成，保留原记录。'):'')+'</section>';
  }
  function exercise(){
    const p=plans().find(r=>r.instrument==='NASDAQ:MU'&&r.lot==='增量仓'&&!ended(r)&&r.active?.terms.rule);
    if(!board.g4.exercise||!p)return '';
    const seen=Math.max(0,...p.history.filter(h=>h.kind==='evidence').map(h=>h.data.version));
    const cases=[['gap','仅 GAAP',2],['hit','投递 57% 指引',3],['clear','更正为 59%',4]];
    const tools=cases.map(([v,t,n])=>btn('exercise',t,pid(p)+' '+attr('case',v)+(n<=seen?' disabled':''),v==='hit'?'btn primary':'p-link')).join('');
    return '<div class="p-demo">'+section('<div><b>MU 双批演练</b>'+hint('底仓等客户验收，增量仓核对下一季指引。')+'</div>',group(tools))+'</div>';
  }
  function summary(filter){
    const rows=portfolio().filter(x=>!filter||x.instrument===filter);
    const openItems=plans().filter(p=>!p.lot_id&&!ended(p));
    const old=plans().filter(ended);
    const record=p=>'<div class="p-change">'+section('<b>'+e(title(p))+'</b>',chip(p))+hint((p.active||p.initial).terms.thesis)+open(p)+'</div>';
    const snapshots=book().history.slice().reverse().map(d=>hint(stamp(d.as_of)+' · '+d.totals.map(t=>t.currency+' '+num(t.market_value)).join(' / '))).join('');
    return exercise()+(window.executionDesk?.entry()||'')+assets()+'<div class="p-grid"><div><section class="p-panel">'+head('持仓与批次'+(filter?' · '+e(filter):''),group(
      (filter?gbtn('showAll','全部持仓'):'')+gbtn('import','导入模拟快照')))+
      (rows.filter(x=>!x.is_cash).map(holding).join('')||hint('没有这只标的的持仓，仍可独立观察。'))+
      rows.filter(x=>x.is_cash).map(holding).join('')+fold('每日资产快照',snapshots||hint('暂无快照'))+'</section></div>'+
      '<aside>'+pending()+'<section class="p-panel">'+head('风险敞口')+concentrations()+'</section>'+
      '<section class="p-panel">'+head('独立观察',btn('start','＋ 记一笔',filter?sym(filter):''))+
      (openItems.map(record).join('')||hint('没有持仓也可以记录假设、复核日期或退出观察的理由。'))+
      (old.length?fold('已结束与跳过 · '+old.length,old.map(record).join('')):'')+'</section></aside></div>';
  }

  function fact(v){
    if(!v)return '';
    const prior=v.previous_value==null?'':v.previous_value+'% → ';
    return '<article class="p-proof">'+section(caption(v.source+' · 原文 v'+v.version),'<b>'+e(v.quarter)+' · '+(v.state==='gap'?'口径待核':'Non-GAAP')+'</b>')+
      (v.value!=null?'<div class="p-value">'+e(prior+v.value+'%')+' <small>复核线 '+e(v.threshold)+'%</small></div>':'')+
      '<p>'+e(v.reason)+'</p>'+(v.quote?'<blockquote>'+e(v.quote)+'</blockquote>':'')+
      (v.formula?hint(v.formula):'')+hint(v.locator+' · 公开 '+stamp(v.published_at)+' · 可用 '+stamp(v.available_at))+
      (v.doc_id?'<button class="p-link" data-g3-proof="'+v.doc_id+'">定位公告原文 →</button>':'')+'</article>';
  }
  function reference(x){
    return '<div class="p-ref"><b>'+e(x.title)+'</b>'+hint(x.locator+' · v'+x.revision+' · 可用 '+stamp(x.available_at))+
      (x.quote?'<blockquote>'+e(x.quote)+(x.truncated?'…':'')+'</blockquote>':'')+'</div>';
  }
  function sourceText(p){
    const initial=p.initial,source=initial.origin,plan=initial.price_plan;
    if(!source)return plan?hint('来自价格计划 #'+plan.plan_id+' · '+plan.threshold+' '+(plan.currency||'')+' · '+stamp(plan.created_at)):'';
    const signal=source.strategy?.signal||source.upstream?.signal;
    return '<div class="p-source">'+section(caption(source.title+' · v'+source.version),hint('当时可用 '+stamp(source.available_at)))+
      (signal?hint('规则 '+(source.strategy?.rule||source.upstream.rule)+' · '+signal.reasons.join(' / ')):'')+
      (source.signal_initial?hint('策略初判 · '+stamp(source.signal_initial.at)+'　'+source.signal_initial.note):'')+
      (signal&&board.g2?.strategy?.validation&&window.validationDesk?
        '<button type="button" class="p-link" data-c="origin" '+attr('edition',source.kind==='strategy'?source.version:source.upstream.version)+' '+sym(p.instrument)+'>查看这版策略验证 →</button>':'')+
      (source.thesis?'<p>'+e(source.thesis)+'</p>':'')+
      (source.counter?hint('原反证条件　'+source.counter):'')+(source.eps?hint('来源试算 · EPS '+source.eps+' × '+source.pe+' 倍，未自动用作保守估值'):'')+
      (source.references.length?fold('当时的依据 · '+source.references.length,source.references.map(reference).join('')):hint('当时没有可引用的原文。'))+
      (source.task_id?research(source.task_id,'回到来源课题'):'')+'</div>';
  }
  function critique(p){
    const r=p.initial.origin?.upstream?.review||p.initial.review;
    const t=p.initial.terms;
    const missing=!t.disproof?'什么情况会推翻这笔判断？':!t.horizon?'打算等到哪一天再做决定？':
      !t.waiting_for&&!t.rule?'下一步要核对什么？':!t.benchmark?'到期和什么比较？':'到期时对照原假设和不动方案。';
    return fold('二次审查 · 初判已保存',hint('来源　'+(r.source||'无同期审查')+' · '+stamp(r.at))+
      (r.cutoff?hint('证据截至 '+stamp(r.cutoff)):'')+
      '<p>'+e(missing)+'</p>'+(r.checks||[]).map(c=>'<div class="p-ref"><b>'+e(c.name)+'</b><p>'+e(c.question)+'</p>'+
        (c.evidence?reference({...c.evidence,quote:c.evidence.quote||c.evidence.excerpt}):hint('暂无可用引文，待核对。'))+'</div>').join('')+
      hint('审查只提供核对方向，无法代替本人确认。'));
  }
  function proposal(v){
    return '<div class="p-proposal">'+caption('补证建议 · 本人录入 · 未自动改判')+
      '<blockquote>'+e(v.observation)+'</blockquote>'+hint(v.locator+' · 公开日 '+(v.published_at||'未知')+' · 可用 '+stamp(v.available_at))+
      '<h3>研究建议</h3><p>'+e(v.proposed)+'</p>'+(v.memory?sourceReference(v.memory):'')+'</div>';
  }
  function sourceReference(v){
    return hint(v.title+' · 判断 v'+v.version+' · '+v.thesis)+(v.references||[]).map(reference).join('');
  }
  function events(p){
    const label={start:'初判',confirm:'本人确认',evidence:'条件核对',ask:'申请补证',supply:'研究返回'};
    return '<div class="p-history">'+p.history.slice().reverse().map(h=>{
      const x=h.data;
      const body=h.kind==='evidence'?fact(x):h.kind==='ask'?hint(x.question)+research(x.task_id):h.kind==='supply'?proposal(x):
        '<p>'+e(x.words||x.terms.thesis)+'</p>'+hint(question(x.terms))+
        hint('失效条件　'+(x.terms.disproof||'未记录'))+hint('截至 '+(x.terms.horizon||'未定')+' · 基准 '+(x.terms.benchmark||'未定')+' · '+x.frame.unchanged)+
        (x.reason?hint('依据　'+x.reason):'')+
        g4Scenarios.render(x.frame.evaluation,{thesis:x.terms.thesis,disproof:x.terms.disproof,waiting_for:question(x.terms)});
      return '<section class="p-version">'+section('<b>'+e(label[h.kind]+(x.revision?' · v'+x.revision:'')+(x.choice?' · '+choices[x.choice]:''))+'</b>',hint(stamp(h.at)))+body+'</section>';
    }).join('')+'</div>';
  }
  function detail(p){
    const x=p.active||p.initial,t=x.terms,frame=x.frame,l=lotOf(p),q=p.fact,rev=p.revision;
    const live=l?metric('当前数量',l.quantity)+metric('本批成本',num(l.cost_price))+metric('最近收盘',num(l.price))+metric('当前浮盈亏',signed(l.unrealized_pnl),tone(l.unrealized_pnl)):'';
    const actions=ended(p)?hint('已归档。重新建仓使用新批次，旧记录不随之转移。'):
      p.request&&!p.proposal?group(research(p.request.task_id,'继续补证 →')+btn('drop','放弃计划',pid(p))):
      group(btn('confirm',rev?(p.proposal?'核对后确认修订':'维持或调整'):'确认决定',pid(p),'btn primary')+
        (p.proposal?btn('keep','保留原判断',pid(p)):'')+
        (rev&&!p.request?btn('ask','待补证 → 研究',pid(p),'btn'):'')+
        (rev&&!p.proposal?btn('wait','继续等待',pid(p)):'')+btn('drop','放弃计划',pid(p)));
    const originText=t.thesis===p.initial.words?'':('<dt>我的原话</dt><dd>'+e(p.initial.words)+'</dd>');
    const copy='<section class="p-panel">'+head('为什么做这一笔',caption(rev?'当前 v'+rev:'本人初判'))+
      '<div class="p-thesis">'+e(t.thesis)+'</div>'+
      '<dl class="p-dl">'+originText+'<dt>接下来</dt><dd>'+e(choices[x.choice])+' · '+e(t.waiting_for||question(t))+'</dd>'+
      '<dt>失效条件</dt><dd>'+e(t.disproof||'尚未记录')+'</dd><dt>期限</dt><dd>'+e(t.horizon||'未定')+'　'+e(t.review_on?'复核日 '+t.review_on:'')+'</dd>'+
      '<dt>对照</dt><dd>'+e(t.benchmark||'基准待定')+' · '+e(frame.unchanged)+'</dd>'+
      (t.funding?'<dt>资金来源</dt><dd>'+e(t.funding)+'</dd>':'')+(x.reason?'<dt>终判依据</dt><dd>'+e(x.reason)+'</dd>':'')+
      '</dl>'+(!t.rule?hint(t.review_on||t.horizon?'只按日期复查，未启用文本条件监控。':'仅作记录，未启用自动核验。'):hint(question(t)))+
      sourceText(p)+critique(p)+'</section>';
    const evidence='<section class="p-panel p-what">'+head('什么变了',chip(p))+
      (q?(p.proposal?fold('触发记录 · '+(q.value==null?'待核':q.value+'%'),fact(q)):fact(q)):hint(p.active?.evidence?'本次确认已处理上条证据。':t.rule?'等待生效后披露的同季、同口径原件。':'仅保留本人说明和到期时间，不推断条件已满足。'))+
      (p.active?.evidence&&!q?fold('上次确认时的依据',fact(p.active.evidence)):'')+
      (p.request?'<div class="p-request">'+caption('补证课题 · 原决定 v'+p.request.revision)+'<p>'+e(p.request.question)+'</p>'+
        (p.proposal?proposal(p.proposal)+research(p.request.task_id,'回到研究补充'):'')+'</div>':'')+
      '<h3>下一步</h3>'+actions+hint('只记录本人选择。等待、调整或放弃都不改变数量。')+'</section>';
    return section(group(btn('back','← 组合总览')+caption(flag(p)+'决定 #'+p.id+' · '+p.instrument)),
        group((window.executionDesk?.entry(p)||'')+company(p.instrument)))+'<div class="p-title"><h2>'+e(title(p))+'</h2>'+caption((p.lot_id?'持仓批次 #'+p.lot_id:'不关联仓位')+' · 记录于 '+stamp(p.initial.at))+'</div>'+
      (live?'<div class="p-panel p-metrics">'+live+'</div>':'')+
      '<div class="p-grid">'+copy+evidence+'</div>'+
      '<section class="p-panel">'+g4Scenarios.render(frame.evaluation,{thesis:t.thesis,disproof:t.disproof,waiting_for:question(t),evidence:q?.reason||p.proposal?.observation})+
      fold('判断与证据历史 · '+p.history.length,events(p),'p-timeline')+'</section>';
  }
  function paint(filter){
    if(window.executionDesk?.active())return '<div id="p-desk" class="p-detail">'+executionDesk.render()+'</div>';
    const p=focus&&find(focus);
    return '<div id="p-desk" class="'+(p?'p-detail':'p-home')+'">'+(p?detail(p):summary(filter))+'</div>';
  }
  function changes(){
    return alerts().sort((a,b)=>Number(b.state==='review')-Number(a.state==='review')).map(p=>[
      flag(p)+title(p)+' · '+change(p),open(p,p.state==='ready'?'核对补证 →':'复核这批 →')]);
  }
  function taskPanel(t){
    const p=plans().find(p=>p.request?.task_id===t.task_id);
    if(p)return '<div class="p-bridge">'+section(caption('来自组合 · '+title(p)+' · v'+p.revision),open(p,'返回原计划 →'))+
      '<h3>'+e(p.request.question)+'</h3>'+hint('本人原判断　'+p.active.terms.thesis)+
      (p.proposal?proposal(p.proposal):'')+
      (ended(p)?'':btn('supply',p.proposal?'继续补证':'提交证据与建议',pid(p),'btn primary'))+'</div>';
    const earlier=plans().find(p=>p.history.some(h=>h.kind==='ask'&&h.data.task_id===t.task_id));
    if(earlier)return '<div class="p-bridge">'+open(earlier,'查看已处理的原计划 · '+title(earlier))+'</div>';
    return t.kind==='manual'&&t.status!=='cancelled'?btn('fromTask','带入组合决策',attr('task',t.task_id)):'';
  }
  function fromMemory(v){
    const related=v.task_id&&plans().find(p=>p.request?.task_id===v.task_id);
    return related?btn('supply','补回原计划 · '+title(related),pid(related)+' '+attr('memory',v.version)):
      btn('fromMemory','从本版判断做决定',attr('memory',v.version)+' '+sym(v.instrument));
  }
  function fromSignal(item,r){
    const existing=plans().find(p=>p.initial.origin?.kind==='strategy'&&p.initial.origin.version===item.edition&&p.instrument===r.instrument);
    return existing?open(existing,'查看组合决定'):btn('fromSignal','带入组合决策',sym(r.instrument)+' '+attr('edition',item.edition));
  }
  const area=(name,label,value='',required=false,limit=2000)=>'<label>'+e(label)+'<textarea rows="2" name="'+name+'" maxlength="'+limit+'" '+(required?'required':'')+'>'+e(value)+'</textarea></label>';
  const options=(name,label,values,selected)=>'<label>'+e(label)+'<select name="'+name+'">'+values.map(([v,t])=>'<option value="'+e(v)+'"'+(String(selected)===String(v)?' selected':'')+'>'+e(t)+'</option>').join('')+'</select></label>';
  const ref=p=>({plan:p.id,expected_version:p.version});
  const submit=(payload,request_id=formKey)=>req('/g4/decisions',{...payload,request_id});
  const openAt=async id=>{
    if(dlg.open)dlg.close();
    if(screen!=='log')await act({dataset:{do:'nav',key:'log'}});
    window.executionDesk?.clear();
    focus=id;
    await refresh();
    window.scrollTo(0,0);
  };
  function parameters(t,s,lotId,synthetic){
    const supported=['NASDAQ:MU','NASDAQ:NVDA','NASDAQ:AMD'].includes(s)&&!synthetic;
    const rule=supported?'<details class="p-fold" '+(t.rule?'open':'')+'><summary>自动核对调整后毛利率指引</summary>'+
      hint('需要同一财季的 Non-GAAP 毛利率指引区间。两个字段均留空即可取消。')+
      duo(field('目标财季','quarter',t.rule?.quarter||'','text','pattern="FY[0-9]{4}Q[1-4]" placeholder="FY2027Q2"'),
        field('中点严格低于 %','threshold',t.rule?.threshold||'','number','step="any" max="100" placeholder="58"'))+'</details>':'';
    return area('waiting_for','下一步等什么？',t.waiting_for||'',false,500)+
      area('disproof','什么情况会让我改判？',t.disproof||'')+
      duo(field('计划期限 · UTC','horizon',t.horizon||'','date',''),field('复查日 · UTC','review_on',t.review_on||'','date',''))+
      rule+fold('基准、资金与不动方案',field('到期比较基准','benchmark',t.benchmark||'','text','maxlength="96" placeholder="可留空，如 NYSE:SPY"')+
        field('资金来源','funding',t.funding||'','text','maxlength="300"')+
        field('如果不做调整','unchanged',t.unchanged||'','text','maxlength="500" placeholder="默认保留当时数量或继续空仓"'))+
      (window.executionDesk?.fields(t.execution)||'')+g4Scenarios.fields({instrument:s,lot_id:lotId,scenario:t.scenario,synthetic});
  }
  function terms(f){
    if(!!f.quarter!==!!f.threshold)throw Error('自动复核需要同时写明财季和复核线。也可全部留空。');
    return {thesis:f.thesis||f.words,waiting_for:f.waiting_for||'',disproof:f.disproof||'',
      horizon:f.horizon||null,review_on:f.review_on||null,benchmark:f.benchmark||'',funding:f.funding||'',
      unchanged:f.unchanged||'',rule:f.quarter?{quarter:f.quarter,threshold:f.threshold}:null,execution:window.executionDesk?.read(f),scenario:g4Scenarios.read(f)};
  }
  function startForm(s,lot,linked={}){
    const {origin,seed={},price=null,synthetic=false}=linked;
    const stocks=[...new Set([...portfolio().map(p=>p.instrument),...board.watchlist.map(w=>workspace.norm(w.instrument)),...Object.keys(board.g1.quotes)])].filter(v=>!v.startsWith('CASH:'));
    const symbol=s||stocks[0],fixed=!!s;
    const version=book().version;
    const pick=instrument=>options('lot','持仓批次',[['','独立观察 · 不关联持仓'],...portfolio().filter(p=>p.instrument===instrument&&!p.is_cash).map(p=>[p.lot_id,p.lot+' · '+p.quantity+' '+p.currency])],lot||'');
    const fixedLot=!!lot||!!price||synthetic;
    const currentLot=lot?pos(lot):null;
    if(lot&&(!currentLot||currentLot.instrument!==symbol))throw Error('原持仓批次已退出，请重新核对。');
    const title=origin?'从'+({memory:'研究判断',task:'课题',strategy:'策略信号'})[origin.kind]+'进入组合':'新建决定';
    modal(title,
      (fixed?caption(symbol+' · '+(linked.title||'本人记录')):options('instrument','交易工具',stocks.map(k=>[k,k]),symbol))+
      (fixedLot?hint(currentLot?'关联 '+currentLot.lot+' · 批次 #'+lot:synthetic?'合成候选，只做独立演练。':'独立观察'):
        '<div id="p-picker">'+pick(symbol)+'</div>')+
      area('words','这一笔，我在等什么？',seed.thesis||'',true)+
      options('intent','本人初判',Object.entries(choices),lot?'hold':'wait')+
      hint('可只写一句话。未设核验规则或时间时仅作记录。选择只研究、跳过或否决会直接保留理由。')+
      '<details class="p-fold"><summary>条件、期限与情景 · 可选</summary><div id="p-params">'+parameters(seed,symbol,lot,synthetic)+'</div></details>',
      '保存本人初判',async f=>{
        const res=await submit({action:'start',expected_version:0,book_version:version,
          instrument:f.instrument||symbol,lot_id:fixedLot?Number(lot)||null:Number(f.lot)||null,words:f.words,
          intent:f.intent,terms:terms(f),origin:origin||null,price_plan:price?.plan_id||null,
          quick:['study','skip','reject'].includes(f.intent)});
        await openAt(res.plan);notify(res.revision?'已记录选择，持仓不变':'初判已保存，可以展开二次审查');
      });
    const form=$('#action-form');
    form.elements.instrument?.addEventListener('change',ev=>{
      $('#p-picker').innerHTML=pick(ev.target.value);
      $('#p-params').innerHTML=parameters(seed,ev.target.value,null,synthetic);
    });
    $('#p-picker')?.addEventListener('change',ev=>{
      const old=new FormData(form);
      const params=Object.fromEntries(old);
      const values={...params,rule:{quarter:params.quarter,threshold:params.threshold},execution:window.executionDesk?.read(params),scenario:g4Scenarios.read(params)};
      $('#p-params').innerHTML=parameters(values,form.elements.instrument?.value||symbol,ev.target.value,synthetic);
    });
  }
  function confirmForm(p,action){
    const x=p.active||p.initial,termsNow=x.terms,version=book().version,drop=action==='drop';
    const keep=action==='keep';
    const preferred=drop?'abandon':action==='wait'?'wait':x.choice;
    const t={...termsNow};
    if(p.state==='due'&&t.review_on&&t.review_on<=new Date().toISOString().slice(0,10))t.review_on=null;
    const proposalText=p.proposal?proposal(p.proposal)+hint(keep?'沿用原判断，请说明不采纳建议的原因。':'修订草稿已填入，修改或保留原话后再确认。'):'';
    modal(drop?'放弃这项计划':p.revision?'本人复核 · v'+p.revision+' → v'+(p.revision+1):'确认决定',
      caption(title(p)+' · '+p.instrument)+hint('本人原话　'+p.initial.words)+
      (drop?hint('放弃只结束这条决定。已有仓位、价格提醒和研究记录均保留。'):
      proposalText+options('choice','最终选择',Object.entries(choices),preferred)+
      area('thesis','本版理由',keep?t.thesis:p.proposal?.proposed||t.thesis,true))+
      area('reason',p.revision||drop?'这一次为什么这么决定？':'改判理由 · 变化时必填','',!!p.revision||drop)+
      (drop?'':parameters(t,p.instrument,p.lot_id,p.initial.origin?.synthetic)),
      drop?'确认放弃':'本人确认并保存',async f=>{
        const result=await submit({...ref(p),action:'confirm',book_version:version,choice:drop?'abandon':f.choice,
          terms:drop?termsNow:terms(f),reason:f.reason,proposal:p.proposal?.seq||null});
        await openAt(p.id);notify('已保存 v'+result.revision+' · 持仓不变');
      });
  }
  function ask(p){
    const next=p.active.terms.waiting_for||p.active.terms.disproof;
    modal('补证交给研究课题',caption(title(p)+' · v'+p.revision)+hint(change(p))+
      area('question','最需要补哪一项证据？',next.slice(0,160),true,160),
      '建题并进入研究',async f=>{
        const res=await submit({...ref(p),action:'ask',question:f.question});
        dlg.close();await refresh();await act({dataset:{do:'record',id:res.task_id}});
      });
  }
  function supply(p,version){
    const v=version&&board.g3.memory.items.find(x=>x.version===Number(version)&&x.task_id===p.request.task_id);
    if(version&&!v)throw Error('原判断已更新，请重读。');
    const old=p.proposal;
    modal('给原计划补证',caption(title(p)+' · v'+p.revision)+hint(p.request.question)+
      field('证据出处与定位','locator',v?v.report_id+' · 判断 v'+v.version:old?.locator||'','text','required maxlength="500" placeholder="材料名、表格或段落"')+
      field('来源公开日 · 可留空','published_at',old?.published_at||'','date','')+
      area('observation','新增事实或摘录',v?.quotes?.[0]?.quote||v?.hypothesis||old?.observation||'',true)+
      area('proposed','建议怎样修订判断？',v?.hypothesis||old?.proposed||'',true)+
      hint('以本人补充材料保存，回到组合后再决定是否更新。'),
      '带回原计划',async f=>{
        await submit({...ref(p),action:'supply',task_id:p.request.task_id,locator:f.locator,observation:f.observation,
          proposed:f.proposed,published_at:f.published_at||null,memory_version:v?.version||null});
        await openAt(p.id);notify('补证已返回，原版仍生效');
      });
  }
  function syntheticTask(tid){
    return !!tid&&(board.g2.links.some(x=>x.task_id===tid&&x.kind==='strategy'&&x.source==='demo')||
      plans().some(p=>p.initial.origin?.synthetic&&p.history.some(h=>h.kind==='ask'&&h.data.task_id===tid)));
  }
  const future=d=>d&&d>new Date().toISOString().slice(0,10)?d:null;
  function link(d){
    if(d.p==='fromMemory'){
      const v=board.g3.memory.items.find(x=>x.version===Number(d.memory)&&x.instrument===d.symbol);
      if(v)return {s:d.symbol,synthetic:syntheticTask(v.task_id),lot:board.items.find(t=>t.task_id===v.task_id)?.lot_id,
        origin:{kind:'memory',version:v.version},title:v.report_id+' · 判断 v'+v.version,
        seed:{thesis:v.hypothesis,disproof:v.disproof,waiting_for:v.next_step,review_on:future(v.due)}};
    }
    if(d.p==='fromTask'){
      const t=board.items.find(x=>x.task_id===d.task),ctx=board.day.contexts[d.task];
      if(t)return {s:t.instrument,synthetic:syntheticTask(t.task_id),lot:t.lot_id,origin:{kind:'task',task_id:d.task,version:t.version,notebook_version:ctx.notebook_version},
        title:t.target.question,seed:{thesis:ctx.judgment,disproof:ctx.disproof,waiting_for:ctx.waiting_for||t.target.question}};
    }
    if(d.p==='fromSignal'){
      const x=board.g2.strategy;
      const r=x.latest.signals.concat(x.latest.candidates).find(v=>v.instrument===d.symbol);
      if(r&&x.edition===Number(d.edition))return {s:d.symbol,synthetic:x.source==='demo',origin:{kind:'strategy',version:x.edition},
        title:x.version+' · '+x.latest.date+' · v'+x.edition,seed:{thesis:r.responses?.find(v=>v.action==='initial'&&v.edition===x.edition)?.note||''}};
    }
    throw Error('来源已更新，请重新查看。');
  }
  async function click(d){
    const p=d.plan&&find(d.plan);
    if(d.plan&&!p)throw Error('请刷新后查阅该版本。');
    if(['fromTask','fromMemory','fromSignal'].includes(d.p)){
      const data=link(d);
      await openAt(0);
      return startForm(data.s,data.lot,data);
    }
    if(d.p==='fromPrice'){
      const price=pricePlans().find(v=>v.plan_id===Number(d.price));
      if(!price)throw Error('请刷新后检查价格条件。');
      return startForm(price.instrument,price.lot_id,{price,title:'价格提醒 #'+price.plan_id,
        seed:{thesis:price.thesis,waiting_for:price.next_question,disproof:price.invalidation}});
    }
    if(d.p==='start')return startForm(d.symbol,d.lot);
    if(d.p==='open'||d.p==='back'||d.p==='lot')return openAt(p?.id||0);
    if(d.p==='ask')return ask(p);
    if(d.p==='supply')return supply(p,d.memory);
    if(d.p==='exercise'){
      const result=await submit({...ref(p),action:'exercise',case:d.case},uid());
      await refresh();notify(result.version===p.version?'这版已经核过，无重复提醒':'已核对模拟公告，只更新对应批次');
      return;
    }
    if(['wait','drop','confirm','keep'].includes(d.p))return confirmForm(p,d.p);
  }
  document.addEventListener('click',ev=>{
    const b=ev.target.closest('button[data-p]');
    if(b&&board?.g4&&!independent)run(()=>click(b.dataset));
  });
  return {paint,clear,changes,alerts,fromSignal,fromMemory,taskPanel,focused:()=>!!focus||window.executionDesk?.active()};
})();
