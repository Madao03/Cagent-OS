/** M01-T02: fresh offline 04D, never reads an existing workspace or contacts providers.
 * The first pass is unmodified. Only labeled cases intercept GET /daily.
 * Run from the project checkout. STATUS_SCREEN_DIR optionally captures panels.
 */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {randomInt} = require('node:crypto');
const {once} = require('node:events');
const fs = require('node:fs'), os = require('node:os'), path = require('node:path');
const {chromium} = require('playwright');

const AAPL = 'NASDAQ:AAPL', MU = 'NASDAQ:MU', other = 'NYSE:MU';
const daily = '/api/v2/research/daily';
const shotDir = process.env.STATUS_SCREEN_DIR;
let stage = 'launch';

async function launch(exercise, demo=false){
  const root = fs.mkdtempSync(path.join(os.tmpdir(), 'cagent-status-'));
  const env = {HOME:root, TMPDIR:root, PATH:'/usr/bin:/bin', LANG:'en_US.UTF-8'};
  const child = spawn(path.resolve(demo?'scripts/open_cagent.command':'scripts/try_dual.command'),
    [...(demo?['--offline']:[]),'--no-browser','--root',path.join(root,'dual')],{cwd:root,env,stdio:['ignore','pipe','ignore']});
  const exit=once(child,'exit');
  let timer, browser;
  try {
    let text='';
    const url=await new Promise((ok,no)=>{
      timer=setTimeout(()=>no(Error('startup timeout')),24000);
      child.stdout.on('data',chunk=>{
        text+=chunk;
        const result=demo
          ? text.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/)
          : text.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if(result)ok(result[0]);
      });
      exit.then(()=>no(Error('unexpected shutdown')),no);
    });
    clearTimeout(timer);
    const codes=Array.from(text.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),m=>m[1]);
    if(!demo)assert.equal(new Set(codes).size,2);
    browser=await chromium.launch({channel:'chrome',env,
      args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    await exercise(browser,url,codes);
  } finally {
    clearTimeout(timer);
    if(browser)await browser.close();
    if(child.exitCode===null)child.kill('SIGINT');
    const stop=setTimeout(()=>child.kill('SIGKILL'),5000);
    try{await exit;}finally{clearTimeout(stop); fs.rmSync(root,{recursive:true,force:true});}
  }
}

