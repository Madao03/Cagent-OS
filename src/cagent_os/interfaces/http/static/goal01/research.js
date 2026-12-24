'use strict';

// Historical case studies open in a separate document. They never set the
// instrument, quote, evidence or decision fields of the personal workspace.
const g1Research = (() => {
  const cases = new Map([
    ['NASDAQ:MU', {
      code:'MU', name:'美光科技', quarter:'FY2025 Q2', end:'2025-02-27',
      question:'HBM 增长能抵消其他业务的压力吗？'
    }],
    ['NASDAQ:NVDA', {
      code:'NVDA', name:'英伟达', quarter:'FY2025 Q4', end:'2025-01-26',
      question:'数据中心增长，利润率为什么回落？'
    }]
  ]);
  const periods = {'1d':'日线', '1w':'周线', '1mo':'月线'};
  const conditions = {
    touch_above:'最高价 ≥', touch_below:'最低价 ≤',
    close_above:'收盘价 >', close_below:'收盘价 <'
  };
  const inactive = new Set(['expired', 'cancelled', 'lot_closed']);
  const stamp = value => {
    const date = new Date(value);
    return value && Number.isFinite(+date) ?
      date.toISOString().slice(0,16).replace('T',' ')+' UTC' : '时点待核';
  };
  const archive = (route, label) =>
    '<a class="link" href="/goal01/research#'+route+'" target="_blank" rel="noopener noreferrer">'+
    e(label)+' ↗</a>';
  const panel = (name, tool, body) =>
    '<section class="panel hub-panel g1-research" data-g1-research>'+
    '<div class="bar list-head"><h2>'+e(name)+'</h2>'+tool+'</div>'+body+'</section>';
  const fold = (label, body) => body ?
    '<details class="hub-fold"><summary>'+e(label)+'</summary>'+body+'</details>' : '';

  function companyCase(sample) {
    return '<section class="g1-case" data-g1-research><div>'+
      '<small>历史财报　'+sample.code+' · '+sample.quarter+' · 截至 '+sample.end+'</small>'+
      '<h3>'+sample.question+'</h3></div><div class="actions">'+
      archive('company/'+sample.code,'财务与估值底稿')+
      archive('industry/'+sample.code+'/all','在产业链中定位')+'</div></section>';
  }

  function historicalIndex() {
    return panel('历史研究样本', '', Array.from(cases.values(), sample =>
      '<div class="hub-check bar"><span>'+sample.name+' · '+sample.quarter+'</span>'+
      archive('company/'+sample.code,'查看 '+sample.code)+'</div>'
    ).join(''));
  }

  function industryCase() {
    return '<section class="g1-case" data-g1-research><div>'+
      '<small>历史产业图谱　英伟达 · FY2025 年报</small>'+
      '<h3>AI 基础设施的供应商与客户</h3></div>'+
      '<div class="actions">'+archive('industry/NVDA/all','完整图谱')+
      archive('industry/NVDA/fab','晶圆制造')+archive('industry/MU/mem','存储器')+
      archive('industry/NVDA/channel','销售渠道')+'</div></section>';
  }

  function distance(plan) {
    const value = plan.distance_pct;
    if (!Number.isFinite(value) || !Number.isFinite(plan.price)) return '暂无可比收盘价';
    const pct = Math.abs(value).toLocaleString('zh-CN',{maximumFractionDigits:2});
    const amount = pct === '0' ? '不足 0.01%' : pct+'%';
    if (!value) return '与最近收盘价相同';
    return '较最近收盘价 '+e(plan.price)+(value>0?' 高 ':' 低 ')+amount;
  }

  function planRow(plan) {
    const condition = periods[plan.period]+conditions[plan.relation]+' '+plan.threshold+
      (plan.currency?' '+plan.currency:'');
    return '<div class="hub-check g1-plan"><div class="bar"><strong>'+e(condition)+'</strong>'+
      (inactive.has(plan.state)?'':'<span>'+distance(plan)+'</span>')+'</div>'+
      '<small>'+e(plan.lot?plan.lot+' · ':'')+'有效至 '+stamp(plan.expires_at)+'</small>'+
      '<p>'+e(plan.next_question)+'</p><div class="bar"><small>'+e(plan.reason)+'</small>'+
      askButton('record','回到研究事项','next','link',attr('id',plan.task_id))+'</div></div>';
  }

  function plans(symbol) {
    if (symbol.startsWith('CASH:')) return '';
    const rows = board.g1.plan.plans.filter(plan=>plan.instrument===symbol);
    const supported = !board.g1.quotes || Object.hasOwn(board.g1.quotes,symbol);
    if (!supported && !rows.length) return '';
    const active = rows.filter(row=>!inactive.has(row.state));
    const past = rows.filter(row=>inactive.has(row.state));
    const add = supported ?
      '<button type="button" class="link" data-g1="plan" '+attr('symbol',symbol)+'>'+
      icon('plus')+'新建交易计划</button>' : '';
    return panel('我的交易计划',add,
      (active.map(planRow).join('')||'<p class="hub-empty">该标的暂无跟踪中的价格条件。</p>')+
      fold('已结束的计划 · '+past.length,past.map(planRow).join('')));
  }

  function filing(doc) {
    return '<div class="hub-check bar"><div class="grow"><strong>'+e(doc.title)+'</strong>'+
      '<small>SEC 受理 '+stamp(doc.published_at)+' · v'+e(doc.edition)+'</small></div>'+
      '<button type="button" class="link" data-g1-proof="'+e(doc.id)+'">核对原文</button></div>';
  }

  function filings(symbol) {
    if (!/^(NASDAQ|NYSE|AMEX):/.test(symbol)) return '';
    const brief = board.day?.brief;
    const documents = (brief?.documents||[]).filter(doc=>
      doc.source==='SEC EDGAR' && doc.symbol===symbol
    );
    const feed = brief?.feeds?.find(item=>item.symbol===symbol);
    const gap = feed?.status==='failed' ? '<p class="hub-hint">'+e(feed.reason)+'</p>' : '';
    return panel('SEC 公告原件','<span class="num">'+documents.length+' 份</span>',gap+
      (documents.slice(0,3).map(filing).join('')||
       '<p class="hub-empty">本地还没有该标的的 SEC 原件。</p>')+
      fold('其他原件 · '+(documents.length-3),documents.slice(3).map(filing).join('')));
  }

  function paint(tab, entity, sector) {
    document.querySelectorAll('[data-g1-research]').forEach(node=>node.remove());
    if (!board?.g1?.plan || !board.day || independent) return;
    const tabs = document.querySelector('#workspace .hub-tabs');
    if (!tabs) return;
    if (tab==='industry') {
      // The fixed historical graph is independent of the user's sector labels.
      tabs.insertAdjacentHTML('afterend',industryCase());
      return;
    }
    if (tab!=='company') return;
    const title = document.querySelector('#detail-head .entity-title');
    if (!title || !entity) {
      tabs.insertAdjacentHTML('afterend',historicalIndex());
      return;
    }
    const sample = cases.get(entity);
    if (sample) title.insertAdjacentHTML('afterend',companyCase(sample));
    else document.querySelector('#desk-list').insertAdjacentHTML('beforeend',historicalIndex());
    const body = document.querySelector('#detail-body');
    body.insertAdjacentHTML('afterbegin',plans(entity)+filings(entity));
    body.querySelectorAll('[data-g1-proof]').forEach(button=>{
      // Serialize proof requests with the other actions that own the dialog.
      button.addEventListener('click',()=>run(()=>window.goalProof(Number(button.dataset.g1Proof))));
    });
  }

  return {paint};
})();
