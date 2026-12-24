'use strict';

// A single native extension of the authenticated desk. No links to other workspaces.
window.goalTwo=(()=>{
  const labels={ranked:'入选',held:'模拟持有',locked:'已锁定',watching:'等待回踩',triggered:'已触发',expired:'已到期',
    invalidated:'已失效',pending:'缺数据',paused:'暂停',checked:'已检查',unchecked:'未检查',incomplete:'有缺口',
    initial:'个人初判',confirm:'复核记录',research:'已立题'};
  const sources={demo:'合成演练',sample:'公开行情 · 三股回放',local:'时点样本'};
  const fmtNum=(n,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:d,minimumFractionDigits:d}):'—';
  const pct=n=>Number.isFinite(n)?(n>0?'+':'')+fmtNum(n)+'%':'—';
  const pp=n=>Number.isFinite(n)?(n>0?'+':'')+fmtNum(n)+' 个百分点':'—';
  const short=s=>s.split(':').pop();
  const time=s=>s?new Date(s).toISOString().slice(0,16).replace('T',' ')+' UTC':'暂无时间';
  const data=()=>board.g2;
  const tools=html=>'<div class="i-tools">'+html+'</div>';
  const pair=(a,b)=>'<div class="i-row">'+a+b+'</div>';
  const hint=s=>'<p class="i-sub">'+e(s)+'</p>';
  const cap=s=>'<div class="i-cap">'+e(s)+'</div>';
  const fold=(title,html)=>'<details class="i-fold"><summary>'+e(title)+'</summary>'+html+'</details>';
  const bt=(action,label,extra='',cls='link')=>'<button type="button" class="'+cls+'" data-g2="'+action+'" '+extra+'>'+e(label)+'</button>';
  const nav=(symbol,label='个股研究')=>askButton('hub-entity',label,'next','link',attr('symbol',symbol));
  const topic=(tid,label)=>askButton('record',label,'next','link',attr('id',tid));
  const option=(value,label,active)=>'<option value="'+e(value)+'"'+(value===active?' selected':'')+'>'+e(label)+'</option>';
  const grid=entries=>'<div class="i-facts">'+entries.map(([k,v])=>'<div><small>'+e(k)+'</small><strong>'+e(String(v))+'</strong></div>').join('')+'</div>';
  const rows=(headers,list)=>'<div class="i-table"><table><thead><tr>'+headers.map(h=>'<th>'+e(h)+'</th>').join('')+
    '</tr></thead><tbody>'+list.map(vals=>'<tr>'+vals.map(v=>'<td>'+e(String(v??'—'))+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
  const tabs=(type,items,key)=>tools(items.map(([v,title])=>bt(type,title,attr('key',v)+' aria-pressed="'+(v===key)+'"','i-tab')).join(''));
  let current='', signal='', view='signal', daily='brief';
  let welcomeClosed=false;
  function clear(){welcomeClosed=false;current='';signal='';view='signal';daily='brief';window.validationDesk?.reset();}
  // An explicit entry point chooses its destination. Polling and refresh keep
  // the open tab and a portfolio link keeps its own pinned validation run.
  function enterStrategy(tab='signal',symbol=''){
    view=tab;
    if(symbol)signal=symbol;
    window.validationDesk?.reset();
  }
  async function validationSync(entry){
    if(view==='validation'&&window.validationDesk)await validationDesk.sync(entry);
  }
  function job(kind){
    const runtime=data().runtime?.[kind];
    if(runtime){
      const stateText={not_connected:'未接入可用来源',preparing:'准备中',failed:'更新失败',quiet:kind==='strategy'?'已检查，无新触发':'已检查，无新变化',ready:'已就绪'};
      const latest=runtime.last_success?'　·　上次成功 '+time(runtime.last_success):'';
      const retry=runtime.retry_at?'　·　下次补查 '+time(runtime.retry_at):'';
      return hint((kind==='strategy'?'日常策略':'持仓日报')+' · '+stateText[runtime.status]+latest+retry);
    }
    const j=data().jobs[kind];
    return j?.failures?'<p class="i-risk">上次检查失败，保留旧结果。下次补查 '+time(j.retry_at)+'</p>':'';
  }
  function edition(kind,version,sym,label){
    return bt('edition',label,attr('kind',kind)+' '+attr('edition',version)+' '+attr('symbol',sym));
  }
  function links(s){
    const a=data()?.links?.filter(r=>r.instrument===s)||[];
    return a.length?'<h4>来自日报与策略</h4>'+a.map(r=>r.document_id?
      '<div class="r-row r-paper">'+topic(r.task_id,'继续课题')+bt('doc','核对原文 · v'+r.revision,attr('doc',r.document_id)+' '+attr('line',r.paragraph))+
      '<small>'+e(r.title)+' · '+e(r.source)+'</small></div>':'<div class="r-row r-paper">'+
      topic(r.task_id,'继续课题')+edition(r.kind,r.edition,s,(r.kind==='brief'?'日报':(sources[r.source]||'策略')+' · P2b')+' · v'+r.edition+' 当时依据')+
      '<small>'+e(r.note)+'</small></div>').join(''):'';
  }
  function article(d,tag=''){
    const when=d.published_at?time(d.published_at):'公开时间待核';
    const src=d.synthetic?'':bt('doc','核对原文',attr('doc',d.id)+' '+attr('line',d.paragraph));
    return '<article class="i-evidence">'+pair('<b>'+e(d.title)+'</b>',src)+
      hint(d.source+' · '+when+' · v'+d.revision+' · 第 '+d.paragraph+' 段'+(tag?' · '+tag:''))+
      '<blockquote>'+e(d.excerpt)+'</blockquote>'+
      (d.duplicates?.length?hint('已合并 '+d.duplicates.length+' 份同文材料，按一份证据计。'):'')+
      (d.inferred_instruments?.length?hint('文本提及 '+d.inferred_instruments.join('、')+'，关联待确认。'):'')+'</article>';
  }
  async function documentView(d){
    const x=await req('/g2/document/'+encodeURIComponent(d.doc));
    const a=x.url && /^https:\/\//.test(x.url)?'<a class="link" href="'+e(x.url)+'" target="_blank" rel="noopener noreferrer">在来源站打开 ↗</a>':'';
    modal('核对原文 · v'+x.revision,'<div class="i-body">'+cap(x.source)+'<h3>'+e(x.title)+'</h3>'+
      hint(x.locator)+a+hint('公开 '+time(x.published_at)+' · 收到 '+time(x.received_at))+
      hint(x.is_latest?'当前版本':'此版本已更正，仅供回查')+
      '<div class="i-doc">'+(d.raw==='1'?x.original:x.text).split(/\r?\n/).map((line,i)=>'<p'+(i+1===Number(d.line)?' class="i-mark"':'')+'><small>'+ (i+1)+'</small> '+e(line)+'</p>').join('')+'</div></div>','',null);
    dlg.querySelector('.i-mark')?.scrollIntoView({block:'center'});
  }
  function controls(kind,r){
    const meta=attr('kind',kind)+' '+attr('symbol',r.instrument);
    const written=r.responses||[],task=written.find(v=>v.task_id);
    const b=(op,name,cls)=>bt('decide',name,meta+' '+attr('action',op),cls);
    const blocked=kind==='strategy'&&['invalidated','expired','pending','paused'].includes(r.state);
    return (written.length?'<div class="i-trail">'+written.map(v=>'<p><b>'+e(labels[v.action])+' · v'+v.edition+'</b> '+e(v.note)+'</p>').join('')+'</div>':'')+
      tools((kind==='strategy'&&(!board.g4?!written.length:data().strategy.reviews[r.instrument]?.locked)?b('initial','写下初判','btn'):'')+
        b('confirm','记录复核')+(task?topic(task.task_id,'继续研究课题')+'<button type="button" class="link" data-g1="todo" data-kind="review" '+attr('task',task.task_id)+'>安排复核</button>':blocked?'':b('research','＋ 转研究课题','btn primary'))+
        (r.instrument.includes(':DEMO')?'':nav(r.instrument)));
  }
  function selectRow(kind,item,s){
    return (kind==='brief'?item.rows:[...item.latest.signals,...item.latest.candidates]).find(r=>r.instrument===s);
  }
  function decide(d){
    const item=data()[d.kind],r=selectRow(d.kind,item,d.symbol),isResearch=d.action==='research';
    const title=isResearch?'转为独立研究课题':d.action==='initial'?'写下个人初判':'记录复核';
    const question=r.question||'回踩后，盈利预期和交付能否支持原判断？';
    modal(title,cap(d.symbol+' · '+(d.kind==='brief'?'日报':sources[item.source])+' · v'+item.edition)+
      (isResearch?field('研究问题','question',question,'text','required maxlength="160"'):'')+
      (!isResearch&&d.kind==='strategy'&&item.validation?'<label>本版模拟选择<select name="choice"><option value="">只记录文字</option><option value="include">纳入</option><option value="skip">跳过</option><option value="veto">否决</option></select></label>':'')+
      note(isResearch?'当前假设与下一步':d.action==='confirm'?'判断是否改变，接下来核对什么？':'你如何看待这条信号？',true)+
      hint('保留当时的证据和版本。操作只影响本人的研究记录，不修改计划或持仓。'),
      isResearch?'建立课题':'保存',async f=>{
        const result=await req('/g2/act',{request_id:formKey,kind:d.kind,instrument:r.instrument,edition:item.edition,
          expected_version:r.responses.length,action:d.action,note:f.note,question:f.question||'',choice:f.choice||undefined});
        dlg.close();await refresh();
        if(result.task_id)await act({dataset:{do:'record',id:result.task_id}});
        else notify('已保存个人记录');
      });
  }
  function attribution(r,archive=false){
    const baseline=r.memory.map(v=>'<div class="i-history">'+cap(v.kind+' · '+v.label+' · v'+v.version)+
      '<p>'+e(v.thesis)+'</p>'+(v.counter?hint('反证条件　'+v.counter):'')+'</div>').join('');
    const checks=(r.checks||[]).map(c=>'<div class="i-question">'+pair('<b>'+e(({review:'复核原判断',due:'复核已到期',gap:'尚待补证',quiet:'未触发',waiting:'等待复核'})[c.status])+'</b>',
      c.line?bt('doc','核对公告第 '+c.line+' 行',attr('doc',c.document)+' '+attr('line',c.line)+' data-raw="1"'):'')+
      hint(c.thesis)+'<p>'+e(c.reason)+'</p>'+(c.quote?'<blockquote>'+e(c.quote)+'</blockquote>':'')+
      (c.formula?hint('计算式　'+c.formula):'')+(archive?'':'<button type="button" class="link" data-g1="filings">处理公告跟踪 →</button>')+'</div>').join('');
    const evidence=r.evidence.map(d=>article(d,d.window)+hint(d.category+' · '+d.cue+
      (d.memory_index!=null?' · 关联'+r.memory[d.memory_index].kind+'「'+r.memory[d.memory_index].label+'」':''))).join('');
    return '<div class="i-body">'+pair('<h3>'+e(r.instrument)+'</h3>',cap(r.held?'持仓':'自选'))+
      grid([['本期涨跌',pct(r.change)],['SPY',pct(r.market)],['SOXX',pct(r.sector)],['相对行业',pp(r.residual)]])+
      hint((r.source||'行情来源待补')+' · '+time(r.as_of))+
      '<p>'+e(r.explain)+'</p>'+
      (r.evidence.length&&!r.evidence.some(x=>x.window==='窗口内可见')?hint('已展示的材料中，没有在这个收盘窗口内同时披露和收到的证据。'):'')+
      (r.sector_spread!=null?hint('行业相对大盘 '+pp(r.sector_spread)+'。价差仅描述同一收盘窗口的表现，消息影响仍待核实。'):hint(r.reason||'未将外部图表或其他币种用于归因。'))+
      (r.lots.length?rows(['持仓批次','币种','当日估算','组合贡献'],r.lots.map(p=>[p.lot,p.currency,fmtNum(p.daily_pnl),pp(p.contribution_pct)])):'')+
      (r.revisions.length?fold('核对收盘依据',r.revisions.map(v=>hint(time(v.ends_at)+'　'+fmtNum(v.close)+' · v'+v.revision+' · 可用 '+time(v.available_at))).join('')):'')+
      checks+(baseline?'<h4>上次的判断</h4>'+baseline:hint('还没有已保存的判断。'))+
      '<h4>近 30 日收到的相关材料</h4>'+(evidence||hint('当前材料不足，不能据此排除风险。'))+
      (r.assistant?'<h4>'+e(r.assistant.model)+'</h4>'+hint(r.assistant.reason)+(r.assistant.quote?'<blockquote>'+e(r.assistant.quote)+'</blockquote>':'')+hint(r.assistant.next_step||''):'')+
      '<div class="i-question"><b>下一步核对</b><p>'+e(r.question)+'</p></div>'+(archive?'':controls('brief',r))+'</div>';
  }
  function feed(r,full=false){
    const events=r.events.map(ev=>fold(ev.title+' · '+ev.evidence.length+' 份',ev.evidence.map(x=>article(x)).join(''))).join('');
    return pair(cap('热点 · 按事件计数'),full?'':bt('find','检索全部材料','','btn'))+
      '<p>'+e(r.topics.map(([k,n])=>k+' '+n).join('　')||'暂无可归类材料')+'</p>'+
      (events||hint('等待来源。可先用「研究 → 收下材料」投递正文。'))+
      hint('展示最近 '+r.events.length+' 组，合并 '+r.counts.duplicates+' 份同文，另保留 '+r.counts.revisions+' 份旧版。')+
      (!full&&r.counts.events>r.events.length?bt('feed','查看本版更多事件',attr('edition',r.edition)):full&&r.truncated?hint('本版保留最近 60 组，往期材料可按关键词检索。'):'');
  }
  function briefing(r){
    const lines=r.rows.map(row=>'<button type="button" class="i-pick" data-g2="company" '+attr('symbol',row.instrument)+
      ' aria-pressed="'+(current===row.instrument)+'"><span><b>'+e(short(row.instrument))+'</b><small>'+
      (row.held?'持仓':'自选')+' · '+(row.urgent?'需复核':row.risk?'有反证线索':row.evidence.length?row.evidence.length+' 份线索':'待补证')+
      '</small></span><strong>'+pct(row.change)+'</strong></button>').join('');
    const selected=selectRow('brief',r,current);
    return selected?'<div class="i-split"><div class="i-list">'+lines+'</div>'+attribution(selected)+'</div>':hint('暂无持仓和自选，仍可检索已收材料。');
  }
  function past(kind){
    return data()[kind+'_history'].map(row=>pair(edition(kind,row.version,'','v'+row.version+' · '+time(row.at)),
      hint([row.label,row.rule,row.performance==null?'':pct(row.performance)].filter(Boolean).join(' · ')))).join('');
  }
  function dailyPanel(){
    const r=data().brief;
    if(!r)return job('brief')+bt('sync','重试日报','','btn');
    if(!r.rows.some(x=>x.instrument===current))current=r.rows.find(x=>x.evidence.length)?.instrument||r.rows[0]?.instrument||'';
    const checks=r.sources.map(s=>pair('<b>'+e(s.source)+'</b>',hint(labels[s.status]+' · '+s.reason+' · 上次成功 '+time(s.last_success_at)))).join('');
    return job('brief')+pair('<div>'+cap('个人工作台 / v'+r.edition)+'<h2>持仓日报</h2></div>',
      tools(bt('find','检索原文')+bt('sync','更新日报','','btn')))+
      hint('生成 '+time(r.at)+' · 最近检查 '+time(data().jobs.brief?.checked_at)+' · '+r.model+' · 机器分类与规则线索，需人工核实')+
      tabs('daily',[['brief','持仓与反证'],['events','市场动态 · '+r.counts.events],['sources','来源检查'],['past','往期日报']],daily)+
      ({brief:()=>briefing(r),events:()=>feed(r),sources:()=>checks+hint('外部订阅按后台周期轮询。更新日报会重读已归档的原件、收件箱与本机材料。'),past:()=>past('brief')}[daily])();
  }
  function find(){
    modal('检索已收材料',field('关键词或代码','query','','search','required maxlength="160" placeholder="HBM、订单、MU…"')+
      '<div id="i-found" class="i-body"></div>','检索',async f=>{
        const result=await req('/g2/search',{query:f.query});
        $('#i-found').innerHTML=(result.hits.map(x=>article(x)).join('')||hint('当前可见原件没有命中。'))+
          hint(result.truncated?'仅展示相关度最高的 12 份。':'按本人可见范围检索。');
      });
  }
  function candidateRows(d){
    const list=new Map();
    for(const x of d.signals.concat(d.candidates))if(!list.has(x.instrument))list.set(x.instrument,x);
    return [...list.values()];
  }
  function datedFacts(item,r){
    const daily=r.today_factors||item.latest.candidates.find(c=>c.instrument===r.instrument);
    const dated=r.signal_date&&r.signal_date!==item.latest.date;
    const rest=Number.isInteger(r.age)?Math.max(0,item.config.wait_days-r.age):null;
    const line=r.sma100!=null?'　·　收盘跌破 MA100 '+fmtNum(r.sma100)+' 或 BR100 低于 '+fmtNum(item.config.br_low_pct)+'% 时失效':'';
    const steps={watching:'继续等回踩',triggered:'核对原文与风险，再决定是否纳入',expired:'观察结束',invalidated:'该批次已失效',pending:'补查量价数据',paused:'暂停新增',locked:'下一交易日起观察'};
    const origin=dated?'<div class="i-lock"><b>锁定时 · '+e(r.signal_date)+'</b>'+hint('Clenow90 '+fmtNum(r.clenow90)+'　·　Sharpe90 '+fmtNum(r.sharpe90)+'　·　排名 '+r.rank)+'</div>':'';
    return origin+'<div class="i-current"><b>观察日 · '+e(item.latest.date)+'</b>'+
      grid([['收盘',fmtNum(r.close)],['MA20',fmtNum(r.sma20)],['Clenow90',fmtNum(daily?.clenow90)],['Sharpe90',fmtNum(daily?.sharpe90)]])+'</div>'+
      hint((steps[r.state]||'按当日条件筛选')+(['watching','locked','paused'].includes(r.state)&&rest!=null?'　·　剩余 '+rest+' 个交易日':'')+(r.signal_date?line:''));
  }
  function card(item,r,archived=false){
    const review=item.reviews[r.instrument];
    const scan={unavailable:'当时无可审查原件',no_match:'未找到对应句子',truncated:'扫描范围已截断，需补查',matched:'已找到线索，待本人核实'};
    const info=(review?.status?hint('本机规则 · '+scan[review.status]+'　·　扫描 '+review.documents+'/'+review.total_documents+' 份、'+review.paragraphs+' 段。模型未参与。'):'')+
      (review?.checks.map(x=>'<h4>'+e(x.name)+'</h4>'+hint(x.question)+
        (x.evidence?article(x.evidence,x.evidence.excerpt_truncated?'节选 · 查看全文核实':'原句线索'):hint(scan[x.status]||'缺少时点内有效引文，待补证。'))).join('')||'');
    return '<div class="i-body">'+pair('<h3>'+e(r.instrument)+'</h3>',cap(labels[r.state]||r.state))+
      hint(r.industry+' · '+r.groups.join(' / ')+(r.signal_date?' · 锁定 '+r.signal_date+' · 已过 '+r.age+' 个交易日':' · 排名 '+r.rank))+
      datedFacts(item,r)+
      '<ul>'+r.reasons.map(x=>'<li>'+e(x)+'</li>').join('')+'</ul>'+
      hint('模拟权重 '+pct(r.weight_pct)+' · 含 ETF 暴露 '+pct(r.total_exposure_pct)+(r.expiry_date?' · 观察至 '+r.expiry_date:''))+
      (!review&&archived?hint('当日没有同期审查记录。'):review?.locked?hint('先记录本版的本人初判，再查看二次审查。'):fold('二次审查 · '+(review?.grade||'待补证')+(review?.truncated?' · 范围已截断':''),hint('截至 '+time(review?.cutoff)+' · '+(review?.synthetic?'合成证据':'近 30 日原件')+' · '+(review?.model||'')+'。分类仅供核查，未改变信号。')+info))+
      (archived?'':controls('strategy',r)+(board.g4?g4Book.fromSignal(item,r):''))+'</div>';
  }
  function signalPanel(st){
    const list=candidateRows(st.latest);
    if(!list.length)return '<div class="i-empty"><h3>'+(st.latest.pending.length?'缺少合格样本':'本期没有满足条件的候选')+'</h3>'+
      hint('查看股票池中的排除依据和缺失数据，或切换到合成演练体验一条完整信号。')+tools(bt('view','查看股票池',attr('key','pool'))+bt('demo','运行合成演练'))+'</div>';
    if(!list.some(r=>r.instrument===signal))signal=list[0].instrument;
    return '<div class="i-split"><div class="i-list">'+list.map(r=>'<button type="button" data-g2="signal" '+attr('symbol',r.instrument)+
      ' class="i-pick" aria-pressed="'+(r.instrument===signal)+'"><span><b>'+e(short(r.instrument))+'</b><small>'+
      e(r.industry)+' · '+e(r.groups.join(' / '))+'</small></span><strong>'+e(labels[r.state]||r.state)+'</strong></button>').join('')+
      '</div>'+card(st,list.find(r=>r.instrument===signal))+'</div>';
  }
  function pool(st){
    const d=st.latest;
    const details=group=>group.map(r=>[r.instrument,r.reasons.join(' · ')]);
    return pair('<h3>'+e(d.universe)+'</h3>',cap('广度样本 '+d.coverage))+
      hint('成分生效 '+(d.effective_on||'未知')+' · 可用 '+time(d.available_at)+' · 版本 '+(d.revision||'未知'))+
      (d.members.length?rows(['标的','行业','日收盘','MA100','量价周转额估算'],(d.member_details||d.members.map(instrument=>({instrument}))).map(r=>[r.instrument,r.industry,fmtNum(r.close),fmtNum(r.sma100),fmtNum(r.amount20,0)])):'')+
      '<h4>待补数据 · '+d.pending.length+'</h4>'+rows(['标的','缺口'],details(d.pending))+
      '<h4>未入选 · '+d.excluded.length+'</h4>'+rows(['标的','原因'],details(d.excluded))+
      (d.etf?hint(d.etf.instrument+' · 相对 SPY 近 60 日 '+pp(d.etf.relative_spy60_pct)+' · '+(d.etf.reasons||[]).join('、')):'')+
      hint('策略样本按所选来源和历史版本确定，个人自选仅用于跟踪。');
  }
  function curve(points,cash){
    const lines=['equity','benchmark'];
    const vals=points.flatMap(p=>lines.map(k=>p[k])).filter(Number.isFinite);
    if(!vals.length)return hint('缺少完整的净值记录。');
    const high=Math.max(cash,...vals),low=Math.min(cash,...vals),delta=high-low||1;
    const y=v=>10+140*(high-v)/delta;
    const path=key=>{
      let join=false;return points.map((p,i)=>{
        if(!Number.isFinite(p[key])){join=false;return '';}
        const k=join?'L':'M';join=true;
        return k+(i*800/(points.length-1)).toFixed(1)+' '+y(p[key]).toFixed(1);
      }).join(' ');
    };
    return '<div class="i-curve">'+pair(cap('模拟净值 · USD'),hint('实线 P2b　虚线 SPY'))+
      '<svg viewBox="0 0 800 160" preserveAspectRatio="none" role="img" aria-label="按交易日展示模拟组合和同期基准的净值，断点代表缺数">'+
      '<path d="M0 '+y(cash)+' H800" stroke="var(--rule)"/>'+
      lines.map((key,i)=>'<path d="'+path(key)+'" fill="none" stroke="'+(i?'var(--ink-2)':'var(--flag)')+'" stroke-width="2" vector-effect="non-scaling-stroke"'+(i?' stroke-dasharray="5 5"':'')+'/>').join('')+
      '</svg>'+pair(hint(points[0].date+' — '+points.at(-1).date),hint('区间 '+fmtNum(low,0)+' – '+fmtNum(high,0)))+'</div>';
  }
  function performance(st,full=false){
    const s=st.summary;
    return grid([['模拟收益',pct(s.return_pct)],['最大回撤',pct(s.max_drawdown_pct)],['同期 SPY',pct(s.benchmark_pct)],['费用 · USD',fmtNum(s.cost)]])+
      curve(st.timeline||st.days,s.initial_cash)+
      pair('<h4>模拟成交 · '+s.trade_count+' 笔</h4>',hint(s.start+' — '+s.end+' · 单边 '+st.config.cost_bps+' bp'))+
      (st.trades?.length?rows(['标的','触发','次日开盘','退出日','净收益','说明'],st.trades.map(t=>[short(t.instrument),t.trigger_date,t.entry_date+' / '+fmtNum(t.entry_price),t.exit_date||'持有中',pct(t.return_pct),t.reason||'未退出'])):hint('区间内没有模拟成交。'))+
      (full?fold('逐日信号与净值',rows(['日期','BR100','信号','模拟权益'],st.days.slice().reverse().map(d=>[d.date,pct(d.br100_pct),d.signals.map(r=>short(r.instrument)+' '+labels[r.state]).join('、')||'—',fmtNum(d.equity)]))):
        edition('strategy',st.edition,'','查看逐日信号与净值'))+
      st.warnings.map(hint).join('');
  }
  const params={touch_pct:'回踩上浮 %',floor_pct:'收盘下浮 %',wait_days:'观察交易日',cost_bps:'单边成本 bp',min_listing_days:'上市交易日下限',liquidity_top:'周转额前 N 名',br_high_pct:'广度上界 %',br_low_pct:'广度下界 %',shock_pp:'五日降幅阈值 · 百分点',pause_days:'暂停交易日',high_slots:'强市名额',medium_slots:'中性名额',low_slots:'弱市名额',industry_limit:'同行业上限',max_correlation:'相关性上限',overlap_cap:'重合倍数上限',etf_weight_pct:'ETF 演练权重 %'};
  function config(){
    const st=data().strategy,c=st?.config||data().defaults;
    const inputs=Object.entries(params).map(([k,n])=>field(n,k,c[k],'number','required step="any"'));
    const source=Object.entries(sources).map(([k,n])=>k==='sample'&&noArchive()&&st?.source!==k?
      '<option disabled>公开行情 · 尚无三股日线缓存</option>':option(k,n,st?.source)).join('');
    modal('P2b · 股票池与参数','<label>行情和样本<select name="source">'+source+'</select></label>'+
      hint('合成演练包含虚构信号。三股回放采用当前可见的公开历史修订。时点样本仅使用当时可见的本地数据。')+
      field('回测交易日 · 10 至 120','sessions',st?.sessions||40,'number','required min="10" max="120"')+
      duo(inputs[0],inputs[1])+duo(inputs[2],inputs[3])+fold('广度、名额与风险参数',inputs.slice(4).join('')+
        '<label>穿透参考<select name="etf">'+['NASDAQ:SOXX','NASDAQ:QQQ','NYSE:SPY'].map(k=>option(k,k,c.etf)).join('')+'</select></label>')+
      hint('这是日常设置。切换来源或规则将按新配置运行，旧版可查。相同规则只改展示天数会接续跟踪。若只想试改等待期，请打开 70 日合成样例。'),'保存并用于日常',async f=>{
        const settings={etf:f.etf};
        for(const k of Object.keys(params))settings[k]=Number(f[k]);
        await simulate(f.source,settings,Number(f.sessions),st?.edition||0,formKey);
      });
  }
  async function simulate(source,config,sessions,expected_version,request_id){
    await req('/g2/run',{request_id,expected_version,config,sessions,source});
    if(dlg.open)dlg.close();signal='';view='signal';await refresh();notify('已保存本次策略回放');
  }
  function lessonLink(){
    return data().lessons?'<button type="button" class="btn" data-c="lesson">试跑 P2b · 70 日合成样例</button>':'';
  }
  function noArchive(){
    return !!window.memberDesk&&!['NASDAQ:MU','NASDAQ:NVDA','NASDAQ:AMD'].every(s=>board.g1.quotes[s]?.as_of);
  }
  function strategy(){
    const st=data().strategy,d=st?.latest;
    if(!st)return job('strategy')+(view==='validation'&&validationDesk.isExample()?validationDesk.render():tools(lessonLink()+bt('config','配置与运行','','btn')));
    const switcher=st.source!=='demo'?bt('demo','切至合成演练'):noArchive()?'':bt('sample','切至公开行情回放');
    const tabsList=[['signal','信号与候选 · '+candidateRows(d).length],['pool','股票池'],['performance','历史回测'],['past','版本对照']];
    if(st.validation&&window.validationDesk)tabsList.push(['validation','策略验证']);
    if(!tabsList.some(([key])=>key===view))view='signal';
    const nav=tabs('view',tabsList,view);
    if(view==='validation')return nav+validationDesk.render();
    return nav+'<div class="i-strategy-content">'+job('strategy')+pair('<div>'+cap('策略研究 / '+d.date)+'<h2>P2b 回踩</h2></div>',
      tools(lessonLink()+switcher+bt('config','参数与回测','','btn')))+
      (noArchive()?hint('公开行情未接入。缺少三股本地日线缓存，当前可用合成样例。'):'')+
      '<p class="i-caption">'+e(st.label)+'　·　'+e(st.version)+'　·　'+st.sessions+' 个交易日　·　仅本人可见</p>'+(st.monitor?hint('日常跟踪自 '+st.monitor.start+' 起共 '+st.monitor.sessions+' 日，展示最近 '+st.timeline.length+' 日。'):'')+
      grid([['BR100',d.br100_pct==null?'—':fmtNum(d.br100_pct)+'%'],['五日变化',pp(d.br_change_pp)],['每组名额',d.slots??'—'],['新开限制',d.pause_left?'暂停 '+d.pause_left+' 日':d.br100_pct==null||d.br_change_pp==null?'待补数据':d.br100_pct<st.config.br_low_pct?'广度不足':'未暂停']])+
      ({signal:()=>signalPanel(st),pool:()=>pool(st),performance:()=>performance(st),past:()=>past('strategy')}[view])()+
      (view!=='performance'?fold('计算方法与数据限制',st.warnings.map(hint).join('')+hint('最近检查 '+time(data().jobs.strategy?.checked_at))):'')+'</div>';
  }
  function keepVisible(root){
    for(const list of root.querySelectorAll('.i-list')){
      const picked=list.querySelector('[aria-pressed=true]');
      if(!picked||list.scrollWidth<=list.clientWidth)continue;
      const rect=picked.getBoundingClientRect(),box=list.getBoundingClientRect();
      if(rect.right>box.right||rect.left<box.left)list.scrollLeft+=rect.left-box.left;
    }
  }
  function render(before,after,screen){
    if(screen==='watch'){
      before.insertAdjacentHTML('afterbegin','<section id="g2-strategy" class="i-panel">'+strategy()+'</section>');
    }
    keepVisible(before);
    if(screen!=='today')return;
    const r=data().brief,active=(data().strategy_alerts||[]).filter(x=>!x.handled);
    const count=r?.rows.filter(t=>t.urgent||t.risk).length||0;
    const lead=r?.rows.find(t=>t.held&&t.evidence.length);
    const headline=lead?short(lead.instrument)+' · '+lead.evidence[0].title:'暂缺关联材料，查看各来源检查状态';
    const n=data().arrival;
    const total=n?(n.checkpoint?'上次已阅后':'近 48 小时')+'收到 '+(r?.truncated?'至少 ':'')+n.count+' 组，关联 '+n.related+' 组 · ':'';
    if(window.morning?.active()){
      const queue=after.querySelector('.m-pair');
      queue.insertAdjacentHTML('afterend','<details id="m-report" class="m-secondary"><summary class="i-banner"><strong>持仓日报</strong><span>'+e(total+headline)+'</span>'+
        bt('open','查看日报 →')+'</summary><section class="i-panel" id="g2-brief">'+dailyPanel()+'</section></details>');
      after.querySelector('#m-report').ontoggle=()=>keepVisible(after);
      return;
    }
    before.insertAdjacentHTML('beforeend','<div class="i-banner">'+pair('<strong>持仓日报</strong>'+hint(total+headline),
      tools((active.length?askButton('nav','策略触发 '+active.length,'next','link',attr('key','watch')):'')+
        bt('open',count?count+' 个标的需核查 →':'查看日报 →')) )+'</div>');
    after.insertAdjacentHTML('afterbegin','<section class="i-panel" id="g2-brief">'+dailyPanel()+'</section>');
    keepVisible(after);
  }
  async function archived(d){
    const item=await req('/g2/'+d.kind+'/versions/'+d.edition);
    let content;
    if(d.kind==='strategy'){
      item.latest=item.days.at(-1);
      const original=d.triggered&&item.days.find(day=>day.date===d.triggered);
      // Only the edition’s last session has a contemporaneous review.
      const snapshot=original&&original!==item.latest?{...item,latest:original,reviews:{}}:item;
      const chosen=d.symbol&&selectRow(d.kind,snapshot,d.symbol);
      content=cap(item.label+' · '+item.version)+(chosen?card(snapshot,chosen,true):'')+
        performance(item,true)+fold('按交易日核对入选依据',
          '<label>选择交易日<select id="i-trading-day">'+item.days.map((r,i)=>option(i,r.date,item.days.length-1)).reverse().join('')+'</select></label><div id="i-period"></div>')+fold('参数快照',rows(['参数','数值'],Object.entries(item.config).map(([k,v])=>[params[k]||'ETF',v])));
    }else{
      content=(d.symbol?item.rows.filter(r=>r.instrument===d.symbol):item.rows).map(r=>fold(r.instrument+' · '+pct(r.change),attribution(r,true))).join('');
    }
    modal((d.kind==='strategy'?'策略':'日报')+' · v'+item.edition,hint(time(item.at))+'<div class="i-body">'+content+'</div>','',null);
    const dayPicker=dlg.querySelector('#i-trading-day');
    if(dayPicker){
      const update=()=>{
        const day=item.days[Number(dayPicker.value)];
        const details=candidateRows(day).map(r=>fold(r.instrument+' · '+(labels[r.state]||r.state),
          hint(r.groups.join(' / ')+' · Clenow90 '+fmtNum(r.clenow90)+' · Sharpe90 '+fmtNum(r.sharpe90))+
          r.reasons.map(hint).join(''))).join('');
        $('#i-period').innerHTML=hint(time(day.close_time)+' · BR100 '+pct(day.br100_pct))+
          (details||hint('当日无候选或信号。'))+pool({latest:day});
      };
      if(d.triggered)dayPicker.value=String(item.days.findIndex(x=>x.date===d.triggered));
      dayPicker.onchange=update;update();
    }
  }
  function openBrief(sym,tab='brief'){
    const group=$('#m-report'),panel=$('#g2-brief');
    if(group)group.open=true;
    if(!panel)return;
    if(sym||tab!=='brief'){
      daily=tab;
      if(sym)current=sym;
      panel.innerHTML=dailyPanel();
    }
    keepVisible(panel);
    panel.scrollIntoView({block:'start'});
  }
  async function click(b){
    const d=b.dataset,op=d.g2;
    if(op==='dismiss'){welcomeClosed=true;$('#m-start')?.remove();return;}
    if(op==='trigger'){
      const x=data().strategy_alerts.find(v=>v.event_id===d.event);
      if(!x||x.handled)return notify('该触发已处理，请刷新');
      const detail='<p class="tip">'+e(x.instrument+' · '+x.universe+' · '+x.rule)+'</p>'+
        hint('锁定 '+x.signal_date+'　触发 '+x.triggered+' · 原收盘 '+fmtNum(x.close)+' · 原运行 v'+x.edition)+
        '<p>'+e(x.reasons.join('。'))+'</p>'+hint('候选标识 '+x.candidate_id.slice(0,10)+' · 仅本人可见。确认只处理这一次提醒。')+
        (x.state==='triggered'?'<button type="button" class="link" data-g2="jumpSignal" '+attr('symbol',x.instrument)+'>查看当前信号 →</button>':
          bt('edition','查原版记录 →',attr('kind','strategy')+' '+attr('edition',x.edition)+' '+attr('triggered',x.triggered)+' '+attr('symbol',x.instrument)));
      return modal('核对 '+short(x.instrument)+' 的触发',detail,'本次已处理',async()=>{
        await req('/g2/triggers/ack',{request_id:formKey,event_id:x.event_id,expected_version:0});
        dlg.close();await refresh();notify('本次触发已处理');
      });
    }
    if(op==='jumpSignal'){dlg.close();return act({dataset:{do:'nav',key:'watch',symbol:d.symbol}});}
    if(op==='open'){openBrief(d.symbol);return;}
    if(op==='edition'){if(dlg.open)dlg.close();return archived(d);}
    if(op==='decide')return decide(d);
    if(op==='find')return find();
    if(op==='feed'){
      const report=await req('/g2/brief/versions/'+d.edition);
      return modal('市场动态 · v'+d.edition,'<div class="i-body">'+feed(report,true)+'</div>','',null);
    }
    if(op==='doc')return documentView(d);
    if(op==='config')return config();
    if(op==='sync'){await req('/g2/check',{});await refresh();notify('已用本地原件重新核对');return;}
    if(op==='demo'||op==='sample'){
      return simulate(op,data().strategy.config,data().strategy.sessions,data().strategy.edition,uid());
    }
    if(op==='view'){
      if(d.key==='validation')await validationDesk.load(data().strategy.edition);
      view=d.key;
    }
    if(op==='signal')signal=d.symbol;
    if(op==='company')current=d.symbol;
    if(op==='daily')daily=d.key;
    const root=b.closest('.i-panel');
    root.innerHTML=root.id==='g2-brief'?dailyPanel():strategy();
    keepVisible(root);
    const replacement=[...root.querySelectorAll('[data-g2]')].find(el=>el.dataset.g2===op&&el.dataset.symbol===d.symbol&&el.dataset.key===d.key);
    replacement?.focus({preventScroll:true});
  }
  document.addEventListener('click',ev=>{
    const b=ev.target.closest('button[data-g2]');
    if(!b||!board?.g2||independent)return;
    if(busy&&b.dataset.g2==='view')return requestStrategy(b.dataset.key);
    run(()=>click(b));
  });
  return {render,clear,links,openBrief,enterStrategy,validationSync,welcome:()=>!welcomeClosed};
})();
