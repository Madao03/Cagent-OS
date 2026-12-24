'use strict';

// Public, dated examples. Workspace groups and personal holdings never create edges.
window.g3Industry = (() => {
  const nvK = 'https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm';
  const nvPR = 'https://www.sec.gov/Archives/edgar/data/1045810/000104581025000021/q4fy25pr.htm';
  const nvCFO = 'https://s201.q4cdn.com/141608511/files/doc_financials/2025/Q425/Q4FY25-CFO-Commentary.pdf#page=1';
  const muQ = 'https://www.sec.gov/Archives/edgar/data/723125/000072312525000009/mu-20250227.htm';
  const muPR = 'https://www.sec.gov/Archives/edgar/data/723125/000072312525000006/a2025q2ex991-pressrelease.htm';
  const msCall = 'https://www.microsoft.com/en-us/investor/events/fy-2025/earnings-fy-2025-q2';
  const companies = {NVDA:'NASDAQ:NVDA', MU:'NASDAQ:MU'};
  const scopes = {all:'全部关系', fab:'晶圆制造', mem:'存储器', channel:'销售渠道'};
  const nodes = {
    TSM: {name:'台积电', label:'晶圆代工',
      fact:'英伟达将台积电列为晶圆代工方。年报没有按制程列出代工份额。',
      question:'台积电的哪一代制程和哪个交付窗口会影响英伟达的出货？'},
    Samsung: {name:'三星电子', label:'代工与存储器',
      fact:'三星电子为英伟达代工晶圆，也供应存储器。两项业务需要分别核对。',
      question:'三星电子的代工和存储器业务各有哪些交付证据？'},
    SK: {name:'SK 海力士', label:'存储器',
      fact:'英伟达向 SK 海力士采购存储器。仅凭供应商名单无法分摊采购额。',
      question:'SK 海力士向英伟达供应哪些规格的存储器？何时交付？'},
    MU: {name:'美光科技', label:'MU · 存储器',
      fact:'英伟达将美光列为存储器供应商。年报未说明美光的 HBM 供应份额或新增订单金额。',
      question:'美光的 HBM 收入增长有多少可追溯到英伟达的实际采购？'},
    NVDA: {name:'英伟达', label:'NVDA · 平台',
      fact:'英伟达采购晶圆和存储器，向设备制造商、系统集成商和分销商等客户销售产品。',
      question:'上游供给变化对英伟达的交付速度、产品组合和成本各有什么影响？'},
    OEM: {name:'设备制造商', label:'OEM / ODM',
      fact:'原始设备制造商（OEM）和原始设计制造商（ODM）均是英伟达列举的直接客户类别。',
      question:'设备厂商的库存变化与终端客户的安装进度是否一致？'},
    Channel: {name:'集成与分销', label:'直接客户',
      fact:'系统集成商和分销商可直接向英伟达采购。计算收入时须避免将渠道采购与终端购买重复计入。',
      question:'经系统集成商与分销商出货后，终端客户何时验收？'},
    CSP: {name:'云服务商', label:'间接客户示例',
      fact:'云服务商可通过渠道间接采购英伟达产品。虚线只标明间接客户类别，不能确认特定厂商的订单。',
      question:'云服务商的资本开支何时转化为可核验的服务器采购和交付？'}
  };
  // One path per pair. Samsung's roles are separately filterable even
  // though both are documented on the same page of the annual report.
  const edges = [
    {from:'TSM', to:'NVDA', roles:['fab']},
    {from:'Samsung', to:'NVDA', roles:['fab','mem']},
    {from:'SK', to:'NVDA', roles:['mem']},
    {from:'MU', to:'NVDA', roles:['mem']},
    {from:'NVDA', to:'OEM', roles:['channel']},
    {from:'NVDA', to:'Channel', roles:['channel']},
    {from:'NVDA', to:'CSP', roles:['channel'], indirect:true}
  ];
  const touches = (edge,key) => edge.from===key || edge.to===key;
  const inScope = (edge,scope) => scope==='all' || edge.roles.includes(scope);
  const roleEvidence = {
    fab: {
      fact:'英伟达列出台积电和三星电子两家晶圆代工方。',
      impact:['哪些制程的产能会影响英伟达的交付？'],
      source:'10-K · 第 9 页 · 生产制造'
    },
    mem: {
      fact:'英伟达向 SK 海力士、美光科技及三星电子采购存储器。年报未列出各家的 HBM 份额。',
      impact:['不同规格的存储器能否按期交付？','美光披露的出货中，哪些能与英伟达的产品对应？'],
      source:'10-K · 第 9 页 · 生产制造'
    },
    channel: {
      fact:'设备制造商、系统集成商和分销商可直接向英伟达采购。云服务商是经渠道采购的间接客户示例。',
      impact:['渠道发货与终端部署相隔多久？'],
      source:'10-K · 第 41 页 · 收入集中度'
    }
  };
  // Both views open the same edition by ID. Impacts follow NVDA, MU order
  // (independent of the issuer), and are research questions only.
  const events = [
    {
      id:'nvda-fy25-q4-v1', issuer:'NVDA', topics:['all'], related:['NVDA','MU'],
      date:'2025-02-26', end:'2025-01-26', title:'英伟达披露 FY2025 Q4 业绩',
      fact:'数据中心收入环比增长 16%，GAAP 毛利率环比下降 1.6 个百分点。',
      impact:['新品交付、收入结构与毛利率能否同步改善？','存储器需求是否已转化为美光的实际出货？'],
      sources:[{label:'业绩公告',url:nvPR},{label:'财务负责人说明',url:nvCFO}]
    },
    {
      id:'mu-fy25-q2-v1', issuer:'MU', topics:['all','mem'], related:['MU','NVDA'],
      date:'2025-03-20', end:'2025-02-27', title:'美光披露 FY2025 Q2 业绩',
      fact:'当季 HBM 收入突破 10 亿美元，移动业务收入环比下降 30%。',
      impact:['哪些产品的高带宽存储器供应有所改善？还需核对英伟达的交付情况。','计算与网络业务的利润增长能否抵消移动业务的压力？'],
      sources:[{label:'业绩公告',url:muPR},{label:'10-Q · 业务单元',url:muQ}]
    },
    ...Object.entries(roleEvidence).map(([role,proof])=>({
      id:'nvda-fy25-'+role+'-v1', issuer:'NVDA', role, topics:[role],
      related:Object.keys(nodes).filter(key=>edges.some(edge=>touches(edge,key) && inScope(edge,role))),
      date:'2025-02-26', end:'2025-01-26', title:'英伟达 FY2025 · '+scopes[role]+'关系',
      fact:proof.fact, impact:proof.impact, sources:[{label:proof.source,url:nvK}]
    }))
  ];

  const labels = {up:'供应商', center:'平台', down:'客户'};
  const lane = key => key==='NVDA' ? 'center' : edges.some(edge=>edge.from===key) ? 'up' : 'down';
  const button = (attribute,content) => '<button type="button" '+attribute+'>'+content+'</button>';
  const source = (url,label) => '<a href="'+url+'" rel="noopener noreferrer" target="_blank">'+label+' ↗</a>';
  const row = item => button('class="gi-event" data-event-id="'+item.id+'"',
    '<strong>'+item.title+'</strong><small>'+(item.role ? item.sources[0].label : item.date+' · '+item.issuer)+
    '</small><span aria-hidden="true">→</span>');
  const lanes = Object.entries(labels).map(([column,label])=>
    '<div class="gi-lane" data-lane="'+column+'" role="group" aria-label="'+label+'">'+
    '<span>'+label+'</span><div>'+Object.entries(nodes).filter(([key])=>lane(key)===column)
      .map(([key,node])=>button('data-industry-node="'+key+'"','<strong>'+node.name+'</strong><small>'+node.label+'</small>')).join('')+
    '</div></div>').join('');
  const capex = '<section class="gi-capex"><small>资本开支 · 独立样本 · 微软 FY2025 Q2</small>'+
    '<h3>每 100 美元云与 AI 支出的去向</h3>'+
    '<dl><div><dt>长期资产</dt><dd>超过 50 美元</dd></div>'+
    '<div><dt>其余支出</dt><dd>主要用于服务器（CPU、GPU）</dd></div>'+
    '<div><dt>单家供应商份额</dt><dd>未知</dd></div></dl>'+
    '<p>仅按微软的云与 AI 支出折算。单家供应商的采购额及对应利润仍需另行核对。</p>'+
    source(msCall,'微软业绩电话会 · 2025-01-29')+'</section>';

  let selected = 'NVDA', scope = 'all', observer, mounted;
  function clear() {
    observer?.disconnect();
    mounted?.remove();
    mounted = observer = null;
    selected = 'NVDA';
    scope = 'all';
  }

  function paint(root,{symbol,openCompany,openEvent,createTopic}) {
    observer?.disconnect();
    mounted?.remove();
    // Only an exact instrument can focus a company. A private group or
    // same ticker on another venue is never treated as an industry link.
    const focus = Object.keys(companies).find(key=>companies[key]===symbol);
    if (focus) {
      selected=focus;
      if (!edges.some(edge=>touches(edge,focus) && inScope(edge,scope))) scope='all';
    } else if (symbol) {
      scope='all';
      selected='NVDA';
    }
    const panel = mounted = document.createElement('section');
    panel.className='g3-industry';
    panel.setAttribute('aria-label','AI 基础设施行业图谱');
    panel.innerHTML='<div class="gi-head"><div><small>历史产业图谱 · 英伟达 FY2025 年报</small>'+
      '<h2>AI 基础设施 <span>半导体</span></h2></div><div class="gi-filter" role="group" aria-label="环节筛选">'+
      Object.entries(scopes).map(([id,name])=>button('data-industry-scope="'+id+'"',name)).join('')+'</div></div>'+
      (symbol && !focus ? '<p>该标的未收录，以下为英伟达产业链的历史样本。</p>' : '')+
      '<div class="gi-legend"><span>直接供给或销售</span><span>间接客户类别</span>线宽不代表金额或份额</div>'+
      '<div class="gi-canvas"><div class="gi-map"><svg aria-hidden="true"></svg>'+lanes+'</div>'+
      '<aside aria-live="polite" class="gi-detail"></aside></div>'+
      '<div class="gi-bottom"><section aria-live="polite" class="gi-news"></section>'+capex+'</div>';
    root.replaceChildren(panel);
    const map = panel.querySelector('.gi-map');
    const svg = map.querySelector('svg');
    const nodeButtons = [...map.querySelectorAll('[data-industry-node]')];
    const filters = [...panel.querySelectorAll('[data-industry-scope]')];
    const detail = panel.querySelector('.gi-detail');
    const news = panel.querySelector('.gi-news');
    const scopedRole = () => scope!=='all' && ['NVDA','Samsung'].includes(selected);
    const question = () => scopedRole()
      ? nodes[selected].name+' · '+scopes[scope]+'　'+roleEvidence[scope].impact[0]
      : nodes[selected].question;
    const topicCompany = () => selected==='MU'?'MU':'NVDA';

    function draw() {
      const bounds = svg.getBoundingClientRect();
      if (!bounds.width || !bounds.height) return;
      const rects = new Map(nodeButtons.filter(b=>!b.hidden).map(b=>[b.dataset.industryNode,b.getBoundingClientRect()]));
      const shapes = ['<defs>'+['direct','indirect','muted'].map(color=>
        '<marker id="gi-'+color+'" viewBox="0 0 8 8" refX="7" refY="4" markerWidth="4" markerHeight="4" orient="auto">'+
        '<path class="gi-'+color+'" d="M0 0 L8 4 L0 8Z"/></marker>').join('')+'</defs>'];
      const paths=edges.filter(edge=>inScope(edge,scope));
      // Give each arrow a separate port, including at phone widths.
      function port(edge,side,box) {
        const peers=paths.filter(other=>other[side]===edge[side]);
        return box.top-bounds.top+box.height*(peers.indexOf(edge)+1)/(peers.length+1);
      }
      for (const edge of paths) {
        const a=rects.get(edge.from), b=rects.get(edge.to);
        const x1=a.right-bounds.left, x2=b.left-bounds.left-2;
        const y1=port(edge,'from',a), y2=port(edge,'to',b);
        const mid=(x1+x2-5)/2;
        const color=touches(edge,selected) ? edge.indirect?'indirect':'direct' : 'muted';
        const proof=events.filter(item=>item.role && edge.roles.includes(item.role) &&
          (scope==='all' || item.role===scope)).map(item=>item.id).join(' ');
        shapes.push('<path class="gi-'+color+'" data-evidence="'+proof+'" data-from="'+edge.from+
          '" data-to="'+edge.to+'" d="M'+x1+' '+y1+' C'+mid+' '+y1+' '+mid+' '+y2+' '+(x2-5)+' '+y2+' H'+x2+
          '" marker-end="url(#gi-'+color+')"'+(edge.indirect?' stroke-dasharray="5 4"':'')+'/>');
      }
      svg.innerHTML=shapes.join('');
    }

    function update() {
      const visible = edges.filter(edge=>inScope(edge,scope));
      if (!visible.some(edge=>touches(edge,selected))) selected='NVDA';
      filters.forEach(b=>b.setAttribute('aria-pressed',String(b.dataset.industryScope===scope)));
      for (const b of nodeButtons) {
        const key=b.dataset.industryNode;
        b.hidden=!visible.some(edge=>touches(edge,key));
        b.setAttribute('aria-pressed',String(key===selected));
        b.classList.toggle('gi-near',visible.some(edge=>touches(edge,key) && touches(edge,selected)));
        if (key==='Samsung') b.querySelector('small').textContent=scope==='all'?nodes.Samsung.label:scopes[scope];
      }
      for (const column of map.querySelectorAll('.gi-lane')) column.hidden=!column.querySelector('button:not([hidden])');
      map.classList.toggle('gi-pair',scope!=='all');
      const related=events.filter(item=>item.related.includes(selected) && (scope==='all'||item.topics.includes(scope)));
      const proofs=related.filter(item=>item.role);
      const node=nodes[selected];
      const fact=scopedRole() ? proofs[0].fact : node.fact;
      const company=topicCompany();
      detail.innerHTML='<div><small>关系证据 · 截至 2025-01-26</small><h3>'+node.name+'</h3><p>'+fact+'</p></div>'+
        '<div>'+proofs.map(row).join('')+'<small>年报提交于 2025-02-26。合同起止日期和当前供货状态未知。</small></div>'+
        '<div class="gi-question"><strong>下一步查什么</strong><p>'+question()+'</p></div>'+
        '<div class="gi-links">'+button('class="btn primary" data-industry-company="'+company+'"',company+' 个股研究 →')+
        button('class="link" data-industry-topic', '为 '+company+' 立题')+'</div>';
      news.innerHTML='<small>'+node.name+' · '+scopes[scope]+'</small><h3>沿产业链查证</h3>'+
        (related.filter(item=>!item.role).map(row).join('') ||
         '<p>当前样本未收录该环节的相关动态。可从关系证据查看年报原文。</p>')+
        (scope!=='all' || selected!=='NVDA' ? button('class="link" data-industry-reset','回到平台全景') : '');
      draw();
    }

    panel.addEventListener('click',event=>{
      const b=event.target.closest('button');
      if (!b || panel!==mounted) return;
      const data=b.dataset;
      if (data.eventId) return openEvent(data.eventId);
      if (data.industryCompany) return openCompany(companies[data.industryCompany]);
      if ('industryTopic' in data) return createTopic(companies[topicCompany()],'英伟达 FY2025 年报 · '+question());
      if ('industryReset' in data) {
        selected='NVDA';
        scope='all';
        filters[0].focus();
      } else if (data.industryNode) selected=data.industryNode;
      else if (data.industryScope) scope=data.industryScope;
      update();
    });
    update();
    observer = new ResizeObserver(draw);
    observer.observe(map);
  }

  return {paint,clear,events};
})();