async function member(browser,url,code,phone){
  const origin=new URL(url).origin,context=await browser.newContext({
    viewport:phone?{width:390,height:900}:{width:1440,height:960},
    serviceWorkers:'block', isMobile:phone, hasTouch:phone, colorScheme:phone?'light':'dark',
    timezoneId:phone?'Asia/Shanghai':'UTC'
  });
  let fixture=null,injected=0;
  const writes=[],errors=[];
  await context.routeWebSocket('**/*',s=>{errors.push('websocket');s.close();});
  await context.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());
    if(u.origin===origin&&!u.pathname.includes('/demo/')){
      if(req.method()==='GET'){
        if(u.pathname===daily&&fixture){
          const response=await r.fetch({maxRedirects:0});
          assert(response.ok());
          const data=await response.json(); patchBoard(data,fixture);++injected;
          return r.fulfill({response,json:data});
        }
        return r.continue();
      }
      if(req.method()==='POST'){
        if(['/api/v1/auth/login','/api/v1/auth/logout','/api/v1/auth/register'].includes(u.pathname))return r.continue();
        if(u.pathname==='/api/v2/research/desk/actions'&&req.postDataJSON().action==='watch'&&!fixture){
          writes.push(req.postDataJSON().instrument);
          return r.continue();
        }
      }
    }
    errors.push('unexpected request');
    return r.abort();
  });
  const p=await context.newPage();
  context.on('page',()=>errors.push('popup'));
  p.on('pageerror',()=>errors.push('page error'));
  p.setDefaultTimeout(9000);
  const loc=selector=>p.locator(selector);
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  async function click(selector){
    const el=loc(selector).first();
    if(phone)await el.tap();else await el.click();
    await idle();
  }
  async function loaded(){
    await loc('#app').waitFor();
    await p.waitForFunction(()=>board?.g2?.strategy && board?.g1?.quotes);
    await idle();await safe();
  }
  async function safe(){
    assert.deepEqual(errors,[]);
    assert.equal(await loc('iframe[src*="tradingview"]').count(),0);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
  }
  async function study(id){
    if(!await loc('#r-search').isVisible())await click('nav:visible [data-key=tasks]:visible');
    await loc('#r-search').fill(id);
    const expected=({'苹果':AAPL,aapl:AAPL,mu:MU,'MU':MU})[id]||id;
    if(await loc('#r-instrument option:not([value=""])').count()>1)await loc('#r-instrument').selectOption(expected);
    else await loc('#r-search').press('Enter');
    await idle();
    assert.equal(await loc('#r-instrument').inputValue(),expected);
    await safe();
  }
  const row=id=>'.g-tracks button.g-watch[data-symbol="'+id+'"]';
  async function today(id){
    if(!await loc('.g-tracks').isVisible())await click('nav:visible [data-key=today]:visible');
    if(id){
      await click(row(id));
      assert.equal(await loc(row(id)).getAttribute('aria-pressed'),'true');
    }
    await safe();
  }
  async function add(id,term){
    const entry=await loc('#m-start').isVisible()?'#m-start [data-do=watch]':'#g1 .m-add[data-do=watch]';
    await click(entry);
    await loc('#action-form input[name=instrument]').fill(term);
    await click('#action-form [role=option][data-symbol="'+id+'"]');
    assert.equal(await loc('#action-form input[name=instrument]').inputValue(),id);
    await click('#action-form [type=submit]');
    await loc('#dialog').waitFor({state:'hidden'});
    await loaded();
    assert(await loc(row(id)).isVisible());
  }
  async function apply(value){
    fixture=value;
    const old=injected;
    await click('#view-heading [data-do=reload]');
    await loaded();
    assert(value?injected>old:injected===old);
  }
  async function facts(){
    return p.evaluate(()=>({
      plan:board.g1.plan,positions:board.g1.book.positions,
      watch:board.watchlist.map(w=>w.instrument),alerts:board.g2.strategy_alerts,
      edition:board.g2.strategy.edition,tasks:board.items.length,memory:board.g3.memory.items.length
    }));
  }
  await p.goto(url);
  await click('[data-member-mode=register]');
  const username=phone?'status.beta':'status.alpha',pin=String(randomInt(100000,1000000));
  for(const [key,val] of Object.entries({invitation_code:code,username,pin,repeat:pin})){
    await loc('#member-auth [name='+key+']').fill(val);
  }
  await click('#member-auth [type=submit]');await loaded();
  assert.equal(injected,0);
  async function loginHere(target){
    await target.click('[data-member-mode=login]');
    await target.loc('#member-auth [name=username]').fill(username);
    await target.loc('#member-auth [name=pin]').fill(pin);
    await target.click('#member-auth [type=submit]');
    await target.loaded();
  }
  return {p,loc,clearFixture(){fixture=null;},symbol:loc('#action-form input[name=instrument]'),today,study,row,safe,click,loaded,idle,add,apply,facts,loginHere,writes,errors,injected:()=>injected};
}

