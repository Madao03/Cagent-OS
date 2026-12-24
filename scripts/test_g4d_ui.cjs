/** Offline dual-member acceptance. Only synthetic data in a new temporary root. */
'use strict';

const assert = require('node:assert/strict');
const {spawn,execFile} = require('node:child_process');
const {randomInt} = require('node:crypto');
const {performance} = require('node:perf_hooks');
const {once} = require('node:events');
const {promisify} = require('node:util');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const cli = path.join(__dirname, 'try_dual.command');
const api = '/api/v2/research';
const auth = '/api/v1/auth';
const ownerA = {username:'alice04d', label:'甲的验收批次', marker:'首批晶圆验收甲样本', quantity:'12'};
const ownerB = {username:'bob04d', label:'乙的验收批次', marker:'第二批存储验收乙样本', quantity:'23'};
const env = tmp => ({HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8'});
const credentials = new Set();

async function serve(tmp, root, visit) {
  const args = ['--no-browser','--root',root];
  const service = spawn(cli,args,{cwd:tmp,env:env(tmp),stdio:['ignore','pipe','pipe']});
  service.stderr.resume();
  const exit = once(service,'exit');
  let timer, output='';
  try {
    const url = await new Promise((resolve,reject) => {
      timer = setTimeout(()=>reject(Error('Dual startup timed out')),30000);
      service.stdout.on('data',chunk=>{
        output+=chunk;
        const local = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench(?=\s)/);
        if (local) resolve(local[0]);
      });
      exit.then(()=>reject(Error('Dual stopped during startup')),reject);
    });
    clearTimeout(timer);
    await visit(url,output);
  } finally {
    clearTimeout(timer);
    service.kill('SIGINT');
    const kill = setTimeout(()=>service.kill('SIGKILL'),6000);
    try {await exit;} finally {clearTimeout(kill);}
  }
}

async function activate(tmp, root, action) {
  assert(['--disable','--enable'].includes(action));
  try {
    await promisify(execFile)(cli,['--root',root,action,ownerB.username],{cwd:tmp,env:env(tmp),timeout:10000});
  } catch {
    throw Error('Test member administration failed: '+action);
  }
}

async function client(browser,url,mobile=false) {
  const context = await browser.newContext({
    viewport:mobile?{width:390,height:860}:{width:1440,height:960},
    isMobile:mobile, hasTouch:mobile, colorScheme:mobile?'dark':'light',
    serviceWorkers:'block',timezoneId:'Asia/Shanghai'
  });
  const origin = new URL(url).origin, errors=[], writes=[], requests=[];
  const posts = [auth+'/login',auth+'/register',auth+'/logout',api+'/g1/portfolio',api+'/portfolio',api+'/g3/memory'];
  let suspend=null;
  await context.route('**/*',async route=>{
    const request=route.request(), target=new URL(request.url()), op=target.pathname;
    if(target.origin!==origin||op.includes('/demo/')||
        !(request.method()==='GET'||(request.method()==='POST'&&posts.includes(op)))){
      errors.push('Unexpected request '+target.hostname+op);
      return route.abort();
    }
    requests.push(op);
    if(request.method()==='POST')writes.push(op);
    if(op===api+'/daily' && suspend){
      const held=suspend;
      suspend=null;
      const response=await route.fetch({maxRedirects:0});
      held.ready();
      await held.release;
      return route.fulfill({response});
    }
    return route.continue();
  });
  await context.routeWebSocket('**/*', socket=>{errors.push('Unexpected socket');socket.close();});
  const page=await context.newPage();
  context.on('page',()=>errors.push('Unexpected popup'));
  page.setDefaultTimeout(10000);
  page.on('pageerror',error=>errors.push(error.name));
  const el=selector=>page.locator(selector);
  const idle=()=>page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async selector=>{await el(selector).click();await idle();};
  const nav=async key=>{
    await click('#sidebar [data-do=nav][data-key="'+key+'"]');
    assert.equal(await el('#sidebar nav [aria-current]').getAttribute('data-key'),key);
  };
  const field=(key,value)=>el('#action-form [name="'+key+'"]').fill(value);
  const submit=async()=>{
    await click('#action-form [type=submit]');
    assert(!(await el('#dialog').isVisible()),'Dialog did not close');
  };
  const widths=async()=>{
    const bad=await page.evaluate(()=>[...document.querySelectorAll('html,#start,#member-auth,#dialog[open]')]
      .filter(el=>el.clientWidth && el.scrollWidth>el.clientWidth+1).map(el=>el.id||el.tagName));
    assert.deepEqual(bad,[]);
  };
  const clean=async()=>{
    await el('#member-auth').waitFor();
    await idle();
    assert(!(await el('#app').isVisible()));
    assert(await page.evaluate(()=>!token&&!board&&!detail&&!actor&&!selected&&!query&&!formKey&&
      !sessionStorage.getItem('cagent-member-session')&&!sessionStorage.getItem('desk-key')&&
      !sessionStorage.getItem('desk-actor')&&!document.querySelector('#dialog[open], [data-context]')));
    const visible=await el('body').innerHTML();
    for(const x of [ownerA,ownerB])for(const text of [x.label,x.marker,x.username]){
      assert(!visible.includes(text),'Private member value remained after exit');
    }
    await widths();
  };
  const open=async()=>{
    await page.goto(url+'#demo=ignored');
    await clean();
    assert.equal(page.url(),url);
    assert(!requests.some(x=>x.startsWith(api)));
    if (mobile) {
      await page.setViewportSize({width:320,height:830});
      await widths();
    }
    await click('[data-member-mode=register]');
    assert(await el('[name=invitation_code]').isVisible());
    await widths();
    await click('[data-member-mode=login]');
    if (mobile) await page.setViewportSize({width:390,height:860});
  };
  const ready=async owner=>{
    await el('#app').waitFor();
    await idle();
    assert(await page.evaluate(name=>!!board?.g1?.offline&&!!board?.g2&&!!board?.g3&&
      !!board?.g4&&!!board?.g4b&&labMode&&!marketReady&&currentUser()===name&&
      !sessionStorage.getItem('desk-key')&&!sessionStorage.getItem('desk-actor')&&
      !localStorage.getItem('cagent-member-session'),owner.username));
    assert.equal(await el('#sidebar nav .navitem').count(),4);
    assert.equal(await el('[data-do=actor], [data-study=share], [data-study=revoke], iframe, a[href^=http]').count(),0);
    assert(!(await el('body').textContent()).includes('切换演练身份'));
    await widths();
  };
  const login=async (owner,pin)=>{
    await el('#member-auth [name=username]').fill(owner.username);
    await el('#member-auth [name=pin]').fill(pin);
    const begin=performance.now();
    await click('#member-auth [type=submit]');
    await ready(owner);
    return Math.round(performance.now()-begin);
  };
  const identity=async owner=>{
    const other=owner===ownerA?ownerB:ownerA;
    const verify=await page.evaluate(({mine,theirs})=>{
      const positions=board.g1.book.positions;
      const content=JSON.stringify(board)+' '+document.body.textContent;
      return {
        positions:positions.map(p=>[p.instrument,p.lot,p.quantity]),
        own:content.includes(mine.label)&&content.includes(mine.marker),
        leaked:[theirs.label,theirs.marker,theirs.username].some(t=>content.includes(t)),
        shared:board.g3.memory.shared,
        exposed:document.querySelectorAll('.r-pair, [data-study=share], [data-study=revoke], [data-do=actor], iframe, a[href^=http]').length
      };
    },{mine:owner,theirs:other});
    assert.deepEqual(verify,{positions:[['NASDAQ:MU','同名批次',owner.quantity]],own:true,leaked:false,shared:[],exposed:0});
  };
  const seed=async owner=>{
    assert(await page.evaluate(()=>!board.g1.book.positions.length&&!board.watchlist.length&&
      !board.g3.memory.items.length&&!board.portfolio.inbox.length&&!board.g4.items.length));
    assert(!(await el('.m-notice').innerText()).includes('已检查的计划暂无新触发'));
    await nav('log');
    await click('#view-heading [data-do=hub-position]');
    await field('instrument','NASDAQ:MU');
    await field('lot','同名批次');
    await field('label',owner.label);
    await field('quantity',owner.quantity);
    await field('currency','USD');
    await widths();await submit();
    await nav('tasks');
    await click('#view-heading [data-do=hub-capture]');
    await field('title',owner.marker);
    await field('locator','同名材料 · 第一段');
    await field('text',owner.marker+'，只在个人资料内使用。');
    await field('symbols','NASDAQ:MU');
    await submit();
    await el('#r-instrument').selectOption('NASDAQ:MU');await idle();
    await click('#r-memory [data-study=judge]');
    await field('hypothesis',owner.marker);
    await field('disproof','下一季交付未达预期。');
    await field('next_step','核查交付节奏。');
    await submit();
    assert((await el('#r-memory').innerText()).includes(owner.marker));
    await identity(owner);
    await nav('watch');
    await el('#g2-strategy').waitFor();
    await widths();
    await nav('today');await identity(owner);
  };
  const reload=async owner=>{
    const before=requests.length;
    await page.reload();
    await ready(owner);await identity(owner);
    const calls=requests.slice(before);
    assert(calls.includes(auth+'/me')&&calls.indexOf(auth+'/me')<calls.indexOf(api+'/daily'));
  };
  const restore=async owner=>{
    // Exercise the BFCache event path without navigating to another site.
    await page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pagehide',{persisted:true})));
    assert(!(await el('#app').isVisible()));
    await Promise.all([
      page.waitForResponse(r=>new URL(r.url()).pathname===auth+'/me'&&r.ok()),
      page.evaluate(()=>window.dispatchEvent(new PageTransitionEvent('pageshow',{persisted:true})))
    ]);
    await ready(owner);
    await identity(owner);
  };
  const expired=async()=>{
    // Revoke this synthetic session separately; an in-app refresh must close
    // the workspace as soon as authorization is no longer valid.
    const ok=await page.evaluate(async endpoint=>{
      const response=await fetch(endpoint,{method:'POST',headers:{
        Authorization:'Bearer '+token,'Content-Type':'application/json'
      },body:'{}'});
      return response.ok;
    },auth+'/logout');
    assert(ok);
    await click('#view-heading [data-do=reload]');
    await clean();
    assert.match(await el('#mb-error').innerText(),/失效/);
  };
  const logout=async()=>{
    await click((mobile?'#top':'#sidebar')+' [data-do=account]');
    assert.equal(await el('[data-do=actor]').count(),0);
    await submit();
    assert.equal(writes.at(-1), auth+'/logout');
    await clean();
  };
  const late=async()=>{
    let ready,release;
    const wait=new Promise(resolve=>{ready=resolve;});
    suspend={ready,release:new Promise(resolve=>{release=resolve;})};
    await el('#sidebar [data-do=nav][data-key=tasks]').click();
    let timeout;
    try {
      await Promise.race([wait,new Promise((_,reject)=>{
        timeout=setTimeout(()=>reject(Error('No pending workspace response')),10000);
      })]);
    } finally {clearTimeout(timeout);}
    return release;
  };
  const revalidate=async()=>{
    const reply=page.waitForResponse(response=>new URL(response.url()).pathname===auth+'/me'&&[401,403].includes(response.status()));
    await page.evaluate(()=>window.dispatchEvent(new Event('focus')));
    await reply;
  };
  return {context,page,el,click,login,logout,open,ready,reload,restore,seed,identity,clean,late,revalidate,expired,
    verify:()=>assert.deepEqual(errors,[])};
}

async function twoUsers(browser,tmp,root,url,pins) {
  const a=await client(browser,url), b=await client(browser,url,true);
  try {
    await Promise.all([a.open(),b.open()]);
    const first=await Promise.all([a.login(ownerA,pins.alice04d),b.login(ownerB,pins.bob04d)]);
    const begin=performance.now();
    await Promise.all([a.seed(ownerA),b.seed(ownerB)]);
    console.log('Local Chrome wall time in ms, concurrent logins including first render',first,
      'parallel position, material, judgment and navigation',Math.round(performance.now()-begin));
    await Promise.all([a.reload(ownerA),b.reload(ownerB)]);
    await a.restore(ownerA);
    await a.expired();
    await a.login(ownerB,pins.bob04d);
    await a.identity(ownerB);
    await a.logout();
    await a.login(ownerA,pins.alice04d);
    await a.identity(ownerA);
    console.log('PASS 04D private MU positions, intake, judgments, four views, reload and same-browser account change');
    const resume=await b.late();
    try {
      await activate(tmp,root,'--disable');
      await b.revalidate();
    } finally {resume();}
    await b.clean();
    await a.reload(ownerA);
    await activate(tmp,root,'--enable');
    await b.login(ownerB,pins.bob04d);await b.identity(ownerB);
    await Promise.all([a.logout(),b.logout()]);
    a.verify();b.verify();
    console.log('PASS 04D disabled account, discarded late response, second owner unaffected, re-enabled account');
  } finally {
    await a.context.close();await b.context.close();
  }
}

async function registration(browser, url, output) {
  const codes=Array.from(output.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),m=>m[1]);
  assert.equal(codes.length,2);
  assert(codes[0]!==codes[1]);
  const pin=String(randomInt(100000,1000000));
  for(const value of [pin,...codes])credentials.add(value);
  const a=await client(browser,url);
  const attempt=async (username,code,status)=>{
    await a.click('[data-member-mode=register]');
    for(const [name,value] of Object.entries({username,pin,repeat:pin,invitation_code:code})){
      await a.el('#member-auth [name="'+name+'"]').fill(value);
    }
    const [res]=await Promise.all([
      a.page.waitForResponse(r=>new URL(r.url()).pathname===auth+'/register'),
      a.click('#member-auth [type=submit]')
    ]);
    assert.equal(res.status(),status);
  };
  try{
    await a.open();
    await a.el('#member-auth [name=username]').fill('not.invited');
    await a.el('#member-auth [name=pin]').fill(pin);
    const [denied]=await Promise.all([
      a.page.waitForResponse(r=>new URL(r.url()).pathname===auth+'/login'),
      a.click('#member-auth [type=submit]')
    ]);
    assert.equal(denied.status(),401);
    await a.clean();
    assert(!await a.el('#member-auth [name=pin]').inputValue());
    await attempt('trial.reader', codes[0], 200);
    await a.ready({username:'trial.reader'});
    await a.logout();
    await attempt('trial.other', codes[0], 403);
    assert((await a.el('#mb-error').innerText()).length);
    for(const field of ['pin','repeat','invitation_code']){
      assert(!await a.el('#member-auth [name="'+field+'"]').inputValue());
    }
    await a.clean();
    a.verify();
    console.log('PASS 04D invited registration, logout, used invitation rejected and private fields cleared');
  }finally{await a.context.close();}
}

