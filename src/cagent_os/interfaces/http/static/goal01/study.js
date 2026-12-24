'use strict';

// Native company and sector pages share the desk's chart, dialogs and identity.
// No private conjecture is written into a public disclosure or trading plan.
window.g3Study = (() => {
  const profiles={
    'NASDAQ:MU':{
      name:'美光科技',english:'Micron Technology',business:'存储器与存储解决方案',
      question:'HBM 的增长，能否持续转化为利润？',
      check:'若存储器价格或库存周转恶化，要把 HBM 的贡献与其他业务的压力分开核对。',
      model:'向云端、移动、汽车和嵌入式客户销售 DRAM、NAND 等存储产品。拆开看出货量、单位售价和每比特成本。',
      moat:'高带宽存储器的客户认证、量产良率和交付能力可能构成优势。观察产品组合与成本改善能否跨周期持续。',
      risks:'传统存储供需变化和产能扩张可能压低价格。总营收增长不能单独证明 HBM 出货增加。',
      chain:['晶圆与封装','MU · 存储器','加速计算平台'],
      basis:'https://www.sec.gov/Archives/edgar/data/723125/000072312525000009/mu-20250227.htm'
    },
    'NASDAQ:NVDA':{
      name:'英伟达',english:'NVIDIA',business:'加速计算平台',
      question:'计算与网络业务增长，利润率能跟上吗？',
      check:'若新增交付依赖更高成本或渠道库存，重新核查需求质量、产品组合和毛利率。',
      model:'销售加速计算平台、网络与图形产品。区分终端部署、渠道发货和收入确认，再检查新品切换的影响。',
      moat:'CUDA、开发库和整机协同可能增加迁移成本。结合客户部署进度、使用成本和替代方案检验这一判断。',
      risks:'晶圆、封装和高带宽存储器来自外部伙伴。核对交付约束、客户集中度和产品切换成本。',
      chain:['晶圆与存储器','NVDA · 加速计算','设备商与系统集成商'],
      basis:'https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm'
    }
  };
  const divergence={'':'尚未记录',fact:'披露事实',interpretation:'因果解释',valuation:'估值假设',execution:'执行约束'};
  const tabLabel={later:'稍后读',read:'已读',all:'全部材料'};
  const data=()=>board.g3;
  const mem=()=>data().memory;
  const reports=s=>Object.hasOwn(data().reports,s)?data().reports[s]:[];
  const keyFor=(r,adj=false)=>r?r.version+(adj?'-adjusted':''):'unfiled';
  const entry=(s,key)=>mem().items.find(v=>v.instrument===s&&v.report_id===key);
  const money=n=>Number.isFinite(n)?n.toLocaleString('en-US',{maximumFractionDigits:2}):'—';
  const percent=(x,d=1)=>Number.isFinite(x)?x.toFixed(d)+'%':'—';
  const signed=x=>(x>0?'+':'')+percent(x);
  const time=value=>new Date(value).toISOString().slice(0,16).replace('T',' ')+' UTC';
  const ownMaterials=s=>board.portfolio.inbox.filter(x=>x.instruments.includes(s)||
    board.items.some(t=>workspace.norm(t.instrument)===s&&x.task_ids.includes(t.task_id)));
  const docs=()=>board.day.brief?.documents.filter(d=>d.source==='SEC EDGAR')||[];
  const tasks=s=>board.items.filter(t=>workspace.norm(t.instrument)===s&&t.status!=='cancelled');
  const watch=s=>board.watchlist.find(w=>workspace.norm(w.instrument)===s);
  const lastSaved=()=>mem().items[0];
  const btn=(kind,label,attributes='',cls='link')=>'<button type="button" class="'+cls+'" data-study="'+kind+'" '+attributes+'>'+e(label)+'</button>';
  const noteText=text=>'<p class="r-muted">'+e(text)+'</p>';
  const link=(url,label)=>'<a href="'+e(url)+'" rel="noopener noreferrer" target="_blank">'+e(label)+' ↗</a>';
  const sources=rows=>rows.map(r=>link(r.url,r.label)).join('');
  const companyLink=(s,doc,label='个股研究')=>askButton('hub-entity',label,'next','link',attr('symbol',s)+(doc?attr('document',doc):''));
  const companyAt=(s,key,label)=>askButton('hub-entity',label,'next','link',attr('symbol',s)+' '+attr('report',key));
  const taskLink=t=>askButton('record',t.target?.question||t.instrument,'next','link',attr('id',t.task_id));
  const opt=(v,text,current)=>'<option value="'+e(v)+'"'+(v===current?' selected':'')+'>'+e(text)+'</option>';
  const input=(title,key,v,required=true,max=2000)=>'<label>'+e(title)+'<textarea rows="2" name="'+key+'" maxlength="'+max+'" '+(required?'required':'')+'>'+e(v||'')+'</textarea></label>';
  const headline=(title,tools='')=>'<div class="r-row"><h3>'+e(title)+'</h3><div class="r-actions">'+tools+'</div></div>';
  const block=(id,label,title,html,tools='')=>'<section id="r-'+id+'" class="r-block"><div class="r-label">'+e(label)+'</div>'+headline(title,tools)+html+'</section>';
  let current='',targetInfo={},focus='',group=false,readingTab='all';
  const drafts=new Map(),chosen=new Map();
  let selected=null;
  function clear(){
    drafts.clear();chosen.clear();targetInfo={};focus='';current='';selected=null;
    group=false;readingTab='all';g3Industry.clear();
  }
  function portfolio(s){
    const rows=board.g1.plan.plans.filter(p=>p.instrument===s);
    const n=rows.filter(p=>!['cancelled','lot_closed','expired'].includes(p.state)).length;
    if(!rows.length&&!Object.hasOwn(board.g1.quotes,s))return '';
    return '<button type="button" class="link" data-g1="plansFor" '+attr('symbol',s)+'>'+
      (n?'组合 · '+n+' 条跟踪计划':rows.length?'组合 · 计划历史':'去组合设计划')+icon('next')+'</button>';
  }
  function topicLinks(t){
    return (board.g4?g4Book.taskPanel(t):'')+'<div class="r-row r-topic-links">'+companyLink(t.instrument,null,'回到标的研究')+portfolio(workspace.norm(t.instrument))+'</div>';
  }
  function goCompany(symbol,extra={}){
    if(dlg.open)dlg.close();
    return workspace.action('hub-entity',{symbol,...extra});
  }
  function graph(root){
    const slot=document.createElement('div');root.append(slot);
    const symbol=focus;focus='';
    g3Industry.paint(slot,{
      symbol,
      openCompany:s=>run(()=>goCompany(s)),
      openEvent:id=>run(()=>showEvent(id)),
      createTopic:(s,q)=>run(()=>manualForm(s,q))
    });
  }
  function showEvent(id){
    const ev=g3Industry.events.find(x=>x.id===id);
    if(!ev)throw Error('这份历史材料暂不可用');
    const paths=['NVDA','MU'].map((c,i)=>{
      if(!ev.related.includes(c))return '';
      const s='NASDAQ:'+c;
      const report=reports(s).find(r=>r.version===ev.id||r.end===ev.end);
      return '<div class="r-event-path">'+(report?companyAt(s,report.version,c+' · '+report.quarter):companyLink(s,null,c+' 个股研究'))+
        '<p>'+e(ev.impact?.[i]||ev.fact)+'</p></div>';
    }).join('');
    modal(ev.title,'<p class="tip">'+e(ev.date)+' · '+e(ev.id)+'</p><p>'+e(ev.fact)+'</p>'+
      '<div class="r-actions">'+sources(ev.sources)+'</div><h3>相关公司与待查问题</h3>'+paths+
      noteText('历史披露只支持当时列明的关系。采购份额、订单、交付和收入确认均需单独核验。'),'',null);
  }
  function titleFor(s,key){
    const r=reports(s).find(x=>key===x.version||key===keyFor(x,true));
    return r?r.quarter+' · '+(key.endsWith('-adjusted')?'Non-GAAP':'GAAP')+' · v'+r.revision:'独立研究';
  }
  function dueItems(){return mem().items.filter(x=>x.due<=dateLocal(Date.now()).slice(0,10));}
  function dueRows(asList=false){
    const rows=dueItems().map(x=>'<div class="g-item"><div class="g-line"><b>'+e(x.instrument)+' · 判断到期</b>'+
      companyAt(x.instrument,x.report_id,'复核原判断')+'</div><p>'+e(x.next_step)+'</p><small>'+
      e(titleFor(x.instrument,x.report_id))+' · '+e(x.due)+'</small></div>');
    return asList?rows:rows.join('');
  }
  function choices(initial){
    const result=new Map();
    const add=(s,label)=>{
      if(s&&!s.startsWith('CASH:')&&!result.has(s))result.set(s,label||s);
    };
    for(const [s,c] of Object.entries(profiles))add(s,c.name);
    for(const item of initial)add(item.symbol,item.label);
    for(const item of board.items)add(workspace.norm(item.instrument));
    for(const item of docs())add(item.symbol);
    for(const symbol of Object.keys(board.g1.quotes))add(symbol,goalDesk.name(symbol));
    for(const item of board.g1.plan.plans)add(item.instrument);
    for(const item of mem().items)add(item.instrument);
    return result;
  }
  function directoryReference(symbol) {
    const key = workspace.norm(symbol);
    if (marketProducts.has(key)) return marketProducts.get(key);
    const row = WATCH_CATALOG.find(([full]) => full === key);
    if (!row) return issuerNames.has(key) ? {label:issuerNames.get(key),directoryOnly:true} : null;
    const [, , label, , , directoryOnly] = row;
    return {label, directoryOnly};
  }

  function directoryPreviewLabel(symbol) {
    return directoryReference(symbol)?.label || '';
  }

  function bindSearch(list) {
    const search = $('#r-search'), select = $('#r-instrument');
    const extra = [...list].map(([s, v]) => ({
      symbol: s,
      label: v,
      aliases: [profiles[s]?.english, goalDesk.name(s)].filter(Boolean)
    }));
    const catalog = watchCatalog(extra);
    const textFor = it => {
      if (it.unknown) return it.symbol + ' · 打开新标的';
      const base = it.label && it.label !== it.symbol ? it.symbol + ' · ' + it.label : it.symbol;
      if (it.base) return base+' · '+it.meta;
      return it.directoryOnly ? base + ' · 仅目录 · 未接入行情' : base;
    };
    function filter() {
      const key = search.value.trim();
      const matches = key ? watchMatches(catalog, key).slice(0,40)
        : catalog.filter(it=>list.has(it.symbol)||it.symbol===current||WATCH_CATALOG.some(row=>row[0]===it.symbol));
      const norm = workspace.norm(key);
      if (!matches.length && key) matches.push(...venueChoices(key).map(it=>({...it,unknown:true})));
      if (WATCH_CODE_RE.test(key) &&
          !catalog.some(it => it.symbol.toUpperCase() === norm.toUpperCase() || it.tv === norm)) {
        matches.unshift({ symbol: norm, unknown: true });
      }
      const hint = matches.length === 1
        ? matches[0].symbol + (matches[0].directoryOnly ? ' · 仅目录 · 未接入行情' : ' · 回车打开')
        : matches.length ? matches.length + ' 个结果 · 请选择' : '未找到，请输入市场:代码';
      select.innerHTML = (key ? opt('', hint, '') : '') +
        matches.map(it => opt(it.symbol, textFor(it), key ? '' : current)).join('');
      select.disabled = !matches.length;
      return matches;
    }
    // Show ambiguous candidates in place. Keep the native picker for keyboard
    // and screen reader users, backed by the same ordered result set.
    const popup=document.createElement('div');
    popup.className='watch-combo r-options';
    popup.hidden=true;
    search.parentElement.append(popup);
    search.oninput = () => {
      const matches=filter();
      popup.hidden=!search.value.trim()||matches.length<2;
      popup.innerHTML=popup.hidden?'':matches.map(it=>
        '<button type="button" class="watch-option" data-choice="'+e(it.symbol)+'">'+watchOption(it)+'</button>').join('');
      popup.scrollTop=0;
    };
    popup.onclick=event=>{
      const b=event.target.closest('[data-choice]');
      if (!b)return;
      select.value=b.dataset.choice;
      select.onchange();
    };
    search.parentElement.onfocusout=()=>setTimeout(()=>{
      if(!search.parentElement?.contains(document.activeElement))popup.hidden=true;
    },0);
    search.onsearch=()=>{if(!search.value)popup.hidden=true;};
    search.onkeydown = ev => {
      if (ev.key === 'Escape') popup.hidden=true;
      if (ev.key !== 'Enter' || ev.isComposing) return;
      ev.preventDefault();
      const matches = filter();
      const match = matches.length === 1 && !matches[0].manual && matches[0];
      if (match) run(() => goCompany(match.symbol, match.label ? { label: match.label } : undefined));
      else if (matches.length) select.focus();
      else notify('请输入带市场的代码，如 NASDAQ:AAPL。');
    };
    select.onchange = () => {
      if (!select.value) return;
      const it = catalog.find(x => x.symbol === select.value);
      run(() => goCompany(select.value, it?.label ? { label: it.label } : undefined));
    };
    filter();
  }
  function selectedReport(s){
    const all=reports(s),doc=Number(targetInfo.document);
    const match=doc&&all.find(r=>r.doc_id===doc);
    const key=match?.version||targetInfo.report||chosen.get(s)||mem().items.find(x=>x.instrument===s)?.report_id;
    const report=all.find(x=>x.version===key||keyFor(x,true)===key)||all[0]||null;
    const adjusted=!!(report?.non_gaap&&key===keyFor(report,true));
    const id=keyFor(report,adjusted);
    chosen.set(s,id);
    return {s,report,adjusted,id};
  }
  function pageTitle(list){
    const {s,report,adjusted}=selected;
    const c=profiles[s],all=reports(s);
    const saved=watch(s);
    const favorite=saved?askButton('unwatch','移出自选','watch','link r-saved',attr('symbol',saved.instrument)):
      askButton('watch','加入自选','watch','link',attr('symbol',s)+' '+attr('label',list.get(s).slice(0,64)));
    const menu=report?'<select id="r-period" aria-label="财季与底稿版本">'+all.map(r=>opt(r.version,r.quarter+' · v'+r.revision,report.version)).join('')+'</select>'+
      '<div class="r-chips" role="group" aria-label="财务口径">'+['GAAP','Non-GAAP'].map((label,i)=>btn('basis',label,attr('basis',i?'adjusted':'reported')+' aria-pressed="'+(!!i===adjusted)+'"'+(i&&!report.non_gaap?' disabled':''),'r-chip')).join('')+'</div>':'';
    const tools='<div class="r-picker"><input type="search" id="r-search" maxlength="96" autocomplete="off" '+
      'aria-label="搜索代码或名称" placeholder="搜索代码或名称" aria-controls="r-instrument" enterkeyhint="search">'+
      '<select id="r-instrument" aria-label="选择研究标的"></select></div>';
    const kind = directoryReference(s)?.directoryOnly ? '仅目录 · 未接入行情' : '研究标的';
    const intro='<div class="r-row r-title"><div><div class="r-label">'+e(c?.business||kind)+'</div>'+
      '<div class="r-actions"><h2>'+e(list.get(s))+(list.get(s)===s?'':' <span>'+e(s)+'</span>')+'</h2>'+favorite+'</div></div>'+tools+'</div>';
    const dates=report?'<span>'+e(c?.english)+' · 截至 '+e(report.end)+' · '+(report===all[0]?'已收录的最近财季':'历史财季')+'</span>':'<span>尚未收录完整财报，保留可查的原件和个人研究。</span>';
    const sections=report?{overview:'研究概览',financial:'财务与桑基图',position:'产业链与护城河',model:'预测与估值',evidence:'事件与证据',memory:'我的判断'}:{overview:'研究概览',evidence:'事件与证据',memory:'我的判断'};
    return '<div class="r-mast">'+intro+'<div class="r-row r-byline">'+dates+'<div class="r-actions">'+menu+'</div></div>'+
      '<div class="r-row r-sections"><div class="r-actions">'+Object.entries(sections).map(([key,label])=>btn('jump',label,attr('place',key),'r-scroll')).join('')+'</div>'+
      (c?btn('graph','在图谱中定位 ↗'):'')+'</div></div>';
  }
  function metric(label,value,desc){
    return '<div class="r-fact"><span>'+e(label)+'</span><b>'+e(value)+'</b><small>'+e(desc)+'</small></div>';
  }
  function overview(){
    const {s,report:r,adjusted,id}=selected, c=profiles[s];
    const view=entry(s,id);
    if(!r){
      const t=tasks(s)[0],last=t&&board.day.contexts[t.task_id];
      return '<div class="r-label">研究概览</div><h2>'+e(t?.target?.question||'什么变化会影响这条判断？')+'</h2>'+
        '<p>'+e(view?.hypothesis||last?.judgment||'可以从现有原件或一个独立问题开始。')+'</p>'+
        noteText('此标的暂缺核验过的季度数据，未生成财务图或估值。')+
        '<div class="r-actions">'+(selected.preview?btn('topic','新建课题'):btn('judge','记录判断'))+portfolio(s)+'</div>';
    }
    const v=adjusted?r.non_gaap:r;
    const previous=reports(s).find(x=>{
      const delta=(Date.parse(r.end)-Date.parse(x.end))/86400000;
      return delta>=70&&delta<=105;
    });
    const growth=previous?(r.sales/previous.sales-1)*100:null;
    const margin=v.gross_margin_pct??100*v.gross/r.sales;
    const heading=({'nvda-fy25-q4-v1':'数据中心增长，利润率为什么回落？','mu-fy25-q2-v1':'HBM 增长，能抵消其他业务压力吗？'})[r.version]||c.question;
    const desc=adjusted?'查看管理层调整后的利润和每股收益。对照同季法定报表，检查调整项会怎样影响盈利判断。':r.highlights.slice(0,2).join('');
    return '<div class="r-label">'+e(titleFor(s,id))+'　·　百万美元</div><h2>'+e(heading)+'</h2><p>'+e(desc)+'</p>'+
      '<div class="r-facts">'+metric('营业收入',money(r.sales),previous?'环比 '+signed(growth):'未收录相邻上一季')+
      metric('毛利率',percent(margin),adjusted?'公司调整口径':'按毛利与营业收入计算')+
      metric('净利润',money(v.net),'稀释每股收益 '+v.eps.toFixed(2)+' 美元')+'</div>'+
      '<div class="r-counter">'+(view?'<b>我的判断 · v'+view.version+'</b><p>'+e(view.hypothesis)+'</p>':'')+
      '<b>'+(view?'我的反证条件':'什么会动摇原判断')+'</b>'+e(view?.disproof||c.check)+'</div>'+
      '<div class="r-actions">'+btn('judge',view?'修订判断':'记录判断')+portfolio(s)+'</div>';
  }
  function financial(){
    const {s,report:r,adjusted,id}=selected;
    if(!r)return '';
    const row=(key,label,percentField=false)=>{
      const gaap=percentField?100*r.gross/r.sales:r[key];
      const format=x=>percentField?percent(x):money(x);
      return '<tr><td>'+label+'</td><td>'+format(gaap)+'</td><td>'+format(r.non_gaap[key])+'</td></tr>';
    };
    const title=e(titleFor(s,id))+'　·　百万美元';
    const count=r.checks.length.toLocaleString('zh-CN-u-nu-hanidec');
    const checks='<details class="r-checks"><summary>核对'+count+'组金额 · '+e(r.quarter)+'</summary><table><tbody>'+
      r.checks.map(([k,v])=>'<tr><td>'+e(k)+'</td><td>'+e(v)+'</td></tr>').join('')+'</tbody></table></details>';
    const normal='<figure class="r-sankey">'+g3Income.render(r)+'<figcaption>'+e(r.notes)+' 比例均以营业收入为分母，虚线标记小额路径。</figcaption></figure>'+checks;
    const revised=adjusted?'<p>'+e(r.non_gaap.notes)+'</p><table><thead><tr><th>科目</th><th>GAAP</th><th>Non-GAAP</th></tr></thead><tbody>'+
      row('gross','毛利')+row('gross_margin_pct','毛利率',true)+row('opex','营业费用净额')+row('op','营业利润')+row('net','净利润')+row('eps','稀释 EPS · 美元')+
      '</tbody></table>'+noteText('调整口径使用当期公告对照表。分部及全表未按这一口径逐层拆分，桑基图仅在 GAAP 下展示。'):'';
    const proof=r.doc_id?btn('proof','核对本地原件',attr('id',r.doc_id)):'';
    return block('financial',title,adjusted?'哪些调整改变了利润？':'收入如何变成净利润',
      (adjusted?revised:normal)+noteText('公告日 '+r.published+' · 底稿 '+r.version+(r.doc_id?' · 已核对本地公告 v'+r.edition:' · 依据归档原件'))+
      (data().coverage[s]?'<p class="r-warning">'+e(data().coverage[s])+'</p>':''),sources(r.sources)+proof);
  }
  function business(){
    const {s,report}=selected,c=profiles[s];
    if(!report)return '';
    return block('position','业务与竞争格局 · 历史披露及待验证假设','靠什么赚钱，谁可能替代它？',
      '<p>'+e(c.model)+'</p><div class="r-chain">'+c.chain.map(x=>'<span>'+e(x)+'</span>').join(' → ')+'</div>'+
      '<div class="r-grid"><div><h4>潜在护城河</h4><p>'+e(c.moat)+'</p></div><div><h4>最强反证</h4><p>'+e(c.risks)+'</p></div></div>',
      link(c.basis,'FY2025 业务原件')+btn('graph','查看产业关系 ↗'));
  }
  function draftKey(){return JSON.stringify([selected.s,selected.id]);}
  function model(){
    const {s,report,id}=selected;
    if(!report)return '';
    const saved=entry(s,id);
    const draft=drafts.get(draftKey())||{eps:saved?.eps||'',pe:saved?.pe||'',forecast:saved?.forecast};
    const driver=(name,label)=>field(label,'r-'+name,draft.forecast?.[name]||'','number',
      'id="r-'+name+'" min="0" step="any" placeholder="自行填写"');
    const method='<details id="r-build" '+(draft.forecast?'open':'')+'><summary>从收入、净利率与股数推算 EPS</summary>'+
      '<div class="r-drivers">'+driver('revenue','年度营收 · 百万美元')+driver('margin','净利率 · %')+driver('shares','稀释股数 · 百万股')+'</div>'+
      noteText('同一财年、同一口径。EPS = 营收 × 净利率 ÷ 稀释股数。支持正盈利试算。')+
      '<button type="button" class="link" data-study="clear-estimate">清空推算，改填 EPS</button></details>';
    return block('model',e(titleFor(s,id))+' · 下一财年情景试算','估值依赖哪两个假设？',
      '<div class="r-model">'+method+'<div class="r-calc">'+
      field('预测每股收益 · 美元','r-eps',draft.eps,'number','id="r-eps" min="0" step="any" placeholder="自行填写"')+
      field('假设市盈率 · 倍','r-pe',draft.pe,'number','id="r-pe" min="0" step="any" placeholder="自行填写"')+'</div>'+
      '<div class="r-row"><output id="r-valuation" aria-live="polite"></output>'+btn('judge','随判断保存','','btn')+'</div></div>'+
      noteText('仅以个人预测 EPS 和估值倍数试算。上方为季度实绩，不自动年化。每个财季、口径和版本分别保存。'));
  }
  function trial(){
    const out=$('#r-valuation');
    if(!out)return {eps:null,pe:null};
    const fields=Object.fromEntries(['revenue','margin','shares'].map(k=>[k,$('#r-'+k).value]));
    const enabled=Object.values(fields).some(Boolean);
    const input=$('#r-eps');
    input.readOnly=enabled;
    if(enabled){
      const nums=Object.values(fields);
      if(!nums.every(v=>/^(0|[1-9][0-9]{0,11})(\.[0-9]{1,6})?$/.test(v)&&Number(v)>0)||Number(fields.margin)>100){
        input.value='';
        out.textContent='请补齐正数营收、净利率与股数，净利率至多为 100%。';
        return null;
      }
      // Fixed-point integer arithmetic gives the API's exact half-up rounding.
      const micros=v=>{const [i,d='']=v.split('.');return BigInt(i+d.padEnd(6,'0'));};
      const numerator=micros(fields.revenue)*micros(fields.margin);
      const divisor=micros(fields.shares)*100n;
      const n=(numerator+divisor/2n)/divisor;
      const t=String(n).padStart(7,'0');
      input.value=t.slice(0,-6)+'.'+t.slice(-6);
    }
    const eps=input.value,pe=$('#r-pe').value;
    const valid=[eps,pe].every(v=>/^(0|[1-9][0-9]{0,5})(\.[0-9]{1,6})?$/.test(v)&&Number(v)>0);
    out.textContent=valid?'假设每股价值　$'+money(Number(eps)*Number(pe)):eps||pe?'请同时填写正数 EPS 和市盈率，最多 6 位整数与 6 位小数。':'等待两项假设';
    if(!eps&&!pe)return {eps:null,pe:null};
    return valid?{eps,pe,forecast:enabled?fields:null}:null;
  }
  function markTools(kind,id){
    const meta=data().reading.items.find(a=>a.kind===kind&&a.source_id===id);
    const mark=(label,action)=>btn('mark',label,attr('kind',kind)+' '+attr('id',id)+' '+attr('action',action));
    if(meta?.action==='later')return mark('标为已读','read')+mark('移出稍后读','remove');
    return (meta?.action==='read'?'<small>已读</small>':'')+mark('加入稍后读','later');
  }
  function filing(doc,fromList=false){
    const s=doc.symbol;
    const edition=reports(s).find(x=>x.doc_id===doc.id);
    const exact=edition?.version===selected?.report?.version&&s===selected?.s;
    const caption=edition?edition.quarter+(exact?' · 本期原件':''):'单独核对 · 未并入季度图';
    return '<div class="r-row r-paper" data-source-doc="'+doc.id+'"><div><b>'+e(doc.title)+'</b>'+
      '<small>'+e(s)+' · SEC 受理 '+time(doc.published_at)+' · 公告 v'+doc.edition+' · '+e(caption)+'</small></div>'+
      '<div class="r-actions"><button type="button" class="link" data-g3-proof="'+doc.id+'">核对原文</button>'+
      (fromList?companyLink(s,doc.id):edition&&!exact?companyAt(s,edition.version,'查看该季'):'')+
      markTools('sec',doc.id)+'</div></div>';
  }
  function material(row){
    return '<div class="r-row r-paper"><div><b>'+e(row.title)+'</b><small>'+e(row.locator)+' · v'+row.revision+
      (row.is_latest?'':' · 已更正，保留原版本')+' · '+time(row.at)+'</small></div><div class="r-actions">'+
      askButton('hub-source','查看材料','','link',attr('id',row.id))+markTools('inbox',row.id)+'</div></div>';
  }
  function reading(root){
    const states=data().reading.items;
    const keep=(kind,id)=>readingTab==='all'||states.some(r=>r.kind===kind&&r.source_id===id&&r.action===readingTab);
    const raw=board.portfolio.inbox.filter(r=>keep('inbox',r.id));
    const filings=docs().filter(r=>keep('sec',r.id));
    const controls=Object.entries(tabLabel).map(([k,label])=>btn('library',label,attr('key',k)+' aria-pressed="'+(readingTab===k)+'"','r-chip')).join('');
    root.insertAdjacentHTML('beforeend','<div class="r-library"><div class="r-row"><div class="r-chips">'+controls+'</div>'+
      '<small>阅读状态由本人维护，原件更正后单独标记。</small></div>'+
      block('materials','个人收件箱 · '+raw.length+(window.memberDesk?' · 仅本人可见':''),'研究材料',raw.map(material).join('')||noteText('本组暂无材料。可先收下原文，再关联课题。'),askButton('hub-capture','收下材料','plus','link'))+
      block('filings','共享披露 · '+filings.length,'SEC 公告',filings.map(x=>filing(x,true)).join('')||noteText('本组暂无原件。'))+'</div>');
  }
  function evidence(){
    const {s}=selected;
    const local=docs().filter(x=>x.symbol===s);
    const feed=board.day.brief?.feeds.find(x=>x.symbol===s);
    const events=g3Industry.events.filter(item=>item.related.includes(code(s))&&profiles[s]);
    const linked=ownMaterials(s).filter(x=>x.is_latest);
    const shared=events.map(item=>'<button type="button" class="r-event" data-study="event" '+attr('id',item.id)+'>'+
      '<small>'+e(item.date)+' · '+e(item.issuer)+'</small><strong>'+e(item.title)+'</strong><span>查看关系与原件 ↗</span></button>').join('');
    const filingInfo=feed?noteText('上次成功检查 '+(feed.last_ok?time(feed.last_ok):'尚无')+' · '+feed.reason):'';
    const own=tasks(s).map(t=>'<div class="r-paper">'+taskLink(t)+noteText(board.day.contexts[t.task_id]?.judgment||'未记录判断')+'</div>').join('');
    return block('evidence','证据按发行人和披露版本归档','事件与证据',
       (board.g2?window.goalTwo.links(s):"")+
       (local.map(x=>filing(x)).join('')||noteText('本机还没有该标的的 SEC 原件。'))+filingInfo+
       (shared?'<h4>行业关联事件 · 历史披露</h4><div class="r-grid r-events">'+shared+'</div>':'')+
       '<div class="r-grid"><div>'+headline('我的研究课题',btn('topic','新建课题'))+(own||noteText('暂无关联问题。'))+'</div>'+
       '<div>'+headline('关联材料',askButton('hub-capture','收下材料','plus','link',attr('symbol',s)))+
       (linked.map(material).join('')||noteText('还没有关联材料。'))+'</div></div>',
       askButton('hub-inbox','稍后读','next','link'));
  }
  function pairedView(view){
    if(window.memberDesk)return '';
    const other=mem().shared.find(x=>x.instrument===view.instrument&&x.report_id===view.report_id);
    const action=view.shared?btn('revoke','撤回我的摘要'):btn('share','提交对照摘要');
    const summary=(label,v)=>'<div><h4>'+label+'</h4><p>'+e(v.view)+'</p>'+
      noteText('v'+v.view_version+' · '+time(v.at)+(v.eps?' · EPS '+v.eps+' × PE '+v.pe:''))+'</div>';
    return '<div class="r-pair">'+headline('双人对照',action)+
      (view.shared?'<div class="r-grid">'+summary('我提交的摘要',view.shared)+
        (other?summary('另一位研究者',other):noteText('等待对方提交同一标的、财季和口径的摘要。'))+'</div>':
        noteText('双方均主动提交后才能互看本版摘要。个人笔记、计划和仓位保持私有。'))+
      (other?btn('judge','记录分歧与下一步'):'')+'</div>';
  }
  function savedDetails(v){
    const links=(v.doc_id?btn('proof','原件 v'+v.edition,attr('id',v.doc_id)):'')+
      (v.task_id&&taskBy(v.task_id)?taskLink(taskBy(v.task_id)):'');
    return '<div class="r-paper"><div class="r-row"><b>版本 '+v.version+' · '+time(v.at)+'</b><span>复核日 '+e(v.due)+'</span></div>'+
      '<dl class="r-memory"><dt>判断</dt><dd>'+e(v.hypothesis)+'</dd><dt>反证</dt><dd>'+e(v.disproof)+'</dd>'+
      '<dt>下次查</dt><dd>'+e(v.next_step)+'</dd>'+
      (v.forecast?'<dt>预测</dt><dd>营收 '+e(v.forecast.revenue)+' 百万美元 × 净利率 '+e(v.forecast.margin)+'% ÷ 稀释股数 '+e(v.forecast.shares)+' 百万股</dd>':'')+
      (v.eps?'<dt>试算</dt><dd>EPS '+e(v.eps)+' 美元 × '+e(v.pe)+' 倍 = $'+money(+v.eps*+v.pe)+'</dd>':'')+
      (v.divergence||v.divergence_note?'<dt>分歧</dt><dd>'+e(divergence[v.divergence])+'　'+e(v.divergence_note)+'</dd>':'')+'</dl>'+
      v.quotes.map(ref=>'<blockquote>'+e(ref.quote)+(ref.inbox_id?askButton('hub-source','当时的材料版本','','link',attr('id',ref.inbox_id)):'')+'</blockquote>').join('')+
      (links?'<div class="r-actions">'+links+'</div>':'')+'</div>';
  }
  function taskBy(id){return board.items.find(t=>t.task_id===id);}
  function memory(){
    const {s,id}=selected, mine=entry(s,id);
    if(selected.preview)return block('memory','仅本人可见','我的研究判断',
      noteText('将该标的加入自选或建立课题后，就能保存个人判断。'),btn('topic','新建课题'));
    const others=mem().items.filter(x=>x.instrument===s&&x.report_id!==id);
    return block('memory',e(titleFor(s,id))+' · 仅本人可见','我的研究判断',
      (mine?savedDetails(mine)+(board.g4?g4Book.fromMemory(mine):'')+
        (mine.history.length?'<details><summary>历史判断 · '+mine.history.length+'</summary>'+mine.history.map(savedDetails).join('')+'</details>':'')+
        pairedView(mine):noteText('当前版本还没有判断。写下假设、反证和复核日期，到期后从今日回来。'))+
      (others.length?'<div class="r-actions">其他底稿　'+others.map(x=>companyAt(s,x.report_id,titleFor(s,x.report_id))).join('')+'</div>':''),
      btn('judge',mine?'修订判断':'记录判断','','btn primary'));
  }
  function recordDialog(){
    const {s,report:r,id}=selected;
    const inputs=trial();
    if(!inputs)throw Error('估值需同时填写正数 EPS 和市盈率，也可将两项留空。');
    const prior=entry(s,id), available=tasks(s), version=mem().version;
    const recent=available.find(t=>t.task_id===prior?.task_id)||(!prior&&available.length===1?available[0]:null);
    const options=available.map(t=>opt(t.task_id,t.target?.question||t.instrument,recent?.task_id)).join('');
    const local=docs().filter(x=>x.symbol===s&&(!r||x.id===r.doc_id));
    const inbox=ownMaterials(s).filter(x=>x.is_latest);
    const selectedDoc=r?.doc_id||(!r?prior?.doc_id:null)||null;
    const refs=prior?.quotes||[];
    const sourcesAvailable=[
      ...local.map(x=>['sec-'+x.id,x.title+' · v'+x.edition]),
      ...inbox.map(x=>['inbox-'+x.id,x.title+' · v'+x.revision])
    ];
    const first=refs[0];
    const initial=first?(first.doc_id?'sec-'+first.doc_id:'inbox-'+first.inbox_id):'';
    const cite=sourcesAvailable.length?'<label>引用一份原件（可选）<select name="source">'+opt('','本次不摘录',initial)+
      sourcesAvailable.map(([k,label])=>opt(k,label,initial)).join('')+'</select></label>'+
      input('摘录原句 · 逐字核对','quote',sourcesAvailable.some(([k])=>k===initial)?first?.quote:'',false,1000):'';
    modal(prior?'修订研究判断':'记录研究判断',
      '<p class="tip">'+e(s)+' · '+e(titleFor(s,id))+'。旧版本和原件保留，不会改变交易计划。</p>'+
      '<label>关联课题<select name="task_id">'+opt('','独立研究',recent?.task_id||'')+options+'</select></label>'+
      input('这家公司最重要的变化是什么？','hypothesis',prior?.hypothesis)+
      input('什么证据会让我改判？','disproof',prior?.disproof)+
      input('下一步核对什么？','next_step',prior?.next_step||recent?.target?.question)+
      field('复核日期 · 本机日历','due',prior?.due||dateLocal(Date.now()+7*86400000).slice(0,10),'date')+
      (inputs.eps?noteText('本次试算会随判断保存。EPS '+inputs.eps+' 美元 × '+inputs.pe+' 倍。'):'')+cite+
      '<details '+(prior?.divergence?'open':'')+'><summary>记录分歧（可选）</summary><label>分歧维度<select name="divergence">'+
      Object.entries(divergence).map(([k,label])=>opt(k,label,prior?.divergence)).join('')+'</select></label>'+
      input('分歧理由与验证路径','divergence_note',prior?.divergence_note,false)+'</details>'+
      (prior?.shared?noteText('新版本将关闭旧摘要的双人对照。'):''),
      '保存判断',async f=>{
        if(!!f.source!==!!f.quote?.trim())throw Error('请选择原件并填写对应原句，或将两项同时留空');
        const [source,ref]=String(f.source||'').split('-');
        const quotes=ref?[{[source==='sec'?'doc_id':'inbox_id']:Number(ref),quote:f.quote}]:[];
        await req('/g3/memory',{action:'save',request_id:formKey,expected_version:version,instrument:s,report_id:id,
          task_id:f.task_id||null,doc_id:source==='sec'?Number(ref):selectedDoc,quotes,...inputs,
          hypothesis:f.hypothesis,disproof:f.disproof,next_step:f.next_step,due:f.due,divergence:f.divergence,divergence_note:f.divergence_note});
        drafts.delete(draftKey());dlg.close();await refresh();
        jump('memory');notify('研究判断已保存');
      });
  }
  function shareDialog(revoke){
    const {s,id}=selected, view=entry(s,id), version=mem().version;
    if(!view)throw Error('请先保存研究判断');
    modal(revoke?'撤回对照摘要':'提交给另一位本机演练研究者',
      '<p class="tip">'+e(s)+' · '+e(titleFor(s,id))+' · 判断 v'+view.version+'</p>'+
      (revoke?noteText('再次读取时，双方不再看到彼此的本版摘要。已经看过的内容无法收回。'):
        input('仅提交下面单独撰写的摘要，请勿填写仓位或交易记录','view','',true,500)+
        (view.eps?'<label class="source-ref"><input type="checkbox" name="include_trial">一并提供当前已保存的 EPS 和 PE 假设</label>':'')+
        noteText('只在本机两个演练身份间对照。同一版本双方都提交后才能互看。')),
      revoke?'确认撤回':'确认提交',async f=>{
        await req('/g3/memory',{request_id:formKey,expected_version:version,view_version:view.version,
          ...(revoke?{action:'revoke'}:{action:'share',view:f.view,include_trial:!!f.include_trial})});
        dlg.close();await refresh();jump('memory');notify(revoke?'已撤回':'已提交本版摘要');
      });
  }
  function company(root,entity,initial){
    const list=choices(initial);
    const source=entity||current||lastSaved()?.instrument||list.keys().next().value;
    // A typed code or a just-removed watch can be viewed without mutating
    // the desk. Only persisted instruments may carry a saved judgment.
    const preview=!list.has(source);
    if(preview)list.set(source,directoryPreviewLabel(source)||targetInfo.label||source);
    current=source;
    selected={...selectedReport(current),preview};
    const requested=targetInfo;
    targetInfo={};
    $('#main').classList.add('hub-entity','r-company');
    root.insertAdjacentHTML('beforeend',pageTitle(list));
    $('#desk-layout').hidden=false;
    $('#detail-head').innerHTML=overview();
    $('#detail-body').innerHTML=financial()+business()+model()+evidence()+memory();
    const tvAllowed=preview||directoryReference(current)||Object.hasOwn(board.g1.quotes,current)||!!profiles[current]||watch(current)||board.day.positions.some(x=>x.instrument===current)||
      board.items.some(t=>t.instrument===current&&!manual(t));
    const target=tvAllowed?marketChart.resolve(current,watchVenue(current)):null;
    root.querySelector('.r-byline').insertAdjacentHTML('afterend',instrumentStatus(current,'research',target));
    if(target&&marketChart.permitted()){
      $('#main').classList.remove('r-no-chart');
      marketChart.show('entity:'+current,target);
      $('#chart-title').textContent=code(current)+' 当前行情 · TradingView';
      $('#chart-notice').textContent='外部图表可能延迟。行情与历史财报分开，不参与财报核验。';
    }else{
      marketChart.hide();
      $('#main').classList.add('r-no-chart');
      $('#detail-head').insertAdjacentHTML('beforeend',noteText(window.memberDesk&&target?'启用 TradingView 后可查看图表。':board.g1.offline?'离线模式，未加载外部行情。':'暂未映射该交易工具的外部图表。'));
    }
    for(const field of ['r-eps','r-pe','r-revenue','r-margin','r-shares']){
      const input=$('#'+field);
      if(input)input.oninput=()=>{
        trial();
        const forecast=Object.fromEntries(['revenue','margin','shares'].map(k=>[k,$('#r-'+k).value]));
        drafts.set(draftKey(),{eps:$('#r-eps').value,pe:$('#r-pe').value,forecast:Object.values(forecast).some(Boolean)?forecast:null});
      };
    }
    trial();
    bindSearch(list);
    const selector=$('#r-period');
    if(selector)selector.onchange=ev=>run(()=>{
      const next=reports(current).find(x=>x.version===ev.target.value);
      return goCompany(current,{report:keyFor(next,selected.adjusted&&next?.non_gaap)});
    });
    const capture=$('#view-heading [data-do=hub-capture]'),create=$('#view-heading [data-do=manual]');
    if(capture)capture.dataset.symbol=current;
    if(create)create.dataset.symbol=current;
    const targetDoc=Number(requested.document);
    if(targetDoc){
      const row=root.ownerDocument.querySelector('[data-source-doc="'+targetDoc+'"]');
      if(row){
        if(selected.report && selected.report.doc_id!==targetDoc){
          root.querySelector('.r-mast').insertAdjacentHTML('beforeend',
            '<p class="r-warning">所选公告尚未匹配已核对的财报。以下财务数字来自单独标明的底稿，不能代表本次公告。</p>');
        }
        row.classList.add('r-selected');
        requestAnimationFrame(()=>row.scrollIntoView({block:'center'}));
      }
    }else if(requested.place)requestAnimationFrame(()=>jump(requested.place));
    return current;
  }
  function jump(key){
    const area=key==='overview'?$('#workspace .r-mast'):document.getElementById('r-'+key);
    area?.scrollIntoView({block:'start'});
  }
  async function action(d){
    const op=d.study;
    if(op==='library'){readingTab=d.key;return refresh();}
    if(op==='mark'){
      await req('/g3/reading',{action:d.action,kind:d.kind,source_id:Number(d.id),request_id:uid(),expected_version:data().reading.version});
      await refresh();notify(d.action==='later'?'已加入稍后读':d.action==='read'?'已标记为已读':'已移出清单');
    }
    if(op==='graph')return workspace.action('hub-tab',{key:'industry'});
    if(op==='topic')return manualForm(current);
    if(op==='event')return showEvent(d.id);
    if(op==='jump')return jump(d.place);
    if(op==='basis')return goCompany(current,{report:keyFor(selected.report,d.basis==='adjusted')});
    if(op==='clear-estimate'){
      for(const key of ['revenue','margin','shares','eps'])$('#r-'+key).value='';
      $('#r-eps').oninput();$('#r-build').open=false;$('#r-eps').focus();
    }
    if(op==='judge')return recordDialog();
    if(!window.memberDesk&&(op==='share'||op==='revoke'))return shareDialog(op==='revoke');
    if(op==='proof')return window.goalProof(Number(d.id));
  }
  document.addEventListener('click',ev=>{
    const b=ev.target.closest('button[data-study],button[data-g3-proof]');
    if(!b||independent||!board?.g3)return;
    run(()=>b.dataset.g3Proof?window.goalProof(Number(b.dataset.g3Proof)):action(b.dataset));
  });
  return {company,graph,reading,clear,companyLink,topicLinks,dueRows,dueCount:()=>dueItems().length,
    target:d=>{targetInfo={...d};},locate:(s,expand)=>{focus=s;group=expand;},groupsOpen:()=>group};
})();
