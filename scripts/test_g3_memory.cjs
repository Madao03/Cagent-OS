/** Offline Chrome regression for private research, due work and reciprocal comparison. */
'use strict';
const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const api = '/api/v2/research';
const memory = api + '/g3/memory';
const mu = 'NASDAQ:MU', period = 'mu-fy25-q2-v1', earlier = 'mu-fy25-q1-v1';
const reported = period, adjusted = period + '-adjusted';
const today = new Date().toISOString().slice(0,10);
const oldSummary = '已替换的第一版对照';
const summaryA = '优先验证交付节奏';
const summaryB = '独立核对价格变化';
const privateA = /甲私有|甲的分歧/;
const privateB = /乙私有|不同口径的摘要|其他财季的摘要/;
const books = new Map();

async function launch(tmp, test) {
  const server = spawn(path.join(__dirname,'open_cagent.command'),
    ['--offline','--no-browser','--root',path.join(tmp,'desk')], {
      cwd:tmp, stdio:['ignore','pipe','inherit'],
      env:{HOME:tmp,TMPDIR:tmp,PATH:'/usr/bin:/bin',LANG:'en_US.UTF-8',PYTHON_DOTENV_DISABLED:'1'},
    });
  const exit = once(server,'exit');
  let timer;
  try {
    const url = await new Promise((resolve,reject)=>{
      timer = setTimeout(()=>reject(Error('Offline launcher timed out')),15000);
      let output = '';
      server.stdout.on('data', chunk=>{
        output += chunk;
        const match = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if (match && output.includes('离线缓存')) resolve(match[0]);
      });
      exit.then(()=>reject(Error('Offline launcher exited early')),reject);
    });
    clearTimeout(timer);
    await test(url);
  } finally {
    clearTimeout(timer);
    server.kill('SIGINT');
    const timeout = setTimeout(()=>server.kill('SIGKILL'),5000);
    try { await exit; } finally { clearTimeout(timeout); }
  }
}

