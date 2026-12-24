/** M01-T03 / M02. Test the real local member app against a stubbed chart document.
 * Run from the checkout with Node, Playwright and Chrome. No external provider is contacted.
 */
'use strict';
const assert = require('node:assert/strict');
const fs = require('node:fs'), path = require('node:path'), os = require('node:os');
const {spawn} = require('node:child_process');
const {randomInt} = require('node:crypto');
const {once} = require('node:events');
const {chromium} = require('playwright');
const symbol='NASDAQ:PLTR';
const host='https://www.tradingview-widget.com';
const chartPath='/embed-widget/advanced-chart/';
const rootPath='/workbench';
const chartFrame='iframe[src*="tradingview-widget.com"]';
const watchRow=id=>'.g-tracks button.g-watch[data-symbol="'+id+'"]';
const row=watchRow(symbol);
const enable='[data-tv=enable]:visible', disable='[data-tv=disable]:visible';
// This is a subset, not a ranking, result count or global directory.
const spot='OKX:ENA-USDT', swap='OKX:ENA-USDT-SWAP', stock='GPW:ENA';
const solSpot='OKX:SOL-USDT', solSwap='OKX:SOL-USDT-SWAP';
const cashKind=/现货|spot/i, perpKind=/永续|perp|swap/i;
function pairs(base){
  return [
    ['OKX:'+base+'-USDT',cashKind],
    ['OKX:'+base+'-USDT-SWAP',perpKind],
    ['BINANCE:'+base+'USDT',cashKind],
    ['BINANCE:'+base+'USDT.P',perpKind],
    ['COINBASE:'+base+'USD',cashKind]
  ];
}
const ena=[stock,'TSX:ENA','MIL:ENA'].map(id=>[id,/股票|证券|股|stock|equity|shares/i]).concat(pairs('ENA')), sol=pairs('SOL');
const candidates={ENA:ena,SOL:sol};
const tvSymbol=id=>id.startsWith('OKX:')?id.replace('-USDT','USDT').replace('-SWAP','.P'):id;
let stage = 'temporary offline app';