async function main() {
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g4d-ui-'));
  const root=path.join(tmp,'dual');
  let browser;
  try {
    browser=await chromium.launch({channel:'chrome',env:env(tmp),args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']});
    await serve(tmp,path.join(tmp,'registration'),(url,output)=>registration(browser,url,output));
    const pins={};
    await serve(tmp,root,async (url,output)=>{
      const codes=Array.from(output.matchAll(/本机一次性邀请码 ([A-Za-z0-9_-]+)/g),m=>m[1]);
      assert.equal(codes.length,2);
      const base=new URL(url).origin;
      assert.equal(new URL(base).hostname,'127.0.0.1');
      // Provision through the same invitation flow as any member. Never
      // persist plain PINs or rely on a separate test-mode login.
      for(const [i,{username}] of [ownerA,ownerB].entries()){
        const pin=pins[username]=String(randomInt(100000,1000000));
        credentials.add(pin); credentials.add(codes[i]);
        const reply=await fetch(base+auth+'/register',{method:'POST',redirect:'error',
          headers:{'Content-Type':'application/json'},body:JSON.stringify({username,pin,invitation_code:codes[i]})});
        assert.equal(reply.status,200);
        const session=await reply.json();
        credentials.add(session.token);
        const exit=await fetch(base+auth+'/logout',{method:'POST',redirect:'error',
          headers:{Authorization:'Bearer '+session.token}});
        assert.equal(exit.status,200);
      }
      await twoUsers(browser,tmp,root,url,pins);
    });
    await serve(tmp,root,async url=>{
      const a=await client(browser,url);
      try{
        await a.open();
        await a.page.goto(url+'#strategy/validation');
        await a.page.reload();
        await a.clean();
        await a.login(ownerA,pins.alice04d);
        assert(await a.el('#c-validation').isVisible());
        assert.equal(a.page.url(),url);
        await a.identity(ownerA);
        await a.logout();a.verify();
        // Force just the second request at initial load to fail. The user
        // must still have a visible way back and no cached private data.
        const detail=api+'/desk/temporarily-unavailable';
        let failed=false;
        await a.page.route(url.replace('/workbench',api+'/daily'),async route=>{
          const response=await route.fetch({maxRedirects:0});
          const data=await response.json();
          data.cursor='temporarily-unavailable';
          data.items=[{task_id:data.cursor}];
          await route.fulfill({response,json:data});
        },{times:1});
        await a.page.route(url.replace('/workbench',detail),route=>{
          failed=true;
          return route.fulfill({status:503,json:{detail:'资料暂不可用，请重试。'}});
        },{times:1});
        await a.el('#member-auth [name=username]').fill(ownerA.username);
        await a.el('#member-auth [name=pin]').fill(pins.alice04d);
        await a.click('#member-auth [type=submit]');
        await a.clean();
        assert(failed && (await a.el('#mb-error').innerText()).includes('请重试'));
        await a.login(ownerA,pins.alice04d);
        await a.identity(ownerA);await a.logout();a.verify();
      }finally{await a.context.close();}
    });
    console.log('PASS 04D service restart, fresh browser sign-in, original membership and private records');
  }finally{
    if(browser)await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
}

main().catch(error=>{
  let text=String(error.stack||error);
  for(const value of credentials)text=text.replaceAll(value,'[redacted]');
  console.error(text.replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