async function exercise(browser, url, restarted) {
  const ctx = await browser.newContext({
    viewport:{width:1380,height:960},timezoneId:'UTC',serviceWorkers:'block',
  });
  const errors = [], writes = [];
  const origin = new URL(url).origin;
  await ctx.route('**/*', route=>{
    const req = route.request(), target = new URL(req.url());
    if (target.origin !== origin) {
      errors.push('External request to ' + target.hostname);
      return route.abort();
    }
    if (req.method() !== 'GET' && target.pathname !== api + '/demo/session') {
      if (req.method() !== 'POST' || target.pathname !== memory) {
        errors.push('Unexpected write to ' + target.pathname);
        return route.abort();
      }
      writes.push(req.postDataJSON().action);
    }
    return route.continue();
  });
  const page = await ctx.newPage();
  page.setDefaultTimeout(6500);
  page.on('pageerror', error=>errors.push(error.message));
  page.on('response', r=>{
    if (r.status() >= 400) errors.push(new URL(r.url()).pathname + ' ' + r.status());
  });
  const el = selector=>page.locator(selector);
  const field = key=>el('#action-form [name="'+key+'"]');
  const idle = ()=>page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click = async selector=>{await el(selector).click(); await idle();};
  const select = async (selector,value)=>{await el(selector).selectOption(value); await idle();};
  const waitFor = pathname=>page.waitForResponse(r=>new URL(r.url()).pathname===pathname);
  const nav = key=>click('#sidebar [data-do=nav][data-key='+key+']');
  const basis = name=>click('[data-study=basis][data-basis='+name+']');
  const pair = el('#r-memory .r-pair');
  const due = '#g1 [data-do=hub-entity][data-report="'+adjusted+'"]';
  let actor = 'a';
  async function daily(action) {
    const [response] = await Promise.all([waitFor(api+'/daily'),action()]);
    const board = await response.json();
    assert(board.g1.offline && !board.g1.updating);
    const book = {portfolio:board.portfolio,plans:board.g1.plan,agenda:board.g1.agenda};
    if (!books.has(actor)) {
      const holding = board.portfolio.positions.find(x=>x.instrument===mu);
      assert.equal(holding.quantity,actor==='a'?'10':'5');
      books.set(actor,book);
    }
    assert.deepEqual(book,books.get(actor));
    assert.doesNotMatch(JSON.stringify(board.g3),actor==='a'?privateB:privateA);
    return board.g3.memory;
  }
  async function switchTo(next) {
    await click('#sidebar [data-do=account]');
    actor = next;
    const state = await daily(()=>click('#dialog [data-do=actor][data-key='+next+']'));
    assert.doesNotMatch(await el('body').textContent(),next==='a'?privateB:privateA);
    return state;
  }
  async function submit(action,version) {
    const [response,state] = await Promise.all([
      waitFor(memory),daily(()=>click('#action-form [type=submit]')),
    ]);
    assert.equal(response.status(),200);
    assert.deepEqual(await response.json(),{version});
    const submitted = response.request().postDataJSON();
    assert.equal(submitted.action,action);
    assert.equal(submitted.expected_version,version-1);
    assert.equal(state.version,version);
    assert(!await el('#dialog').isVisible());
    return submitted;
  }
  async function checkContext(key,eps='',pe='') {
    assert.equal(await el('#r-instrument').inputValue(),mu);
    assert.equal(await el('#r-period').inputValue(),key.replace(/-adjusted$/,''));
    assert.equal(await el('[data-study=basis][aria-pressed=true]').getAttribute('data-basis'),
      key.endsWith('-adjusted')?'adjusted':'reported');
    assert.equal(await el('#r-eps').inputValue(),eps);
    assert.equal(await el('#r-pe').inputValue(),pe);
  }
  async function trial(eps,pe,result) {
    await el('#r-eps').fill(eps);
    await el('#r-pe').fill(pe);
    assert((await el('#r-valuation').innerText()).includes('$'+result));
  }
  async function save(key,version,label,revise=false) {
    await click('#r-model [data-study=judge]');
    assert.equal(await field('hypothesis').inputValue(),revise?'甲私有初判':'');
    await field('hypothesis').fill(label);
    await field('disproof').fill(label+'反证');
    await field('next_step').fill(label+'下一步');
    if (actor==='a') await field('due').fill(today);
    if (revise) {
      await click('#action-form details summary');
      await field('divergence').selectOption('valuation');
      await field('divergence_note').fill('甲的分歧仅本人留存');
    }
    const body = await submit('save',version);
    assert.equal(body.instrument,mu);
    assert.equal(body.report_id,key);
    assert((await el('#r-memory > .r-paper').innerText()).includes(label));
    assert(await pair.locator('[data-study=share]').isVisible());
  }
  async function share(view,version,include=false) {
    await click('#r-memory [data-study=share]');
    assert.equal(await field('view').inputValue(),'');
    await field('view').fill(view);
    if (await field('include_trial').count()) assert(!await field('include_trial').isChecked());
    if (include) await field('include_trial').check();
    const body = await submit('share',version);
    assert.deepEqual(body,{
      action:'share',request_id:body.request_id,expected_version:version-1,
      view_version:version-1,view,include_trial:include,
    });
    assert((await pair.innerText()).includes(view));
  }
  async function waiting() {
    assert.match(await pair.innerText(),/等待对方/);
    assert.doesNotMatch(await pair.innerText(),/另一位研究者/);
  }
  async function matched() {
    const text = await pair.innerText();
    assert(text.includes(summaryA) && text.includes(summaryB));
    assert(!text.includes(oldSummary));
    assert.match(text,/EPS 9\.000000 × PE 14/);
    assert.doesNotMatch(text,/EPS 8\.25|甲私有|乙私有|12000|稀释股数/);
  }
  async function revisions() {
    await checkContext(adjusted,'8.25','16');
    const latest = await el('#r-memory > .r-paper').innerText();
    assert.match(latest,/甲私有修订/);
    assert.match(latest,/甲的分歧仅本人留存/);
    assert.match(latest,/\$132/);
    await click('#r-memory details summary');
    const old = await el('#r-memory details .r-paper').innerText();
    assert.match(old,/甲私有初判/);
    assert.match(old,/\$126\.88/);
  }
  try {
    const initial = await daily(()=>page.goto(url));
    await el('#g1 .g-tape .g-bar').waitFor();
    await idle();
    assert.match(await el('#g1 .g-tape .g-bar').innerText(),/离线缓存/);
    assert.equal(initial.version,restarted?4:0);
    if (restarted) assert(await el(due).isVisible());
    await nav('tasks');
    await el('#r-model').waitFor();
    if (!restarted) {
      await select('#r-period',period);
      await basis('adjusted');
      await el('#r-eps').fill('7.25');
      assert.match(await el('#r-valuation').innerText(),/同时填写/);
      await trial('7.25','17.5','126.88');
      await basis('reported');
      await checkContext(reported);
      await basis('adjusted');
      await select('#r-period',earlier);
      await checkContext(earlier+'-adjusted');
      await select('#r-period',period);
      await select('#r-instrument','NASDAQ:NVDA');
      assert.equal(await el('#r-eps').inputValue(),'');
      assert.equal(await el('#r-pe').inputValue(),'');
      await select('#r-instrument',mu);
      await checkContext(adjusted,'7.25','17.5');
      assert.deepEqual(writes,[]);
      await save(adjusted,1,'甲私有初判');
      await share(oldSummary,2);
      await waiting();
      await trial('8.25','16','132');
      await save(adjusted,3,'甲私有修订',true);
      await revisions();
      await basis('reported');
      await nav('today');
      assert.match(await el('#g1').innerText(),/甲私有修订下一步/);
      await click(due);
      await checkContext(adjusted,'8.25','16');
      await share(summaryA,4);
      await waiting();
      const other = await switchTo('b');
      assert.deepEqual(other,{version:0,items:[],shared:[]});
      assert.equal(await el(due).count(),0);
      await nav('tasks');
      await select('#r-period',period);
      await checkContext(reported);
      await save(reported,1,'乙私有法定口径');
      await share('不同口径的摘要',2);
      await waiting();
      await basis('adjusted');
      await select('#r-period',earlier);
      await save(earlier+'-adjusted',3,'乙私有另一季');
      await share('其他财季的摘要',4);
      await waiting();
      await select('#r-period',period);
      await checkContext(adjusted);
      await click('#r-build summary');
      await el('#r-revenue').fill('1');
      await el('#r-margin').fill('101');
      await el('#r-shares').fill('128');
      assert(!await el('#r-eps').isEditable());
      assert.equal(await el('#r-eps').inputValue(),'');
      await el('#r-margin').fill('100');
      assert.equal(await el('#r-eps').inputValue(),'0.007813');
      await el('#r-revenue').fill('12000');
      await el('#r-margin').fill('15');
      await el('#r-shares').fill('200');
      await el('#r-pe').fill('14');
      await checkContext(adjusted,'9.000000','14');
      assert.match(await el('#r-valuation').innerText(),/\$126/);
      await save(adjusted,5,'乙私有同口径');
      assert.match(await el('#r-memory > .r-paper').innerText(),/营收 12000/);
      assert(!(await el('body').textContent()).includes(summaryA));
      await share(summaryB,6,true);
      await matched();
      assert.deepEqual(writes,Array(5).fill(['save','share']).flat());
    } else {
      await revisions();
      await matched();
      await click('#top [data-do=independent]');
      assert.doesNotMatch(await el('body').textContent(),privateA);
      assert(!(await el('body').textContent()).includes(summaryB));
      await click('#top [data-do=independent]');
      await nav('tasks');
      await matched();
      await click('#r-memory [data-study=revoke]');
      const body = await submit('revoke',5);
      assert.equal(body.view_version,3);
      assert(!(await pair.innerText()).includes(summaryB));
      const state = await switchTo('b');
      assert.deepEqual(state.shared,[]);
      await nav('tasks');
      await checkContext(adjusted,'9.000000','14');
      assert.equal(await el('#r-revenue').inputValue(),'12000');
      assert.equal(await el('#r-margin').inputValue(),'15');
      assert.equal(await el('#r-shares').inputValue(),'200');
      await waiting();
      assert(!(await el('body').textContent()).includes(summaryA));
      assert.deepEqual(writes,['revoke']);
    }
    assert.deepEqual(errors,[]);
    console.log(restarted ?
      'PASS fresh Chrome session restored both judgments and original holdings, revocation closed comparison' :
      'PASS private revisions, due return, basis and quarter isolation, reciprocal summaries and optional assumptions');
  } catch (error) {
    if (errors.length) console.error('Browser errors:',errors);
    console.error('Desk messages:',await el('#action-form .warning, .toast:visible').allInnerTexts());
    throw error;
  } finally {
    await ctx.close();
  }
}