async function launch(exercise){
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-charts-'));
  const env={HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8'};
  const child=spawn(path.resolve('scripts/try_dual.command'),
    ['--no-browser','--root',path.join(tmp,'work')],{cwd:tmp,env,stdio:['ignore','pipe','ignore']});
  const exit=once(child,'exit');
  let browser,timer,output='';
  try{
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('local startup timed out')),26000);
      child.stdout.on('data',chunk=>{
        output+=chunk;
        const m=output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if(m)resolve(m[0]);
      });
      exit.then(()=>reject(Error('local service stopped')),reject);
    });
    clearTimeout(timer);
    const users=Array.from(output.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),(m,i)=>({
      invitation_code:m[1],username:'tv.check.'+i,pin:String(randomInt(100000,1000000)),
      group:'watch_private_'+i
    }));
    assert.equal(users.length,2);
    browser=await chromium.launch({channel:'chrome',env,args:['--disable-background-networking',
      '--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    await exercise(browser,url,users);
  } finally{
    clearTimeout(timer);
    if(browser)await browser.close();
    if(child.exitCode===null)child.kill('SIGINT');
    const kill=setTimeout(()=>child.kill('SIGKILL'),5000);
    try{await exit;}finally{clearTimeout(kill);fs.rmSync(tmp,{force:true,recursive:true});}
  }
}

async function tab(browser,url,users,i){
  const mobile=i===1;
  const ctx=await browser.newContext({serviceWorkers:'block',isMobile:mobile,hasTouch:mobile,
    viewport:mobile?{width:390,height:870}:{width:1440,height:930},colorScheme:mobile?'light':'dark'});
  const origin=new URL(url).origin,issues=[],writes=[],charts=[],navigations=[];
  const markers=users.flatMap(u=>[u.username,u.group,u.invitation_code]);
  const privateText=text=>markers.some(item=>text.includes(item));
  let approved=false;
  await ctx.routeWebSocket('**/*',s=>{issues.push('socket');s.close();});
  await ctx.route('**/*',async route=>{
    const request=route.request(),u=new URL(request.url());
    if(u.origin===origin){
      if(request.method()==='GET'&&!u.pathname.includes('/demo/')){
        if(u.pathname===rootPath){
          navigations.push(u.search);
          if(!['','?charts=1'].includes(u.search))issues.push('unexpected navigation data');
        }
        return route.continue();
      }
      if(request.method()==='POST'){
        if(['/api/v1/auth/login','/api/v1/auth/register','/api/v1/auth/logout'].includes(u.pathname))return route.continue();
        if(u.pathname==='/api/v2/research/desk/actions'){
          const body=request.postDataJSON();
          if(body.action==='watch'){
            writes.push(body.instrument);
            return route.continue();
          }
        }
      }
    }
    // Never send the request to TradingView. All checks precede our empty HTML fixture.
    if(u.origin===host&&u.pathname===chartPath&&request.method()==='GET'&&request.resourceType()==='document'){
      const headers=await request.allHeaders();
      if(!approved)issues.push('unexpected chart before consent');
      if(request.postData()||['referer','authorization','cookie'].some(k=>k in headers))issues.push('private request header');
      if(privateText(decodeURIComponent(u.href)+JSON.stringify(headers)))issues.push('private text in request');
      if([...u.searchParams.keys()].some(k=>k!=='locale'))issues.push('unexpected chart query parameter');
      charts.push(true);
      return route.fulfill({status:200,contentType:'text/html',body:'<!doctype html><title>Offline chart stub</title><div id="stub">Test symbol.</div>'});
    }
    issues.push('unexpected network');
    return route.abort();
  });
  const p=await ctx.newPage();
  ctx.on('page',()=>issues.push('unexpected tab'));
  p.on('pageerror',()=>issues.push('script error'));
  p.setDefaultTimeout(8000);
  const el=s=>p.locator(s);
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async s=>{
    const target=el(s).first();
    if(mobile)await target.tap();else await target.click();
    await idle();
  };
  const clean=async ()=>{
    assert.deepEqual(issues,[]);
    assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1));
    const at=new URL(p.url());
    assert(at.origin===origin&&at.pathname===rootPath&&!at.hash&&['','?charts=1'].includes(at.search));
  };
  const ready=async ()=>{
    await el('#app').waitFor();
    await p.waitForFunction(()=>board?.g1?.quotes && board?.g2?.strategy);
    await idle(); await clean();
  };
  const empty=async ()=>{
    await p.waitForTimeout(90);
    await clean();
    assert.equal(await el(chartFrame).count(),0);
    assert.equal(await el('iframe').count(),0);
    assert.equal(await el('a[href^=http]').count(),0);
  };
  async function auth(user,register=false){
    await el('#member-auth').waitFor();
    await click('[data-member-mode='+(register?'register':'login')+']');
    const fields={username:user.username,pin:user.pin};
    if(register)Object.assign(fields,{invitation_code:user.invitation_code,repeat:user.pin});
    for(const [key,value] of Object.entries(fields))await el('#member-auth [name='+key+']').fill(value);
    await click('#member-auth [type=submit]');
    await ready();await empty();
    assert(await p.evaluate(name=>currentUser()===name,user.username));
  }
  async function add(){
    await click('#m-start [data-do=watch]');
    const input=el('#action-form input[name=instrument]');
    await input.fill(mobile?'PlTr':'pltr');
    const option=el('#action-form [role=option][data-symbol="'+symbol+'"]');
    await option.waitFor({timeout:2400});
    assert.match(await option.innerText(),/Palantir|帕兰|帕朗|帕兰提尔/i);
    assert.equal(await el('#action-form input[name=label]:visible').count(),0);
    if(mobile)await option.tap();else await option.click();
    await el('#action-form input[name=group_name]').fill(users[i].group);
    await click('#action-form [type=submit]');
    await el('#dialog').waitFor({state:'hidden'});await ready();
    await click(row);
    assert.equal(await el(row).getAttribute('aria-pressed'),'true');
    assert.deepEqual(writes,[symbol]);
    await empty();
  }
  async function unchanged(expectedGroup){
    const data=await p.evaluate(id=>({
      group:board.watchlist.find(w=>w.instrument===id)?.group_name,
      watches:board.watchlist.length, offline:board.g1.offline,
      quote:Object.hasOwn(board.g1.quotes,id),
      positions:board.g1.book.positions.length,plans:board.g1.plan.plans.length,
      alerts:board.g2.strategy_alerts.length
    }),symbol);
    assert.deepEqual(data,{group:expectedGroup,watches:1,offline:true,quote:false,positions:0,plans:0,alerts:0});
    assert.deepEqual(writes,[symbol]);
  }
  async function today(id=symbol){
    if(!await el(watchRow(id)).isVisible())await click('nav:visible [data-key=today]:visible');
    await click(watchRow(id));
    await click('[data-m-view=chart]');
  }
  async function research(){
    await click('.rail-watch [data-do=hub-entity][data-symbol="'+symbol+'"]');
    await el('#r-instrument').waitFor();
    assert.equal(await el('#r-instrument').inputValue(),symbol);
    assert.equal(await el('#r-financial,#r-period,#r-sankey').count(),0);
  }
  async function consent(){
    const before=charts.length;
    await click(enable);
    await el('#dialog').waitFor();
    assert.match(await el('#dialog').innerText(),/TradingView/i);
    assert.match(await el('#dialog').innerText(),/外部|第三方|发送|联网/);
    await empty();
    assert.equal(charts.length,before);
  }
  async function show(where,id=symbol){
    const before=charts.length;
    await consent();
    const loaded=p.waitForResponse(r=>r.url()===url+'?charts=1'&&r.request().isNavigationRequest());
    approved=true;
    await el('#action-form [type=submit]').click();
    const response=await loaded;
    const csp=response.headers()['content-security-policy'];
    assert.match(csp,/frame-src https:\/\/www\.tradingview-widget\.com\/embed-widget\/advanced-chart\/(?:;|$)/);
    assert.equal(response.headers()['referrer-policy'],'no-referrer');
    await ready();
    await checkChart(where,id,before);
  }
  async function checkChart(where,id,before){
    const panel=where==='research'?'#market-chart':'.g-chart';
    if(where==='today'){
      assert.equal(await el(watchRow(id)).getAttribute('aria-pressed'),'true');
      assert.equal(await el('[data-m-view=chart]').getAttribute('aria-pressed'),'true');
    }else assert.equal(await el('#r-instrument').inputValue(),id);
    const frame=el(panel+' '+chartFrame);
    await frame.waitFor({state:'visible'});
    // Wait for the actual new symbol, not just a still-mounted old iframe.
    await p.waitForFunction(({selector,expected})=>{
      const node=document.querySelector(selector);
      return node && JSON.parse(decodeURIComponent(new URL(node.src).hash.slice(1))).symbol===expected;
    },{selector:panel+' '+chartFrame,expected:tvSymbol(id)});
    await frame.contentFrame().locator('#stub').waitFor();
    assert.equal(await el(chartFrame).count(),1);
    assert.equal(charts.length,before+1);
    assert.equal(await frame.getAttribute('referrerpolicy'),'no-referrer');
    const sandbox=await frame.getAttribute('sandbox');
    assert(sandbox!==null&&!sandbox.includes('allow-top-navigation'));
    const source=new URL(await frame.getAttribute('src'));
    assert(source.origin===host&&source.pathname===chartPath);
    assert(!privateText(decodeURIComponent(source.href)));
    assert(await p.evaluate(raw=>![token,actor,currentUser()].filter(Boolean).some(x=>raw.includes(x)),decodeURIComponent(source.href)));
    const cfg=JSON.parse(decodeURIComponent(source.hash.slice(1)));
    assert.equal(cfg.symbol,tvSymbol(id));
    assert.equal(cfg.allow_symbol_change,false);
    assert(!Object.keys(cfg).some(k=>/actor|user|account|position|group|plan|token|session|owner|label|quantity|thesis|note|auth/i.test(k)));
    await el(disable).first().waitFor();
    await clean();
  }
  async function stop(id=symbol){
    const recorded=charts.length;
    approved=false;
    await el(disable).first().click();
    await el(chartFrame).waitFor({state:'detached'});
    await ready();await empty();
    await p.reload();await ready();
    await today(id);await empty();
    assert.equal(charts.length,recorded);
  }
  async function logout(){
    approved=false;
    await click((mobile?'#top':'#sidebar')+' [data-do=account]');
    await el('#member-logout').click();
    await el('#member-auth').waitFor();
    await idle();await empty();
    assert(await p.evaluate(()=>!token&&!board&&!sessionStorage.getItem('cagent-member-session')));
  }
  async function addChoice(id,query,filter=false){
    const code=query.toUpperCase(), expected=candidates[code];
    const was=writes.length;
    await click(await el('#m-start').isVisible()?'#m-start [data-do=watch]':'#g1 .m-add[data-do=watch]');
    const input=el('#action-form input[name=instrument]');
    await input.fill(query);
    const option=key=>el('#action-form [role=option][data-symbol="'+key+'"]');
    async function checkChoices(perpetualOnly=false){
      for(const [key,kind] of expected){
        if(perpetualOnly && kind!==perpKind){
          assert(!await option(key).isVisible(),'non-perpetual visible: '+key);
          continue;
        }
        await option(key).waitFor({state:'visible',timeout:3000});
        assert.equal(await option(key).count(),1,'same instrument must not be duplicated in suggestions');
        assert.match(await option(key).innerText(),kind);
      }
      if(perpetualOnly){
        for(const item of await el('#action-form [role=option]:visible').allInnerTexts())assert.match(item,perpKind);
      }
      assert.equal(await el('#action-form [role=option][aria-selected=true]').count(),0);
      assert.equal(await input.getAttribute('aria-activedescendant'),null);
      await input.press('Enter');await idle();
      assert(await el('#dialog').isVisible());
      assert.equal((await input.inputValue()).trim().toUpperCase(),code);
      assert.equal(writes.length,was);
    }
    await checkChoices();
    if(filter && process.env.TICKER_SCREEN_DIR){
      await el('#dialog').screenshot({path:path.join(process.env.TICKER_SCREEN_DIR,code.toLowerCase()+(mobile?'-phone':'')+'.png')});
    }
    assert.equal(await el('#action-form input[name=label]:visible').count(),0);
    if(filter){
      for(const kind of ['永续合约','全部']){
        const button='#action-form .watch-filters [data-kind="'+kind+'"]';
        await click(button);
        assert.equal(await el(button).getAttribute('aria-pressed'),'true');
        await checkChoices(kind==='永续合约');
        if(kind==='永续合约' && process.env.TICKER_SCREEN_DIR){
          await el('#dialog').screenshot({path:path.join(process.env.TICKER_SCREEN_DIR,code.toLowerCase()+'-swap'+(mobile?'-phone':'')+'.png')});
        }
      }
    }
    if(mobile)await option(id).tap();else await option(id).click();
    await el('#action-form input[name=group_name]').fill(users[i].group);
    await click('#action-form [type=submit]');
    await el('#dialog').waitFor({state:'hidden'});await ready();
    assert.equal(writes.length,was+1);
    assert.equal(writes.at(-1),id);
    assert(await el(watchRow(id)).isVisible());
    await empty();
  }
  async function studyChoice(id,query){
    if(!await el('#r-search').isVisible())await click('nav:visible [data-key=tasks]:visible');
    const search=el('#r-search'), picker=el('#r-instrument');
    const was=await el('.r-title h2').innerText(), count=charts.length;
    await search.fill(query);
    for(const [key] of candidates[query.toUpperCase()])assert.equal(await picker.locator('option[value="'+key+'"]').count(),1);
    await search.press('Enter');await idle();
    assert.equal(await el('.r-title h2').innerText(),was);
    assert.equal(await picker.inputValue(),'');
    assert.equal(charts.length,count);
    await click('.r-options [data-choice="'+id+'"]');
    assert.equal(await picker.inputValue(),id);
    if(approved)await checkChart('research',id,count);
    else await empty();
  }
  async function assertWatches(ids,owner){
    const state=await p.evaluate(candidates=>({
      watch:board.watchlist.map(w=>[w.instrument,w.group_name]).sort(),
      quotes:candidates.filter(key=>Object.hasOwn(board.g1.quotes,key)),
      plans:board.g1.plan.plans.length,positions:board.g1.book.positions.length,
      alerts:board.g2.strategy_alerts.length
    }),[...ena,...sol].map(([id])=>id));
    assert.deepEqual(state,{watch:ids.map(id=>[id,owner.group]).sort(),quotes:[],plans:0,positions:0,alerts:0});
    await clean();
  }
  const first=await p.goto(url);
  assert.match(first.headers()['content-security-policy'],/frame-src 'none'/);
  assert.equal(first.headers()['referrer-policy'],'no-referrer');
  await auth(users[i],true);
  return {el,p,ready,click,clean,empty,add,auth,unchanged,today,research,consent,show,stop,logout,charts,navigations,
    addChoice,studyChoice,assertWatches,checkChart};
}

