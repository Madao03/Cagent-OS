/** Chromium navigates a newly seeded offline workbench. Never use a running desk. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const launcher = path.resolve(__dirname,'open_cagent.command');
const widget = 'https://www.tradingview-widget.com/embed-widget/advanced-chart/';
const mu = 'NASDAQ:MU', nv = 'NASDAQ:NVDA', amd = 'NASDAQ:AMD', btc = 'OKX:BTC-USDT';
const spy = 'NYSE:SPY', qqq = 'NASDAQ:QQQ', inboxOnly = 'NASDAQ:UNLINK';
const muQ2 = 'mu-fy25-q2-v1', nvQ4 = 'nvda-fy25-q4-v1', memory = 'nvda-fy25-mem-v1';
const filing = {
  id:907, edition:2, symbol:mu, source:'SEC EDGAR', title:'测试原件 · MU Q2',
  url:'https://www.sec.gov/Archives/edgar/data/723125/000072312525000006/a2025q2ex991-pressrelease.htm',
  published_at:'2025-03-20T21:00:00Z',received_at:'2025-03-20T22:00:00Z'
};
const nvAnnual='https://www.sec.gov/Archives/edgar/data/1045810/000104581025000023/nvda-20250126.htm';

async function run() {
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g3-navigation-'));
  const server=spawn(launcher,['--offline','--no-browser','--root',path.join(tmp,'desk')],{
    cwd:tmp,stdio:['ignore','pipe','inherit'],
    env:{HOME:tmp,TMPDIR:tmp,LANG:'en_US.UTF-8',PATH:'/usr/bin:/bin',PYTHON_DOTENV_DISABLED:'1'}
  });
  const exit=once(server,'exit');
  let browser,timer;
  try {
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('Offline launcher did not become ready')),15000);
      let out='';
      server.stdout.on('data',chunk=>{
        out+=chunk;
        const match=out.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if (match && out.includes('离线缓存')) resolve(match[0]);
      });
      exit.then(()=>reject(Error('Offline launcher exited early')),reject);
    });
    clearTimeout(timer);
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    await exercise(browser,url,false);
    await exercise(browser,url,true);
  } finally {
    clearTimeout(timer);
    server.kill('SIGINT');
    const timeout=setTimeout(()=>server.kill('SIGKILL'),5000);
    try { await exit; } finally {
      clearTimeout(timeout);
      if (browser) await browser.close();
      fs.rmSync(tmp,{recursive:true,force:true});
    }
  }
}

async function exercise(browser,url,chartFixture) {
  const ctx=await browser.newContext({
    viewport:{width:1380,height:930},serviceWorkers:'block',timezoneId:'UTC',colorScheme:'light'
  });
  const origin=new URL(url).origin, errors=[], frames=[];
  // First pass uses the unmodified offline responses. The second uses only
  // intercepted frame fixtures and the corresponding online display settings.
  // The launcher stays offline and no external connection is ever forwarded.
  await ctx.route('**/*',async route=>{
    const req=route.request(), target=new URL(req.url());
    if (chartFixture && target.origin+target.pathname===widget &&
        req.method()==='GET' && req.isNavigationRequest() && req.frame().parentFrame()) {
      frames.push(req.headers());
      return route.fulfill({contentType:'text/html',body:'<!doctype html><title>Isolated chart fixture</title>'});
    }
    const resume=target.pathname==='/api/v2/research/desk/actions' && req.method()==='POST' &&
      req.postDataJSON().action==='resume';
    const session=target.pathname==='/api/v2/research/demo/session' && req.method()==='POST';
    if (target.origin!==origin || (req.method()!=='GET' && !session && !resume)) {
      errors.push(req.method()+' '+target.hostname+target.pathname);
      return route.abort();
    }
    if (chartFixture && target.pathname==='/workbench') {
      const response=await route.fetch({maxRedirects:0});
      const headers=response.headers();
      headers['content-security-policy']=headers['content-security-policy'].replace("frame-src 'none'",'frame-src '+widget);
      return route.fulfill({response,headers});
    }
    if (chartFixture && target.pathname==='/api/v2/research/daily') {
      const response=await route.fetch({maxRedirects:0});
      const json=await response.json();
      json.g1.offline=false;
      json.watchlist.push(...['NYSE:MU','HKEX:00700'].map(instrument=>({instrument,label:'测试标的',group_name:'测试'})));
      json.portfolio.inbox.push({id:901,revision:1,is_latest:true,title:'只来自材料的标的',
        at:filing.received_at,locator:'测试材料',instruments:[inboxOnly],task_ids:[]});
      // A personal NVDA question can be linked to a different public issuer.
      // Restrict synthetic evidence to this browser response, never the DB.
      Object.assign(json.g3.reports[mu].find(r=>r.version===muQ2),
        {doc_id:filing.id,edition:filing.edition});
      json.day.brief.documents=[filing];
      json.day.brief.items=[{
        ...filing,id:908,doc_id:filing.id,instrument:nv,task_id:'g1-nvda',lot:'底仓',
        status:'review',held:true,actions:[],rule:{reason:'测试跨公司关联',line:1},
        baseline:{topic:'hbm',confirmed_at:'2025-03-01T00:00:00Z'},ai:{reason:'待分析'}
      }];
      return route.fulfill({response,json});
    }
    if (chartFixture && target.pathname==='/api/v2/research/brief/document/'+filing.id) {
      return route.fulfill({json:{...filing,locator:'测试定位',text:'演练材料第一行'}});
    }
    return route.continue();
  });
  const p=await ctx.newPage();
  p.setDefaultTimeout(5600);
  p.on('pageerror',error=>errors.push(error.message));
  p.on('response',res=>{
    if (res.status()>=400) errors.push(new URL(res.url()).pathname+' '+res.status());
  });
  ctx.on('page',()=>errors.push('Unexpected new tab'));
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async selector=>{await p.locator(selector).click();await idle();};
  const select=async (selector,value)=>{await p.selectOption(selector,value);await idle();};
  const nav=key=>click('#sidebar nav [data-key="'+key+'"]');
  const tab=key=>click('.hub-tabs [data-key="'+key+'"]');
  const search=async s=>{
    await absent('.r-title .r-chip');
    await p.fill('#r-search',s.toLowerCase());
    assert.deepEqual(await p.locator('#r-instrument option').evaluateAll(opts=>opts.map(o=>o.value)),['',s]);
    await select('#r-instrument',s);
    assert.equal(await p.inputValue('#r-search'),'');
  };
  const pressed=async selector=>assert.equal(await p.getAttribute(selector,'aria-pressed'),'true',selector);
  const absent=async selector=>assert.equal(await p.locator(selector).count(),0,selector);
  const noFrame=()=>absent('iframe');
  const viewport=async (width,height=930)=>{
    await p.setViewportSize({width,height});
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'overflow at '+width);
  };
  const framed=async (instrument,location='#market-chart',interval='D')=>{
    if (!chartFixture) return noFrame();
    assert.equal(await p.locator('iframe').count(),1,'only the current chart should exist');
    const iframe=p.locator(location+' iframe');
    assert(await iframe.isVisible(),'chart visible at '+location);
    const src=new URL(await iframe.getAttribute('src'));
    const config=JSON.parse(decodeURIComponent(src.hash.slice(1)));
    assert.equal(src.origin+src.pathname,widget);
    assert.deepEqual([config.symbol,config.interval],[instrument,interval]);
    assert.equal(await iframe.getAttribute('referrerpolicy'),'no-referrer');
    const frame=await (await iframe.elementHandle()).contentFrame();
    await frame.waitForURL(/^https:\/\/www\.tradingview-widget\.com\//);
    return frame;
  };
  const company=async (s,period)=>{
    await absent('#dialog[open]');
    await absent('.g3-industry,.g1-case,[data-g1=plan],a[href*="/goal01/research"]');
    await pressed('.hub-tabs [data-key=company]');
    assert.equal(await p.getAttribute('nav [aria-current=page]','data-key'),'tasks');
    assert.equal(await p.inputValue('#r-instrument'),s);
    assert((await p.innerText('.r-title h2')).includes(s));
    assert.equal(await p.locator('[data-g1=plansFor]').count(),1);
    assert.equal(await p.getAttribute('[data-g1=plansFor]','data-symbol'),s);
    if (period) assert.equal(await p.inputValue('#r-period'),period);
    const quote=s===btc?'OKX:BTCUSDT':s===spy?'AMEX:SPY':s;
    return framed(quote,'#market-chart',s===btc?'W':'D');
  };
  const sources=async (selector,expected)=>{
    const anchors=await p.locator(selector+' a').all();
    const urls=[];
    for (const a of anchors) {
      // Playwright validates actionability but does not leave the local page.
      await a.click({trial:true});
      const href=new URL(await a.getAttribute('href'));
      urls.push(href.href);
      assert.equal(href.protocol,'https:');
      assert.equal(href.hostname,'www.sec.gov');
      assert.match(await a.getAttribute('rel'),/noreferrer/);
    }
    assert(urls.includes(expected),'missing source '+expected);
  };
  const openEvent=async (selector,id)=>{
    await click(selector);
    await p.locator('#dialog[open]').waitFor();
    assert((await p.innerText('#dialog')).includes(id));
    await sources('#dialog .r-actions',id===memory?nvAnnual:filing.url);
    return p.innerText('#dialog-label');
  };
  const trial=async (eps,pe,output)=>{
    assert.equal(await p.inputValue('#r-eps'),eps);
    assert.equal(await p.inputValue('#r-pe'),pe);
    assert.match(await p.innerText('#r-valuation'),output);
  };
  const plans=async s=>{
    await click('#detail-head [data-g1=plansFor]');
    await noFrame();
    assert.equal(await p.getAttribute('nav [aria-current=page]','data-key'),'log');
    assert.equal(await p.innerText('#g-plans h2'),'交易计划 · '+s);
    assert.equal(await p.getAttribute('#g-plans [data-g1=plan]','data-symbol'),s);
    const names=await p.locator('#g-plans .g-item h3').allInnerTexts();
    assert(names.every(name=>name.startsWith(s.split(':')[1]+' · ')));
    assert.equal(names.length,[mu,btc].includes(s)?1:0);
    if (s===mu) {
      await click('#g-plans [data-do=record]');
      await pressed('.hub-tabs [data-key=cases]');
      assert.equal(await p.getAttribute('.r-topic-links [data-g1=plansFor]','data-symbol'),mu);
      await click('.r-topic-links [data-do=hub-entity]');
      await company(mu);
      await click('#detail-head [data-g1=plansFor]');
    }
    await click('#g-plans [data-g1=showAll]');
    assert.equal(await p.locator('#g-plans .g-item').count(),2);
  };
  try {
    await p.goto(url);
    await p.locator('#g1 .g-tape .g-bar').waitFor();
    await idle();
    if (!chartFixture) assert.match(await p.innerText('#g1 .g-tape .g-bar'),/离线缓存/);
    await noFrame();
    await click('#g1 [data-m-view=chart]');
    await framed(mu,'.g-tv');
    if (chartFixture) {
      await click('#m-filings > summary');
      await click('#brief-zone .br-card [data-brief=proof][data-item="907"]');
      const originalProof=await p.innerText('#dialog');
      await sources('#dialog',filing.url);
      await click('#dialog .icon-btn');
      await click('#brief-zone .br-card [data-do=hub-entity]');
      await company(mu,muQ2);
      await click('#r-evidence .r-selected[data-source-doc="907"] [data-g3-proof]');
      assert.equal(await p.innerText('#dialog .quoted span:last-child'),'演练材料第一行');
      assert.equal(await p.innerText('#dialog'),originalProof);
      await click('#dialog .icon-btn');
      await nav('today');
      await click('#g1 [data-m-view=chart]');
    }
    await click('.g-chart [data-do=hub-entity]');
    await company(mu);
    await plans(mu);
    await nav('watch');
    await click('#g1 table [data-g1=pick][data-symbol="'+nv+'"]');
    await framed(nv,'.g-tv');
    await click('.g-chart [data-do=hub-entity]');
    await company(nv);
    await plans(nv);
    // Neither ETF is seeded as a watch, task or holding. The market view
    // offers a direct research action for each configured quote.
    for (const [section,originList,s] of [['today','.g-tape',spy],['watch','#g1 table',qqq]]) {
      await nav(section);
      if (section==='today') await click('#g1 [data-m-view=chart]');
      await click(originList+' [data-g1=pick][data-symbol="'+s+'"]');
      await click('.g-chart [data-do=hub-entity]');
      await company(s);
      await absent('#r-financial,#r-model,.r-event');
      await plans(s);
    }
    await nav('tasks');
    await pressed('.hub-tabs [data-key=company]');
    if (chartFixture) await viewport(320);
    await search(mu);
    const original=await company(mu);
    await select('#r-period',muQ2);
    await company(mu,muQ2);
    assert.equal(await p.innerText('#r-period option:checked'),'FY2025 Q2 · v1');
    if (chartFixture) assert.match(await p.innerText('#r-financial'),/已核对本地公告 v2/);
    await click('.r-checks summary');
    assert.match(await p.innerText('.r-checks summary'),/核对七组金额/);
    assert.equal(await p.locator('.r-checks tr').count(),7);
    await sources('#r-financial',filing.url);
    assert.match(await p.getAttribute('.r-wide','aria-label'),/NASDAQ:MU FY2025 Q2.*1,583/);
    await click('[data-study=jump][data-place=model]');
    await p.fill('#r-eps','4');
    await p.fill('#r-pe','-1');
    await trial('4','-1',/正数/);
    await p.fill('#r-pe','20');
    await trial('4','20',/\$80/);
    await click('[data-basis=adjusted]');
    await absent('.r-sankey');
    await trial('','',/等待/);
    await p.fill('#r-eps','6');
    await p.fill('#r-pe','21');
    await trial('6','21',/\$126/);
    await click('[data-basis=reported]');
    await trial('4','20',/\$80/);
    await select('#r-period','mu-fy25-q1-v1');
    await trial('','',/等待/);
    await select('#r-period',muQ2);
    await trial('4','20',/\$80/);
    if (original) assert(!original.isDetached(),'chart lost on period or basis change');
    const title=await openEvent('.r-event[data-id="'+muQ2+'"]',muQ2);
    assert.equal(await p.locator('#dialog .r-event-path').count(),2);
    await click('#dialog [data-symbol="'+mu+'"]');
    await company(mu,muQ2);
    await click('.r-sections [data-study=graph]');
    await pressed('.hub-tabs [data-key=industry]');
    await pressed('[data-industry-node=MU]');
    await noFrame();
    if (original) assert(original.isDetached(),'company frame survived departure');
    await absent('#r-instrument,#r-model');
    await click('[data-industry-scope=mem]');
    assert.equal(await openEvent('[data-event-id="'+muQ2+'"]',muQ2),title);
    await click('#dialog .icon-btn');
    await openEvent('[data-event-id="'+memory+'"]',memory);
    await click('#dialog [data-symbol="'+nv+'"]');
    await company(nv,nvQ4);
    await trial('','',/等待/);
    assert.match(await p.getAttribute('.r-wide','aria-label'),/NASDAQ:NVDA FY2025 Q4.*22,091/);
    await select('#r-period','nvda-fy27-q3-v1');
    assert.match(await p.innerText('.r-checks summary'),/核对六组金额/);
    assert.equal(await p.locator('.r-checks tr').count(),6);
    await select('#r-period',nvQ4);
    await click('#r-position [data-study=graph]');
    await pressed('[data-industry-node=NVDA]');
    await click('[data-industry-scope=all]');
    await click('[data-industry-node=MU]');
    await click('[data-industry-topic]');
    assert.equal(await p.inputValue('#dialog [name=instrument]'),mu);
    assert.match(await p.inputValue('#dialog [name=question]'),/美光.*HBM/);
    await click('#dialog .icon-btn');
    await click('[data-industry-company=MU]');
    await company(mu,muQ2);
    await trial('4','20',/\$80/);
    if (chartFixture) await viewport(1380);
    await select('#r-instrument',amd);
    await company(amd);
    await absent('#r-period,#r-model,#r-position,.r-event,#r-financial,[data-study=graph]');
    assert.match(await p.innerText('#detail-head'),/暂缺/);
    if (chartFixture) {
      await select('#r-instrument','NYSE:MU');
      await framed('NYSE:MU');
      await absent('#r-financial,#r-evidence .r-event,[data-source-doc],[data-g1=plansFor]');
      await select('#r-instrument','HKEX:00700');
      assert.equal(await p.inputValue('#r-instrument'),'HKEX:00700');
      await framed('HKEX:700');
      await absent('#r-period,#r-financial,#r-model,#r-evidence .r-event,[data-source-doc]');
      const count=frames.length;
      await select('#r-instrument',inboxOnly);
      assert.match(await p.innerText('#r-evidence'),/只来自材料的标的/);
      await noFrame();
      assert.equal(frames.length,count,'an incoming file must not trigger a chart request');
    }
    await select('#r-instrument',btc);
    await company(btc);
    await plans(btc);
    await nav('tasks');
    await search(mu);
    await company(mu,muQ2);
    await trial('4','20',/\$80/);
    await tab('inbox');
    await noFrame();
    if (chartFixture) {
      await click('#r-filings [data-source-doc="907"] [data-do=hub-entity]');
      assert(await p.isVisible('#r-evidence .r-selected[data-source-doc="907"]'));
    } else await tab('company');
    await company(mu,muQ2);
    for (const width of [768,390,320,1380]) {
      await viewport(width);
      await framed(mu);
      assert(await p.isVisible(width<800?'.r-ledger':'.r-wide'));
    }
    await tab('industry');
    await noFrame();
    for (const width of [768,390,320,1380]) await viewport(width);
    await tab('cases');
    await click('#workspace [data-do=new]');
    assert.deepEqual(await p.locator('#dialog [name=kind] option').evaluateAll(opts=>opts.map(o=>o.value)),
      ['mu_guidance','btc_weekly']);
    await click('#dialog .icon-btn[data-do=close]');
    await tab('industry');
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key=b]');
    await nav('tasks');
    await search(mu);
    await select('#r-period',muQ2);
    await trial('','',/等待/);
    assert.equal(ctx.pages().length,1);
    assert.equal(!!frames.length,chartFixture);
    assert(frames.every(h=>!h.authorization&&!h.cookie&&!h.referer));
    assert.deepEqual(errors,[]);
    console.log('PASS:',chartFixture?'stubbed chart lifecycle':'offline navigation',
      '· native companies, sector, evidence, scoped trial, filtered portfolio and actor reset');
  } catch (error) {
    if (errors.length) console.error('Browser errors',errors);
    throw error;
  } finally {
    await ctx.close();
  }
}

run().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
