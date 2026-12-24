/** End-to-end rehearsal using a disposable workspace, no network outside loopback. */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const os = require('node:os');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {chromium} = require('playwright');

async function start(root, execute) {
  const server = spawn(path.join(__dirname,'open_research_lab.command'), ['--root',root,'--no-browser'],
    {stdio:['ignore','pipe','inherit']});
  const exit = once(server,'exit');
  try {
    const url = await new Promise((resolve,reject) => {
      const timer = setTimeout(()=>reject(Error('Lab did not start')),10000);
      let buf = '';
      server.stdout.on('data',chunk=>{
        buf += chunk;
        const m = buf.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+\s/);
        if (m) { clearTimeout(timer); resolve(m[0].trim()); }
      });
      exit.then(()=>{ clearTimeout(timer); reject(Error('Startup failed')); });
    });
    await execute(url);
  } finally {
    server.kill('SIGINT');
    const timer = setTimeout(()=>server.kill('SIGKILL'),4000);
    await exit;
    clearTimeout(timer);
  }
}

async function exercise(browser, url, restart) {
  const context = await browser.newContext({viewport:{width:1440,height:960},colorScheme:'light',serviceWorkers:'block'});
  const p = await context.newPage();
  const origin = new URL(url).origin;
  const errors = [], writes = [];
  let failNext = false, failLookup = false;
  await p.route('**/*',async route=>{
    const r = route.request(), u = new URL(r.url());
    if (u.origin === origin) {
      if (r.method() !== 'GET') writes.push(u.pathname);
      if (failLookup && u.pathname.endsWith('/lookup')) {
        failLookup = false;
        return route.abort('connectionreset');
      }
      if (failNext && u.pathname.endsWith('/market/screen')) {
        failNext = false;
        return route.fulfill({status:503,contentType:'application/json',body:'{"detail":"临时不可用"}'});
      }
      return route.continue();
    }
    if (r.url().split('#')[0] === 'https://www.tradingview-widget.com/embed-widget/advanced-chart/?locale=zh_CN' &&
        r.isNavigationRequest() && r.frame() !== p.mainFrame() && r.resourceType() === 'document')
      return route.fulfill({body:'<!doctype html><title>Offline</title>',contentType:'text/html'});
    errors.push(u.hostname);
    return route.abort();
  });
  p.on('pageerror',err=>errors.push(err.message));
  p.setDefaultTimeout(4500);
  const shot = async (name, fullPage=false) => {
    if (process.env.CAGENT_SCREENSHOTS) {
      await p.screenshot({path:path.join(process.env.CAGENT_SCREENSHOTS,name+'.png'),fullPage});
    }
  };
  const wait = () => p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click = async s=>{await p.locator(s).first().click();await wait();};
  const go = name=>click('[data-do=nav][data-key="'+name+'"]');
  const choose = name=>click('[data-do=market-window][data-key="'+name+'"]');
  const viewport = async (width,height=844)=>{
    await p.setViewportSize({width,height});
    assert(await p.evaluate(()=>document.body.scrollWidth<=innerWidth),'page overflow '+width);
  };
  const result = async ()=>{
    const raw = p.locator('.tool-payload pre');
    await raw.waitFor({state:'attached'});
    return JSON.parse(await raw.textContent());
  };
  const act = name=>click('[data-do="book-'+name+'"]');
  const notes = ()=>click('[data-do=topic][data-key=notes]');
  const fill = (key,v)=>p.locator('#action-form [name="'+key+'"]').fill(v);
  const submit = ()=>click('#action-form button[type=submit]');
  const ask = key=>click('[data-do=book-ask][data-key="'+key+'"]');
  const answer = ()=>p.locator('#book-answer').innerText();
  const totals = ()=>p.locator('.book-card .paper-totals dd').allTextContents();
  const cardTitle = '等下一版非 GAAP 指引，再核对需求变化。';
  const selectMU = async ()=>{
    await go('tasks');
    await click('.task[data-id=mu-next]');
    await notes();
    assert.equal(await p.locator('iframe').count(),0);
  };
  const screenshotDesk = async name=>{
    if (process.env.CAGENT_SCREENSHOTS) {
      await p.locator('.toast').waitFor({state:'hidden'});
      await p.evaluate(()=>scrollTo(0,0));
      await shot(name,true);
    }
  };
  async function notebookExercise() {
    await go('watch');
    await click('.snapshot [data-do=instrument]');
    await click('#dialog [data-id=mu-next]');
    await notes();
    assert.equal(await p.locator('.source-row').count(),0);
    // Cancelling navigation must keep the currently visible notebook usable.
    for (const symbol of ['NASDAQ:MU','NASDAQ:CRWV']) {
      await click('#sidebar [data-do=instrument][data-symbol="'+symbol+'"]');
      await click('#dialog [data-do=close]');
      await ask('actual');
      assert.match(await answer(), /待补证/);
    }
    await act('source');
    await act('sample');
    await submit();
    await act('edit');
    assert.equal(await p.locator('#dialog [name=locator]').getAttribute('readonly'),null);
    assert.equal(await p.inputValue('#dialog [name=title]'),'美光季度指引摘要');
    await submit();
    assert.equal(await p.inputValue('#dialog [name=grade]'),'A');
    assert.equal(await p.inputValue('#dialog [name=impact]'),'review');
    await submit();
    assert.equal(await p.locator('.source-row').count(),1);
    await ask('guidance');
    assert.match(await answer(),/56% 至 58%.*\n?.*第 1 行/);
    await screenshotDesk('evidence');
    failLookup = true;
    await ask('actual');
    assert.match(await answer(),/未完成/);
    assert(!/56%/.test(await answer()));
    await ask('actual');
    assert.match(await answer(),/待补证/);
    assert.equal(await p.locator('#book-answer blockquote').count(),0);
    await ask('risk');
    assert.match(await answer(),/第 2 行/);
    await ask('search');
    await fill('query','下游需求');
    await submit();
    assert.match(await answer(),/下游需求恢复/);
    await act('source');
    await act('sample');
    await fill('locator','模拟转载');
    await submit();
    await submit();
    assert.equal(await p.locator('.source-row').count(),1);
    await act('card');
    await fill('thesis',cardTitle);
    await fill('disproof','同口径指引继续下修，推翻需求恢复假设。');
    await fill('next_step','回看正式公告的区间和风险披露。');
    await submit();
    assert.equal(await p.locator('.book-card').count(),1);
    assert.match(await p.locator('.card-refs').innerText(),/v1/);
    await act('paper');
    assert.equal(await p.inputValue('#dialog [name=planned]'),'10');
    await submit();
    assert.deepEqual(await totals(),['10','0','0','10']);
    const fillFour = async ()=>{
      await act('paper');
      await fill('ref','DEMO-01');
      await fill('quantity','4');
      await fill('price','105.25');
      await submit();
      assert.deepEqual(await totals(),['10','4','0','6']);
    };
    await fillFour();
    await fillFour();
    await act('paper');
    await p.selectOption('#dialog [name=action]','cancel');
    await fill('quantity','6');
    await submit();
    assert.deepEqual(await totals(),['10','4','6','0']);
    assert.match(await p.locator('.book-card').innerText(),/105.25/);
    // Leave a second window at v1 before the first window submits v2.
    const second = await p.context().newPage();
    second.setDefaultTimeout(4500);
    second.on('pageerror',err=>errors.push(err.message));
    await second.route('**/*',route=>{
      const r = route.request();
      if (new URL(r.url()).origin === origin) return route.continue();
      if (r.url().split('#')[0] === 'https://www.tradingview-widget.com/embed-widget/advanced-chart/?locale=zh_CN' &&
          r.isNavigationRequest() && r.frame() !== second.mainFrame())
        return route.fulfill({body:'<!doctype html><title>Offline</title>',contentType:'text/html'});
      errors.push('Unapproved network access');
      return route.abort();
    });
    const secondClick = async s=>{
      await second.locator(s).first().click();
      await second.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    };
    await second.goto(url);
    await secondClick('[data-do=nav][data-key=tasks]');
    await secondClick('.task[data-id=mu-next]');
    await secondClick('[data-do=topic][data-key=notes]');
    assert.equal(await second.locator('.source-row').count(),1);
    await click('.source-row summary');
    await act('correct');
    await fill('text','修订后非 GAAP 毛利率指引为 55% 至 57%。\n风险仍在。');
    await submit();
    await submit();
    assert.equal(await p.locator('.source-row').count(),2);
    await secondClick('[data-do=book-ask][data-key=guidance]');
    assert.equal(await second.locator('.source-row').count(),2);
    assert.match(await second.locator('#book-answer').innerText(),/55% 至 57%/);
    await secondClick('#book-answer [data-do=book-original]');
    assert.match(await second.locator('.source-row[open] blockquote').innerText(),/55% 至 57%/);
    await second.close();
    await ask('guidance');
    assert.match(await answer(),/55% 至 57%/);
    assert(!/56% 至 58%/.test(await answer()));
    assert.match(await p.locator('.version-change').innerText(),/已更新至 v2/);
    await click('.card-refs [data-do=book-original]');
    assert.match(await p.locator('#source-1 blockquote').innerText(),/56% 至 58%/);
    await click('#source-1 summary');
    await click('[data-paper-toggle]');
    await screenshotDesk('judgment');
    for (const width of [1024,768,390,320]) await viewport(width);
    await act('paper');
    assert.match(await p.locator('#dialog').innerText(),/全部处理/);
    await click('[data-do=close]');
    await viewport(1440,960);
    await click('[data-do=independent]');
    assert(!/需求恢复假设|DEMO-01|第 2 页/.test(await p.locator('body').textContent()));
    assert.equal(await p.locator('[data-do=topic]').count(),0);
    await click('[data-do=independent]');
    await click('.task[data-id=mu-add]');
    await notes();
    assert.equal(await p.locator('.source-row,.book-card').count(),0);
    await click('#sidebar [data-do=account]');
    await click('[data-do=actor][data-key=b]');
    await selectMU();
    assert.equal(await p.locator('.source-row,.book-card').count(),0);
    await go('today');
    assert.equal(await p.locator('[data-do=due]').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS source, triage, scoped Q&A, exact pinned citations, partial fills, duplicate and cancellation');
  }
  async function afterRestart() {
    await go('today');
    assert.equal(await p.locator('[data-do=due]').count(),1);
    assert.match(await p.locator('[data-do=due]').innerText(),/非 GAAP 指引/);
    await click('[data-do=due]');
    assert.equal(await p.locator('.book-card h3').textContent(),cardTitle);
    assert.deepEqual(await totals(),['10','4','6','0']);
    await act('review');
    await p.selectOption('[name=result]','rejected');
    await fill('note','更正后区间下调，按原约定重新查证。');
    await submit();
    assert.equal(await p.locator('[data-do=due]').count(),0);
    assert.match(await p.locator('.review-result').innerText(),/假设被推翻/);
    await screenshotDesk('review');
    await p.reload();
    await wait();
    await selectMU();
    assert.match(await p.locator('.review-result').innerText(),/按原约定重新查证/);
    assert.equal(await p.locator('[data-do=book-review]').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS restart, due queue, preserved decision, review and no duplicate prompt');
  }
  try {
    await p.goto(url);
    await wait();
    if (restart) { await afterRestart(); return; }
    assert(await p.locator('[data-do=nav][data-key=today][aria-current=page]').isVisible());
    assert(await p.locator('#daily-digest').isVisible());
    assert.equal(await p.locator('iframe').count(),0);
    await go('watch');
    const latest = await result();
    assert.equal(latest.synthetic,true);
    assert.equal(latest.rule.state,'hit');
    assert.equal(latest.values.close,109);
    assert.equal(latest.values.sma20,106.25);
    assert.equal(await p.locator('iframe').count(),0);
    assert.equal(await p.locator('.market-symbol').count(),2);
    assert.match(await p.locator('.uncovered').innerText(),/NVDA/);
    await shot('market');
    await click('[data-do=market-replay]');
    assert.equal(await p.locator('#signal-history tbody tr').count(),12);
    assert.equal(await p.locator('#signal-history tr.amended').count(),1);
    assert.match(await p.locator('#signal-history tr.amended').textContent(),/103.*105.95.*未命中.*109.*106.25.*命中/);
    await shot('replay');
    await click('[data-do=market-replay]');
    await click('.snapshot-fold summary');
    assert.equal(await p.locator('.snapshot tbody tr').count(),20);
    await choose('before');
    const previous = await result();
    assert.equal(previous.rule.state,'miss');
    assert.equal(previous.values.close,103);
    assert.notEqual(previous.trace.digest,latest.trace.digest);
    await choose('short');
    assert.equal((await result()).values.sma20,null);
    assert.equal((await result()).rule.state,'gap');
    assert.equal(await p.locator('.snapshot .signal').textContent(),'待补证');
    await click('[data-paper-toggle]');
    await shot('short');
    await choose('latest');
    await click('[data-do=market-pick][data-symbol="COINBASE:BTCUSD"]');
    const btc = await result();
    assert.equal(btc.rule.state,'miss');
    assert.equal(btc.timeframe,'1w');
    assert.equal(btc.values.close,53400);
    await click('[data-do=reload]');
    assert.deepEqual(await result(),btc);
    await shot('weekly');
    failNext = true;
    await choose('before');
    assert.equal(await p.locator('.snapshot').count(),0);
    await click('#market-review .note button');
    assert.equal((await result()).as_of,previous.as_of);
    assert.deepEqual(writes,['/api/v2/research/demo/session']);
    await choose('latest');
    await click('[data-do=market-pick][data-symbol="NASDAQ:MU"]');
    await click('.tool-payload summary');
    for (const width of [1024,768,741,390,320]) await viewport(width);
    await click('.tool-payload summary');
    await viewport(390,1480);
    await p.locator('.toast').waitFor({state:'hidden'});
    await p.evaluate(()=>scrollTo(0,0));
    await shot('market-phone',true);
    await viewport(1440,960);
    await click('[data-paper-toggle]');
    await click('[data-do=view][data-key=chart]');
    assert.equal(await p.locator('#market-review .snapshot').count(),0);
    assert.equal(await p.locator('iframe').count(),1);
    await click('[data-do=view][data-key=market]');
    assert.deepEqual(await result(),latest);
    await go('log');
    assert.equal(await p.locator('.tool-payload').count(),0);
    assert.deepEqual(errors,[]);
    console.log('PASS synthetic watchlist, revisions, scopes, nulls, offline recovery, mobile, themes and display isolation');
    await notebookExercise();
  } catch(error) {
    console.error(errors);
    await shot('failure');
    throw error;
  } finally {
    await context.close();
  }
}

(async()=>{
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'cagent-lab-test-'));
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    const root = path.join(tmp,'exercise');
    await start(root,url=>exercise(browser,url,false));
    await start(root,url=>exercise(browser,url,true));
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
})().catch(e=>{console.error(e);process.exitCode=1;});
