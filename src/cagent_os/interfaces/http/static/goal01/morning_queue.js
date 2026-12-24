'use strict';

// The desk owns all writes. Opening a task, a calendar source or a plan never
// changes the state of the other records linked to it.
window.morningQueue = (() => {
  const kinds={todo:'待办',review:'复核',earnings:'财报',macro:'宏观',event:'事件'};
  const periodName={'1d':'日线','1w':'周线','1mo':'月线'};
  const condition={touch_below:'最低价 ≤',touch_above:'最高价 ≥',close_above:'收盘价 >',close_below:'收盘价 <'};
  const gaps={stale:'行情滞后',pending:'等待检查',gap:'缺行情'};
  const join=(...parts)=>parts.filter(Boolean).join(' · ');
  const shortcut=(op,label,attrs='')=>'<button type="button" class="m-link" data-g1="'+op+'" '+attrs+'>'+e(label)+'</button>';
  const record=(id,label='继续 →')=>askButton('record',label,'','m-link',attr('id',id));
  const fold=(id,label,rows)=>rows.length?'<details class="g-fold" id="mq-'+id+'"><summary>'+e(label)+' · '+rows.length+'</summary>'+rows.join('')+'</details>':'';
  const empty=text=>'<p class="mq-empty">'+e(text)+'</p>';
  const row=(title,note,action)=>'<div class="mq-row"><div><h3>'+e(title)+'</h3><p>'+e(note)+'</p></div>'+action+'</div>';

  function agendaRow(item,today,task){
    const id=attr('id',item.item_id), late=!item.done&&item.due<today;
    const when=join(kinds[item.kind],item.due===today?'今天':item.due,late?'已逾期':'',task&&code(task.instrument));
    const actions=(item.done?'':shortcut('move','改期',id))+
      (item.history.length>1?shortcut('history','记录',id):'');
    return '<div class="mq-row g-task" id="mq-task-'+e(item.item_id)+'">'+
      '<button class="g-check" type="button" data-g1="done" '+id+' aria-label="'+(item.done?'重新打开':'完成')+e(item.title)+'" aria-pressed="'+item.done+'">'+(item.done?'✓':'')+'</button>'+
      '<div><h3>'+e(item.title)+'</h3><div class="mq-tools"><small class="'+(late?'g-down':'')+'">'+e(when)+'</small>'+actions+'</div></div>'+
      (task?record(task.task_id):'')+'</div>';
  }

  function waitingRows(tasks){
    const {plan}=board.g1, {day}=board;
    const rows=[];
    for(const item of day.brief?.items||[]){
      if(item.status!=='waiting')continue;
      const last=item.actions[0];
      const until=new Date(last.until).toISOString().slice(0,16).replace('T',' ')+' UTC';
      rows.push(row(join(code(item.instrument),item.lot,item.title),join('复查 '+until,last.note),
        '<button type="button" class="m-link" data-m="review" '+attr('id',item.id)+'>看条件</button>'));
    }
    const active=new Set(plan.triggers.filter(t=>!t.action&&!t.corrected).map(t=>t.plan_id));
    const plans=plan.plans.filter(p=>!['expired','cancelled','lot_closed','triggered'].includes(p.state)&&!active.has(p.plan_id));
    plans.sort((a,b)=>Number(!!gaps[b.state])-Number(!!gaps[a.state]));
    for(const p of plans){
      const value=p.threshold+(p.currency?'\u00a0'+p.currency:'');
      const title=join(code(p.instrument),gaps[p.state],periodName[p.period]+condition[p.relation]+' '+value);
      const detail=join(p.lot||'观察',p.reason);
      const links=(tasks.has(p.task_id)?record(p.task_id,'进入研究'):'')+shortcut('todo','安排研究',attr('plan',p.plan_id));
      rows.push('<div class="mq-row"><div><h3>'+e(title)+'</h3><p>'+e(detail)+'</p>'+
        '<div class="mq-tools mq-extra"><small>'+e(p.source||'行情未配置')+'</small>'+links+'</div></div>'+
        shortcut('plansFor','看条件',attr('symbol',p.instrument))+'</div>');
    }
    for(const id of day.waiting){
      const t=tasks.get(id),ctx=day.contexts[id];
      if(!t||t.has_gap||t.status==='cancelled'||day.due.some(d=>d.task_id===id&&d.card_id===ctx?.card_id))continue;
      const next=t.queue==='snoozed'?join('延期至 '+fmt(t.disposition.until)+'（本机时间）',t.disposition.note):
        join(ctx?.waiting_for||'等待本期收盘',ctx?.due&&ctx.due+' UTC');
      rows.push(row(join(nameOf(t),t.lot,headline(t)),next,record(id,'看条件')));
    }
    return rows;
  }

  function queue(today,tasks){
    const {day}=board,items=board.g1.agenda.items;
    const item=a=>agendaRow(a,today,tasks.get(a.task_id));
    const due=items.filter(a=>!a.done&&a.due<=today);
    const next=items.filter(a=>!a.done&&a.due>today);
    const done=items.filter(a=>a.done);
    const timed=board.g3?window.g3Study.dueRows(true):[];
    const rows=timed.concat(due.map(item));
    for(const d of day.due){
      const task=tasks.get(d.task_id);
      if(task)rows.push(row(d.thesis,join(nameOf(task),task.lot,d.due+' UTC','到期复盘'),
        askButton('due','复盘 →','','m-link',attr('id',d.task_id)+' '+attr('version',d.card_id))));
    }
    // A scheduled action and a research question have independent lifecycles.
    // A visible action already opens the same task, even after a feed refresh.
    const seen=new Set([...due,...day.due].map(x=>x.task_id).concat(day.priority,day.gaps));
    // A returned proposal belongs to its original plan. It should not appear
    // as a second outstanding manual question after the owner has dealt with it.
    for(const plan of board.g4?.items||[]){
      for(const event of plan.history){
        if(event.kind==='ask' && !(plan.state==='pending'&&plan.request?.task_id===event.data.task_id)){
          seen.add(event.data.task_id);
        }
      }
    }
    for(const link of board.g2?.links||[]){
      const t=tasks.get(link.task_id);
      if(!link.document_id||!t||seen.has(t.task_id)||t.status==='cancelled'||!['review','pending'].includes(t.queue))continue;
      seen.add(t.task_id);
      rows.push(row(t.target.question||link.question||link.title,
        join('待研究',code(t.instrument),link.channel==='social'?'社媒':'资讯',link.source),record(t.task_id)));
    }
    // Do not turn a future reminder or a watched price into an urgent manual task.
    const scheduled=new Set([...next,...board.g1.plan.plans.filter(p=>!['expired','cancelled','lot_closed'].includes(p.state))].map(x=>x.task_id));
    for(const id of [...day.pending,...day.remaining]){
      const t=tasks.get(id);
      if(!t||seen.has(id)||t.kind==='manual'&&scheduled.has(id)&&!t.disposition)continue;
      rows.push(row(headline(t),join(nameOf(t),t.lot,t.queue==='pending'?'待核验':'待研究'),record(id)));
    }
    const waits=waitingRows(tasks);
    const opened=document.getElementById('mq-waits')?.classList.contains('mq-open')||false;
    const toggle=waits.length?'<button type="button" class="m-link" aria-controls="mq-waits" aria-expanded="'+opened+'">'+(opened?'收起等待项':'查看等待项')+'</button>':'';
    const overdue=due.slice(Math.max(0,3-timed.length)).filter(x=>x.due<today).length;
    return '<section class="m-panel m-queue"><div class="m-head"><h2>待办与复核</h2><div class="mq-tools">'+shortcut('todo','＋ 待办')+toggle+'</div></div>'+
      '<div class="mq-body">'+(rows.slice(0,3).join('')||empty('今天暂无到期待办。'))+
      fold('more',overdue?'更多待办与复核（含 '+overdue+' 项逾期）':'更多待办与复核',rows.slice(3))+
      (waits.length?'<div id="mq-waits" class="'+(opened?'mq-open ':'')+(rows.length<3?'mq-preview':'')+'">'+waits.join('')+
        '<div class="mq-extra">'+shortcut('showAll','全部计划 →')+'</div></div>':'')+
      fold('later','稍后',next.map(item))+fold('done','已完成',done.map(item))+'</div></section>';
  }

  function calendarSource(calendar){
    const changes=(calendar.history||[]).slice(-12).reverse();
    const label={error:'检查失败',tba:'待公布',unknown:'未提供日期',past:'已过去'};
    const history=changes.map(c=>{
      const stamp=new Date(c.at).toISOString().slice(0,16).replace('T',' ')+' UTC';
      const checks=Object.entries(c.rows).map(([symbol,state])=>symbol+' '+(label[state]||state));
      return '<p>'+e(join(stamp,...checks))+'</p>';
    });
    const status=calendar.status||'日历来源尚未核对。';
    const issues=/未核实|尚未|检查失败|未提供|待公布|缓存异常|已过|尚无|无后续/.test(status);
    return '<details class="g-fold" id="mq-sources"><summary>来源与核查记录'+(issues?' · 部分日期待核':'')+'</summary>'+
      '<p>'+e(status)+'</p>'+fold('history','财报日期核查记录',history)+'</details>';
  }

  function calendar(today,now){
    const {calendar,agenda}=board.g1;
    // These are calendar dates, without a time of day. Compare each public
    // event to today's date in its own zone and keep private dates local.
    const byZone=new Map();
    function start(zone){
      if(!zone)return today;
      if(!byZone.has(zone))byZone.set(zone,new Intl.DateTimeFormat('sv-SE',{timeZone:zone}).format(now));
      return byZone.get(zone);
    }
    const linked=new Set();
    const events=calendar.events.map((event,index)=>{
      const existing=agenda.items.find(a=>a.calendar_key?a.calendar_key===event.calendar_key:
        a.kind===event.kind&&a.title===event.title&&a.history[0]?.due===event.date);
      if(existing)linked.add(existing.item_id);
      const action=existing?
        '<button type="button" class="m-link" '+attr('mq-item',existing.item_id)+'>'+(existing.done?'已完成':'已安排')+'</button>':
        shortcut('event','＋ 待办',attr('id',index));
      const source=event.url?.startsWith('https://')?'<a target="_blank" rel="noopener noreferrer" href="'+e(event.url)+'">'+e(event.source)+' ↗</a>':e(event.source);
      const moved=existing&&!existing.done&&existing.due!==event.date?'待办 '+existing.due:'';
      const note=source+' · '+e(join(event.status,event.timezone,moved));
      return {date:event.date,title:event.title,note,action,start:start(event.timezone)};
    });
    for(const a of agenda.items){
      if(a.done||a.kind==='todo'||linked.has(a.item_id))continue;
      events.push({date:a.due,title:a.title,start:today,note:e(join(kinds[a.kind],'个人日程','本机时间')),
        action:shortcut('move','改期',attr('id',a.item_id))});
    }
    const soon=[],later=[];
    for(const ev of events.sort((a,b)=>a.date.localeCompare(b.date))){
      if(ev.date<ev.start)continue;
      const group=Date.parse(ev.date)-Date.parse(ev.start)<7*86400000?soon:later;
      const date=ev.date.slice(ev.date.slice(0,4)===today.slice(0,4)?5:0).replaceAll('-','/');
      group.push('<div class="mq-row g-date"><time datetime="'+e(ev.date)+'" title="'+e(ev.date)+'">'+e(date)+'</time>'+
        '<div><h3>'+e(ev.title)+'</h3><p>'+ev.note+'</p></div>'+ev.action+'</div>');
    }
    return '<section class="m-panel m-calendar"><div class="m-head"><h2>事件日历</h2><div class="mq-tools"><small class="m-sub">未来七天 · 当地日期</small>'+shortcut('event','＋ 日程')+'</div></div>'+
      '<div class="mq-body">'+(soon.slice(0,3).join('')||empty('未来七天暂无已收录的事件。'))+
      fold('week','七天内其他事件',soon.slice(3))+fold('future','更远日期',later)+calendarSource(calendar)+'</div></section>';
  }

  document.addEventListener('click',ev=>{
    const button=ev.target.closest('.m-queue [aria-controls="mq-waits"],.m-calendar [data-mq-item]');
    if(!button)return;
    if(button.dataset.mqItem){
      const target=document.getElementById('mq-task-'+button.dataset.mqItem);
      if(!target)return;
      const fold=target.closest('details');
      if(fold)fold.open=true;
      target.scrollIntoView({block:'center'});
      target.querySelector('.g-check').focus({preventScroll:true});
    }else{
      const expanded=document.getElementById('mq-waits').classList.toggle('mq-open');
      button.setAttribute('aria-expanded',expanded);
      button.textContent=expanded?'收起等待项':'查看等待项';
    }
  });

  function render(){
    const now=Date.now(),today=dateLocal(now).slice(0,10);
    const tasks=new Map(board.items.map(t=>[t.task_id,t]));
    return queue(today,tasks)+calendar(today,now);
  }
  return {render};
})();
