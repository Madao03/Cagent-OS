/** Offline browser acceptance. Uses the actual local app, worker, SQLite and UI.
 * Only the clock and SEC response are controlled. All identifiers and plans are synthetic.
 * Run from this checkout with Playwright available to node (e.g. via NODE_PATH).
 */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const project = path.resolve(__dirname, '..');
const serve = String.raw`
import asyncio, os, secrets, sys, time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from cagent_os.research import active_brief, brief_demo, desk_store, portfolio, workbench
from cagent_os.research.desk_demo import _local_sockets_only, _serve
from cagent_os.interfaces.http import routes_brief

sys.addaudithook(_local_sockets_only)
root, attempt, epoch = Path(sys.argv[1]), int(sys.argv[2]), float(sys.argv[3])
class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return cls.fromtimestamp(epoch + (2 * 86400 if attempt >= 2 else 0), tz)
for module in (workbench, active_brief, brief_demo, desk_store, portfolio, routes_brief):
    module.datetime = Clock

calls = 0
def collector(symbol, cursor):
    global calls
    calls += 1
    if attempt == 2 and calls == 2:
        # Keep the check open until the browser has actually observed it.
        end = time.monotonic() + 9
        while not (root.parent / 'finish-check').exists() and time.monotonic() < end:
            time.sleep(.035)
    assert symbol == 'NASDAQ:MU'
    if attempt:
        assert cursor == 'checked-edition-v1', 'Failed to retain previous cursor'
        if attempt == 1:
            raise TimeoutError('simulated timeout')
        return {'cursor': 'checked-edition-v1', 'has_more': False, 'events': []}
    assert cursor is None
    event = dict(
        source='fixture', symbol=symbol, event_id='synthetic-mu-revenue', title='模拟业绩公告 · UI 验收',
        url='https://example.invalid/source', locator='离线模拟原文 · 收入表',
        occurred_at='2026-12-17', published_at='2026-12-17T21:02:00+00:00',
        received_at=(Clock.now(UTC) - timedelta(minutes=30)).isoformat(),
        text='Fiscal Q1 2027 Highlights\n•Revenue of $63.61 billion versus $54.23 billion for the prior quarter and $13.64 billion for the same period last year\n<script>untrusted()</script>',
    )
    return {'events': [event], 'cursor': 'checked-edition-v1', 'has_more': False}

app, key = brief_demo.create_brief_app(root, collector=collector, interval=3600, receipts=[])
os.environ['JWT_SECRET_KEY'] = secrets.token_urlsafe(64)
async def run():
    server = asyncio.create_task(_serve(app, key, open_browser=False))
    # Check the persisted result before creating a browser page or making any HTTP request.
    for _ in range(300):
        if hasattr(app.state, 'brief'):
            report = app.state.brief.read('demo-a', Clock.now(UTC))
            if report['feeds'] and report['feeds'][0]['status'] == ['updated', 'failed', 'quiet', 'quiet'][attempt]:
                assert len(report['documents']) == len(report['items']) == 1
                if attempt == 3:
                    app.state.brief.desk.mutate("demo-a", dict(
                        task_id=active_brief.PILOT_TASK, request_id="local-missing",
                        action="request_evidence", expected_version=1,
                        note="补业务拆分附表",
                    ), Clock.now(UTC))
                print('OFFLINE_READY', flush=True)
                break
        if server.done(): break
        await asyncio.sleep(0.02)
    await server
try:
    asyncio.run(run())
except KeyboardInterrupt:
    pass
`;

async function launch(tmp, attempt, epoch, exercise) {
  const proc = spawn(path.join(project, '.venv/bin/python'), [
    '-IB', '-c', serve, path.join(tmp, 'workspace'), String(attempt), String(epoch / 1000),
  ], {
    cwd: tmp,
    env: {HOME:tmp, TMPDIR:tmp, PATH:'/usr/bin:/bin', LANG:'en_US.UTF-8', PYTHON_DOTENV_DISABLED:'1'},
    stdio:['ignore','pipe','inherit'],
  });
  const exit = once(proc, 'exit');
  try {
    const url = await new Promise((resolve,reject) => {
      let output = '';
      const timer = setTimeout(()=>reject(Error('Fixture did not finish background check '+attempt)),12000);
      proc.stdout.on('data',chunk=>{
        output+=chunk;
        const match = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+\s/);
        if (match && output.includes('OFFLINE_READY')) {
          clearTimeout(timer);
          resolve(match[0].trim());
        }
      });
      exit.then(()=>{clearTimeout(timer);reject(Error('Test server stopped before acceptance'));});
    });
    await exercise(url);
  } finally {
    proc.kill('SIGINT');
    const timer=setTimeout(()=>proc.kill('SIGKILL'),5000);
    await exit;
    clearTimeout(timer);
  }
}

