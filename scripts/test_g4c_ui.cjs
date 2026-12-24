/** Goal 04C. Use only the disposable exercise process started by this test. */
'use strict';

const assert = require('node:assert/strict');
const {spawn} = require('node:child_process');
const {once} = require('node:events');
const fs = require('node:fs');
const os = require('node:os');
const path = require('node:path');
const {chromium} = require('playwright');

const api = '/api/v2/research';
const localEnv = tmp => ({HOME: tmp, TMPDIR: tmp, PATH: '/usr/bin:/bin', LANG: 'en_US.UTF-8'});

async function launch(tmp, test) {
  const service = spawn(path.join(__dirname, 'try_validation.command'),
    ['--no-browser', '--root', path.join(tmp, 'exercise')], {
      cwd: tmp, stdio: ['ignore', 'pipe', 'inherit'], env: localEnv(tmp)
    });
  const exit = once(service, 'exit');
  let timer;
  try {
    const url = await new Promise((resolve, reject) => {
      timer = setTimeout(() => reject(Error('Exercise startup timed out')), 25000);
      let output = '';
      service.stdout.on('data', chunk => {
        output += chunk;
        const local = output.match(/http:\/\/127\.0\.0\.1:\d+\/workbench#demo=[\w-]+(?=\s)/);
        if (local) resolve(local[0]);
      });
      exit.then(() => reject(Error('Exercise stopped during startup')), reject);
    });
    clearTimeout(timer);
    await test(url);
  } finally {
    clearTimeout(timer);
    service.kill('SIGINT');
    const kill = setTimeout(() => service.kill('SIGKILL'), 5000);
    try { await exit; } finally { clearTimeout(kill); }
  }
}

const reason = '甲仅在离线演练中采用三天观察期，保留十天版核查。';
const root = api + '/g2/validation/';
const near = (actual, target) => assert(Number.isFinite(actual) && Math.abs(actual-target)<1e-8,
  'Expected ' + target + ', got ' + actual);
const version = (id) => '[data-c=edition][data-edition="' + id + '"]';
const signal = (symbol) => '[data-c=case][data-symbol="NASDAQ:' + symbol + '"]';
const group = (key) => '#c-groups [data-group="' + key + '"]';

function checkBaseline(report) {
  const c = report.comparison;
  assert(report.synthetic && !report.missing);
  assert.equal(report.config.wait_days, 10);
  assert.equal(report.days.length, 70);
  assert.equal(report.validation.test_sessions, 40);
  assert.equal(c.initial_cash, 100000);
  assert.equal(c.cost_bps, 10);
  assert.deepEqual(c.groups.map(g => g.key), [...'ABCDE']);
  assert(c.groups.every(g => g.complete && g.coverage_pct === 100));
  assert.deepEqual(c.groups.map(g => g.entries), [1,1,2,1,0]);
  assert.deepEqual(c.groups.map(g => g.trades), [1,1,4,2,0]);
  const [a, b, stocks, ai, human] = c.groups;
  near(a.return_pct, 4.586077721656936);
  near(b.delta_pp, 0);
  near(stocks.return_pct, -0.699265542488715);
  near(ai.return_pct, 0.037409740935465);
  near(human.return_pct, 0);
  near(c.difference_pp, c.groups.slice(1).reduce((sum, g) => sum + g.delta_pp, 0));
  near(c.difference_pp, human.return_pct - a.return_pct);
  assert.equal(ai.total, 2);
  assert.equal(human.total, 2);
  const [amd,nvda,mu] = report.rows;
  assert.deepEqual([amd.instrument,amd.ai,amd.human], ['NASDAQ:AMD','PASS','skip']);
  assert.deepEqual([nvda.instrument,nvda.ai,nvda.human], ['NASDAQ:NVDA','WARN','veto']);
  assert(nvda.quote && nvda.locator && nvda.reason && nvda.initial_note);
  assert.deepEqual([mu.instrument,mu.eligible,mu.ai], ['NASDAQ:MU',false,null]);
}

async function visit(browser, url, mobile, saved) {
  const context = await browser.newContext({
    viewport: mobile ? {width:390,height:844} : {width:1440,height:960},
    hasTouch:mobile, isMobile:mobile, serviceWorkers:'block', timezoneId:'Asia/Shanghai',
    colorScheme:mobile ? 'dark' : 'light'
  });
  const origin = new URL(url).origin;
  const writes = [], errors = [], expected = mobile ? [] : ['trial','decision'];
  let validationHold=null, showNotice=false;
  await context.route('**/*', async route => {
    const request = route.request(), target = new URL(request.url()), op = target.pathname;
    const block = message => { errors.push(message); return route.abort(); };
    if (target.origin !== origin) return block('Unexpected origin ' + target.hostname);
    if (request.method()==='GET' && op===root+'1' && validationHold) await validationHold;
    if (request.method()==='GET' && op===api+'/daily' && showNotice){
      // Synthetic signals are normally hidden from Today. Exercise the notice
      // route on this one response, without changing the archived run.
      showNotice=false;
      const response=await route.fetch({maxRedirects:0});
      const json=await response.json();
      json.g2.strategy.source='sample';
      return route.fulfill({response,json});
    }
    if (request.method()==='GET') return route.continue();
    if (request.method()!=='POST') return block('Unexpected request ' + op);
    if (op === api + '/demo/session') return route.continue();
    if (writes.length >= expected.length || op !== root + expected[writes.length]) {
      return block('Unexpected write ' + op);
    }
    const body = request.postDataJSON();
    if (!body.request_id || body.expected_version!==1 ||
      (op===root+'trial' ? body.wait_days!==3 :
        body.trial!==1 || body.action!=='adopt' || body.reason!==reason)) {
      return block('Unexpected command ' + op);
    }
    writes.push(expected[writes.length]);
    return route.continue();
  });
  await context.routeWebSocket('**/*', socket => {
    errors.push('Unexpected WebSocket');
    socket.close();
  });
  const page=await context.newPage();
  context.on('page',()=>errors.push('Unexpected popup'));
  page.setDefaultTimeout(10000);
  page.on('pageerror',e=>errors.push(e.message));
  let response;
  page.on('response',r=>{
    const op=new URL(r.url()).pathname;
    if (op.startsWith(root) && r.request().method()==='GET') response=r;
    if(r.status()>=400)errors.push('Unexpected HTTP ' + r.status() + ' at ' + op);
  });
  const el=s=>page.locator(s);
  const idle=()=>page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));
  const click=async s=>{await el(s).click();await idle();};
  const action=name=>click('[data-c="'+name+'"]:visible');
  const has=async (selector,...values)=>{
    const text=await el(selector).innerText();
    for(const v of values)assert(text.includes(v),selector+' lacks '+v);
  };
  const widths=async ()=>{
    const overflow=await page.evaluate(()=>[...document.querySelectorAll(
      'html,#c-validation,#c-groups,#c-detail,#c-trial,dialog[open]')]
      .filter(x=>x.clientWidth&&x.scrollWidth>x.clientWidth+1)
      .map(x=>[x.id||x.tagName,x.clientWidth,x.scrollWidth]));
    assert.deepEqual(overflow,[], 'Unexpected overflow '+JSON.stringify(overflow));
  };
  const report=async edition=>{
    await el('#c-validation[data-edition="'+edition+'"]').waitFor();
    await idle();
    await widths();
    assert(response?.ok(),'Missing strategy report');
    const data=await response.json();
    assert.equal(data.edition,edition);
    return data;
  };
  const snapshot=()=>page.evaluate(()=>({
    book:board.g1.book.version,
    positions:board.g1.book.positions.map(p=>[p.lot_id,p.instrument,p.quantity]),
    plans:board.g4.items.map(p=>[p.id,p.version]),
    streams:board.g4b.streams
  }));
  const field=name=>el('#action-form [name="'+name+'"]');
  const submit=async()=>{
    await widths();
    await click('#action-form [type=submit]');
    if(await el('#dialog').isVisible())throw Error(await el('#dialog .warning').innerText()||'Unsubmitted form');
  };
  async function strategyNavigation(){
    const tab=k=>'#g2-strategy [data-g2=view][data-key="'+k+'"]';
    const nav=k=>click('#sidebar [data-do=nav][data-key="'+k+'"]');
    const active=async k=>{
      assert.equal(await el('#sidebar [aria-current=page]').getAttribute('data-key'),'watch');
      assert.equal(await el(tab(k)).getAttribute('aria-pressed'),'true');
      assert.equal(await el('#g2-strategy [data-g2=view][aria-pressed=true]').count(),1);
      assert.equal(await el('#c-validation').count(),Number(k==='validation'));
      if(k==='signal')assert(await el('#g2-strategy [data-g2=config]').isVisible());
      await widths();
    };
    const top=async()=>el(tab('signal')).evaluate(x=>x.getBoundingClientRect().top+window.scrollY);
    const initial=await top();
    await nav('watch');await active('signal');
    for(const k of ['pool','performance','past','validation']){
      await click(tab(k));await active(k);
      assert(Math.abs(await top()-initial)<2,'strategy tabs moved when opening '+k);
    }
    await click(tab('pool'));
    await click('#view-heading [data-do=reload]');await active('pool');
    await nav('watch');await active('signal');
    await click(tab('pool'));await nav('today');await nav('watch');await active('signal');
    await click(tab('validation'));await nav('tasks');await nav('watch');await active('signal');
    if(!mobile){
      await click('#g2-strategy [data-g2=signal][data-symbol="NYSE:DEMOB"]');
      await click(tab('pool'));
      showNotice=true;
      await nav('today');
      await click('.m-notice [data-do=nav][data-symbol="NASDAQ:MU"]');
      await active('signal');
      await has('#g2-strategy .i-body h3','NASDAQ:MU');
      // Hold validation open and select two different destinations. Only the
      // last intent should win, including when the original button is replaced.
      let release;
      validationHold=new Promise(resolve=>{release=resolve;});
      const pending=page.waitForRequest(r=>new URL(r.url()).pathname===root+'1');
      await el(tab('validation')).click();await pending;
      try{
        await el(tab('past')).click();
        await el('#sidebar [data-do=nav][data-key=watch]').click();
      }finally{release();validationHold=null;}
      await idle();await active('signal');
      await click('#g2-strategy [data-g2=config]');
      await page.evaluate(()=>{location.hash='strategy/pool';});
      await page.waitForFunction(()=>!location.hash);
      assert(await el('#dialog').isVisible());
      await click('#dialog .icon-btn[data-do=close]');
      await active('pool');
    }
    // Reuse this tab's authenticated session, never include its key in a shortcut.
    const base=url.split('#')[0];
    await page.goto('about:blank');
    await page.goto(base+'#strategy');
    await el(tab('signal')).waitFor();await idle();await active('signal');
    assert.equal(page.url(),base);
    await page.goto(base+'#strategy/validation');
    await report(mobile?2:1);await active('validation');
    assert.equal(page.url(),base);
  }
  async function baselineUI() {
    const baseline=await report(1);
    checkBaseline(baseline);
    await has(group('A'),'+4.59%');
    await has(group('D'),'2/2','+0.04%');
    await has(group('E'),'2/2','0.00%');
    const [,nvda]=baseline.rows;
    await click(signal('NVDA'));
    await has('#c-detail',nvda.quote,nvda.locator,nvda.reason,nvda.initial_note,'WARN','否决');
    await click('#c-detail summary');
    await has('#c-detail','2026-11-03','2026-11-18','未纳入');
    await widths();
    await click(signal('MU'));
    await has('#c-detail','缺有效审查','无法核对');
    await action('missing');
    const missing=await report(1);
    assert(missing.missing);
    assert.equal(missing.comparison.difference_pp,null);
    assert.deepEqual(missing.comparison.groups.slice(0,3),baseline.comparison.groups.slice(0,3));
    for (const g of missing.comparison.groups.slice(3)) {
      assert.equal(g.coverage_pct,50);
      assert.equal(g.return_pct,null);
      assert.equal(g.delta_pp,null);
      await has(group(g.key),'1/2','无法比较');
    }
    await action('missing');
    assert.deepEqual((await report(1)).comparison,baseline.comparison);
    await action('days');
    const day=el('#c-day');
    assert.equal(await day.locator('option').count(), 70);
    await day.selectOption('2026-11-02');
    assert.equal(await day.inputValue(),'2026-11-02');
    await has('#c-validation','NASDAQ:NVDA','触发','排除','模拟披露延期','未留存同期审查');
    await widths();
    await day.selectOption('2026-11-09');
    assert.equal(await day.inputValue(),'2026-11-09');
    await has('#c-validation','新开暂停 5 日','失效','已退市');
    await widths();
    await action('summary');
    await has(group('D'),'2/2','+0.04%');
    await click('[data-g2=view][data-key=signal]');
    assert.equal(await el('#c-validation').count(),0);
    await click('[data-g2=view][data-key=validation]');
    assert.deepEqual((await report(mobile?2:1)).comparison,mobile?saved.revised:baseline.comparison);
    if(mobile)await click(version(1));
    return baseline;
  }
  try {
    await page.goto(url);
    await report(mobile?2:1);
    assert(await page.evaluate(()=>screen==='watch'&&board.g1.offline));
    const original=await snapshot();
    await strategyNavigation();
    assert.deepEqual(await snapshot(),original);
    if(!mobile) {
      saved.snapshot=original;
      const first=await baselineUI();
      assert.equal(first.trials.length,0);
      saved.baseline=first.comparison;
      await action('trial');
      await field('wait_days').fill('3');
      await submit();
      await el('#c-trial').waitFor();
      const withTrial=await report(1);
      assert.deepEqual(withTrial.comparison,saved.baseline);
      assert.equal(withTrial.trials.length,1);
      const [trial]=withTrial.trials;
      assert.equal(trial.sessions,40);
      assert.equal(trial.start,first.validation.test_start);
      assert.equal(trial.archive,first.validation.archive);
      assert.equal(trial.old.wait_days,10);
      assert.equal(trial.new.wait_days,3);
      assert.equal(trial.old.score.entries,2);
      assert.equal(trial.new.score.entries,1);
      near(trial.change_pp,-0.03760983461769);
      assert.equal(trial.action,null);
      assert.equal(await page.evaluate(()=>board.g2.strategy.edition),1);
      await action('adopt');
      await field('reason').fill(reason);
      await submit();
      const second=await report(2);
      assert.deepEqual(second.config,{...first.config,wait_days:3});
      assert.equal(second.version,trial.new.version);
      assert.notEqual(second.version,first.version);
      assert.equal(second.comparison.groups[2].entries,1);
      saved.revised=second.comparison;
      await click(version(1));
    } else {
      assert.deepEqual(saved.snapshot,original);
      assert.deepEqual((await report(2)).comparison,saved.revised);
      await click(version(1));
      await baselineUI();
    }
    const archived=await report(1);
    assert.deepEqual(archived.comparison,saved.baseline);
    const [record]=archived.trials;
    assert(record.decided && record.action==='adopt' && record.result===2 && record.reason===reason);
    assert.equal(await page.evaluate(()=>board.g2.strategy.config.wait_days),3);
    assert.deepEqual(await snapshot(),original);
    await click(version(2));
    assert.deepEqual((await report(2)).comparison,saved.revised);
    if(!mobile) {
      await click('#sidebar [data-do=account]');
      await click('#dialog [data-do=actor][data-key=b]');
      const other=await report(1);
      checkBaseline(other);
      assert.equal(other.editions.length,1);
      assert.equal(other.trials.length,0);
      assert(!JSON.stringify(other).includes(reason));
      assert(!(await el('body').textContent()).includes(reason));
      assert.equal(await el(version(2)).count(),0);
    }
    assert.deepEqual(writes,expected);
    assert.deepEqual(errors,[]);
    console.log('PASS 04C',mobile?'phone after restart, original and revised runs':'five paths, missing evidence, rule trial and private adoption');
  } catch(error) {
    console.error({mobile,errors,writes},await el('dialog[open] .warning,.toast:visible').allInnerTexts());
    throw error;
  } finally {await context.close();}
}

