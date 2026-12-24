'use strict';

// The seven sections of Daily Update consume one authenticated board. Only
// genuine documents and configured instruments may reach actions on this page.
window.morning = (() => {
  const active=()=>!!(board?.g2?.feed&&board.g3&&screen==='today'&&!independent&&!mobileDetail);
  const cn=(v,options)=>new Date(v).toLocaleString('zh-CN',{timeZone:'Asia/Shanghai',...options});
  const date=v=>cn(v,{month:'2-digit',day:'2-digit'});
  const time=v=>cn(v,{hour:'2-digit',minute:'2-digit',hourCycle:'h23'});
  const stamp=v=>v?date(v)+' '+time(v):'待核';
  const mono=n=>Number.isFinite(n)?n.toLocaleString('en-US',{minimumFractionDigits:2,maximumFractionDigits:2}):'—';
  const signed=n=>(n>0?'+':'')+mono(n);
  const pct=n=>Number.isFinite(n)?signed(n)+'%':'—';
  const tone=n=>n>0?'m-up':n<0?'m-down':'';
  const code=s=>s.split(':').pop();
  const attrSym=s=>attr('symbol',s);
  const button=(op,label,attrs='',cls='m-link')=>'<button type="button" class="'+cls+'" data-m="'+op+'" '+attrs+'>'+e(label)+'</button>';
  const jump=(op,label,s)=>'<button type="button" class="m-link" data-g1="'+op+'" '+attrSym(s)+'>'+e(label)+'</button>';
  const number=(n,unit='')=>'<b class="m-num '+tone(n)+'">'+signed(n)+e(unit)+'</b>';
  const priority=['review','due','gap'];
  const reviews=()=> (board.day.brief?.items||[]).filter(x=>priority.includes(x.status));
  const profile=s=>board.g2.brief?.rows.find(r=>r.instrument===s);
  const validClose=s=>marketStatus.validQuote(s,board.g1.quotes[s],board.as_of);
  const available=s=>validClose(s)&&board.g1.quotes[s]?.status==='ok'&&Number.isFinite(board.g1.quotes[s]?.change_pct);
  const rank=(r)=>r.held?0:1;
  const series=[['NYSE:SPY','SPY'],['NASDAQ:QQQ','QQQ'],['NASDAQ:SOXX','SOXX'],['OKX:BTC-USDT','BTC'],['OKX:ETH-USDT','ETH']];
  const kinds={sec:'公司披露',ir:'公司动态',report:'研报',social:'社媒线索',macro:'宏观',call:'电话会',inbox:'个人材料',news:'资讯'};
  let view='news',only=false,selected='',pinned=false,broader=false;
  function clear(){view='news';only=false;selected='';pinned=false;broader=false;}
  const panel=()=>view;
  function choose(symbol,fromMarket=false){
    only=true;selected=symbol;pinned=fromMarket;broader=false;
    if(window.memberDesk?.chartsEnabled && marketChart.resolve(symbol))view='chart';
  }
  function scope(filter){only=filter!=='all';pinned=false;broader=false;}
  function selection(symbol,items){
    if(!items.includes(symbol)&&!(pinned&&board.g1.quotes[symbol]))symbol=items[0]||'';
    selected=symbol;
    return symbol;
  }
  function header(symbol){
    const feed=board.g2.feed, now=board.as_of||Date.now();
    const read=feed.news.every(x=>x.read), unread=feed.news.filter(x=>!x.read).length;
    const label=feed.news_truncated?'本版资讯标为已阅':'全部资讯标为已阅';
    const text=feed.news.length?(read?'资讯已阅':label):'暂无新资讯';
    const last=feed.last_read_at?'上次资讯已阅 '+stamp(feed.last_read_at):board.checkpoint?'工作台已阅 '+stamp(board.checkpoint):'首次查看';
    return '<div class="heading bar m-heading"><div class="m-heading-info"><h1>今日投研</h1><span>'+e(cn(now,{month:'short',day:'numeric',weekday:'short'}))+'</span>'+
      '<span>'+(board.g4?.exercise?'全合成演练 · ':'')+'北京时间 '+e(time(now))+'　｜　'+e(last)+'</span></div><div class="actions">'+
      askButton('reload','刷新','refresh','m-refresh')+
      (symbol?jump('plansFor',code(symbol)+' · 组合计划',symbol):'')+
      button('read',text,(read?'disabled ':'')+'title="仅标记本版 '+unread+' 条未读资讯，保留社媒、待办和提醒"','m-read')+
      '</div></div>';
  }
  function welcome(){
    if(!window.memberDesk||!board.g2.lessons||!goalTwo.welcome()||board.watchlist.length||
       board.g1.book.positions.length||board.items.length||board.g4?.items?.length)return '';
    return '<section id="m-start" class="m-intro">'+
      '<div><b>没有持仓也能开始</b><p>用 70 日合成样例试改一条规则，或从一份美光财报开始研究。个人记录仅本人可见。</p></div>'+
      '<div class="m-intro-actions"><button class="btn primary" data-c="lesson">试跑 P2b</button>'+
      askButton('hub-entity','看 MU 研究样本','','m-link',attrSym('NASDAQ:MU'))+
      askButton('watch','添加自选','plus','m-link')+
      '<button data-g2="dismiss" class="m-dismiss" aria-label="关闭首次使用提示">×</button></div></section>';
  }
  function tape(){
    const q=board.g1.quotes;
    const summary=(s,title)=>title+(q[s].change_pct>0?'收涨':q[s].change_pct<0?'收跌':'持平');
    const markets=series.filter(([s])=>available(s));
    let line=board.g1.updating?'正在核对市场收盘数据':'市场行情待补查';
    const broad='NASDAQ:QQQ',industry='NASDAQ:SOXX';
    if(available(broad)&&available(industry)&&q[broad].as_of===q[industry].as_of){
      const v=q[industry].change_pct-q[broad].change_pct;
      line=summary(broad,'QQQ')+'，半导体 ETF '+(Math.abs(v)<.005?'同步':v>0?'相对走强':'相对走弱');
    }else if(markets.length)line=summary(...markets[0]);
    const marks=series.map(([s,t])=>{
      const r=q[s];
      if(!r)return '';
      const ready=available(s), val=ready?pct(r.change_pct):r.status==='stale'?'滞后':r.status==='error'?'缺口':'待核';
      return '<button class="g-market" type="button" data-g1="pick" '+attrSym(s)+' title="'+e(s+' · 截至 '+(validClose(s)?stamp(r.as_of)+' 北京时间':'待核'))+'">'+
        '<span>'+t+'</span><b class="m-num '+(ready?tone(r.change_pct):'')+'">'+val+'</b></button>';
    }).join('');
    const valid=Object.keys(q).filter(s=>q[s]?.status==='ok'&&validClose(s)).length;
    if(window.memberDesk&&board.g1.offline&&!valid){
      line=Object.keys(q).some(validClose)?'仅有上次收盘缓存':'离线行情未接入';
    }
    return welcome()+'<section class="g-tape" aria-label="市场看板"><div><p>'+e(line)+'</p><div class="g-bar">'+
      '<button type="button" data-g1="status">'+(board.g1.offline?'离线缓存 · ':'')+'美股 ETF 收盘　·　加密 UTC 日线　·　'+valid+'/'+Object.keys(q).length+' ↗</button></div></div>'+
      '<div class="m-indices">'+marks+'</div></section>';
  }
  function notices(alerts){
    const items=board.g4?g4Book.changes():[],handled=new Set();
    for(const r of reviews().sort((a,b)=>rank(a)-rank(b)||priority.indexOf(a.status)-priority.indexOf(b.status))){
      handled.add(r.task_id);
      items.push([code(r.instrument)+' · '+(r.status==='gap'?'待补证　':r.status==='due'?'等待已到期　':'')+r.rule.reason,
        button('review',r.status==='gap'?'查看缺口 →':'复核这笔 →',attr('id',r.id))]);
    }
    for(const t of alerts){
      const p=board.g1.plan.plans.find(x=>x.plan_id===t.plan_id);
      if(!p)continue;
      handled.add(t.task_id);
      const text=t.still_met==null?'曾触发，当前待核':t.still_met?'已触发，条件仍满足':'曾触发，现已离开条件区间';
      items.push([code(p.instrument)+' · '+text,jump('reviewFor','去组合复核 →',p.instrument)]);
    }
    const signals=board.g2.strategy;
    const events=board.g2.strategy_alerts||[];
    for(const row of events.filter(r=>!r.handled)){
      const text={triggered:'已触发',held:'模拟持有中',exited:'模拟仓已退出',exit_due:'等待次开退出',changed:'已换规则或来源',revised:'当日信号已修订',pending:'后续价格待核',ended:'原观察已结束'}[row.state];
      items.push([code(row.instrument)+' · P2b '+row.triggered+' 触发 · '+text,
        '<button class="m-link" data-g2="trigger" '+attr('event',row.event_id)+'>核对这次触发 →</button>']);
    }
    if(signals&&signals.source!=='demo'){
      for(const row of signals.latest.signals.filter(r=>r.state==='triggered'&&
          !events.some(x=>x.instrument===r.instrument&&x.rule===signals.version&&x.source===signals.source&&x.signal_date===r.signal_date&&x.triggered===signals.latest.date)&&
          !r.responses?.some(t=>t.edition===signals.edition&&t.action==='confirm'))){
        items.push([code(row.instrument)+' · P2b '+signals.latest.date+' 触发 · '+signals.label,askButton('nav','查看信号 →','','m-link',attr('key','watch')+' '+attr('symbol',row.instrument))]);
      }
    }
    for(const id of [...board.day.priority,...board.day.gaps]){
      const t=board.items.find(x=>x.task_id===id);
      if(!t||handled.has(id)||board.day.brief?.items?.some(r=>r.task_id===id))continue;
      handled.add(id);
      items.push([code(t.instrument)+' · '+headline(t),askButton('record','核对课题 →','','m-link',attr('id',id))]);
    }
    const problem=board.g4?.problem||board.g2.jobs.brief?.failures||board.g2.brief?.sources.some(x=>x.status==='incomplete');
    const gaps=board.g1.plan.plans.filter(p=>['gap','stale','pending'].includes(p.state));
    const row=([text,cta])=>'<div class="m-note"><span>'+e(text)+'</span>'+cta+'</div>';
    if(!items.length){
      const quiet=gaps.length||problem||!board.g2.brief||board.g1.updating;
      const fresh=window.memberDesk&&!board.g1.plan.plans.length&&!board.g4?.items.length&&!board.day.brief?.plans?.length;
      const runtime=board.g2.runtime;
      const waiting=runtime&&[runtime.brief,runtime.strategy].some(x=>x?.status==='preparing');
      const failed=runtime&&[runtime.brief,runtime.strategy].some(x=>x?.status==='failed');
      const msg=failed?'更新失败，保留上次结果。请查看检查范围。':waiting?'个人日报或策略正在准备中，完成后自动更新。':quiet?(gaps.length?gaps.length+' 条计划的收盘检查尚未完成。':'部分来源仍待核对，请查看检查范围。'):
        fresh?'还没有跟踪计划。':runtime?.sources.public==='not_connected'?'公开公告未接入，当前仅检查本机资料。':'已检查的计划暂无新触发。可以继续查看动态和研究待办。';
      return '<div role="status" class="m-notice '+(quiet?'':'m-quiet')+'">'+row([msg,button('coverage','检查范围 →')])+'</div>';
    }
    return '<section class="m-notice" aria-label="重要提醒">'+row(items[0])+
      (items.length>1?'<details class="m-extra"><summary>另有 '+(items.length-1)+' 项待核查</summary>'+items.slice(1).map(row).join('')+'</details>':'')+'</section>';
  }
  function status(s,plans,gap){
    const review=reviews().find(x=>x.instrument===s);
    if(board.g4&&g4Book.alerts().some(p=>p.instrument===s))return '<em>批次待核</em>';
    if(review||plans.some(x=>x.state==='triggered'))return '<em>'+(review?.status==='gap'?'待补证':'需要复核')+'</em>';
    if(plans.some(x=>['gap','stale','pending'].includes(x.state)))return '待核行情';
    if(gap){
      const waiting=gap.period==='1w'?'等周收盘':gap.period==='1mo'?'等月收盘':'';
      const distance=mono(Math.abs(gap.distance_pct))+'%';
      return '<span title="'+e('距条件 '+distance+' · 目标 '+gap.threshold+' '+(gap.currency||'')+' · 按最近日收盘计算')+'">'+
        (waiting||'距条件 '+distance)+'</span>';
    }
    if(plans.length)return '等待条件';
    if(board.day.brief?.items.some(x=>x.instrument===s&&x.status==='waiting'))return '等待中';
    return '—';
  }
  const ticker=s=>s==='OKX:BTC-USDT'?'BTC':s==='OKX:ETH-USDT'?'ETH':code(s);
  function pnl(positions){
    const out=[];
    for(const c of board.g1.book.totals){
      const lots=positions.filter(p=>p.currency===c.currency);
      if(!lots.length)continue;
      const total=new Map();
      for(const p of lots){
        if(!Number.isFinite(p.daily_pnl))continue;
        total.set(p.instrument,(total.get(p.instrument)||0)+p.daily_pnl);
      }
      const loss=c.daily_pnl<0;
      const [s,v]=[...total].sort((a,b)=>(a[1]-b[1])*(loss?1:-1))[0]||[];
      out.push('<div class="m-pnl"><span>'+e(c.currency)+' 持仓日盈亏　'+number(c.daily_pnl)+'</span>'+
        (s&&Number.isFinite(c.daily_pnl)&&v!==0?'<small>'+(v<0?'主要拖累':'主要贡献')+' '+e(ticker(s))+'　'+signed(v)+'</small>' :Number.isFinite(c.daily_pnl)?'':'<small>等待完整收盘或对账</small>')+'</div>');
    }
    return out.join('')||'<div class="m-pnl">暂无持仓　'+askButton('nav','查看组合','','m-link',attr('key','log'))+'</div>';
  }
  function attribution(s){
    if(!s)return '<div class="m-cause">选择标的查看相对涨跌与相关材料。</div>';
    const r=profile(s),q=board.g1.quotes[s];
    const tied=!!r&&available(s)&&q.as_of===r.as_of&&q.change_pct===r.change;
    const delta=tied?(r.residual??r.vs_market):null;
    const compare=Number.isFinite(delta)?'相对 '+(r.residual!=null?'SOXX':'SPY')+(Math.abs(delta)<.005?' 持平。':(delta<0?' 落后 ':' 领先 ')+mono(Math.abs(delta))+' 个百分点。'):'';
    const line=tied?r.explain:available(s)?'行情已更新，等待同一时点的归因核对。':'暂无可核对的完整收盘行情。';
    return '<div class="m-cause"><div><b>'+e(code(s))+' · 涨跌归因</b><span>'+
      askButton('hub-entity','研究','','m-link',attrSym(s))+button('chart','看图 ↗')+'</span></div>'+
      '<p>'+e(compare+line)+'</p><div class="m-sub">'+(Number.isFinite(delta)?'相对表现已核对 · 具体原因待确认':'缺少同窗依据，暂不判断原因')+
      (r?' <button type="button" class="m-link" data-g2="open" '+attrSym(s)+'>看日报 →</button>':'')+'</div></div>';
  }
  function holdings(items,held,watches,filter,group,buttons,sort,add,positions){
    const row=key=>{
      const w=watches.get(key),quote=board.g1.quotes[key],open=held.includes(key);
      const symbol=attrSym(key),fresh=available(key);
      const plans=board.g1.plan.plans.filter(p=>p.instrument===key&&!['cancelled','expired','lot_closed'].includes(p.state));
      const gap=plans.filter(p=>Number.isFinite(p.distance_pct)).sort((a,b)=>Math.abs(a.distance_pct)-Math.abs(b.distance_pct))[0];
      const price=validClose(key)?(quote.currency==='USDT'?mono(quote.price)+'₮':(quote.currency==='USD'?'$':e(quote.currency)+' ')+mono(quote.price)):'—';
      const label=items.some(s=>s!==key&&code(s)===code(key))?key:(w?.label||positions.find(p=>p.instrument===key)?.label||key);
      const symbolName=items.some(s=>s!==key&&ticker(s)===ticker(key))?key:ticker(key);
      const change=fresh?pct(quote.change_pct):quote?.status==='stale'?'已滞后':quote?.status==='error'?'缺口':quote?'待核':'未覆盖';
      return '<div class="g-track"><button class="g-watch" type="button" data-g1="pick" '+symbol+' aria-pressed="'+(selected===key)+'" title="'+e(key+' · '+label+' · '+(open?'持仓':'自选'))+'">'+
        '<span><b>'+e(symbolName)+'</b> <small>'+e(label===symbolName?'':label)+'</small></span><span class="m-num">'+price+'</span>'+
        '<span class="m-num '+(fresh?tone(quote.change_pct):'')+'">'+change+'</span><span>'+status(key,plans,gap)+'</span></button>'+
        '<details class="m-row-tools" '+attr('row',key)+'><summary aria-label="'+e(key)+' 操作">•••</summary><div>'+
        '<small>'+e(key)+(w?' · '+e(w.group_name):'')+'</small>'+
        askButton('hub-entity','个股研究','','m-link',symbol)+jump('plansFor','组合计划',key)+
        (w?askButton('watch','编辑','','m-link',attrSym(w.instrument))+askButton('unwatch','移出','','m-link',attrSym(w.instrument)):askButton('watch','加入自选','','m-link',symbol))+'</div></details></div>';
    };
    return '<div class="m-head"><h2>组合与自选</h2><div class="m-switch">'+buttons+add+'</div></div>'+
      '<div class="m-port">'+pnl(positions)+(filter==='watch'?group:'')+
      '<div class="g-controls g-watch g-sub"><span>标的</span><span>日收盘</span>'+sort+'<span>计划状态</span></div>'+
      '<div class="g-tracks">'+(items.map(row).join('')||'<p class="m-sub m-empty">这个分组暂无标的。</p>')+'</div>'+instrumentStatus(selected,'today')+'</div>'+attribution(selected);
  }
  const matches=d=>[...new Set([...d.held,...d.watch])];
  const linked=r=>r.kind==='sec'&&reviews().find(v=>v.doc_id===r.origin_id&&v.edition===r.revision);
  function story(doc){
    const tags=matches(doc),target=only?selected:tags[0],review=linked(doc);
    const symbols=tags.length?tags:doc.instruments;
    const timeText=doc.published_at?stamp(doc.published_at):stamp(doc.received_at)+' 收到';
    const tid=doc.tasks[target],ambiguous=tags.length>1&&!only;
    const action=review?button('review','对照原判断',attr('id',review.id)):
      !tags.length||only&&!tags.includes(selected)?'':tid&&!ambiguous?askButton('record','继续研究','','m-link',attr('id',tid)):
      button('research',ambiguous?'选择标的 →':'＋ 待研究',attr('doc',doc.id)+' '+attr('channel',view));
    const meta=doc.kind==='social'?'社媒 · 未核实':doc.kind==='sec'?'公司披露':doc.source||kinds[doc.kind]||'资讯';
    const description=review?.rule?.reason||(doc.excerpt!==doc.title?doc.excerpt:'')||'打开原文核对来源及披露口径。';
    return '<article class="m-story" '+attr('entry',doc.id)+'><div class="m-meta">'+
      '<span class="m-tag">'+e(symbols.map(code).join(' · ')||'市场')+'</span><span class="m-kind" title="'+e(doc.source)+'">'+e(meta)+'</span><time title="'+e(doc.source+' · 北京时间')+'">'+e(timeText)+'</time>'+(doc.read?'<span>已阅</span>':'')+action+'</div>'+
      '<button type="button" class="m-primary" data-g2="doc" '+attr('doc',doc.id)+' '+attr('line',doc.paragraph)+'>'+
      '<strong>'+e(doc.title)+'</strong><span>'+e(description)+'</span></button>'+
      ((doc.duplicate_count||doc.replaces_id||doc.kind==='social')?'<div class="m-source">'+(doc.duplicate_count?'已合并 '+doc.duplicate_count+' 份同文　':'')+
      (doc.replaces_id?'修订版　':'')+(doc.kind==='social'?e(doc.source):'')+'</div>':'')+'</article>';
  }
  function stream(){
    const channel=view==='social'?'social':'news',feed=board.g2.feed,items=feed[channel];
    let subset=items.filter(d=>only?d.instruments.includes(selected):matches(d).length);
    const other=items.length-subset.length;
    const market=!only&&(!subset.length||broader)&&items.length;
    if(market)subset=[...items];
    subset.sort((a,b)=>Number(!!linked(b))-Number(!!linked(a))||
      Date.parse(b.published_at||b.received_at)-Date.parse(a.published_at||a.received_at));
    const name=only?code(selected):market?'全部动态':'组合与自选';
    const toggle=selected?button('scope',only?'看全部':'只看 '+code(selected)):'';
    const empty=only?'该标的暂无已归档的'+(channel==='news'?'资讯。':'社媒线索。'):
      channel==='social'?'尚未接入社媒实时采集。可以粘贴有权保存的帖子或访谈摘录，供自己复核。':'暂无已归档资讯。可先收下材料，或查看来源检查进度。';
    const start=subset.slice(0,3).map(story).join('');
    const more=subset.length>3?'<details class="m-more"><summary>再看 '+(subset.length-3)+' 条</summary>'+subset.slice(3).map(story).join('')+'</details>':'';
    const extra=channel==='social'?button('capture','＋ 收录摘录'):
      !only&&other>0&&other<items.length?button('broader',broader?'只看关注':'含市场资讯'):'';
    return '<div class="m-scope"><span>'+e(name)+' · '+subset.length+' 条'+(feed[channel+'_truncated']?' · 近期归档':'')+'</span>'+extra+toggle+'</div>'+
      (start?start+more:'<div class="m-stream-empty"><p>'+empty+'</p>'+
        (only?button('scope','查看全部动态'):channel==='social'?button('socialHelp','查看投递说明'):button('coverage','检查来源'))+'</div>');
  }
  function viewer(){
    const title=view==='chart'?(selected?code(selected):'看图'):only&&selected?code(selected)+' 动态':'关注动态';
    const tabs=[['news','资讯速览'],['social','社媒动态'],['chart','看图']].map(([k,l])=>
      '<button type="button" data-m-view="'+k+'" aria-pressed="'+(k===view)+'">'+l+'</button>').join('');
    return '<div class="m-head"><h2>'+e(title)+'</h2><div class="m-switch" role="group" aria-label="关注动态">'+tabs+
      '</div></div>'+(view==='chart'?'':('<div class="m-stream">'+stream()+'</div>'));
  }
  function footer(summary){
    return '<details class="m-secondary" id="m-coverage"><summary>检查范围与数据口径</summary>'+
      summary+'<p class="m-sub">持仓与计划为本机模拟。SPY、QQQ、SOXX 是 ETF 参考行情。BTC、ETH 按 UTC 完整日线比较，使用 USDT 计价。涨跌归因仅比较同一窗口，价格与资讯之间的因果仍需核实。计划距离以日收盘为基准，多条计划取最近一条。</p>'+
      '<p class="m-sub">资讯按公开时间排列，无公开时间时标注收到时间。标记资讯已阅只处理本版新闻，不会更改社媒、课题或提醒。</p><div class="m-foot-tools">'+
      askButton('checkpoint','更新工作台已阅时间','check','m-link')+askButton('hub-capture','收下材料','page','m-link')+
      button('socialHelp','社媒投递说明')+'</div></details>';
  }
  function add(doc,s,request_id){
    return req('/g2/feed/research',{request_id,edition:board.g2.feed.edition,document_id:doc.id,instrument:s}).then(async()=>{
      if(dlg.open)dlg.close();
      await refresh();notify('已加入研究课题 · '+code(s));
    });
  }
  async function action(b,render){
    const d=b.dataset,key=d.m;
    if(key==='review')return window.goalBriefReview(Number(d.id));
    if(key==='coverage')return window.goalTwo.openBrief('','sources');
    if(key==='read'){
      const feed=board.g2.feed;
      const ids=feed.news.filter(x=>!x.read).map(x=>x.id);
      if(!ids.length)return;
      await req('/g2/feed/read',{edition:feed.edition,request_id:uid(),document_ids:ids});
      await refresh();notify('已标记 '+ids.length+' 条资讯，待办和复核保留');return;
    }
    if(key==='capture'){
      const assets=[...new Set([...board.g1.book.positions.filter(p=>!p.is_cash),...board.watchlist].map(p=>workspace.norm(p.instrument)))];
      if(!assets.length)return notify('请先加入一个自选标的');
      return modal('收录社媒摘录','<p class="tip">仅本人可见。原帖地址只作出处记录，系统不会访问链接。请只保存有权留存的文字。</p>'+
        '<label>关联标的<select name="instrument">'+assets.map(s=>'<option value="'+e(s)+'"'+(s===selected?' selected':'')+'>'+e(s)+'</option>').join('')+'</select></label>'+
        field('来源 · 平台和作者','source','','text','required maxlength="100"')+
        field('原帖地址或来源编号','locator','','text','required maxlength="500"')+
        field('标题','title','','text','required maxlength="300"')+
        '<label>原文摘录<textarea required name="text" maxlength="20000" rows="5"></textarea></label>',
        '保存为线索',async f=>{
          const result=await req('/g2/feed/social',{...f,request_id:formKey});
          dlg.close();
          only=only&&selected===f.instrument;
          try{await req('/g2/check',{});}catch{notify('已保存，日报暂未完成更新。');return;}
          await refresh();notify(result.duplicate?'已收录过这份原文':'已收录到社媒动态');
        });
    }
    if(key==='socialHelp'){
      if(window.memberDesk)return modal('收录社媒材料','<p class="tip">手工收录本人获准留存的摘录。摘录仅供本人复核，不影响交易计划。</p>','',null);
      const path='news/demo-'+actor+'/';
      return modal('投递授权社媒材料','<p>在本机工作台目录下的 <code>'+e(path)+'</code> 保存 UTF-8 JSON 文件。默认工作台目录为 <code>temp/goal01/</code>。后台约每 30 秒读取一次，也可立即更新日报。</p>'+
        '<p>每个文件包含来源、原文位置、标题、正文和类型。社媒类型填写 <code>social</code>。仅投递本人获准留存的材料。</p><pre class="m-sample">'+
        e(JSON.stringify({kind:'social',source:'作者和平台',locator:'原帖地址或编号',title:'标题',text:'原文摘录',instruments:['NASDAQ:MU']},null,2))+'</pre>'+
        '<p>帖子仅作为线索，不会自动触发价格计划或改变个人判断。</p>','',null);
    }
    if(key==='research'){
      const doc=board.g2.feed[d.channel].find(item=>item.id===d.doc);
      if(!doc)throw Error('材料版本已变，请刷新后重试');
      const tags=matches(doc);
      if(only&&tags.includes(selected))return add(doc,selected,uid());
      if(tags.length===1)return add(doc,tags[0],uid());
      return modal('选择要研究的标的','<p>'+e(doc.title)+'</p><label>关联公司或工具<select name="instrument">'+tags.map(s=>'<option value="'+e(s)+'">'+e(s)+(doc.tasks[s]?' · 已加入':'')+'</option>').join('')+'</select></label>',
        '加入待研究',f=>add(doc,f.instrument,formKey));
    }
    if(key==='broader')broader=!broader;
    if(key==='scope'){only=!only;broader=false;}
    if(d.mView||key==='chart'){view=d.mView||'chart';broader=false;}
    render();
    if(key==='chart'&&innerWidth<=980)document.querySelector('.g-chart')?.scrollIntoView({block:'center'});
    if(d.mView)document.querySelector('[data-m-view="'+view+'"]')?.focus({preventScroll:true});
  }
  return {active,clear,choose,scope,panel,selection,header,tape,notices,holdings,viewer,footer,action};
})();
