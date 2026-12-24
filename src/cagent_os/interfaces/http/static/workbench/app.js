'use strict';

const $ = s => document.querySelector(s);
const e = v => String(v ?? '').replace(/[&<>"']/g, k => ({
  '&': '&amp;',
  '<': '&lt;',
  '>': '&gt;',
  '"': '&quot;',
  "'": '&#39;'
})[k]);
const artwork = {
  today: 'M3 4h18v17H3zM7 2v4m10-4v4M3 10h18M8 15l3 3 5-5',
  tasks: 'M3 5h6l2 2h10v13H3zM7 12h10m-10 4h7',
  watch: 'M12 3l3 6 6.5.9-4.8 4.7 1.1 6.5-5.8-3.2-5.8 3.2 1.1-6.5-4.8-4.7L9 9z',
  log: 'M3 11a9 9 0 1 1 1 5M3 5v6h6m3-4v6l3 2',
  refresh: 'M20 8a9 9 0 1 0 .4 7M20 3v6h-6',
  plus: 'M5 12h14M12 5v14',
  close: 'M6 6l12 12M18 6 6 18',
  next: 'M9 5l7 7-7 7',
  back: 'M20 12H4m7-7-7 7 7 7',
  check: 'M4 12l5 5 11-11',
  switch: 'M4 7h16l-4-4m4 14H4l4 4',
  edit: 'm5 15-1 5 5-1L21 7l-5-5zM13 5l5 5',
  snooze: 'M3 12a9 9 0 1 0 18 0 9 9 0 1 0-18 0M12 7v6l3 2',
  search: 'M4 10a6.5 6.5 0 1 0 13 0 6.5 6.5 0 1 0-13 0M15 15l6 6',
  remove: 'M4 7h16M6 7l1 14h10l1-14M9 7V3h6v4m-5 4v6m4-6v6',
  page: 'M5 3h10l4 4v14H5zM9 12h6m-6 4h4M14 3v5h5'
};

function icon(name, size = 17) {
  return '<svg width="' + size + '" height="' + size + '" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.7" stroke-linejoin="round" stroke-linecap="round" aria-hidden="true"><path d="' + artwork[name] + '"/></svg>';
}
const titles = {
  today: '今日工作台',
  tasks: '研究事项',
  watch: '自选池',
  log: '处置记录'
};
const states = {
  review: '待复核',
  gap: '待补证',
  pending: '待核验',
  waiting: '等待收盘',
  confirmed: '已确认',
  snoozed: '已延期',
  quiet: '静默',
  cancelled: '已停止'
};
const verbs = {
  confirm: '确认维持',
  snooze: '延期复核',
  opinion: '记录判断',
  reopen: '重新复核',
  request_evidence: '等待补证'
};
const evNames = {
  created: '建立事项',
  started: '开始核验',
  finished: '核验完成',
  duplicate: '重复材料已合并',
  rejected: '交付被拒绝',
  interrupted: '执行中断',
  cancelled: '已停止',
  stale: '保留旧材料，未覆盖核验结果'
};
const api = '/api/v2/research';
const dlg = $('#dialog');
const fragment = new URLSearchParams(location.hash.slice(1));
const members = window.memberDesk;
const key = members ? null : fragment.get('demo') || sessionStorage.getItem('desk-key');
if (!members && fragment.has('demo')) {
  sessionStorage.setItem('desk-key', key);
  history.replaceState(null, '', location.pathname);
}
let actor = members ? '' : sessionStorage.getItem('desk-actor') || 'a',
  token = '',
  board = null,
  detail = null,
  selected = '',
  watchInstrument = '',
  screen = 'today',
  filter = 'all',
  query = '',
  independent = false,
  mobileDetail = false;
let marketReady = false, labMode = false, watchMode = 'chart';
const isMarket = () => screen === 'watch' && watchMode === 'market' && marketReady && !board?.g1;
let showNotes = false;
const isNotebook = () => labMode && !independent && detail && showNotes &&
  (screen === 'today' || screen === 'tasks');
let busy = false,
  expiryTimer,
  toastTimer,
  pendingStrategy = null;
const uid = () => crypto.randomUUID();
const code = s => s === 'BTC/USD:spot' ? 'BTC' : s.split(':').pop();
const fmt = (s, opts = {
  month: 'short',
  day: 'numeric',
  hour: '2-digit',
  minute: '2-digit'
}) => s ? new Date(s).toLocaleString('zh-CN', {
  hour12: false,
  ...opts
}) : '尚无记录';
const pct = n => Number(n).toLocaleString('zh-CN', {
  maximumFractionDigits: 12
});
const currentUser = () => members ? members.name : key ? '研究者' + (actor === 'a' ? '甲' : '乙') : '个人空间';
const qid = t => encodeURIComponent(t.task_id);
const isBTC = t => t.kind === 'btc_weekly';
const manual = t => t.kind === 'manual';
const period = t => manual(t) ? '手动研究 · ' + t.instrument : isBTC(t) ? t.target.week_start + ' 起 · UTC 周线' : t.target.period.fiscal_quarter + ' · 非 GAAP';
const nameOf = t => manual(t) ? code(t.instrument) : isBTC(t) ? 'BTC 现货' : 'MU 美光';
const verified = t => t.last_verified?.outcome;
const check = t => t.latest_attempt?.outcome;
const tag = state => '<span class="chip ' + e(state) + '">' + e(states[state] || state) + '</span>';
const askButton = (action, text, ico = '', cls = 'btn', extra = '') => '<button type="button" class="' + cls + '" data-do="' + action + '" ' + extra + '>' + (ico ? icon(ico) : '') + e(text) + '</button>';
const attr = (k, v) => 'data-' + k + '="' + e(v) + '"';
const coin = s => '<span class="coin ' + e(code(s).toLowerCase()) + '">' + e(code(s) === 'BTC' ? '₿' : code(s).slice(0, 2)) + '</span>';

function tokenLine(t, long = false) {
  return '<span class="token">' + coin(t.instrument) + '<span class="grow cut"><b>' + e(long ? nameOf(t) : code(t.instrument)) + '</b><span class="lot">' + e(t.lot || '') + '</span>' + (long ? '<small>' + e(period(t)) + '</small>' : '') + '</span></span>';
}

function notify(value) {
  clearTimeout(toastTimer);
  const out = $('.toast');
  out.textContent = value;
  out.hidden = false;
  toastTimer = setTimeout(() => out.hidden = true, 3400);
}

async function req(path, payload) {
  const signal = members?.signal;
  if (members && (!token || !signal)) throw new DOMException('No active session', 'AbortError');
  const headers = token ? {
    Authorization: 'Bearer ' + token
  } : {};
  if (payload) headers['Content-Type'] = 'application/json';
  const options = {
    headers,
    method: payload ? 'POST' : 'GET',
    body: payload ? JSON.stringify(payload) : undefined,
    cache: 'no-store',
    ...(members ? {signal, mode: 'same-origin', credentials: 'omit', redirect: 'error'} : {})
  };
  let r, data;
  // A transport failure may happen AFTER commit. Only retry a write when
  // the service can replay its identical request_id and payload.
  for (let n = 0; n < 2; n++) {
    try {
      r = await fetch(api + path, options);
      if (members && !signal.aborted && (r.status === 401 || r.status === 403)) members.expire();
      signal?.throwIfAborted();
      data = await r.json();
      signal?.throwIfAborted();
      break;
    } catch (error) {
      signal?.throwIfAborted();
      if (n === 0 && payload?.request_id) continue;
      throw Error('连接中断，请重试当前操作或刷新查看已保存的进度。');
    }
  }
  if (!r.ok) {
    const d = data.detail;
    const msg = Array.isArray(d) ? '请检查输入格式、单位与时间。' + (d[0]?.loc?.at(-1) || '') : d;
    const err = Error(r.status === 401 ? '会话已失效，请重新打开启动链接' : msg || '读取失败');
    err.status = r.status;
    throw err;
  }
  return data;
}
let formKey = '';
const mutate = (action, fields = {}) => req('/desk/actions', {
  action,
  request_id: dlg.open ? formKey : uid(),
  ...fields
});
const command = body => req('/commands', {
  request_id: uid(),
  ...body
});

function headline(t) {
  const out = verified(t),
    price = t.latest_observation;
  if (manual(t)) return independent ? '独立研究事项' : t.target.question;
  if (independent) return isBTC(t) ? '现货周收盘记录' : '季度毛利率指引';
  if (t.status === "cancelled") return "该事项已停止";
  if (!out) return t.has_gap ? isBTC(t) ? '等待现货周收盘依据' : '缺少同口径指引' : t.queue === 'waiting' ? '等待周线收盘' : '等待首次核验';
  if (isBTC(t)) {
    if (price?.conflict) return '同一时点的报价存在分歧';
    if (out.route === 'review' && price?.still_above === false) return Number(price.value) === Number(t.threshold) ? '周收突破，最新观察回到前高' : '周收突破，随后回落至前高下方';
    if (out.route === 'review') return '周线收盘已突破前高';
    return t.last_trigger ? '更正后，周收条件已解除' : '周收未越过前高';
  }
  return out.route === 'review' ? '毛利率指引低于预设下限' : t.last_trigger ? '新指引解除原复核条件' : '毛利率指引未跌破下限';
}

function summary(t) {
  const fact = verified(t),
    price = t.latest_observation;
  if (independent) return '先根据材料独立判断，再对照原计划。';
  if (manual(t)) return '手动跟踪 · ' + (t.disposition?.note || '等待本人复核');
  if (t.status === 'interrupted') return '上次核验中断，可继续补充材料。';
  if (t.latest_attempt?.kind === 'stale') return '本次材料早于已核版本，仍沿用此前结论。';
  if (!fact) return check(t)?.reason || '已有研究问题，尚未完成核验。';
  if (isBTC(t)) return '周收 ' + fact.value + ' · ' + (price?.value ? '最新 ' + price.value : '最新观测待核') + ' · 前高 ' + t.threshold;
  return '指引中点 ' + fact.value + '% · 复核下限 ' + t.threshold + '%';
}

function watchedTasks(symbol) {
  return board.items.filter(t => board.g3 ? workspace.norm(t.instrument) === workspace.norm(symbol) : t.instrument === symbol);
}

