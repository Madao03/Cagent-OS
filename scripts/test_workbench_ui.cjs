/** Offline UI smoke test. Run with Node, Playwright and a local Chrome installation.
 * The launcher gets a disposable database and a private unlock key. No real profile.
 */
'use strict';
const assert = require('node:assert/strict');
const { spawn } = require('node:child_process');
const { once } = require('node:events');
const path = require('node:path');
const { chromium } = require('playwright');

// Use the actual home markup, with external font requests disabled in this offline test.
// Only serve the two shared theme files alongside the isolated demo origin.
async function checkHome(browser, origin, shotDir) {
  const fs = require('node:fs');
  const site = path.resolve(__dirname, '../src/cagent_os/interfaces/http/static');
  const page = await browser.newPage({colorScheme:'dark', reducedMotion:'reduce',
    viewport:{width:1260, height:880}});
  const html = fs.readFileSync(path.join(site, 'pages/landing.html'), 'utf8')
    .replace(/<link[^>]+google[^>]*>/g, '');
  const unexpected = [];
  await page.route('**/*', route => {
    const url = new URL(route.request().url());
    if (url.origin === origin) {
      if (url.pathname === '/') return route.fulfill({body:html, contentType:'text/html;charset=utf-8'});
      if (/^\/paper\/theme\.(css|js)$/.test(url.pathname))
        return route.fulfill({path:path.join(site, url.pathname)});
    }
    unexpected.push(url.pathname);
    return route.abort();
  });
  page.setDefaultTimeout(5000);
  try {
    const check = async (theme, lang) => {
      await page.waitForFunction(t => document.documentElement.dataset.paperTheme === t,theme);
      const view = await page.evaluate(() => ({
        bg: getComputedStyle(document.body).backgroundColor,
        lang: document.documentElement.lang,
        fits: document.body.scrollWidth <= innerWidth
      }));
      assert.equal(view.bg,theme === 'dark'?'rgb(16, 22, 29)':'rgb(233, 236, 239)');
      assert.equal(view.lang,lang);
      assert(view.fits);
    };
    await page.goto(origin);
    await check('dark','en');
    await page.emulateMedia({colorScheme:'light'});
    await check('light','en');
    await page.locator('[data-lang=zh]').click();
    await check('light','zh-CN');
    if (shotDir) await page.screenshot({path:path.join(shotDir,'home-light.png')});
    await page.getByRole('button',{name:'切换到暗色'}).click();
    await page.reload();
    await check('dark','zh-CN');
    if (shotDir) await page.screenshot({path:path.join(shotDir,'home-dark.png')});
    for (const width of [320,390,720,1024]) {
      await page.setViewportSize({width,height:844});
      await check('dark','zh-CN');
      await page.locator('[data-lang=en]').click();
      await page.getByRole('button',{name:'Switch to light mode'}).click();
      await check('light','en');
      await page.getByRole('button',{name:'Switch to dark mode'}).click();
      await page.locator('[data-lang=zh]').click();
    }
    assert.deepEqual(unexpected,[]);
  } finally {
    await page.close();
  }
}

// Only the exact provider subframe may receive an in-memory replacement.
// The real widget, scripts, fonts and other cross-origin requests never reach the network.
function isChartRequest(request, page) {
  return request.url().split('#')[0] === 'https://www.tradingview-widget.com/embed-widget/advanced-chart/?locale=zh_CN' &&
    request.method() === 'GET' && request.resourceType() === 'document' &&
    request.isNavigationRequest() && request.frame() !== page.mainFrame();
}
const chartFixture = {body:'<!doctype html><title>Offline chart fixture</title>', contentType:'text/html'};

