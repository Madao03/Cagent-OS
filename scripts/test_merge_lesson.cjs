/** Two disposable invitations, the real offline member app, and one shared P2b example. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const {randomInt} = require('node:crypto');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const auth='/api/v1/auth/', lesson='/api/v2/research/g2/lesson';
const actions=[lesson+'/trial',lesson+'/decision',lesson+'/feedback'];
const allowed=[...actions,auth+'register',auth+'login',auth+'logout'];
const owner=key=>({
  username:'lesson.'+key,pin:String(randomInt(100000,1000000)),
  reason:key+' 保留十天观察期',note:key+' 请核对跨周重复锁定'
});

async function session(browser,url,mobile) {
  const context=await browser.newContext({
    serviceWorkers:'block',isMobile:mobile,hasTouch:mobile,
    viewport:mobile?{width:390,height:860}:{width:1440,height:960},
    colorScheme:mobile?'dark':'light'
  });
  const origin=new URL(url).origin,errors=[],writes=[];
  await context.routeWebSocket('**/*',socket=>{errors.push('socket');socket.close();});
  await context.route('**/*',route=>{
    const req=route.request(),target=new URL(req.url());
    if(target.origin===origin&&!target.pathname.includes('/demo/')){
      if(req.method()==='GET')return route.continue();
      if(req.method()==='POST'&&allowed.includes(target.pathname)){
        writes.push(target.pathname);
        return route.continue();
      }
    }
    errors.push('unexpected request');
    return route.abort();
  });
  const page=await context.newPage();
  context.on('page',()=>errors.push('popup'));
  page.setDefaultTimeout(12000);
  page.on('pageerror',()=>errors.push('page error'));
  let latest;
  page.on('response',response=>{
    if(response.url()===origin+lesson)latest=response;
  });
  const el=selector=>page.locator(selector);
  const idle=()=>page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async selector=>{await el(selector).click();await idle();};
  async function fits(){
    const overflow=await page.evaluate(()=>[...document.querySelectorAll(
      'html,#m-start,#dialog[open],#c-validation,#c-detail,#c-trial,.c-feedback'
    )].filter(n=>n.clientWidth&&n.scrollWidth>n.clientWidth+1).map(n=>n.id||n.tagName));
    assert.deepEqual(overflow,[]);
    assert.deepEqual(errors,[]);
  }
  async function login(who,code){
    await el('#member-auth').waitFor();await idle();
    if(code)await click('[data-member-mode=register]');
    const fields={username:who.username,pin:who.pin};
    if(code)Object.assign(fields,{invitation_code:code,repeat:who.pin});
    for(const [key,val] of Object.entries(fields))await el('#member-auth [name='+key+']').fill(val);
    await click('#member-auth [type=submit]');
    await el('#m-start').waitFor();
    await fits();
    assert(await page.evaluate(name=>currentUser()===name&&board.g1.offline,who.username));
  }
  async function daily(){
    await page.waitForFunction(()=>board?.g2?.strategy);
    await idle();
    return page.evaluate(()=>({
      run:board.g2.strategy,alerts:board.g2.strategy_alerts,watch:board.watchlist,
      positions:board.g1.book.positions,agenda:board.g1.agenda,plan:board.g1.plan,
      decisions:board.g4.items,streams:board.g4b.streams
    }));
  }
  async function register(who,code){
    await page.goto(url);
    await login(who,code);
    const before=await daily();
    assert.deepEqual([before.run.edition,before.run.sessions,before.run.config.wait_days],[1,40,10]);
    assert.deepEqual(before.positions,[]);
    assert.deepEqual(before.watch,[]);
    if(!mobile){
      await click('#m-start [data-do=hub-entity]');
      await el('#main.hub-entity').waitFor();
      assert.match(await el('#main').innerText(),/美光科技/);
      await click('#sidebar nav [data-key=today]');
      await click('#m-start [data-do=watch]');
      assert.match(await el('#dialog').innerText(),/添加自选/);
      await page.keyboard.press('Escape');
      assert.deepEqual(await daily(),before);
    }
    await click('#m-start [data-g2=dismiss]');
    await click('#view-heading [data-do=reload]');
    assert.equal(await el('#m-start').count(),0);
    await page.reload();await el('#m-start').waitFor();await idle();
    return before;
  }
  async function mine(){
    await el('#c-validation[data-edition="1"]').waitFor();
    assert.match(await el('#c-validation').innerText(),/40 个交易日/);
    assert.equal(await el('#c-trial article').count(),0);
    await fits();
  }
  async function openLesson(from){
    latest=null;
    await click(from+' [data-c=lesson]');
    await el('#c-validation[data-edition=lesson]').waitFor();
    assert.equal(await el('#sidebar nav [aria-current]').getAttribute('data-key'),'watch');
    assert.equal(await el('[data-g2=view][aria-pressed=true]').getAttribute('data-key'),'validation');
    assert.match(await el('.c-example').innerText(),/70 日合成样例/);
    assert.equal(await el('#c-detail [data-c=case][aria-pressed=true]').getAttribute('data-symbol'),'NASDAQ:NVDA');
    assert.match(await el('#c-detail .c-story').innerText(),/否决/);
    await fits();
    const r=await latest.json();
    assert(r.synthetic&&r.example&&r.days.length===70&&r.config.wait_days===10);
    return r;
  }
  async function submit(action,key,value){
    const last=latest;
    await click('#c-trial [data-c='+action+']');
    const field=el('#action-form [name='+key+']');
    if(value===undefined)assert.equal(await field.inputValue(),'3');
    else await field.fill(value);
    await fits();
    await click('#action-form [type=submit]');
    assert(!await el('#dialog').isVisible());
    assert.notEqual(latest,last);
    await fits();
  }
  async function verify(who,other,original){
    const report=await latest.json();
    assert.deepEqual({...report,trials:[]},original);
    assert.equal(report.trials.length,1);
    const [t]=report.trials;
    assert.deepEqual([t.number,t.action,t.reason,t.feedback.map(x=>x.note)],[1,'keep',who.reason,[who.note]]);
    assert((await el('#c-trial').innerText()).includes(who.reason));
    assert((await el('.c-feedback').innerText()).includes(who.note));
    for(const marker of [other.reason,other.note]){
      assert(!(await el('body').innerHTML()).includes(marker));
      assert(!JSON.stringify(report).includes(marker));
    }
  }
  async function exercise(who,other){
    const original=await openLesson('#m-start');
    assert.deepEqual(original.trials,[]);
    assert.equal(await el('#c-trial article').count(),0);
    await submit('trial','wait_days');
    const [trial]=(await latest.json()).trials;
    assert.deepEqual([trial.old.wait_days,trial.new.wait_days,trial.old.score.trades,trial.new.score.trades],[10,3,4,2]);
    const changes=el('#c-trial article table').first();
    const line=name=>changes.locator('tbody tr').filter({hasText:name}).innerText();
    assert.match(await line('AMD'),/2026-10-29.*试验版未触发/s);
    const nvda=await line('NVDA');
    assert.match(nvda,/2026-11-02.*重新锁定.*2026-10-23.*第 6 日.*2026-10-30.*第 1 日/s);
    const ids=[trial.old,trial.new].map(leg=>leg.signals.find(s=>
      s.instrument==='NASDAQ:NVDA'&&s.state==='triggered').candidate_id.slice(0,10));
    assert(ids[0]!==ids[1]&&ids.every(id=>nvda.includes(id)));
    await submit('keep','reason',who.reason);
    await submit('feedback','note',who.note);
    await verify(who,other,original);
    await click('[data-c=mine]');
    await mine();
    return original;
  }
  async function revisit(who,other,original,before,reload=true){
    if(mobile)await page.setViewportSize({width:320,height:840});
    if(reload)await page.reload();
    await el('#m-start').waitFor();await idle();await fits();
    assert.deepEqual(await daily(),before);
    await page.goto(url+'#strategy/validation');
    await mine();
    assert.equal(page.url(),url);
    await openLesson('#c-validation');
    await verify(who,other,original);
  }
  async function logout(who){
    await click((mobile?'#top':'#sidebar')+' [data-do=account]');
    await click('#member-logout');
    await el('#member-auth').waitFor();
    assert.equal(writes.at(-1),auth+'logout');
    assert(await page.evaluate(()=>!board&&!token&&!validationDesk.isExample()&&
      !sessionStorage.getItem('cagent-member-session')&&!document.querySelector('#c-validation')));
    const html=await el('body').innerHTML();
    for(const value of [who.username,who.note,who.reason])assert(!html.includes(value));
    assert.deepEqual(writes.filter(x=>x.startsWith(lesson)),actions);
    await fits();
  }
  async function archive(who,other,prior){
    await page.goto(url);
    await login(who);
    const current=await openLesson('#m-start');
    assert.equal(current.config.cost_bps,15);
    assert.equal(current.archived_examples,1);
    assert.notEqual(current.example,prior.example);
    assert.equal(current.algorithm_version,prior.algorithm_version);
    assert.notEqual(current.parameter_version,prior.parameter_version);
    assert.deepEqual(current.trials,[]);
    await click('[data-c=history]');
    const record=el('#dialog .c-archive');
    await record.waitFor();
    const text=await record.innerText();
    assert(text.includes(prior.example.slice(0,16))&&text.includes('10 bp'));
    assert(text.includes(who.reason)&&text.includes(who.note));
    assert(!text.includes(other.reason)&&!text.includes(other.note));
    assert.equal(await record.locator('button,input,textarea').count(),0);
    assert.deepEqual(writes.filter(x=>x.startsWith(lesson)),[]);
    await fits();
  }
  return {register,exercise,revisit,logout,login,archive};
}