// Deliberately different from each other: candle close, availability, feed poll, workspace cycle.
const closed='2026-12-16T21:00:00+00:00',checked='2026-12-17T01:42:00+00:00';
function patchBoard(data,scenario){
  const g=data.g1,q=g.quotes[MU];
  const {status='ok',withBar=['ok','stale'].includes(status),states=[],issue=false,offline=true}=scenario;
  data.as_of='2026-12-17T03:00:00+00:00';
  g.offline=offline;
  g.issue=issue?'本轮个人收盘检查未完成，等待补查':null;
  g.last_cycle='2026-12-17T02:58:00+00:00';
  if(scenario.unchecked)g.last_cycle=null;
  if(scenario.tooEarly)g.last_cycle='2026-10-31T02:58:00+00:00';
  q.status=status;
  q.reason=({error:'模拟来源失败',pending:'等待首次行情更新',stale:'模拟缓存已滞后'})[status]||'';
  q.checked_at=scenario.unchecked?null:checked;
  if(scenario.lateQuote)q.checked_at='2026-12-17T02:59:00+00:00';
  if(scenario.gaps){
    q.gaps=['2026-10-01T20:00:00+00:00'];
    q.reason='历史缺少 1 个交易日，指标只用连续样本';
  }
  q.price=withBar?242.25:null;
  q.as_of=withBar?closed:null;
  q.change_pct=withBar?0:null;
  if(withBar){
    q.periods['1d']=[{open:242,high:250,low:240,close:q.price,volume:100000,
      opened_at:'2026-12-16T14:30:00+00:00',ends_at:closed,available_at:'2026-12-16T21:35:00+00:00',
      revision:1,closed:true}];
    q.counts['1d']=1;
    Object.assign(q.indicators['1d'],{close:q.price,sample_count:1,sma20:0,ema20:220.25,rsi14:0,macd:'0'});
    if(scenario.future)q.as_of='2027-02-19T21:00:00+00:00';
    if(scenario.badDate)q.as_of='2026-02-30T20:00:00Z';
    if(scenario.badCCY)q.currency='EUR';
    if(scenario.naive)q.as_of='2026-12-16T21:00:00';
    if(scenario.zero)q.price=0;
    if(scenario.source)q.source=scenario.source;
    if(scenario.invalid)q[scenario.invalid]=null;
  }
  if(scenario.nullQuote)g.quotes[MU]=null;
  const make=(state,id,instrument=MU)=>({
    plan_id:id, task_id:'simulated-'+id, instrument, state,threshold:'295',period:'1d',
    relation:'close_above',currency:'USD',source:q.source, price:status==='ok'?q.price:null,
    distance_pct:null,reason:'模拟个人条件',created_at:'2026-11-01T10:00:00+00:00',
    expires_at:'2027-01-01T10:00:00+00:00'
  });
  // A plan on another venue with the same ticker never belongs to this instrument.
  g.plan.plans=[...states.map((state,index)=>make(state,index+1)),make('watching',177,other)];
  g.plan.triggers=scenario.unhandled?[{
    trigger_id:1,plan_id:scenario.unhandled,task_id:'simulated-1',instrument:MU,action:scenario.action||null,corrected:!!scenario.corrected,
    still_met:null,ends_at:closed,available_at:'2026-12-16T21:35:00+00:00',revision:1,value:'299'
  }]:[];
}