function watchRail() {
  if (independent) return '';
  const tools = board.g3
    ? '<button type="button" data-g1="manageWatch" aria-label="在今日管理自选">管理</button>'
    : '<button aria-label="添加自选" data-do="watch">' + icon('plus') + '</button>';
  const rows = board.g3 ? board.watchlist : board.watchlist.slice(0, 6);
  return '<div class="rail-watch"><div class="side-row">我的自选' + tools + '</div>' +
    rows.map(w => {
      const count = watchedTasks(w.instrument).length;
      const symbol = attr('symbol', w.instrument);
      const repeated=rows.some(other=>other!==w&&code(other.instrument)===code(w.instrument));
      const name = '<span class="grow cut"><b>' + e(repeated?w.instrument:code(w.instrument)) + '</b><small class="cut">' + e(w.label) + '</small></span>';
      if (!board.g3) return '<button class="watch-item" data-do="instrument" ' + symbol +
        '>' + name + '<span class="num">' + (count || '—') + '</span></button>';
      return '<div class="watch-shortcuts"><button class="watch-item" data-do="hub-entity" ' +
        symbol + ' title="' + e(w.instrument) + ' · 个股研究">' + name + '</button>' +
        (count ? askButton('instrument', count, '', 'num', symbol + ' aria-label="' +
          e(w.instrument) + ' 的 ' + count + ' 个研究课题" title="查看研究课题"') : '') + '</div>';
    }).join('') + '</div>';
}

function navigation() {
  const count = board.g1 ? window.goalDesk.pending() : board.items.filter(t => ['review', 'gap', 'pending'].includes(t.queue)).length;
  const views = labMode ? {today:'今日',tasks:'研究',watch:board.g1?'策略':'看盘',log:'组合'} : titles;
  const nav = Object.entries(views).map(([k, label]) =>
    '<button class="navitem" aria-label="' + label + '" data-do="nav" data-key="' + k + '"' +
    (screen === k ? ' aria-current="page"' : '') + '>' + icon(k, 18) +
    '<span>' + label + '</span>' +
    (k === 'today' && count ? '<span class="num">' + count + '</span>' : '') + '</button>'
  ).join('');
  const watches = watchRail();
  const person = currentUser();
  const avatar = members ? person.slice(0, 1).toUpperCase() : person.slice(-1);
  const label = members ? '个人账号 · ' + e(person) : '切换研究者';
  $('#sidebar').innerHTML =
    '<div class="brand"><img src="/workbench/assets/mark.svg" alt=""><b>CagentOS</b><span>2.1</span></div>' +
    '<nav aria-label="工作视图">' + nav + '</nav>' + watches +
    '<div class="rail-bottom"><button class="account flex" data-do="account" aria-label="' + label + '">' +
    '<span class="avatar">' + e(avatar) + '</span><span class="grow">' +
    e(person) + '<small>' + (key ? '本机模拟工作区' : '个人研究工作区') +
    '</small></span>' + icon(members ? 'next' : 'switch') + '</button></div>';
  $('#top').innerHTML =
    '<div class="top-left">个人投研 <span>/</span> <b>' + views[screen] + '</b></div>' +
    '<div class="mobile mobile-name flex"><img src="/workbench/assets/mark.svg" alt="">CagentOS</div>' +
    '<div class="top-right">' + (members ? '<span class="mb-mode">本机内测 · 模拟持仓</span>' : key ? '<span class="sim">模拟数据</span>' : '') +
    '<button data-do="independent" class="switch" aria-pressed="' + independent + '">' + (members ? '暂时隐藏原判断' : '独立判断') + '<i></i></button>'  +
    '<button data-do="account" class="avatar mobile" aria-label="' + label + '">' + e(members ? avatar : person) + '</button></div>';
}

function heading() {
  const c = board.counts || {},
    ago = board.checkpoint ? Math.floor((Date.parse(board.as_of) - Date.parse(board.checkpoint)) / 86400000) : 0;
  const since = ago ? '距上次确认 ' + ago + ' 天' : board.checkpoint ? '上次确认 ' + fmt(board.checkpoint) : '首次打开工作区';
  const home = labMode && !independent;
  const subtitle = independent ? '仅查看事实与材料口径，暂时隐藏判断与处理结果。' : {
    today: since + '　·　' + c.changed + ' 项更新，' + c.gaps + (home ? ' 项待补证' : ' 项存在资料缺口') +
      (home ? ' · ' + board.day.unread.length + ' 条新材料' :
        (c.unchecked ? ' · ' + c.unchecked + ' 个自选未完成检查' : '')),
    tasks: board.g3 ? '从公司与行业出发，核对证据，留下判断和下一步。' : home ? '从一份材料、一个标的或一个未解决的问题继续研究。' : '按标的、研究问题和持仓批次接着上次做。不同批次分别保留判断。',
    watch: '共 ' + board.watchlist?.length + ' 个标的。移出自选会保留原有研究记录。',
    log: home ? (board.g4b ? '按批次管理持仓和决定。模拟回报单独核算，不改写持仓快照。' : '按交易工具与批次记录本人确认的数量。模拟买入台账单独保留。') : '每条处置绑定当时的研究版本。查看事项不会替你确认。'
  }[screen];
  let tools = askButton('reload', '刷新', 'refresh');
  if (!independent) {
    if (screen === 'today') tools += askButton('checkpoint', '标记已阅', 'check', 'btn primary');
    if (home && screen === 'log') tools += askButton('hub-position','记录持仓','plus','btn primary');
    if (home && screen === 'tasks') tools += askButton('hub-capture','收下材料','page');
    if (screen === 'tasks') tools += board.g3 ? askButton('manual','新建课题','plus','btn primary') : askButton('new', '新建事项', 'plus', 'btn primary');
    if (screen === 'watch' && !board.g3) tools += askButton('watch', '添加自选', 'plus', 'btn primary');
  }
  const views = screen === 'watch' && marketReady && !board.g1
    ? '<div class="view-switch" role="group" aria-label="自选视图">' +
      [['chart', '行情看板'], ['market', '指标核验']].map(([mode, label]) =>
        '<button type="button" data-do="view" data-key="' + mode + '" aria-pressed="' +
        (watchMode === mode) + '">' + label + '</button>').join('') + '</div>' : '';
  const title = home ? {today:'今日投研', tasks:'研究', watch:board.g1?'策略':'看盘', log:'组合'}[screen] : titles[screen];
  return '<div class="heading bar"><div><div class="flex"><h1>' + title + '</h1><span class="date">' + fmt(board.as_of || Date.now(), {
    weekday: 'long',
    month: 'short',
    day: 'numeric'
  }) + '</span></div><p>' + e(subtitle) + '</p></div><div class="actions">' + views + tools + '</div></div>';
}

function queue() {
  const all = board.items;
  if (screen === 'tasks' || independent) return all.filter(t => [t.instrument, nameOf(t), period(t), t.lot, t.task_id, headline(t)].join(' ').toLowerCase().includes(query.trim().toLowerCase()));
  if (filter === 'gap') return all.filter(t => t.has_gap && t.status !== 'cancelled');
  if (filter === 'all') return all.filter(t => ['review', 'gap', 'pending'].includes(t.queue));
  return all.filter(t => t.queue === filter);
}

function taskRow(t) {
  return '<button data-do="select" ' + attr('id', t.task_id) + ' class="task" aria-pressed="' + (selected === t.task_id) + '"><div class="bar">' + tokenLine(t) + (independent ? icon('next') : tag(t.queue)) + '</div>' + '<h3>' + e(headline(t)) + '</h3><p>' + e(independent ? period(t) + ' · ' + t.task_id.slice(0, 12) : summary(t)) + '</p></button>';
}

async function updateDue() {
  const area = $('#review-due');
  if (!labMode || independent || screen !== 'today' || !area) return;
  const {due} = await req('/notebook');
  area.innerHTML = due.length ?
    '<section class="review-due panel"><div class="bar list-head"><h2>到期复盘</h2><span class="num">' +
    due.length + ' 项</span></div>' + due.map(row => {
      const topic = board.items.find(t => t.task_id === row.task_id);
      if (!topic) return '';
      return '<button type="button" class="task" data-do="due" ' + attr('id',row.task_id) + ' ' +
        attr('version',row.card_id) + '><h3>' + e(nameOf(topic)) + ' · ' + e(topic.lot) + '</h3><p>' +
        e(row.thesis) + '</p><small>' + e(row.due) + ' UTC　·　判断 #' + row.card_id + '</small></button>';
    }).join('') + '</section>' : '';
}

function list() {
  const rows = queue(),
    c = board.counts || {},
    all = screen === 'tasks' || independent;
  const other = board.items.filter(t => !rows.includes(t) && !['review', 'gap', 'pending'].includes(t.queue));
  const tabs = [['all', '待办', (c.review || 0) + (c.pending || 0) + (c.gap || 0)], ['review', '待复核', c.review], ['gap', '待补证', c.gaps]];
  return '<section><div class="panel"><div class="bar list-head"><h2>' + (all ? '全部事项' : '今日优先') + '</h2><span class="num">' + rows.length + ' 项</span></div>' + (all ? '<label class="search">' + icon('search') + '<input type="search" id="search" aria-label="搜索事项" placeholder="搜索标的、批次或问题" value="' + e(query) + '"></label>' : '<div class="tabs">' + tabs.map(([k, n, num]) => '<button data-do="filter" data-key="' + k + '" aria-pressed="' + (filter === k) + '">' + n + ' ' + num + '</button>').join('') + '</div>') + '<div class="listbox" id="rows">' + (rows.map(taskRow).join('') || '<div class="empty"><p>' + (all ? '没有匹配的事项' : '这个分组暂无待办') + '</p></div>') + '</div></div>' + (!all && other.length ? '<details class="panel quiet-block" ' + (other.some(t => t.task_id === selected) ? 'open' : '') + '><summary>其余事项 · ' + other.length + '</summary>' + other.map(taskRow).join('') + '</details>' : '') + (board.cursor && board.items.some(t => t.task_id === board.cursor) ? '<div class="note">' + askButton('select', '继续上次 · ' + nameOf(board.items.find(t => t.task_id === board.cursor)) + ' ' + (board.lots?.[board.cursor] || ''), 'log', 'link', attr('id', board.cursor)) + '</div>' : '') + '</section>';
}

