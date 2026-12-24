/** Real Chrome against a fresh local lab. No external network or personal data. */
'use strict';
const {chromium} = require('playwright');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {spawn} = require('node:child_process');
const {once} = require('node:events');

async function run() {
  const dir = fs.mkdtempSync(path.join(os.tmpdir(),'cagent-catchup-'));
  const child = spawn(path.join(__dirname,'open_research_lab.command'),
    ['--no-browser','--root',path.join(dir,'exercise')],{stdio:['ignore','pipe','inherit']});
  const exit = once(child,'exit');
  let browser;
  const errors = [];
  try {
    const url = await new Promise((resolve,reject)=>{
      let buf='';
      const timer=setTimeout(()=>reject(Error('startup timed out')),12500);
      child.stdout.on('data',chunk=>{
        buf+=chunk;
        const m=buf.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+\s/);
        if(m){clearTimeout(timer);resolve(m[0].trim());}
      });
      exit.then(()=>{clearTimeout(timer);reject(Error('lab closed'));});
    });
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    const context=await browser.newContext({viewport:{width:1440,height:940},colorScheme:'light',serviceWorkers:'block'});
    const origin=new URL(url).origin;
    await context.route('**/*',route=>{
      const r=route.request(), u=new URL(r.url());
      if (u.origin===origin) return route.continue();
      if(r.url().split('#')[0]==='https://www.tradingview-widget.com/embed-widget/advanced-chart/?locale=zh_CN' &&
        r.isNavigationRequest() && r.frame().parentFrame())return route.fulfill({body:'<!doctype html><title>Offline fixture</title>',contentType:'text/html'});
      errors.push(u.hostname);return route.abort();
    });
    const start=async()=>{
      const p=await context.newPage();
      p.on('pageerror',err=>errors.push(err.message));
      p.setDefaultTimeout(4800);
      await p.goto(url);await p.locator('#daily-digest').waitFor();
      return p;
    };
    const first=await start(), stale=await start();
    const click=async(sel,p=first)=>{await p.locator(sel).first().click();await p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));};
    const nav=k=>click('[data-do=nav][data-key="'+k+'"]');
    const tab=k=>click('[data-do=hub-tab][data-key="'+k+'"]');
    const submit=()=>click('#action-form [type=submit]');
    const fill=(k,v)=>first.fill('#dialog [name="'+k+'"]',v);
    const sizes=async()=>{
      for (const width of [1440,930,768,390,320]){
        await first.setViewportSize({width,height:900});
        assert(await first.evaluate(()=>document.body.scrollWidth<=innerWidth),'horizontal overflow at '+width);
      }
      await first.setViewportSize({width:1440,height:940});
    };
    const shot=async(name,fullPage=false)=>{
      if(!process.env.CAGENT_SCREENSHOTS)return;
      await first.locator('.toast').waitFor({state:'hidden'});
      await first.evaluate(()=>scrollTo(0,0));
      await first.screenshot({path:path.join(process.env.CAGENT_SCREENSHOTS,name+'.png'),fullPage});
    };
    assert.deepEqual(await first.locator('nav .navitem').evaluateAll(bs=>bs.map(b=>b.getAttribute('aria-label'))),['今日','研究','看盘','组合']);
    assert.equal(await first.locator('iframe').count(),0);
    assert.match(await first.innerText('#daily-digest'),/未开启监控/);
    await sizes();await shot('today-empty');
    await click('[data-do=hub-proof]');assert.match(await first.innerText('#dialog'),/复算一致/);await click('[data-do=close]');
    await click('[data-do=hub-portfolio]');
    await fill('instrument','NASDAQ:MU');await fill('label','美光');await fill('quantity','12');await fill('currency','USD');
    await submit();
    assert.match(await first.innerText('#workspace'),/12 单位/);
    await click('[data-do=hub-position]:not([data-id])');
    await fill('instrument','HKEX:100');await fill('label','同名标的');await fill('quantity','3');await fill('currency','HKD');
    await submit();
    await sizes();await shot('portfolio');
    await nav('tasks');await tab('inbox');
    await click('[data-do=hub-capture]');
    await fill('title','原文待整理');await fill('locator','模拟投递 01');await fill('text','仅供测试。<b>请区分版本</b>');
    await submit();
    assert.match(await first.innerText('#workspace'),/未归类/);
    await click('[data-do=hub-source]');assert.match(await first.innerText('#dialog'),/<b>请区分版本<\/b>/);
    await click('[data-do=hub-link]');
    await first.check('#dialog [name=targets][value=mu-core]');
    await submit();
    await click('[data-do=hub-capture]');
    await fill('title','美光季度指引 · 测试');await fill('locator','模拟投递 02');await fill('text','本季非 GAAP 毛利率指引 56% 至 58%。');
    await fill('symbols','NASDAQ:MU');await submit();
    await click('[data-do=checkpoint]',stale);
    await click('#action-form [type=submit]',stale);
    assert.match(await stale.innerText('.toast'),/有新内容/);
    await stale.close();
    await tab('industry');await click('[data-do=hub-industry][data-key="半导体"]');
    assert.match(await first.innerText('#workspace'),/美光季度指引/);
    await click('[data-do=hub-industry][data-key="算力"]');
    assert(!/美光季度指引/.test(await first.innerText('#workspace')));
    await tab('company');await click('[data-do=hub-entity][data-symbol="HKEX:100"]');
    assert.equal(await first.locator('iframe').count(),0);
    assert(!/美光季度指引/.test(await first.innerText('#detail-body')));
    await click('[data-do=hub-entity][data-symbol="NASDAQ:MU"]');
    assert.equal(await first.locator('iframe').count(),1);
    await sizes();
    await nav('today');await shot('today',true);
    await click('[data-paper-toggle]');
    await first.setViewportSize({width:390,height:844});await shot('today-mobile');
    await first.setViewportSize({width:1440,height:940});
    await sizes();
    await click('.hub-lot [data-do=record]');
    await click('[data-do=topic][data-key=notes]');
    await click('[data-do=book-ask][data-key=guidance]');
    assert.match(await first.innerText('#book-answer'),/56% 至 58%/);
    await click('#book-answer [data-do=hub-source]');
    assert.match(await first.innerText('#dialog'),/模拟投递 02/);await click('[data-do=close]');
    await click('[data-do=book-card]');
    await first.locator('[name=inbox_ids]').last().check();
    await fill('thesis','等待核对原件');await fill('disproof','出现相反修订');await fill('next_step','核对公司原表');
    await submit();
    assert.equal(await first.locator('.book-card [data-do=hub-source]').count(),1);
    await nav('today');assert.equal(await first.locator('[data-do=due]').count(),1);
    await click('[data-do=independent]');
    assert(!/模拟投递|原文待整理|同名标的|等待核对原件/.test(await first.locator('body').textContent()));
    await click('#sidebar [data-do=account]');await click('[data-do=actor][data-key=b]');
    assert.equal(await first.locator('#daily-digest').count(),1);
    assert(!/原文待整理|同名标的|美光季度指引|等待核对原件/.test(await first.locator('body').textContent()));
    assert.deepEqual(errors,[]);
    console.log('PASS: four views, Today, holdings, coverage, unassigned intake, filtered groups, linked evidence, two-window ack, private cards, desktop and mobile');
  }catch(err){console.error(errors);throw err;}
  finally{
    if(browser)await browser.close();
    child.kill('SIGINT');
    const kill=setTimeout(()=>child.kill('SIGKILL'),4000);
    await exit;clearTimeout(kill);
    fs.rmSync(dir,{recursive:true,force:true});
  }
}
run().catch(err=>{console.error(err);process.exitCode=1;});