const panel=id=>'[data-market-status][data-symbol="'+id+'"]:visible';
const noCondition=/未设(?:置)?(?:价格)?条件|未开启|尚无条件|未设定/;
const chartOff=/离线|未开放|未映射/;
const offWatch=/离线|待补查|暂停|待检查/;
const cached=/收盘|缓存/;
const unknown=/未接入行情|未覆盖/;
const fallback=/待补查|待检查|待核|暂停/;
const selected=['catalog','chart','quote','plan'];
async function check(m,id,expect,name){
  const root=m.loc(panel(id));
  await root.waitFor({timeout:2600});
  assert.equal(await m.loc('[data-market-status]:visible').count(),1);
  const values={};
  for(const axis of selected){
    const cell=root.locator('[data-status='+axis+']');
    assert.equal(await cell.count(),1);
    assert(await cell.isVisible());
    values[axis]=(await cell.innerText()).replace(/\s+/g,' ').trim();
    assert(values[axis]);
    if(expect[axis])assert.match(values[axis],expect[axis],axis+' expectation');
  }
  if(expect.time){
    assert.match(values.quote,/242[.]25/,'previous close must remain visible');
    assert.match(values.quote,/USD/,'currency missing');
    assert.match(values.quote,/3\s*\/\s*4/,'zero numbers count while strings do not');
    if(expect.gaps)assert.match(values.quote,/缺口|历史.*缺/);
    if(expect.source){
      assert(values.quote.includes(expect.source));
      assert.equal(await root.locator('em[data-probe]').count(),0);
    }else assert.match(values.quote,/Nasdaq/);
    assert.match(values.quote,/2026-12-16 21:00 UTC/,'use the last daily close');
    assert.doesNotMatch(values.quote,/2026-12-17 01:42 UTC|2026-12-17 02:58 UTC/,'poll and scheduler times are not close times');
  }else{
    assert.doesNotMatch(values.quote,/242[.]25|2027-02-19|2026-12-16 21:00 UTC|2026-12-17 01:42 UTC|2026-12-17 02:58 UTC|1970-01-01|Invalid Date/);
  }
  if(expect.noReview)assert.doesNotMatch(values.plan,/待复核|需要复核/);
  if(expect.noLatest)assert.doesNotMatch(values.quote,/最新收盘|实时/);
  if(!expect.watching)assert.doesNotMatch(values.plan,/监控中|正在监控/);
  assert.doesNotMatch(await root.innerText(),/NaN|undefined|Invalid Date/);
  assert.equal(await root.locator('[data-status] iframe, input, form').count(),0);
  const overflow=await root.evaluate(el=>[el,...el.querySelectorAll('[data-status]')].some(n=>n.clientWidth && n.scrollWidth>n.clientWidth+1));
  assert.equal(overflow,false,'horizontal overflow');
  await m.safe();
  if(name&&shotDir){
    assert.equal(await root.locator('[name=pin],[name=username],[type=password]').count(),0);
    assert(!/邀请码|PIN|Token|密码|status\.(alpha|beta)/i.test(await root.innerText()));
    await root.screenshot({path:path.join(shotDir,name+'.png'),animations:'disabled'});
  }
  return values;
}

