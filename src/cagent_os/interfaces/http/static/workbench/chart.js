'use strict';

// Display-only. The widget lives on the provider's origin and gets no access to
// the research DOM, its session storage, task IDs, holdings or study results.
// Stored venue identifiers are stable. Provider tickers are for display only.
// Keep cross-market exceptions explicit, including the quote currency and contract.
const marketProducts = new Map();
const chartAliases = new Map();
function registerProduct(symbol, base, label, kind, unit, tv=symbol) {
  const [venue, short] = symbol.split(':');
  const meta = venue+' · '+kind+' · '+unit;
  marketProducts.set(symbol, {symbol, base, short, label, kind, meta, tv, directoryOnly:true});
  chartAliases.set(tv,symbol);
}
function watchChartSymbol(id) {
  if (typeof id !== "string") return null;
  const raw = id.trim();
  if (!raw || /[^\x00-\x7F]/.test(raw)) return null;
  const s = raw.toUpperCase();

  if (marketProducts.has(s)) return marketProducts.get(s).tv;
  if (chartAliases.has(s)) return s;
  if (s === "NYSE:SPY") return "AMEX:SPY";
  if (s === "NYSE:BRK-A") return "NYSE:BRK.A";
  if (s === "NYSE:BRK-B") return "NYSE:BRK.B";
  if (s === "OKX:BTC-USDT") return "OKX:BTCUSDT";
  if (s === "OKX:ETH-USDT") return "OKX:ETHUSDT";

  if (/^(?:NASDAQ|NYSE|AMEX):[A-Z][A-Z0-9]{0,11}(?:\.[A-Z])?$/.test(s)) return s;
  const hk = /^HKEX:([0-9]{1,5})$/.exec(s);
  if (hk && Number(hk[1])>0) return 'HKEX:'+Number(hk[1]);
  if (/^(?:TSX|TSXV|MIL|GPW|CRYPTOCAP):[A-Z][A-Z0-9]{0,11}$/.test(s)) return s;
  if (/^(?:SSE|SZSE):\d{6}$/.test(s)) return s;
  return null;
}

