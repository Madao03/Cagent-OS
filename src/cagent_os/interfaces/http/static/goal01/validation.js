'use strict';

// Validation is a view of one sealed P2b edition. No simulated trades are posted.
window.validationDesk=(()=>{
  const choice={include:'纳入',skip:'跳过',veto:'否决',watch:'观察',wait:'等待',add:'增加',reduce:'减少',reject:'否决',hold:'持有',study:'只研究',abandon:'放弃',replace:'替换'};
  const status={ranked:'当日入选',locked:'周五锁定',watching:'等待回踩',triggered:'触发',expired:'到期',invalidated:'失效',pending:'缺数据',paused:'暂停',held:'持有'};
  const src={demo:'合成演练',sample:'三股事后回放',local:'本地时点样本'};
  const short=s=>s.split(':').pop();
  const f=(n,d=2)=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:d,maximumFractionDigits:d}):'—';
  const signed=(n,unit)=>Number.isFinite(n)?(n>0?'+':'')+f(n)+unit:'—';
  const pct=n=>signed(n,'%');
  const pp=n=>signed(n,' 个百分点');
  const tone=n=>n>0?'c-pos':n<0?'c-neg':'';
  const when=s=>s?new Date(s).toISOString().slice(0,16).replace('T',' ')+' UTC':'未留存';
  const hint=text=>'<p class="i-sub">'+e(text)+'</p>';
  const tools=html=>'<div class="i-tools">'+html+'</div>';
  const pair=(l,r)=>'<div class="i-row">'+l+r+'</div>';
  const tab=(a,text,extra='',cls='link')=>'<button type="button" data-c="'+a+'" '+extra+' class="'+cls+'">'+e(text)+'</button>';
  const on=yes=>' aria-pressed="'+!!yes+'"';
  const fold=(label,html)=>'<details class="i-fold"><summary>'+e(label)+'</summary>'+html+'</details>';
  const badge=(text,warn=false)=>'<span class="c-badge'+(warn?' c-warn':'')+'">'+e(text)+'</span>';
  const table=(heads,rows)=>'<div class="i-table"><table><thead><tr>'+heads.map(t=>'<th>'+e(t)+'</th>').join('')+'</tr></thead><tbody>'+
    rows.map(r=>'<tr>'+r.map((v,i)=>'<td '+attr('label',heads[i])+'>'+e(v??'—')+'</td>').join('')+'</tr>').join('')+'</tbody></table></div>';
  let report=null, selected='', day='', pin=null, mode='summary';
  function reset(){report=null;selected='';day='';pin=null;mode='summary';}
  async function load(edition,missing=false,symbol=''){
    const data=await req((edition==='lesson'?'/g2/lesson':'/g2/validation/'+edition)+(missing?'/missing':''));
    if(!report||report.edition!==edition){
      selected='';day='';mode='summary';
    }
    report=data;
    pin=edition===board.g2.strategy?.edition?null:edition;
    if(data.example&&!selected)selected=data.rows.find(x=>x.instrument==='NASDAQ:NVDA')?.candidate_id||'';
    if(symbol){
      // Portfolio links refer to the final session of a specific saved run.
      // Never open an earlier trigger for the same symbol in its place.
      day=data.days.at(-1).date;
      selected=data.rows.find(r=>r.instrument===symbol&&r.date===day)?.candidate_id||'';
      mode=selected?'summary':'days';
    }
    if(!data.rows.some(r=>r.candidate_id===selected))selected=data.rows[0]?.candidate_id||'';
    if(!day)day=data.days.at(-1).date;
  }
  async function sync(entry){
    if(entry?.example==='lesson'||pin==='lesson'){
      await load('lesson',entry?.example!=='lesson'&&!!report?.missing);return;
    }
    if(!board.g2.strategy?.validation){reset();return;}
    try{
      if(entry?.edition){
        const edition=Number(entry.edition);
        await load(edition,false,entry.symbol);
        pin=edition;
        return;
      }
      const edition=pin||board.g2.strategy.edition;
      await load(edition,report?.missing&&report.edition===edition);
    }
    catch(error){if(error.status===401)throw error;reset();notify(error.message);}
  }
  function ruleLabel(r){
    return r.algorithm_version&&r.parameter_version?
      '算法 '+r.algorithm_version+' · 参数 '+r.parameter_version:'旧版规则 '+r.version;
  }
  async function archive(){
    const {examples}=await req('/g2/lesson/history');
    const html=examples.map(item=>{
      const fee=Number.isFinite(item.cost_bps)?'单边 '+item.cost_bps+' bp':'费率未留存';
      const trials=item.trials.map(t=>{
        const choice=t.action?when(t.decided)+' · '+(t.action==='adopt'?'已采用为 v'+t.result:'已保留原版')+' · '+t.reason:'当时未选择';
        return '<article class="c-quote"><b>试验 #'+e(t.number)+'</b>'+
          hint(when(t.at)+' · '+t.start+' 至 '+t.end)+
          table(['版本','等待天数','买卖笔数','净收益率'],[t.old,t.new].map(leg=>
            [leg.version,leg.wait_days,leg.score.complete?leg.score.trades:'—',pct(leg.score.return_pct)]))+
          hint('试验减原版 '+pp(t.change_pp))+hint(choice)+
          t.feedback.map(x=>hint('反馈 · '+when(x.at)+' · '+x.note)).join('')+
          fold('查看当时的触发变化',differences(t,t.end)||hint('没有触发变化。'))+'</article>';
      }).join('');
      return '<section class="c-archive">'+hint(ruleLabel(item)+' · '+fee)+
        hint('样例编号 '+item.example.slice(0,16))+trials+'</section>';
    }).join('');
    modal('我的旧版试验与反馈',hint('历史记录只读。数据使用当时保存的比较结果，未用当前算法重算。')+
      (html||hint('暂无旧版试验。')),'',null);
  }
  function heading(r){
    const v=r.validation;
    const versions=r.editions.map(it=>tab('edition','v'+it.edition,attr('edition',it.edition)+on(it.edition===r.edition)+' title="'+e(src[it.source]+' · '+it.version)+'"','c-pick')).join('');
    if(r.read_only)return pair('<h2>历史规则 · 只读</h2>',tools(versions))+
      hint(ruleLabel(r))+hint(r.gap);
    if(r.example)return '<div class="c-example">'+pair('<div>'+badge('70 日合成样例 · 原版只读',true)+
      '<h2>等待期缩短后，哪些机会变了？</h2></div>',(board.g2.strategy?.validation?tab('mine','返回我的运行','','btn'):'') )+
      hint(r.comparison.start+' 至 '+r.comparison.end+'　·　'+r.version+'　·　10 万美元　·　单边 '+r.config.cost_bps+' bp')+
      '<p>先看 NVDA 为什么被否决，再把等待期从 10 天改成 3 天。试跑与反馈仅本人可见，不影响日常配置、持仓或今日提醒。</p>'+
      hint('行情、原件、AI 审查和人工意见均为合成。未调用真实模型。')+
      (r.archived_examples?tab('history','查看旧版试验与反馈（'+r.archived_examples+' 版）'):'')+'</div>';
    const example=board.g2.lessons?tab('lesson','试跑 P2b · 70 日合成样例','','btn'):'';
    return pair('<div class="c-title">'+badge(src[r.source],r.source!=='local')+'<h2>哪一步改变了结果？</h2></div>',
      tools(example+'<div class="c-editions"><small>运行版本 · 仅本人可见</small>'+versions+'</div>'))+
      hint(r.version+'　·　'+r.comparison.start+' 至 '+r.comparison.end+'　·　'+r.days.length+' 个交易日　·　模拟资金 '+f(r.comparison.initial_cash,0)+' 美元　·　单边 '+f(r.config.cost_bps,0)+' bp')+
      (r.synthetic?hint('行情、原件和审查意见均为合成。仅演示计算，未调用 AI 模型。'):
        '<p class="i-risk">'+e(r.source==='sample'?'固定 MU、NVDA、AMD 三股，使用事后可见的修订版。没有当期全市场成分和完整审查，无法验证真实贡献。':'按当时可见资料核对。缺成分、价格或同期意见时，对应结果留空。')+'</p>')+
      (v.policy!=='04C-1'?hint('当前口径 '+v.policy):'');
  }
  function groupCards(r){
    const g=r.comparison.groups;
    const total=r.comparison.difference_pp;
    const examples=g.filter(x=>!x.complete);
    const cards=g.map((x,i)=>'<section class="c-group" '+attr('group',x.key)+'>'+
      '<h4><span>'+x.key+'</span> '+e(x.label)+'</h4><b class="'+tone(x.return_pct)+'">'+(x.complete?pct(x.return_pct):'无法比较')+'</b>'+
      '<div class="c-delta">'+(i?'较 '+g[i-1].key+'　'+pp(x.delta_pp):'SPY 持有至期末')+'</div>'+
      '<small>'+e((x.total?'覆盖 '+x.covered+'/'+x.total+(x.coverage_unit==='session'?' 日':' 次触发'):'无可执行触发')+(x.complete?'　·　'+x.trades+' 笔':'　·　待核'))+'</small></section>').join('');
    const controls=r.synthetic&&r.rows.some(x=>x.eligible)?tab('missing',r.missing?'恢复完整引用':'试试缺一份原件',on(r.missing),'c-link'):'';
    const notes=examples.length?'<div class="c-alert">'+examples.map(x=>'<div><b>'+x.key+'</b>　'+e(x.gaps.join('。'))+'</div>').join('')+'</div>':'';
    const formula=total==null?'证据不足，未计算最终差值。':'四步合计 '+pp(total)+'　·　E 相对 A';
    const rows=g.map(x=>[x.key+' '+x.label,pct(x.return_pct),pct(x.max_drawdown_pct),x.complete?f(x.fees):'—',x.complete?x.entries:'—',x.total?f(x.coverage_pct,1)+'%':'—']);
    const fills=g.flatMap(x=>x.fills.map(t=>[x.key,t.signal_date,t.date,short(t.instrument),t.side==='buy'?'买':'卖',f(t.qty,4),f(t.price,4),f(t.fee),t.reason]));
    const change=(previous,next)=>{
      if(!previous.complete||!next.complete)return '';
      const entries=g=>g.fills.filter(t=>t.side==='buy');
      const absent=(left,right)=>entries(left).filter(t=>!entries(right).some(v=>v.instrument===t.instrument&&v.date===t.date)).map(t=>short(t.instrument));
      const removed=absent(previous,next),added=absent(next,previous);
      const parts=[removed.length?'未纳入 '+removed.join('、'):'',added.length?'增加 '+added.join('、'):''].filter(Boolean);
      return parts.length?next.key+' 相比 '+previous.key+' '+parts.join('，'):'';
    };
    const matched=r.comparison.matched_spy;
    const baseline=matched?fold('从 B 到 C，选股解释了多少差异？',
      hint('沿用 C 组每笔交易的进出日期、含费预算和费率，改买 SPY，剩余资金留现金。仅比较已全部平仓且资金充足的路径。')+
      table(['同样资金和日期买 SPY','时点与投入金额相对 B','选股相对同条件 SPY'],[[
        f(matched.return_pct,4)+'%',f(matched.timing_and_size_pp,4)+' 个百分点',f(matched.selection_pp,4)+' 个百分点'
      ]])+hint('两项差异相加等于 C 减 B。这种拆分依赖比较顺序。')):'';
    const why=[change(g[2],g[3]),change(g[3],g[4])].filter(Boolean).join('。');
    return '<div id="c-groups">'+cards+'</div>'+pair('<strong>'+e(formula)+'</strong>',controls)+notes+(why?'<p class="c-why">'+e(why+'。')+'</p>':'')+
      hint('相邻组净收益率相减，次序会影响差值。B 到 C 同时改变了标的和资金配置。末日触发没有次日开盘，单独保留。')+baseline+
      fold('核对费用、最大回撤和模拟成交',table(['分组','净收益率','最大回撤','总费用 · 美元','开仓次数','覆盖率'],rows)+
        fold('逐日净值 · 美元',table(['日期',...g.map(x=>x.key)],r.comparison.steps.map(t=>[t.date,...g.map(x=>f(t.values[x.key]))])))+
        (fills.length?table(['组','决策日','执行日','工具','方向','数量','价格','费用','依据'],fills):hint('暂无可核对的模拟成交。'))+
        hint('A 和 B 以 SPY 为比较工具。B 按广度档位控制仓位，暂停期间不增加风险。C 沿用 P2b 的候选、权重和退出规则。D 只纳入有效 PASS，E 采用同期人工终判，可推翻审查。均在次日开盘模拟，期末按收盘估值。')+
        hint('规则提示和文本分类不计入 AI 组。覆盖率前三组按可核算交易日，后两组按窗口内可次日执行的触发次数。')) ;
  }
  function story(r){
    const row=r.rows.find(t=>t.candidate_id===selected);
    if(!row)return '<div class="c-section">'+pair('<h3>候选追踪</h3>',tab('days','查逐日记录'))+
      hint('没有触发记录。可逐日检查排名、排除原因、到期或行情缺口。')+'</div>';
    const picks=r.rows.map(x=>tab('case',short(x.instrument)+'　'+x.date.slice(5),attr('symbol',x.instrument)+' '+attr('id',x.candidate_id)+on(x===row),'c-pick')).join('');
    const d=r.days.find(t=>t.date===row.date),s=d.signals.find(t=>t.state==='triggered'&&t.instrument===row.instrument);
    const records=r.history.filter(x=>x.bindings.includes(row.candidate_id)).flatMap(x=>x.notes.filter(n=>n.instrument===row.instrument));
    const first=records.find(n=>n.action==='initial'||n.action==='start');
    const last=records.find(n=>n.action==='confirm');
    const noteCard=(label,n)=>text(label,'<b>'+e(n?choice[n.choice]||'已记录':'无对应记录')+'</b>'+
      (n?hint(n.note)+hint(when(n.at)+' · 仅查阅，未计入对照'):hint('本版未找到绑定此触发的本人意见。')));
    const trail=r.days.flatMap(day=>day.signals.filter(t=>t.instrument===s.instrument&&t.signal_date===s.signal_date).map(t=>[day.date,status[t.state],t.age,f(t.close),t.reasons.join('，')]));
    const text=(title,body)=>'<div><h4>'+e(title)+'</h4>'+body+'</div>';
    const cards=text('01　候选触发','<b>'+e(short(s.instrument)+' · 第 '+s.age+' 日')+'</b>'+hint('锁定 '+s.signal_date+'　触发 '+row.date)+hint(s.reasons.join('，')))+
      (r.synthetic?text('02　模拟初判','<b>'+e(choice[row.initial]||'未留存')+'</b>'+hint(row.initial_note||'缺同期初判')+(row.initial_at?hint(when(row.initial_at)):'') ):noteCard('02　个人初判',first))+
      text('03　'+(r.synthetic?'模拟 AI 审查':'模型审查'),'<b>'+e(row.ai||'缺有效审查')+'</b>'+hint(row.ai_reason||row.gaps.join('。'))+(row.ai_at?hint(when(row.ai_at)):'') )+
      (r.synthetic?text('04　模拟终判','<b>'+e(choice[row.human]||'无法核对')+'</b>'+hint(row.reason||'未将缺失意见视为否决。')+(row.human_at?hint(when(row.human_at)):'')):noteCard('04　人工终判',last));
    const evidence=row.doc_id?'<div class="c-quote">'+pair('<b>'+e(row.title+' · '+row.locator+' · v'+row.revision)+'</b>',badge(row.model))+
      '<blockquote>'+e(row.quote)+'</blockquote>'+hint('披露 '+when(row.published_at)+'　取得 '+when(row.received_at)+'　可用 '+when(row.available_at))+'</div>':'';
    const legs=r.comparison.groups.slice(2).map(g=>{
      const entry=g.fills.find(t=>t.instrument===s.instrument&&t.side==='buy'&&t.signal_date===row.date);
      const exit=entry&&g.fills.find(t=>t.instrument===s.instrument&&t.side==='sell'&&t.date>entry.date);
      return [g.key+' '+g.label,!row.eligible?'末日未执行':entry?entry.date+' @ '+f(entry.price):!g.complete?'无法比较':'未纳入',exit?exit.date+' @ '+f(exit.price):'—',exit?.reason||'—'];
    });
    return '<section id="c-detail" class="c-section">'+pair('<h3>沿一笔候选核对</h3>',tools(picks))+
      '<div class="c-story">'+cards+'</div>'+evidence+
      fold('查看锁定、等待和执行明细 · '+trail.length+' 个交易日',hint('信号截止 '+when(row.close_time)+'　下一次开盘 '+when(row.next_open)+'　·　'+row.version)+
        table(['组','次开买入','退出','退出依据'],legs)+table(['日期','状态','日龄','收盘','当日依据'],trail))+'</section>';
  }
  function journal(r){
    const d=r.days.find(x=>x.date===day)||r.days.at(-1);
    const opts=r.days.slice().reverse().map(t=>'<option value="'+t.date+'" '+(t===d?'selected':'')+'>'+e(t.date+' · '+t.signals.length+' 条信号')+'</option>').join('');
    const members=d.member_details.map(x=>[x.instrument,x.industry,x.liquidity_rank,f(x.close),x.price_revision,when(x.observed_at)]);
    const lines=(items,label)=>items.map(x=>[x.instrument,label||status[x.state],x.signal_date||'—',x.reasons?.join('，')]);
    const list=[...lines(d.signals),...lines(d.candidates,'当日排名'),...lines(d.excluded,'排除'),...lines(d.pending,'缺数据')];
    const receipts=r.history.filter(x=>x.date===d.date);
    return '<section class="c-section">'+pair('<h3>逐日记录</h3>','<label>交易日　<select id="c-day">'+opts+'</select></label>')+
      hint('截至 '+when(d.as_of)+'　收盘 '+when(d.close_time)+'　·　广度 '+(d.br100_pct==null?'—':f(d.br100_pct)+'%')+'　·　有效池 '+d.coverage+'　·　新开暂停 '+d.pause_left+' 日')+
      table(['工具','状态','锁定日期','依据'],list)+fold('当日股票池与行情版本',hint(d.universe+'　·　成分版本 '+(d.revision??'待核')+'　·　披露 '+when(d.available_at))+
        table(['工具','行业','流动性排名','收盘','价格版本','可用时间'],members))+
      (r.example?hint('教学样例仅展示合成输入。切回个人运行可核对本人的初判与审查。'):'<h4>当时保存的审查与本人选择 · 仅本人可见</h4>'+hint('事后补记不计入同期意见。')+
      (receipts.map(x=>'<div class="c-quote"><b>运行 v'+x.edition+'　·　'+when(x.at)+'</b>'+
        Object.entries(x.reviews).map(([sym,item])=>hint(sym+'　·　'+(item.locked?'本版尚未记录独立初判':'规则提示 '+item.grade+'　·　'+item.model))+
          item.checks.map(c=>c.evidence?hint(c.name+'　'+c.evidence.title+' · 第 '+c.evidence.paragraph+' 段　'+c.evidence.excerpt):'').join('')).join('')+
        x.notes.map(n=>hint(n.instrument+'　·　'+when(n.at)+'　·　'+({initial:'初判',confirm:'复核',research:'立题',start:'组合初判'})[n.action]+(n.plan?' · 决定 #'+n.plan:'')+'　'+(choice[n.choice]||'')+'　'+n.note)).join('')+'</div>').join('')||
        hint('这一天只有行情回放，未留存同期审查。')))+'</section>';
  }
  function differences(t,end){
    const brief=s=>s.signal_date+' 锁定，第 '+s.age+' 日触发 · '+s.candidate_id.slice(0,10);
    const triggers=leg=>leg.signals.filter(s=>s.state==='triggered'&&s.candidate_id);
    const old=triggers(t.old),next=triggers(t.new),out=[];
    for(const before of old){
      const after=next.find(x=>x.instrument===before.instrument&&x.date===before.date);
      const name=short(before.instrument)+' · '+before.date+(before.date===end?'（末日，无次开）':'');
      if(!after){
        const last=t.new.signals.find(x=>x.instrument===before.instrument&&x.signal_date===before.signal_date&&x.state!=='triggered');
        out.push([name,'试验版未触发',brief(before),last?last.date+' '+status[last.state]:'未在该日触发']);
      }else if(after.signal_date!==before.signal_date){
        out.push([name,'同日触发，重新锁定',brief(before),brief(after)]);
      }
    }
    for(const after of next){
      if(!old.some(x=>x.instrument===after.instrument&&x.date===after.date))out.push([short(after.instrument)+' · '+after.date+(after.date===end?'（末日，无次开）':''),'新增触发','未在该日触发',brief(after)]);
    }
    return out.length?'<h4>触发变化</h4>'+hint('买入和卖出各算一笔。末日触发没有次日开盘价，不计入买卖笔数。')+table(['标的与触发日','变化','原版候选','试验版候选'],out)+
      (out.some(row=>row[1].includes('重新锁定'))?hint('第一次观察到期后，是否允许同一标的在下一周五重新锁定？'):''):'';
  }
  function experiments(r){
    const h=r.validation;
    const current=!r.read_only&&(r.example||r.edition===board.g2.strategy?.edition);
    const btn=current&&h.test_start&&!r.missing?tab('trial','只改等待天数','','btn'):'';
    const rows=r.trials.map(t=>{
      const details=differences(t,t.end||r.days.at(-1).date)+table(['规则','买卖笔数','净收益率','最大回撤','费用 · 美元'],[t.old,t.new].map((leg,i)=>
        [(i?'试验':'原版')+' · 等 '+leg.wait_days+' 日',leg.score.complete?leg.score.trades:'—',pct(leg.score.return_pct),pct(leg.score.max_drawdown_pct),leg.score.complete?f(leg.score.fees):'—']))+
        fold('触发、失效与到期记录',table(['等待','工具','锁定','日期','状态','候选标识'],[t.old,t.new].flatMap(leg=>leg.signals.map(s=>[leg.wait_days+' 日',s.instrument,s.signal_date,s.date,status[s.state],s.candidate_id?.slice(0,10)]))))+
        hint('原版 '+t.old.version+'　→　试验 '+t.new.version+'　·　'+when(t.at));
      const recorded=t.feedback?.map(x=>hint(when(x.at)+'　'+x.note)).join('')||'';
      const feedback=r.example&&t.action&&!r.missing?'<div class="c-feedback">'+pair('<b>规则反馈 · 仅本人可见</b>',tab('feedback','留一条规则反馈',attr('trial',t.number),'btn'))+recorded+'</div>':'';
      const canAdopt=!r.example||(board.g2.strategy&&board.g2.strategy.config.wait_days!==t.new.wait_days);
      const result=t.action?hint(when(t.decided)+' · '+(t.action==='adopt'?'本人启用为 v'+t.result:'本人保留原版')+' · '+t.reason):
        current&&!r.missing?tools(tab('keep','保留原版',attr('trial',t.number))+(canAdopt&&t.change_pp!=null&&(t.new.score.trades||t.old.score.trades)?tab('adopt','采用为我的日常规则',attr('trial',t.number),'btn'):'')+hint('等待本人决定')):hint('仅供查阅');
      return '<article class="c-quote">'+pair('<b>试验 #'+t.number+'　·　'+t.old.wait_days+' → '+t.new.wait_days+' 个交易日</b>',
        badge(t.change_pp==null?'数据不完整':!t.new.score.trades&&!t.old.score.trades?'均无成交，不能验证改善':'试验减原版　'+pp(t.change_pp),t.change_pp==null||t.change_pp<0))+details+result+feedback+'</article>';
    });
    return '<section class="c-section" id="c-trial">'+pair('<h3>历史参数对照</h3>',btn)+
      hint(r.read_only?'以下展示当时保存的对照和决定。':h.test_start?'复用已展示的末 '+h.test_sessions+' 个交易日，'+h.test_start+' 至 '+r.comparison.end+'。两组从现金重新开始，只比较 C 组。本段已在总览展示，不能证明未来表现。':'本版少于 30 个交易日，无法划分对照窗口。')+
      (r.missing?hint('恢复完整引用后可操作。'):'')+(rows.length?rows[0]+(rows.length>1?fold('此前试验 · '+(rows.length-1),rows.slice(1).join('')):''):'')+'</section>';
  }
  function render(){
    const r=report;
    if(!r)return '<div class="i-risk">未能读取本版策略验证，请刷新后再试。</div>';
    if(r.read_only)return '<div id="c-validation" '+attr('edition',r.edition)+'>'+
      heading(r)+(r.trials.length?experiments(r):hint('本版没有保存的参数试验。'))+'</div>';
    return '<div id="c-validation" '+attr('edition',r.edition)+' '+attr('missing',r.missing)+'>'+
      heading(r)+pair(tools(tab('summary','五组对照',on(mode==='summary'),'c-pick')+tab('days','逐日记录',on(mode==='days'),'c-pick')),
      tab('gotoTrial','历史参数对照 ↓','','c-link'))+
      (mode==='summary'?groupCards(r)+story(r):journal(r))+experiments(r)+
      fold('版本与适用范围',hint(ruleLabel(r))+hint('本次封存 '+when(r.at)+'　·　口径 '+r.validation.policy+'　·　输入编号 '+r.validation.archive.slice(0,16))+
        hint('规则按 Workflow v3 第 2 至 4 页示例复现。us_hybrid_v2.yaml 2.4.0 原配置待核，未核实全市场成分、公司行动与退市收益。')+
        table(['参数','本次值'],Object.entries(r.config)))+'</div>';
  }
  function redraw(){
    const root=$('#c-validation');
    if(root)root.outerHTML=render();
  }
  function trial(r){
    modal('只改一条规则',hint('原版等待 '+r.config.wait_days+' 个交易日。试验沿用相同股票池、收盘证据、成本和次开成交口径。')+
      field('试验等待天数','wait_days',r.config.wait_days===3?10:3,'number','required min="1" max="30" step="1"')+
      hint('复用 '+r.validation.test_start+' 起的 '+r.validation.test_sessions+' 个交易日。保存对照记录，当前规则保持不变。'),
      '并行回放',async fields=>{
        await req(r.example?'/g2/lesson/trial':'/g2/validation/trial',{request_id:formKey,expected_version:r.example?r.trials.length:r.edition,wait_days:Number(fields.wait_days),example:r.example});
        dlg.close();await load(r.edition);redraw();$('#c-trial').scrollIntoView({block:'start'});
      });
  }
  function choose(r,d){
    const target=r.trials.find(t=>t.number===Number(d.trial));
    const adopt=d.c==='adopt';
    const daily=board.g2.strategy;
    const warning=r.example&&adopt?'只将我的日常等待期从 '+daily.config.wait_days+' 日改为 '+target.new.wait_days+' 日。保留 '+src[daily.source]+'、'+daily.sessions+' 日和 '+daily.config.cost_bps+' bp 及其余参数。新规则单独起算，旧记录保留。':'';
    modal(adopt?'采用为我的日常规则':'保留原版',hint('试验 #'+target.number+'　·　等待 '+target.old.wait_days+' 日改为 '+target.new.wait_days+' 日。')+
      hint(warning||(adopt?'确认后，从本次运行开始按新参数筛选。完整窗口会按新参数重跑，旧版保留。不改写持仓或已有决定。':'继续使用原参数，保存这次选择与理由。'))+
      '<label>本人的决定依据<textarea name="reason" maxlength="500" rows="3" required></textarea></label>',
      adopt?'本人确认并启用':'确认保留',async fields=>{
        const result=await req(r.example?'/g2/lesson/decision':'/g2/validation/decision',{request_id:formKey,expected_version:r.example?(daily?.edition||0):r.edition,example:r.example,trial:target.number,action:d.c,reason:fields.reason});
        if(r.example){
          dlg.close();
          if(adopt)await refresh();else{await load('lesson');redraw();}
          $('#c-trial').scrollIntoView({block:'start'});
          notify(adopt?'日常规则已更新，样例原版保持不变':'已保留原版，可继续记录反馈');
          return;
        }
        dlg.close();reset();await refresh();notify(adopt?'已启用 v'+result.edition+'，原版可回看':'已记录本次决定，继续使用原版');
        if(adopt)window.scrollTo(0,0);else $('#c-trial')?.scrollIntoView({block:'start'});
      });
  }
  async function click(d){
    if(d.c==='lesson'){
      await act({dataset:{do:'nav',key:'watch',strategy:'validation',example:'lesson'}});return;
    }
    if(d.c==='mine'){
      await load(board.g2.strategy.edition);redraw();return;
    }
    if(d.c==='origin'){
      await act({dataset:{do:'nav',key:'watch',strategy:'validation',edition:d.edition,symbol:d.symbol}});return;
    }
    const r=report;
    if(!r)return;
    if(d.c==='history'&&r.example)return archive();
    if(d.c==='trial')return trial(r);
    if(d.c==='feedback'){
      const item=r.trials.find(t=>t.number===Number(d.trial));
      return modal('规则反馈 · 仅本人可见',hint('记录观察期、重新锁定或风险审查的意见。不会外发。')+
        '<label>我的看法<textarea name="note" rows="4" required maxlength="500"></textarea></label>','保存反馈',async f=>{
          await req('/g2/lesson/feedback',{request_id:formKey,expected_version:item.revision,trial:item.number,example:r.example,note:f.note});
          dlg.close();await load('lesson');redraw();notify('反馈已保存到本人试跑');
        });
    }
    if(['adopt','keep'].includes(d.c))return choose(r,d);
    if(d.c==='gotoTrial')return $('#c-trial').scrollIntoView({block:'start'});
    if(d.c==='edition'){await load(Number(d.edition));mode='summary';}
    if(d.c==='case')selected=d.id;
    if(d.c==='missing'){await load(r.edition,!r.missing);selected=report.rows.find(x=>x.eligible)?.candidate_id||'';}
    if(d.c==='days'||d.c==='summary')mode=d.c;
    redraw();
  }
  document.addEventListener('click',ev=>{
    const b=ev.target.closest('button[data-c]');
    if(b&&board?.g2&&!independent)run(()=>click(b.dataset));
  });
  document.addEventListener('change',ev=>{
    if(ev.target.id==='c-day'&&report){day=ev.target.value;redraw();$('#c-day')?.focus({preventScroll:true});}
  });
  return {reset,load,sync,render,isExample:()=>!!report?.example};
})();
