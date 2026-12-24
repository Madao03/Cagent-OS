'use strict';

// Only display the server's point-in-time result. No indicator or signal is
// calculated from widget pixels, intraday quotes, or rounded display values.
const marketReview = (() => {
  const root = document.getElementById('market-review');
  const windows = {latest: '最新样本', before: '修订前', short: '样本不足'};
  const labels = {hit: '命中', miss: '未命中', gap: '待补证'};
  const periods = {'1d': '日线', '1w': '周线'};
  const num = (v, max = 4) => v == null ? '—' : v.toLocaleString('en-US', {maximumFractionDigits:max});
  const time = v => v ? new Date(v).toISOString().slice(0,19).replace('T',' ') : '—';
  const badge = rule => '<span class="signal ' + e(rule.state) + '">' + e(labels[rule.state]) + '</span>';
  const name = snapshot => snapshot.symbol === 'NASDAQ:MU' ? 'MU 美光' : 'BTC 美元现货';
  let data = null, selectedSymbol = '', windowId = 'latest';

  function reset() {
    data = null;
    windowId = 'latest';
    selectedSymbol = '';
    root.hidden = true;
    root.replaceChildren();
  }

  async function refresh(next = windowId) {
    root.hidden = false;
    root.setAttribute('aria-busy','true');
    data = null;
    root.innerHTML = '<p class="note" role="status">读取本地行情快照…</p>';
    try {
      data = await req('/market/screen?window=' + encodeURIComponent(next));
      windowId = data.window;
      render();
    } catch (error) {
      root.innerHTML = '<div class="note">无法读取行情样本，本次不沿用旧结果。' +
        askButton('market-window','重试','refresh','link',attr('key',next)) + '</div>';
      throw error;
    } finally {
      root.removeAttribute('aria-busy');
    }
  }

  function choose(s) {
    return '<button type="button" class="market-symbol" data-do="market-pick" ' +
      attr('symbol',s.symbol) + ' aria-pressed="' + (s.symbol === selectedSymbol) + '">' +
      '<span class="bar"><strong>' + name(s) + '</strong>' + badge(s.rule) + '</span>' +
      '<small>' + e(s.symbol) + '　' + periods[s.timeframe] + '</small>' +
      '<span class="mini-price"><span>收盘 ' + num(s.values.close) + '</span><span>MA20 ' +
      num(s.values.sma20) + '</span></span></button>';
  }

  // The dotted line is ONE horizontal reference, not a rolling MA series.
  function plot(s) {
    const closes = s.window.map(bar => bar.close);
    if (closes.length < 2) return '';
    const low = Math.min(...closes), span = Math.max(...closes) - low;
    const y = v => span ? (104 - (v - low) / span * 86) : 61;
    const points = closes.map((v,i) => [8 + (i / (closes.length - 1)) * 548, y(v)].join(','));
    const ref = s.values.sma20;
    const line = ref == null ? '' : '<path class="mean" d="M8 ' + y(ref) + 'h548"/>';
    return '<figure class="market-plot"><figcaption class="bar"><span>最近 ' + closes.length + ' 根收盘价 · USD</span>' +
      (ref == null ? '<span>均线样本不足</span>' : '<span class="legend">本期 MA20 ' + num(ref) + '</span>') +
      '</figcaption><svg role="img" aria-label="模拟收盘价与本期均线对照" viewBox="0 0 564 120" preserveAspectRatio="none">' +
      '<path class="grid" d="M8 18h548M8 61h548M8 104h548"/>' + line +
      '<polyline points="' + points.join(' ') + '"/><circle cx="556" cy="' + y(closes.at(-1)) + '" r="4"/>' +
      '</svg><div class="bar"><span>' + time(s.window[0].end).slice(0,10) + '</span><span>' +
      time(s.window.at(-1).end).slice(0,10) + ' UTC</span></div></figure>';
  }

  function evidence(s) {
    const rows = s.window.slice().reverse().map(bar =>
      '<tr><td>' + time(bar.end).slice(0,16) + '</td><td>' + num(bar.close,8) + '</td><td>v' +
      e(bar.revision) + '</td><td>' + time(bar.available_at) + '</td></tr>').join('');
    const trace = s.trace;
    return '<div class="snapshot-fold"><details><summary>核对原始收盘价 · ' + s.window.length + ' 根</summary>' +
      '<p>' + e(s.source) + ' · ' + e(s.adjustment) + ' · ' + e(s.timezone) + '　表内时间均为 UTC</p>' +
      (rows ? '<div class="tape-scroll" tabindex="0"><table><thead><tr><th>收盘时间</th><th>价格 / USD</th>' +
       '<th>版本</th><th>可用时间</th></tr></thead><tbody>' + rows + '</tbody></table></div>' : '<p>没有可用的完整窗口。</p>') +
      '</details><details><summary>计算口径与版本</summary><p>规则 ' + e(s.rule.id) + ' · v' + e(s.rule.version) +
      '　算法 ' + e(trace.algorithm) + '</p><p>最早收盘 ' + time(trace.start) + ' UTC · 共 ' + s.sample_count +
      ' 根，含 ' + trace.revisions + ' 根修订数据。MA20 使用最近 20 根，递推指标使用全部可用历史。</p>' +
      Object.entries(trace.formulas).map(([k,v]) => '<p><b>' + e(k.toUpperCase()) + '</b>　' + e(v) + '</p>').join('') +
      '<p>输入指纹　' + e(trace.digest || '无') + '</p></details>' +
      '<details class="tool-payload"><summary>AI 取数 · 查看只读工具返回值</summary>' +
      '<p>当前页面与 Agent 共用 ' + e(s.tool) + '。以下为工具原始结果，不调用在线模型。</p>' +
      '<pre tabindex="0">' + e(JSON.stringify(s,null,2)) + '</pre></details></div>';
  }

  function detail(s) {
    const values = s.values;
    const metrics = [['收盘 · USD', 'close'], ['MA20','sma20'], ['EMA20','ema20'],
      ['RSI 14','rsi14'], ['MACD 快慢线差','macd'], ['信号线','signal'], ['柱值','histogram'],
      ['成交量 · ' + (s.volume_unit === 'BTC' ? 'BTC' : '股'), 'volume']];
    const instrument = data.rows.find(row => row.snapshot === s).instrument;
    const research = board.items.some(t => t.instrument === instrument)
      ? askButton('instrument','进入研究事项','next','link',attr('symbol',instrument)) : '';
    return '<section class="panel snapshot" aria-label="指标详情"><div class="bar"><h2>' + name(s) +
      ' · ' + periods[s.timeframe] + '</h2>' + badge(s.rule) + '</div>' +
      '<p class="stamp">' + e(s.symbol) + '　收盘 ' + time(s.last_end) + ' UTC　' +
      (s.last_revision ? 'v' + s.last_revision : '') + '</p>' +
      '<p class="signal-reason" role="status">' + e(s.rule.reason) + '</p>' +
      (s.reason && s.reason !== s.rule.reason ? '<p class="muted">' + e(s.reason) + '</p>' : '') +
      plot(s) + '<dl class="market-values">' + metrics.map(([label,k]) =>
        '<div><dt>' + e(label) + '</dt><dd>' + num(values[k]) + '</dd></div>').join('') + '</dl>' +
      '<p class="stamp">样本 ' + s.sample_count + ' 根　·　全部输入可用时间 ' + time(s.available_at) + ' UTC</p>' +
      '<div class="signal-actions actions">' +
      askButton('market-replay','逐期回放','log','btn','aria-controls="signal-history" aria-expanded="false"') +
      research + '</div><section id="signal-history" hidden aria-label="条件回放"></section>' +
      evidence(s) + '</section>';
  }

  function render() {
    const snapshots = data.rows.map(r => r.snapshot);
    const selected = snapshots.find(s => s.symbol === selectedSymbol) || snapshots[0];
    selectedSymbol = selected?.symbol || '';
    const buttons = Object.entries(windows).map(([k,label]) =>
      '<button type="button" data-do="market-window" ' + attr('key',k) + ' aria-pressed="' +
      (data.window === k) + '">' + label + '</button>').join('');
    const descriptions = {
      latest: '含 MU 收盘价更正。切换到“修订前”，比较同一根日线的两个版本。',
      before: '此时 MU 更正尚未可用。仅按当时已收到的版本计算。',
      short: '回到 MU 仅有 10 根日线的时点。BTC 周线另按自己的可用窗口计算。'
    };
    root.innerHTML = '<div class="market-controls bar"><div><span class="sample-flag">本地模拟 · 只读</span>' +
      '<h2>收盘价是否高于 20 期均线？</h2></div><div class="view-switch" role="group" aria-label="回放时点">' +
      buttons + '</div></div><p class="market-time">截至 ' + time(data.as_of) + ' UTC　' +
      descriptions[data.window] + '</p><div class="layout market-layout"><div><section class="panel">' +
      '<div class="bar list-head"><h2>当前自选 · 样本覆盖</h2><span class="num">' + snapshots.length + ' / ' +
      (snapshots.length + data.uncovered.length) + '</span></div>' + snapshots.map(choose).join('') +
      (data.uncovered.length ? '<div class="uncovered"><strong>暂无样本</strong><p>' +
        data.uncovered.map(e).join(' · ') + '</p></div>' : '') + '</section>' +
      '<p class="market-hint">仅对当前自选中的模拟行情做时点回放。命中可供研究，不改动个人提醒或交易计划。TradingView 的报价不参与计算。</p></div>' +
      (selected ? detail(selected) : '<p class="note">当前自选中没有适用样本，可添加 NASDAQ:MU 或 BTC/USD:spot。</p>') + '</div>';
  }

  function select(symbol) {
    if (!data) return;
    selectedSymbol = symbol;
    render();
    const active = root.querySelector('.market-symbol[aria-pressed=true]');
    if (active) active.focus({preventScroll:true});
    if (window.matchMedia('(max-width:740px)').matches) {
      root.querySelector('.snapshot')?.scrollIntoView({block:'start'});
    }
  }
  async function replay(button) {
    const area = root.querySelector('#signal-history');
    if (!area.hidden) {
      area.hidden = true;
      area.replaceChildren();
      button.setAttribute('aria-expanded','false');
      return;
    }
    const {symbol,timeframe,as_of} = data.rows.find(r => r.snapshot.symbol === selectedSymbol).snapshot;
    const result = await req('/market/replay?' + new URLSearchParams({symbol,timeframe,as_of}));
    const {counts,rows} = result;
    const cell = item => '<td>' + num(item.close) + ' / ' + num(item.sma20) + '</td><td>' + badge(item) + '</td>';
    area.innerHTML = '<h3>逐期回放 · 最近 ' + rows.length + ' 期</h3>' +
      '<p>每期收盘 30 分钟后检查一次。用当前回放时点可见的更正，重算同一批次。只核对条件，不计算交易收益。</p>' +
      '<p class="tally">当时命中 ' + counts.hit + '　未命中 ' + counts.miss + '　待补证 ' +
      counts.gap + '　结果变化 ' + counts.changed + '</p>' +
      '<div class="tape-scroll" tabindex="0"><table><thead><tr><th>收盘日 · UTC</th>' +
      '<th>当时价格 / MA20</th><th>当时</th><th>重算价格 / MA20</th><th>重算</th></tr></thead><tbody>' +
      rows.slice().reverse().map(row => '<tr class="' + (row.then.state !== row.revised.state ? 'amended' : '') +
        '"><td>' + time(row.end).slice(0,10) + '</td>' + cell(row.then) + cell(row.revised) + '</tr>').join('') +
      '</tbody></table></div>';
    area.hidden = false;
    button.setAttribute('aria-expanded','true');
    area.scrollIntoView({block:'nearest'});
  }
  return Object.freeze({reset, refresh, select, replay});
})();
