/** Daily Update v0.3. A disposable offline CLI desk and a fresh Chrome context per launch. */
'use strict';
const assert=require('node:assert/strict');
const fs=require('node:fs'),os=require('node:os'),path=require('node:path');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const {chromium}=require('playwright');

const api='/api/v2/research';
const mu='NASDAQ:MU',amd='NASDAQ:AMD',nv='NASDAQ:NVDA';
const joint='演练甲 · 两家公司 <em>交付更新</em>',social='演练甲 · 尚待查证的帖子';
const post='仅作线索，交付节奏仍须向客户查证。';

async function launch(tmp,exercise){
  const child=spawn(path.join(__dirname,'open_cagent.command'),
    ['--offline','--no-browser','--root',path.join(tmp,'lab')],{
      cwd:tmp,stdio:['ignore','pipe','inherit'],
      env:{HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',PYTHON_DOTENV_DISABLED:'1'}
    });
  const exited=once(child,'exit');
  let timer;
  try{
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('Offline startup timed out')),20000);
      let log='';
      child.stdout.on('data',chunk=>{
        log+=chunk;
        const link=log.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if(link&&log.includes('离线缓存'))resolve(link[0]);
      });
      exited.then(()=>reject(Error('Offline launcher stopped')),reject);
    });
    clearTimeout(timer);
    await exercise(url);
  }finally{
    clearTimeout(timer);
    child.kill('SIGINT');
    const kill=setTimeout(()=>child.kill('SIGKILL'),5000);
    try{await exited;}finally{clearTimeout(kill);}
  }
}

function deliver(tmp){
  const dir=path.join(tmp,'lab','news','demo-a');
  fs.mkdirSync(dir,{recursive:true});
  function put(locator,kind,title,text,instruments){
    const row={locator,kind,title,text,instruments,source:'演练甲授权材料'};
    fs.writeFileSync(path.join(dir,locator+'.json'),JSON.stringify(row),{flag:'wx'});
  }
  put('shipment','report',joint,'甲的两家公司交付记录，模拟原文第一段。',[mu,amd,'NYSE:MU']);
  put('order','news','演练甲 · 模拟新订单','单独核对客户的订单日期。',[nv]);
  put('untagged','news','演练甲 · 市场消息','未关联任何持仓或自选。',[]);
  put('post','social',social,post,[amd]);
}