async function forecastAndCitations(browser,url) {
  const ctx=await browser.newContext({viewport:{width:390,height:870},timezoneId:'UTC',serviceWorkers:'block'});
  try {
    const p=await ctx.newPage(), errors=[];
    p.setDefaultTimeout(5500);
    p.on('pageerror',e=>errors.push(e.message));
    await p.route('**/*',r=>{
      if(new URL(r.request().url()).origin===new URL(url).origin)return r.continue();
      errors.push('unexpected external request');
      return r.abort();
    });
    const idle=()=>p.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
    const click=async selector=>{await p.locator(selector).first().click();await idle()};
    const field=(k,v)=>p.locator('#dialog [name="'+k+'"]').fill(v);
    const submit=async()=>{
      await click('#dialog [type=submit]');
      assert(!(await p.locator('#dialog').isVisible()),await p.locator('dialog .warning').innerText());
    };
    const enter=async()=>{
      if(p.url()==='about:blank')await p.goto(url); else await p.reload();
      await p.waitForSelector('#g1 .g-quote');await idle();
      await click('nav [data-key=tasks]');
      await p.locator('#r-period').waitFor();
    };
    await enter();
    await p.fill('#r-search','英伟达');
    assert.deepEqual(await p.locator('#r-instrument option').evaluateAll(opts=>opts.map(o=>o.value)),['','NASDAQ:NVDA']);
    await p.selectOption('#r-instrument','NASDAQ:NVDA');await idle();
    assert.equal(await p.inputValue('#r-instrument'),'NASDAQ:NVDA');
    await click('#view-heading [data-do=hub-capture]');
    const quote='核对 <出货> 与 "渠道" 信号';
    await field('title','仅甲可见的材料');
    await field('locator','独立演练 / 证据 007');
    await field('text','合成原文。'+quote+'。');
    await submit();
    await click('#r-evidence [data-study=mark][data-kind=inbox]');
    await click('#workspace [data-key=inbox]');
    await click('[data-study=library][data-key=later]');
    await click('[data-kind=inbox][data-action=read]');
    assert.doesNotMatch(await p.innerText('#workspace'),/仅甲可见/);
    await click('[data-study=library][data-key=read]');
    assert.match(await p.innerText('#workspace'),/仅甲可见/);
    await click('[data-do=hub-tab][data-key=company]');
    assert.equal(await p.inputValue('#r-instrument'),'NASDAQ:NVDA');
    await click('#r-build summary');
    await p.fill('#r-revenue','11250');
    await p.fill('#r-margin','18');
    await p.fill('#r-shares','400');
    await p.fill('#r-pe','16');
    assert.equal(await p.inputValue('#r-eps'),'5.062500');
    assert.match(await p.innerText('#r-valuation'),/\$81/);
    await click('#r-model [data-study=judge]');
    await field('hypothesis','核对下一财年交付');
    await field('disproof','等待渠道披露');
    await field('next_step','核对交付与应收账款');
    await p.selectOption('#action-form [name=source]',{index:1});
    await field('quote','这段话不在材料中');
    await click('#action-form [type=submit]');
    assert.match(await p.innerText('#action-form .warning'),/引文/);
    await field('quote',quote);await submit();
    await enter();
    assert.equal(await p.inputValue('#r-instrument'),'NASDAQ:NVDA');
    assert.equal(await p.inputValue('#r-revenue'),'11250');
    assert.equal(await p.inputValue('#r-pe'),'16');
    assert((await p.innerText('#r-memory')).includes(quote));
    assert.equal(await p.locator('#r-memory blockquote').count(),1);
    assert.equal(await p.locator('#r-memory blockquote script').count(),0);
    await click('[data-study=clear-estimate]');
    assert.equal(await p.inputValue('#r-eps'),'');
    assert(!await p.locator('#r-eps').isDisabled());
    assert.deepEqual(errors,[]);
    console.log('PASS private reading list, citation mismatch and exact quote recovery, earnings inputs and valuation after reload');
  } finally {await ctx.close();}
}

(async()=>{
  const tmp = fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g3-memory-'));
  let browser;
  try {
    browser = await chromium.launch({channel:'chrome',args:['--disable-background-networking']});
    for (const restarted of [false,true]) await launch(tmp,url=>exercise(browser,url,restarted));
    const folder=path.join(tmp,'second');
    fs.mkdirSync(folder);
    await launch(folder,url=>forecastAndCitations(browser,url));
  } finally {
    if (browser) await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
})().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode = 1;
});
