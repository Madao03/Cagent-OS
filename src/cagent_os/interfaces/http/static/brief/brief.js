'use strict';

// Opt-in overlay in the dedicated lab only. Never ask the provider on page load.
(() => {
  const root = document.createElement('section');
  root.id = 'brief-zone';
  root.setAttribute('aria-label','主动持仓日报');
  $('#workspace').before(root);
  const topics={revenue:'营收环比',guidance:'非 GAAP 毛利率指引',hbm:'高带宽存储器',financing:'融资落地',payment:'客户回款',acceptance:'客户验收',keyword:'观察词'};
  const status={review:'需要复核',gap:'待补证',quiet:'未触发',due:'等待到期',waiting:'等待中',confirmed:'维持判断',revised:'已修订',closed:'停止跟踪',superseded:'已被更新'};
  const verbs={confirm:'确认维持',snooze:'等待',request_evidence:'待补证',revise:'修订判断'};
  const states={disabled:'未启用',unchecked:'尚未检查',checking:'正在补查',updated:'已取得新原件',quiet:'已检查 · 无新增',failed:'检查未完成'};
  const effects={counter:'反证',support:'支持',insufficient:'证据不足',unrelated:'无关'};
  let timer;
  const dt=t=>t?new Date(t).toISOString().replace('T',' ').slice(0,19):'暂无';
  const ctl=(action,text,id='',cls='br-link')=>'<button type="button" class="'+cls+'" data-brief="'+action+'" data-item="'+e(id)+'">'+e(text)+'</button>';
  function link(url){
    return /^https:\/\/www\.sec\.gov\/Archives\/edgar\/data\/\d+\/\d+\/[\w.-]+\.html?$/.test(url) ?
      '<a href="'+e(url)+'" target="_blank" rel="noreferrer noopener">SEC 原件 ↗</a>':'';
  }
  function sourceBox(feed){
    const incomplete=feed.status==='failed'||feed.status==='unchecked'||feed.status==='disabled';
    return '<div class="br-source'+(incomplete?' br-warning':'')+'"><div><b>'+e(feed.symbol)+'</b> · '+
      e(states[feed.status])+'</div><span>最近成功　'+dt(feed.last_ok)+' UTC</span>'+
      (incomplete||feed.status==='checking'?'<span>'+e(feed.reason)+' · '+(feed.last_ok?'自 '+dt(feed.last_ok)+' UTC 起':feed.status==='disabled'?'无新检查':'首次检查范围尚未确认')+'</span>':
        feed.quarantine?'<span>'+e(feed.reason)+'</span>':'')+'</div>';
  }
  function aiPart(item) {
    const ai=item.ai;
    return ai.status==='draft' ?
      '<div class="br-note"><b>AI 草稿 · '+e(effects[ai.effect])+'</b><p>'+e(ai.reason)+
      '</p><small>Codex 子代理 · 已核对原句与计划版本'+(ai.attached_at?' · '+dt(ai.attached_at)+' UTC':'')+'</small></div>' :
      '<div class="br-note"><b>AI 待分析</b><p>'+e(ai.reason)+'</p></div>';
  }
  function next(item){
    const last=item.actions[0];
    if(item.status==='waiting')return '等到 '+dt(last.until)+' UTC 复查。'+(last.note||'有新证据会提前提示。');
    if(item.status==='due')return '原定复核时间已到。'+(last.note||'请重新核查原判断。');
    if(item.status==='gap')return last?.note||'补齐同一期间与口径的原件，确认后再评估。';
    return item.ai.next_step||item.baseline.next_step||'对照本次公告与原假设，由本人决定是否修订。';
  }
  function briefCard(item){
    const r=item.rule, base=item.baseline;
    const text=r.value!=null ? '<div class="br-value"><strong>'+e(r.value)+'%</strong>'+
      (base.threshold!=null?'<span>复核线 '+e(base.threshold)+'%</span>':'')+'</div>':'';
    return '<article class="br-card panel" data-id="'+item.id+'">'+
      '<div class="br-title"><span>'+e(item.instrument)+'　/　'+e(item.lot)+' · '+e(topics[base.topic])+' · '+(item.held?'持仓':'观察')+'</span>'+
      '<span class="br-state">'+e(status[item.status])+(item.new?' · 新':'')+'</span></div>'+
      '<div class="br-core"><div><div class="br-mono">'+e(item.title)+'</div>'+
      '<h2>'+e(r.reason)+'</h2></div>'+text+'</div>'+
      '<div class="br-columns"><div><b>'+(r.code==='missing_baseline'?'缺事前基线 · 此为事后记录':'原判断')+'</b><p>'+e(base.thesis||'无事前判断')+'</p>'+
      '<small>'+dt(base.confirmed_at)+' UTC · '+(item.task_id==='brief-mu-demand'&&!base.card_id&&item.baseline.confirmed_at.startsWith('2026-12-16')?'事前情境模拟':'确认版本')+'</small>'+
      (base.disproof?'<p>反证条件　'+e(base.disproof)+'</p>':'')+'</div>'+aiPart(item)+'</div>'+
      (r.quote?'<blockquote lang="en">'+e(r.quote)+'</blockquote>':'')+
      '<div class="br-meta">'+ctl('proof','原文定位 · v'+item.edition+(r.line?' / 第 '+r.line+' 行':''),item.doc_id)+
      link(item.url)+(board.g3?window.g3Study.companyLink(item.symbol,item.doc_id):'')+'<small>SEC 受理 '+dt(item.published_at)+' · 取回 '+dt(item.received_at)+' UTC</small></div>'+
      '<div class="br-next"><b>下一步</b><span>'+e(next(item))+'</span></div>'+
      '<div class="br-actions">'+ctl('confirm','确认维持',item.id,'btn primary')+ctl('snooze','等待',item.id,'btn')+
      ctl('request_evidence','待补证',item.id,'btn')+ctl('revise','修订判断',item.id)+
      ctl('history','判断记录',item.id)+'</div></article>';
  }
  function short(item){
    const last=item.actions[0];
    return '<div class="br-short"><div><b>'+e(item.instrument)+' · '+e(item.lot)+'　'+e(status[item.status])+'</b>'+
      '<p>'+e(item.status==='waiting'?next(item):last?.note||item.rule.reason)+'</p></div><div class="br-actions">'+
      ctl('history','判断记录',item.id)+ctl('proof','依据 v'+item.edition,item.doc_id)+
      (board.g3?window.g3Study.companyLink(item.symbol,item.doc_id):'')+
      (item.status==='waiting'?ctl('confirm','结束等待',item.id):'')+'</div></div>';
  }
  function archives(data){
    return '<div class="br-archive panel"><div class="br-title"><b>共享公开原件 · '+data.documents.length+'</b><span>不含个人计划</span></div>'+
      (data.documents.map(doc=>'<div class="br-short"><div><b>'+e(doc.title)+' · v'+doc.edition+'</b><small>'+
        e(doc.symbol)+'　'+dt(doc.published_at)+' UTC　'+
        (data.items.some(x=>x.doc_id===doc.id)?'已关联本人事项':'收件箱 · 无相关计划')+'</small></div>'+
        ctl('proof','展开原文',doc.id)+'</div>').join('')||'<p class="br-empty">还没有可读取的原件。请查看来源状态。</p>')+'</div>';
  }
  function draw(){
    clearTimeout(timer);
    const wasOpen=!!root.querySelector('#m-filings[open]');
    root.replaceChildren();
    root.hidden=true;
    if (!labMode || !board?.day?.brief || independent || $('#app').hidden)return;
    const data=board.day.brief;
    const sim=$('#top .sim');
    if (sim) sim.textContent=board.g1?'模拟持仓':'模拟计划';
    const isInbox=screen==='tasks'&&$('#workspace .hub-tab[data-key="inbox"][aria-pressed=true]');
    if(isInbox){if(!board.g3){root.hidden=false;root.innerHTML=archives(data);}return;}
    const home=screen==='today' && $('#daily-digest');
    if (!home) {
      const task=detail?.task_id;
      const links=data.items.filter(i=>i.task_id===task && !['closed','superseded'].includes(i.status));
      if ($('#detail-head .topic-views') && links.length){
        $('#detail-head .br-associated')?.remove();
        const node=document.createElement('div');
        node.className='br-associated';
        node.innerHTML='公告跟踪　'+e(status[links[0].status])+'　'+askButton('nav','回今日处理','next','link',attr('key','today'));
        $('#detail-head').append(node);
        if (data.local_tasks?.includes(task)) {
          node.append(document.createTextNode('　下方单独处理本地研究事项，公告处置保留在今日。'));
        } else if (detail.kind==='manual') {
          const actions=$('#detail-body .focusbox .actions');
          if(actions) actions.hidden=true;
        }
      }
      return;
    }
    root.hidden=false;
    const scope=$('#workspace .hub-scope');
    if (scope) scope.innerHTML='<span>本地收件箱 · '+e(board.day.feed.reason)+'</span>'+askButton('hub-sources','本地检查说明','','link');
    const heading=$('#view-heading .heading p');
    if (heading) heading.textContent=heading.textContent.replace(/ · (\d+) 条新材料$/, ' · '+data.new_docs+' 份新公告 · $1 条本地材料');
    const checking=data.feeds.some(f=>['unchecked','checking'].includes(f.status));
    const sample=data.documents.some(d=>d.source!=='SEC EDGAR');
    const scopeLabel=sample?'模拟测试原件':data.documents.length?'真实公开原件':'暂无归档原件';
    const prioritize=data.items.filter(x=>['review','due','gap'].includes(x.status));
    const urgent=prioritize.filter(x=>x.held||x.ai.effect==='counter');
    const gaps=prioritize.filter(x=>!urgent.includes(x)&&x.status==='gap');
    const normal=prioritize.filter(x=>!urgent.includes(x)&&x.status!=='gap');
    const archived=data.items.filter(x=>!prioritize.includes(x));
    const waiting=archived.filter(x=>x.status==='waiting');
    const history=archived.filter(x=>x.status!=='waiting');
    const fold=(title,html,open=false)=>'<details class="br-fold" '+(open?'open':'')+'><summary>'+e(title)+'</summary>'+html+'</details>';
    root.innerHTML='<div class="br-top"><div><div class="br-label">'+(board.g2?'专项跟踪　/　SEC':'主动持仓日报　/　v0.1')+'</div><h2>公告与我的判断</h2></div>'+
      '<div class="br-actions">'+ctl('monitor','设置跟踪')+ctl('poll',checking?'检查中…':'检查来源','','btn')+'</div></div>'+
      '<div class="br-sources">'+data.feeds.map(sourceBox).join('')+'</div>'+
      '<p class="br-scope">SEC EDGAR · 8-K 业绩附件 99.1　/　'+scopeLabel+' × 模拟持仓与计划　/　首次取最近一份，后续每 30 分钟按游标补查</p>'+
      urgent.map(briefCard).join('')+
      (gaps.length?'<h3 class="br-local">需要补证 · '+gaps.length+'</h3>'+gaps.map(briefCard).join(''):'')+
      normal.slice(0,3).map(briefCard).join('')+
      (normal.length>3?fold('另有 '+(normal.length-3)+' 条普通复核',normal.slice(3).map(briefCard).join('')):'')+
      (waiting.length?fold('继续等待 · '+waiting.length,waiting.map(short).join(''),true):'')+
      (!prioritize.length&&!waiting.length?'<p class="br-empty">'+(checking?'后台正在取回公告，完成后刷新本页。':'当前档案暂无待复核的变化。已处理、未触发与停止跟踪的结果可在下方查看。')+'</p>':'')+
      (history.length?fold('已处理与历史 · '+history.length,history.map(short).join(''),!prioritize.length&&!waiting.length):'')+
      fold('公开原件与跟踪范围 · '+data.documents.length+' 份',archives(data)+plans(data))+
      '<div class="br-local">本地投研记录</div>';
    if(window.morning?.active()){
      const group=document.createElement('details');
      group.id='m-filings';group.className='m-secondary';group.open=wasOpen;
      group.innerHTML='<summary>公告跟踪与处置记录 · '+prioritize.length+' 项待核对</summary>';
      root.lastElementChild?.remove();
      group.append(...root.childNodes);root.append(group);
    }
    const poll=root.querySelector('[data-brief=poll]');
    poll.disabled=checking||!!board.g1?.offline;
    if (board.g1?.offline) poll.textContent='离线缓存';
    const until=data.items.filter(x=>x.status==='waiting').map(x=>Date.parse(x.actions[0].until));
    const delay=(checking||board.g1?.updating)?2700:Math.min(60000,...until.map(v=>Math.max(500,v-Date.now()+200)));
    const check=()=>{
      if(dlg.open || busy || document.hidden || root.querySelector('.br-fold[open] .br-archive')){
        timer=setTimeout(check,3000);return;
      }
      if (screen==='today' && !mobileDetail && !independent)run(()=>refresh());
    };
    timer=setTimeout(check,delay);
  }
  function plans(data){
    return data.plans.map(p=>'<div class="br-short"><div><b>'+e(p.instrument)+' · '+e(p.lot)+'</b>'+
      '<p>'+e(p.symbol)+' · '+e(topics[p.params.topic])+' · '+(p.active?(p.subscribed?(p.holding?'持仓跟踪':'观察计划'):'本次未检查'):'已停止')+'</p></div>'+
      askButton('record','回到事项','next','link',attr('id',p.task_id))+'</div>').join('')||
      '<p class="br-empty">尚未指定观察计划。</p>';
  }
  async function proof(id){
    const doc=await req('/brief/document/'+id);
    const refs=board.day.brief.items.filter(i=>i.doc_id===doc.id);
    const lines=new Set(refs.flatMap(i=>[i.rule.line,i.rule.period_line]));
    const calculations=refs.filter(i=>i.rule.formula);
    modal('公告原文 · v'+doc.edition,'<p class="tip">'+e(doc.title)+'</p><p>'+e(doc.locator)+'　'+link(doc.url)+'</p>'+
      '<small>事件日 '+e(doc.occurred_at||'未知')+'　SEC 受理 '+dt(doc.published_at)+' UTC<br>系统取回 '+dt(doc.received_at)+' UTC</small>'+
      calculations.map(i=>'<p class="note">'+e(i.lot)+' · 第 '+i.rule.line+' 行　'+e(i.rule.formula)+' ≈ '+e(i.rule.value)+'%</p>').join('')+
      '<div class="br-lines">'+doc.text.split(/\r?\n/).map((line,i)=>'<div class="'+(lines.has(i+1)?'quoted':'')+'"><span>'+(i+1)+'</span><span>'+e(line)+'</span></div>').join('')+'</div>'+
      '<small class="br-hash">原件 SHA-256　'+e(doc.raw_sha256||'测试材料')+'</small>','',null);
    const area=dlg.querySelector('.br-lines'),target=area.querySelector('.quoted');
    if(target)area.scrollTop=target.offsetTop-36;
  }
  function history(item){
    modal('判断记录 · '+item.lot, '<div class="note">当时假设　'+e(item.baseline.thesis)+'</div><p>'+e(item.rule.reason)+'</p>'+
      (item.actions.map(a=>'<div class="entry"><b>'+e(verbs[a.action])+'</b>　<small>'+dt(a.at)+' UTC</small><p>'+e(a.note||'维持原判断')+'</p>'+
        (a.until?'<small>复查 '+dt(a.until)+' UTC</small>':'')+'</div>').join('')||'<p class="tip">尚未处置。已阅不代表维持或改判。</p>')+
      askButton('record','回到原研究事项','next','link',attr('id',item.task_id)),'',null);
  }
  function decide(action,item){
    const waiting=action==='snooze';
    const label=waiting?'下次等什么':action==='revise'?'本人确认的新判断':action==='request_evidence'?'还缺哪份依据':'备注（选填）';
    const note=waiting?next(item):'';
    modal(verbs[action]+' · '+item.lot,'<p class="tip">'+e(item.baseline.thesis)+'</p><p>'+e(item.rule.reason)+'</p>'+
      (waiting?field('复核时间（本机时区）','until',dateLocal(Date.now()+86400000),'datetime-local'):'')+
      '<label>'+label+'<textarea name="note" maxlength="500" '+(action==='confirm'?'':'required')+'>'+e(note)+'</textarea></label>'+
      '<small>'+(waiting?'到期或收到影响同一假设的新证据时回到原事项。':'保留原件、原判断和本次处置，不发送交易指令。')+'</small>',
      waiting?'确认等待':'本人确认',async form=>{
        await req('/brief/act',{review_id:item.id,version:item.version,request_id:formKey,action,
          note:form.note,until:waiting?new Date(form.until).toISOString():null});
        dlg.close();await refresh();notify('已记录 · '+verbs[action]);
      });
  }
  function monitor(data){
    const free=board.items.filter(t=>t.status!=='cancelled'&&!data.plans.some(p=>p.task_id===t.task_id));
    if(!free.length)return modal('设置跟踪',plans(data)+'<p class="tip">先在研究中建立一个有原判断的事项，再选择要跟踪的公开发行人、假设和批次。历史公告不能补作事前预期。</p>'+
      askButton('manual','新建研究课题','plus','link'),'',null);
    const select=(name,label,rows)=>'<label>'+label+'<select name="'+name+'">'+rows.map(([key,v])=>'<option value="'+e(key)+'">'+e(v)+'</option>').join('')+'</select></label>';
    modal('设置公告跟踪',select('task_id','本人已确认的事项',free.map(t=>[t.task_id,t.instrument+' · '+t.lot+' · '+headline(t)]))+
      select('symbol','公开发行人',data.symbols.map(s=>[s,s]))+
      select('topic','关注的假设',Object.entries(topics))+
      field('观察词（自定义时必填）','term','','text','maxlength="64"')+
      duo(field('财季','fiscal_quarter','','text','placeholder="FY2027Q1"'),field('复核线 %','threshold','','number','step="any"'))+
      '<label class="source-ref"><input type="checkbox" name="holding">仅持有该批次期间跟踪</label><p class="tip">本人确认此发行人与所选工具相关。新计划从现在开始，不把历史预测当作事前基线。</p>',
      '确认跟踪',async form=>{
        await req('/brief/monitor',{...form,holding:!!form.holding,fiscal_quarter:form.fiscal_quarter.toUpperCase()||null,threshold:form.threshold||null});
        dlg.close();await refresh();notify('已记录跟踪范围');
      });
  }
  if(window.goalDesk)window.goalProof=proof;
  window.goalBriefReview=id=>{
    const record=board.day.brief.items.find(x=>x.id===id);
    if(!record)throw Error('跟踪版本已更新，请刷新');
    const content=record.status==='waiting'?short(record):briefCard(record);
    modal(record.instrument+' · '+record.lot+'复核','<div class="m-review">'+content+'</div>','',null);
    if(record.status==='gap')dlg.querySelector('[data-brief=confirm]')?.remove();
  };
  document.addEventListener('click',event=>{
    const b=event.target.closest('[data-brief]');
    if(!b||busy||(!root.contains(b)&&!b.closest('#dialog .m-review')))return;
    const action=b.dataset.brief,id=Number(b.dataset.item);
    const data=board.day.brief;
    const item=data.items.find(x=>x.id===id);
    run(async()=>{
      if(action==='poll'){await req('/brief/poll',{});notify('已请求后台补查');setTimeout(()=>run(()=>refresh()),400);return;}
      if(action==='monitor')return monitor(data);
      if(action==='proof')return proof(id);
      if(action==='history')return history(item);
      if(item&&Object.hasOwn(verbs,action))return decide(action,item);
    });
  });
  new MutationObserver(draw).observe($('#workspace'),{childList:true});
  new MutationObserver(draw).observe($('#main'),{attributes:true,attributeFilter:['class']});
  draw();
})();