async function exercise(browser,tmp,url,saved){
  const context=await browser.newContext({
    viewport:{width:1440,height:940},colorScheme:'light',timezoneId:'UTC',serviceWorkers:'block'
  });
  const origin=new URL(url).origin, errors=[], writes=[];
  const restarting=!!saved;
  let quiet=false;
  await context.route('**/*',async route=>{
    const req=route.request(),target=new URL(req.url()),name=target.pathname.slice(api.length);
    if(target.origin!==origin){
      errors.push('External request to '+target.hostname);
      return route.abort();
    }
    if(req.method()!=='GET'){
      const allowed=req.method()==='POST'&&target.pathname.startsWith(api+'/')&&(
        name==='/demo/session'||(name==='/desk/actions'&&req.postDataJSON().action==='resume')||
        (!restarting&&['/g2/check','/g2/feed/read','/g2/feed/research','/g2/feed/social'].includes(name)));
      if(!allowed){
        errors.push('Unexpected write to '+target.pathname);
        return route.abort();
      }
      if(name.startsWith('/g2/'))writes.push({name,body:req.postDataJSON()});
    }
    // A cold offline cache has pending prices. Simulate completed checks for
    // one read only, leaving the real service, plan history and disk untouched.
    if(quiet&&target.pathname===api+'/daily'){
      const response=await route.fetch({maxRedirects:0}),json=await response.json();
      for(const plan of json.g1.plan.plans)plan.state='watching';
      for(const source of json.g2.brief.sources)source.status='checked';
      return route.fulfill({response,json});
    }
    return route.continue();
  });
  const p=await context.newPage();
  p.setDefaultTimeout(6500);
  context.on('page',()=>errors.push('Unexpected new tab'));
  p.on('pageerror',error=>errors.push(error.message));
  p.on('response',r=>{if(r.status()>=400)errors.push(new URL(r.url()).pathname+' '+r.status());});
  const el=s=>p.locator(s);
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async selector=>{await el(selector).click();await idle();};
  const view=async key=>{
    await click('[data-m-view='+key+']');
    assert.equal(await el('[data-m-view][aria-pressed=true]').getAttribute('data-m-view'),key);
  };
  const pick=s=>click('.g-tracks button.g-watch[data-symbol="'+s+'"]');
  const read='#view-heading [data-m=read]',reload='#view-heading [data-do=reload]';
  const card=id=>'.m-story[data-entry="'+id+'"]';
  const close=()=>click('#dialog .icon-btn');
  const actor=async key=>{
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key='+key+']');
    await el('#g1.m-home').waitFor();
  };
  const feed=()=>p.evaluate(()=>board.g2.feed);
  const links=()=>p.evaluate(()=>board.g2.links.filter(r=>r.document_id));
  const protectedState=()=>p.evaluate(()=>({
    checkpoint:board.checkpoint,plans:board.g1.plan,agenda:board.g1.agenda,
    positions:board.g1.book.positions,watch:board.watchlist,filings:board.day.brief.items,
    due:board.day.due,priority:board.day.priority,gaps:board.day.gaps
  }));
  async function layout(){
    for(const width of [320,390,1024,1440]){
      await p.setViewportSize({width,height:940});
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'page overflow at '+width);
      for(const s of ['.m-notice','.m-queue','.m-calendar','.m-view','.g-tracks']){
        assert(await el(s).isVisible(),s+' hidden at '+width);
        assert(await el(s).evaluate(x=>x.scrollWidth<=x.clientWidth+1),s+' overflow at '+width);
      }
    }
  }
  async function empty(){
    const data=await feed();
    assert.deepEqual(data.news,[]);
    assert.deepEqual(data.social,[]);
    assert.equal(data.last_read_at,null);
    assert(await el(read).isDisabled());
    assert.match(await p.innerText('.m-stream-empty'),/暂无.*资讯/);
    assert.equal(await el('.m-story,iframe').count(),0);
    await view('social');
    assert.match(await p.innerText('.m-stream-empty'),/尚未接入社媒实时采集/);
    await view('news');
  }
  async function original(selector){
    await click(selector);
    assert((await p.innerText('#dialog .i-mark')).includes(post));
    assert.equal(await el('#dialog .i-body a').count(),0);
    await close();
  }
  try{
    await p.goto(url);await el('#g1.m-home .m-stream').waitFor();await idle();
    assert(await p.evaluate(()=>board.g1.offline));
    assert.equal(await el('[data-m-view][aria-pressed=true]').getAttribute('data-m-view'),'news');
    assert.equal(await el('iframe').count(),0);
    assert.match(await p.innerText('.g-tape .g-bar'),/离线缓存/);
    assert.match(await p.innerText('.m-notice'),/检查尚未完成/);
    assert.match(await p.innerText('.m-cause'),/暂无可核对的完整收盘行情/);
    if(!saved){
      await empty();
      await layout();
      quiet=true;await click(reload);quiet=false;
      assert.match(await p.innerText('.m-notice.m-quiet'),/暂无新触发/);
      assert.equal(await el('.m-notice [data-m=review],.m-notice [data-g1=reviewFor]').count(),0);
      await click(reload);
      assert.match(await p.innerText('.m-notice'),/检查尚未完成/);
      await click('.m-notice [data-m=coverage]');
      assert(await el('#m-report[open] #g2-brief [data-key=sources][aria-pressed=true]').isVisible());
      deliver(tmp);
      await click('#g2-brief [data-g2=sync]');
      const before=await feed();
      assert.equal(before.news.length,3);
      assert(before.news.every(d=>!d.read));
      assert.equal(before.social.length,1);
      const news=before.news.find(d=>d.title===joint),tip=before.social[0];
      assert.equal(tip.title,social);
      assert(!('read' in tip));
      assert.equal(await el('.m-story').count(),2,'market-only article must stay out of the tracked list');
      await click('[data-m=broader]');
      assert.equal(await el('.m-story').count(),3);
      assert.match(await p.innerText('.m-stream'),/演练甲 · 市场消息/);
      await click('[data-m=broader]');
      assert.equal(await el('.m-story').count(),2);
      assert.equal(await p.innerText(card(news.id)+' strong'),joint);
      assert.equal(await el('.m-story em').count(),0);
      await layout();
      const baseline=await protectedState();
      const notice=await p.innerText('.m-notice');
      await pick(nv);
      assert.equal(await el('.m-story').count(),1);
      assert.match(await p.innerText('.m-story'),/模拟新订单/);
      await view('social');
      assert.equal(await el('.m-story').count(),0);
      await pick(amd);
      assert.match(await p.innerText('.m-story'),/社媒.*未核实/);
      await original(card(tip.id)+' [data-g2=doc]');
      await view('chart');
      assert.match(await p.innerText('.g-chart-head'),/NASDAQ:AMD/);
      assert.match(await p.innerText('.g-tv'),/离线/);
      assert.equal(await el('iframe,.m-story').count(),0);
      await view('social');
      assert(await el('.g-tv').isHidden());
      assert(await el(card(tip.id)).isVisible());
      await click(read);
      assert.deepEqual(writes.map(x=>x.name),['/g2/check','/g2/feed/read']);
      assert.deepEqual(writes[1].body.document_ids,before.news.map(d=>d.id));
      assert.equal(writes[1].body.edition,before.edition);
      const after=await feed();
      assert.deepEqual(after.social,before.social);
      assert.deepEqual(after.news,before.news.map(d=>({...d,read:true})));
      assert(Number.isFinite(Date.parse(after.last_read_at)));
      assert.match(await p.innerText('.m-heading-info'),/上次资讯已阅/);
      assert.deepEqual(await protectedState(),baseline);
      assert.equal(await p.innerText('.m-notice'),notice);
      assert.deepEqual(await links(),[]);
      assert(await el(read).isDisabled());
      await view('news');
      assert.equal(await el('.m-story').count(),1);
      assert.match(await p.innerText(card(news.id)),/已阅/);
      await click('.m-scope [data-m=scope]');
      await click(card(news.id)+' [data-m=research]');
      const select='#action-form [name=instrument]';
      assert.deepEqual(await el(select+' option').evaluateAll(rows=>rows.map(x=>x.value).sort()),[amd,mu]);
      await p.selectOption(select,mu);
      await click('#action-form [type=submit]');
      assert(await el('#dialog').isHidden());
      await pick(amd);
      await click(card(news.id)+' [data-m=research]');
      await view('social');
      await click(card(tip.id)+' [data-m=research]');
      const created=await links();
      assert.equal(created.length,3);
      assert.equal(new Set(created.map(r=>r.task_id)).size,3);
      assert.deepEqual(writes.slice(2).map(x=>[x.name,x.body.document_id,x.body.instrument]),[
        ['/g2/feed/research',news.id,mu],['/g2/feed/research',news.id,amd],['/g2/feed/research',tip.id,amd]
      ]);
      const lead=created.find(r=>r.channel==='social');
      assert.equal(lead.document_id,tip.id);
      assert.match(lead.note,/待核对社媒.*尚未形成判断/);
      assert.deepEqual(await protectedState(),baseline);
      saved={news:news.id,tip:tip.id,readAt:after.last_read_at,created};
    }
    assert.deepEqual(await links(),saved.created);
    assert(await el(read).isDisabled());
    const state=await feed();
    assert(state.news.every(d=>d.read));
    assert.equal(state.last_read_at,saved.readAt);
    if(await el('#mq-more:not([open])').count())await click('#mq-more > summary');
    for(const link of saved.created){
      const doc=state[link.channel].find(d=>d.id===link.document_id);
      assert.equal(doc.tasks[link.instrument],link.task_id);
      assert.equal(link.title,doc.title);
      assert.equal(link.revision,doc.revision);
      const entry=el('.m-queue [data-do=record][data-id="'+link.task_id+'"]');
      assert.equal(await entry.count(),1);
      assert(await entry.isVisible());
    }
    await pick(amd);await view('news');
    assert(await el(card(saved.news)+' [data-do=record]').isVisible());
    await view('social');
    assert(await el(card(saved.tip)+' [data-do=record]').isVisible());
    await layout();
    await click('.rail-watch [data-do=hub-entity][data-symbol="'+amd+'"]');
    assert.equal(await p.inputValue('#r-instrument'),amd);
    assert.equal(await el('nav [aria-current=page]').getAttribute('data-key'),'tasks');
    await original('#r-evidence [data-g2=doc][data-doc="'+saved.tip+'"]');
    await click('nav [data-key=today]');
    await click('[data-do=independent]');
    assert.equal(await el('.m-story,#m-report,#m-filings,#m-archive').count(),0);
    assert.doesNotMatch(await p.textContent('body'),/演练甲|交付节奏仍须/);
    await click('[data-do=independent]');
    await actor('b');
    assert.doesNotMatch(await p.textContent('body'),/演练甲|交付节奏仍须/);
    assert.deepEqual(await links(),[]);
    await empty();
    await actor('a');
    assert.deepEqual(await links(),saved.created);
    assert(await el(read).isDisabled());
    assert.equal(writes.length,restarting?0:5);
    await pick(mu);await view('social');
    const manual='演练甲 · 手动粘贴 <em>原句</em>';
    if(!restarting){
      await click('[data-m=capture]');
      assert.equal(await p.inputValue('#action-form [name=instrument]'),mu);
      for(const [key,value] of Object.entries({source:'本人投递',locator:'https://example.invalid/offline',
        title:manual,text:'未经核实的渠道线索，等待原厂确认。'})){
        await p.fill('#action-form [name='+key+']',value);
      }
      await click('#action-form [type=submit]');
      assert.deepEqual(writes.slice(5).map(w=>w.name),['/g2/feed/social','/g2/check']);
    }
    assert.equal(await el('.m-stream .m-story strong').innerText(),manual);
    assert.equal(await el('.m-story em,.m-story a').count(),0);
    assert.equal((await feed()).last_read_at,saved.readAt);
    assert.deepEqual(await links(),saved.created);
    assert.deepEqual(errors,[]);
    assert.equal(context.pages().length,1);
    return saved;
  }catch(error){
    console.error('Browser errors',errors,'Desk messages',await el('.toast:visible,dialog[open] .warning').allInnerTexts());
    throw error;
  }finally{await context.close();}
}

async function main(){
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-daily-v03-'));
  let browser;
  try{
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    let saved;
    for(let pass=0;pass<2;pass++){
      await launch(tmp,async url=>{saved=await exercise(browser,tmp,url,saved);});
    }
    console.log('PASS Daily Update v0.3 offline, quiet and incomplete checks, read isolation, news, social leads, multi-symbol research, charts, sidebar and restart');
  }finally{
    if(browser)await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
}

main().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