function comparison(t) {
  const out = verified(t),
    obs = t.latest_observation;
  if (!out) return '<div class="note">尚无符合目标口径的结果。可先记下判断，再补充原件。</div>';
  if (!isBTC(t) || !obs?.value || independent) {
    const second = independent ? isBTC(t) ? obs?.value : out.inputs.map(x => x.value + '%').join('–') : pct(t.threshold) + (isBTC(t) ? '' : '%');
    return '<div class="facts"><div class="metric"><small>' + (isBTC(t) ? '现货周收盘' : '非 GAAP 指引中点') + '</small><b>' + e(out.value) + (isBTC(t) ? '' : '%') + '</b></div><div class="metric"><small>' + (independent ? isBTC(t) ? '最新观察' : '披露区间' : '预设复核条件') + '</small><b>' + (!independent ? isBTC(t) ? '&gt; ' : '&lt; ' : '') + e(second || '待核对') + '</b></div></div>';
  }
  // Two observed points, no interpolated market history.
  const close = Number(out.value),
    last = Number(obs.value),
    ref = Number(t.threshold);
  const min = Math.min(close, last, ref),
    max = Math.max(close, last, ref);
  const y = n => Math.round(max === min ? 76 : 113 - (n - min) / (max - min) * 71);
  const c = y(close),
    l = y(last),
    r = y(ref);
  const point = (x, v, caption, tone) =>
    '<g class="' + tone + '"><circle cx="' + x + '" cy="' + y(v) + '" r="6"/>' +
    '<text text-anchor="middle" class="big" x="' + x + '" y="' + (y(v) - 14) + '">' +
    e(pct(v)) + '</text><text text-anchor="middle" x="' + x + '" y="147">' + caption + '</text></g>';
  return '<figure class="figure"><div class="bar caption"><span>价格对照 · 归一化</span><span>UTC 周线</span></div>' +
    '<svg viewBox="0 0 480 160" role="img" aria-label="' + e(summary(t)) + '">' +
    '<path d="M80 18V127M344 18V127" class="gridline" stroke-dasharray="3 5"/>' +
    '<path d="M10 ' + r + 'H405" class="baseline" stroke-dasharray="6 4"/>' +
    '<text x="410" y="' + (r + 4) + '" class="ref">前高 ' + e(pct(ref)) + '</text>' +
    '<path d="M80 ' + c + ' L344 ' + l + '" class="series" stroke-dasharray="4 3" fill="none"/>' +
    point(80, close, '周收盘', 'close') + point(344, last, '最新观察', last > ref ? 'current' : 'down') +
    '</svg></figure>';
}

function facts(t) {
  const last = verified(t),
    a = check(t),
    obs = t.latest_observation,
    trigger = t.last_trigger;
  let current = isBTC(t) ? obs?.conflict ? '同一观察时点存在不同价格，方向待核' : obs ? '观察值 ' + obs.value + (obs.still_above ? '，仍高于前高' : '，已不在前高上方') + ' · ' + fmt(obs.at) : '暂无已核现价，不能判断是否仍成立' : last ? last.reason : '暂无同口径数据';
  if (isBTC(t) && last && last.route === 'quiet' && trigger) current = '正式更正已解除周收条件。' + current;
  const lines = [['曾经触发', trigger ? (isBTC(t) ? '周收盘 ' + trigger.outcome.value + ' 高于前高 ' + t.threshold : '指引中点 ' + trigger.outcome.value + '% 低于 ' + t.threshold + '%') + ' · v' + trigger.revision : last ? '尚未触发' : '待取得有效材料', trigger ? 'ok' : ''], ['最新观察', current, ''], ['本次检查', t.latest_attempt?.kind === 'stale' ? '材料过旧，未覆盖已核结果' : t.status === 'interrupted' ? '执行中断，请重新核验' : t.latest_attempt?.manual_input && !a?.manual_input ? '历史手填值未对照原件，待补证' : a?.route === 'gap' ? a.code === 'wrong_instrument' && isBTC(t) ? '这次材料不是指定现货，仍需补充现货周线。' : a.reason : obs?.conflict ? '同一时点报价冲突，待补证' : a?.verification_status === 'verified' ? '结构化字段已核验 · v' + t.latest_attempt.revision : a?.reason || '尚未检查', t.has_gap ? 'bad' : '']];
  return '<dl class="status-list">' + lines.map(([k, v, cls]) => '<div class="' + cls + '"><dt>' + k + '</dt><dd>' + e(v) + '</dd></div>').join('') + '</dl>';
}

function historyPanel(t) {
  const events = t.events.slice().reverse().map(x => '<div class="entry"><div class="bar"><span>' + e(evNames[x.kind] || x.kind) + ' · #' + x.version + '</span>' + (x.kind === 'finished' || x.kind === 'duplicate' || x.kind === 'stale' ? askButton('replay', '回放核验', 'page', 'link', attr('version', x.kind === 'duplicate' ? x.delivery_version : x.version)) : '') + '</div><small>' + fmt(x.at) + (x.revision ? ' · 材料 v' + x.revision : '') + '</small></div>').join('');
  return '<section class="panel history"><details><summary>证据与版本 · ' + t.events.length + ' 条事件</summary>' + events + '</details><details><summary>个人记录 · ' + t.actions.length + ' 条</summary>' + records(t.actions) + '</details></section>';
}

function watchVenue(instrument) {
  const venues = new Set(board.items
    .filter(t => t.instrument === instrument && t.status !== 'cancelled' && t.target.venue)
    .map(t => t.target.venue.toUpperCase()));
  // Several plans may use the same pair at different venues. Never guess.
  return venues.size === 1 ? [...venues][0] : undefined;
}

function renderDetail(t) {
  if (!t) {
    marketChart.hide();
    $('#detail-head').replaceChildren();
    $('#detail-body').innerHTML = '<div class="panel empty"><h3>选择一项研究</h3><p>从左侧查看原判断、最新变化与缺口。</p></div>';
    return;
  }
  // Never interpret a free-form research question as a market identifier.
  const tracked = !manual(t) || (!independent && board.watchlist.some(w => w.instrument === t.instrument));
  const target = tracked ? marketChart.resolve(t.instrument, t.target.venue) : null;
  let actions = askButton('opinion', '记录初判', 'edit', 'btn primary');
  if (!independent) {
    const closed = ['confirmed', 'snoozed'].includes(t.queue);
    actions = t.status === 'cancelled' ? '' : (closed ? askButton('reopen', '重新复核', 'refresh', 'btn primary') : (t.queue === 'gap' || t.queue === 'pending' ? askButton('supply', '补充证据', 'plus', 'btn primary') : askButton('confirm', '确认维持', 'check', 'btn primary')) + askButton('snooze', '延期', 'snooze')) + (!['gap', 'pending'].includes(t.queue) ? askButton('supply', '补充证据', 'plus') : '') + askButton('opinion', '记录判断', 'edit', 'link');
  }
  if (manual(t) && !independent) {
    const closed = ['confirmed', 'snoozed'].includes(t.queue);
    actions = t.status === 'cancelled' ? '' : (closed ? askButton('reopen', '重新复核', 'refresh', 'btn primary') : askButton('confirm', '确认维持', 'check', 'btn primary') + askButton('snooze', '延期', 'snooze') + askButton('request_evidence', '待补证', 'page')) + askButton('opinion', '记录判断', 'edit', 'link');
  }
  const latest = t.actions?.find(a => a.action === 'opinion');
  const saved = board.day?.contexts?.[t.task_id];
  const prior = saved?.judgment || (latest ? latest.note : t.spec?.judgment);
  const desc = independent ? '以下仅展示事实。可先独立写下判断，再查看原计划。' : t.disposition?.action === 'snooze' && t.queue === 'snoozed' ? '已延期至 ' + fmt(t.disposition.until) : isBTC(t) && verified(t)?.route === 'review' ? '原条件已在周收盘时触发，后续价格变化单独记录。' : summary(t);
  $('#detail-head').innerHTML =
    '<div class="mobile mobile-back">' + askButton('back', '返回列表', 'back', 'link') + '</div>' +
    '<div class="focusbox"><div class="bar">' + tokenLine(t, true) +
    (independent ? '<span class="sim">独立判断</span>' : tag(t.queue)) +
    '</div><h2>' + e(headline(t)) + '</h2></div>';
  if (labMode && !independent) {
    $('#detail-head').insertAdjacentHTML('beforeend',
      '<div class="topic-views view-switch" role="group" aria-label="事项内容">' +
      '<button data-do="topic" data-key="facts" aria-pressed="' + !showNotes + '">行情与核验</button>' +
      '<button data-do="topic" data-key="notes" aria-pressed="' + showNotes + '">资料与判断</button></div>');
  }
  if (isNotebook()) {
    marketChart.hide();
    $('#detail-body').replaceChildren();
    return;
  }
  marketChart.show('task:' + t.task_id + ':' + target, target);
  const compare = !manual(t) && isBTC(t) && !independent && verified(t) && t.latest_observation?.value
    ? '<details class="local-comparison"><summary>查看归一化价格对照</summary>' + comparison(t) + '</details>'
    : manual(t) ? '' : comparison(t);
  $('#detail-body').innerHTML =
    '<article class="focusbox"><p class="summary"><strong>' + (key ? '模拟核验' : '本地记录') +
    '</strong>　' + e(desc) + '</p>' +
    (manual(t) ? '<div class="note">手动跟踪的课题只使用个人记录。可登记下一次复核时间或待补的证据。</div>'
      : compare + (independent ? '' : facts(t))) +
    (!independent ? '<div class="judgment"><b>' + (saved?.card_id ? '判断卡 #' + saved.card_id : latest ? '最近的个人判断' : '上次判断') + '</b><p>' + e(prior) + '</p></div>' : '') +
    (saved?.later_note ? '<div class="note">后续意见　'+e(saved.later_note)+'</div>' : '') +
    (t.last_verified && t.last_verified.version !== t.delivery_version && !independent
      ? '<div class="note bar"><span>仍沿用上次通过核验的原件 v' + t.last_verified.revision +
        '</span>' + askButton('replay', '查看依据', 'page', 'link', attr('version', t.last_verified.version)) + '</div>' : '') +
    (t.disposition?.note ? '<div class="note">' + e(verbs[t.disposition.action] + ' · ' + t.disposition.note) + '</div>' : '') +
    (actions ? '<div class="actions">' + actions + '</div>' : '') +
    (!independent && !manual(t) ? '<div class="bar fine"><span>事项版本 ' + t.version +
      (t.delivery_version ? '　·　交付版本 ' + t.delivery_version : '') + '</span>' +
      (t.delivery_version ? askButton('replay', '查原件', 'page', 'link', attr('version', t.delivery_version)) : '') + '</div>' : '') +
    '</article>' + (!independent ? historyPanel(t) : '');
}

function records(rows) {
  return rows.map(a => '<div class="entry"><div class="bar"><strong>' + e(verbs[a.action]) + '</strong>' + askButton('record', a.task_id + ' · #' + a.version, 'next', 'link', attr('id', a.task_id)) + '</div><p>' + e(a.note || '未添加备注') + '</p><small>' + fmt(a.at) + (a.until ? '　延期至 ' + fmt(a.until) : '') + '</small></div>').join('') || '<div class="empty">暂无处置记录</div>';
}

function watchTable() {
  return '<section class="panel watch-table">' + (board.watchlist.map(w => {
    const items = board.items.filter(t => t.instrument === w.instrument),
      symbol = attr('symbol', w.instrument);
    return '<div class="watch-row"><button type="button" class="token" data-do="chart" ' + symbol +
      ' aria-pressed="' + (watchInstrument === w.instrument) + '" aria-controls="market-chart">' +
      coin(w.instrument) + '<span class="grow cut"><strong>' + e(w.label) +
      '</strong><small class="cut">' + e(w.instrument) + '</small></span>' +
      '<span class="group">' + e(w.group_name) + '</span></button>' +
      '<div class="watch-actions"><div class="grow">' +
      (items.length ? askButton('instrument', items.length + ' 项研究 · 选择批次', 'next', 'link', symbol)
        : askButton('manual', '新建研究事项', 'plus', 'link', symbol)) + '</div>' +
      askButton('watch', '编辑', '', 'link', symbol) +
      askButton('unwatch', '', 'remove', 'icon-btn', symbol + ' aria-label="移出自选"') + '</div></div>';
  }).join('') || '<div class="empty"><h3>还没有自选标的</h3><p>添加一个代码和对应的观察组。</p></div>') + '</section>';
}

