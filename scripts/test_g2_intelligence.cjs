/** End-to-end Goal 02 browser regression, using a temporary --offline desk only. */
'use strict';
const assert=require('node:assert/strict');
const {spawn}=require('node:child_process');
const {once}=require('node:events');
const fs=require('node:fs');
const os=require('node:os');
const path=require('node:path');
const {chromium}=require('playwright');

const api='/api/v2/research';
const mu='NASDAQ:MU', nv='NASDAQ:NVDA';
const title='甲的演练订单 <em>原件</em>';
const quote='甲的模拟合同，HBM 客户订单交付推迟，尚待验收。';
const corrected='甲的模拟合同，HBM 客户验收已完成，原公告已更正。';
const locator='演练访谈 · 甲的订单问答';
const question={brief:'甲的模拟合同何时完成验收？',strategy:'甲如何核对回踩日的交付预期？'};
const note={brief:'甲的日报判断，核对客户验收进度。',strategy:'甲的策略判断，等待补充披露。'};
const reminder={brief:'甲的日报验收复核',strategy:'甲的策略信号复核'};
const privateText=/甲的|甲如何核对|只属于甲/;

async function launch(tmp,exercise){
  const server=spawn(path.resolve(__dirname,'open_cagent.command'),
    ['--offline','--no-browser','--root',path.join(tmp,'desk')],{
      cwd:tmp,stdio:['ignore','pipe','inherit'],
      env:{HOME:tmp,TMPDIR:tmp,LANG:'en_US.UTF-8',PATH:'/usr/bin:/bin',PYTHON_DOTENV_DISABLED:'1'}
    });
  const exit=once(server,'exit');
  let timer;
  try{
    const url=await new Promise((resolve,reject)=>{
      timer=setTimeout(()=>reject(Error('Offline startup timed out')),20000);
      let logs='';
      server.stdout.on('data',chunk=>{
        logs+=chunk;
        const found=logs.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if(found&&logs.includes('离线缓存'))resolve(found[0]);
      });
      exit.then(()=>reject(Error('Offline service exited early')),reject);
    });
    clearTimeout(timer);
    await exercise(url);
  }finally{
    clearTimeout(timer);
    server.kill('SIGINT');
    const timeout=setTimeout(()=>server.kill('SIGKILL'),4000);
    try{await exit;}finally{clearTimeout(timeout);}
  }
}