async function verify(browser,url,users){
  stage='fresh users on local service';
  const [a,b]=await Promise.all(users.map((_,i)=>tab(browser,url,users,i)));
  stage='desktop PLTR suggestion and save';
  await a.add();await a.unchanged(users[0].group);
  stage='mobile PLTR suggestion and save';
  await b.add();await b.unchanged(users[1].group);
  await a.today();await b.today();
  assert.equal(a.charts.length+b.charts.length,0);
  console.log('PASS two isolated accounts, mixed-case PLTR, offline save and no automatic external requests');
  stage='direct charts URL is not consent';
  await a.p.goto(url+'?charts=1');await a.ready();await a.today();await a.empty();
  assert.equal(a.charts.length,0);
  await a.p.goto(url);await a.ready();await a.today();
  stage='cancel disclosure';
  await a.consent();
  await a.click('#action-form .actions [data-do=close]');
  await a.empty();
  assert.equal(a.charts.length,0);
  console.log('PASS charts query alone cannot authorize, cancelled confirmation does not request a chart');
  stage='approved Today chart';
  await a.show('today');await a.unchanged(users[0].group);
  await b.p.reload();await b.ready();await b.today();await b.empty();
  assert.equal(b.charts.length,0);
  console.log('PASS Today chart sends one PLTR-only request to a local stub, no price or cross-owner access');
  stage='disable Today chart';
  await a.stop();
  console.log('PASS disable unloads, stays off on refresh');
  stage='approved research chart';
  await a.research();await a.show('research');await a.unchanged(users[0].group);
  console.log('PASS Research directly restores PLTR chart with no private fields or added side effects');
  stage='logout while chart is open, second user in same tab';
  await a.logout();
  const total=a.charts.length;
  await a.auth(users[1]);await a.today();await a.empty();
  await a.unchanged(users[1].group);
  assert.equal(a.charts.length,total);
  assert(!await a.p.evaluate(previous=>JSON.stringify(board).includes(previous),users[0].group));
  console.log('PASS logout and account change clear authorization, personal selection and chart');
  stage='touch device enable and disable';
  await b.show('today');await b.stop();
  await a.empty();await b.empty();
  console.log('PASS mobile chart consent and disable with all external traffic intercepted');
}

