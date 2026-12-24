'use strict';

// The four views share the same desk, instrument identifiers and immutable edition IDs.
// This module only runs for an authenticated lab; independent mode reads the narrower desk.
const workspace = (() => {
  const root = document.getElementById('workspace');
  let tab = 'cases', entity = '', sector = '';
  const sections = {cases:'事项',inbox:'收件箱',company:'个股与标的',industry:'行业与分组'};
  const statuses = {unmonitored:'未开启监控', incomplete:'未完成', checked:'本地规则已核', unchecked:'未启用'};
  const norm = value => value.toUpperCase().replace(/:SPOT$/,':spot');
  const task = id => board.items.find(t=>t.task_id===id);
  const source = id => board.portfolio.inbox.find(x=>x.id===Number(id));
  const context = t => board.day.contexts[t.task_id];
  const empty = text => '<p class="hub-empty">'+e(text)+'</p>';
  const number = count => '<span class="num">'+count+'</span>';
  const button = (what,label,attrs='',cls='link') => askButton('hub-'+what,label,'',cls,attrs);
  const topic = t => nameOf(t) + ' · ' + t.lot;
  const jump = t => askButton('record',topic(t),'next','link',attr('id',t.task_id));
  const openSource = s => button('source',s.title+' · v'+s.revision,attr('id',s.id));
  const panel = (title,body,tool='',cls='') =>
    '<section class="panel hub-panel '+cls+'"><div class="bar list-head"><h2>'+e(title)+'</h2>'+tool+'</div>'+body+'</section>';
  const chip = (text,tone='')=>'<span class="chip '+tone+'">'+e(text)+'</span>';
  const since = ts => new Date(ts).toLocaleString('zh-CN',{hour12:false,year:'numeric',month:'2-digit',day:'2-digit',hour:'2-digit',minute:'2-digit'});
  const associated = id => board.items.filter(t=>context(t)?.materials.some(m=>m.id===id));
  function cases(){tab='cases';}
  function reset(start='cases'){
    tab=start;
    entity=sector='';
    root.replaceChildren();
    root.hidden=true;
  }

  function instruments(){
    const entries = new Map();
    function add(instrument,label,group) {
      const key=norm(instrument);
      if (!entries.has(key)) entries.set(key,{symbol:key,label:label||key,group:group||'未分组'});
    }
    board.watchlist.forEach(w=>add(w.instrument,w.label,w.group_name));
    board.day.positions.forEach(p=>add(p.instrument,p.label));
    board.items.filter(t=>!manual(t)).forEach(t=>add(t.instrument,nameOf(t)));
    board.portfolio.inbox.filter(s=>s.is_latest).forEach(s=>s.instruments.forEach(symbol=>add(symbol,symbol)));
    return [...entries.values()];
  }

  function followup(t) {
    const info=context(t);
    if (t.queue==='snoozed') return '延期至 '+fmt(t.disposition.until)+'。'+(t.disposition.note||'');
    if (t.has_gap) {
      if (t.disposition?.action==='request_evidence') return t.disposition.note || '按上次约定补齐资料';
      if (t.latest_attempt?.kind==='stale') return '核对更新的材料，上一份超出可用时点';
      if (t.status==='interrupted') return '上次检查中断，请重新核验';
      if (t.latest_observation?.conflict) return '核对同一时点的不同报价';
      if (isBTC(t) && check(t)?.code==='wrong_instrument') return '补现货周收盘原件。合约报价不能替代现货。';
      return check(t)?.route==='gap' ? check(t).reason : '补齐证据后再复核';
    }
    if (info.waiting_for) return info.waiting_for+' · '+info.due+' UTC';
    if (t.queue==='waiting') return '等待本期正式收盘';
    if (t.queue==='review') return '决定维持、修订还是继续等';
    if (t.queue==='pending') return '补入首次核验的原件';
    return t.disposition?.note || '等待新的同口径材料';
  }
  function focusRow(id){
    const t=task(id), ctx=context(t);
    return '<div class="hub-focus"><div class="bar"><b>'+e(topic(t))+'</b><div class="actions">'+
      (ctx.exited?chip('已退出 · 仅研究复核'):ctx.held?chip('持仓'):'')+(t.has_gap?chip('缺证','gap'):'')+tag(t.queue)+'</div></div><h3>'+e(headline(t))+'</h3>'+
      '<p class="hub-change">'+e(summary(t))+'</p>'+
      '<dl><div><dt>原判断</dt><dd>'+e(ctx.judgment || '还未记录')+'</dd></div>'+
      (ctx.later_note?'<div><dt>后续意见</dt><dd>'+e(ctx.later_note)+'</dd></div>':'')+
      '<div><dt>下一步</dt><dd>'+e(followup(t))+'</dd></div></dl>'+
      '<div class="bar">'+(t.last_verified ? button('proof','核对依据 · v'+t.last_verified.revision,
      attr('id',id)+' '+attr('version',t.last_verified.version)) : '<small>没有同口径的已核材料</small>')+
      askButton('select','复核这笔','next','btn',attr('id',id))+'</div></div>';
  }
  function compactRow(id){
    const t=task(id);
    return '<button type="button" class="task" data-do="select" '+attr('id',id)+'><div class="bar"><b>'+
      e(topic(t))+'</b>'+tag(t.queue)+'</div><p>'+e(t.has_gap||['waiting','snoozed'].includes(t.queue) ? followup(t) : headline(t))+'</p></button>';
  }
  function fold(label,body) {
    return body ? '<details class="hub-fold"><summary>'+e(label)+'</summary>'+body+'</details>' : '';
  }
  function coverage(){
    const rows=board.day.coverage, feed=board.day.feed;
    const body=rows.map(w=>'<div class="hub-check"><div class="bar"><b>'+e(w.instrument)+'</b>'+
      chip(statuses[w.status]||'未检查',w.status==='checked'?'confirmed':'gap')+'</div><p>'+e(w.reason)+
      '</p>'+(w.last_check?'<small>最近尝试　'+fmt(w.last_check)+'</small>':'')+'</div>').join('');
    return panel('检查范围', '<div class="hub-check"><div class="bar"><b>本地资料目录</b>'+
      chip(feed.status==='checked'?'已扫描':statuses[feed.status],feed.status==='checked'?'confirmed':'gap')+
      '</div><p>'+e(feed.reason)+'</p>'+(feed.at?'<small>'+fmt(feed.at)+' · '+feed.files+' 份文件</small>':'')+
      '</div>'+body+'<p class="hub-hint">只核对已配置的事项与本地材料。未接入实时市场、新闻或券商账户。</p>',
      button('sources','来源说明'));
  }

  function positions(all){
    const rows=(all?board.portfolio.positions:board.day.positions);
    const body=rows.map(p=>{
      const info=board.day.positions.find(row=>row.instrument===p.instrument&&row.lot===p.lot);
      const ids=info?.task_ids||[];
      const refs=info?.materials||[];
      const index=board.portfolio.positions.findIndex(row=>row.instrument===p.instrument&&row.lot===p.lot);
      return '<div class="hub-lot"><div class="bar"><strong>'+e(p.label)+' · '+e(p.lot)+'</strong>'+
        (info?'<b class="num">'+e(p.quantity)+' 单位</b>':chip('已退出'))+'</div>'+
        '<small>'+e(p.instrument)+'　·　'+e(p.currency)+'　·　'+since(p.as_of)+'</small>'+
        (info ? chip(statuses[info.coverage],info.coverage==='checked'?'confirmed':'gap')+
        '<p>'+(ids.length?ids.map(id=>e(headline(task(id)))).join(' / '):'该工具与批次还没有对应的研究计划。')+'</p>':'')+
        (refs.length?'<div class="hub-refs">'+refs.map(id=>openSource(source(id))).join('')+'</div>':'')+
        '<div class="actions">'+ids.map(id=>jump(task(id))).join('')+
        (all?button('position','更新数量',attr('id',index)):'')+
        (info?button('entity','查看标的',attr('symbol',p.instrument)):'')+'</div></div>';
    }).join('');
    return panel(all?'本人持仓快照':'持仓日报', (body||empty('尚无本人确认的持仓。自选、研究批次和模拟成交均不会自动计入。'))+
      (body?'<p class="hub-hint">数量来自本人录入，按工具和批次匹配。相关材料仅供核对。</p>':''),
      all?number(rows.length):button('portfolio',rows.length?'查看组合':'记录持仓'));
  }

  function intakeRow(s){
    const count=associated(s.id).length;
    return '<button class="task intake-row" data-do="hub-source" '+attr('id',s.id)+'><div class="bar"><strong>'+
      e(s.title)+'</strong>'+chip(!s.is_latest?'旧版本':board.day.unread.includes(s.id)?'新材料':'v'+s.revision)+'</div>'+
      '<p>'+e(s.locator)+' · '+fmt(s.at)+'</p><small>'+
      e(s.instruments.join(' / ')||(!count?'未归类':'已指定批次'))+'　·　'+count+' 项关联</small></button>';
  }

  function today(){
    const d=board.day;
    const gapOnly=d.gaps.filter(id=>!d.priority.includes(id));
    const gaps=gapOnly.map(compactRow).join('');
    const others=d.pending.filter(id=>!d.gaps.includes(id));
    const rest=d.remaining.filter(id=>!d.gaps.includes(id));
    const quiet=d.changed.filter(id=>task(id).queue==='quiet'&&!d.waiting.includes(id)&&!task(id).has_gap);
    const recent=d.unread.map(id=>source(id));
    const priority=d.priority.map(focusRow).join('');
    const outstanding=others.concat(rest);
    const lead=priority ? '优先复核' : '个人条件';
    const highlights=panel(lead,priority||empty('当前已载入的个人事项中没有未处置的触发。检查范围另列。'),number(d.priority.length));
    const waiting=d.waiting.filter(id=>!d.gaps.includes(id)).map(compactRow).join('');
    const sections=[
      highlights,
      '<div id="review-due"></div>',
      gaps?panel('其他待补证',gaps,number(gapOnly.length)):'',
      outstanding.length?panel('其他待办',outstanding.slice(0,3).map(compactRow).join('')+
        fold('另有 '+(outstanding.length-3)+' 项',outstanding.slice(3).map(compactRow).join('')),number(outstanding.length)):'',
      quiet.length?panel('已检查 · 未触发',quiet.map(compactRow).join(''),number(quiet.length)):'',
      waiting?panel('继续等待',waiting,number(d.waiting.filter(id=>!d.gaps.includes(id)).length)):''
    ];
    const intake=panel('新到资料',recent.slice(0,3).map(intakeRow).join('')+
      (recent.length>3?'<p class="hub-hint">另有 '+(recent.length-3)+' 条，打开收件箱查看。</p>':'')+
      (recent.length?'':empty('本次未收到新材料。可以先收下原文，之后再决定关联哪笔判断。')),button('inbox','收件箱'));
    const pendingSources=d.coverage.filter(w=>w.status==='incomplete').length;
    const unconfigured=d.coverage.filter(w=>w.status==='unmonitored').length;
    const local=d.feed.status==='incomplete'?'本地资料读取不完整':d.feed.status==='checked'?'已查本地目录':'未配置本地目录';
    root.innerHTML='<div class="hub-scope"><span>本地规则　'+(d.coverage.length-pendingSources-unconfigured)+
      ' 个工具已核 · '+pendingSources+' 个未完成 · '+unconfigured+' 个未开启监控</span><span>'+
      local+' · 未接入外部新闻</span>'+button('sources','检查说明')+'</div><div id="daily-digest" class="hub-columns"><div>'+sections.join('')+'</div><div>'+
      (board.g1?'':positions(false))+intake+coverage()+'</div></div>';
  }

  function inbox(){
    const items=board.portfolio.inbox;
    const updates=items.filter(s=>s.is_latest);
    const history=items.filter(s=>!s.is_latest);
    root.insertAdjacentHTML('beforeend','<div class="hub-columns"><div>'+panel('全部材料',
      updates.map(intakeRow).join('')||empty('还没有材料。先粘贴原文，标的和计划稍后再选。'),number(updates.length))+
      fold('查看历史版本 · '+history.length,history.map(intakeRow).join(''))+'</div><div>'+
      panel('来源与处理','<div class="hub-check"><p>'+e(board.day.feed.reason)+'</p><p>投递一次可关联多个标的和批次。规则仅提供阅读建议，核验与最终判断需要单独确认。</p></div>',button('sources','检查说明'))+
      '</div></div>');
  }
  function company(){
    const all=instruments();
    const current=entity ? all.find(r=>r.symbol===entity) : all[0];
    if(!current){
      marketChart.hide();
      root.insertAdjacentHTML('beforeend',empty(entity ? '该标的不在当前范围。请选择其他标的。' : '请在看盘添加自选，或在组合录入持仓。')+
        all.map(r=>button('entity',r.label,attr('symbol',r.symbol))).join(''));
      return;
    }
    entity=current.symbol;
    const matches=board.items.filter(t=>norm(t.instrument)===entity);
    const materials=board.portfolio.inbox.filter(s=>s.is_latest&&(s.instruments.includes(entity)||
      matches.some(t=>s.task_ids.includes(t.task_id))));
    $('#desk-layout').hidden=false;
    $('#main').classList.add('hub-entity');
    $('#desk-list').innerHTML=panel('研究标的',all.map(r=>'<button class="task" data-do="hub-entity" '+
      attr('symbol',r.symbol)+' aria-pressed="'+(entity===r.symbol)+'"><strong>'+e(r.label)+'</strong>'+
      '<small class="hub-meta">'+e(r.symbol)+'　·　'+e(r.group)+'</small></button>').join(''),number(all.length));
    $('#detail-head').innerHTML='<div class="bar entity-title"><div><h2>'+e(current.label)+'</h2><small>'+
      e(entity)+'</small></div>'+button('industry',current.group+' ↗',attr('key',current.group))+'</div>';
    const v=board.watchlist.find(w=>norm(w.instrument)===entity)?.instrument||entity;
    const fromDesk = board.watchlist.some(x=>norm(x.instrument)===entity) ||
      board.day.positions.some(x=>x.instrument===entity) || matches.some(t=>!manual(t));
    // A ticker supplied only by an incoming file must never cause an external request.
    marketChart.show('entity:'+entity,fromDesk ? marketChart.resolve(entity,watchVenue(v)) : null);
    $('#detail-body').innerHTML=panel('对应判断与批次',matches.map(t=>'<div class="hub-check">'+jump(t)+
      '<p>'+e(context(t)?.judgment||headline(t))+'</p></div>').join('')||empty('还没有个人判断，可从这个标的立题。'),
      askButton('manual','新建课题','plus','link',attr('symbol',entity)))+
      panel('关联事件与材料',materials.map(intakeRow).join('')||empty('暂无关联材料。'),button('capture','收下材料',attr('symbol',entity)));
  }

  function industry(){
    const groups = new Map();
    instruments().forEach(row=>{
      if(!groups.has(row.group))groups.set(row.group,[]);
      groups.get(row.group).push(row);
    });
    if (!groups.has(sector))sector=groups.keys().next().value;
    if(!sector){root.insertAdjacentHTML('beforeend',empty('添加自选并指定分组后，可以从这里查看对应材料。'));return;}
    const rows=groups.get(sector);
    const keys=new Set(rows.map(r=>r.symbol));
    const items=board.portfolio.inbox.filter(s=>s.is_latest && (s.instruments.some(k=>keys.has(k))||
      associated(s.id).some(t=>keys.has(norm(t.instrument)))));
    root.insertAdjacentHTML('beforeend','<div class="hub-columns"><div>'+panel('行业与观察组',
      '<div class="actions hub-group">'+[...groups.keys()].map(g=>button('industry',g,attr('key',g)+
        ' aria-pressed="'+(g===sector)+'"','btn')).join('')+'</div>'+
      rows.map(r=>'<div class="bar hub-check"><div><b>'+e(r.label)+'</b><small class="hub-meta">'+e(r.symbol)+
        '</small></div>'+button('entity','查看标的',attr('symbol',r.symbol))+'</div>').join('')+
      '<p class="hub-hint">分组来自本人的自选。分在同一组不代表已核实的供货关系。</p>')+
      '</div><div>'+panel(sector+' · 关联材料',items.map(intakeRow).join('')||empty('本组暂无可定位的材料。'),number(items.length))+'</div></div>');
  }

  function paint(){
    const wasOpen=!!root.querySelector('#m-archive[open]');
    root.replaceChildren();root.hidden=true;
    if(!labMode || independent || !board.day)return false;
    const home=screen==='today'&&!mobileDetail;
    const research=screen==='tasks';
    if(!home && !research && screen!=='log')return false;
    root.hidden=false;
    if(research){
      const tabs=board.g3 ? {company:'个股研究',industry:'行业图谱',cases:'研究课题',inbox:'稍后读'} : sections;
      root.innerHTML='<div class="hub-tabs" role="group" aria-label="研究入口">'+Object.entries(tabs).map(([k,n])=>
        button('tab',n,attr('key',k)+' aria-pressed="'+(tab===k)+'"','hub-tab')).join('')+'</div>';
      if(tab==='cases'){
        if(board.g3)root.insertAdjacentHTML('beforeend',
          '<div class="r-row"><span>按课题记录判断、补充证据和安排复核。</span>'+
          askButton('new','核验模板 · MU 指引 / BTC 周收盘','plus','link')+'</div>');
        return false;
      }
    }
    $('#desk-layout').hidden=true;
    for(const id of ['desk-list','detail-head','detail-body'])document.getElementById(id).replaceChildren();
    if(!research||tab!=='company')marketChart.hide();
    if (research && board.g3) {
      const study=window.g3Study;
      if(tab==='company'){
        entity=study.company(root,entity,instruments());
      }else if(tab==='industry'){
        study.graph(root,entity);
        // Watch groups are personal labels, independent of verified industry links.
        industry();
        const groups=root.lastElementChild;
        if(groups?.matches('.hub-columns,.hub-empty')){
          const extra=document.createElement('details');
          extra.className='r-groups';
          extra.innerHTML='<summary>我的观察组与材料</summary>';
          root.append(extra);extra.append(groups);
          extra.open=!!sector&&study.groupsOpen();
        }
      }else if(tab==='inbox'){
        study.reading(root);
      }
      return true;
    }
    if(home){
      today();
      if(window.morning?.active()){
        const archive=document.createElement('details');
        archive.id='m-archive';archive.className='m-secondary';archive.open=wasOpen;
        archive.innerHTML='<summary>研究进度与本地材料</summary>';
        archive.append(...root.childNodes);root.append(archive);
      }
    }
    else if(research)({inbox,company,industry})[tab]();
    else {
      const due=board.day.due.map(row=>'<div class="hub-check">'+jump(task(row.task_id))+
        '<p>'+e(row.thesis)+'</p><small>'+e(row.due)+' UTC</small></div>').join('');
      root.innerHTML='<div class="hub-columns"><div>'+(board.g1?fold('批次与原研究记录',positions(true)):positions(true))+'</div><div>'+panel('到期判断',due||empty('暂无到期复盘。'))+
        '</div></div><h2 class="hub-sub">处置记录</h2>';
    }
    if(board.g1 && research && typeof g1Research!=='undefined') g1Research.paint(tab,entity,sector);
    return true;
  }

  function related(t){
    if(!t||independent||!labMode||!board.day)return;
    if(board.g3 && screen==='tasks'){
      $('#detail-head').insertAdjacentHTML('afterbegin',window.g3Study.topicLinks(t));
    }
    if (screen==='today') $('#detail-head').insertAdjacentHTML('afterbegin',
      '<div class="hub-back">'+button('return','← 今日一览')+'</div>');
    const refs=context(t)?.materials||[];
    if (refs.length)$('#detail-head').insertAdjacentHTML('beforeend',
      '<div class="hub-refs">'+refs.map(r=>openSource(source(r.id))).join('')+'</div>');
  }
  const checklist = (selectedIds,locked) => '<fieldset class="card-sources"><legend>关联个人事项（可选）</legend>'+
    (board.items.filter(t=>t.status!=='cancelled').map(t=>'<label class="source-ref"><input type="checkbox" '+
      'name="targets" value="'+e(t.task_id)+'" '+(selectedIds.includes(t.task_id)?(locked?'checked disabled':'checked'):'')+'>'+
      e(topic(t))+' · '+e(period(t))+'</label>').join('')||'<small>暂时没有可用事项</small>')+'</fieldset>';

  function preview(s){
    const connections=associated(s.id);
    const impacted=connections.map(t=>{
      const ctx=context(t), recommendation=ctx.materials.find(m=>m.id===s.id);
      return '<div class="hub-check">'+jump(t)+'<p>上次判断　'+e(ctx.judgment||'还没保存判断')+
        '</p><p>原定观察　'+e(ctx.waiting_for||followup(t))+'</p><small>'+
        e(recommendation.reason)+'</small>'+(ctx.later_note?'<p>后续意见　'+e(ctx.later_note)+'</p>':'')+'</div>';
    }).join('');
    const links=s.is_latest?'<div class="actions">'+button('link','关联工具或事项',attr('id',s.id),'btn')+
      button('revise','录入更正',attr('id',s.id))+'</div>':'<p>这是旧版，当前核对使用该出处的最新版。</p>';
    modal(s.title,'<p class="tip">'+e(s.locator)+'　·　v'+s.revision+'　·　收录 '+fmt(s.at)+'</p>'+
      '<blockquote class="book-quote">'+e(s.text)+'</blockquote><p class="tip">原文摘录，未经财报口径核验。</p>'+
      links + (impacted?'<h3 class="hub-sub">关联判断 · 规则初筛</h3>'+impacted:'')+
      '<p class="tip">仅本人可见。匹配同一工具不代表每一批持仓都受影响。</p>', '',null);
  }

  async function save(entry,version){
    const receipt=await req('/portfolio',{...entry,expected_version:version,request_id:formKey});
    dlg.close();
    await refresh();
    notify(receipt.duplicate?'已合并重复记录':entry.action==='position'?'持仓快照已记录':'资料已保存');
  }
  function intake(s=null, linking=false, symbol=''){
    const version=board.portfolio.version;
    const base=linking?'<p class="tip">'+e(s.title)+' · v'+s.revision+'　追加工具或批次，已有标签将保留。</p>':
      field('材料标题','title',s?.title||'','text','required maxlength="160"')+
      field('来源与位置','locator',s?.locator||'','text','required maxlength="500"'+(s?' readonly':''))+
      '<label>原文<textarea name="text" required maxlength="20000">'+e(s?.text||'')+'</textarea></label>';
    modal(linking?'关联已有材料':s?'录入更正':'收下材料','<p class="tip">仅本人可见。可暂不指定标的。只填代码会匹配该工具的各批次。选中具体事项后，仅在指定批次参与问答与复核。</p>'+
      base+(linking&&s.instruments.length?'<small>原工具　'+e(s.instruments.join(' · '))+'</small>':'')+
      field(linking?'追加交易工具（可选）':'交易工具（可选，用逗号分隔）','symbols',s?(linking?'':s.instruments.join(', ')):symbol,'text','placeholder="NASDAQ:MU, NASDAQ:NVDA"')+
      checklist(s?.task_ids||[],linking),linking?'保存关联':'存入收件箱',async form=>{
        const instruments=form.symbols.split(/[,，\s]+/).filter(Boolean);
        const task_ids=new FormData($('#action-form')).getAll('targets');
        const extra=linking ? {action:'link',id:s.id} :
          {action:'capture',title:form.title,locator:form.locator,text:form.text,replaces_id:s?.id||null};
        await save({...extra,task_ids,instruments},version);
      });
  }

  function position(existing){
    const version=board.portfolio.version;
    const lock=existing?' readonly':'';
    modal(existing?'更新持仓快照':'记录持仓快照',
      '<p class="tip">仅供本机演练。填写截至该时点的总数量，填 0 关闭这一批次。不会下单。</p>'+
      field('交易工具（含交易所）','instrument',existing?.instrument||'','text','placeholder="HKEX:100" required maxlength="96"'+lock)+
      duo(field('显示名称','label',existing?.label||'','text','required maxlength="100"'),
          field('批次','lot',existing?.lot||'底仓','text','required maxlength="64"'+lock))+
      duo(field('当前数量','quantity','','text','required inputmode="decimal"'),
          field('计价币种','currency',existing?.currency||'','text','placeholder="HKD" required maxlength="12"'+lock))+
      field('快照时点（本地时间）','as_of',new Date(Date.now()-new Date().getTimezoneOffset()*60000).toISOString().slice(0,23),'datetime-local','required step="0.001"')+
      (existing?'<p class="tip">上次记录　'+e(existing.quantity)+' 单位 · '+since(existing.as_of)+'</p>':''),
      '确认记录',async values=>{
        const stamp = new Date(values.as_of);
        if (!Number.isFinite(+stamp) || +stamp>Date.now()) throw Error('请核对快照时间。');
        await save({action:'position',...values,as_of:stamp.toISOString()},version);
      });
  }
  async function action(what,data){
    const {symbol,key,id,version}=data;
    if (what==='hub-source') return preview(source(id));
    if (what==='hub-position') return position(board.portfolio.positions[Number(id)]);
    if (what==='hub-capture') return intake(null,false,symbol);
    if (what==='hub-link'||what==='hub-revise'){
      dlg.close();
      return intake(source(id),what==='hub-link');
    }
    if (what==='hub-sources'){
      const feed=board.day.feed;
      if(window.memberDesk)return modal('资料与来源','<p class="tip">在「研究」中收下材料，或在「今日」录入社媒摘录。个人笔记、持仓与判断分别保存在本人空间。</p><p>'+e(feed.reason)+'</p>','',null);
      return modal('这次查了哪些来源？','<p class="tip">个人事项只检查已录入或已提交的证据。持仓数量来自本人快照，不从交易账户读取。</p>'+
        '<h3>本地资料投递</h3><p class="tip">'+e(feed.reason)+'</p><p>运行期间每 30 秒检查当前身份的专用目录。浏览器关闭后，终端仍须运行。回到今日或刷新后可见新投递，下次启动会补查。</p>'+
        '<p class="note">'+(board.g1?'temp/goal01/desk/inputs/':'temp/research-lab/inputs/')+e(actor)+'/</p><p>只读取自备 JSON 文件。'+(board.g2?'公共订阅覆盖见持仓日报。':'未开启新闻联网抓取。')+'外部图表和历史样本均不计入今日覆盖。</p>','',null);
    }
    if (what==='hub-proof') {
      return replay(Number(version),task(id));
    }
    if (what==='hub-portfolio'){screen='log';cases();}
    else if (what==='hub-return'){screen='today';cases();}
    else{
      screen='tasks';
      tab=what==='hub-tab'?key:what==='hub-inbox'?'inbox':what==='hub-entity'?'company':'industry';
      if(what==='hub-entity'){
        if(dlg.open)dlg.close();
        entity=board.g3?norm(symbol):symbol;
        if(board.g3)window.g3Study.target(data);
      }
      if(board.g3&&tab==='industry')window.g3Study.locate(what==='hub-industry'?null:entity,what==='hub-industry');
      if(what==='hub-industry')sector=key;
    }
    mobileDetail=false;
    showNotes=false;
    await refresh();
    if (what==='hub-portfolio' && !board.day.positions.length) {
      if(board.g1) window.goalDesk.position(); else position();
    }
    window.scrollTo(0,0);
  }
  function citation(id){
    const item=source(id);
    if (!item) return '<small>资料不在本次快照中，请刷新</small>';
    return '<span class="hub-pinned">'+openSource(item)+(item.is_latest?'':'<small>该出处已有更新</small>')+'</span>';
  }
  return Object.freeze({reset,cases,action,paint,related,citation,norm});
})();
