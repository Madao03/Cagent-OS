/** Isolated browser exercise. Real app and DB; only provider responses and time are controlled. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {pathToFileURL}=require('node:url');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require('playwright');
const project=path.resolve(__dirname,'..');
const server=String.raw`
import asyncio,os,secrets,sys
from datetime import UTC,datetime,date,timedelta
from pathlib import Path
from cagent_os.research import g1_demo,g1_market
from cagent_os.research.desk_demo import _local_sockets_only, _serve
sys.addaudithook(_local_sockets_only)
tmp=Path(sys.argv[1])
times=['2027-01-08T12:00Z','2027-01-08T22:01Z','2027-01-11T22:01Z']
def clock():
    return datetime.fromisoformat(times[int((tmp/'clock').read_text())])
g1_market._now=clock
def source(symbol,start):
    rows=[]
    day=max(start,date(2026,3,1))
    while day <= clock().date():
        slot=g1_market.session(symbol,day)
        if slot and slot[1] <= clock():
            price=123 if day==date(2027,1,8) else 92
            if symbol=='NASDAQ:MU': price=800
            rows.append([day.isoformat(),price,price+2,price-1,price,10550])
        day+=timedelta(days=1)
    return rows
g1_market._fetch=source
def filings(sym,cursor):
    return {'cursor':'empty','has_more':False,'events':[]}
app,key=g1_demo.create_goal_app(tmp/'isolated',clock=clock,collector=filings,interval=3600)
os.environ['JWT_SECRET_KEY']=secrets.token_urlsafe(64)
async def run():
    job=asyncio.create_task(_serve(app,key,False))
    for i in range(3):
        while not (tmp/('begin-'+str(i))).exists():
            if job.done(): await job
            await asyncio.sleep(.03)
        if i:
            (tmp/'next-clock').write_text(str(i))
            (tmp/'next-clock').replace(tmp/'clock')
        while not hasattr(app.state,'g1') or app.state.g1.updating or not app.state.g1.last_cycle:
            if job.done(): await job
            await asyncio.sleep(.03)
        if i:
            # Simulate the scheduler firing after the page is gone. No HTTP
            # request is used to fetch, evaluate, record or deliver the signal.
            for s in g1_market.SYMBOLS:
                await asyncio.to_thread(app.state.g1.market.refresh,s,clock())
            await asyncio.to_thread(app.state.g1.evaluate)
        (tmp/('ready-'+str(i))).touch()
    await job
try: asyncio.run(run())
except KeyboardInterrupt: pass
`;
const pause=ms=>new Promise(resolve=>setTimeout(resolve,ms));
const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g1-ui-'));
async function tick(i){
  fs.writeFileSync(path.join(tmp,'begin-'+i),'');
  for(let n=0;n<300;++n){
    if(fs.existsSync(path.join(tmp,'ready-'+i)))return;
    await pause(50);
  }
  throw Error('No scheduled result '+i);
}
(async()=>{
  fs.writeFileSync(path.join(tmp,'clock'),'0');
  const child=spawn(path.join(project,'.venv/bin/python'),['-IB','-c',server,tmp],{cwd:tmp,
    env:{HOME:tmp,TMPDIR:tmp,LANG:'en_US.UTF-8',PATH:'/usr/bin:/bin',PYTHON_DOTENV_DISABLED:'1'},stdio:['ignore','pipe','inherit']});
  const exited=once(child,'exit');
  let timer,browser;
  const errors=[];
  try{
    const url=await new Promise((resolve,reject)=>{
      let log='';
      timer=setTimeout(()=>reject(Error('Goal01 startup timeout')),14000);
      child.stdout.on('data',buf=>{
        log+=buf;const found=log.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+\s/);
        if(found)resolve(found[0].trim());
      });
      exited.then(()=>reject(Error('Local service stopped early')));
    });
    clearTimeout(timer);
    await tick(0);
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    const context=await browser.newContext({viewport:{width:1430,height:1040},timezoneId:'UTC',colorScheme:'light',serviceWorkers:'block'});
    await context.route('**/*',r=>{
      const u=new URL(r.request().url());
      if(u.origin===new URL(url).origin||u.protocol==='file:')return r.continue();
      if(u.hostname==='www.tradingview-widget.com')return r.fulfill({body:'',contentType:'text/html'});
      errors.push(u.hostname);return r.abort();
    });
    context.on('page',p=>p.on('pageerror',e=>errors.push(e.message)));
    let p;
    async function open(i){
      p=await context.newPage();p.setDefaultTimeout(6000);
      await p.clock.setFixedTime(new Date(i?'2027-01-11T22:01:00Z':'2027-01-08T12:00:00Z'));
      await p.goto(url);await p.locator('#g1 .g-tape').waitFor();
      assert.match(await p.innerText('#g1'),/8\/8/);
    }
    const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    const click=async sel=>{await p.locator(sel).first().click();await idle()};
    const submit=async()=>{await click('#action-form [type=submit]');if(await p.locator('dialog[open]').count())throw Error(await p.innerText('dialog .warning'))};
    const form=(k,v)=>p.fill('#action-form [name='+k+']',v);
    const nav=k=>click('nav [data-key='+k+']');
    const chart=()=>p.locator('#g1 .g-quote .g-tv iframe');
    async function checkChart(symbol,interval,theme='light'){
      assert.equal(await p.locator('.g-canvas').count(),0);
      assert.equal(await p.locator('.g-tv').count(),1,'no separate TradingView panel');
      assert.equal(await p.locator('iframe').count(),1,'only the inline chart should be mounted');
      assert(await chart().isVisible(),'chart should be inside the quote card');
      const src=new URL(await chart().getAttribute('src'));
      assert.equal(src.origin,'https://www.tradingview-widget.com');
      const config=JSON.parse(decodeURIComponent(src.hash.slice(1)));
      assert.deepEqual([config.symbol,config.interval,config.theme],[symbol,interval,theme]);
    }
    async function widths(withChart=false){
      for(const width of [320,390,768,1440]){
        await p.setViewportSize({width,height:920});
        assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow '+width);
        if(withChart){
          const box=await chart().boundingBox();
          assert(box&&box.width>200&&box.height>200&&box.x>=0&&box.x+box.width<=width,'chart layout '+width);
        }
      }
    }
    await open(0);
    assert.deepEqual(await p.locator('nav [data-do=nav]').evaluateAll(bs=>bs.map(b=>b.getAttribute('aria-label'))),['今日','研究','策略','组合']);
    assert.equal(await p.locator('iframe').count(),0,'news should not mount a chart');
    await click('#g1 [data-m-view=chart]');
    await checkChart('NASDAQ:MU','D');
    await widths(true);
    const holdings=await p.locator('#g1 .g-quote:has(.g-watch)').boundingBox();
    const quote=await p.locator('#g1 .g-quote:has(.g-tv)').boundingBox();
    assert(quote.x>=holdings.x+holdings.width&&quote.y===holdings.y,'chart beside holdings on desktop');
    // A reinserted iframe can keep its DOM identity but lose drawings and zoom.
    const original=await (await chart().elementHandle()).contentFrame();
    await original.waitForURL(/^https:\/\/www\.tradingview-widget\.com\//);
    await original.evaluate(()=>window.mockDrawing=true);
    for(const action of ['[data-g1=sort]','[data-g1=filter][data-key=held]','#view-heading [data-do=reload]']){
      await click(action);
      assert(!original.isDetached()&&await original.evaluate(()=>window.mockDrawing),'chart reset after '+action);
    }
    assert.equal(await p.locator('button.g-watch').count(),3);
    await p.setViewportSize({width:390,height:920});
    await click('[data-g1=pick][data-symbol="OKX:BTC-USDT"]');
    await checkChart('OKX:BTCUSDT','D');
    await p.waitForFunction(()=>{
      const box=document.querySelector('#g1 .g-tv iframe').getBoundingClientRect();
      return box.top>=0&&box.bottom<=innerHeight;
    });
    await p.setViewportSize({width:1440,height:920});
    await click('[data-g1=period][data-key="1w"]');
    assert.match(await p.innerText('#g1'),/OKX:BTC-USDT/);
    assert.match(await p.locator('.g-tv iframe').getAttribute('title'),/OKX:BTCUSDT/);
    await checkChart('OKX:BTCUSDT','W');
    await click('[data-g1=period][data-key="1mo"]');
    await checkChart('OKX:BTCUSDT','M');
    await click('[data-paper-toggle]');await checkChart('OKX:BTCUSDT','M','dark');
    await click('[data-paper-toggle]');await checkChart('OKX:BTCUSDT','M');
    await click('[data-g1=detail]');
    assert.match(await p.innerText('dialog'),/MA100/);
    await click('dialog [data-do=close]');
    await click('.m-queue [data-g1=todo]:not([data-plan])');
    await form('title','检查客户验收的模拟证据');
    await p.selectOption('#dialog [name=task_id]','g1-nvda');
    await submit();
    assert.match(await p.innerText('#g1'),/检查客户验收/);
    const todo='.g-task:has-text("检查客户验收")';
    await click(todo+' [data-g1=move]');
    await form('due','2027-01-07');await submit();
    await click(todo+' [data-g1=history]');assert.match(await p.innerText('#dialog'),/改期/);
    await click('dialog [data-do=close]');
    await click(todo+' [data-do=record]');
    assert.match(await p.innerText('#detail-head'),/NVDA/);
    await nav('today');
    await click(todo+' [data-g1=done]');
    await click('[data-g1=pick][data-symbol="NASDAQ:NVDA"]');
    assert.equal(await p.locator('[data-g1=plan]').count(),0);
    await click('#view-heading [data-g1=plansFor]');
    assert.equal(await p.getAttribute('nav [aria-current=page]','data-key'),'log');
    assert.equal(await p.innerText('#g-plans h2'),'交易计划 · NASDAQ:NVDA');
    await click('#g-plans [data-g1=plan]');
    assert.equal(await p.locator('#action-form [name=instrument]').inputValue(),'NASDAQ:NVDA');
    await p.selectOption('#action-form [name=lot_id]',{label:'底仓 · 16 USD'});
    await form('threshold','100');await click('#dialog summary');await form('thesis','甲的验收假设');await form('invalidation','交付推迟');
    await form('next_question','订单能否确认收入');
    await form('alternative','保留现金对照');
    await submit();
    await nav('log');
    assert.equal(await p.locator('.g-tv iframe').count(),0);
    assert.match(await p.innerText('#g1'),/甲的验收假设/);
    await widths();await p.close();
    await tick(1);await tick(2);
    await open(2);
    await p.getByText('曾触发，现已离开条件区间').first().waitFor();
    assert.equal(await p.locator('[data-g1=resolve]').count(),0);
    await click('[data-g1=reviewFor][data-symbol="NASDAQ:NVDA"]');
    assert.equal(await p.innerText('#g-review h2'),'信号复核 · NASDAQ:NVDA');
    assert.equal(await p.locator('[data-g1=resolve][data-action=ack]').count(),1);
    await click('[data-g1=resolve][data-action=wait]');await form('note','等待管理层更新');await submit();
    await nav('watch');await widths(true);
    await checkChart('NASDAQ:MU','D');
    await click('#g1 table [data-g1=pick][data-symbol="NASDAQ:NVDA"]');
    await click('#g1 .g-quote [data-g1=period][data-key="1w"]');
    await checkChart('NASDAQ:NVDA','W');
    assert.match(await p.innerText('#g1'),/样本广度/);
    await p.getByText(/历史成分与公司行动/).click();
    assert.match(await p.innerText('#g1'),/SPY 期末持有/);
    assert.match(await p.innerText('#g1'),/仅供核对，不参与筛选/);
    await click('button[data-g1=detail]');assert.match(await p.innerText('dialog'),/MACD/);await click('dialog [data-do=close]');
    await nav('tasks');await click('[data-do=hub-tab][data-key=company]');
    await p.fill('#r-search','美光');
    assert.deepEqual(await p.locator('#r-instrument option').evaluateAll(opts=>opts.map(o=>o.value)),['','NASDAQ:MU']);
    await p.selectOption('#r-instrument','NASDAQ:MU');await idle();
    assert.equal(await p.inputValue('#r-instrument'),'NASDAQ:MU');
    await widths();
    // Research now renders in the workbench. Exercise the archived standalone
    // route separately to preserve the original review's compatibility check.
    await p.locator('#r-financial .r-wide').waitFor();
    assert.match(await p.innerText('#detail-head'),/HBM/);
    assert.equal(await p.locator('#detail-head [data-g1=plansFor]').count(),1);
    assert.equal(await p.locator('#main [data-g1=plan]').count(),0);
    const href='/goal01/research#company/MU';
    let sample=await context.newPage();await sample.goto(new URL(href,url).href);
    await sample.getByText(/美光科技/).first().waitFor({timeout:4000});await sample.close();
    await click('#sidebar [data-do=account]');await click('[data-do=actor][data-key=b]');await nav('log');
    assert(!/甲的验收假设|保留现金对照|等待管理层更新/.test(await p.locator('body').textContent()));
    await p.goto(pathToFileURL(path.join(project,'docs/CAGENTOS_2_ROADMAP.html')).href);
    for(let i=1;i<=5;i++){
      await click('nav a[href="#goal-0'+i+'"]');await p.locator('article#goal-0'+i+':visible').waitFor();
      await widths();await click('[data-paper-toggle]');
    }
    assert.deepEqual(errors,[]);
    console.log('PASS goal01 daily, charts, to-do reschedule→research, private plan, closed-page trigger→pullback→wait, strategy, research archive, two owners, roadmap and 320–1440 px layouts');
  }finally{
    clearTimeout(timer);if(browser)await browser.close();child.kill('SIGINT');
    const kill=setTimeout(()=>child.kill('SIGKILL'),5000);await exited;clearTimeout(kill);
    fs.rmSync(tmp,{recursive:true,force:true});
  }
})().catch(e=>{console.error(String(e.stack||e).replace(/#demo=[\w-]+/g,'[redacted]'));process.exitCode=1});
