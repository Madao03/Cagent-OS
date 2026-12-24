'use strict';

// A selected stream is private to this login. The server owns all quantities,
// event ordering, cutoff decisions and return calculations.
window.executionDesk=(()=>{
  const state={none:'暂无委托',pending:'自报待核',mismatch:'对账有差异',open:'等待成交',partial:'部分成交',
    filled:'全部成交',cancelled:'已撤销',expired:'已到期',rejected:'已拒绝',mixed:'多笔委托'};
  function status(x){
    if(x.state==='cancelled'&&Number(x.filled)>0)return '部分成交，余量已撤';
    if(x.state==='expired'&&Number(x.filled)>0)return '部分成交，余量到期';
    return state[x.state];
  }
  const categories={executed:'有成交',pending:'待核对',skip:'跳过',reject:'否决',abandon:'放弃',
    study:'只研究',unfilled:'未成交',hold:'持有',waiting:'等待'};
  const decisions={wait:'等待条件',watch:'空仓观察',add:'考虑增加',reduce:'考虑减少',replace:'考虑替换',...categories};
  const kind={intent:'操作意图',self_report:'本人自报',timeout:'核对超时',order:'模拟委托',fill:'成交',
    cancel:'撤销',reject:'拒绝',expire:'委托到期',balance:'余量对账',outcome:'期末结果'};
  const axes={
    research:['研究判断',{supported:'得到支持',refuted:'出现反证',unclear:'证据不足'}],
    planning:['计划设计',{fit:'合适',adjust:'需要调整',unclear:'暂难判断'}],
    execution:['实际执行',{matched:'符合计划',deviated:'存在偏差',none:'没有执行',unclear:'待核对'}]
  };
  const side=x=>x==='buy'?'买入':x==='sell'?'卖出':'';
  const hint=t=>'<p class="p-hint">'+e(t)+'</p>';
  const chip=(t,hot=false)=>'<span class="p-chip'+(hot?' p-hot':'')+'">'+e(t)+'</span>';
  const group=h=>'<div class="p-tools">'+h+'</div>';
  const line=(l,r)=>'<div class="p-line">'+l+r+'</div>';
  const fold=(label,body)=>'<details class="p-fold"><summary>'+e(label)+'</summary>'+body+'</details>';
  const panel=(id,title,tool,body)=>'<section id="'+id+'" class="p-panel">'+line('<h2>'+e(title)+'</h2>',tool)+body+'</section>';
  const btn=(a,t,extra='',cls='p-link')=>'<button type="button" class="'+cls+'" data-ex="'+a+'" '+extra+'>'+e(t)+'</button>';
  const stamp=s=>s?new Date(s).toISOString().slice(0,19).replace('T',' '):'—';
  const display=n=>n==null?'—':String(n);
  const rounded=(n,unit='')=>n==null?'—':Number(n).toLocaleString('zh-CN',{maximumFractionDigits:2})+unit;
  const pct=n=>rounded(n,'%');
  const metrics=rows=>'<div class="p-metrics">'+rows.map(([label,value])=>'<div><small>'+e(label)+'</small><b>'+e(display(value))+'</b></div>').join('')+'</div>';
  const planList=()=>board.g4.items.filter(p=>p.active).sort((a,b)=>a.id-b.id);
  const selectedPlan=id=>planList().find(p=>p.id===id);
  const sample=p=>board.g4b.exercise&&p.id<=4?'BTC0'+(p.id+4):code(p.instrument);
  const title=p=>sample(p)+' · '+(p.lot||'独立观察');
  const streams=(id,rev)=>board.g4b.streams.filter(s=>s.plan===id&&s.revision===rev);
  const scope=({plan,revision,account,venue})=>({plan,revision,account,venue});
  const active=()=>!!view&&!!board?.g4b&&!independent;
  let view=null,mode='live',initial=true;
  function clear(){view=null;mode='live';}
  function reset(){clear();initial=true;}

  function fields(x){
    const p=x||{};
    const num=(key,label)=>field(label,'ex_'+key,p[key]??'','text','inputmode="decimal" maxlength="29"');
    return fold('事前执行计划 · 可选',hint('用于复盘时比较计划和实际。等待截止与计划期限均按 UTC 零点。费用未知留空。')+
      duo('<label>计划方向<select name="ex_side"><option value="">未定</option>'+['buy','sell'].map(s=>
        '<option value="'+s+'" '+(s===p.side?'selected':'')+'>'+side(s)+'</option>').join('')+'</select></label>',
        num('qty','计划数量'))+
      duo(num('price','计划价格'),field('等待截止日','ex_expires_on',p.expires_on||'','date',''))+
      duo(num('capital','另投入的现金'),num('benchmark_cost','基准每单位往返成本')));
  }
  function read(f){
    const plan={};
    for(const k of ['side','qty','price','expires_on','capital','benchmark_cost']){
      const v=f['ex_'+k]?.trim();
      if(v)plan[k]=v;
    }
    return Object.keys(plan).length?plan:null;
  }
  function defaultScope(p,revision=p.revision){
    const choices=streams(p.id,revision);
    return choices.find(s=>s.account==='paper'&&s.venue==='OKX')||choices[0]||
      {plan:p.id,revision,account:'paper',venue:p.instrument.split(':')[0]};
  }
  function entry(p){
    if(!board.g4b||!board.g4)return '';
    if(p)return p.active?btn('entry','执行与复盘',attr('plan',p.id),'btn'):'';
    const plans=planList();
    if(!plans.length)return '';
    return '<div class="p-demo">'+line('<div><b>执行与复盘</b>'+hint('查看已确认的决定、模拟回报和到期结果。未成交也能复盘。')+'</div>',
      btn('entry','查看执行与复盘 →','','btn'))+'</div>';
  }
  async function fetchView(target,next,custom){
    const payload=scope(target);
    if(next==='later'||next==='cutoff'){
      payload.at=target.horizon+'T00:00:00Z';
      if(next==='later')payload.known_at=board.as_of;
    }
    if(next==='custom')Object.assign(payload,custom||{at:target.at,known_at:target.known_at});
    const data=await req('/g4b/replay',payload);
    view=data;
    mode=next;
  }
  async function sync(){
    if(initial&&board.g4b.exercise&&selectedPlan(2))await fetchView(defaultScope(selectedPlan(2),1),'live');
    else if(view)await fetchView(view,mode);
    initial=false;
  }
  function chooser(v){
    const plans=planList();
    const options=plans.map(p=>btn('select',title(p),attr('plan',p.id)+' aria-pressed="'+(p.id===v.plan)+'"','b-tab')).join('');
    return '<nav aria-label="选择已确认的决定" class="b-tabs">'+options+'</nav>';
  }
  function manage(v){
    const pick=(label,name,opts)=>'<label>'+e(label)+'<select name="'+name+'">'+opts.map(([key,text])=>
      '<option value="'+e(key)+'">'+e(text)+'</option>').join('')+'</select></label>';
    const versions=selectedPlan(v.plan).history.filter(h=>h.kind==='confirm').reverse().map(h=>[h.data.revision,'v'+h.data.revision+' · '+stamp(h.at)+' UTC']);
    const account=(key,label)=>field(label,key,v[key],'text','required maxlength="96" pattern="[A-Za-z0-9][A-Za-z0-9_.:\\-]*"');
    modal('选择版本与模拟账户',pick('已确认的决定版本','revision',versions)+'<div id="b-accounts"></div>'+
      duo(account('account','模拟账户代号'),account('venue','场所代号'))+
      hint('每个版本、账户与场所分别核算。只用模拟代号，首次保存回报后才会记住。'),
      '查看记录',async f=>{
        await fetchView({plan:v.plan,revision:Number(f.revision),account:f.account,venue:f.venue},'live');
        dlg.close();paint();
      });
    const form=$('#action-form').elements;
    form.revision.value=v.revision;
    function update(){
      const list=streams(v.plan,Number(form.revision.value));
      $('#b-accounts').innerHTML=pick('已记录的模拟账户','ledger',[['','使用下方代号'],...list.map((s,i)=>[i,s.account+' · '+s.venue])]);
      form.ledger.onchange=()=>{
        const s=list[form.ledger.value];
        if(s){form.account.value=s.account;form.venue.value=s.venue;}
      };
    }
    form.revision.onchange=update;update();
  }
  function customTime(v){
    const input=(name,label)=>field(label,name,stamp(v[name]).replace(' ','T'),'datetime-local','step="1" required');
    modal('自定回放时间',hint('均按 UTC 填写。先选要复核的发生时点，再选允许看到的最晚入库时间。')+
      input('at','发生截至')+input('known_at','入库截至'),'查看当时记录',async f=>{
        await fetchView(v,'custom',{at:f.at+'Z',known_at:f.known_at+'Z'});
        dlg.close();paint();
      });
  }
  function controls(v){
    const choice=(k,label)=>btn(k,label,'aria-pressed="'+(k===mode)+'"','b-tab');
    const due=v.horizon&&Date.parse(v.horizon+'T00:00:00Z')<=Date.parse(board.as_of)&&Date.parse(v.horizon+'T00:00:00Z')>Date.parse(v.confirmed_at);
    return line(group('<b>执行时间线</b>'+chip(status(v.execution),v.execution.pending||v.execution.state==='mismatch')),
      '<div class="b-tabs" role="group" aria-label="回放时点">'+choice('live','最新记录')+
      (due?choice('cutoff','到期时所见')+choice('later','补录后重看'):'')+choice('custom','自定时点')+'</div>')+
      hint('发生截至 '+stamp(v.at)+'　·　入库截至 '+stamp(v.known_at)+' UTC'+(mode==='live'?'':'　·　历史只读'));
  }

  function describe(x){
    const parts=[];
    if(x.kind==='order')parts.push(side(x.side)+' '+x.qty+(x.price?' @ '+x.price:''));
    if(x.order_id)parts.push('委托 '+x.order_id);
    if(x.kind==='fill')parts.push(x.qty+' @ '+x.price,'费用 '+(x.fee??'待核'));
    else if(x.kind!=='order'&&x.qty!=null)parts.push((x.kind==='balance'?'余量 ':'数量 ')+x.qty);
    if(x.kind==='outcome'){
      if(x.low)parts.push('期间最低 '+x.low);
      if(x.price)parts.push('期末 '+x.price);
      if(x.benchmark_price)parts.push('基准期末 '+x.benchmark_price);
      if(x.benchmark_cost)parts.push('基准成本 '+x.benchmark_cost);
    }
    if(x.expires_at)parts.push('到期 '+stamp(x.expires_at));
    if(x.replaces)parts.push('更正 '+x.replaces);
    if(x.replaced_by)parts.push('已由 '+x.replaced_by+' 更正');
    if(x.note)parts.push(x.note);
    return parts.join(' · ');
  }
  function timeline(v){
    const row=(time,label,copy,received,tag='')=>'<li><time>'+e(stamp(time).slice(5,16))+'</time><div><b>'+e(label)+'</b> '+tag+
      (copy?'<p>'+e(copy)+'</p>':'')+
      (received?'<small>发生 '+e(stamp(time))+'　入库 '+e(stamp(received))+'</small>':'')+'</div></li>';
    const plan=v.terms.execution||{};
    const before=[decisions[v.choice],side(plan.side),plan.qty&&'计划 '+plan.qty,plan.price&&'参考价 '+plan.price,
      plan.expires_on&&'等到 '+plan.expires_on,v.horizon&&'复盘 '+v.horizon].filter(Boolean).join(' · ');
    const sorted=v.history.concat(v.repeated.map(r=>({...r,at:r.seen,seq:Infinity})))
      .sort((a,b)=>Date.parse(a.at)-Date.parse(b.at)||a.seq-b.seq);
    const history=sorted.map(x=>{
      if(x.seen)return '<li class="b-duplicate"><time>'+e(stamp(x.seen).slice(5,16))+
        '</time><div>'+e('重复 '+x.event_id+' · 已去重，未重复记账')+'</div></li>';
      const late=v.horizon&&Date.parse(x.at)<=Date.parse(v.horizon)&&Date.parse(x.ingested_at)>Date.parse(v.horizon);
      return row(x.at,kind[x.kind]+' · '+x.event_id,describe(x),x.ingested_at,
        (late?chip('到期后入库',true):'')+(x.replaced_by?chip('原记录'):
          mode==='live'&&x.kind!=='order'&&x.kind!=='outcome'?btn('correct','更正',attr('ref',x.event_id)):''));
    }).join('');
    return '<section class="p-panel" id="b-timeline">'+controls(v)+'<ol class="b-history">'+
      row(v.initial_at,'本人初判',v.words)+row(v.confirmed_at,'确认决定 · v'+v.revision,before)+
      history+'</ol>'+(!history?hint('这段时间还没有模拟回报。'):'')+
      fold('当时的理由与不动方案',hint(v.terms.thesis)+hint(v.reason||v.terms.waiting_for)+
        hint('失效条件　'+(v.terms.disproof||'未写明'))+hint(v.unchanged)+
        hint('本版确认于 '+stamp(v.confirmed_at)+' UTC · 另投现金 '+display(plan.capital)+' · 基准成本 '+display(plan.benchmark_cost)))+'</section>';
  }
  function takeaway(v){
    const x=v.execution,o=v.outcome;
    if(x.state==='mismatch')return '待核对。'+x.gaps[0]+'。';
    if(x.pending)return '自报仍待核对，未把自报数量计入成交。';
    if(x.orders.length===1&&x.orders[0].state==='cancelled'){
      const order=x.orders[0];
      return '委托'+side(order.side)+' '+order.qty+'，实际成交 '+order.filled+'，撤销 '+order.cancelled+'。本版余量 '+display(x.position)+'。';
    }
    if(o.due&&o.category==='unfilled')return '截至复盘日未成交，计划价不计作成交价。';
    if(o.due&&o.vs_hold_pp!=null)return '到期净收益 '+pct(o.actual_pct)+'，较不动方案'+
      (Number(o.vs_hold_pp)>0?'多 ':Number(o.vs_hold_pp)<0?'少 ':'相差 ')+rounded(Math.abs(Number(o.vs_hold_pp)))+' 个百分点。';
    return o.deviation.summary;
  }
  function reconciliation(v){
    const x=v.execution;
    const pending=x.pending||x.state==='mismatch';
    const orders=x.orders.map(o=>'<div class="b-order">'+line('<b>'+e(o.order_id+' · '+side(o.side)+' '+o.qty+(o.price?' @ '+o.price:''))+'</b>',chip(status(o)))+
      hint((pending&&!Number(o.filled)?'成交量待核':'已成 '+o.filled+'　未成 '+o.unfilled)+
        (Number(o.cancelled)?'（已撤 '+o.cancelled+'）':'')+(!pending?'　仍挂单 '+o.remaining:'')+
        (o.average_price?'　均价 '+o.average_price:''))+'</div>').join('');
    const summary=metrics([['期初数量',x.opening],['累计买入',pending&&!x.fills.length?null:x.bought],
      ['累计卖出',pending&&!x.fills.length?null:x.sold],['本版推算余量',x.position]]);
    const a=v.anchor;
    const note=a?hint('组合快照 '+a.quantity+'（'+stamp(a.at).slice(0,10)+'）　·　同批次推算余量 '+display(a.position)+
      (a.other_activity?'，含其他决定的成交':'')):hint('独立观察，不关联持仓批次。');
    const report=x.balance==null?hint('尚无余量回报。流水推算不更改组合快照。'):
      hint('回报余量 '+x.balance+'　·　差额 '+display(x.difference)+'　·　'+stamp(x.balance_at)+' UTC');
    let gaps=x.gaps;
    if(x.pending&&gaps.some(g=>g.startsWith('自报待核'))){
      const needs=[];
      if(gaps.some(g=>g.includes('缺对应的成交回报')))needs.push('成交回报');
      if(gaps.some(g=>g.includes('最新余额')))needs.push('最新余额');
      gaps=[(gaps.some(g=>g.startsWith('核对超时'))?'核对超时，':'自报待核，')+'请补充'+needs.join('和'),
        ...gaps.filter(g=>!g.startsWith('自报待核')&&!g.startsWith('核对超时'))];
    }
    return panel('b-execution','本批次对账',chip(x.reconciled?'余量相符':pending?'等待核对':'流水推算',pending),
      summary+orders+report+note+(gaps.length?'<div class="b-warning">'+e(gaps.join('。'))+'</div>':''));
  }
  function outcome(v){
    const o=v.outcome,d=o.deviation,plan=v.terms.execution||{};
    const gaps=o.gaps.filter(g=>!v.execution.gaps.includes(g));
    const title=o.due?'到期复盘':'计划与实际';
    const deviation=hint((d.planned_qty?'原计划 '+side(plan.side)+' '+d.planned_qty+'　·　':'')+d.summary);
    const returns=o.due?hint('截至 '+v.horizon+' 00:00 UTC')+metrics([['实际净收益',pct(o.actual_pct)],['不动方案',pct(o.hold_pct)],['约定基准',pct(o.benchmark_pct)],
        [o.category==='executed'?'相对不动':'机会成本',rounded(o.category==='executed'?o.vs_hold_pp:o.opportunity_cost_pp,' pp')]])+
      hint((o.low?'期间最低 '+o.low+'　·　':'')+'期末 '+display(o.end_price)+'　·　基准 '+(o.benchmark||'未指定'))+
      (o.cash_result!=null?'<p class="b-cash">'+e('未参与，保留现金 '+display(o.capital)+' · 现金收益 '+o.cash_result+'（'+pct(o.cash_pct)+'）')+'</p>':'')+
      (o.vs_benchmark_pp!=null?hint('相对基准 '+rounded(o.vs_benchmark_pp,' 个百分点')):''):
      hint(v.horizon?'复盘截至 '+v.horizon+' 00:00 UTC。到期后按当时的可见信息比较。':'未约定期限，保留记录，暂不计算收益。');
    const notes=fold('执行偏差与核算依据',metrics([['成交均价',rounded(d.average_price)],['量差 · 对计划',d.vs_plan_qty],
      ['价差 · 对计划',rounded(d.vs_plan_price)],['价差 · 对委托',rounded(d.vs_order_price)]])+
      hint('成交费用 '+display(o.fees)+'　·　起始价 '+display(o.start_price)+'　·　期初资金 '+display(o.capital))+
      hint('基准起止 '+display(o.benchmark_start)+' → '+display(o.benchmark_end)+'　·　基准成本 '+display(o.benchmark_cost))+
      hint(v.unchanged)+hint(o.method));
    return panel('b-outcome',title,chip(categories[o.category],o.category==='pending'),deviation+returns+
      (gaps.length?'<div class="b-warning">'+e(gaps.join('。'))+'</div>':'')+
      (mode==='live'&&o.due?btn('outcome',v.events.some(x=>x.kind==='outcome')?'更正期末结果':'补录期末结果'):'')+notes);
  }
  function reviews(v){
    const rows=v.reviews.map(r=>{
      const prior=r.basis.outcome;
      return '<article class="b-order">'+line('<b>第 '+r.number+' 版</b>',hint(stamp(r.at)+' UTC'))+
        group(Object.entries(axes).map(([k,[title,opts]])=>chip(title+' · '+opts[r[k]])).join(''))+
        '<p>'+e(r.reason)+'</p>'+(r.follow_up?hint('下次核对　'+r.follow_up):'')+
        fold('保留当时的核算结果',hint('回报版本 '+r.basis.version+' · '+categories[prior.category]+' · '+prior.deviation.summary)+
          hint('实际 '+pct(prior.actual_pct)+' · 不动 '+pct(prior.hold_pct)+' · 基准 '+pct(prior.benchmark_pct))+
          (prior.gaps.length?hint(prior.gaps.join('。')):''))+'</article>';
    });
    return panel('b-reviews','个人复盘',mode==='live'?btn('review',rows.length?'补一版复盘':'写复盘','','btn'):'',
      rows.length?rows[0]+(rows.length>1?fold('历史复盘 · '+(rows.length-1),rows.slice(1).join('')):''):
        hint('研究判断是否成立，计划是否合适，实际执行有没有偏差？三项分别记录。'));
  }
  function review(v){
    const selects=Object.entries(axes).map(([key,[label,opts]])=>'<label>'+e(label)+'<select name="'+key+'" required>'+
      '<option value="">请选择</option>'+Object.entries(opts).map(([k,t])=>'<option value="'+k+'">'+e(t)+'</option>').join('')+'</select></label>').join('');
    modal('写个人复盘',hint(v.instrument+' · '+v.lot+' · 决定 #'+v.plan+' v'+v.revision+' · '+v.account+' / '+v.venue)+
      hint(v.outcome.deviation.summary)+selects+
      '<label>复盘依据<textarea name="reason" rows="3" maxlength="2000" required></textarea></label>'+
      '<label>下次核对什么 · 可选<textarea name="follow_up" rows="2" maxlength="1000"></textarea></label>'+
      hint('保存当前核算依据和个人判断。补录或更正回报后，仍能查看这一版。'),'保存复盘',async f=>{
        await req('/g4b/reviews',{...scope(v),request_id:formKey,expected_version:v.version,expected_basis:v.basis_id,review_version:v.reviews.length,...f});
        dlg.close();await refresh();notify('已保存本版个人复盘');
      });
  }
  function render(){
    const v=view;
    const p=selectedPlan(v.plan);
    const tools=mode==='live'?group(btn('file','导入文件')+btn('manual','＋ 录入模拟回报','','btn primary')):hint('历史回放 · 选择最新记录可继续录入');
    return '<div id="b-journal" '+attr('plan',v.plan)+' '+attr('mode',mode)+'>'+
      line(group(btn('back','← 组合总览')+'<span class="p-caption">执行与复盘</span>'),
        hint(board.g4b.exercise?'离线演练 · 归一化指数 · 不下单':'仅记录模拟回报 · 不下单'))+chooser(v)+
      '<div class="b-heading">'+line('<div><h1>'+e(title(p))+'</h1>'+group(
        '<button type="button" class="p-link" data-p="open" '+attr('plan',p.id)+'>原决定 #'+p.id+' ↗</button>'+
        btn('manage','v'+v.revision+' · '+v.account+' / '+v.venue+' ▾')+hint(v.instrument+(v.lot_id?' · 批次 #'+v.lot_id:'')))+'</div>',tools)+'</div>'+
      '<p class="b-summary">'+e(takeaway(v))+'</p><div class="b-layout">'+timeline(v)+'<aside>'+reconciliation(v)+outcome(v)+reviews(v)+'</aside></div></div>';
  }
  async function click({ex,plan,ref}){
    if(ex==='back'){g4Book.clear();paint();window.scrollTo(0,0);return;}
    if(ex==='entry'||ex==='select'){
      const p=plan?selectedPlan(Number(plan)):selectedPlan(board.g4b.exercise?2:0)||planList().at(-1);
      if(!p)throw Error('请先确认这笔决定。');
      await fetchView(defaultScope(p),'live');
      paint();if(ex==='entry')window.scrollTo(0,0);return;
    }
    if(!active())return;
    if(ex==='manage')return manage(view);
    if(ex==='custom')return customTime(view);
    if(['live','cutoff','later'].includes(ex)){
      await fetchView(view,ex);paint();return;
    }
    if(mode!=='live')return;
    if(ex==='review')return review(view);
    if(['manual','file','outcome','correct'].includes(ex)){
      const original=ex==='correct'?view.events.find(x=>x.event_id===ref):
        ex==='outcome'?view.events.find(x=>x.kind==='outcome'):null;
      return executionForms.open(view,original?.kind||ex,async result=>{
        await refresh();notify('新增 '+result.added+' 条，重复 '+result.duplicates+' 条已去重');
      },original);
    }
  }
  document.addEventListener('click',ev=>{
    const b=ev.target.closest('button[data-ex]');
    if(b&&board?.g4b&&screen==='log'&&!independent)run(()=>click(b.dataset));
  });
  return {sync,clear,reset,active,entry,render,fields,read};
})();