async function scenario(browser, url, attempt, now, tmp) {
  const context = await browser.newContext({viewport:{width:1380,height:960},timezoneId:'UTC',colorScheme:'light',serviceWorkers:'block'});
  const errors=[], mutations=[];
  await context.route('**/*',route=>{
    const req=route.request(), target=new URL(req.url());
    if(target.origin!==new URL(url).origin) {
      errors.push('Unexpected remote request: '+target.hostname);
      return route.abort();
    }
    if(req.method()!=='GET'&&!target.pathname.endsWith('/demo/session')) mutations.push(target.pathname);
    return route.continue();
  });
  const p=await context.newPage();
  p.on('pageerror',e=>errors.push(e.message));
  await p.clock.setFixedTime(new Date(now));
  p.setDefaultTimeout(5000);
  const wait=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  let clicks=0;
  const click=async sel=>{
    await p.locator(sel).first().click();
    clicks++;
    await wait();
  };
  const submit=()=>click('#action-form [type=submit]');
  const act=a=>click('[data-brief="'+a+'"]');
  const heading=()=>p.innerText('#view-heading');
  const zone=()=>p.innerText('#brief-zone');
  const privateNote='仅甲可见的交付条件';
  const sizes=async()=>{
    for(const width of [320,390,768,1380]){
      await p.setViewportSize({width,height:900});
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'page overflow at '+width);
      if(await p.locator('dialog[open]').count()) {
        assert(await p.locator('dialog[open]').evaluate(d=>d.scrollWidth<=d.clientWidth),'dialog overflow at '+width);
      }
    }
  };
  try {
    await p.goto(url);
    await p.locator('#brief-zone .br-source').waitFor();
    await wait();
    assert.deepEqual(mutations,[]);
    assert.equal(clicks,0);
    assert.match(await p.innerText('.br-scope'),/模拟测试原件/);
    assert(!/真实公开原件/.test(await zone()));
    assert.equal(await p.locator('nav [aria-current=page]').getAttribute('data-key'),'today');
    if(attempt===0){
      assert.match(await zone(),/已取得新原件/);
      assert.match(await zone(),/17\.30%/);
      assert.match(await zone(),/20%/);
      assert.match(await zone(),/AI 待分析/);
      assert(!/AI 草稿/.test(await zone()));
      assert.match(await zone(),/原判断/);
      assert.match(await zone(),/下一步/);
      assert.equal(await p.locator('.br-card').count(),1);
      assert.equal(await p.locator('.br-lines').count(),0);
      await sizes();
      await act('proof');
      assert.equal(clicks,1);
      assert.match(await p.innerText('#dialog'),/离线模拟原文/);
      assert.match(await p.innerText('#dialog'),/63\.61.*54\.23.*17\.30/);
      assert.match((await p.locator('#dialog .br-lines .quoted').allTextContents()).join(' '),/Revenue of/);
      assert.equal(await p.locator('.br-lines script').count(),0);
      await sizes();
      await click('#dialog [data-do=close]');
      await click('[data-do=checkpoint]');await submit();
      assert.match(await heading(),/0 项更新/);
      assert.equal(await p.locator('.br-card').count(),1);
      assert.equal(await p.locator('.br-state').textContent(),'需要复核');
      const beforeWait=clicks;
      await act('snooze');
      assert(await p.inputValue('[name=until]'));
      assert(await p.inputValue('#dialog [name=note]'));
      await submit();
      assert.equal(clicks-beforeWait,2);
      assert.match(await zone(),/继续等待/);
      assert.match(await p.innerText('.toast'),/已记录/);
      assert.equal(await p.locator('.br-card').count(),0);
      assert.deepEqual(mutations,['/api/v2/research/desk/actions','/api/v2/research/brief/act']);
      console.log('PASS unopened-page receipt, original line, manual read vs disposition, wait default: 0 / 1 / 2 clicks, no transcription');
    } else if(attempt===1){
      assert.match(await zone(),/检查未完成/);
      assert.match(await zone(),/超时/);
      assert.match(await zone(),/继续等待/);
      assert(!/已检查 · 无新增/.test(await zone()));
      assert.equal(await p.locator('.br-card').count(),0);
      assert(!/暂无 UTC/.test(await p.innerText('.br-source')));
      console.log('PASS source timeout visible after restart, old wait retained');
    } else {
      assert.match(await zone(),/已检查 · 无新增/);
      assert.match(await zone(),/等待到期/);
      if(process.env.BRIEF_SHOTS)await p.locator('#brief-zone').screenshot({path:path.join(process.env.BRIEF_SHOTS,'waiting-due.png')});
      assert.equal(await p.locator('.br-card').count(),1);
      assert.match(await heading(),/0 项更新/);
      await click('[data-paper-toggle]');
      await sizes();
      await act('request_evidence');
      await p.fill('#dialog [name=note]',privateNote);
      await submit();
      assert.match(await zone(),/待补证/);
      assert((await zone()).includes(privateNote));
      await act('confirm');await submit();
      assert.match(await zone(),/维持判断/);
      assert.equal(await p.locator('.br-card').count(),0);
      await act('history');
      assert((await p.innerText('#dialog')).includes(privateNote));
      await click('#dialog [data-do=close]');
      await click('#sidebar [data-do=account]');await click('[data-do=actor][data-key=b]');
      assert(!/AI 存储需求若已转为交付|仅甲可见的交付条件/.test(await p.locator('body').textContent()));
      assert.match(await zone(),/未触发/);
      assert.match(await zone(),/12%/);
      assert.equal(await p.locator('.br-card').count(),0);
      await act('poll');
      await p.locator('.br-source').filter({hasText:'正在补查'}).waitFor();
      assert(await p.locator('[data-brief=poll]').isDisabled());
      assert(!/已检查 · 无新增/.test(await p.innerText('.br-source')));
      fs.writeFileSync(path.join(tmp,'finish-check'),'go');
      await p.locator('.br-source').filter({hasText:'已检查 · 无新增'}).waitFor();
      assert.equal(await p.locator('.br-card').count(),0);
      assert(!/仅甲可见的交付条件/.test(await zone()));
      console.log('PASS two-day due, recovery/no additional evidence, request evidence, human confirmation, private A vs B and visible in-progress recheck');
    }
    assert.deepEqual(errors,[]);
  } finally {
    await context.close();
  }
}