const marketChart = (() => {
  const panel = document.getElementById('market-chart');
  const picker = document.getElementById('chart-symbol');
  const link = document.getElementById('chart-external');
  const notice = document.getElementById('chart-notice');
  const form = document.getElementById('chart-resolve');
  const code = document.getElementById('chart-code');
  const error = document.getElementById('chart-error');
  const stage = document.getElementById('chart-stage');
  const message = document.getElementById('chart-message');
  const foot = panel.querySelector('.chart-foot');
  const equity = /^(NASDAQ|NYSE|AMEX):[A-Z][A-Z0-9]{0,5}(?:\.[A-Z])?$/;
  const spot = /^(COINBASE|BITSTAMP|KRAKEN):(BTC|ETH)USD$/;
  const okx = /^(OKX):(BTC|ETH)USDT$/;
  const supported = value => (!!window.goalDesk && !!watchChartSymbol(value)) || equity.test(value) || spot.test(value) || (window.goalDesk && okx.test(value));
  const toggle = document.getElementById('chart-toggle');
  let frame, deadline, context, onPick, primary;
  let paused = sessionStorage.getItem('desk-chart-paused') === 'yes';

  // Never infer a stock exchange from an unqualified code, or substitute a
  // perpetual, USD stablecoin pair or different venue for an explicit spot pair.
  function resolve(instrument, venue) {
    const name = String(instrument).trim().toUpperCase();
    const mapped = window.goalDesk && watchChartSymbol(name);
    if(mapped)return mapped;
    if (supported(name)) return name;
    const pair = /^(BTC|ETH)\/USD:SPOT$/.exec(name);
    if (!pair) return null;
    const market = String(venue || '').toUpperCase();
    const symbol = (market === 'SIM-SPOT' ? 'COINBASE' : market) + ':' + pair[1] + 'USD';
    return spot.test(symbol) ? symbol : null;
  }

  // Use the hosted iframe produced by TradingView's Advanced Chart embed.
  // Keep the provider's native attribution and the link beneath its chart.
  function chartURL(symbol, interval) {
    const url = new URL('https://www.tradingview-widget.com/embed-widget/advanced-chart/');
    url.searchParams.set('locale', 'zh_CN');
    url.hash = encodeURIComponent(JSON.stringify({
      symbol, interval, timezone: 'Etc/UTC',
      theme: document.documentElement.dataset.paperTheme === 'dark' ? 'dark' : 'light',
      autosize: true, width: '100%', height: '100%', style: '1',
      allow_symbol_change: false, hide_volume: false, hide_side_toolbar: window.innerWidth < 640,
      save_image: false, withdateranges: true, doNotStoreSettings: true,
      support_host: 'https://www.tradingview.com',
      utm_medium: 'widget_new', utm_campaign: 'advanced-chart',
    }));
    return url.href;
  }

  function unload() {
    clearTimeout(deadline);
    if (frame) {
      frame.onload = frame.onerror = null;
      frame.remove();
      frame = null;
    }
  }

  function status(text) {
    message.textContent = text;
    message.hidden = !text;
  }

  function permitted() {
    return window.memberDesk ? window.memberDesk.chartsEnabled : !window.goalDesk?.offline();
  }
  function load(force = false) {
    if (panel.hidden) return;
    const symbol = picker.value;
    const valid = supported(symbol);
    picker.disabled = paused;
    form.hidden = valid || paused;
    link.hidden = foot.hidden = stage.hidden = !valid || paused;
    notice.hidden = paused;
    toggle.setAttribute('aria-expanded', String(!paused));
    toggle.textContent = paused ? '展开行情' : '收起';
    if (paused) {
      unload();
      return;
    }
    error.textContent = '';
    link.removeAttribute('href');
    if (!valid) {
      notice.textContent = '请先确认交易场所和代码。选择仅用于当前外部图表，不改变本地事项。';
      unload();
      return;
    }
    const product = marketProducts.get(chartAliases.get(symbol));
    const crypto = spot.test(symbol) || okx.test(symbol);
    const instrument = product ? product.meta+' · 默认日线' : okx.test(symbol) ? 'OKX 现货 · 默认周线' : crypto ? '美元现货 · 默认周线' : '默认日线 · 行情可能延迟';
    notice.textContent = (symbol !== primary ? '手动参照 · ' : '') + instrument + ' · UTC　' +
      (crypto ? '报价与归一化记录分开，不参与核验。' : '外部行情仅供查看，不参与核验。');
    const full = new URL('https://www.tradingview.com/chart/');
    full.searchParams.set('symbol', symbol);
    link.href = full.href;
    if (!navigator.onLine || !permitted()) {
      unload();
      status('当前离线。联网后可重新加载，原有研究记录仍可使用。');
      return;
    }

    // Keep the provider's own interval, drawings and zoom on ordinary repaints.
    const url = chartURL(symbol, crypto ? 'W' : 'D');
    if (!force && frame && frame.src === url) return;
    unload();
    status('正在加载 TradingView 行情…');
    const node = document.createElement('iframe');
    node.title = 'TradingView · ' + symbol;
    node.referrerPolicy = 'no-referrer';
    node.sandbox = 'allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox';
    node.allowFullscreen = true;
    node.src = url;
    frame = node;
    const failed = () => {
      if (frame !== node) return;
      unload();
      status('图表加载超时或不可用。请重试，或在 TradingView 打开。');
    };
    node.onerror = failed;
    // load is not confirmation that quotes arrived. The native error UI and
    // retry link stay accessible even if the provider cannot display a symbol.
    node.onload = () => {
      if (frame !== node) return;
      clearTimeout(deadline);
      status('');
    };
    deadline = setTimeout(failed, 18000);
    stage.prepend(node);
  }

  function add(symbol) {
    if (!Array.from(picker.options).some(o => o.value === symbol)) {
      picker.add(new Option(symbol, symbol));
    }
  }

  function show(key, target, {choices = [], select = null, reset = false} = {}) {
    if (window.memberDesk && !permitted()) { hide(); return; }
    const same = !reset && key === context;
    const previous = picker.value;
    context = key;
    primary = target;
    onPick = select;
    panel.hidden = false;
    picker.replaceChildren();
    for (const item of choices) if (item && supported(item)) add(item);
    if (target && supported(target)) add(target);
    // A manual comparison belongs only to the current task or watchlist selection.
    if (same && previous && supported(previous)) add(previous);
    if (!same) code.value = '';
    picker.add(new Option('手动指定代码…', ''));
    picker.value = same ? previous : (target || '');
    load();
  }

  function hide() {
    unload();
    panel.hidden = true;
    context = onPick = primary = null;
    picker.replaceChildren();
    link.removeAttribute('href');
    code.value = '';
    status('');
  }

  picker.addEventListener('change', () => {
    if (onPick && picker.value && onPick(picker.value)) return;
    load();
    if (!picker.value) code.focus();
  });
  form.addEventListener('submit', event => {
    event.preventDefault();
    const symbol = code.value.trim().toUpperCase();
    if (!supported(symbol)) {
      error.textContent = '无法识别此代码。请确认交易场所、证券或美元现货交易对。';
      return;
    }
    if (!onPick || !onPick(symbol)) {
      add(symbol);
      picker.value = symbol;
      load();
    }
    picker.focus();
  });
  toggle.addEventListener('click', () => {
    paused = !paused;
    sessionStorage.setItem('desk-chart-paused', paused ? 'yes' : 'no');
    load();
  });
  document.getElementById('chart-retry').addEventListener('click', () => load(true));
  document.addEventListener('securitypolicyviolation', event => {
    if (!panel.hidden && frame && event.effectiveDirective === 'frame-src' &&
        event.blockedURI.startsWith('https://www.tradingview-widget.com')) {
      unload();
      status('当前页面阻止了外部图表。请重启本机工作台，或在 TradingView 打开。');
    }
  });
  window.addEventListener('offline', () => {
    if (!panel.hidden && !stage.hidden) {
      unload();
      status('已断网。请在恢复连接后重新加载。');
    }
  });
  window.addEventListener('online', () => load());
  window.addEventListener('pagehide', unload);
  window.addEventListener('pageshow', event => { if (event.persisted) load(); });
  new MutationObserver(() => {
    if (!panel.hidden && frame) load();
  }).observe(document.documentElement, {attributes: true, attributeFilter: ['data-paper-theme']});
  return Object.freeze({show, hide, resolve, chartURL, permitted});
})();
