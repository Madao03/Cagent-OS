/** Offline, temporary workbench. Exercise the same symbol across all four views. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const mu='NASDAQ:MU', nv='NASDAQ:NVDA', amd='NASDAQ:AMD', other='NYSE:MU';
const added='HKEX:00700', group='甲的观察组', alias='甲的 <em>独立</em> 别名';
const api='/api/v2/research';

async function exercise(browser,url){
  const ctx=await browser.newContext({viewport:{width:1440,height:920},serviceWorkers:'block',colorScheme:'light'});
  const origin=new URL(url).origin,errors=[],writes=[];
  let prices=false;
  await ctx.route('**/*',async route=>{
    const req=route.request(),target=new URL(req.url());
    if(target.origin!==origin){
      errors.push('External request to '+target.hostname);
      return route.abort();
    }
    if(req.method()!=='GET'&&target.pathname!==api+'/demo/session'){
      const action=req.postDataJSON().action;
      const allowed=target.pathname===api+'/desk/actions'&&['watch','unwatch','resume'].includes(action)||
        target.pathname===api+'/commands'&&action==='create';
      if(!allowed||req.method()!=='POST'){
        errors.push('Unexpected write to '+target.pathname);
        return route.abort();
      }
      writes.push(action);
    }
    // Offline quotes are normally unavailable. Vary only the displayed change
    // percentages in one browser response to check sorting and missing rows.
    if(prices&&target.pathname===api+'/daily'){
      const response=await route.fetch({maxRedirects:0}),json=await response.json();
      for(const [s,change_pct] of [[mu,1],[nv,-3],[amd,7]]){
        Object.assign(json.g1.quotes[s],{status:'ok',change_pct});
      }
      return route.fulfill({response,json});
    }
    return route.continue();
  });
  const p=await ctx.newPage();
  p.setDefaultTimeout(5500);
  p.on('pageerror',err=>errors.push(err.message));
  p.on('response',r=>{if(r.status()>=400)errors.push(new URL(r.url()).pathname+' '+r.status());});
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async s=>{await p.locator(s).click();await idle();};
  const select=async (s,value)=>{await p.selectOption(s,value);await idle();};
  const field=name=>p.locator('#dialog [name='+name+']');
  const submit=async()=>{
    await click('#dialog [type=submit]');
    assert(!await p.locator('dialog').isVisible(),await p.innerText('dialog .warning'));
  };
  const nav=key=>click('nav [data-key='+key+']');
  const tab=async key=>assert.equal(await p.getAttribute('nav [aria-current=page]','data-key'),key);
  const absent=async s=>assert.equal(await p.locator(s).count(),0,s);
  const rail=(s,kind='hub-entity')=>'.rail-watch [data-do='+kind+'][data-symbol="'+s+'"]';
  const watchAction=async(s,kind)=>{
    const tools='.g-tracks .m-row-tools[data-row="'+s+'"]';
    if(!await p.locator(tools).evaluate(n=>n.open))await click(tools+' > summary');
    await click(tools+' [data-do='+kind+'][data-symbol="'+s+'"]');
  };
  const codes=()=>p.locator('.g-tracks button.g-watch').evaluateAll(rows=>rows.map(r=>r.dataset.symbol));
  const options=()=>p.locator('#r-instrument option').evaluateAll(rows=>rows.map(r=>r.value).filter(Boolean));
  const layout=async width=>{
    await p.setViewportSize({width,height:920});
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'horizontal overflow at '+width);
  };
  const company=async s=>{
    await tab('tasks');
    await absent('dialog[open],.r-title .r-chip,[data-g1=plan],.g3-industry');
    assert.equal(await p.getAttribute('.hub-tabs [aria-pressed=true]','data-key'),'company');
    assert.equal(await p.inputValue('#r-instrument'),s);
    assert((await p.innerText('.r-title h2')).includes(s));
    assert.equal(await p.getAttribute('.r-title [data-do]','data-symbol'),s);
    assert.equal(await p.getAttribute('#view-heading [data-do=manual]','data-symbol'),s);
  };
  const plans=async (entry,s)=>{
    await absent('#main [data-g1=plan],#main [data-g1=cancel],#main [data-g1=resolve]');
    await click(entry);
    await tab('log');
    assert.equal(await p.innerText('#g-plans h2'),'交易计划 · '+s);
    assert.equal(await p.innerText('#g-review h2'),'信号复核 · '+s);
    await click('#g-plans [data-g1=plan]');
    assert.equal(await field('instrument').inputValue(),s);
    await click('dialog .icon-btn');
    await click('#g-plans [data-g1=showAll]');
    assert.equal(await p.innerText('#g-plans h2'),'交易计划');
  };
  const owner=async id=>{
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key='+id+']');
    await tab('today');
  };
  try {
    await p.goto(url);await p.waitForSelector('.g-tracks');await idle();
    const state=()=>p.evaluate(()=>({universe:board.g1.universe,plans:board.g1.plan,book:board.g1.book.positions}));
    const initial=await state();
    await watchAction(nv,'hub-entity');
    await company(nv);
    await click(rail(amd));await company(amd);
    await absent(rail(amd,'instrument'));
    await click(rail(nv,'instrument'));
    assert.equal(await p.getAttribute('.hub-tabs [aria-pressed=true]','data-key'),'cases');
    await click(rail(nv));await company(nv);
    await click('#view-heading [data-do=manual]');
    await field('question').fill('第二个独立问题');
    await field('note').fill('演练记录');
    await submit();
    assert.equal(await p.innerText(rail(nv,'instrument')),'2');
    await click(rail(nv));await company(nv);
    await click(rail(nv,'instrument'));
    assert.equal(await p.locator('dialog [data-do=record]').count(),2);
    assert.match(await p.innerText('dialog'),/第二个独立问题/);
    await click('dialog .icon-btn');
    await p.fill('#r-search','micron');
    assert((await options()).includes(mu));
    if((await options()).length===1)await p.press('#r-search','Enter');else await select('#r-instrument',mu);
    await idle();await company(mu);
    await p.fill('#r-search','nyse:mu');
    const unknownRows=await options();
    assert.equal(unknownRows.filter(s=>s===other).length,1);
    assert(unknownRows.every(s=>s.startsWith(other)),'other venues must not enter a qualified search');
    await select('#r-instrument',other);await company(other);
    await absent('#r-financial,.r-sankey,[data-g1=plansFor],iframe');
    await click('.r-title [data-do=watch]');
    assert(await field('instrument').evaluate(x=>x.readOnly));
    assert.equal(await field('instrument').inputValue(),other);
    assert.equal(await p.locator('#action-form input[name=label]:visible').count(),0);
    await field('group_name').fill(group);
    await submit();await company(other);
    await click('.r-title [data-do=unwatch]');
    await click('dialog .icon-btn');await company(other);
    // New watches derive a name automatically. Only a deliberate edit may set a private alias.
    await nav('today');
    await watchAction(other,'watch');
    assert(await field('instrument').evaluate(x=>x.readOnly));
    assert.equal(await field('instrument').inputValue(),other);
    assert.equal(await field('group_name').inputValue(),group);
    assert((await field('label').inputValue()).trim());
    await field('label').fill(alias);await submit();
    await watchAction(other,'hub-entity');await company(other);
    await p.fill('#r-search','不存在的标的');
    assert.equal(await p.isDisabled('#r-instrument'),true);
    await absent('dialog[open]');
    await p.fill('#r-search','nyse:mu');
    assert.deepEqual(await options(),[other], 'qualified saved code must take priority over longer public symbols');
    await p.fill('#r-search','mu');
    assert.deepEqual((await options()).sort(),[mu,other]);
    await p.press('#r-search','Enter');await idle();
    assert.equal(await p.inputValue('#r-instrument'),'','ambiguous ticker must not pick a venue');
    await select('#r-instrument',mu);await company(mu);
    await p.fill('#r-search','别名');await select('#r-instrument',other);
    await company(other);await absent('.r-title h2 em');
    assert((await p.innerText('.r-title h2')).includes(alias));
    await click('.rail-watch [data-g1=manageWatch]');
    await tab('today');
    await select('#g-watch-group',group);
    assert.deepEqual(await codes(),[other]);
    await click('.g-today [data-do=watch]:not([data-symbol])');
    assert.equal(await field('group_name').inputValue(),group);
    await field('instrument').fill(added.toLowerCase());
    assert.equal(await p.locator('#action-form input[name=label]:visible').count(),0);
    await submit();
    assert.deepEqual((await codes()).sort(),[added,other]);
    await watchAction(added,'watch');
    assert.equal(await field('instrument').inputValue(),added);
    await field('label').fill('编辑后的名称');await field('group_name').fill('算力');await submit();
    assert.deepEqual(await codes(),[other]);
    await select('#g-watch-group','算力');
    assert((await codes()).includes(added));
    assert.match(await p.innerText('.g-tracks'),/编辑后的名称/);
    for(const width of [320,390,740,1065,1440])await layout(width);
    await click('[data-paper-toggle]');await layout(320);
    await watchAction(added,'unwatch');await submit();
    assert(!(await codes()).includes(added));
    await select('#g-watch-group','');
    await watchAction(other,'hub-entity');await company(other);await layout(320);
    await p.fill('#r-search','英伟达');await select('#r-instrument',nv);await company(nv);
    await layout(320);
    await plans('#detail-head [data-g1=plansFor]',nv);
    await nav('watch');
    await absent('#main [data-do=watch],#main [data-do=unwatch],#main #g-plans,#main #g-review');
    await click('#g1 table [data-g1=pick][data-symbol="'+amd+'"]');
    await plans('.g-chart [data-g1=plansFor]',amd);
    await layout(1440);await nav('today');
    await click('.g-tracks button.g-watch[data-symbol="'+mu+'"]');
    await plans('#view-heading [data-g1=plansFor]',mu);
    await nav('today');
    assert.deepEqual(await state(),initial);
    prices=true;await click('#view-heading [data-do=reload]');
    await click('.g-controls [data-g1=sort]');
    assert.deepEqual((await codes()).slice(0,3),[amd,mu,nv]);
    await click('.g-controls [data-g1=sort]');
    assert.deepEqual((await codes()).slice(0,3),[nv,mu,amd]);
    prices=false;
    await click('[data-do=independent]');
    await absent('.rail-watch,.g-tracks,#r-search');
    assert.doesNotMatch(await p.textContent('body'),/甲的观察组|别名|第二个独立问题/);
    await click('[data-do=independent]');
    await owner('b');
    await absent(rail(other));
    assert.doesNotMatch(await p.textContent('body'),/甲的观察组|别名|第二个独立问题/);
    await nav('tasks');assert(!(await options()).includes(other));
    await owner('a');await click(rail(other));await company(other);
    await click('.r-title [data-do=unwatch]');await submit();
    await company(other);await absent(rail(other));
    assert.equal(await p.locator('.r-title [data-do=watch]').count(),1);
    await nav('today');assert(!(await codes()).includes(other));
    assert.deepEqual(writes.filter(x=>x!=='resume'),['create','watch','watch','watch','watch','unwatch','unwatch']);
    assert.equal(ctx.pages().length,1);
    assert.deepEqual(errors,[]);
    console.log('PASS offline watch groups, sorting, symbol research, separate topics, portfolio plans, isolated owners and mobile themes');
  } catch(error) {
    if(errors.length)console.error('Browser errors',errors);
    throw error;
  } finally {
    await ctx.close();
  }
}

async function run(){
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g2-watch-'));
  const server=spawn(path.join(__dirname,'open_cagent.command'),['--offline','--no-browser','--root',path.join(tmp,'desk')],{
    cwd:tmp,stdio:['ignore','pipe','inherit'],
    env:{HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',PYTHON_DOTENV_DISABLED:'1'}
  });
  const exit=once(server,'exit');
  let timer,browser;
  try {
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('Offline startup timed out')),15000);
      let output='';
      server.stdout.on('data',chunk=>{
        output+=chunk;
        const match=output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if(match&&output.includes('离线缓存'))resolve(match[0]);
      });
      exit.then(()=>reject(Error('Offline launcher exited early')),reject);
    });
    clearTimeout(timer);
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    await exercise(browser,url);
  } finally {
    clearTimeout(timer);
    server.kill('SIGINT');
    const timeout=setTimeout(()=>server.kill('SIGKILL'),5000);
    try {await exit;} finally {
      clearTimeout(timeout);
      if(browser)await browser.close();
      fs.rmSync(tmp,{recursive:true,force:true});
    }
  }
}

run().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