async function checkCharts(browser, url) {
  const p = await browser.newPage({viewport:{width:1280,height:832}, colorScheme:'light'});
  const source = new URL(url).origin;
  const unexpected = [], writes = [], frames = [];
  let refuse = false;
  p.setDefaultTimeout(4500);
  p.on('pageerror', err => unexpected.push(err.message));
  await p.route('**/*', async route => {
    const request = route.request();
    const target = new URL(request.url());
    if (target.origin === source) {
      if (request.method() !== 'GET') writes.push(target.pathname);
      return route.continue();
    }
    if (!isChartRequest(request, p)) {
      unexpected.push(target.hostname);
      return route.abort();
    }
    frames.push(request.headers());
    if (refuse) return route.abort('connectionfailed');
    return route.fulfill(chartFixture);
  });
  const chart = p.locator('#market-chart iframe');
  const wait = () => p.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
  const click = async sel => { await p.locator(sel).first().click(); await wait(); };
  const activeRow = () => p.locator('.watch-row [data-do=chart][aria-pressed=true]').getAttribute('data-symbol');
  const visibleOnPage = async () => {
    assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth));
    assert(await chart.evaluate(el => {
      const box = el.getBoundingClientRect();
      return !el.closest('dialog') && !!el.closest('main') && box.width > 240 &&
        box.height > 200 && box.top >= 0 && box.top + 120 <= innerHeight;
    }), 'inline chart should be in view without opening a dialog or scrolling');
  };
  const read = async (symbol, interval, theme) => {
    await chart.waitFor({state:'visible'});
    assert.equal(await chart.count(), 1);
    const config = JSON.parse(decodeURIComponent(new URL(await chart.getAttribute('src')).hash.slice(1)));
    assert.equal(config.symbol, symbol);
    assert.equal(config.interval, interval);
    assert.equal(config.timezone, 'Etc/UTC');
    assert.equal(config.theme, theme);
    assert.equal(config.allow_symbol_change, false);
    assert.equal(await chart.getAttribute('referrerpolicy'), 'no-referrer');
    assert.equal(await chart.getAttribute('sandbox'),
      'allow-scripts allow-same-origin allow-popups allow-popups-to-escape-sandbox');
    const link = new URL(await p.locator('#chart-external').getAttribute('href'));
    assert.equal(link.origin, 'https://www.tradingview.com');
    assert.equal(link.searchParams.get('symbol'),symbol);
    assert(await p.locator('.chart-foot a').isVisible());
    assert(!/task|judgment|threshold|basis_id|SIM-|demo-|page-uri|127\.0\.0\.1|token|watchlist/i.test(JSON.stringify(config)));
    assert(await p.locator('#market-chart').evaluate(el => el.scrollWidth <= el.clientWidth));
    await p.locator('#chart-message').waitFor({state:'hidden'});
  };
  try {
    const response=await p.goto(url);
    const csp = response.headers()['content-security-policy'];
    assert(csp.includes("default-src 'self';") &&
           csp.includes('frame-src https://www.tradingview-widget.com/embed-widget/advanced-chart/'));
    assert(!csp.includes('unsafe-inline') && !csp.includes('unsafe-eval'));
    await p.waitForSelector('.focusbox');
    await wait();
    await read('COINBASE:BTCUSD','W','light');
    await visibleOnPage();
    assert.equal(frames.length,1, 'load only the current instrument');
    assert.deepEqual(writes, ['/api/v2/research/demo/session']);
    assert((await p.locator('#chart-notice').innerText()).includes('归一化'));
    assert((await p.locator('#chart-notice').innerText()).includes('不参与核验'));
    assert((await p.locator('.local-comparison').innerText()).includes('归一化'));
    const first = await chart.elementHandle();
    await click('[data-do=reload]');
    assert(await chart.evaluate((el,original)=>el === original, first));
    assert.equal(frames.length,1);
    for (const width of [320,390]) {
      await p.setViewportSize({width,height:670});
      await visibleOnPage();
    }
    await p.setViewportSize({width:1280,height:832});
    await click('[data-do=nav][data-key=tasks]');
    await read('COINBASE:BTCUSD','W','light');
    await visibleOnPage();
    const before = writes.length;
    await click('#chart-toggle');
    assert.equal(await chart.count(),0);
    assert.equal(await p.locator('#chart-toggle').getAttribute('aria-expanded'),'false');
    const paused = frames.length;
    await click('[data-do=reload]');
    assert.equal(frames.length,paused);
    await click('#chart-toggle');
    await read('COINBASE:BTCUSD','W','light');
    await click('[data-do=nav][data-key=log]');
    await chart.waitFor({state:'detached'});
    assert(await p.locator('#market-chart').isHidden());
    assert.equal(writes.length,before);
    await click('[data-do=nav][data-key=watch]');
    await read('COINBASE:BTCUSD','W','light');
    await visibleOnPage();
    assert.equal(await activeRow(),'BTC/USD:spot');
    const light = frames.length;
    await click('[data-paper-toggle]');
    await read('COINBASE:BTCUSD','W','dark');
    assert.equal(frames.length,light + 1);
    const locked = writes.length;
    await click('.watch-row [data-do=chart][data-symbol="NASDAQ:MU"]');
    await read('NASDAQ:MU','D','dark');
    assert.equal(await activeRow(),'NASDAQ:MU');
    assert((await p.locator('#chart-notice').innerText()).includes('延迟'));
    const picker = p.locator('#chart-symbol');
    await picker.selectOption('NASDAQ:NVDA');
    await read('NASDAQ:NVDA','D','dark');
    assert.equal(await activeRow(),'NASDAQ:NVDA');
    await picker.selectOption('COINBASE:BTCUSD');
    await read('COINBASE:BTCUSD','W','dark');
    assert.equal(await activeRow(),'BTC/USD:spot');
    await picker.selectOption('');
    assert.equal(await chart.count(), 0);
    const n = frames.length;
    await p.fill('#chart-code','BTC/USD:perpetual');
    await click('#chart-resolve button');
    assert.equal(await chart.count(),0);
    assert.equal(frames.length,n);
    await p.fill('#chart-code','kraken:btcusd');
    await click('#chart-resolve button');
    await read('KRAKEN:BTCUSD','W','dark');
    assert((await p.locator('#chart-notice').innerText()).includes('手动参照'));
    await click('[data-do=reload]');
    await read('KRAKEN:BTCUSD','W','dark');
    await click('.watch-row [data-do=chart][data-symbol="BTC/USD:spot"]');
    await read('COINBASE:BTCUSD','W','dark');
    // Simulate fast changes before earlier iframe loads have had a chance to finish.
    await picker.evaluate(el => {
      for (const symbol of ['NASDAQ:MU','NASDAQ:NVDA','NASDAQ:CRWV']) {
        el.value = symbol;
        el.dispatchEvent(new Event('change', {bubbles:true}));
      }
    });
    await read('NASDAQ:CRWV','D','dark');
    assert.equal(await activeRow(),'NASDAQ:CRWV');
    await p.setViewportSize({width:320,height:670});
    await visibleOnPage();
    await p.context().setOffline(true);
    await chart.waitFor({state:'detached'});
    await click('.watch-row [data-do=chart][data-symbol="NASDAQ:MU"]');
    assert.equal(await chart.count(),0);
    assert((await p.locator('#chart-message').innerText()).includes('离线'));
    refuse = true;
    await p.context().setOffline(false);
    await p.waitForFunction(()=>document.querySelector('#chart-message').hidden);
    await click('#chart-retry');
    await p.waitForFunction(()=>document.querySelector('#chart-message').hidden);
    assert(await p.locator('#chart-external').isVisible());
    refuse = false;
    await click('#chart-retry');
    await read('NASDAQ:MU','D','dark');
    await click('[data-do=nav][data-key=log]');
    assert.equal(await chart.count(),0);
    assert.equal(writes.length,locked);
    assert.deepEqual(writes, ['/api/v2/research/demo/session']);
    assert(frames.length>=7 && frames.every(h=>!h.referer&&!h.authorization&&!h.cookie));
    assert.deepEqual(unexpected,[]);
    assert.deepEqual(await p.evaluate(()=>[
      marketChart.resolve('BTC/USD:spot','KRAKEN'),marketChart.resolve('BTC/USD:spot','UNKNOWN'),
      marketChart.resolve('BTC/USD:spot'),marketChart.resolve('BTC/USD:perpetual'),
      marketChart.resolve('MU'),marketChart.resolve('manual-private-note'),
    ]),['KRAKEN:BTCUSD',null,null,null,null,null]);
    console.log('PASS: inline charts on desktop and mobile, isolated widget, stable refresh, symbol/venue, no writes, offline and retry');
  } finally {
    await p.close();
  }
}