function renderWatch(instrument) {
  const choices = board.watchlist.map(w => ({
    instrument: w.instrument,
    symbol: marketChart.resolve(w.instrument, watchVenue(w.instrument))
  }));
  const current = choices.find(w => w.instrument === (instrument ?? watchInstrument)) || choices.find(w => w.symbol) || choices[0];
  watchInstrument = current?.instrument || '';
  $('#desk-list').innerHTML = watchTable();
  if (!current) {
    marketChart.hide();
    return;
  }
  marketChart.show('watch:' + current.instrument + ':' + current.symbol, current.symbol, {
    choices: choices.map(w => w.symbol),
    reset: instrument !== undefined,
    select(symbol) {
      const match = choices.find(w => w.symbol === symbol);
      if (!match) return false;
      renderWatch(match.instrument);
      return true;
    }
  });
}

function clearWorkspace() {
  pendingStrategy = null;
  window.executionDesk?.reset();
  window.goalDesk?.clear();
  window.goalTwo?.clear();
  window.g3Study?.clear();
  workspace.reset();
  showNotes = false;
  researchBook.reset();
  dlg.replaceChildren();
  submitForm = null;
  $('.toast').hidden = true;
  marketReview.reset();
  marketChart.hide();
  for (const id of ['view-heading', 'desk-list', 'detail-head', 'detail-body', 'record-list']) {
    document.getElementById(id).replaceChildren();
  }
}

function paint() {
  navigation();
  $('#main').className = mobileDetail ? 'mobile-detail' : 'mobile-list';
  if(board.g3)$('#chart-title').textContent='行情看板';
  $('#main').classList.toggle('watch-view', screen === 'watch');
  $('#view-heading').innerHTML = heading();
  $('#desk-layout').hidden = screen === 'log' || isMarket();
  $('#record-list').innerHTML = screen === 'log' ? '<section class="record-table panel">' + records(board.actions) + '</section>' : '';
  if (!isMarket()) marketReview.reset();
  researchBook.reset();
  if (window.goalDesk?.paint()) return;
  if (workspace.paint()) return;
  if (screen === 'watch' || screen === 'log') {
    $('#detail-head').replaceChildren();
    $('#detail-body').replaceChildren();
    if (screen === 'watch' && !isMarket()) renderWatch();
    else {
      $('#desk-list').replaceChildren();
      marketChart.hide();
    }
    return;
  }
  $('#desk-list').innerHTML = '<div id="review-due"></div>' + list();
  renderDetail(detail);
  workspace.related(detail);
}

async function paintTopic() {
  paint();
  if (isNotebook()) await researchBook.show(detail);
  await updateDue();
}

async function openTask(id, remember = true) {
  if (remember) await mutate('resume', {
    task_id: id
  });
  selected = id;
  detail = await req('/desk/' + encodeURIComponent(id) + (independent ? '?independent=true' : ''));
  if (remember) board.cursor = id;
  mobileDetail = true;
  await paintTopic();
  window.scrollTo(0, 0);
}

async function refresh(keep = true, strategyEntry) {
  clearTimeout(expiryTimer);
  board = await req(independent ? '/desk?independent=true' : labMode ? '/daily' : '/desk');
  if (screen === 'watch' && board?.g2) await window.goalTwo?.validationSync?.(strategyEntry);
  if (screen === 'log' && board.g4b) {
    window.goalDesk?.prepareOwner();
    await window.executionDesk?.sync();
  }
  if (!keep) selected = board.cursor || '';
  if (!board.items.some(x => x.task_id === selected)) selected = queue()[0]?.task_id || '';
  detail = selected ? await req('/desk/' + encodeURIComponent(selected) + (independent ? '?independent=true' : '')) : null;
  $('#start').hidden = true;
  $('#app').hidden = false;
  await paintTopic();
  if (isMarket()) await marketReview.refresh();
  const until = board.items.filter(t => t.queue === 'snoozed').map(t => Date.parse(t.disposition.until));
  if (labMode && screen === 'today' && !independent) {
    const midnight = new Date();
    midnight.setUTCHours(24,0,0,0);
    until.push(midnight.getTime());
  }
  if (members && board.g2?.runtime && ['today','watch'].includes(screen) &&
      ['brief','strategy'].some(k=>board.g2.runtime[k]?.status==='preparing'&&!board.g2.runtime[k].available)) {
    until.push(Date.now()+2500);
  }
  if (until.length) expiryTimer = setTimeout(reloadWhenFree, Math.max(500, Math.min(86400000, Math.min(...until) - Date.now() + 500)));
}

function reloadWhenFree() {
  if (dlg.open || busy) {
    expiryTimer = setTimeout(reloadWhenFree, 1500);
    return;
  }
  run(() => refresh());
}

async function enter(person, bearer) {
  watchInstrument = '';
  marketReady = labMode = false;
  watchMode = 'chart';
  clearTimeout(expiryTimer);
  token = '';
  board = null;
  detail = null;
  selected = '';
  query = '';
  filter = 'all';
  screen = 'today';
  mobileDetail = false;
  independent = false;
  $('#app').hidden = true;
  clearWorkspace();
  $('#sidebar').replaceChildren();
  $('#top').replaceChildren();
  $('#start').hidden = false;
  if (members) {
    const session = await members.resume(bearer);
    if (!session) return;
    token = session.token;
    actor = session.user.id;
    labMode = true;
    const strategyTab = strategyShortcut();
    if (strategyTab && window.goalTwo) {
      screen = 'watch';
      window.goalTwo.enterStrategy?.(strategyTab);
    }
  } else if (key) {
    const strategyTab = strategyShortcut();
    const session = await req('/demo/session', {
      actor: person,
      key
    });
    token = session.token;
    if (session.decision_demo) screen = 'log';
    if (session.validation_demo || (session.lab && strategyTab && window.goalTwo)) {
      screen = 'watch';
      window.goalTwo?.enterStrategy?.(strategyTab || 'validation');
    }
    actor = session.actor;
    marketReady = session.market === true;
    labMode = session.lab === true;
    if (labMode && marketReady) {
      watchMode = 'market';
    }
    sessionStorage.setItem('desk-actor', actor);
  } else {
    if (!bearer) throw Error('请在本机研究服务中提供有效的个人会话令牌。');
    token = bearer;
  }
  if (labMode && window.goalDesk) await Promise.all([loadIssuerDirectory(),loadPairDirectory(),loadProducts()]);
  await refresh(false);
  const landing = members?.restoreChart();
  if (landing && board.g3) {
    if (landing.view === 'research') await workspace.action('hub-entity', landing);
    else {
      goalDesk.openWatch(landing.symbol);
      paint();
    }
  }
}

function startPage(msg) {
  if (members) {
    members.clear();
    dlg.close();
    actor = query = formKey = '';
    mobileDetail = labMode = independent = false;
    screen = 'today';
    filter = 'all';
    clearTimeout(toastTimer);
    $('.toast').textContent = '';
    $('#brief-zone')?.replaceChildren();
  }
  clearTimeout(expiryTimer);
  token = selected = watchInstrument = '';
  board = detail = null;
  $('#sidebar').replaceChildren();
  $('#top').replaceChildren();
  clearWorkspace();
  $('#app').hidden = true;
  $('#start').hidden = false;
  if (members) return members.show(msg);
  $('#start').innerHTML = '<img src="/workbench/assets/mark.svg" alt=""><h2>CagentOS 个人投研</h2><p>' + e(msg) + '</p>' + (key ? '<p>服务仍在运行时按 ⌘R 重新进入。若已停止，请重新双击本机启动器。</p>' : '<form id="login"><label>研究服务会话令牌<input type="password" required autocomplete="off" name="token"></label><button class="btn primary">进入工作台</button></form>');
}