async function verify(browser,url,codes){
  stage='register disposable members';
  const [a,b]=await Promise.all(codes.map((code,n)=>member(browser,url,code,n===1)));
  const initial=await a.facts(),second=await b.facts();
  assert.deepEqual(initial.watch,[]);assert.deepEqual(second.watch,[]);
  stage='real desktop Apple research preview';
  await a.study('苹果');
  assert.equal(await a.loc('#r-instrument').inputValue(),AAPL);
  assert.match(await a.loc('.r-title .r-label').innerText(),/仅目录.*未接入行情/);
  assert.equal(await a.loc('[data-study=judge],[data-g1=plansFor],#r-financial').count(),0);
  assert.deepEqual(await a.facts(),initial);
  const apple={catalog:/仅目录/,chart:chartOff,quote:unknown,plan:noCondition};
  const view=await check(a,AAPL,apple,'real-apple-research');
  await a.click('.r-title [data-do=watch]');
  assert(await a.symbol.evaluate(el=>el.readOnly));
  await a.click('#action-form [type=submit]');
  await a.loc('#dialog').waitFor({state:'hidden'});
  await a.p.reload();await a.loaded();
  const appleRow=a.loc(a.row(AAPL));
  assert.match(await appleRow.innerText(),/未覆盖|未接入行情/);
  assert.equal((await appleRow.locator('.m-num').first().innerText()).trim(),'—');
  assert.deepEqual(await a.facts(),{...initial,watch:[AAPL]});
  stage='real desktop Apple Today';
  await a.today(AAPL);
  const row=await check(a,AAPL,apple,'real-apple-today');
  for(const field of ['catalog','quote','plan'])assert.equal(row[field],view[field],'Today and Research show the same '+field);
  await a.click('[data-m-view=chart]');
  assert(!await a.loc('.g-chart [data-g1=detail]').count());
  await check(a,AAPL,apple);
  console.log('PASS real 04D Apple preview, watch save and refresh, unknown price, offline chart');
  stage='real MU pending without plans';
  await a.add(MU,'Micron');await a.today(MU);
  assert.equal(await a.p.evaluate(symbol=>board.g1.quotes[symbol].status,MU),'pending');
  const mu={catalog:/可搜索/,quote:/等待首次|待取数|未取数/,plan:noCondition,chart:chartOff};
  await check(a,MU,mu,'real-mu-no-history');
  await a.today(AAPL);await check(a,AAPL,apple);
  await a.study('mu');await check(a,MU,mu);
  assert.deepEqual(a.writes,[AAPL,MU]);
  assert.equal(a.injected(),0);
  console.log('PASS real 04D MU awaiting first quote, switching instruments, no live charts');
  stage='real mobile Apple research and direct Today add';
  await b.p.setViewportSize({width:320,height:844});
  await b.study('aapl');await check(b,AAPL,apple,'real-mobile-preview');
  await b.today();await b.add(AAPL,'aapl');await b.today(AAPL);
  await check(b,AAPL,apple,'real-mobile-today');
  assert.deepEqual(await b.facts(),{...second,watch:[AAPL]});
  assert.equal(b.injected(),0);
  assert.deepEqual(b.writes,[AAPL]);
  console.log('PASS real 04D touch layout at 320px, independent member mutation, no external calls');

  stage='real manual unknown instrument in Research';
  await a.study('HKEX:00700');
  await check(a,'HKEX:00700',{catalog:/手工|手动|自定义/,chart:chartOff,quote:unknown,plan:noCondition});
  assert.deepEqual(a.writes,[AAPL,MU]);
  await a.today(MU);
  console.log('PASS real 04D manual research preview without invented price or watch addition');

  // UI projection only. Do not save any simulated status, plan, quote or candle.
  const beforeControlled=await a.facts();
  const source='验证 <em data-probe>价格</em> & 标识';
  const scenarios=[
    ['no quote record',{nullQuote:true},{quote:unknown,plan:noCondition}],
    ['offline cached + no own condition',{},{quote:cached,time:true,plan:noCondition},'fixture-no-condition'],
    ['history gap plus current daily close',{gaps:true,states:['gap']},{quote:cached,time:true,plan:fallback,gaps:true}],
    ['plain text source',{source},{quote:cached,time:true,plan:noCondition,source}],
    ['expired with open trigger',{states:['expired'],unhandled:1},{quote:cached,time:true,plan:/待复核|需.*复核/}],
    ['cancelled with open trigger',{states:['cancelled'],unhandled:1},{quote:cached,time:true,plan:/已结束|已停止|已到期/,noReview:true}],
    ['closed lot with open trigger',{states:['lot_closed'],unhandled:1},{quote:cached,time:true,plan:/已结束|已停止|已到期/,noReview:true}],
    ['corrected trigger',{states:['gap'],unhandled:1,corrected:true},{quote:cached,time:true,plan:fallback,noReview:true}],
    ['handled trigger',{states:['gap'],unhandled:1,action:'ack'},{quote:cached,time:true,plan:fallback,noReview:true}],
    ['trigger for another venue',{states:['gap'],unhandled:177},{quote:cached,time:true,plan:fallback,noReview:true}],
    ['offline cached, watching',{states:['watching']},{quote:cached,time:true,plan:offWatch},'fixture-cache'],
    ['stale, old candle',{status:'stale',states:['stale']},{quote:/滞后|过期/,time:true,plan:fallback,noLatest:true},'fixture-stale'],
    ['failed with cached close',{status:'error',withBar:true,states:['gap']},{quote:/失败|中断/,time:true,plan:fallback,noLatest:true},'fixture-error-cache'],
    ['failed with no close',{status:'error',states:['gap']},{quote:/失败|中断/,plan:fallback}],
    ['not yet checked',{status:'pending',states:['pending']},{quote:/等待首次|待取数|未取数/,plan:fallback}],
    ['all stopped',{states:['expired','lot_closed','cancelled']},{quote:cached,time:true,plan:/已结束|已停止|已到期/}],
    ['owner failure, valid cache',{states:['watching'],issue:true},{quote:cached,time:true,plan:fallback}],
    ['unhandled past trigger and gap',{states:['gap'],unhandled:1},{quote:cached,time:true,plan:/待复核|需.*复核/}],
    ['trigger and stale',{status:'stale',states:['stale','triggered','watching']},{quote:/滞后|过期/,time:true,plan:/待复核|需.*复核/},'fixture-trigger'],
  ];
  for(const [label,fixture,expected,name] of scenarios){
    stage='controlled daily '+label;
    await a.apply(fixture);await a.today(MU);
    await check(a,MU,{chart:chartOff,catalog:/可搜索/,...expected},name);
    if (label==='unhandled past trigger and gap' || label==='trigger and stale') {
      const planText=await a.loc(panel(MU)+' [data-status=plan]').innerText();
      assert.match(planText,/待复核/); assert.match(planText,/待补查/);
    }
    assert.deepEqual(a.writes,[AAPL,MU]);
    console.log('PASS controlled GET /daily '+label);
  }
  stage='controlled account switch and fixture cleanup';
  await a.study(MU);
  await check(a,MU,{catalog:/可搜索/,chart:chartOff,quote:/滞后|过期/,time:true,plan:/待复核|需.*复核/});
  await b.p.reload();await b.loaded();await b.today(AAPL);await check(b,AAPL,apple);
  assert.equal(b.injected(),0);
  await a.apply(null);
  await a.study(MU);await check(a,MU,mu);
  assert.deepEqual(await a.facts(),beforeControlled);
  assert.deepEqual(await b.facts(),{...second,watch:[AAPL]});
  assert.deepEqual([...a.errors,...b.errors],[]);
  console.log('PASS controlled research and removal of fixture restores original statuses, no stored side effects');
  await a.today(MU);
  await a.apply({status:'stale',states:['triggered']});
  await a.today(MU);
  await check(a,MU,{catalog:/可搜索/,chart:chartOff,quote:/滞后|过期/,time:true,plan:/待复核|需.*复核/});
  await a.click('#sidebar [data-do=account]');
  await a.click('#member-logout');
  await a.loc('#member-auth').waitFor();
  assert.equal(await a.loc('[data-market-status]').count(),0);
  a.clearFixture();
  await b.loginHere(a);await a.today(AAPL);
  await check(a,AAPL,apple);
  assert.deepEqual(await a.facts(),{...second,watch:[AAPL]});
  console.log('PASS controlled stale state is cleared on logout and same-tab member change');
}