// The original screen choice can come from the portfolio before a G2 action.
async function portfolioLink(browser, url) {
  const context = await browser.newContext({viewport:{width:1280,height:900},serviceWorkers:'block'});
  const origin = new URL(url).origin, writes = [], errors = [];
  const commands = ['/g4/decisions','/g2/act'];
  await context.route('**/*', route => {
    const request=route.request(), target=new URL(request.url());
    if(target.origin===origin){
      if(request.method()==='GET')return route.continue();
      if(request.method()==='POST'){
        if(target.pathname===api+'/demo/session')return route.continue();
        if(target.pathname===api+commands[writes.length]){
          writes.push(request.postDataJSON());
          return route.continue();
        }
      }
    }
    errors.push(target.pathname);return route.abort();
  });
  try{
    const page=await context.newPage();
    page.setDefaultTimeout(8000);
    page.on('pageerror',e=>errors.push(e.message));
    const el=s=>page.locator(s);
    const click=async s=>{await el(s).click();await page.waitForFunction(()=>!document.body.hasAttribute('aria-busy'));};
    const signals='[data-g2=view][data-key=signal]';
    const validate='[data-g2=view][data-key=validation]';
    const mu='[data-g2=signal][data-symbol="NASDAQ:MU"]';
    await page.goto(url);
    await click(signals);await click(mu);
    await click('[data-p=fromSignal]');
    await el('#action-form [name=words]').fill('先核实订单交付和分批验收。');
    await click('#action-form [type=submit]');
    await click('[data-c=origin]');
    assert.equal(await el(signal('MU')).getAttribute('aria-pressed'),'true');
    await click(signals);await click(mu);
    await click('[data-g2=decide][data-action=confirm]');
    await el('#action-form [name=choice]').selectOption('skip');
    await el('#action-form [name=note]').fill('本轮跳过，仍缺交付资料。');
    await click('#action-form [type=submit]');
    await click(validate);await click('[data-c=days]');
    await el('#c-day').selectOption('2026-12-17');
    assert((await el('#c-validation').innerText()).includes('本轮跳过，仍缺交付资料。'));
    await click('[data-do=nav][data-key=log]:visible');
    await click('[data-p=open][data-plan="1"]:has-text("查看这一笔"):visible');
    await click('[data-c=origin]');
    assert.equal(await el(signal('MU')).getAttribute('aria-pressed'),'true');
    assert.equal(await el('#c-validation').getAttribute('data-edition'),'1');
    assert.deepEqual(writes.map(x=>x.action),['start','confirm']);
    assert.equal(writes[1].choice,'skip');
    assert.deepEqual(errors,[]);
    console.log('PASS 04C portfolio initial, linked signal choice and exact return from daily journal');
  }finally{await context.close();}
}

async function main() {
  const tmp=fs.mkdtempSync(path.join(os.tmpdir(),'cagent-g4c-ui-'));
  let browser;
  try {
    browser=await chromium.launch({
      channel:'chrome', env:localEnv(tmp),
      args:['--disable-background-networking','--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1']
    });
    const saved={};
    const linkTest=fs.mkdtempSync(path.join(tmp,'origin-'));
    await launch(linkTest,url=>portfolioLink(browser,url));
    for(const mobile of [false,true])await launch(tmp,url=>visit(browser,url,mobile,saved));
  } finally {
    if(browser)await browser.close();
    fs.rmSync(tmp,{recursive:true,force:true});
  }
}
main().catch(error=>{
  console.error(String(error.stack||error).replace(/#demo=[\w-]+/g,'#demo=[redacted]'));
  process.exitCode=1;
});