async function run() {
  const child = spawn(path.join(__dirname, 'open_workbench.command'), ['--no-browser'], {
    stdio: ['ignore', 'pipe', 'inherit']
  });
  let browser;
  try {
    const url = await new Promise((resolve, reject) => {
      let buffer = '';
      const timer = setTimeout(() => reject(Error('Local startup timeout')), 12000);
      child.stdout.on('data', data => {
        buffer += data;
        const link = buffer.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+\s/);
        if (link) { clearTimeout(timer); resolve(link[0].trim()); }
      });
      child.once('error', reject);
      child.once('exit', () => { clearTimeout(timer); reject(Error('Demo stopped')); });
    });
    browser = await chromium.launch({ channel:'chrome', args:['--disable-background-networking'] });
    await checkCharts(browser, url);
    const p = await browser.newPage({ viewport:{width:1440, height:980} });
    const errors = [], lost = new Map();
    p.on('pageerror', error => errors.push(error.message));
    p.setDefaultTimeout(6000);
    await p.route('**/*', async route => {
      const r = route.request();
      if (isChartRequest(r, p)) return route.fulfill(chartFixture);
      if (new URL(r.url()).origin !== new URL(url).origin) {
        errors.push('external request');
        return route.abort();
      }
      if (r.url().endsWith('/commands')) {
        const {action, request_id} = r.postDataJSON();
        if (['start','submit','create'].includes(action)) {
          // Lose the first response after the service has committed each kind of write.
          if (!lost.has(action)) {
            const real = await route.fetch();
            assert.equal(real.status(), 200);
            lost.set(action, request_id);
            return route.abort('connectionreset');
          }
          if (lost.get(action) !== null) {
            assert.equal(request_id, lost.get(action));
            lost.set(action, null);
          }
        }
      }
      return route.continue();
    });
    const wait = () => p.waitForFunction(() => !document.body.hasAttribute('aria-busy'));
    const click = async selector => { await p.locator(selector).first().click(); await wait(); };
    const action = name => click('[data-do="'+name+'"]');
    const page = name => click('[data-do="nav"][data-key="'+name+'"]');
    const item = name => click('.task[data-id="'+name+'"]');
    const submit = () => click('#action-form button[type=submit]');
    const fill = (k,v) => p.locator('dialog [name="'+k+'"]').fill(v);
    const see = async value => { await p.getByText(value,{exact:false}).first().waitFor({state:'visible'}); };
    const viewport = async (width,height=844) => {
      await p.setViewportSize({width,height});
      assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth), 'horizontal overflow at '+width);
    };
    const shot = async name => {
      if (process.env.CAGENT_SCREENSHOTS)
        await p.screenshot({path:path.join(process.env.CAGENT_SCREENSHOTS, name+'.png')});
    };
    // The site and the research desk use the same two paper palettes.
    const toggle = '[data-paper-toggle]';
    const palette = () => p.evaluate(() => [
      document.documentElement.dataset.paperTheme,
      getComputedStyle(document.body).backgroundColor,
      getComputedStyle(document.querySelector('.status-list .bad')).backgroundColor
    ]);
    await p.emulateMedia({ colorScheme:'light' });
    await p.goto(url);
    await see('距上次确认 2 天');
    await wait();
    assert.deepEqual(await palette(), ['light','rgb(233, 236, 239)','rgb(242, 227, 210)']);
    await shot('today');
    await click(toggle);
    assert.deepEqual(await palette(), ['dark','rgb(16, 22, 29)','rgb(56, 41, 31)']);
    await shot('today-dark');
    await p.reload();
    await see('距上次确认 2 天');
    await wait();
    assert.equal((await palette())[0], 'dark');
    await click(toggle);
    await viewport(390);
    await shot('today-phone');
    await item('btc-core');
    await see('观察值 97');
    await shot('detail-phone');
    await click(toggle);
    await shot('detail-phone-dark');
    assert.equal((await palette())[0], 'dark');
    await viewport(1440,980);
    await click('[data-do=filter][data-key=gap]');
    assert.equal(await p.locator('#rows .task').count(),2);
    await item('btc-core');
    await action('replay');
    await see('复算一致');
    await action('close');
    await action('confirm');
    await fill('note','继续跟踪原条件');
    await submit();
    await click('[data-do=filter][data-key=all]');
    await item('mu-next');
    assert.equal(await p.locator('#chart-symbol').inputValue(), 'NASDAQ:MU');
    await action('snooze');
    await fill('note','明天再看');
    await submit();
    await page('log');
    await see('明天再看');
    await see('继续跟踪原条件');
    await page('watch');
    await action('watch');
    await fill('instrument','NASDAQ:DEMO');
    await fill('label','模拟标的');
    await submit();
    await see('模拟标的');
    await click('[data-do=watch][data-symbol="NASDAQ:DEMO"]');
    await fill('label','已编辑自选');
    await submit();
    await see('已编辑自选');
    await click('[data-do=unwatch][data-symbol="NASDAQ:DEMO"]');
    await submit();
    assert.equal(await p.locator('.watch-row').count(),4);
    await click('#main [data-do=instrument][data-symbol="NASDAQ:MU"]');
    assert.equal(await p.locator('dialog .choice').count(),3);
    await click('dialog [data-id="mu-add"]');
    await action('supply');
    await action('request_evidence');
    await fill('note','缺少正式指引');
    await submit();
    await action('supply');
    await fill('low','56');
    await fill('high','58');
    await fill('locator','模拟表 1，第二行');
    await submit();
    await see('指引中点 57%');
    await p.reload();
    await see('MU 美光');
    await wait();
    assert.equal(await p.locator('.task[aria-pressed=true]').first().getAttribute('data-id'),'mu-add');
    await action('independent');
    assert(!/复核下限|缺少正式指引/.test(await p.locator('main').innerText()));
    assert.equal(await p.locator('#chart-symbol').inputValue(), 'NASDAQ:MU');
    await action('opinion');
    await fill('note','按原件独立记录');
    await submit();
    await action('independent');
    await see('按原件独立记录');
    await click('#sidebar [data-do=account]');
    await click('[data-do=actor][data-key=b]');
    await see('复核下限 59.5%');
    await page('log');
    await see('暂无处置记录');
    await click(toggle);
    await page('tasks');
    await action('new');
    await fill('note','新建测试记录');
    await fill('lot','单独一批');
    await submit();
    await see('新建测试记录');
    assert.equal(await p.locator('#rows .task').count(),5);
    assert.deepEqual([...lost.entries()].sort(),[['create',null],['start',null],['submit',null]]);
    await page('watch');
    await click('[data-do=manual][data-symbol="NASDAQ:CRWV"]');
    await fill('question','机房验收是否按期？');
    await fill('note','等客户签字，不能只看融资。');
    await submit();
    await see('机房验收是否按期？');
    assert.equal(await p.locator('#chart-symbol').inputValue(), 'NASDAQ:CRWV');
    await action('independent');
    assert.equal(await p.locator('#market-chart iframe').count(),0);
    assert(await p.locator('#chart-resolve').isVisible());
    assert(!/机房验收|客户签字/.test(await p.locator('main').innerText()));
    await action('independent');
    await see('机房验收是否按期？');
    assert.equal(await p.locator('#chart-symbol').inputValue(), 'NASDAQ:CRWV');
    await action('request_evidence');
    await fill('note','客户确认函');
    await submit();
    await see('客户确认函');
    await action('snooze');
    await submit();
    await see('已延期');
    await viewport(390);
    await page('today');
    await item('btc-core');
    await action('confirm');
    await submit();
    await action('back');
    await click('header [data-do=account]');
    await click('[data-do=actor][data-key=a]');
    assert.equal(await p.locator('header [data-do=account]:visible').innerText(),'研究者甲');
    await action('checkpoint');
    await submit();
    await see('0 项更新');
    await page('tasks');
    await p.fill('#search','增量仓');
    assert.equal(await p.locator('#rows .task').count(),1);
    await item('mu-add');
    await action('replay');
    await see('模拟表 1');
    await action('close');
    for (const w of [320,390,768,1280]) {
      await viewport(w);
      await page('watch');
      await viewport(w);
      await page('log');
      await viewport(w);
    }
    await checkHome(browser, new URL(url).origin, process.env.CAGENT_SCREENSHOTS);
    assert.deepEqual(errors,[]);
    console.log('PASS: bilingual home + workbench in light and dark, both identities, 3 lost responses, desktop and mobile');
  } finally {
    if (browser) await browser.close();
    if (child.exitCode===null && child.signalCode===null) {
      const exit = once(child,'exit');
      child.kill('SIGINT');
      const timer=setTimeout(()=>child.kill('SIGKILL'),4000);
      await exit;
      clearTimeout(timer);
    }
  }
}
run().catch(err=>{
  console.error(String(err.message).replace(/#demo=[\w-]+/g,'#demo=[hidden]').slice(0,420));
  process.exitCode=1;
});