// The server remains offline. Controlled responses only simulate the non-member
// UI with an online feed. No provider, market, order, or real account is used.
async function online(browser,url){
  stage='controlled online setup, demo transport';
  const ctx=await browser.newContext({viewport:{width:1330,height:940},serviceWorkers:'block'});
  const origin=new URL(url).origin, errors=[];
  let fixture={states:['watching']},injected=0;
  await ctx.routeWebSocket('**/*',s=>{errors.push('websocket');s.close();});
  await ctx.route('**/*',async r=>{
    const req=r.request(),u=new URL(req.url());
    if(u.origin===origin){
      if(req.method()==='GET'&&u.pathname===daily){
        const response=await r.fetch({maxRedirects:0});
        const data=await response.json();patchBoard(data,{...fixture,offline:false});
        ++injected;
        return r.fulfill({response,json:data});
      }
      if(req.method()==='GET'||(req.method()==='POST'&&u.pathname==='/api/v2/research/demo/session'))
        return r.continue();
    }
    errors.push('unexpected request');
    return r.abort();
  });
  const p=await ctx.newPage();
  p.setDefaultTimeout(8500);
  p.on('pageerror',()=>errors.push('page error'));
  const loc=s=>p.locator(s);
  const safe=async ()=>{
    assert.deepEqual(errors,[]);
    assert.equal(await loc('iframe[src*="tradingview"]').count(),0);
  };
  const click=async s=>{
    await loc(s).first().click();
    await p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    await safe();
  };
  await p.goto(url);
  const pick='.g-tracks button.g-watch[data-symbol="'+MU+'"]';
  await loc(pick).waitFor();
  assert(await p.evaluate(()=>!board.g1.offline&&!window.memberDesk));
  const scenarios=[
    ['healthy',{states:['watching']},{quote:cached,time:true,plan:/收盘监控中/,watching:true},'fixture-online'],
    ...['ack','dismiss','wait'].map(state=>['re-arm '+state,{states:[state]},{quote:cached,time:true,plan:/收盘监控中/,watching:true}]),
    ['expired all',{states:['expired','lot_closed','cancelled']},{quote:cached,time:true,plan:/已结束|已停止|已到期/}],
    ['not yet checked new plan',{states:['watching'],tooEarly:true},{quote:cached,time:true,plan:/待检查/}],
    ['unknown plan state',{states:['unknown']},{quote:cached,time:true,plan:fallback}],
    ['pending price check',{states:['pending']},{quote:cached,time:true,plan:/待检查/}],
    ['mixed gap and monitoring',{states:['gap','watching']},{quote:cached,time:true,plan:fallback}],
    ['missing source',{states:['watching'],invalid:'source'},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['zero daily price',{states:['watching'],zero:true},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['future as-of',{states:['watching'],future:true},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['naive as-of',{states:['watching'],naive:true},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['unchecked',{states:['watching'],unchecked:true},{quote:cached,time:true,plan:/待检查/}],
    ['currency mismatch',{states:['watching'],badCCY:true},{quote:/待核/,plan:fallback}],
    ['invalid calendar day',{states:['watching'],badDate:true},{quote:/待核/,plan:fallback}],
    ['poll after previous cycle',{states:['watching'],lateQuote:true},{quote:cached,time:true,plan:fallback}],
    ['worker failed',{states:['watching'],issue:true},{quote:cached,time:true,plan:fallback}],
    ['invalid quote',{states:['watching'],invalid:'price'},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['wrong instrument',{states:['watching'],invalid:'instrument'},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['missing time',{states:['watching'],invalid:'as_of'},{quote:/待核|缺口|缺失|暂缺/,plan:fallback}],
    ['unhandled trigger dominates gap',{states:['gap'],unhandled:1},{quote:cached,time:true,plan:/待复核|需.*复核/}]
  ];
  for(const [label,next,expected,name] of scenarios){
    stage='controlled online '+label;
    fixture=next;
    const prev=injected;
    await click('#view-heading [data-do=reload]');
    assert(injected>prev);
    await click(pick);
    await check({p,loc,safe},MU,{catalog:/可搜索/,chart:/可尝试加载|可尝试|可看图/,...expected},name);
    if(label==='healthy'){
      await ctx.setOffline(true);
      await loc(panel(MU)+' [data-status=chart]').filter({hasText:'离线'}).waitFor();
      await check({p,loc,safe},MU,{chart:chartOff,quote:cached,time:true,plan:offWatch});
      await ctx.setOffline(false);
      await loc(panel(MU)+' [data-status=chart]').filter({hasText:'可尝试'}).waitFor();
      console.log('PASS browser connectivity changes update both chart and monitoring labels');
    }
    if(!expected.time){
      assert.equal((await loc(pick+' .m-num').first().innerText()).trim(),'—');
    }
    console.log('PASS simulated online via GET /daily '+label);
  }
}

const selectedMode=process.argv[2]||'all';
async function run(){
  assert(['all','dual','online'].includes(selectedMode));
  if(selectedMode!=='online')await launch(verify);
  if(selectedMode!=='dual')await launch(online,true);
}
run().catch(error=>{
  // No headers, body, user fields or credentials in the log.
  const stack=String(error.stack).split('\n').filter(x=>x.includes(' at ')&&x.includes('test_market_status.cjs'));
  console.error('FAIL',stage,error.name,stack.join('\n'));
  process.exitCode=1;
});