async function independentFollowup(browser, url) {
  const p=await browser.newPage({viewport:{width:1380,height:960},serviceWorkers:'block'});
  const errors=[];
  p.on('pageerror',e=>errors.push(e.message));
  await p.route('**/*',route=>{
    const u=new URL(route.request().url());
    if (u.origin===new URL(url).origin)return route.continue();
    if (u.hostname==='www.tradingview-widget.com')return route.fulfill({body:'',contentType:'text/html'});
    errors.push(u.hostname);
    return route.abort();
  });
  p.setDefaultTimeout(5000);
  try {
    await p.goto(url);
    const row=p.locator('#workspace [data-do=select]').filter({hasText:'补业务拆分附表'});
    await row.waitFor();
    assert.match(await p.innerText('#brief-zone'),/已检查 · 无新增/);
    await row.click();
    await p.locator('#detail-body .focusbox [data-do=confirm]').click();
    await p.locator('#action-form [type=submit]').click();
    await p.locator('#dialog').waitFor({state:'hidden'});
    await p.reload();
    await p.locator('#brief-zone .br-source').waitFor();
    assert.equal(await row.count(),0);
    assert.match(await p.locator('#brief-zone').textContent(),/维持判断/);
    assert.deepEqual(errors,[]);
    console.log('PASS closed-page recheck, separate local gap survives confirmed filing and remains actionable after restart');
  } finally { await p.close(); }
}

(async()=>{
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-active-check-'));
  let browser;
  try{
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    const epoch=Date.UTC(2026,11,21,12);
    for(const attempt of [0,1,2]){
      await launch(tmp,attempt,epoch,url=>scenario(browser,url,attempt,epoch+(attempt===2?172800000:0),tmp));
    }
    await launch(tmp,3,epoch,url=>independentFollowup(browser,url));
  }finally{
    if(browser)await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
})().catch(error=>{console.error(error);process.exitCode=1;});
