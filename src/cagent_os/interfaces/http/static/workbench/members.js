'use strict';

// This script is mounted only on the invitation-only workbench. The browser
// never selects an owner. All records are requested under the server session.
window.memberDesk = (() => {
  const storageKey = 'cagent-member-session';
  const html = document.documentElement;
  const theme = document.querySelector('header .paper-toggle');
  let user = null, expiry, checkTimer, controller = null, check = null;
  let generation = 0;
  // Pass the chart destination across the CSP reload exactly once, outside
  // the URL. Opening a link, refreshing or logging in again cannot opt in.
  const chartKey = 'cagent-chart-once';
  let chartsEnabled = false, landing = null;
  try {
    const raw = sessionStorage.getItem(chartKey);
    sessionStorage.removeItem(chartKey);
    if (html.hasAttribute('data-chart-surface') && location.search === '?charts=1') {
      history.replaceState(null, '', location.pathname);
      landing = JSON.parse(raw);
    }
  } catch { landing = null; }

  function requestChart(view, symbol) {
    if (!user || !marketChart.resolve(symbol)) return;
    try {
      if (sessionStorage.getItem(storageKey) !== token) throw Error();
      sessionStorage.setItem(chartKey, JSON.stringify({id:user.id, view, symbol, until:Date.now()+30000}));
    } catch { throw Error('请允许本页使用会话存储后再启用图表。'); }
    location.replace('/workbench?charts=1');
  }

  function restoreChart() {
    const choice = landing;
    landing = null;
    if (!user || !choice || choice.id !== user.id || !Number.isFinite(choice.until) ||
        choice.until < Date.now() || choice.until > Date.now()+30000 ||
        !['today','research'].includes(choice.view) || typeof choice.symbol !== 'string' ||
        !marketChart.resolve(choice.symbol)) return null;
    chartsEnabled = true;
    return choice;
  }

  function stopCharts() {
    chartsEnabled = false;
    marketChart.hide();
    document.querySelectorAll('.g-tv iframe').forEach(node => node.remove());
    location.replace('/workbench');
  }

  const invalid = '会话已失效，请重新登录。';
  const local = ['127.0.0.1','localhost','[::1]'].includes(location.hostname);
  const inviteHint = local ? '从启动时的终端窗口复制邀请码' : '请向邀请人索取邀请码';
  const renew = local ? '请联系本机维护者补发。' : '请联系邀请人补发。';
  const resetPIN = local ? '请联系本机维护者核实身份后，在终端重设 PIN。' : '请联系邀请人核实身份并申请重设 PIN。';

  // The member workbench must not consume or keep a demo key.
  for (const name of ['desk-key', 'desk-actor']) {
    try { sessionStorage.removeItem(name); } catch { /* memory-only session */ }
  }
  if (new URLSearchParams(location.hash.slice(1)).has('demo')) {
    history.replaceState(null, '', location.pathname);
  }

  function remember(value) {
    try {
      if (value) sessionStorage.setItem(storageKey, value);
      else sessionStorage.removeItem(storageKey);
    } catch { /* Login still works if the browser blocks session storage. */ }
  }

  async function auth(path, body, bearer) {
    const headers = {};
    if (body) headers['Content-Type'] = 'application/json';
    if (bearer) headers.Authorization = 'Bearer ' + bearer;
    const response = await fetch('/api/v1/auth/' + path, {
      headers, method: body ? 'POST' : 'GET',
      body: body ? JSON.stringify(body) : undefined,
      mode: 'same-origin', credentials: 'omit', cache: 'no-store',
      redirect: 'error', signal: AbortSignal.timeout(10000)
    });
    if (!response.ok) {
      const error = Error('未能验证登录信息。');
      error.status = response.status;
      throw error;
    }
    return response.status === 204 ? null : response.json();
  }

  function authError(status, register) {
    if (status === 429) return '尝试次数过多，请稍后再试。';
    if (!status || status >= 500) return register ?
      '未收到注册结果。请先用刚设置的用户名和 PIN 登录，仍无法登录时再联系维护者。' :
      '暂时连不上工作台，请检查服务后重试。';
    if (!register) return '无法登录，请核对内测用户名和 PIN。忘记 PIN 时，' + resetPIN;
    if (status === 403) return '邀请码无效、过期或已用。注册过请直接登录，需要新码时' + renew;
    if (status === 409) return '用户名已被使用。已有内测账号请直接登录，首次注册请更换用户名。';
    return '请核对用户名、6 位数字 PIN 和邀请码。';
  }

  function show(message = '', register = false) {
    const root = $('#start');
    root.hidden = false;
    root.innerHTML =
      '<div class="mb-bar"><div class="mb-logo"><img src="/workbench/assets/mark.svg" alt="">CagentOS <span>2.1</span></div></div>' +
      '<div class="mb-main"><section class="mb-intro">' +
      '<small>邀请内测　/　个人投研</small><h1>研究同一家公司，<br>保留自己的判断。</h1>' +
      '<p>查看你的持仓变化、研究课题和策略记录。</p>' +
      '<div class="mb-path"><span>今日</span><span>研究</span><span>策略</span><span>组合</span></div>' +
      '</section><section class="mb-panel" aria-label="进入双人工作台">' +
      '<div class="mb-modes" role="group" aria-label="选择进入方式">' +
      '<button type="button" data-member-mode="register" aria-controls="member-auth" aria-pressed="'+register+'"><span>首次使用</span><strong>凭邀请注册</strong></button>' +
      '<button type="button" data-member-mode="login" aria-controls="member-auth" aria-pressed="'+!register+'"><span>已有内测账号</span><strong>登录工作台</strong></button></div>' +
      '<p class="mb-guide">内测账号与主站账号分开，需单独注册。<br>'+inviteHint+'，7 天内限用一次。</p>' +
      '<form id="member-auth" autocomplete="off" aria-label="'+(register?'创建内测账号':'登录内测账号')+'">' +
      (register ? '<label>一次性邀请码<input name="invitation_code" type="password" maxlength="128" autocomplete="off" required></label>' : '') +
      '<label>用户名<input name="username" type="text" spellcheck="false" minlength="3" maxlength="30" autocapitalize="none" autocomplete="off" required></label>' +
      (register ? '<p class="mb-hint">3–30 位，可用英文字母、数字和 . - _</p>' : '') +
      '<label>' + (register ? '设置 6 位数字 PIN' : '6 位数字 PIN') +
      '<input name="pin" type="password" pattern="[0-9]{6}" maxlength="6" minlength="6" inputmode="numeric" autocomplete="off" required></label>' +
      (register ? '<label>再次输入 PIN<input name="repeat" type="password" pattern="[0-9]{6}" maxlength="6" minlength="6" inputmode="numeric" autocomplete="off" required></label>' : '') +
      '<p id="mb-error" role="alert">' + e(message) + '</p>' +
      '<button type="submit" class="btn primary">' + (register ? '注册并进入' : '登录') + '</button></form>' +
      '<details class="mb-help"><summary>邀请码已用或过期，忘记 PIN 怎么办？</summary>' +
      '<p><b>已使用或未收到注册结果</b>　先用注册时的用户名和 PIN 登录。</p>' +
      '<p><b>邀请码过期</b>　'+renew+'</p><p><b>忘记 PIN</b>　'+resetPIN+'</p></details></section></div>' +
      '<p class="mb-foot">'+(local?'本机离线内测':'邀请内测')+'　·　模拟持仓　·　不连接交易账户</p>';
    $('.mb-bar').append(theme);
    const form = $('#member-auth');
    const toggles = root.querySelectorAll('[data-member-mode]');
    for (const toggle of toggles) {
      toggle.onclick = () => {
        if (toggle.getAttribute('aria-pressed') === 'true' || busy || form.inert) return;
        show('', !register);
        root.querySelector('[data-member-mode][aria-pressed=true]').focus({preventScroll:true});
      };
    }
    form.onsubmit = event => {
      event.preventDefault();
      run(async () => {
        const fields = form.elements;
        const warning = $('#mb-error');
        const body = {username: fields.username.value.trim(), pin: fields.pin.value};
        if (!/^[a-zA-Z0-9_.-]{3,30}$/.test(body.username)) {
          warning.textContent = '请检查用户名的格式。';
          return;
        }
        if (register) {
          if (fields.repeat.value !== body.pin) {
            warning.textContent = '两次输入的 PIN 不一致。';
            return;
          }
          body.invitation_code = fields.invitation_code.value.trim();
        }
        const button = form.querySelector('[type=submit]');
        button.disabled = true;
        toggles.forEach(item=>item.disabled=true);
        warning.textContent = '';
        let session;
        try {
          session = await auth(register ? 'register' : 'login', body);
        } catch (err) {
          warning.textContent = authError(err.status, register);
        } finally {
          fields.pin.value = '';
          if (register) fields.repeat.value = fields.invitation_code.value = '';
          button.disabled = false;
          toggles.forEach(item=>item.disabled=false);
        }
        if (session) await enter('', session);
      });
    };
  }

  function clear() {
    chartsEnabled = false;
    landing = null;
    try { sessionStorage.removeItem(chartKey); } catch { /* memory-only session */ }
    generation++;
    controller?.abort();
    controller = check = user = null;
    clearTimeout(expiry);
    clearInterval(checkTimer);
    remember('');
    html.removeAttribute('data-member-locked');
  }

  function expire(message = invalid) {
    if (user) startPage(message);
  }

  function schedule(session) {
    const remaining = Date.parse(session.expires_at) - Date.now();
    if (!Number.isFinite(remaining) || remaining <= 0) throw Error(invalid);
    clearTimeout(expiry);
    expiry = setTimeout(() => expire(), Math.min(remaining, 2147483647));
  }

  async function resume(session) {
    if (session) landing = null;
    if (!session) {
      let cached;
      try { cached = sessionStorage.getItem(storageKey); } catch { /* no stored session */ }
      if (!cached) { show(); return null; }
      try {
        session = {...await auth('me', null, cached), token: cached};
      } catch (err) {
        throw Error(err.status ? invalid : '暂时无法验证会话，请重新登录。');
      }
    }
    if (!session.token || !session.user?.id || !session.user.username) throw Error(invalid);
    schedule(session);
    controller = new AbortController();
    user = session.user;
    remember(session.token);
    checkTimer = setInterval(() => {
      if (!document.hidden) verify();
    }, 30000);
    document.querySelector('header').append(theme);
    $('#start').replaceChildren();
    return session;
  }

  function lock() {
    if (!user) return;
    // A response started before this page was hidden cannot unlock it.
    generation++;
    check = null;
    html.setAttribute('data-member-locked', '');
  }
  async function verify() {
    if (!user || !token || check) return;
    const request = check = auth('me', null, token);
    const current = generation;
    try {
      const session = await request;
      if (current !== generation) return;
      if (!session?.user || session.user.id !== user.id) throw Error(invalid);
      schedule(session);
      if (!document.hidden) html.removeAttribute('data-member-locked');
    } catch (err) {
      if (current === generation) expire(err.status ? invalid : '暂时无法验证会话，请重新登录。');
    } finally {
      if (check === request) check = null;
    }
  }
  function account() {
    modal('个人账号', '<p class="tip">当前用户　<strong>' + e(user.username) + '</strong></p>' +
      '<p class="tip">退出后清除本页私人内容。个人记录保存在本机，已启用的后台检查继续运行。</p>',
      '退出登录', async () => {
        const oldToken = token;
        startPage('正在退出…');
        const form = $('#member-auth');
        form.inert = true;
        try {
          await auth('logout', {}, oldToken);
          show('已退出登录。');
        } catch (error) {
          show(error.status === 401 ? invalid : '本页已清空。服务端退出状态尚未确认，请检查本机服务。');
        }
      });
    $('#action-form [type=submit]').id = 'member-logout';
  }

  // A restored page stays covered until the server revalidates the same owner.
  window.addEventListener('pagehide', lock);
  window.addEventListener('pageshow', event => { if (event.persisted) verify(); });
  document.addEventListener('visibilitychange', () => {
    if (document.hidden) lock();
    else verify();
  });
  window.addEventListener('focus', () => { if (!document.hidden) verify(); });

  // Deployment is offline. Keep source labels visible without following links.
  function offlineLink(node) {
    if (node.origin === location.origin) return;
    if (chartsEnabled && node.origin === 'https://www.tradingview.com' &&
        node.pathname === '/chart/' && node.closest('.g-tv,#market-chart')) return;
    node.removeAttribute('href');
    node.removeAttribute('target');
    node.title = '本机内测仅显示来源';
    node.classList.add('mb-source');
    node.textContent = node.textContent.replace(/\s*↗$/, '');
  }
  const observer = new MutationObserver(changes => {
    for (const change of changes) {
      for (const node of change.addedNodes) {
        if (node.nodeType !== Node.ELEMENT_NODE) continue;
        if (node.matches('a[href]')) offlineLink(node);
        node.querySelectorAll('a[href]').forEach(offlineLink);
      }
    }
  });
  observer.observe(document.body, {subtree: true, childList: true});
  document.querySelectorAll('a[href]').forEach(offlineLink);

  return {show, resume, account, clear, expire, requestChart, restoreChart, stopCharts,
    get chartsEnabled() { return chartsEnabled; },
    get name() { return user?.username || ''; },
    get signal() { return controller?.signal; }
  };
})();