async function run(fn) {
  if (busy) return;
  busy = true;
  document.body.setAttribute('aria-busy', 'true');
  try {
    await fn();
  } catch (error) {
    if (members && error.name === 'AbortError') return;
    if (!board || error.status === 401 || (members && $('#app').hidden)) {
      token = '';
      dlg.close();
      startPage(error.message);
    } else if (dlg.open && dlg.querySelector('.warning')) dlg.querySelector('.warning').textContent = error.message;else notify(error.message);
  } finally {
    busy = false;
    document.body.removeAttribute('aria-busy');
    followStrategyLink();
  }
}
const field = (title, key, value = '', type = 'text', attrs = 'required') => '<label>' + title + '<input name="' + key + '" type="' + type + '" value="' + e(value) + '" ' + attrs + '></label>';
const note = (label, required = false) => '<label>' + label + '<textarea name="note" maxlength="500" ' + (required ? 'required' : '') + ' placeholder="写下你的依据和下一步要等什么"></textarea></label>';
const duo = (a, b) => '<div class="fields">' + a + b + '</div>';
const dateLocal = ms => {
  const d = new Date(ms);
  return new Date(+d - d.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};
let submitForm = null;

function modal(title, html, button, submit) {
  formKey = uid();
  submitForm = submit;
  dlg.innerHTML = '<div class="bar"><h2 id="dialog-label">' + e(title) + '</h2>' + askButton('close', '', 'close', 'icon-btn', 'aria-label="关闭"') + '</div><form id="action-form">' + html + '<div class="warning" role="alert"></div><div class="actions">' + askButton('close', button ? '取消' : '关闭') + (button ? '<button type="submit" class="btn primary">' + e(button) + '</button>' : '') + '</div></form>';
  dlg.setAttribute('aria-labelledby', 'dialog-label');
  dlg.showModal();
}

function decision(action) {
  const t = detail;
  const intro = {
    confirm: '保留本次判断。后续正式更正仍会重新检查，已有的证据缺口继续可见。',
    opinion: independent ? '只保存你的独立意见，不改变条件或提醒。' : '新判断将单独留存，原话和核验记录仍可回查。',
    snooze: '在设定时间重新进入待办。新证据改变了触发条件时，会提前重开。',
    reopen: '让这项研究回到待办，保留此前所有处置。',
    request_evidence: '留下要补的具体原件或字段。补到材料后再核验。'
  };
  const isDelay = action === 'snooze';
  modal(verbs[action], '<p class="tip">' + intro[action] + '</p>' + (isDelay ? field('复核时间 · 本地时区', 'until', dateLocal(Date.now() + 86400000), 'datetime-local') : '') + note(action === 'opinion' ? '我的判断' : '备注（选填）', action === 'opinion'), isDelay ? '确认延期' : '保存', async data => {
    if (action === 'opinion' && !data.note.trim()) throw Error('请写下你的判断。');
    if (isDelay && Date.parse(data.until) <= Date.now()) throw Error('请选择未来时间。');
    await mutate(action, {
      task_id: t.task_id,
      expected_version: t.version,
      note: data.note,
      ...(isDelay ? {
        until: new Date(data.until).toISOString()
      } : {})
    });
    dlg.close();
    await refresh();
    notify('已保存 · ' + verbs[action]);
  });
}

// The index contains only public identifiers. No search terms leave this page.
let demoDirectory = false;
let issuerLoad, issuerNames = new Map(), issuerDate = '';
function loadIssuerDirectory() {
  return issuerLoad ||= fetch('/workbench/assets/issuer-index.json', {
    credentials: 'omit', mode: 'same-origin', redirect: 'error', cache: 'no-cache',
    signal: AbortSignal.timeout(3000)
  }).then(async response => {
    if (!response.ok) throw Error('directory unavailable');
    const index = await response.json();
    if (index.schema !== 1 || !Array.isArray(index.rows) || index.rows.length > 50000 ||
        !/^\d{4}-\d{2}-\d{2}T/.test(index.retrieved)) throw Error('invalid directory');
    const entries = new Map();
    for (const [id,title,cik] of index.rows) {
      if (!/^(?:NASDAQ|NYSE):[A-Z][A-Z0-9.-]{0,11}$/.test(id) ||
          typeof title !== 'string' || !title.trim() || title.length>200 ||
          !Number.isSafeInteger(cik) || cik<1 || entries.has(id)) throw Error('invalid row');
      entries.set(id,title);
    }
    if(index.demo===true)demoDirectory=true;
    issuerNames=entries;
    issuerDate=index.retrieved.slice(0,10);
  }).catch(()=>{ issuerNames = new Map(); issuerDate=''; });
}

let pairLoad, pairDate = '';
function loadPairDirectory() {
  return pairLoad ||= fetch('/workbench/assets/pair-index.json', {
    credentials:'omit', mode:'same-origin', redirect:'error', cache:'no-cache',
    signal:AbortSignal.timeout(3000)
  }).then(async response => {
    if (!response.ok) throw Error('pair directory unavailable');
    const index=await response.json();
    if (index.schema!==1 || (index.source!=='Binance exchangeInfo' && !(index.demo===true && index.source==='demo')) ||
        !Array.isArray(index.rows) || !index.rows.length || index.rows.length>50000 ||
        !/^\d{4}-\d{2}-\d{2}T/.test(index.retrieved)) throw Error('invalid directory');
    const seen = new Set();
    for (const [symbol, base, unit] of index.rows) {
      if (typeof base!=='string' || !/^[A-Z0-9]{1,32}$/.test(base) || !['USDT','USDC'].includes(unit) ||
          symbol!=='BINANCE:'+base+unit || seen.has(symbol)) throw Error('invalid pair');
      seen.add(symbol);
    }
    for (const [symbol, base, unit] of index.rows) {
      registerProduct(symbol,base,base+' / '+unit,'现货',unit);
    }
    if(index.demo===true)demoDirectory=true;
    pairDate=index.retrieved.slice(0,10);
  }).catch(()=>{pairDate='';});
}

// Catalog refreshes replace only public reference data, never saved positions
// or research keys. Reject unsolicited provider changes before enabling a chart.
let productLoad;
const productSources=new Map();
function loadProducts() {
  return productLoad ||= fetch('/workbench/assets/product-index.json',{
    credentials:'omit', mode:'same-origin', redirect:'error', cache:'no-cache',
    signal:AbortSignal.timeout(3000)
  }).then(async response=>{
    if(!response.ok)throw Error('directory unavailable');
    const index=await response.json();
    if(index.schema!==1)return;
    const sources={okxspot:'OKX',okxswap:'OKX',binperp:'Binance',currency:'Coinbase',CT:'OpenFIGI',PW:'OpenFIGI',IM:'OpenFIGI'};
    for(const [key,source] of Object.entries(sources)){
      const batch=index.sources?.[key];
      if(batch?.source!==key || !/^\d{4}-\d{2}-\d{2}T/.test(batch.retrieved) ||
        !Array.isArray(batch.rows) || !batch.rows.length || batch.rows.length>10000)continue;
      const rows=batch.rows.map(row=>parseProduct(key,row));
      if(!rows.every(Boolean) || new Set(rows.map(r=>r[0])).size!==rows.length)continue;
      for(const row of rows)registerProduct(...row);
      if(batch.demo===true)demoDirectory=true;
      productSources.set(key,{source,date:batch.retrieved.slice(0,10)});
    }
  }).catch(()=>{ /* The remaining public and personal catalogs still work. */ });
}

function parseProduct(key,row){
  if(!Array.isArray(row)||!row.every(x=>typeof x==='string'))return null;
  const [symbol,base,unit,family,tv,name]=row;
  if(!/^[A-Z0-9]{1,32}$/.test(base))return null;
  if(['CT','PW','IM'].includes(key)){
    const [venue,ticker]=symbol.split(':');
    if(!name||name.length>300||family!=='STOCK'||symbol!==tv||symbol!==venue+':'+base||
      ticker!==base||({IM:'MIL',PW:'GPW',CT:'TSX'})[key]!==venue||({MIL:'EUR',GPW:'PLN',TSX:'CAD'})[venue]!==unit)return null;
    return [symbol,base,name,'股票',unit,tv];
  }
  const swap=key==='okxswap'||key==='binperp';
  if(family!==(swap?'SWAP':'SPOT'))return null;
  if(key==='currency'?unit!=='USD':!['USDT','USDC'].includes(unit))return null;
  const okx=key.startsWith('okx');
  const venue=okx?'OKX':key==='currency'?'COINBASE':'BINANCE';
  if(tv!==venue+':'+base+unit+(swap?'.P':''))return null;
  if(symbol!==(okx?venue+':'+base+'-'+unit+(swap?'-SWAP':''):tv))return null;
  return [symbol,base,base+' / '+unit,swap?'永续合约':'现货',unit,tv];
}

const WATCH_CATALOG = [
  ['NASDAQ:MU', 'MU', '美光科技 Micron', 'NASDAQ · 股票 · USD', 'Micron Technology'],
  ['NASDAQ:NVDA', 'NVDA', '英伟达 NVIDIA', 'NASDAQ · 股票 · USD', '英伟达'],
  ['NASDAQ:AMD', 'AMD', '超威半导体 AMD', 'NASDAQ · 股票 · USD', '超威'],
  ['NASDAQ:QQQ', 'QQQ', '纳指100 ETF QQQ', 'NASDAQ · ETF · USD', ''],
  ['NASDAQ:SOXX', 'SOXX', '半导体 ETF SOXX', 'NASDAQ · ETF · USD', ''],
  ['NYSE:SPY', 'SPY', '标普500 ETF SPY', 'NYSE · ETF · USD', ''],
  ['OKX:BTC-USDT', 'BTC-USDT', '比特币 USDT 现货', 'OKX · 现货 · USDT', '比特币'],
  ['OKX:ETH-USDT', 'ETH-USDT', '以太坊 USDT 现货', 'OKX · 现货 · USDT', '以太坊'],
  ['NASDAQ:AAPL', 'AAPL', '苹果', 'NASDAQ · 股票 · USD', 'Apple', true],
  ['NASDAQ:MSFT', 'MSFT', '微软', 'NASDAQ · 股票 · USD', 'Microsoft', true],
  ['NASDAQ:TSLA', 'TSLA', '特斯拉', 'NASDAQ · 股票 · USD', 'Tesla', true],
  ['NASDAQ:AVGO', 'AVGO', '博通', 'NASDAQ · 股票 · USD', 'Broadcom', true]
];
const WATCH_CODE_RE = /^(?!CASH:)[A-Z0-9][A-Z0-9._-]*:[A-Z0-9][A-Z0-9._/-]*$/i;

// Project the current authenticated board; no fetching, timers or stored status.
function instrumentStatus(symbol, view, studyTarget = null) {
  if (!symbol || !board?.g1 || !window.marketStatus) return '';
  const g = board.g1;
  const item = WATCH_CATALOG.find(([id]) => id === symbol);
  const catalog = item ? (item[5] ? 'reference' : 'listed') : issuerNames.has(symbol)||marketProducts.has(symbol) ? 'reference' : 'manual';
  const offline = !!(window.memberDesk || g.offline || !navigator.onLine);
  const covered = Object.hasOwn(g.quotes, symbol) && !!g.quotes[symbol];
  const target = view === 'research' ? studyTarget : marketChart.resolve(symbol);
  const chart = !marketChart.permitted() || !navigator.onLine ? 'offline' : target ? 'requestable'
    : view === 'today' && !covered ? 'unavailable' : 'unmapped';
  const status = window.marketStatus.render({
    symbol, catalog, chart, offline, now: board.as_of,
    quote: covered ? g.quotes[symbol] : null,
    plans: g.plan.plans, triggers: g.plan.triggers,
    issue: !!g.issue, lastCycle: g.last_cycle
  });
  if (!members || !board.g3 || (!target && !members.chartsEnabled)) return status;
  const active = members.chartsEnabled;
  return '<div class="tv-status">'+status+'<button type="button" class="link" data-tv="'+
    (active?'disable':'enable')+'" data-view="'+view+'" data-symbol="'+e(symbol)+'">'+
    (active?'关闭外部图表':'启用 TradingView')+'</button></div>';
}

function chartConsent(button) {
  if (!members || !board?.g3 || independent) return;
  if (button.dataset.tv === 'disable') return members.stopCharts();
  const {view,symbol} = button.dataset;
  const code = marketChart.resolve(symbol);
  if (!code) return;
  modal('启用 TradingView？',
    '<p>将打开 <strong>'+e(code)+'</strong> 的外部图表。</p>'+
    '<p class="tip">本页切换标的时，TradingView 会收到图表代码、周期和网络地址。不会发送你的账号、分组、持仓或判断。行情可能延迟，不用于计算指标或触发提醒。</p>'+
    '<p class="tip">确认后重新载入本页。再次刷新、退出登录或关闭外部图表后，需重新启用。</p>',
    '确认启用', () => members.requestChart(view,symbol));
}

// Keep network-dependent labels current without requesting a quote or opening a chart.
function refreshInstrumentStatus() {
  const root = document.querySelector('[data-market-status]');
  if (!root || !board?.g1 || independent) return;
  const key = root.dataset.symbol;
  const research = root.closest('.r-mast');
  const target = research && marketChart.resolve(key, watchVenue(key));
  (root.closest('.tv-status') || root).outerHTML = instrumentStatus(key, research ? 'research' : 'today', target);
}
window.addEventListener('offline', refreshInstrumentStatus);
window.addEventListener('online', refreshInstrumentStatus);

function productOrder(item){
  return ({'股票':0,'现货':10,'永续合约':20}[item.kind]??30)
    + (item.meta.endsWith('USDC')?4:0)
    + ({OKX:0,BINANCE:1,COINBASE:2}[item.symbol.split(':')[0]]??3);
}

function watchCatalog(extra = []) {
  const map = new Map();
  const add = (symbol, short, label, meta, terms, directoryOnly) => {
    const raw = workspace.norm(symbol);
    if (!raw || raw.startsWith('CASH:')) return null;
    const key = raw.toUpperCase();
    const existing = map.get(key);
    if (existing) {
      [short, label, ...(terms || [])].forEach(t => {
        const v = String(t || '').trim();
        if (v && v.toUpperCase() !== key && !existing.terms.includes(v)) existing.terms.push(v);
      });
      return existing;
    }
    const item = {
      symbol: raw,
      short: short || (raw.endsWith(':spot') ? raw : raw.split(':').pop()),
      label: String(label || raw).trim(),
      meta: String(meta || raw.split(':')[0]).trim(),
      terms: [short, label, ...(terms || [])].map(t => String(t || '').trim()).filter(t => t && t.toUpperCase() !== key),
      directoryOnly: !!directoryOnly
    };
    map.set(key, item);
    return item;
  };
  WATCH_CATALOG.forEach(([symbol, short, label, meta, alt, dirOnly]) => {
    const item=add(symbol, short, label, meta, [alt], dirOnly === true);
    item.kind=meta.split(' · ')[1];
    if(symbol.startsWith('OKX:')){
      item.base=short.split('-')[0];
      item.tv=marketChart.resolve(symbol);
    }
  });
  for (const [symbol, title] of issuerNames) {
    const [venue,short]=symbol.split(':');
    const item=add(symbol,short,title,venue+' · 证券 · USD',[title],true);
    item.kind ||= '证券';
  }
  for(const product of [...marketProducts.values()].sort((a,b)=>productOrder(a)-productOrder(b))){
    const {symbol,short,label,meta,base,tv,kind}=product;
    const item=add(symbol,short,label,meta,[base,tv],true);
    if(item)Object.assign(item,{base,tv,kind});
  }
  if (Array.isArray(board.watchlist)) {
    board.watchlist.forEach(w => {
      const symbol = String(w?.instrument || '').trim();
      if (!WATCH_CODE_RE.test(symbol)) return;
      add(symbol, null, String(w.label || '').trim(), null, null, false);
    });
  }
  (Array.isArray(extra) ? extra : []).forEach(x => {
    const symbol = String(x?.symbol || '').trim();
    // Keep legacy research keys (including BTC/USD:spot) visible only in Research.
    if (!symbol) return;
    add(symbol, null, String(x.label || '').trim(), null, Array.isArray(x.aliases) ? x.aliases : [], false);
  });
  return [...map.values()];
}

function productMatches(row, q) {
  if (!row || typeof q !== "string") return false;
  const needle = q.trim().toLowerCase();
  if (!needle) return false;
  const values = [row.short, row.base, row.symbol, row.tv];
  if (typeof row.tv === "string") {
    const colon = row.tv.indexOf(":");
    if (colon !== -1) values.push(row.tv.slice(colon + 1));
  }
  return values.some((value) =>
    typeof value === "string" && value.trim().toLowerCase() === needle
  );
}

function watchMatches(catalog, query) {
  const norm = v => String(v ?? '').trim().toLowerCase();
  const q = norm(query);
  if (!q || q.startsWith('cash:')) return [];
  if (!Array.isArray(catalog)) return [];
  const full = catalog.find(r=>norm(r.symbol)===q);
  if (full) return [full];
  const exact = catalog.filter(r=>productMatches(r,q));
  if (exact.length) return exact;
  const rows = catalog.map((item, index) => {
    const symbol = norm(item && item.symbol);
    const short = norm(item && item.short);
    const label = norm(item && item.label);
    const terms = Array.isArray(item && item.terms) ? item.terms.map(norm) : [];
    const venue = symbol.includes(':') ? symbol.split(':')[0] : '';
    return { item, index, symbol, short, label, terms, venue };
  });
  if (q.includes(':')) {
    const venue = q.slice(0, q.indexOf(':'));
    return rows.filter(r => r.venue === venue && r.symbol.startsWith(q)).map(r => r.item);
  }
  if (rows.some(r => r.venue === q)) {
    return rows.filter(r => r.venue === q).map(r => r.item);
  }
  const wordPrefix = new RegExp('(?:^|[^\\p{L}\\p{N}])' + q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'), 'u');
  const matches = [];
  for (const r of rows) {
    const names = [r.label, ...r.terms];
    const rank = r.short.startsWith(q) ? 0
      : r.label === q ? 1
      : names.some(t => wordPrefix.test(t)) ? 2
      : names.some(t => t.includes(q)) ? 3 : -1;
    if (rank >= 0) matches.push({ r, rank });
  }
  matches.sort((a, b) => a.rank - b.rank || a.r.index - b.r.index);
  return matches.map(m => m.r.item);
}

function watchSelection(raw, catalog, rows) {
  const text = String(raw ?? "").trim();
  let instrument;
  if (WATCH_CODE_RE.test(text)) {
    const full = workspace.norm(text);
    instrument = catalog.find(item=>item.symbol===full)?.symbol ||
      catalog.find(item=>item.tv===full)?.symbol || full;
  } else {
    const matches = watchMatches(catalog, text) || [];
    const exact = matches.filter(
      item => productMatches(item,text)
    );
    if (matches.length !== 1 || exact.length !== 1 || !exact[0].symbol) {
      throw new Error("请从候选中选择唯一匹配的标的");
    }
    instrument = exact[0].symbol;
  }
  const key = String(instrument).toLowerCase();
  if (rows.some((row) => String(row.instrument ?? "").toLowerCase() === key)) {
    throw new Error("该标的已在自选列表中");
  }
  const entry = catalog.find((item) => item && item.symbol === instrument);
  const label = Array.from(entry?.label || instrument).slice(0, 64).join('');
  return { instrument, label };
}

// Unknown symbols are explicit manual choices. A partial prefix is never a listing.
function venueChoices(query) {
  const code=query.trim().toUpperCase();
  const venues=/^[A-Z][A-Z0-9.-]{0,11}$/.test(code)?['NASDAQ','NYSE','AMEX']:
    /^\d{6}$/.test(code)?['SSE','SZSE']:/^\d{1,5}$/.test(code)?['HKEX']:[];
  return venues.map(venue=>({symbol:venue+':'+code,short:code,label:'指定 '+venue+' 市场',meta:'手动指定 · 未核实',manual:true}));
}

function watchForm(symbol, label, group) {
  const old = board.watchlist.find(w => w.instrument === symbol);
  const adding = !!board.g3 && !old;
  const enhance = adding && !symbol;
  const groups = board.g3 ? '<datalist id="watch-groups">' +
    [...new Set(board.watchlist.map(w => w.group_name))].map(g => '<option value="' + e(g) + '"></option>').join('') +
    '</datalist>' : '';
  const short = board.g3 ? 'required maxlength="64"' : 'required';
  const attrs = 'required maxlength="96" ' + (old || (board.g3 && symbol) ? 'readonly' : '') +
    (enhance ? ' placeholder="例如 pltr、MU 或 美光" autocapitalize="characters" spellcheck="false" autocomplete="off" role="combobox" aria-autocomplete="list" aria-expanded="false" aria-controls="watch-options" aria-haspopup="listbox"' : '');
  const groupField = field('分组', 'group_name', old?.group_name || group || '我的自选', 'text', short + (groups ? ' list="watch-groups"' : ''));
  const catalog = adding ? watchCatalog() : [];
  const selected = adding && symbol ? catalog.find(it=>it.symbol===symbol)?.label||label||symbol : '';
  const tip = adding ? (selected ? e(selected) : '输入 Ticker 或公司名，多个市场有同名代码时请选择一项。') :
    old ? '可修改个人别名和分组，代码保持不变。' : '建议使用带市场的代码，如 NASDAQ:MU。';
  modal(old ? '编辑自选' : '添加自选',
    '<p class="tip">' + tip + '</p>' +
    field(adding ? 'Ticker' : '交易工具', 'instrument', symbol || '', 'text', attrs) +
    (enhance ? '<div class="watch-filters" role="group" aria-label="品种筛选" hidden></div><div class="watch-combo" id="watch-options" role="listbox" aria-label="交易工具候选" hidden></div>' : '') +
    (adding ? groupField : duo(field(old?'个人别名':'名称','label',old?.label||label||'','text',short),groupField)) +
    groups, '保存自选', async data => {
    data.instrument = data.instrument.trim();
    if (adding) {
      if (symbol) {
        data.instrument=workspace.norm(symbol);
        data.label=Array.from(selected).slice(0,64).join('');
      } else {
        Object.assign(data,watchSelection(data.instrument,catalog,board.watchlist));
      }
    }
    if (board.g3) {
      data.label = data.label.trim();
      data.group_name = data.group_name.trim();
      if (!data.label || !data.group_name) throw Error('请填写分组和有效标的。');
    }
    if (!old && board.watchlist.some(w => w.instrument.toUpperCase() === data.instrument.toUpperCase())) throw Error('已添加该代码，请使用编辑。');
    await mutate('watch', data);
    dlg.close();
    if (adding && screen==='today') goalDesk.openWatch(data.instrument, data.group_name);
    await refresh();
    notify('自选池已更新');
  });
  if (enhance) watchBind(catalog);
}

function watchOption(it) {
  const code=it.tv ? it.tv.split(':').pop() : it.short;
  return '<span class="watch-code">'+e(code)+'</span>'+
    '<span class="watch-label">'+e(it.label)+'</span>'+
    '<span class="watch-meta">'+e(it.meta)+(it.directoryOnly&&!it.base?'<br>仅目录 · 未接入行情':'')+'</span>';
}

function watchBind(catalog) {
  const form = dlg.querySelector('#action-form');
  const input = form.querySelector('input[name="instrument"]');
  const box = form.querySelector('#watch-options');
  const filters=form.querySelector('.watch-filters');
  let items = [], found = [], active = -1, composing = false;
  const hint = document.createElement('small');
  hint.className = 'watch-hint';
  hint.setAttribute('role', 'status');
  hint.hidden = true;
  box.parentNode.insertBefore(hint, box);
  const info = document.createElement('small');
  info.className = 'watch-source';
  const names=[...new Set([...productSources.values()].map(it=>it.source))];
  if (pairDate&&!names.includes('Binance'))names.push('Binance');
  if (issuerDate)names.unshift('SEC');
  info.textContent=demoDirectory?'本机含离线演练代码，仅供测试，非完整交易所目录。':'代码参考　'+(names.join(' · ')||'公共目录暂不可用');
  info.title=['SEC '+(issuerDate||'未加载'),'Binance 现货 '+(pairDate||'未加载'),
    ...Array.from(productSources,([k,v])=>k+' '+v.date)].join(' / ');
  if(demoDirectory)info.removeAttribute('title');
  form.querySelector('.actions').before(info);

  const close = () => {
    items = [];
    filters.hidden = true;
    active = -1;
    box.innerHTML = '';
    box.hidden = true;
    input.setAttribute('aria-expanded', 'false');
    input.removeAttribute('aria-activedescendant');
    hint.hidden = true;
  };

  const paint = () => {
    box.innerHTML = items.map((it, i) =>
      '<button type="button" class="watch-option" role="option" id="watch-opt-' + i + '" data-symbol="' + e(it.symbol) + '" aria-selected="' + (i === active) + '" tabindex="-1">' +
        watchOption(it) +
      '</button>'
    ).join('');
    box.hidden = !items.length;
    const q=input.value.trim();
    const manual=items[0]?.manual;
    hint.hidden=!q || (!manual && items.length>0);
    hint.textContent = manual ? '请选择交易市场。以下选项尚未核实。' :
      WATCH_CODE_RE.test(q) ? '可以直接保存此完整代码，市场和品种尚未核实。' : '没有匹配项，请输入 Ticker 或完整代码。';
    input.setAttribute('aria-expanded', items.length ? 'true' : 'false');
    if (active >= 0) {
      input.setAttribute('aria-activedescendant', 'watch-opt-' + active);
      box.querySelector('#watch-opt-' + active)?.scrollIntoView({ block: 'nearest' });
    } else {
      input.removeAttribute('aria-activedescendant');
    }
  };

  const search = () => {
    if(composing)return;
    const q = input.value;
    const matches=watchMatches(catalog,q);
    found=matches.length ? matches.slice(0,40) : venueChoices(q);
    const kinds=[...new Set(found.map(it=>it.kind).filter(Boolean))];
    filters.hidden=kinds.length<2;
    filters.innerHTML=filters.hidden?'':['全部',...kinds].map((kind,i)=>
      '<button type="button" data-kind="'+e(kind)+'" aria-pressed="'+(i===0)+'">'+e(kind)+'</button>').join('');
    showKind('全部');
  };
  function showKind(kind) {
    items=(kind==='全部'?found:found.filter(it=>it.kind===kind)).slice(0,16);
    active=-1;
    paint();
    box.scrollTop=0;
  }
  filters.addEventListener('click',ev=>{
    const btn=ev.target.closest('button[data-kind]');
    if(!btn)return;
    for(const b of filters.children)b.setAttribute('aria-pressed',String(b===btn));
    showKind(btn.dataset.kind);
    input.focus({preventScroll:true});
  });

  const choose = it => {
    input.value=it.symbol;
    close();
    input.focus();
    hint.textContent=it.manual ? '手动指定 · '+it.symbol+' · 未核实' : it.label+' · '+it.meta;
    hint.hidden=false;
  };

  input.addEventListener('input',search);
  input.addEventListener('compositionstart',()=>{composing=true;});
  input.addEventListener('compositionend',()=>{composing=false;search();});
  input.addEventListener('keydown', ev => {
    if (composing || ev.isComposing) return;
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') {
      if (!items.length) return;
      ev.preventDefault();
      active = ev.key === 'ArrowDown' ? (active + 1) % items.length : (active <= 0 ? items.length - 1 : active - 1);
      paint();
    } else if (ev.key === 'Enter') {
      if (active >= 0 && items[active]) {
        ev.preventDefault();
        choose(items[active]);
      } else if (items.length === 1 && !items[0].manual) {
        ev.preventDefault();
        // A typed full code may be valid even when a longer ticker shares its prefix.
        const typed = input.value.trim();
        if (!WATCH_CODE_RE.test(typed) || workspace.norm(typed) === items[0].symbol) choose(items[0]);
      } else if (items.length > 1) {
        ev.preventDefault();
      }
    } else if (ev.key === 'Escape' && (!box.hidden || items.length || !hint.hidden)) {
      ev.preventDefault();
      ev.stopPropagation();
      close();
    } else if (ev.key === 'Tab') {
      close();
    }
  });
  input.addEventListener('blur', () => {
    setTimeout(() => {
      if (document.activeElement === input || filters.contains(document.activeElement) || box.contains(document.activeElement) || (box.hidden && !items.length)) return;
      close();
    }, 0);
  });
  box.addEventListener('click', ev => {
    const btn = ev.target.closest && ev.target.closest('[role="option"]');
    const it = btn && items.find(x => x.symbol === btn.dataset.symbol);
    if (it) choose(it);
  });
  dlg.addEventListener('close', () => { close(); }, { once: true });
}

function manualForm(symbol,question='') {
  const id = uid(),
    request_id = uid();
  modal('手动研究课题', '<p class="tip">保存一个具体问题。可以在事项中记录下一步、待补证据或复核时间。</p>' + field('标的或主题代码', 'instrument', symbol || '', 'text', 'required maxlength="96" placeholder="如 NASDAQ:NVDA"') + field('研究问题', 'question', question.slice(0,160), 'text', 'required maxlength="160"') + field('批次或主题', 'lot', '观察仓', 'text', 'required maxlength="64"') + note('当前判断或待验证假设', true), '建立事项', async data => {
    const spec = {
      kind: 'manual',
      instrument: data.instrument,
      lot: data.lot,
      question: data.question,
      judgment: data.note
    };
    await command({
      action: 'create',
      task_id: id,
      spec,
      request_id
    });
    dlg.close();
    screen = 'tasks';
    filter = 'all';
    query = '';
    workspace.cases();
    await refresh();
    await openTask(id);
  });
}

function newForm() {
  const id = uid(),
    request_id = uid();
  modal('新建研究事项', askButton('manual', '其他标的 · 手动建研究课题', 'edit', 'link') + '<p class="tip">选择数值核验规则。每个持仓批次单独建档。</p><label>核验规则<select name="kind"><option value="mu_guidance">MU · 非 GAAP 毛利率指引</option><option value="btc_weekly">BTC · UTC 周收盘</option></select></label>' + '<div id="params"></div>' + field('批次名称', 'lot', '观察仓', 'text', 'required maxlength="48"') + note('事前判断', true), '建立事项', async d => {
    const spec = {
      kind: d.kind,
      threshold: d.threshold,
      judgment: d.note,
      lot: d.lot
    };
    if (!spec.judgment.trim() || !d.lot.trim()) throw Error('请补充判断和批次。');
    if (d.kind === 'mu_guidance') Object.assign(spec, {
      instrument: 'NASDAQ:MU',
      period: {
        fiscal_quarter: d.q.toUpperCase(),
        start: d.start,
        end: d.end
      }
    });else Object.assign(spec, {
      instrument: 'BTC/USD:spot',
      week_start: d.week,
      venue: d.venue,
      basis_id: d.basis
    });
    await command({
      action: 'create',
      task_id: id,
      spec,
      request_id
    });
    dlg.close();
    filter = 'all';
    query = '';
    screen = 'tasks';
    workspace.cases();
    await refresh();
    await openTask(id);
  });
  const params = () => {
    const sample = dlg.querySelector('select').value === 'mu_guidance';
    const t = board.items.find(t => t.kind === (sample ? 'mu_guidance' : 'btc_weekly'))?.target;
    $('#params').innerHTML = sample ? duo(field('财季 · FY2026Q1 格式', 'q', t?.period.fiscal_quarter || ''), field('低于此值复核（%）', 'threshold', '58', 'number', 'required step="any"')) + duo(field('财季开始', 'start', t?.period.start, 'date'), field('财季结束', 'end', t?.period.end, 'date')) : duo(field('UTC 周一', 'week', t?.week_start, 'date'), field('收盘高于此值复核', 'threshold', '100', 'number', 'required step="any" min="0"')) + duo(field('场所', 'venue', t?.venue || 'SIM-SPOT'), field('归一化基准', 'basis', t?.basis_id || 'SIM-HIGH-100'));
  };
  dlg.querySelector('select').onchange = params;
  params();
}

function supply() {
  const t = detail, btc = isBTC(t);
  const startKey = uid(),
    submitKey = uid();
  let active = t.status === 'running' ? t : null,
    frozen = null;
  const next = 1 + Math.max(...[t.latest_attempt?.revision, t.last_verified?.revision, 0].filter(Number.isFinite));
  const rev = field('录入版次', 'revision', next, 'number', 'required min="1" step="1"');
  const input = (label, k, required = true) => field(label, k, '', 'number', (required ? 'required ' : '') + 'step="any"');
  const box = btc ? duo(input('已收盘 · 归一化数值', 'close'), input('最新观察（选填）', 'latest', false)) : duo(input('非 GAAP 下限（%）', 'low'), input('非 GAAP 上限（%）', 'high'));
  modal('补充证据', '<p class="tip">' + e(nameOf(t) + ' · ' + period(t)) + '<br>以上是计划要求。本人录入只做字段复算，保留待补证状态，不会更新已核事实。</p>' + box + duo(rev, field('披露时间 · 本地', 'published', dateLocal(Date.now()), 'datetime-local')) + field('原件与行列位置', 'locator', '', 'text', 'required maxlength="180" placeholder="如：模拟指引表 1，第 2 行"') + '<p class="fine">填写的是' + (btc ? '指定场所的正式收盘。最新观察的时点按本次录入时间记录。' : '同一财季的公司正式指引。') + '</p>' + askButton('request_evidence', '还缺材料，先登记待补证', 'page', 'link'), '提交并复核', async d => {
    const now = new Date(),
      published = new Date(d.published);
    if (published > now) throw Error('披露时间不可晚于当前时刻。');
    if (!d.locator.trim()) throw Error('请填写原件位置。');
    const evidence = {
      instrument: t.instrument,
      source_type: 'manual',
      source_id: 'manual-' + t.task_id.slice(0, 78),
      locator: d.locator,
      revision: Number(d.revision),
      published_at: published.toISOString(),
      received_at: now.toISOString(),
      available_at: now.toISOString()
    };
    if (btc) {
      if (+d.close <= 0 || d.latest && +d.latest <= 0) throw Error('请输入正数价格。');
      Object.assign(evidence, {kind:'manual_weekly',close:d.close});
      if (d.latest) Object.assign(evidence, {last:d.latest, observed_at:now.toISOString()});
    } else {
      if (+d.low > +d.high || +d.high > 100) throw Error('请检查指引上下限。');
      Object.assign(evidence, {kind:'manual_guidance',low:d.low,high:d.high});
    }
    try {
      active = active || (await command({
        action: 'start',
        task_id: t.task_id,
        expected_version: t.version,
        request_id: startKey
      }));
      frozen = frozen || {
        action: 'submit',
        task_id: t.task_id,
        expected_version: active.version,
        run_id: active.run_id,
        evidence,
        as_of: evidence.available_at,
        request_id: submitKey
      };
      await command(frozen);
    } catch (err) {
      if (err.status === 422) frozen = null;
      if (err.status === 409) {
        dlg.close();
        await refresh();
        throw Error('版本已变化，请核对当前记录后再补证。');
      }
      if (frozen) dlg.querySelectorAll('input').forEach(x => x.readOnly = true);
      throw err;
    }
    dlg.close();
    await refresh();
    notify('本人录入已保存 · 待对照原件');
  });
}

async function replay(version, topic = detail) {
  const result = await req('/tasks/' + qid(topic) + '/replay?version=' + version);
  const raw = result.evidence,
    o = result.recomputed?.manual_input ? result.recomputed : result.outcome;
  const lines = [['原件', raw.locator], ['来源标识', raw.source_id], ['公开时点', fmt(raw.published_at)], ['收到时点', fmt(raw.received_at)], ['可用时点', fmt(raw.available_at)], ['实际入库', fmt(result.at)]];
  if (raw.kind === 'manual_guidance') lines.push(['本人录入', e(raw.low) + '% 至 ' + e(raw.high) + '%']);
  else if (raw.kind === 'manual_weekly') lines.push(['本人录入周收盘',raw.close],['本人录入观察值',raw.last ?? '未提供']);
  else if (raw.kind === 'guidance_table') lines.push(['覆盖期间', raw.period.start + ' 至 ' + raw.period.end], ...raw.rows.map(r => ['行 ' + r.row, r.basis + ' · ' + r.metric + ' · ' + (r.low ?? '缺') + '–' + (r.high ?? '缺') + r.unit]));else lines.push(['交易工具', raw.instrument + ' · ' + raw.venue], ['周线截止', raw.ends_at], ['收盘', raw.closed ? raw.close : '未确认'], ['归一化基准', raw.basis_id]);
  if (o.formula) lines.push(['计算', o.formula + ' = ' + o.value]);
  lines.push(['规则版本', o.rule_version], ['核验结果', o.reason]);
  modal((o.manual_input ? '本人录入 v' : '原件 v') + raw.revision + ' · 核验 #' + result.version, '<div class="note">' + (result.reproduced ? '按当时输入复算一致' : '复算不一致，请人工核对') + (result.kind === 'stale' ? ' · 旧材料未覆盖结论' : '') + '</div><dl class="status-list">' + lines.map(([a, b]) => '<div><dt>' + e(a) + '</dt><dd>' + e(b) + '</dd></div>').join('') + '</dl>', '', null);
}

async function act(b) {
  const {
    do: what,
    id,
    symbol,
    key: page,
    version
  } = b.dataset;
  if (board?.g1 && what === 'hub-position') {
    return window.goalDesk.position(board.portfolio.positions[Number(b.dataset.id)]);
  }
  if (what.startsWith('hub-') && labMode && !independent) {
    await workspace.action(what,b.dataset);
    return;
  }
  if (what === 'topic' && labMode && !independent && detail) {
    showNotes = page === 'notes';
    await paintTopic();
    return;
  }
  if (what === 'due' && labMode && !independent) {
    showNotes = true;
    await openTask(id);
    researchBook.reveal('#decision-' + Number(version));
    return;
  }
  if (what.startsWith('book-') && isNotebook()) {
    await researchBook.act(what, id, page);
    return;
  }
  if (what === 'view' && marketReady && screen === 'watch') {
    watchMode = page;
    paint();
    if (isMarket()) await marketReview.refresh();
    return;
  }
  if (what === 'market-window' && isMarket()) {
    await marketReview.refresh(page);
    return;
  }
  if (what === 'market-replay' && isMarket()) {
    await marketReview.replay(b);
    return;
  }
  if (what === 'market-pick' && isMarket()) {
    marketReview.select(symbol);
    return;
  }
  if (what === 'chart') {
    renderWatch(symbol);
    if (window.matchMedia('(max-width: 740px)').matches) $('#market-chart').scrollIntoView({block: 'start'});
    return;
  }
  if (what === 'close') {
    dlg.close();
    return;
  }
  if (what === 'nav') {
    workspace.reset(page==='tasks' && board?.g3 && !independent ? 'company' : 'cases');
    if (board?.g3) window.goalDesk?.clearFilter();
    showNotes = false;
    screen = page;
    if (page === 'watch') window.goalTwo?.enterStrategy?.(b.dataset.strategy, symbol);
    filter = 'all';
    query = '';
    mobileDetail = false;
    if (['watch', 'log'].includes(screen)) independent = false;
    await refresh(false, b.dataset);
    window.scrollTo(0, 0);
    return;
  }
  if (what === 'back') {
    mobileDetail = false;
    showNotes = false;
    await paintTopic();
    window.scrollTo(0, 0);
    return;
  }
  if (what === 'reload') {
    await refresh();
    notify('已读取本地最新记录');
    return;
  }
  if (what === 'checkpoint') {
    const snapshot = board.snapshot;
    modal('确认阅读进度', '<p class="tip">仅确认这次载入的版本。未处理的提醒、未检查的来源与资料缺口仍会保留。</p>', '标记已阅', async () => {
      try {
        await mutate('checkpoint',{snapshot});
      } catch (err) {
        if (err.status !== 409) throw err;
        dlg.close();
        await refresh();
        notify('有新内容，已刷新。请核对后再标记已阅。');
        return;
      }
      dlg.close();
      await refresh();
      notify('阅读进度已保存');
    });
    return;
  }
  if (what === 'account') {
    if (members) return members.account();
    if (!key) {
      token = '';
      board = null;
      detail = null;
      startPage('请提供本机工作区的会话令牌。');
      return;
    }
    modal('切换演练身份', '<p class="tip">两位虚构研究者使用同一批材料，各自保存条件、意见和进度。</p>' + ['a', 'b'].map(person => '<button type="button" data-do="actor" data-key="' + person + '" class="choice"><span class="avatar">' + (person === 'a' ? '甲' : '乙') + '</span>研究者' + (person === 'a' ? '甲' : '乙') + (person === actor ? icon('check') : '') + '</button>').join(''), '', null);
    return;
  }
  if (what === 'actor' && !members) {
    dlg.close();
    $('#dialog').replaceChildren();
    $('.toast').hidden = true;
    submitForm = null;
    await enter(page);
    return;
  }
  if (what === 'independent') {
    independent = !independent;
    query = '';
    filter = 'all';
    screen = 'tasks';
    detail = null;
    clearWorkspace();
    await refresh();
    return;
  }
  if (what === 'filter') {
    showNotes = false;
    filter = page;
    selected = queue()[0]?.task_id || '';
    mobileDetail = false;
    await refresh();
    return;
  }
  if (what === 'select' || what === 'record') {
    if (dlg.open) dlg.close();
    if (what === 'record') {
      workspace.cases();
      showNotes = false;
      screen = 'tasks';
      query = '';
    }
    await openTask(id);
    return;
  }
  if (what === 'instrument') {
    const rows = watchedTasks(symbol);
    if (!rows.length) {
      manualForm(symbol);
      return;
    }
    if (rows.length > 1) {
      const tip = board.g3 ? '请选择要查看的研究课题。' : '同一标的有多个计划。请选择对应批次和期间。';
      modal('选择研究事项', '<p class="tip">' + tip + '</p>' + rows.map(t =>
        '<button type="button" class="choice" data-do="record" ' + attr('id', t.task_id) +
        '><span class="grow">' + tokenLine(t, true) + (board.g3 ? '<small>' + e(headline(t)) + '</small>' : '') +
        '</span>' + icon('next') + '</button>').join(''), '', null);
      return;
    }
    screen = 'tasks';
    query = '';
    showNotes = false;
    workspace.cases();
    await openTask(rows[0].task_id);
    return;
  }
  if (what === 'watch') {
    watchForm(symbol, b.dataset.label, b.dataset.group);
    return;
  }
  if (what === 'unwatch') {
    modal('移出自选', '<p class="tip">确定移出 ' + e(symbol) + '？研究事项、提醒和个人记录会继续保留。</p>', '移出', async () => {
      await mutate('unwatch', {
        instrument: symbol
      });
      dlg.close();
      await refresh();
    });
    return;
  }
  if (what === 'new') {
    newForm();
    return;
  }
  if (what === 'manual') {
    if (dlg.open) dlg.close();
    manualForm(symbol);
    return;
  }
  if (what === 'replay') {
    await replay(Number(version));
    return;
  }
  if (what === 'supply') {
    supply();
    return;
  }
  if (Object.hasOwn(verbs, what)) {
    if (dlg.open) dlg.close();
    decision(what);
  }
}
document.addEventListener('click', evt => {
  const tv = evt.target.closest('button[data-tv]');
  if (tv) return run(() => chartConsent(tv));
  const button = evt.target.closest('button[data-do]');
  if (button?.dataset.do === 'nav' && button.dataset.key === 'watch' && board?.g2) {
    return requestStrategy(button.dataset.strategy, button.dataset.symbol);
  }
  if (button) run(() => act(button));
});
document.addEventListener('submit', evt => {
  if (evt.defaultPrevented) return;
  evt.preventDefault();
  const data = Object.fromEntries(new FormData(evt.target));
  if (!members && evt.target.id === 'login') {
    run(() => enter(actor, data.token));
    return;
  }
  if (submitForm) run(() => submitForm(data));
});
document.addEventListener('input', evt => {
  if (evt.target.id === 'search') {
    query = evt.target.value;
    $('#rows').innerHTML = queue().map(taskRow).join('') || '<div class="empty">没有匹配的事项</div>';
  }
});
// Only queue navigation, never a report, trade, approval or other form action.
// A slow validation read may still be in flight when a new destination is chosen.
function requestStrategy(strategy = 'signal', symbol = '') {
  pendingStrategy = {do: 'nav', key: 'watch', strategy, symbol};
  followStrategyLink();
}
function followStrategyLink() {
  if (!pendingStrategy || busy || dlg.open || !board?.g2 || independent) return;
  const dataset = pendingStrategy;
  pendingStrategy = null;
  run(() => act({dataset}));
}
dlg.addEventListener('close', followStrategyLink);

// Local shortcuts are one-shot destinations. Authentication still comes from
// the existing workbench session, never from a strategy link.
function strategyShortcut() {
  if (!window.goalTwo) return;
  const match = location.hash.match(/^#strategy(?:\/(signal|pool|performance|past|validation))?$/);
  if (!match) return;
  history.replaceState(null, '', location.pathname);
  return match[1] || 'signal';
}
window.addEventListener('hashchange', () => {
  if (!board?.g2 || independent) return;
  const strategy = strategyShortcut();
  if (strategy) requestStrategy(strategy);
});
if (document.documentElement.hasAttribute('data-member-desk') && !members) {
  $('#start').textContent = '未能加载登录页面，请刷新。';
} else {
  run(() => enter(actor));
}