async function exercise(browser,url,state,restarted){
  const ctx=await browser.newContext({
    viewport:{width:1440,height:980},serviceWorkers:'block',timezoneId:'UTC',colorScheme:'light'
  });
  const origin=new URL(url).origin,errors=[],posts=[];
  const allowed=new Set(['/demo/session','/g2/search','/desk/actions',
    ...(restarted?[]:['/portfolio','/g1/agenda','/g2/check','/g2/act','/g2/run'])]);
  await ctx.route('**/*',route=>{
    const req=route.request(),target=new URL(req.url());
    if(target.origin!==origin){
      errors.push('Unexpected external request to '+target.hostname);
      return route.abort();
    }
    if(req.method()!=='GET'){
      const name=target.pathname.slice(api.length);
      if(req.method()!=='POST'||!target.pathname.startsWith(api)||!allowed.has(name)){
        errors.push('Unexpected write to '+target.pathname);
        return route.abort();
      }
      const action=req.postDataJSON().action;
      if((name==='/desk/actions'&&action!=='resume')||(name==='/portfolio'&&action!=='capture')||
         (name==='/g1/agenda'&&action!=='add')){
        errors.push('Unexpected action on '+name);
        return route.abort();
      }
      posts.push([name,action]);
    }
    return route.continue();
  });
  const p=await ctx.newPage();
  ctx.on('page',()=>errors.push('Unexpected new page'));
  p.setDefaultTimeout(7000);
  p.on('pageerror',err=>errors.push(err.message));
  p.on('response',r=>{if(r.status()>=400)errors.push(new URL(r.url()).pathname+' '+r.status());});
  const el=s=>p.locator(s);
  const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async selector=>{await el(selector).click();await idle();};
  const nav=key=>click('nav [data-key='+key+']');
  const openBrief=async()=>{
    await click('.i-banner [data-g2=open]');
    await el('#g2-brief').waitFor();
  };
  const daily=key=>click('#g2-brief [data-g2=daily][data-key='+key+']');
  const view=key=>click('#g2-strategy .i-tab[data-key='+key+']');
  const pick=s=>click('#g2-brief [data-g2=company][data-symbol="'+s+'"]');
  const signal=s=>click('#g2-strategy [data-g2=signal][data-symbol="'+s+'"]');
  const field=k=>el('#action-form [name='+k+']');
  const submit=async()=>{
    await click('#action-form [type=submit]');
    assert(!await el('#dialog').isVisible(),await p.innerText('#dialog .warning'));
  };
  const close=()=>click('#dialog .icon-btn[data-do=close]');
  const written=()=>posts.filter(([name])=>!['/demo/session','/g2/search','/desk/actions'].includes(name));
  const absent=async s=>assert.equal(await el(s).count(),0,s);
  const snapshot=()=>p.evaluate(()=>({
    watch:board.watchlist,plans:board.g1.plan,positions:board.g1.book.positions
  }));
  const tabs=async key=>assert.equal(await p.getAttribute('nav [aria-current=page]','data-key'),key);
  const widths=async()=>{
    for(const width of [320,390,740,900,1065,1440]){
      await p.setViewportSize({width,height:940});
      assert(await p.evaluate(()=>document.documentElement.scrollWidth<=innerWidth),'page overflow at '+width);
      assert(await p.evaluate(()=>[...document.querySelectorAll('dialog[open],.i-panel')].every(
        e=>e.scrollWidth<=e.clientWidth+1)),'panel overflow at '+width);
    }
  };
  const version=kind=>p.evaluate(kind=>board.g2[kind].edition,kind);
  const mobileList=async()=>{
    await p.setViewportSize({width:320,height:974});
    const last=el('.i-list .i-pick').last();
    const symbol=await last.getAttribute('data-symbol');
    await last.click();await idle();
    for(const reload of [false,true]){
      if(reload)await click('#view-heading [data-do=reload]');
      const active=el('.i-list [aria-pressed=true]');
      assert.equal(await active.getAttribute('data-symbol'),symbol);
      assert.equal(await p.innerText('.i-split .i-body h3'),symbol);
      assert(await active.evaluate(button=>{
        const item=button.getBoundingClientRect(),list=button.parentElement.getBoundingClientRect();
        return item.left>=list.left-1&&item.right<=list.right+1;
      }),'mobile selection should stay in view');
    }
    await p.setViewportSize({width:1440,height:980});
  };
  const actor=async key=>{
    await click('#sidebar [data-do=account]');
    await click('#dialog [data-do=actor][data-key='+key+']');
    await tabs('today');
  };
  const search=async (found,expected=quote)=>{
    await click('#g2-brief [data-g2=find]');
    await field('query').fill('模拟合同');
    await click('#action-form [type=submit]');
    if(found){
      assert.equal(await el('#i-found .i-evidence').count(),1);
      assert.equal(await p.innerText('#i-found blockquote'),expected);
      await click('#i-found [data-g2=doc]');
      assert((await p.innerText('#dialog')).includes(locator));
      assert((await p.innerText('#dialog .i-mark')).includes(expected));
      await absent('#dialog .i-doc a,#dialog em');
    }else{
      await absent('#i-found .i-evidence');
      assert.match(await p.innerText('#i-found'),/没有命中/);
    }
    await close();
  };
  const decide=async (kind,action,text)=>{
    await click('#g2-'+kind+' [data-g2=decide][data-action='+action+'][data-symbol="'+mu+'"]');
    assert.match(await p.innerText('#dialog .i-cap'),/NASDAQ:MU/);
    if(action==='research'){
      assert((await field('question').inputValue()).length>0);
      await field('question').fill(question[kind]);
    }
    await field('note').fill(text);
    await submit();
    if(action==='research'){
      await tabs('tasks');
      assert.equal(await p.getAttribute('.hub-tabs [aria-pressed=true]','data-key'),'cases');
      assert((await p.innerText('#detail-head')).includes(question[kind]));
      await click('.r-topic-links [data-do=hub-entity]');
      assert.equal(await p.inputValue('#r-instrument'),mu);
    }else assert((await p.innerText('#g2-'+kind+' .i-trail')).includes(text));
  };
  const schedule=async kind=>{
    const task=await p.evaluate(k=>board.g2.links.find(x=>x.kind===k).task_id,kind);
    await click('#g2-'+kind+' [data-g1=todo][data-task="'+task+'"]');
    assert.equal(await field('task_id').inputValue(),task);
    assert.equal(await field('kind').inputValue(),'review');
    assert.equal(await field('title').inputValue(),question[kind]);
    await field('title').fill(reminder[kind]);
    await submit();
    const item=await p.evaluate(title=>board.g1.agenda.items.find(x=>x.title===title),reminder[kind]);
    assert.equal(item.task_id,task);
    assert.equal(item.kind,'review');
  };
  const reminders=async()=>{
    for(const kind of ['brief','strategy']){
      const row=el('#g1 .g-task').filter({hasText:reminder[kind]});
      const task=await p.evaluate(k=>board.g2.links.find(x=>x.kind===k).task_id,kind);
      assert.equal(await row.locator('[data-do=record]').getAttribute('data-id'),task);
      assert.match(await row.innerText(),/复核/);
    }
  };
  const checkEdition=async kind=>{
    await click('#r-evidence [data-g2=edition][data-kind='+kind+'][data-edition="'+state[kind]+'"]');
    assert((await p.innerText('#dialog-label')).endsWith('v'+state[kind]));
    await absent('#dialog [data-g2=decide]');
    if(kind==='brief'){
      await click('#dialog .i-fold > summary');
      assert.equal(await p.innerText('#dialog .i-evidence blockquote'),quote);
      if(state.correction){
        await click('#dialog [data-g2=doc]');
        assert.match(await p.innerText('#dialog'),/此版本已更正/);
        assert((await p.innerText('#dialog .i-mark')).includes(quote));
      }
    }else{
      assert.match(await p.innerText('#dialog'),/NASDAQ:MU/);
      assert.match(await p.innerText('#dialog'),/模拟成交/);
      await click('#dialog summary:has-text("逐日信号")');
      assert.equal(await el('#dialog details[open] tbody tr').count(),40);
      await widths();
    }
    await close();
  };
  const evidence=async (expected=quote)=>{
    await pick(mu);
    const panel='#g2-brief .i-body';
    assert.equal(await p.innerText(panel+' h3'),mu);
    assert.equal(await p.innerText(panel+' .i-evidence b'),title);
    assert.equal(await p.innerText(panel+' .i-evidence blockquote'),expected);
    if(expected===quote)assert.match(await p.innerText(panel),/反证线索/);
    else assert.doesNotMatch(await p.innerText(panel),/反证线索/);
    await absent(panel+' em');
    await click(panel+' [data-g2=doc]');
    assert((await p.innerText('#dialog .i-mark')).includes(expected));
    await close();
  };
  const privateLinks=async()=>{
    await nav('tasks');
    await p.selectOption('#r-instrument',mu);await idle();
    const links=await p.evaluate(()=>board.g2.links.map(x=>[x.kind,x.edition,x.task_id]));
    assert.equal(links.length,2);
    assert.equal(new Set(links.map(x=>x[2])).size,2);
    for(const kind of ['brief','strategy']){
      assert((await p.innerText('#r-evidence')).includes(note[kind]));
      assert((await p.innerText('#r-evidence')).includes(question[kind]));
      await checkEdition(kind);
    }
    return links;
  };
  const performance=async sessions=>{
    await view('performance');
    const expected=await p.evaluate(()=>board.g2.strategy.summary);
    const root='#g2-strategy';
    const values=await el(root+' .i-curve path').evaluateAll(els=>els.slice(1).map(x=>x.getAttribute('d')));
    assert.equal(values.length,2);
    for(const line of values){
      assert.doesNotMatch(line,/NaN|Infinity/);
      assert.equal(line.match(/[ML]/g)?.length,sessions);
    }
    if(sessions===40)assert(expected.trade_count>0);
    if(!expected.trade_count)assert.match(await p.innerText(root),/没有模拟成交/);
    assert.equal(await el(root+' tbody tr').count(),expected.trade_count);
    assert((await p.innerText(root)).includes(expected.return_pct.toFixed(2)+'%'));
    const route=api+'/g2/strategy/versions/'+await version('strategy');
    const [response]=await Promise.all([
      p.waitForResponse(r=>new URL(r.url()).pathname===route),
      click(root+' [data-g2=edition]')
    ]);
    const {days}=await response.json();
    assert.equal(days.length,sessions);
    await click('#dialog summary:has-text("逐日信号")');
    assert.equal(await el('#dialog details[open] tbody tr').count(),sessions);
    await click('#dialog summary:has-text("按交易日核对入选依据")');
    assert.equal(await el('#i-trading-day option').count(),sessions);
    assert.equal(await p.inputValue('#i-trading-day'),String(sessions-1));
    for(const i of [0,Math.floor(sessions/2),sessions-1]){
      await p.selectOption('#i-trading-day',String(i));
      const item=days[i];
      assert.equal(await p.innerText('#i-trading-day option:checked'),item.date);
      assert((await p.innerText('#i-period')).includes(item.date));
      assert((await p.innerText('#i-period')).includes(item.br100_pct.toFixed(2)+'%'));
      const symbols=[...new Set([...item.signals,...item.candidates].map(r=>r.instrument))];
      const headings=await el('#i-period .i-fold summary').allInnerTexts();
      assert.deepEqual(headings.map(s=>s.split(' · ')[0]),symbols);
    }
    const chosen=days.at(-1).signals[0];
    if(chosen){
      await el('#i-period summary').first().click();
      for(const reason of chosen.reasons)assert((await p.innerText('#i-period')).includes(reason));
    }
    await widths();
    await close();
    await widths();
  };
  const missingData=async source=>{
    const panel='#g2-strategy';
    assert.equal(await p.evaluate(()=>board.g2.strategy.source),source);
    await absent(panel+' [data-action=research], '+panel+' [data-g2=signal]');
    await view('pool');
    assert.match(await p.innerText(panel),/待补数据/);
    await view('performance');
    const summary=await p.evaluate(()=>board.g2.strategy.summary);
    assert.deepEqual([summary.return_pct,summary.max_drawdown_pct,summary.benchmark_pct],[null,null,null]);
    assert.match(await p.innerText(panel),/缺少完整的净值记录/);
    assert.deepEqual((await el(panel+' .i-facts').last().locator('strong').allInnerTexts()).slice(0,3),['—','—','—']);
    await absent(panel+' .i-curve');
  };
  try{
    await p.goto(url);await el('.i-banner [data-g2=open]').waitFor();await idle();
    await openBrief();
    assert(await p.evaluate(()=>board.g1.offline&&['brief','strategy'].every(
      k=>board.g2.jobs[k]?.last_success&&board.g2.jobs[k].failures===0)));
    await absent('iframe');
    if(!restarted){
      state.initial=await snapshot();
      const empty=await version('brief');
      state.strategy=await version('strategy');
      assert.equal(await p.evaluate(()=>board.g2.strategy.source),'demo');
      await mobileList();
      await pick(nv);
      assert.equal(await p.innerText('#g2-brief .i-body h3'),nv);
      await absent('#g2-brief .i-evidence');
      await nav('tasks');
      await p.selectOption('#r-instrument',mu);await idle();
      await click('#view-heading [data-do=hub-capture]');
      assert.equal(await field('symbols').inputValue(),mu);
      await field('title').fill(title);
      await field('locator').fill(locator);
      await field('text').fill(quote);
      await submit();
      await nav('today');await openBrief();
      await click('#g2-brief [data-g2=sync]');
      state.brief=await version('brief');
      assert(state.brief>empty);
      await click('#g2-brief [data-g2=sync]');
      assert.equal(await version('brief'),state.brief,'identical check must not create an edition');
      assert((await p.innerText('.i-banner')).includes(title));
      await evidence();
      await widths();
      await search(true);
      await daily('events');
      await click('#g2-brief .i-fold > summary');
      assert.equal(await p.innerText('#g2-brief blockquote'),quote);
      await daily('sources');
      assert.match(await p.innerText('#g2-brief'),/本人收件箱/);
      await daily('past');
      await click('#g2-brief [data-edition="'+empty+'"]');
      assert(!(await p.textContent('dialog')).includes(title));
      await close();
      await daily('brief');await pick(mu);
      await decide('brief','confirm','只属于甲的复核意见');
      await decide('brief','research',note.brief);
      await checkEdition('brief');
      await nav('today');await openBrief();await pick(mu);
      await schedule('brief');
      await nav('watch');
      const panel='#g2-strategy';
      await absent('#main [data-do=watch], #main [data-do=unwatch], #main #g-plans');
      assert.match(await p.innerText(panel),/合成演练/);
      await mobileList();
      await signal(mu);
      assert.match(await p.innerText(panel+' .i-body'),/已触发/);
      assert.match(await p.innerText(panel+' .i-body'),/Clenow90/);
      assert.match(await p.innerText(panel+' .i-body'),/Sharpe90/);
      assert.match(await p.innerText(panel+' .i-body'),/先记录本版/);
      await absent(panel+' .i-body .i-evidence');
      await decide('strategy','initial','只属于甲的信号初判');
      await click(panel+' .i-body .i-fold > summary');
      assert.equal(await el(panel+' .i-evidence').count(),3);
      assert.match(await p.innerText(panel),/合成证据/);
      await absent(panel+' [data-g2=doc]');
      await widths();
      await click('[data-paper-toggle]');
      await view('pool');
      assert.match(await p.innerText(panel),/MA100/);
      assert.match(await p.innerText(panel),/NASDAQ:MU/);
      await widths();
      await performance(40);
      await view('signal');await signal(mu);
      await click(panel+' .i-body [data-do=hub-entity]');
      assert.equal(await p.inputValue('#r-instrument'),mu);
      await nav('watch');
      await absent(panel+' [data-action=initial]');
      await decide('strategy','confirm','甲的交付进展复核');
      await decide('strategy','research',note.strategy);
      await checkEdition('strategy');
      await nav('watch');
      await absent(panel+' [data-action=research]');
      assert.match(await p.innerText(panel+' .i-trail'),/只属于甲的信号初判/);
      await schedule('strategy');
      await click(panel+' [data-g2=sample]');
      await missingData('sample');
      await click(panel+' [data-g2=config]');
      await field('source').selectOption('local');
      await submit();
      await missingData('local');
      await click(panel+' [data-g2=demo]');
      assert.equal(await p.evaluate(()=>board.g2.strategy.source),'demo');
      assert.match(await p.innerText(panel+' .i-trail'),/只属于甲的信号初判/);
      const previous=await p.evaluate(()=>board.g2.strategy.version);
      await click(panel+' [data-g2=config]');
      await field('sessions').fill('18');
      await field('cost_bps').fill('25');
      await field('touch_pct').fill('3');
      await click('#dialog .i-fold > summary');
      assert.equal(await field('etf').inputValue(),'NASDAQ:SOXX');
      await widths();
      await submit();
      state.current=await version('strategy');
      assert(state.current>state.strategy);
      assert.notEqual(await p.evaluate(()=>board.g2.strategy.version),previous);
      assert.equal(await p.evaluate(()=>board.g2.strategy.config.cost_bps),25);
      assert.doesNotMatch(await p.innerText(panel),/只属于甲/);
      await performance(18);
      await view('past');
      await click(panel+' [data-g2=edition][data-edition="'+state.strategy+'"]');
      assert((await p.innerText('#dialog')).includes(previous));
      await click('#dialog summary:has-text("参数快照")');
      assert.match(await p.innerText('#dialog details[open]'),/单边成本 bp\s+10/);
      await close();
      state.links=await privateLinks();
      // A correction should replace search results and the fresh brief, but
      // the research topic must keep pointing to the original excerpt.
      await click('#r-evidence [data-do=hub-source]');
      await click('#dialog [data-do=hub-revise]');
      assert.equal(await field('text').inputValue(),quote);
      await field('text').fill(corrected);
      await submit();
      await nav('today');await openBrief();
      await click('#g2-brief [data-g2=sync]');
      state.correction=await version('brief');
      assert(state.correction>state.brief);
      await evidence(corrected);
      await search(true,corrected);
      await reminders();
      assert.deepEqual(await snapshot(),state.initial);
      await click('[data-do=independent]');
      await absent('#g2-brief,#g2-strategy,[data-g2]');
      assert.doesNotMatch(await p.textContent('body'),privateText);
      await click('[data-do=independent]');
      await actor('b');
      assert.equal(await version('strategy'),state.strategy);
      assert.equal(await p.evaluate(()=>board.g2.links.length),0);
      assert.doesNotMatch(await p.textContent('body'),privateText);
      await openBrief();
      await search(false);
      await nav('watch');await signal(mu);
      assert.doesNotMatch(await p.textContent('body'),privateText);
      assert.equal(await el(panel+' [data-action=initial]').count(),1);
      assert.deepEqual(written().filter(([name])=>name==='/g2/act').map(([,action])=>action),
        ['confirm','research','initial','confirm','research']);
      assert.equal(written().filter(([name])=>name==='/g2/run').length,4);
      assert.equal(written().filter(([name])=>name==='/portfolio').length,2);
      assert.equal(written().filter(([name])=>name==='/g1/agenda').length,2);
    }else{
      assert((await version('brief'))>=state.correction);
      await evidence(corrected);await search(true,corrected);
      await reminders();
      assert.equal(await version('strategy'),state.current);
      await nav('watch');
      assert.equal(await p.evaluate(()=>board.g2.strategy.config.cost_bps),25);
      await performance(18);
      assert.deepEqual(await privateLinks(),state.links);
      assert.deepEqual(await snapshot(),state.initial);
      assert.deepEqual(written(),[]);
    }
    assert.deepEqual(errors,[]);
    assert.equal(ctx.pages().length,1);
    console.log(restarted?'PASS Goal 02 restart retained settings, original evidence, tasks and unchanged holdings':
      'PASS Goal 02 offline briefing, source lookup, signal review, replay, version comparison, research and actor isolation');
  }catch(error){
    if(errors.length)console.error(errors);
    console.error('Desk messages',await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw error;
  }finally{
    await ctx.close();
  }
}

async function run(){
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g2-intelligence-'));
  let browser;
  try{
    browser=await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    const state={};
    for(const restarted of [false,true]){
      await launch(tmp,url=>exercise(browser,url,state,restarted));
    }
  }finally{
    if(browser)await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
}

run().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