async function verifyEna(browser,url,users){
  stage='ENA fresh accounts';
  const [a,b]=await Promise.all(users.map((_,i)=>tab(browser,url,users,i)));
  stage='ENA stock, spot and swap across four venues share a single chooser';
  await a.addChoice(spot,'eNa',true);
  await a.addChoice(swap,'ENA');
  await b.addChoice(stock,'ena',true);
  await a.p.reload();await a.ready();
  await a.assertWatches([spot,swap],users[0]);await b.assertWatches([stock],users[1]);
  assert.equal(a.charts.length+b.charts.length,0);
  console.log('PASS ENA suggestions by instrument, Enter makes no implicit choice, spot and swap persist separately');
  stage='ENA Today spot and perpetual';
  await a.today(spot);
  await a.show('today',spot);
  for(const id of [swap,spot]){
    const count=a.charts.length;
    await a.click(watchRow(id));
    await a.checkChart('today',id,count);
  }
  await a.assertWatches([spot,swap],users[0]);
  await b.today(stock);await b.empty();
  assert.equal(b.charts.length,0);
  await a.stop(spot);
  console.log('PASS Today OKX:ENAUSDT and OKX:ENAUSDT.P switch only after consent, second owner stays offline');
  stage='ENA research search and chart disambiguation';
  await a.studyChoice(stock,'ena');
  await a.show('research',stock);
  for (const [id] of ena.slice(1)){
    stage='ENA research switch '+id;
    await a.studyChoice(id,'EnA');
  }
  await a.assertWatches([spot,swap],users[0]);
  await b.assertWatches([stock],users[1]);
  console.log('PASS Research selects eight ENA instruments across GPW, MIL, TSX, OKX, BINANCE and COINBASE, no new prices, plans or holdings');
  stage='ENA logout and owner switch';
  await a.logout();
  const count=a.charts.length;
  await a.auth(users[1]);
  await a.today(stock);await a.empty();
  await a.studyChoice(swap,'ENA');await a.empty();
  await a.assertWatches([stock],users[1]);
  assert.equal(a.charts.length,count);
  assert.equal(b.charts.length,0);
  console.log('PASS ENA public suggestions persist across users, private watches and consent do not');
}

