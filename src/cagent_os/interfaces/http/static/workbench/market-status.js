'use strict';

// The two surfaces read the same snapshot and never infer prices from a chart.
window.marketStatus = (() => {
  const stopped = new Set(['cancelled', 'lot_closed', 'expired']);
  function instant(value) {
    if (typeof value !== 'string' || !/^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d\d:\d\d)$/.test(value)) return NaN;
    if (Number(value.slice(11,13)) > 23) return NaN;
    const date = new Date(value.slice(0, 10) + 'T00:00:00Z');
    if (!Number.isFinite(+date) || date.toISOString().slice(0, 10) !== value.slice(0, 10)) return NaN;
    return Date.parse(value);
  }

  function validQuote(symbol, q, now) {
    return !!q && q.instrument === symbol && ['ok', 'stale', 'error'].includes(q.status)
      && typeof q.source === 'string' && !!q.source.trim()
      && typeof q.currency === 'string' && !!q.currency.trim()
      && (!symbol.startsWith('OKX:') || q.currency === symbol.split('-').at(-1))
      && (!/^(NYSE|NASDAQ|AMEX):/.test(symbol) || q.currency === 'USD')
      && Number.isFinite(q.price) && q.price > 0
      && instant(q.as_of) <= instant(now);
  }

  function planState(input) {
    const {plans, active} = input;
    if (plans.length === 0) return '未设价格条件';

    const triggers = input.triggers || [];
    const pendingReviews = plans.filter((p) => {
      if (p.state === 'cancelled' || p.state === 'lot_closed') return false;
      if (p.state === 'triggered') return true;
      return triggers.some(
        (t) => t.plan_id === p.plan_id && (!t.instrument || t.instrument === p.instrument) && !t.action && !t.corrected
      );
    }).length;
    const review = pendingReviews ? `待复核 ${pendingReviews} 项 · ` : '';

    if (active.length === 0) return review + '已结束';

    const counted = label => `${review}${active.length} 个条件 · ${label}`;
    const allowed = ['watching', 'wait', 'ack', 'dismiss', 'triggered', 'pending'];
    if (input.blocked || active.some(p => !allowed.includes(p.state))) return counted('待补查');
    if (!input.checked || active.some(p => p.state === 'pending')) return counted('待检查');
    if (input.offline) return counted('离线，仅核对缓存');
    return counted('收盘监控中');
  }

  function quoteState(input) {
    const { quote, valid, offline, stamp } = input || {};
    if (!quote) return { label: "未接入行情", detail: "" };

    let label;
    if (quote.status === "error") label = "更新失败";
    else if (quote.status === "stale") label = "行情滞后";
    else if (quote.status === "pending") label = "等待首次行情";
    else if (quote.status === "ok") label = valid ? (offline ? "本地缓存" : "已收盘") : "行情待核";
    else label = "行情待核";

    if (!valid) return { label, detail: "" };

    const indicators = (quote.indicators && quote.indicators["1d"]) || {};
    const keys = ["sma20", "ema20", "rsi14", "macd"];
    const count = keys.filter((key) => Number.isFinite(indicators[key])).length;
    const parts = [quote.price + ' ' + quote.currency, stamp, quote.source, `日线指标 ${count}/4`];
    if (Array.isArray(quote.gaps) && quote.gaps.length) parts.push("历史有缺口");
    if (quote.status === "error" || quote.status === "stale") label += " · 上次收盘";
    return {
      label,
      detail: parts,
    };
  }

  function statusView({ symbol, catalog, chart, quote, plan, warning, review }) {
    const escape = e;
    const quoteInfo = quote || {};
    const quoteLabel = escape(quoteInfo.label);
    const quoteDetail = quoteInfo.detail
      ? '<span class="ms-strip__detail">' + quoteInfo.detail.map(value => '<span>' + escape(value) + '</span>').join('') + '</span>'
      : "";

    return `<section class="ms-strip" data-market-status data-symbol="${escape(symbol)}" aria-label="标的数据状态">
    <dl class="ms-strip__items">
      <div class="ms-strip__item" data-status="catalog">
        <dt class="ms-strip__label">标的</dt>
        <dd class="ms-strip__value ms-strip__symbol">${escape(symbol)}</dd>
        <dd class="ms-strip__value">${escape(catalog)}</dd>
      </div>
      <div class="ms-strip__item" data-status="chart">
        <dt class="ms-strip__label">外部图表</dt>
        <dd class="ms-strip__value">${escape(chart)}</dd>
      </div>
      <div class="ms-strip__item" data-status="quote">
        <dt class="ms-strip__label">日线行情</dt>
        <dd class="ms-strip__value"><span class="${warning?'ms-flag':''}">${quoteLabel}</span>${quoteDetail}</dd>
      </div>
      <div class="ms-strip__item" data-status="plan">
        <dt class="ms-strip__label">价格条件</dt>
        <dd class="ms-strip__value${review?' ms-flag':''}">${escape(plan)}</dd>
      </div>
    </dl>
  </section>`;
  }

  function render(input) {
    const {symbol, now, quote: q, offline, issue} = input;
    if (!symbol) return '';
    const catalog = {listed: '可搜索', reference: '仅目录', manual: '手工代码'}[input.catalog];
    const chart = {
      offline: '离线未开放', unavailable: '此入口未开放',
      unmapped: '未映射', requestable: '可尝试加载 · 或有延迟'
    }[input.chart];
    const valid = validQuote(symbol, q, now);
    const stamp = valid ? new Date(instant(q.as_of)).toISOString().slice(0,16).replace('T',' ') + ' UTC' : '';
    const quote = q && q.instrument !== symbol
      ? {label: '标的待核', detail: ''}
      : quoteState({quote:q, valid, offline, stamp});
    const cycle = instant(input.lastCycle);
    const plans = input.plans.filter(p => p.instrument === symbol);
    const active = plans.filter(p => !stopped.has(p.state));
    // A cycle predating a plan cannot demonstrate that its condition was checked.
    const blocked = !!issue || !q || q.instrument !== symbol
      || (q.status !== 'pending' && (!valid || q.status !== 'ok'))
      || active.some(p => (p.source && p.source !== q.source) || (p.currency && p.currency !== q.currency));
    const checked = valid && cycle <= instant(now) && cycle >= instant(q.as_of)
      && (q.checked_at == null || instant(q.checked_at) <= cycle)
      && active.every(p => instant(p.created_at) <= cycle);
    const plan = planState({...input, plans, active, blocked, checked});
    const review = plan.includes('待复核') || plan.includes('待补查');
    const warning = q && (q.status === 'error' || q.status === 'stale' || (q.status === 'ok' && !valid));
    return statusView({symbol, catalog, chart, quote, plan, warning, review});
  }

  return {render, validQuote};
})();