async function main(){
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-lesson-'));
  const env={HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',PYTHON_DOTENV_DISABLED:'1'};
  const args=['--no-browser','--root',path.join(tmp,'work')];
  const options={cwd:tmp,env,stdio:['ignore','pipe','ignore']};
  let browser,timer,server,exit;
  async function stop(){
    clearTimeout(timer);
    if(server.exitCode===null)server.kill('SIGINT');
    const kill=setTimeout(()=>server.kill('SIGKILL'),5000);
    try{await exit;}finally{clearTimeout(kill);}
  }
  async function start(upgrade=false){
    // The alternate fee exists only in the restarted test process.
    const script='from cagent_os.research import dual, strategy_lesson, g2_strategy; '+
      'strategy_lesson.P2bConfig=lambda:g2_strategy.P2bConfig(cost_bps=15); '+
      'raise SystemExit(dual.main())';
    server=upgrade?spawn(path.resolve(__dirname,'../.venv/bin/python'),['-IB','-c',script,...args],options):
      spawn(path.resolve(__dirname,'try_dual.command'),args,options);
    exit=once(server,'exit');
    let output='';
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('Startup timeout')),25000);
      server.stdout.on('data',data=>{
        output+=data;
        const match=output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if(match)resolve(match[0]);
      });
      exit.then(()=>reject(Error('Unexpected stop')),reject);
    });
    clearTimeout(timer);
    const codes=Array.from(output.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),m=>m[1]);
    return {url,codes};
  }
  try{
    const {url,codes}=await start();
    assert.equal(new Set(codes).size,2);
    browser=await chromium.launch({channel:'chrome',env,
      args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    const a=owner('alpha'),b=owner('beta');
    const desktop=await session(browser,url,false),phone=await session(browser,url,true);
    const first=await desktop.register(a,codes[0]),second=await phone.register(b,codes[1]);
    console.log('PASS first visit, dismiss and empty 40-day accounts, 1440px and 390px');
    const original=await desktop.exercise(a,b);
    assert.deepEqual(await phone.exercise(b,a),original);
    console.log('PASS NVDA veto, shared 70-day lesson, AMD removed and NVDA re-locked, two private 3-day trials');
    await desktop.revisit(a,b,original,first);
    await phone.revisit(b,a,original,second);
    console.log('PASS refresh, 320px, direct strategy validation, preserved decisions, feedback, positions and alerts');
    await desktop.logout(a);
    await phone.logout(b);
    await desktop.login(b);
    await desktop.revisit(b,a,original,second,false);
    await desktop.logout(b);
    console.log('PASS logout and same-tab member change, no external calls');
    await stop();
    const upgraded=await start(true);
    for(const [who,other,mobile] of [[a,b,false],[b,a,true]]){
      const next=await session(browser,upgraded.url,mobile);
      await next.archive(who,other,original);
    }
    console.log('PASS after upgrade from 10 to 15 bp each member can read only their own archived trials and comments');
  }finally{
    if(browser)await browser.close();
    try{if(server)await stop();}finally{fs.rmSync(tmp,{recursive:true,force:true});}
  }
}
main().catch(error=>{
  // Keep transient invitations, PINs and session data out of the log.
  console.error(error.name,String(error.stack).split('\n').filter(s=>s.includes('    at ')&&s.includes('test_merge_lesson.cjs')).join('\n'));
  process.exitCode=1;
});