async function verifySol(browser,url,users){
  stage='SOL fresh accounts, mixed case and perpetual filter';
  const [a,b]=await Promise.all(users.map((_,i)=>tab(browser,url,users,i)));
  await a.addChoice(solSpot,'sOl',true);
  await a.addChoice(solSwap,'SoL');
  await a.p.reload();await a.ready();
  await a.assertWatches([solSpot,solSwap],users[0]);await b.assertWatches([],users[1]);
  assert.equal(a.charts.length+b.charts.length,0);
  console.log('PASS sOl mixed case, perpetual filter and all restore exact candidates without auto-selecting');
  stage='SOL Today spot and perpetual';
  await a.today(solSpot);
  await a.show('today',solSpot);
  const count=a.charts.length;
  await a.click(watchRow(solSwap));await a.checkChart('today',solSwap,count);
  await a.stop(solSwap);
  stage='SOL Research venue and instrument switches';
  await a.studyChoice(solSpot,'sOL');await a.show('research',solSpot);
  for(const [id] of sol){
    if(id===solSpot)continue;
    stage='SOL research switch '+id;
    await a.studyChoice(id,'SoL');
  }
  await a.assertWatches([solSpot,solSwap],users[0]);
  await b.p.reload();await b.ready();await b.empty();await b.assertWatches([],users[1]);
  assert.equal(b.charts.length,0);
  console.log('PASS SOL spot and perpetual charts switch across venues with independent private watches and consent');
}

async function main(){
  const suite=process.argv[2]||'all';
  assert(['pltr','ena','sol','all'].includes(suite));
  if(suite==='pltr'||suite==='all')await launch(verify);
  if(suite==='ena'||suite==='all')await launch(verifyEna);
  if(suite==='sol'||suite==='all')await launch(verifySol);
}
main().catch(error=>{
  // Do not expose browser URLs, credentials, storage contents or service output on failure.
  console.error('FAIL',stage,error.name,String(error.stack).split('\n')
    .filter(s=>s.includes('    at ')&&s.includes(path.basename(__filename))).slice(0,4).join('\n'));
  process.exitCode=1;
});
